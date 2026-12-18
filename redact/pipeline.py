"""
批处理管线：输入遍历、输出命名、分组一致性、报告产出。

输出命名规则（按需求）：
  * 单文件   D:\\案卷\\询问笔录.docx      ->  D:\\案卷\\询问笔录_脱敏.docx
  * 文件夹   D:\\案卷\\2026张三案          ->  D:\\案卷\\2026张三案_脱敏\\
             内部**完整镜像**子目录树，且**每个目录与文件都加 _脱敏 后缀**：
             D:\\案卷\\2026张三案\\附件\\照片1.jpg
                ->  D:\\案卷\\2026张三案_脱敏\\附件_脱敏\\照片1_脱敏.jpg
    （输出文件夹建在**源文件夹同级**，扫描时自动排除输出目录，避免自己吃自己。）

一致性分组：
    同一个「输出根」下的所有文件共用一个映射表 -> 同一当事人的假名全案一致；
    不同案件不同输出根 -> 天然独立，不串号。
"""

from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .engine import RedactionEngine
    from .formats import FileResult

import copy
import os
import re
import sys
import threading
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import contextvars
from dataclasses import dataclass, field
from email import message_from_binary_file
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .config import (
    MAPPING_FILENAME,
    OUT_DIR_SUFFIX,
    OUT_FILE_SUFFIX,
    OUTPUT_EXT_MAP,
    REPORT_DIRNAME,
    REPORT_FILENAME,
    RedactConfig,
    SUPPORTED_EXT,
    report_path_for,
)
from .mapping import MappingStore, restore_text
from .material import MATERIAL_CTX, note_for, resolve_material
from .restore_verify import note_for as restore_note_for
from .restore_verify import verify_restore, verify_restore_file

# r436（r408 后启动提速专项）：engine（含 rules 正则表 0.48s）与 formats
# （含 eml/email 0.33s）原先在模块级导入，gui→pipeline 把它们拖进「窗口
# 出现前」的关键路径（实测 import 阶段 1.4s）。改为函数级惰性导入——
# 首次脱敏（Worker 线程内）才付这笔成本，窗口提前约 1.4s；运行期每次
# import 只是 sys.modules 查找，无热路径开销。注解均为惰性字符串
# （from __future__ import annotations），不触发求值。


# r174：跨文件假名「提交闸门」——消除文件级并行下假名分配顺序的非确定性。
# 文件级并行时，OCR（重量级、onnxruntime 释放 GIL）在 _ThreadSafeEngine 锁外
# 真正并行；但 engine.find 写共享 MappingStore 的 seq 递增依赖「提交顺序」。
# 若按 OCR 完成顺序提交，则同一批文件的假名分配顺序每次运行都不同，导致分片 /
# 进程内 / 并行三路径产物字节不一致（test_r174 捕获）。此处用按「文件规范排序
# 下标」严格排队的闸门，强制 find 的映射写按 collect_files 已 sorted 的顺序串行
# 提交；OCR 仍并行，仅映射写被序列化，开销可忽略，且不改变任何派生算法与 seq
# 取值（默认链路逐字节不变红线保持）。
_COMMIT_INDEX: "contextvars.ContextVar[int]" = contextvars.ContextVar("_COMMIT_INDEX")


# 疑似类型的显示名（不注册进 ENTITY_LABELS：它不是可脱敏类型，
# 只是「格式像但校验不过」的提示标签，注册进去会在 GUI/CLI 类型列表
# 里多出一个无意义的选项）。
SUSPECT_LABELS: Dict[str, str] = {
    "ID_CARD_SUSPECT": "疑似身份证号",
}


def _last_ner_info() -> dict:
    """取最近一次自适应档的决策信息（r88），供报告展示。"""
    try:
        from . import ner as _ner_mod
        return dict(getattr(_ner_mod, "last_auto_info", lambda: {})())
    except Exception:
        return {}


def _degraded_ocr_frames() -> int:
    """取 OCR 降级识别计数（r87）。模块缺失时按 0 处理，不影响主流程。"""
    try:
        from .formats import ocr as _ocr_mod
        return int(getattr(_ocr_mod, "degraded_frames", lambda: 0)())
    except Exception:
        return 0


def _ner_degraded_segments() -> int:
    """取 NER 后端推理异常降级计数（r239）。模块缺失时按 0 处理。"""
    try:
        from . import engine as _engine_mod
        return int(getattr(_engine_mod, "ner_degraded_segments", lambda: 0)())
    except Exception:
        return 0


def _watermark_dropped_frames() -> int:
    """取文本型水印剔除计数（r115）。模块缺失时按 0 处理。"""
    try:
        from .formats import ocr as _ocr_mod
        return int(getattr(_ocr_mod, "watermark_dropped", lambda: 0)())
    except Exception:
        return 0


def _red_seal_recovered_total() -> int:
    """取红章区恢复的遮盖文字框数（J-0259）。模块缺失时按 0 处理。"""
    try:
        from .formats import ocr as _ocr_mod
        return int(getattr(_ocr_mod, "red_seal_recovered", lambda: 0)())
    except Exception:
        return 0


# ---------------------------------------------------------------- 脱敏日志落盘
#
# r85（用户指令）：脱敏日志要保存在「走马楼目录下的 log 文件夹」。
# GUI 与 CLI 共用 pipeline.run，在此统一 tee：每条日志既走原 log 回调
# （GUI 显示 / CLI 控制台），也追加到 log/脱敏日志_YYYYMMDD_HHMMSS.txt。
# 一次运行一个文件；多 worker 线程用锁保证字节完整。
# r94：旧实现每条日志都重算 time.strftime，跨秒就新建文件 —— 一次 30s
# 的批处理会裂成几十个碎片文件（实测 log/ 已积 1081 个），且每条重复
# abspath / makedirs / strftime。改为路径缓存：一次批处理只解析一次。
_LOG_LOCK = threading.Lock()
_LOG_PATH: Optional[str] = None


def _log_path() -> str:
    """解析并缓存本次批处理的日志文件路径（调用方持有 _LOG_LOCK）。"""
    global _LOG_PATH
    if _LOG_PATH is not None:
        return _LOG_PATH
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "log")
    os.makedirs(d, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    _LOG_PATH = os.path.join(d, "脱敏日志_%s.txt" % stamp)
    return _LOG_PATH


def _append_log_file(msg: str) -> None:
    """把一条日志追加到本次批处理的日志文件。

    Args:
        msg: 日志正文（不含时间戳，与 log 回调收到的原始消息一致）。
    """
    try:
        with _LOG_LOCK:
            with open(_log_path(), "a", encoding="utf-8") as fh:
                # r177：每条日志加毫秒级墙钟时间戳。此前文件行完全无时间，
                # 只有显示端 _log 的 [耗时s] 前缀，逐条追溯时间线很困难。
                # 用 datetime.now()（非 time.strftime）避免触碰 _log_path 的
                # 时间戳缓存（tests 据此断言逐条不再调 strftime）。
                _now = datetime.now()
                _ts = _now.strftime("%Y-%m-%d %H:%M:%S.") \
                    + "%03d" % (_now.microsecond // 1000)
                fh.write(f"[{_ts}] {msg}\n")
    except OSError:
        # 唯一允许静默的边界：日志落盘失败不得影响脱敏主流程；
        # 只收窄到 IO 类异常，不再吞掉所有 Exception。
        pass


# ---------------------------------------------------------------- 重识别风险评估
#
# 借鉴 NIST SP 800-188《De-Identifying Government Datasets》与 Sweeney 的
# k-anonymity 研究：单字段脱敏并不等于「已去标识」——姓名/地址/出生日期等
# 「准标识符（quasi-identifier）」单独不构成身份，但相互组合（再叠加身份证/
# 统一社会信用代码等「直接标识符」）即可唯一锁定个人。执法案卷天然富集这类组合，
# 故在报告里显式给出重识别风险等级与处置建议，提醒操作员核对映射表保管与脱敏完整性。
#
# 直接标识符：仅凭自身即可定位个人。
# 准标识符：自身不能、但组合后可重识别。
_DIRECT_IDENTIFIERS = frozenset({
    "ID_CARD", "USCC", "PHONE", "EMAIL", "BANK_CARD", "PASSPORT",
    "OFFICER_ID", "PLATE", "IP_ADDR", "ACCOUNT", "URL", "DOC_NO", "SOCIAL",
})
_QUASI_IDENTIFIERS = frozenset({
    "PERSON", "OFFICER_NAME", "JUDICIAL_NAME", "ADDRESS", "DATE", "CASE_NO", "ORG",
})


def assess_reidentification_risk(stats: Dict[str, int]):
    """根据一次批处理命中的实体类型分布，估计重识别风险等级与建议。

    返回 (等级, 建议文案) 或 None（无任何敏感实体时）。
    """
    present = {t for t in stats if stats.get(t, 0) > 0}
    direct = present & _DIRECT_IDENTIFIERS
    quasi = present & _QUASI_IDENTIFIERS
    if not (direct or quasi):
        return None
    if direct and len(quasi) >= 2:
        level = "高"
        advice = (
            "直接标识符（身份证/统一社会信用代码/电话等）与多个准标识符"
            "（姓名/地址/出生日期等）共存，组合后可唯一锁定个人，重识别风险高。"
            "请确认所有实体均已脱敏，且映射表已加密、专人保管，不得随稿外发。"
        )
    elif direct and quasi:
        level = "中"
        advice = (
            "存在直接标识符与准标识符的组合，重识别风险中等。"
            "请复核脱敏是否完整，映射表是否妥善保管。"
        )
    elif len(quasi) >= 2:
        level = "中"
        advice = (
            "本文含多个准标识符（如姓名+地址），单独不构成身份但组合可提升重识别风险，"
            "对外提供前请人工复核。"
        )
    else:
        level = "低"
        advice = "敏感实体较孤立，重识别风险较低；对外提供前仍建议人工复核。"
    return (level, advice)


def _count_seal_notes(results: Sequence) -> int:
    """从文件备注里汇总「疑似印章区域：N 处」计数（r92 P1）。"""
    total = 0
    for r in results:
        for note in getattr(r, "notes", ()) or ():
            m = re.search(r"疑似印章区域：(\d+) 处", str(note))
            if m:
                total += int(m.group(1))
    return total


def _count_scan_unredacted(results: Sequence) -> int:
    """汇总「扫描页未脱敏 N 页」计数（r450）。

    pdf_handler 在扫描页因未启用扫描件处理/OCR 不可用而原样保留时，收尾写
    一条固定格式 notes；此处按格式取数，供报告与跨进程标量回传（只传整数）。
    """
    total = 0
    for r in results:
        for note in getattr(r, "notes", ()) or ():
            m = re.search(r"扫描页未脱敏 (\d+) 页", str(note))
            if m:
                total += int(m.group(1))
    return total


def _count_face_notes(results: Sequence) -> tuple[int, int]:
    """汇总「疑似人脸区域：N 处」与「已像素级涂黑 N 处」（r95）。

    Returns:
        (疑似框总数, 实际涂黑总数)。检测失败写的是「人脸检测跳过」，
        不含计数，故不会被误算成 0 处。
    """
    regions = 0
    masked = 0
    for r in results:
        for note in getattr(r, "notes", ()) or ():
            text = str(note)
            m = re.search(r"疑似人脸区域：(\d+) 处", text)
            if m:
                regions += int(m.group(1))
            m = re.search(r"已像素级涂黑 (\d+) 处", text)
            if m:
                masked += int(m.group(1))
    return regions, masked


def _attach_output_audit(grp: "BatchReport", mapping,
                         cfg: RedactConfig) -> None:
    """r97：一个输出根的全部文件写盘完成后统一自检。

    刻意放在 group 循环末尾而不是 _dispatch 里：① 避免并发遍历
    MappingStore.entries；② 看到的是全部产物写入后的最终状态；
    ③ 走马楼热路径，spans / 映射表 / 产物字节全部零变化。

    r98：自检索引（原文键 + 每个键的全部假名）在这里只构建一次并在循环里
    复用，不再每个产物重复遍历整个 MappingStore。
    """
    from .formats.output_audit import (AuditResult, audit_output,
                                       build_audit_context)
    from .formats.residual_scan import scan_image_residual, scan_pdf_residual
    from .formats import classify

    buckets = {
        "pass": "audit_pass",
        "residual": "audit_residual",
        "suspect": "audit_suspect",
        "skipped": "audit_skipped",
        "error": "audit_errors",
        "no_text_layer": "audit_no_text",
    }
    context = build_audit_context(mapping)
    for res in grp.results:
        if not res.ok or res.skipped or not res.output:
            continue
        try:
            # r535：kind 按「产物」实际类型判定，不再沿用源类型——
            # .doc 源经转换脱敏后产物是 .docx（word_zip），按源类型会拿
            # OLE 抽取器读 docx 产物，必然 error 误报；回退/keep_legacy
            # 的 .doc 产物仍判 word_ole。产物类型不可识别时退回源类型。
            out_kind = classify(res.output)
            if out_kind == "unknown":
                out_kind = classify(res.source)
            outcome = audit_output(res.output, out_kind,
                                   mapping, cfg, context=context)
        except Exception as exc:
            # 自检自身异常也是可见失败，绝不静默算「通过」。
            # r416：收窄到三类异常与「任何异常都算 error」的目标矛盾——
            # 解析不可信产物时 KeyError/zlib.error/struct.error 同样可能，
            # 漏捕会让异常掀翻整批（文件已写盘、报告/映射表收尾全丢）。
            outcome = AuditResult("error", 0,
                                  f"自检异常：{type(exc).__name__}")
        res.audit_status = outcome.status
        res.audit_hits = outcome.hits
        res.audit_note = outcome.note
        attr = buckets.get(outcome.status, "audit_errors")
        setattr(grp, attr, getattr(grp, attr) + 1)
        if outcome.status in ("residual", "error"):
            # 醒目告警进备注；note 只有固定文案与计数，绝不含原文。
            res.notes.append(f"⚠ 产物自检：{outcome.note}")

        # r156：PDF 取证级结构残留自检（只读，与文本层自检互补）。
        if classify(res.source) == "pdf":
            try:
                sres = scan_pdf_residual(res.output, cfg)
            except (OSError, ValueError, RuntimeError) as exc:
                sres = None
                res.audit_structural = f"结构残留自检：error（{type(exc).__name__}）"
                grp.audit_structural_err += 1
            if sres is not None:
                res.audit_structural = sres.summary()
                if sres.status in ("warn", "error") or sres.has_residual:
                    # r244：只计数条形（零原文），供报告「计数分布」子段一览。
                    res.audit_structural_bars = sres.count_bars()
                if sres.status == "error":
                    grp.audit_structural_err += 1
                elif sres.has_residual:
                    grp.audit_structural_warn += 1
                if sres.status in ("warn", "error") or sres.has_residual:
                    # 结构残留进备注，使其在「需人工复核项」可见；
                    # summary 只含计数与固定标识，绝不含原文。
                    res.notes.append(f"⚠ {sres.summary()}")

        # r277：图片元数据自检（与 PDF 结构自检互补）。产物是否真没带
        # EXIF/ICC/XMP，此前只能靠相信 PIL 的默认行为；这里做成可断言。
        elif classify(res.source) == "image":
            try:
                ires = scan_image_residual(res.output)
            except (OSError, ValueError, RuntimeError) as exc:
                ires = None
                res.audit_structural = f"元数据自检：error（{type(exc).__name__}）"
                grp.audit_structural_err += 1
            if ires is not None:
                if ires:
                    # 只列通道名与字节数，绝不含元数据内容。
                    detail = "、".join(f"{k}({v})" for k, v in sorted(ires.items()))
                    res.audit_structural = f"元数据自检：发现 {len(ires)} 项残留"
                    res.notes.append(f"⚠ 图片元数据残留：{detail}")
                    grp.audit_structural_warn += 1
                else:
                    res.audit_structural = "元数据自检：无 EXIF/ICC/XMP 残留"


def _fix_pass_residuals(grp: "BatchReport", engine, mapping,
                        cfg: RedactConfig, log=None) -> None:
    """r523：产出后修复 pass——批尾用完整映射补召残留。

    单遍架构的批序暴露：键由批内后处理文件创建时，先处理文件的召回
    机会已过；批尾自检（r97）能发现残留但文件已写盘。本 pass 对可安全
    重写的产物（首期仅 docx）用「只字面召回」受限引擎重跑替换：

    - candidates 置空 ⇒ 不跑规则/NER，已替换的假名不会被二次识别
      （find 内部为 self.candidates 实例调用，实例级置空即可）；
    - 只补映射表已有键的字面出现——与自检残留是同一键集合，不引入
      新识别面；
    - 完整性门（差分还原）：restore(修复后文本) 必须等于 restore(原文
      产物文本)。restore 对 mask 类替换不可逆、往返有系统性不完美，
      但差分两侧用同一 restore 同一映射，系统性误差相消；若修复波及
      了任何既有假名（假名内嵌键被二次替换等），还原形态必然失配——
      拒绝采纳、保留原产物；
    - 复审状态如实回写，计数桶同步迁移（residual → 新状态）。
    """
    if not grp.audit_residual:
        return
    from .formats import classify, docx_handler
    from .formats.output_audit import (audit_output, build_audit_context,
                                       extract_output_text,
                                       normalize_for_key)

    context = build_audit_context(mapping)
    for res in grp.results:
        if getattr(res, "audit_status", "") != "residual":
            continue
        if not getattr(res, "ok", False) or not res.output:
            continue
        # r535：按产物类型判定（.doc 转换的 .docx 产物同样跑修复 pass）
        if classify(res.output) != "word_zip" or not os.path.isfile(res.output):
            continue
        tmp = res.output + ".fixpass.tmp"
        try:
            raw_before = extract_output_text(res.output, "word_zip")
            restored_before = normalize_for_key(restore_text(raw_before, mapping))
            # 受限引擎：只走 manual/blacklist/person/org 字面召回族。
            lit = engine.__class__(cfg, ner=None)
            lit.candidates = lambda folded, c, tag=None: []
            n = docx_handler.redact_docx(res.output, tmp, lit, mapping, cfg,
                                         log)
            if not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
                raise ValueError("修复 pass 未产出文件")
            raw_after = extract_output_text(tmp, "word_zip")
            restored_after = normalize_for_key(restore_text(raw_after, mapping))
            if restored_after != restored_before:
                # 完整性门：修复波及了既有假名——保留原产物，如实记档。
                res.notes.append("产出后修复 pass：完整性校验未通过，保留原产物")
                continue
            outcome = audit_output(tmp, "word_zip", mapping, cfg,
                                   context=context)
            os.replace(tmp, res.output)
            res.replaced = getattr(res, "replaced", 0) + n
            res.audit_status = outcome.status
            res.audit_hits = outcome.hits
            res.audit_note = outcome.note
            grp.audit_residual -= 1
            attr = {"pass": "audit_pass", "residual": "audit_residual",
                    "suspect": "audit_suspect"}.get(outcome.status)
            if attr:
                setattr(grp, attr, getattr(grp, attr) + 1)
            if outcome.status == "pass":
                res.notes.append("产出后修复 pass：残留已清（批尾完整映射补召）")
            else:
                res.notes.append(
                    "产出后修复 pass：已补召部分残留，复审 %s" % outcome.status)
            if log:
                log("产出后修复 pass：%s（%s）"
                    % (os.path.basename(res.output), outcome.status))
        except Exception as exc:  # noqa: BLE001
            res.notes.append(
                "产出后修复 pass 异常（保留原产物）：%s" % type(exc).__name__)
        finally:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass


@dataclass
class BatchReport:
    """一次批处理的汇总。"""

    groups: List[str] = field(default_factory=list)
    results: List[FileResult] = field(default_factory=list)
    stats: Dict[str, int] = field(default_factory=dict)
    detected: Dict[str, List[Tuple[str, str, str, float]]] = field(default_factory=dict)
    review: Dict[str, List[Tuple[str, str, float, str]]] = field(default_factory=dict)
    # r86：疑似敏感信息（校验位不过的身份证号等）——未替换，待人工确认
    suspect: Dict[str, List[Tuple[str, float]]] = field(default_factory=dict)
    # r87：因资源不足而降级识别的图片张数（>0 表示可能漏脱，需人工复核）
    degraded_ocr: int = 0
    # r239：NER 后端推理异常的文本段数（>0 表示该段只由规则与词典兜底）
    degraded_ner: int = 0
    # r115：剔除的文本型水印框数（>0 表示 OCR 输入侧已滤掉斜向重复水印）
    watermark_dropped: int = 0
    # J-0259：红章区恢复的遮盖文字框数（>0 表示章下文字已增量召回）
    red_seal_recovered: int = 0
    # r450：未脱敏的扫描页数（>0 表示原扫描页含未脱敏信息已保留，禁止外发）
    scan_unredacted: int = 0
    # J-0309（r922）：检出密级标识的文件数与类别计数（只含固定类别名与整数，
    # 零原文零路径片段）。>0 表示这批含密件，须按保密制度处置，禁止径直外发。
    secret_files: int = 0
    secret_bars: str = ""
    # r88：本次自适应档的决策信息（档位 / 理由 / 机器画像）
    ner_info: dict = field(default_factory=dict)
    mapping_files: List[str] = field(default_factory=list)
    # r92：产物性质口径（本次策略）与疑似印章区域计数
    strategy: str = "pseudonym"
    seal_regions: int = 0
    # r95：肖像处理口径与计数（默认 off 时报告不显示该节，避免噪音）。
    face_mode: str = "off"
    face_regions: int = 0
    face_masked: int = 0
    # r93：本次是否写出可还原凭据（映射表 + 报告原文节选）。
    # 默认 True 只为兼容直接 BatchReport() 构造报告对象的既有测试/调用；
    # 产品路径一律经 pipeline.run()，会按 cfg.write_mapping 显式覆盖。
    write_mapping: bool = True
    # r97：产物残留自检汇总（只计数，不存任何原文片段）。
    audit_pass: int = 0
    audit_residual: int = 0
    audit_suspect: int = 0
    audit_skipped: int = 0
    audit_errors: int = 0
    audit_no_text: int = 0
    # r156：PDF 取证级结构残留自检汇总（只计数，不存任何原文片段）。
    audit_structural_warn: int = 0
    audit_structural_err: int = 0
    # r107：强制脱敏词库（黑名单）生效词数。默认 0 → 报告不显示该节。
    blacklist_words: int = 0
    # r354：各输出根的机器可读计数（父编排器聚合批次报告用；只含路径与整数，
    # 零原文内容）。key = 输出根路径，value = files/ok/skipped/replaced/audit_*。
    root_stats: Dict[str, Dict[str, int]] = field(default_factory=dict)
    # r164：场景化隐名预设的合规口径说明（默认空串 → 默认报告逐字节不变）。
    compliance_note: str = ""
    started: float = 0.0
    elapsed: float = 0.0

    @property
    def ok_count(self) -> int:
        return sum(1 for r in self.results if r.ok and not r.skipped)

    @property
    def skipped_count(self) -> int:
        # r111：取消的文件 skipped=True（含「忽略图片/不支持的类型」与「用户中止」
        # 两种来源，后者 ok=True）。
        return sum(1 for r in self.results if r.skipped)

    @property
    def replaced_total(self) -> int:
        return sum(r.replaced for r in self.results)

    def render(self) -> str:
        from .config import ENTITY_LABELS

        lines: List[str] = []
        lines.append("=" * 60)
        lines.append("走马楼报告")
        lines.append("=" * 60)
        lines.append(f"处理文件数：{len(self.results)}（成功 {self.ok_count}"
                     + (f"，取消 {self.skipped_count}（未产出）" if self.skipped_count else "")
                     + "）")
        lines.append(f"替换实体数：{self.replaced_total}")
        lines.append(f"耗时：{self.elapsed:.1f} 秒")
        lines.append("")
        # r93：默认不生成任何可还原凭据，首屏必须醒目声明，避免用户事后
        # 才发现「还原」页无表可用、原文残留审计也拿不到原文清单。
        lines.append("--- ⚠ 本次产物的可还原性 ---")
        if self.write_mapping:
            lines.append("  本次已生成映射表，报告含「原文 -> 替换值」节选；")
            lines.append("  二者均含真实敏感信息，须本机妥善保管、不得随脱敏稿外发。")
        else:
            lines.append("  本次未生成映射表（默认），报告也不含「原文 -> 替换值」节选；")
            lines.append("  脱敏稿不可还原，「还原」功能与原文残留审计无凭据可用。")
            lines.append("  如需还原，请在运行前开启「生成映射表」后重新处理。")
        lines.append("")
        if self.stats:
            lines.append("--- 按类型统计 ---")
            for t, n in sorted(self.stats.items(), key=lambda kv: -kv[1]):
                lines.append(f"  {ENTITY_LABELS.get(t, t):<12} {n}")
            lines.append("")
        if self.detected:
            if self.write_mapping:
                # 识别依据链（借鉴 Presidio return_decision_process）：
                # 每条命中标注来源（规则校验位 / NER）与置信度，便于审计追溯。
                lines.append("--- 原文 -> 替换值（节选，含识别依据）---")
                for t, items in self.detected.items():
                    lines.append(f"  [{ENTITY_LABELS.get(t, t)}]")
                    for item in items[:20]:
                        if len(item) >= 4:
                            src, dst, source, score = item[0], item[1], item[2], item[3]
                            where = "规则/校验位" if source == "rule" else "NER"
                            lines.append(
                                f"    {src}  ->  {dst}   （依据：{where}，置信度 {score:.2f}）"
                            )
                        else:
                            lines.append(f"    {item[0]}  ->  {item[1]}")
                    if len(items) > 20:
                        lines.append(f"    …… 另有 {len(items) - 20} 条，详见映射表")
            else:
                # r93：默认不落任何原文/替换值，只留类型与数量供人工核对。
                lines.append("--- 命中明细（默认不含原文与替换值）---")
                for t, items in self.detected.items():
                    lines.append(f"  [{ENTITY_LABELS.get(t, t)}]  共 {len(items)} 处")
                lines.append("  （原文与替换值未写入任何文件；如需还原请开启生成映射表）")
            lines.append("")
        lines.append("--- 映射表 ---")
        if self.write_mapping and self.mapping_files:
            for path in self.mapping_files:
                lines.append(f"  {path}")
        elif self.write_mapping:
            lines.append("  （本次未成功写出映射表，详见运行日志；产物不可还原）")
        else:
            lines.append("  未生成（默认；本次产物不可还原）")
        lines.append("")
        lines.append("--- 需人工复核项 ---")
        flagged = [r for r in self.results if r.notes or r.skipped or not r.ok]
        if not flagged:
            lines.append("  无")
        for r in flagged:
            lines.append(f"  {r.source}")
            if r.skipped:
                lines.append("    跳过：不支持的格式")
            if not r.ok and not r.skipped:
                lines.append(f"    失败：{'; '.join(r.notes) or '未知原因'}")
            for note in r.notes:
                lines.append(f"    提示：{note}")
        lines.append("")
        if self.review:
            lines.append("--- ⚠ 低置信度命中（建议人工复核）---")
            lines.append("  以下命中置信度低于阈值，识别可能不准，导出前请人工核对：")
            for t, items in self.review.items():
                lines.append(f"  [{ENTITY_LABELS.get(t, t)}]  共 {len(items)} 处")
                if self.write_mapping:
                    for plain, value, score, source in items[:20]:
                        src = "NER" if source == "ner" else "规则"
                        lines.append(f"    {plain}  ->  {value}   (置信度 {score:.2f}, {src})")
                    if len(items) > 20:
                        lines.append(f"    …… 另有 {len(items) - 20} 处")
            if not self.write_mapping:
                lines.append("  （默认不记录原文；请回到源文件逐页核对上述类型）")
            lines.append("")
        if self.suspect:
            lines.append("--- ⚠ 疑似敏感信息（未自动替换，请人工确认）---")
            lines.append("  以下号码格式接近身份证但校验位不符（可能是笔误/历史录入错误，")
            lines.append("  也可能是订单号等长数字），已按设计保持原文不动，请人工核对：")
            for t, items in self.suspect.items():
                lines.append(f"  [{SUSPECT_LABELS.get(t, t)}]  共 {len(items)} 处")
                if self.write_mapping:
                    for plain, score in items[:20]:
                        lines.append(f"    {plain}   (置信度 {score:.2f}, 未替换)")
                    if len(items) > 20:
                        lines.append(f"    …… 另有 {len(items) - 20} 处")
            if not self.write_mapping:
                lines.append("  （默认不记录号码本体；请回源文件核对该处）")
            lines.append("")
        if self.blacklist_words:
            lines.append("--- 强制脱敏词库（黑名单）---")
            lines.append(f"  本次生效词 {self.blacklist_words} 个，命中 "
                         f"{self.stats.get('CUSTOM', 0)} 处（类型「强制脱敏词」）")
            lines.append("  词库为本地纯文本，命中强制脱敏并优先于白名单豁免；")
            lines.append("  与已识别区间重叠的出现按已替换处理，不重复遮罩。")
            lines.append("")
        if self.ner_info:
            lines.append("--- 本机能力与 NER 档位选择 ---")
            lines.append("  可用提交额度：%d MB ｜ CPU：%s"
                         % (self.ner_info.get("commit_mib", 0),
                            self.ner_info.get("cpu", "")))
            lines.append("  本次采用：%s"
                         % ("仅内置词典" if self.ner_info.get("combo") == "dict"
                            else "词典 + thulac"))
            lines.append("  理由：%s" % self.ner_info.get("reason", ""))
            lines.append("")
        if self.secret_files:
            lines.append("--- ⛔ 密级标识告警（含密件，禁止径直外发）---")
            lines.append(f"  本批有 {self.secret_files} 个文件检出密级标识：{self.secret_bars}")
            lines.append("  密级标记属合规红线，脱敏只清个人隐私、不改变文件密级。")
            lines.append("  含密件须按本单位保密制度履行定密/解密/审批流程后再处置；")
            lines.append("  本栏仅含固定类别名与计数，不含任何原文片段或位置。")
            lines.append("")
        if self.degraded_ocr:
            lines.append("--- ⚠ 资源受限提示（有图因内存不足降级识别，可能漏脱）---")
            lines.append(f"  本次有 {self.degraded_ocr} 张图因内存不足被迫降分辨率识别，")
            lines.append("  这些图上的小字可能未被识别。请核对原件，或在内存充裕的机器上重跑。")
            lines.append("")
        if self.degraded_ner:
            lines.append("--- ⚠ 识别能力降级提示（NER 后端运行时异常，可能漏脱）---")
            lines.append(f"  本次有 {self.degraded_ner} 个文本段的 NER 推理发生异常，")
            lines.append("  这些段已自动降级为规则与内置词典识别，人名/机构/地址等")
            lines.append("  依赖模型的类型可能未被识别。请重点人工核对，或修复环境后重跑。")
            lines.append("")
        if self.watermark_dropped:
            lines.append("--- ℹ 文本型水印处理（r115）---")
            lines.append(f"  本次从扫描件/图片的 OCR 输入中剔除 {self.watermark_dropped} 个"
                         "斜向重复文本型水印框，")
            lines.append("  水印文字不再混入正文参与识别（防假实体）。")
            lines.append("")
        if self.red_seal_recovered:
            lines.append("--- ℹ 红章遮盖文字恢复（J-0259）---")
            lines.append(f"  本次从扫描件/图片的红章区域恢复 {self.red_seal_recovered} 个"
                         "被红墨遮盖的文字框，")
            lines.append("  章下敏感信息已纳入识别与涂黑（红通道第二遍推理）。")
            lines.append("")
        if self.audit_structural_warn or self.audit_structural_err:
            lines.append("--- ⚠ PDF 取证级结构残留自检（r156 / r161 深化）---")
            lines.append("  以下 PDF 检出结构级残留（元数据 / XMP / 隐藏注释层 / 嵌入文件")
            lines.append("  / 增量更新 / AcroForm 表单值 / JavaScript 动作 / OCG 隐藏图层），")
            lines.append("  视觉黑块之外仍可能留存原文或可恢复对象，对外提供前请人工复核；")
            lines.append("  本栏仅含计数与固定标识，不含任何原文片段。")
            for r in self.results:
                if getattr(r, "audit_structural", ""):
                    lines.append(f"  {r.source}")
                    lines.append(f"    {r.audit_structural}")
                    bars = getattr(r, "audit_structural_bars", "")
                    if bars:
                        lines.append(f"    计数分布：{bars}")
            lines.append("")
        else:
            lines.append("--- PDF 取证级结构残留自检（r156 / r161 深化）---")
            lines.append("  全部 PDF 未检出结构级残留（无异常元数据 / XMP / 隐藏注释层 /")
            lines.append("  嵌入文件 / 增量更新 / 表单值 / 脚本动作 / OCG 图层），取证层面结构清洁。")
            lines.append("  嵌套 Form XObject 与字体子集（ToUnicode / MissingWidth）属正常排版产物，")
            lines.append("  已逐页遍历并只记录计数，不判为残留；计数见各文件「深层取证」行。")
            lines.append("")
        # r164：仅启用 public_doc 预设时追加口径说明；默认空串不改变报告字节。
        if self.compliance_note:
            lines.append(self.compliance_note.rstrip("\n"))
            lines.append("")
        lines.append("--- 产物性质（去标识化 / 匿名化口径）---")
        if self.strategy == "surname":
            lines.append("  本次策略：公示隐名（保留姓氏＋某）。姓名为多对一映射，")
            lines.append("  同姓不同名会合并为同一隐名，且未写入映射表，不可还原。")
        elif self.strategy == "mask":
            lines.append("  本次策略：等长遮罩。替换不可逆，但未做重识别风险评价。")
        elif self.strategy == "per_type":
            lines.append("  本次策略：按类型混合（以各类型配置为准）。")
        elif self.strategy == "placeholder":
            # r483 审计 P2：占位符此前落入「等长假名替换」分支，口径失真
            # （占位值不等长、版式跳动是该模式显式代价）。
            lines.append("  本次策略：类型占位符（人名1/地址1/电话1/机构1）。")
            lines.append("  占位值可凭映射表还原真实值；占位值与原文不等长，")
            lines.append("  版式会跳动（该模式的显式代价）。")
        elif self.write_mapping:
            lines.append("  本次策略：等长假名替换。映射表可还原真实值。")
        else:
            lines.append("  本次策略：等长假名替换。假名本可凭映射表还原，")
            lines.append("  但本次未生成映射表，故产物同样不可还原。")
        lines.append("  以上均属去标识化 / 假名化处理，不等于《个人信息保护法》")
        lines.append("  第 73 条意义上「无法识别且不能复原」的匿名化；产物仍可能")
        lines.append("  被关联识别，对外公示或提供前须人工复核并按本单位制度审批。")
        lines.append("  个人信息匿名化相关国家标准尚在制定 / 批准过程中，本声明不构成合规认定。")
        lines.append("")
        lines.append("--- 参考标准（仅引用，不构成合规认定）---")
        lines.append("  GB/T 45574-2025《数据安全技术 敏感个人信息处理安全要求》(2025-12-01 实施)")
        lines.append("  TC260-PG-20244A《网络安全标准实践指南——敏感个人信息识别指南》")
        lines.append("  本工具参考上述标准界定敏感个人信息范围与处理要求，不宣称符合或通过认证。")
        lines.append("")
        lines.append("--- 产物残留自检（写盘后只读复核）---")
        audited = (self.audit_pass + self.audit_residual + self.audit_suspect
                   + self.audit_skipped + self.audit_errors
                   + self.audit_no_text)
        if audited == 0:
            lines.append("  本次未执行（自检已关闭，或没有成功产出的文件）。")
        else:
            lines.append(
                f"  已检查 {audited} 个产物：通过 {self.audit_pass}、"
                f"高置信疑似残留 {self.audit_residual}、低置信疑似 {self.audit_suspect}、"
                f"无文本层 {self.audit_no_text}、跳过 {self.audit_skipped}、"
                f"抽取失败 {self.audit_errors}。")
            if self.audit_residual:
                lines.append(f"  ⚠ 有 {self.audit_residual} 个产物疑似仍含已替换原文，")
                lines.append("     请回到源文件逐页人工复核后再对外提供（自检只记数量，不写原文）。")
            if self.audit_errors:
                lines.append(f"  ⚠ 有 {self.audit_errors} 个产物文本抽取失败，自检未覆盖，")
                lines.append("     须人工打开确认；失败未静默按「通过」计。")
            lines.append("  短键 / 结构词保留 / 归一化拼接可能误报，低置信疑似只计数；")
            lines.append("  请以源文件人工复核为准，自检不替代人工审核。")
            lines.append("  覆盖 PDF / OOXML / OFD / TXT 的文本层（含元数据）；")
            lines.append("  图片与扫描页是像素涂黑，无文本层，不在自检范围；")
            lines.append("  overlay 模式底层文本按设计保留、raster 后可能无文本层可抽，")
            lines.append("  二者均记为跳过而非失败。自检命中不写原文、不改产物。")
        lines.append("")
        lines.append("--- 公示场景注意（对外公开时适用）---")
        lines.append("  1. 肖像 / 人脸：本工具提供可选的疑似人脸检测（默认关闭），")
        lines.append("     只定位不识别；含照片、人像的材料仍须人工逐页复核或面部打码。")
        lines.append("  2. 印章：可开启疑似红色印章计数提示（默认关、只提示不遮罩）；")
        lines.append("     公安机关印章或工作专用章仍须人工隐去。")
        lines.append("  3. 公示口径要求自然人姓名「保留姓氏、名字以某替代」，")
        lines.append("     可在脱敏策略中选择「公示隐名」；依法可公开项请自行甄别。")
        if self.write_mapping:
            lines.append("  4. 本报告含「原文 -> 替换值」节选，本身含敏感信息，")
            lines.append("     不得随脱敏稿一并外发；公开前须完成内部审核。")
        else:
            lines.append("  4. 本报告默认不含原文节选与映射表；公开前仍须完成内部审核。")
        lines.append("")
        if self.seal_regions:
            lines.append("--- ⚠ 疑似印章区域（仅提示，未改动图像）---")
            lines.append(f"  共检测到 {self.seal_regions} 处疑似红色印章区域；")
            lines.append("  颜色阈值检测会有误报，请人工核对后决定是否隐去。")
            lines.append("")
        if self.face_mode != "off":
            lines.append("--- ⚠ 疑似人脸区域（肖像）---")
            lines.append(f"  本次模式：{self.face_mode}；检测到疑似 {self.face_regions} 处，"
                         f"已像素级涂黑 {self.face_masked} 处。")
            lines.append("  仅检测定位、不做身份识别；结果为「疑似」，可能漏检也可能误报，")
            lines.append("  「0 处」不代表没有肖像。人脸框可能压在正文上，涂黑不可逆；")
            lines.append("  对外公示前必须人工逐页复核，并按本单位制度审批。")
            lines.append("")
        lines.append("--- 合规提醒 ---")
        lines.append("  1. 任何工具识别率都不是 100%，导出前请逐项人工复核。")
        if self.write_mapping:
            lines.append("  2. 映射表是还原的唯一凭据，请本机妥善保管；加密映射表丢失密码无法恢复。")
        else:
            lines.append("  2. 本次未生成映射表，脱敏稿不可还原；如需还原请运行前开启该选项。")
        lines.append("  3. 脱敏稿件对外提供须按本单位保密与案件管理制度执行。")
        lines.append("")
        # 重识别风险（准标识符组合）：基于本次批处理的实体类型分布给出等级与建议。
        risk = assess_reidentification_risk(self.stats)
        if risk:
            level, advice = risk
            lines.append("--- 重识别风险提醒（准标识符组合，NIST SP 800-188）---")
            lines.append(f"  风险等级：{level}")
            lines.append(f"  {advice}")
            lines.append("  说明：单字段脱敏≠已去标识；姓名/地址/出生日期等准标识符组合"
                         "可唯一锁定个人，请核对脱敏完整性与映射表保管。")
        return "\n".join(lines)


# ---------------------------------------------------------------- 输出规划


def out_root_for(src: str) -> str:
    """文件夹输入时的输出根目录：<源文件夹的父目录>/<源文件夹名>_脱敏。

    r80 变更：从「建在源文件夹**内**」改为「建在源文件夹**同级**（父目录下），
    避免脱敏产物和原件混在同一目录、也避免递归扫描时把刚生成的输出又吃进来。
    r176 变更：内部镜像子目录树的**每一个目录段与文件段**都加 _脱敏 后缀
    （根 A_脱敏 已带后缀，保持不变；见 plan()）。
    """
    src = src.rstrip(os.sep)
    parent = os.path.dirname(src) or "."
    name = os.path.basename(src) or "output"
    return os.path.join(parent, name + OUT_DIR_SUFFIX)


def _norm(value: str) -> str:
    """路径规整，便于比较（Windows 上统一分隔符与大小写）。"""
    return os.path.normcase(os.path.normpath(os.path.abspath(value)))


def out_name_for(filename: str, suffix: str = OUT_FILE_SUFFIX) -> str:
    """文件名加后缀：询问笔录.docx -> 询问笔录_脱敏.docx。

    r355：产物扩展名按 OUTPUT_EXT_MAP 映射（.msg -> .eml，重建为标准
    RFC822；查 batch_runner.find_output 同步识别该映射）。
    """
    stem, ext = os.path.splitext(filename)
    return stem + suffix + OUTPUT_EXT_MAP.get(ext.lower(), ext)


def _mapping_recall_segment(seg: str, mapping) -> str:
    """r007：文件名字号回收——「事先告知11肥料康荀」里的「康荀」是映射键
    「蓬莱市大辛店镇康荀农资经销处」的子串，规则通道认不出 2 字字号，
    文件名脱敏后仍留字号明文（r007 实测 18 个文件）。

    做法：建映射键的 2-gram 索引，找 seg 与某键的**最长公共子串**
    （≥2 字）；多个键命中同一段且替换片段不一致（「肥料」类通用词散布
    多键、假名片段各异）则视为歧义跳过——只替换唯一可辨的字号片段。
    假名等长（r198 起所有类型等长），按键内偏移取对应假名片段，保证
    与正文同源同假值。
    """
    if not seg or mapping is None:
        return seg
    try:
        entries = [(k[1], v, k[0]) for k, v in mapping.entries.items()
                   if len(k[1]) >= 3 and len(v) == len(k[1])
                   # r016：括号不成对的 ORG 键不回收（污染键——文件名括注
                   # 被 ORG 卷入所建，其 2-gram 会把「调查笔录」类结构词
                   # 误召回；与 engine._org_fragment_chunk 同款守卫）
                   and not (k[0] == "ORG"
                            and (k[1].count("(") != k[1].count(")")
                                 or k[1].count("（") != k[1].count("）")))]
    except Exception:
        return seg
    if not entries:
        return seg
    idx = {}
    for orig, fake, ktype in entries:
        for j in range(len(orig) - 1):
            idx.setdefault(orig[j:j + 2], []).append((orig, fake, j, ktype))
    # 每个候选片段（seg 区间）→ (替换片段, 源键) 集合
    span_reps = {}
    for i in range(len(seg) - 1):
        for orig, fake, j, ktype in idx.get(seg[i:i + 2], ()):
            a, b = i, j
            while a > 0 and b > 0 and seg[a - 1] == orig[b - 1]:
                a -= 1
                b -= 1
            c, d = i + 2, j + 2
            while c < len(seg) and d < len(orig) and seg[c] == orig[d]:
                c += 1
                d += 1
            if c - a >= 2:
                span_reps.setdefault((a, c), set()).add(
                    (fake[b:d], orig, ktype))
    if not span_reps:
        return seg
    # 最长且替换唯一可辨的片段。r462：一次收集全部唯一片段、按长度降序
    # 应用于互不重叠区间——原实现只换最长一个，双字号文件名（「康荀与妮丹」）
    # 会留第二个字号明文（半换半留，与 r007「消除半换半留」的目标相悖）。
    # 片段在替换前全部算好，不会在假名上二次匹配（假名也是 CJK，重跑会
    # 撞其他键的 2-gram 产生误回收）。
    # r016：唯一性判据细化——同源多键（长键包含短键，即同一实体的
    # 「纯字号」与「区划+字号」两种映射形态，如「梦汐超市」与
    # 「烟台市蓬莱区梦汐超市」对 seg 中「梦汐」各给「海河」与「某某」）
    # 取**最短键**的替换（纯字号假名，可读性最好）；仅异源歧义（不同实体
    # 共享 2-gram，如「XX超市」与「YY超市」共享「超市」）维持放弃。
    applied = []  # (a, c, rep)：互不重叠、各自唯一
    for (a, c), reps in sorted(span_reps.items(),
                               key=lambda kv: -(kv[0][1] - kv[0][0])):
        if len(reps) != 1:
            # r452 审计 P2：同长键并列必须全序决出——set 迭代序随
            # PYTHONHASHSEED 漂移，同一实体 ORG+ADDRESS 双键（「烟台支队」
            # 同文本两类型注册）的假名跨运行不一致（e2e digest 漂移根源）。
            # 类型偏好 ORG 优先（「支队/大队」是机构不是地址），再按键
            # 文本、假名字典序，保证任何运行同一选择。
            pairs = sorted(reps, key=lambda p: (len(p[1]),
                                                0 if p[2] == "ORG" else 1,
                                                p[1], p[0]))
            shortest = pairs[0]
            if not all(shortest[1] in p[1] for p in pairs):
                continue            # 异源歧义：不同实体共享片段，放弃
            rep = shortest[0]       # 同源：取最短键（纯字号）替换
        else:
            rep = next(iter(reps))[0]
        if any(a < cc and ac < c for ac, cc, _ in applied):
            continue
        applied.append((a, c, rep))
    if not applied:
        return seg
    applied.sort()
    out = []
    pos = 0
    for a, c, rep in applied:
        out.append(seg[pos:a])
        out.append(rep)
        pos = c
    out.append(seg[pos:])
    return "".join(out)


def _redact_name_segment(seg: str, engine, mapping, log=None) -> str:
    """r362：对文件名主体/目录段做实体脱敏，与正文共用 engine+mapping。

    用引擎识别 + 映射表生成假名，保证「文件名里的张三」与「正文里的张三」
    得到同一个假名（跨文件一致）。识别不到实体时原样返回。

    r416：失败不再静默——redact_filenames 默认 True 后，回退原名等于
    文件名明文外泄，必须显式让人工核查。
    r007：引擎识别之后叠加映射子串回收（_mapping_recall_segment）——
    文件名里的 2-4 字个体户字号（妮丹/康荀/英睿/禾瑞/友谊百货）没有
    行业后缀语境，规则认不出，但它们是正文映射键的子串。
    r016：括号是文件名的结构分隔符（「调查笔录(于瑞莲)」的括号=人物
    注记、「(9梦汐)事先告知」的括号=序号+字号），整段送引擎会把
    「笔录(于瑞莲」整体当 ORG（ORG 正则字符类含括号），替换后左括号
    丢失、右括号悬空。按括号切分，各子段独立脱敏再原样拼回括号。
    """
    if not seg:
        return seg
    import re as _re
    if _re.search(r"[()（）]", seg):
        parts = _re.split(r"([()（）])", seg)
        out = []
        for p in parts:
            if not p:
                continue
            if p in ("(", ")", "（", "）"):
                out.append(p)
            else:
                out.append(_redact_name_segment_core(p, engine, mapping, log))
        return "".join(out)
    return _redact_name_segment_core(seg, engine, mapping, log)


def _redact_name_segment_core(seg: str, engine, mapping, log=None) -> str:
    """括号切分后的无括号子段脱敏（_redact_name_segment 的实现体）。"""
    if not seg:
        return seg
    try:
        from .textnorm import FoldedText
        from .engine import apply_spans_to_chars
        folded = FoldedText(seg)
        spans = engine.find(folded, mapping)
        if not spans:
            recalled = _mapping_recall_segment(seg, mapping)
            if recalled != seg:
                return recalled
            return seg
        chars = list(seg)
        apply_spans_to_chars(
            folded, spans, chars,
            # r473：cfg 经 engine 代理取（_redact_name_segment_core 无 cfg
            # 参数；_ThreadSafeEngine 已代理 cfg 属性）。
            pad_equal_length=(getattr(getattr(engine, "cfg", None),
                                      "strategy", "") != "placeholder"))
        out = "".join(chars)
        if out == seg:
            out = _mapping_recall_segment(seg, mapping)
        return out
    except Exception as exc:
        if log:
            log(f"⚠ 文件名脱敏失败，已回退原名（请人工核查该文件名是否含敏感信息）："
                f"{seg!r}（{type(exc).__name__}: {exc})")
        return seg


def _redact_output_path(dst: str, root: str, engine, mapping, log=None) -> str:
    """r362：对输出路径的相对段（含文件名主体）逐段脱敏，保留扩展名与后缀。"""
    if not dst or not root:
        return dst
    rel = os.path.relpath(dst, root)
    parts = rel.split(os.sep)
    new_parts = []
    for i, part in enumerate(parts):
        if i == len(parts) - 1:
            stem, ext = os.path.splitext(part)
            # 保留末尾 _脱敏 后缀，只脱敏它之前的主体
            if stem.endswith(OUT_FILE_SUFFIX):
                core = stem[:-len(OUT_FILE_SUFFIX)]
                new_parts.append(_redact_name_segment(core, engine, mapping, log)
                                 + OUT_FILE_SUFFIX + ext)
            else:
                new_parts.append(_redact_name_segment(stem, engine, mapping, log) + ext)
        else:
            if part.endswith(OUT_DIR_SUFFIX):
                core = part[:-len(OUT_DIR_SUFFIX)]
                new_parts.append(_redact_name_segment(core, engine, mapping, log)
                                 + OUT_DIR_SUFFIX)
            else:
                new_parts.append(_redact_name_segment(part, engine, mapping, log))
    return os.path.join(root, *new_parts)


def collect_files(root: str, recursive: bool, exclude_dirs: Optional[Sequence[str]] = None):
    """遍历目录下的文件，跳过 exclude_dirs（用于排除输出目录）。

    额外跳过任何路径中含脱敏标记（OUT_DIR_SUFFIX / OUT_FILE_SUFFIX，即「_脱敏」）
    的文件/目录——既排除本批刚生成的输出，也排除源目录里**历史遗留**的已脱敏产物，
    否则会出现「二次脱敏」：引擎把上一轮假名（如某某市某某区农业农村局）当成原文再次
    识别、污染映射表，并让泄漏审计误报「真泄漏」（见 leak_check 审计结论）。
    正常源文件绝不会含「_脱敏」字样，故此排除零误伤。
    """
    exclude = {_norm(d) for d in (exclude_dirs or [])}
    # 跳过本工具自身的产物文件名（报告 / 映射表），避免把上一轮残留的
    # 脱敏报告（其正文充满假名）当成原文二次脱敏、污染映射表并误报泄漏。
    # r412：报告移到旁路「脱敏报告」目录后，该目录整层跳过（单文件输入时
    # 旁路目录就在输入树内，目录内文件名不是 REPORT_FILENAME 不会被名字
    # 规则覆盖）。
    _skip_names = {REPORT_FILENAME, MAPPING_FILENAME}
    found: List[str] = []
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if _norm(os.path.join(dirpath, d)) not in exclude
                           and OUT_DIR_SUFFIX not in d
                           and d != REPORT_DIRNAME]
            for fn in filenames:
                if OUT_FILE_SUFFIX in fn or fn in _skip_names:
                    continue
                found.append(os.path.join(dirpath, fn))
    else:
        for fn in os.listdir(root):
            p = os.path.join(root, fn)
            if os.path.isfile(p) and OUT_FILE_SUFFIX not in fn and fn not in _skip_names:
                found.append(p)
    return sorted(found)


def plan(inputs: Sequence[str], recursive: bool = True) -> List[Tuple[str, str, str]]:
    """
    规划输出。返回 [(源文件, 输出文件, 输出根), ...]。
    输出根决定一致性分组（同一输出根共用一个映射表）。

    输出位置（r80 变更，r176 强化）：
      * 单文件   D:\\案卷\\询问笔录.docx      ->  D:\\案卷\\询问笔录_脱敏.docx
                （保持原地，与源文件同目录）
      * 文件夹   D:\\案卷\\2026张三案          ->  D:\\案卷\\2026张三案_脱敏\\
                （建在**源文件夹同级**，即父目录下；内部完整镜像）
                D:\\案卷\\2026张三案\\附件\\照片1.jpg
                  ->  D:\\案卷\\2026张三案_脱敏\\附件_脱敏\\照片1_脱敏.jpg
                （r176：每个目录段与文件段都加 _脱敏 后缀）
    """
    pairs: List[Tuple[str, str, str]] = []
    for raw in inputs:
        src = os.path.abspath(raw)
        if os.path.isfile(src):
            # r416（P2）：单文件路径绕过了 collect_files 的「_脱敏」排除——
            # 用户手选已脱敏产物再跑一遍会把假名当原文二次脱敏、污染映射表
            # （目录路径有排除、单文件没有的不对称）。这里同样拒绝。
            if OUT_FILE_SUFFIX in os.path.basename(src):
                raise ValueError(
                    f"输入已是脱敏产物（文件名含「{OUT_FILE_SUFFIX}」），"
                    f"拒绝二次脱敏：{src}")
            # 单文件：输出在源文件同目录，命名为 `<名>_脱敏.<ext>`（r80：保持原地）
            parent = os.path.dirname(src)
            dst = os.path.join(parent, out_name_for(os.path.basename(src)))
            pairs.append((src, dst, parent))
        elif os.path.isdir(src):
            # 文件夹：输出根建在源文件夹**同级**（父目录下），根名加 _脱敏；
            # r176：内部镜像子目录树的**每个目录段与文件段**都加 _脱敏 后缀，
            # 结构与原文件夹完全一致（根 A_脱敏 已带后缀，保持不变）。
            root = out_root_for(src)
            for f in collect_files(src, recursive, exclude_dirs=[root]):
                rel = os.path.relpath(f, src)
                parts = rel.split(os.sep)
                new_parts = []
                for i, p in enumerate(parts):
                    if i == len(parts) - 1:
                        new_parts.append(out_name_for(p))     # 末段：文件
                    else:
                        new_parts.append(p + OUT_DIR_SUFFIX)  # 中间目录段
                dst = os.path.join(root, *new_parts)
                pairs.append((f, dst, root))
        else:
            if not os.path.exists(src):
                pairs.append((src, "", ""))
    return pairs


# ---------------------------------------------------------------- 执行


def _prescan_folded(src: str):
    """r013：两遍处理的预扫描文本块提取（只读，不写盘）。

    与主路径同粒度切块，使主遍 find() 的候选缓存按文本命中——预扫描付一次
    NER，主遍零重复推理。r451：覆盖面从 docx(document.xml)/doc/txt 扩到全部
    文本层廉价格式——并行主遍共享映射表，未覆盖格式的键只能在主遍建（先后
    不定），后建键无法回填先处理的同形值，under-mask 风险随并行回归；且
    docx 此前只扫 document.xml，页眉页脚/脚注批注的键同样时序裸奔。切块
    粒度逐格式对齐主遍（docx/xlsx/pptx 走 ooxml_text.collect_blocks，混合
    内容走 xml_text.iter_mixed_blocks），保证缓存键一致。PDF/图片/OFD/RTF
    仍走主遍原逻辑（非廉价抽取，r013 口径不变）；xlsx 数值单元格（r117，
    开关控制）与 pivotcache（单元格同文副本）不预扫。
    """
    from .textnorm import FoldedText

    low = src.lower()
    if low.endswith((".docx", ".wps", ".xlsx", ".xlsm", ".pptx",
                     ".odt", ".ods", ".odp")):
        # .wps 双态（r89）：OLE2 走 .doc 抽取，ZIP(WPS OOXML) 走 docx 抽取
        if low.endswith(".wps") and _sniff_is_ole(src):
            yield from _prescan_doc_runs(src, FoldedText)
        else:
            yield from _prescan_zip(src, low, FoldedText)
    elif low.endswith(".doc"):
        yield from _prescan_doc_runs(src, FoldedText)
    elif low.endswith((".txt", ".md")):
        with open(src, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        if text.strip():
            yield FoldedText(text)
    elif low.endswith(".csv"):
        with open(src, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        if text.strip():
            yield FoldedText(text)
    elif low.endswith((".db", ".sqlite", ".sqlite3")):
        pass  # SQLite 由列级脱敏处理，无纯文本预扫描
    elif low.endswith((".html", ".htm")):
        with open(src, "rb") as fh:
            data = fh.read()
        yield from _prescan_mixed_bytes(data, html=True, folded_cls=FoldedText)
    elif low.endswith(".eml"):
        with open(src, "rb") as fh:
            msg = message_from_binary_file(fh)
        yield from _prescan_mime(FoldedText, msg)
    elif low.endswith(".msg"):
        yield from _prescan_msg(src, FoldedText)
    elif low.endswith(".svg"):
        with open(src, "rb") as fh:
            data = fh.read()
        yield from _prescan_mixed_bytes(data, html=False, folded_cls=FoldedText,
                                        svg=True)
    elif low.endswith(".xml"):
        with open(src, "rb") as fh:
            data = fh.read()
        # 通用 XML：整树一块（与 xml_handler.redact_xml 的 block_tags=() 一致）
        yield from _prescan_mixed_bytes(data, html=False, folded_cls=FoldedText)


def _sniff_is_ole(src: str) -> bool:
    """读前 8 字节判断是否 OLE2 容器（与 formats._sniff_ole_or_zip 同口径）。"""
    try:
        with open(src, "rb") as fh:
            return fh.read(8)[:4] == b"\xd0\xcf\x11\xe0"
    except OSError:
        return False


def _prescan_doc_runs(src: str, folded_cls):
    """.doc / OLE .wps 预扫描：UTF-16 视图按 run 切块（r013 原逻辑）。"""
    from .formats import ole_handler as _oh
    with open(src, "rb") as fh:
        raw = fh.read()
    for text in _oh._utf16_views(raw):
        if not _oh._view_readable(text):
            continue
        for m in _oh._RUN_RE.finditer(text):
            run = m.group(0)
            if (any("一" <= ch <= "龥" for ch in run)
                    and _oh._texty_ratio(run, 0, len(run)) >= 0.50):
                yield folded_cls(run)
        break


def _prescan_zip(src: str, low: str, folded_cls):
    """ZIP 容器类预扫描：docx / wps(zip) / xlsx / pptx / odf，逐部件对齐主遍。"""
    import zipfile
    try:
        zf = zipfile.ZipFile(src)
    except Exception:
        return
    with zf:
        names = zf.namelist()
        if low.endswith((".docx", ".wps")):
            # 主遍：任意 .xml 部件过 _looks_like_wordprocessingml 即处理
            # （含页眉页脚/脚注/批注），预扫描须同口径全覆盖。
            from .formats.docx_handler import (
                BLOCK_TAGS, TEXT_TAGS, _looks_like_wordprocessingml)
            for name in names:
                if not name.lower().endswith(".xml"):
                    continue
                data = zf.read(name)
                if not _looks_like_wordprocessingml(data):
                    continue
                yield from _prescan_ooxml(data, TEXT_TAGS, BLOCK_TAGS, folded_cls)
        elif low.endswith((".xlsx", ".xlsm")):
            from .formats import xlsx_handler as _xh
            for name in names:
                nl = name.lower()
                if not nl.endswith(".xml"):
                    continue
                data = zf.read(name)
                if nl.startswith("xl/sharedstrings"):
                    yield from _prescan_ooxml(data, (_xh._T,), (_xh._SI,),
                                              folded_cls)
                elif (nl.startswith("xl/worksheets/")
                        or nl.startswith("xl/chartsheets/")):
                    yield from _prescan_sheet(data, folded_cls)
        elif low.endswith(".pptx"):
            from .formats.pptx_handler import (
                BLOCK_TAGS, TEXT_TAGS, _looks_like_presentationml)
            for name in names:
                if not name.lower().endswith(".xml"):
                    continue
                data = zf.read(name)
                if not _looks_like_presentationml(data):
                    continue
                yield from _prescan_ooxml(data, TEXT_TAGS, BLOCK_TAGS, folded_cls)
        else:  # odf：content.xml / styles.xml，混合内容按 p/h 块
            from .formats import odf_handler as _oh
            from .formats.xml_text import iter_mixed_blocks
            for name in names:
                if name.lower() not in ("content.xml", "styles.xml"):
                    continue
                data = zf.read(name)
                try:
                    root = _parse_xml(data)
                except Exception:
                    continue
                for joined in iter_mixed_blocks(
                        root, _oh.ODF_BLOCK_TAGS, _oh.ODF_SKIP_TAGS):
                    if joined.strip():
                        yield folded_cls(joined)


def _parse_xml(data: bytes):
    from lxml import etree
    parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
    return etree.fromstring(data, parser)


def _prescan_ooxml(data: bytes, text_tags, block_tags, folded_cls):
    """OOXML 部件预扫描：与 ooxml_text.process_xml 同块粒度，只读产出。"""
    from .formats.ooxml_text import collect_blocks
    try:
        root = _parse_xml(data)
    except Exception:
        return
    for els in collect_blocks(root, text_tags, block_tags):
        joined = "".join((e.text or "") for e in els)
        if joined.strip():
            yield folded_cls(joined)


def _prescan_sheet(data: bytes, folded_cls):
    """xlsx 工作表预扫描：内联块 + 公式 <f> + 字符串缓存 <v t="str">。"""
    from .formats import xlsx_handler as _xh
    from .formats.ooxml_text import collect_blocks
    try:
        root = _parse_xml(data)
    except Exception:
        return
    for els in collect_blocks(root, (_xh._T,), (_xh._IS,)):
        joined = "".join((e.text or "") for e in els)
        if joined.strip():
            yield folded_cls(joined)
    for tag in (_xh._F, "{%s}v" % _xh.S):
        for el in root.iter(tag):
            text = el.text
            if not text or not text.strip():
                continue
            if tag.endswith("}v") and el.get("t") != "str":
                continue
            yield folded_cls(text)


def _prescan_mixed_bytes(data: bytes, html: bool, folded_cls,
                         svg: bool = False):
    """混合内容（html/svg/通用xml）预扫描：与 redact_mixed_bytes 同块粒度。"""
    from .formats import html_handler as _hh
    from .formats import xml_handler as _xh2
    from .formats.xml_text import iter_mixed_blocks
    from lxml import etree
    try:
        if html:
            parser = etree.HTMLParser(encoding="utf-8")
            root = etree.fromstring(data, parser)
        else:
            root = _parse_xml(data)
    except Exception:
        return
    if svg:
        blocks = iter_mixed_blocks(root, _xh2.SVG_BLOCK_TAGS, _xh2.SVG_SKIP_TAGS)
    elif html:
        blocks = iter_mixed_blocks(root, _hh.HTML_BLOCK_TAGS, _hh.HTML_SKIP_TAGS)
    else:
        blocks = iter_mixed_blocks(root, (), ())
    for joined in blocks:
        if joined.strip():
            yield folded_cls(joined)


def _prescan_mime(folded_cls, msg):
    """EML/MSG 预扫描：头值逐个 + text/plain 整块 + text/html 混合块。"""
    from .formats.eml_handler import _EML_HEADER_TAGS
    for name in list(msg.keys()):
        if name.lower() not in _EML_HEADER_TAGS:
            continue
        val = msg.get(name, "")
        # 裸 8 位头是 Header 对象（与 eml_handler._redact_header_value 同修）
        if not isinstance(val, str):
            val = str(val)
        if val and val.strip():
            yield folded_cls(val)
    yield from _prescan_payload(folded_cls, msg)


def _prescan_payload(folded_cls, msg):
    if msg.is_multipart():
        for part in msg.get_payload():
            yield from _prescan_payload(folded_cls, part)
        return
    ctype = msg.get_content_type()
    charset = msg.get_content_charset() or "utf-8"
    raw = msg.get_payload(decode=True) or b""
    try:
        text = raw.decode(charset, errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")
    if ctype == "text/plain":
        if text.strip():
            yield folded_cls(text)
    elif ctype == "text/html":
        yield from _prescan_mixed_bytes(text.encode("utf-8"), html=True,
                                        folded_cls=folded_cls)


def _prescan_msg(src: str, folded_cls):
    """MSG 预扫描：重建 MIME 后复用 eml 抽取（只读，不写盘）。"""
    try:
        from .formats.cfb_reader import OleFile
        from .formats.msg_handler import _build_mime
        ole = OleFile(src)
        try:
            msg = _build_mime(ole, lambda _s: None)
        finally:
            ole.close()
        yield from _prescan_mime(folded_cls, msg)
    except Exception:
        return


def _dispatch(src: str, dst: str, engine, mapping, cfg, log,
              page_progress=None, cancel=None) -> FileResult:
    """按类型分发到具体处理器。

    Args:
        src/dst: 源/目标路径。
        engine/mapping/cfg/log: 引擎、映射表、配置、日志回调。
        page_progress: 可选逐页进度回调（仅 PDF 使用），签名见 redact_pdf。
        cancel: 可选取消回调（r111）。目前仅 redact_pdf 接收——PDF 是唯一
            单文件耗时常达分钟级的类型，页边界中断粒度足够；docx/图片等
            秒级类型靠「提交前撤回 + 文件边界」即可。若处理器抛
            CancelledByUser，本函数将其转成「已取消」（skipped，未产出），
            不计为失败。
    """
    from .formats import docx_handler, image_handler, ole_handler
    from .formats import (csv_handler, eml_handler, html_handler, msg_handler,
                          odf_handler, ofd_handler,
                          pdf_handler, pptx_handler, rtf_handler,
                          txt_handler, xlsx_handler, xml_handler)
    # r682：sqlite_handler 依赖 stdlib sqlite3，打包环境可能缺失——formats 侧
    # 已容错跳过绑定，此处 getattr 安全取值。
    from . import formats as _formats_mod
    sqlite_handler = getattr(_formats_mod, "sqlite_handler", None)
    from .formats import CancelledByUser, FileResult, classify

    kind = classify(src)
    res = FileResult(source=src, output=dst)

    # r80：忽略图片 / 忽略 PDF 开关——直接跳过，不脱敏也不报错，
    # 视作「用户主动排除」，在备注里记一笔便于回溯。
    if kind == "image" and getattr(cfg, "skip_images", False):
        res.skipped = True
        res.notes.append("已按设置忽略图片文件")
        return res
    if kind == "ofd" and getattr(cfg, "skip_ofd", False):
        res.skipped = True
        res.notes.append("按设置忽略 OFD 文件")
        return res
    if kind == "pdf" and getattr(cfg, "skip_pdf", False):
        res.skipped = True
        res.notes.append("已按设置忽略 PDF 文件")
        return res

    if kind == "unknown":
        res.skipped = True
        res.notes.append("不支持的文件类型")
        return res

    try:
        if kind == "word_zip":
            res.replaced = docx_handler.redact_docx(src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "word_ole":
            # 2026-12-18 用户令「强制转 docx」：Linux 无 COM，用 ole_to_docx
            # 纯 Python 重建 docx 后交 docx 管线——文本走 process_xml、内嵌
            # 图片走 image_handler OCR 涂黑（等长替换路径无法脱敏图片）。
            # 重建失败才回退既有字节码等长替换；Windows COM 路径完全不变。
            _linux_rebuilt = False
            if os.name != "nt":
                from .formats import ole_to_docx
                _tmp_rebuild = dst + ".rebuild.docx"
                if ole_to_docx.convert(src, _tmp_rebuild, log):
                    try:
                        # 中间 docx 含原文，必须在同流程内脱敏落位，绝不外发。
                        res.replaced = docx_handler.redact_docx(
                            _tmp_rebuild, dst, engine, mapping, cfg, log)
                        res.ok = True
                        res.output = dst
                        res.notes.append(
                            "Linux 纯 Python 重建 docx 处理（文本脱敏 + 内嵌图片 OCR 涂黑）")
                        _linux_rebuilt = True
                    finally:
                        try:
                            if os.path.isfile(_tmp_rebuild):
                                os.remove(_tmp_rebuild)
                        except OSError as exc:
                            res.notes.append(
                                f"中间 docx 清理失败：{os.path.basename(_tmp_rebuild)}（{exc}）")
            if not _linux_rebuilt:
                if cfg.use_com and ole_handler.try_com_convert(src, dst + ".tmp.docx", log):
                    tmp_docx = dst + ".tmp.docx"
                    tmp_out = dst + ".tmp2.docx"
                    try:
                        n = docx_handler.redact_docx(
                            tmp_docx, tmp_out, engine, mapping, cfg, log)
                        if getattr(cfg, "doc_keep_legacy", False):
                            # r535 原路径保留：用户要求输出 .doc 原格式时，转回
                            # OLE .doc（dst 名随 OUTPUT_EXT_MAP 是 .docx，此处
                            # 换 .doc 后缀，产物名实一致）。
                            dst_doc = os.path.splitext(dst)[0] + ".doc"
                            if ole_handler.try_com_convert_back(tmp_out, dst_doc, log):
                                res.replaced = n
                                res.ok = True
                                res.output = dst_doc
                                res.notes.append("经本机 WPS/Word 转换处理（保留 .doc 原格式）")
                            else:
                                os.replace(tmp_out, dst)
                                res.replaced = n
                                res.ok = True
                                res.notes.append(
                                    "转回 .doc 失败，已输出 .docx 内容")
                        else:
                            # r535 默认：产物保留现代 .docx 格式（dst 已随
                            # OUTPUT_EXT_MAP 映射为 .docx，直接落位，不再转回
                            # 旧格式二次有损转换）。
                            os.replace(tmp_out, dst)
                            res.replaced = n
                            res.ok = True
                            res.notes.append("经本机 WPS/Word 转换处理，已输出 .docx")
                    finally:
                        # r94：异常路径也必须清理。tmp_docx 是转换后的原始
                        # .docx，含未脱敏原文，残留会污染输出目录并泄露原文。
                        for p in (tmp_docx, tmp_out):
                            try:
                                if os.path.isfile(p):
                                    os.remove(p)
                            except OSError as exc:
                                res.notes.append(
                                    f"临时文件清理失败：{os.path.basename(p)}（{exc}）")
                else:
                    # r612：.doc 默认已走 COM 转换→docx 路径；本机无 WPS/Word
                    # 回退 OLE 字节码时，apply_spans_to_chars 默认
                    # pad_equal_length=True 会把占位值等长补齐（截断/填＊），
                    # OLE 偏移表不受影响——故占位符模式**不再 fail-closed**。
                    # 代价：该回退分支的占位值可能被截断（如「人名1」→「人＊」），
                    # 可读性下降但产物可交付、结构安全；note 明确告知。
                    # r535：本机无 WPS/Word（或转换超时）回退字节码等长替换——
                    # 产物是 OLE .doc 内容，dst 名随映射表是 .docx，改名 .doc
                    # 保持名实一致；res.output 同步指向实际产物（r443 outputs
                    # 登记与 find_output 回退链均按实际落点识别）。
                    dst_ole = os.path.splitext(dst)[0] + ".doc"
                    n, notes = ole_handler.redact_ole(src, dst_ole, engine, mapping,
                                                      cfg, log)
                    res.replaced = n
                    res.notes.extend(notes)
                    if getattr(cfg, "strategy", "") == "placeholder":
                        res.notes.append(
                            "本机无 WPS/Word，.doc 走等长字节码回退；"
                            "占位符值已按原文长度补齐（可能被截断），如需完整"
                            "占位形态请先转存 .docx 或启用 WPS/Word 转换")
                    res.ok = True
                    res.output = dst_ole
        elif kind == "sheet":
            # .xlsx 走 XML 直改；.xlsm 含宏，保留宏部件（vbaProject）不处理
            res.replaced = xlsx_handler.redact_xlsx(src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "pdf":
            n, notes = pdf_handler.redact_pdf(
                src, dst, engine, mapping, cfg, log,
                page_progress=page_progress, cancel=cancel)
            res.replaced = n
            res.notes.extend(notes)
            res.ok = True
        elif kind == "image":
            n, notes = image_handler.redact_image(src, dst, engine, mapping, cfg, log)
            res.replaced = n
            res.notes.extend(notes)
            res.ok = True
        elif kind == "ofd":
            # r89：OFD（GB/T 33190-2016 版式文档）——原地等长替换，
            # 字符数不变故版式与坐标不变；无文本层（扫描件）会替换 0 处。
            # r473：占位符模式不等长，破坏版式坐标，fail-closed。
            if getattr(cfg, "strategy", "") == "placeholder":
                raise ValueError(
                    f"占位符替换模式不支持 OFD 版式文档（不等长会破坏坐标）："
                    f"{os.path.basename(src)}；请改用假名/遮罩策略")
            res.replaced = ofd_handler.redact_ofd(
                src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "text":
            n, notes = txt_handler.redact_text(src, dst, engine, mapping, cfg, log)
            res.replaced = n
            res.notes.extend(notes)
            res.ok = True
        elif kind == "csv":
            n, notes = csv_handler.redact_csv(src, dst, engine, mapping, cfg, log)
            res.replaced = n
            res.notes.extend(notes)
            res.ok = True
        elif kind == "sqlite":
            # r682：依赖缺失时单文件降级（可见失败，不整批零产出）
            if sqlite_handler is None:
                res.ok = False
                res.notes.append("sqlite 格式不可用：sqlite3 依赖缺失（打包环境常见），跳过")
            else:
                n, notes = sqlite_handler.redact_sqlite(src, dst, engine, mapping, cfg, log)
                res.replaced = n
                res.notes.extend(notes)
                res.ok = True
        elif kind == "rtf":
            # r175 #359：RTF 富文本（复用 rich_text.redact_rich_rtf 成熟脱敏器，
            # 控制字/分组结构保留，仅脱文本跑）。
            n, notes = rtf_handler.redact_rtf(src, dst, engine, mapping, cfg, log)
            res.replaced = n
            res.notes.extend(notes)
            res.ok = True
        elif kind == "presentation":
            # r176：PPTX（OOXML 演示文稿）——文本层 ppt/* 的 a:t 复用 ooxml_text
            # 等长替换（slides/layouts/masters/notesSlides），图片层 ppt/media/*
            # 复用 image_handler 像素涂黑；包结构不变，版式不跳。
            res.replaced = pptx_handler.redact_pptx(
                src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "opendocument":
            # r176：OpenDocument（ODT/ODS/ODP，ZIP+XML）——文本层 content.xml/
            # styles.xml 复用 xml_text 混合内容核心（跨 <text:span> 且用 .tail 衔接），
            # 图片层 Pictures/* 复用 image_handler 像素涂黑，meta.xml 按 clean_metadata
            # 清空作者；包结构不变，版式不跳。
            res.replaced = odf_handler.redact_odf(
                src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "html":
            # r176：HTML/HTM——可见文本跨元素且用 .tail 衔接，复用 xml_text 混合内容
            # 核心；script/style 子树排除（不脱 JS/CSS）。
            res.replaced = html_handler.redact_html(
                src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "eml":
            # r176：EML 邮件（RFC822+MIME）——标准库 email 解析，正文 text/plain +
            # text/html 跑引擎，附件原样保留，邮件头显示名与地址本地名一并脱敏。
            res.replaced = eml_handler.redact_eml(
                src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "msg":
            # r355（Z-0048）：MSG（Outlook OLE 邮件）—— 只读 CFB 解析抽属性流，
            # 重建标准 MIME 复用 eml 管道；产物为 .eml（dst 已按映射改名）。
            res.replaced = msg_handler.redact_msg(
                src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "svg":
            # r176：SVG 矢量图——<text>/<tspan> 文本复用 xml_text 混合内容核心，
            # script 子树排除；纯 XML，无容器。
            res.replaced = xml_handler.redact_svg(
                src, dst, engine, mapping, cfg, log)
            res.ok = True
        elif kind == "xml":
            # r176：通用 XML——整棵树作为一块按文档顺序拼接识别；纯 XML，无容器。
            res.replaced = xml_handler.redact_xml(
                src, dst, engine, mapping, cfg, log)
            res.ok = True

        # r146：脱敏产物溯源水印（默认关——零产物变化，显式开启才注入）
        if res.ok and getattr(cfg, "watermark", False) and dst and os.path.isfile(dst):
            try:
                from .watermark import generate_watermark_id, inject_watermark
                wm_id = generate_watermark_id(mapping)
                with open(dst, "rb") as fh:
                    data = fh.read()
                data = inject_watermark(data, wm_id, kind)
                with open(dst, "wb") as fh:
                    fh.write(data)
                res.notes.append(f"已注入溯源水印 {wm_id}")
            except Exception:
                pass  # 水印注入失败不影响脱敏产物
    except CancelledByUser:
        # r111：运行中文件被用户取消——处理器已在页边界抛出，dst 未写盘。
        # 记为 skipped（未产出），不计失败，不掩盖错误。
        res.ok = True
        res.skipped = True
        res.notes.append("已取消（用户中止），未产出文件")
        _discard_partial_output(dst, res)
        return res
    except Exception as exc:
        res.ok = False
        res.notes.append(f"{type(exc).__name__}: {exc}")
        # r440：处理器半途失败时 dst 可能已残留「半截产物」——zip 容器类
        # handler（docx/xlsx/pptx/odf）边读边写，崩在中间时未处理的部件
        # 仍是明文 PII，且文件名与正常产物一致，极易被当脱敏稿误用（泄密）。
        # r94 对 OLE 转换临时文件有同款清理先例，此处对 dst 统一兜底：
        # 失败文件不保留任何产物。
        _discard_partial_output(dst, res)

    return res


def _discard_partial_output(dst: str, res: "FileResult") -> None:
    """r440：删除半途失败残留的半截产物，防止未脱敏内容被误用。"""
    try:
        if dst and os.path.isfile(dst):
            os.remove(dst)
            res.notes.append("已清理半截产物（该文件处理失败，勿用未脱敏内容）")
    except OSError as exc:
        res.notes.append(f"半截产物清理失败：{os.path.basename(dst)}（{exc}）")


# ---------------------------------------------------------------- 并行支持
#
# 文件级并行（r64）：同一「输出根」下的文件共享一个映射表，必须保证
# 「同原文 -> 同假名」跨文件一致，且**假名分配顺序在不同运行 / 分片 / 进程内
# 三路径间必须完全一致**（r174 补强：否则分片产物与进程内产物字节不一致，
# 被 test_r174 捕获）。检测（candidates/arbitrate）是纯函数、不依赖映射状态，
# 因此 spans 与并行与否无关；但 engine.find 会写入 mapping / pseudo._used /
# stats / detected / review。把 find 用一把锁串行化（线程安全），并用
# _ThreadSafeEngine 的「提交闸门」强制 find 的映射写按文件规范排序严格串行
# 提交；OCR（session.run 释放 GIL）在锁外真正并行，仅映射写被序列化，开销
# 可忽略，且不改变任何派生算法与 seq 取值（默认链路逐字节不变红线保持）。

class _ThreadSafeEngine:
    """把 RedactionEngine.find 串行化，使共享同一映射表的并发文件处理安全。

    r174：除线程安全外，额外用「提交闸门」保证映射写按文件规范排序下标严格
    串行提交，消除并行下假名分配顺序的非确定性（详见模块级 _COMMIT_INDEX
    注释）。OCR 仍在锁外并行，仅 find 的映射写被闸门序列化。
    """

    def __init__(self, engine: "RedactionEngine"):
        self._engine = engine
        self._lock = threading.Lock()
        # 提交闸门：_owner 为当前持有提交权（已 claim）的文件下标；
        # _next 为下一个允许 claim 的文件下标（从 0 起，与规范排序一致）。
        # r359：_finished 记录「提前完成但尚未轮到」的文件下标——乱序完成
        # （如跳过文件瞬间结束）时不再抛异常卡死 _next，而是等轮到时跳过。
        self._gate = threading.Condition()
        self._owner = None
        self._next = 0
        self._finished = set()

    def find(self, folded, mapping):
        idx = _COMMIT_INDEX.get(None)
        if idx is None:
            # 非闸门模式（如非 _process_one 上下文的调用）：仅做线程安全保护。
            with self._lock:
                return self._engine.find(folded, mapping)
        # 闸门模式：等待轮到本文件下标，claim 后释放闸门（不长期持锁），
        # 真正的引擎 find 在 _lock 下执行（OCR 已在 handler 锁外完成）。
        # 同一文件多次 find 时 _owner==idx，直接放行（保持该文件内提交连续）。
        with self._gate:
            # 等待轮到本文件下标。等待中若发现 _next 落在「已提前完成」的
            # 下标上，主动推进跳过它——避免"提前完成的下标不是当前 _next"
            # 时没有任何 release 来触发 _advance，导致后续永久 wait。
            while self._next != idx and self._owner != idx:
                if self._next in self._finished:
                    self._finished.discard(self._next)
                    self._next += 1
                    self._gate.notify_all()
                    continue
                self._gate.wait()
            if self._owner is None:
                self._owner = idx
        with self._lock:
            return self._engine.find(folded, mapping)

    def candidates(self, folded, cfg=None, profile_tag=None):
        # r012：OLE（.doc/.wps）泄露自检走只读 candidates（带 LRU 缓存），
        # 此前未代理导致多文件并行时 _ThreadSafeEngine 无此属性——
        # 所有 .doc 在并行批里必然失败（单文件不并行故未暴露）。
        # 只读不写映射，走 _lock 串行化即可（不占提交闸门）。
        with self._lock:
            return self._engine.candidates(folded, cfg, profile_tag)

    @property
    def cfg(self):
        # r473：占位符模式在 handler 里读 engine.cfg.strategy 判断是否
        # 等长重建——未代理导致多文件并行时 AttributeError（r012 同款
        # 教训：单文件串行不暴露，并行批全炸）。只读透传，无锁需求。
        return self._engine.cfg

    def release_file(self, idx: int) -> None:
        """文件处理完毕（无论是否真正调用过 find）释放其提交权，放行下一文件。

        必须放在 _process_one 的 finally 中调用，避免任一文件异常导致闸门死锁。
        r359：允许乱序完成——跳过/异常文件可能比前面的文件先结束。提前完成的
        下标记入 _finished，等 _next 推进到它时自动跳过；若在该文件尚未 claim
        时收到 release，则直接推进 _next。彻底消除「乱序 release 抛异常 → _next
        卡死 → 后续文件永久 wait」的死锁（test_r119 C 组实测捕获）。
        """
        with self._gate:
            # 推进 _next：跨过所有「已完成且未 claim」的下标。
            def _advance(cur: int) -> int:
                nxt = cur
                while nxt in self._finished:
                    self._finished.discard(nxt)
                    nxt += 1
                return nxt

            if self._owner == idx:
                self._owner = None
                self._next = _advance(idx + 1)
            elif self._next == idx:
                # 该文件全程未进入 find（跳过 / 无实体），直接放行。
                self._next = _advance(idx + 1)
            elif idx < self._next:
                # 已推进过（重复 release）：幂等忽略。
                pass
            else:
                # 乱序完成：记录，轮到它时由 _advance 跳过。
                self._finished.add(idx)
            self._gate.notify_all()

    # 报告阶段只读访问底层引擎的累计状态（find 已串行化，故无竞争）
    @property
    def stats(self):
        return self._engine.stats

    @property
    def detected(self):
        return self._engine.detected

    @property
    def review(self):
        return self._engine.review

    @property
    def suspect(self):
        return self._engine.suspect


def _default_workers() -> int:
    """默认文件级并发数（r110 起按机器分档，不再对所有机器一律封顶 3）。

    ・4 核及以下：``min(cpu, 3)``——与 r66 起的口径**逐字不变**（4 核机上 W=3 为
      实测最优；W=4 因 GIL 争用 + ORT 超订反而 26s→52s）。本档同时是默认产物
      逐字节不变红线的基线档：``_apply_ort_thread_tuning`` 的 intra = cpu//workers
      在此档与历史完全一致（4//3 = 1）。
    ・更多核：OCR 推理（onnxruntime）释放 GIL，文件级并行是多核机器上的主要
      吞吐杠杆；按物理内存分档 8 / 12 封顶，为在途文档树与并发 OCR 会话留出
      内存余量。Windows 用 GlobalMemoryStatusEx 探测，探测失败按 16GB 归档。
    用户仍可用 ``max_workers`` 显式覆盖（含传 1 走纯串行）。
    """
    cpu = os.cpu_count() or 1
    if cpu <= 4:
        from .cpu_tier import scale_workers

        return scale_workers(min(cpu, 3))
    total_gb = 16.0
    try:
        import ctypes

        class _MEMSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        stat = _MEMSTATUSEX()
        stat.dwLength = ctypes.sizeof(stat)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        total_gb = stat.ullTotalPhys / (2**30)
    except Exception:
        pass
    from .cpu_tier import scale_workers

    return scale_workers(min(cpu, 8 if total_gb <= 16 else 12))


def _apply_ort_thread_tuning(workers: int) -> None:
    """限制 ORT 单会话 intra-op 线程，避免并行 OCR 抢占全部 CPU 反而变慢。

    设 intra = max(1, 核数 // workers)：N 个 OCR 并发、每个用 intra 核，
    总占用约 N*intra ≈ 核数，既并行又不过量订阅。可通过环境变量
    RCS_ORT_INTRA 强制指定（含 0 表示不调，走 ORT 默认）。
    """
    env = os.environ.get("RCS_ORT_INTRA", "")
    if env != "":
        intra = int(env)
        if intra <= 0:
            return
    else:
        intra = max(1, (os.cpu_count() or 1) // max(1, workers))
    try:
        os.environ["OMP_NUM_THREADS"] = str(intra)
        os.environ["MKL_NUM_THREADS"] = str(intra)
    except Exception:
        pass
    try:
        import onnxruntime as ort
        if hasattr(ort, "set_default_intra_op_num_threads"):
            ort.set_default_intra_op_num_threads(intra)
    except Exception:
        pass


def run(inputs: Sequence[str], cfg: RedactConfig,
        log: Optional[Callable[[str], None]] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        mapping_path: Optional[str] = None,
        cancel: Optional[Callable[[], bool]] = None,
        max_workers: Optional[int] = None,
        page_progress_callback: Optional[Callable[[int, int, str], None]] = None,
        mapping_override: Optional["MappingStore"] = None,
        out_root_override: Optional[str] = None) -> BatchReport:
    """执行批处理。

    Args:
        mapping_override: r102 复核台专用。传入一个已按人工决策改写过值的
            MappingStore，直接作为本输出根的唯一映射（不再新建、也不从
            mapping_path 载入）。引擎 find() 经 get_or_create 拿到改写后的值
            作替换串——实现「授权回填=值设为原文 / 改假名=设自定义值」，
            且全程不触碰白名单，无子串误伤。
        out_root_override: 把所有产物的输出根重定向到该目录（内部镜像子目录
            树），用于把「复核稿」写到 ``<输出根>_复核/`` 而不破坏原脱敏稿。
            不传则行为与原版完全一致。
    """
    global _LOG_PATH
    # r436：engine/formats 惰性导入（见模块头注释）——首次脱敏才加载。
    from .engine import RedactionEngine
    from .formats import FileResult
    # r94：每次批处理重置日志路径缓存，保证「一次运行一个日志文件」。
    with _LOG_LOCK:
        _LOG_PATH = None
    # r87：每次批处理开始时清零 OCR 降级计数（跨次运行不得累积）
    try:
        from .formats import ocr as _ocr_mod
        _ocr_mod.reset_degraded()
    except Exception:
        pass
    # r115：清零水印剔除计数
    try:
        from .formats import ocr as _ocr_mod
        _ocr_mod.reset_watermark()
    except Exception:
        pass
    # J-0259：清零红章恢复计数
    try:
        from .formats import ocr as _ocr_mod
        _ocr_mod.reset_red_seal()
    except Exception:
        pass
    # r239：每批次清零 NER 降级计数（跨次运行不得累积）
    try:
        from . import engine as _engine_mod
        _engine_mod.reset_ner_degraded()
    except Exception:
        pass
    # r334：任务级随机盐——本任务首次进入时生成一个，写回 cfg 以便跨文件、
    # 跨子进程分片共用（asdict(cfg) 经 --config-json 透传）。子进程已带盐则不覆盖。
    # 这样批内「同原文同假名」不变，批间假名不同，防映射表被长期反推。
    if not cfg.session_salt:
        import secrets as _secrets
        # r341：关闭批次随机化 → 明确无盐（""），退回 r201 确定性派生；
        # 开启时可选环境变量 ZOUMALOU_SESSION_SALT 供跨任务对照固定盐。
        if getattr(cfg, "pseudonym_randomize", True):
            cfg.session_salt = (os.environ.get("ZOUMALOU_SESSION_SALT")
                                or _secrets.token_hex(16))
        else:
            cfg.session_salt = ""

    # r335：映射表含「原文→假名」全量对应，是可重识别的核心敏感资产。
    # 用户拍板：落盘必须设密码，空则拒绝——杜绝无密码明文 .map 与报告原文节选。
    # 默认 write_mapping=False 不受影响；复核台强制 True，同样须提供密码。
    if ((bool(getattr(cfg, "write_mapping", False)) or bool(mapping_path)
         or bool(mapping_override))
            and not getattr(cfg, "password", "")):
        raise ValueError(
            "生成映射表必须设置密码：映射表含原文与假名的对应关系，"
            "无密码将以明文落盘。请填写映射表密码，或关闭「生成映射表」。")
    # r339：设了密码还要满足强度规则（≥8 位、字母+数字），防止弱密码被离线爆破。
    if (bool(getattr(cfg, "write_mapping", False)) or bool(mapping_path)
            or bool(mapping_override)):
        from .mapping import validate_password
        _pw_err = validate_password(getattr(cfg, "password", ""))
        if _pw_err:
            raise ValueError("映射表密码不合格：%s。" % _pw_err)

    def _log(msg: str) -> None:
        if log:
            # 每条脱敏进度/日志都带「自批处理开始的耗时」，便于逐条追溯时间线
            _el = time.time() - report.started
            log(f"[{_el:7.2f}s] {msg}")
        _append_log_file(msg)

    report = BatchReport(started=time.time())
    # r136：公式变形需要识别金额与日期（两者默认都是可选实体）。
    # 只在开关开启时派生一份局部 cfg 视图，不改 DEFAULT_ENABLED，也不
    # 影响调用方持有的 cfg 对象；默认关时完全不进入此分支。
    if getattr(cfg, "formula_transform", False):
        from dataclasses import replace as _dc_replace

        extra = [t for t in ("AMOUNT", "DATE") if t not in cfg.enabled]
        if extra:
            cfg = _dc_replace(cfg, enabled=list(cfg.enabled) + extra)
    # r107：强制脱敏词库生效词数（清洗后口径，与引擎构造时的口径一致；
    # 默认 0 → 报告不显示该节，默认链路报告改动为零）。
    from . import wordlist as _wordlist_mod

    report.blacklist_words = len(
        _wordlist_mod.prepare(getattr(cfg, "blacklist", None) or ()))
    # r93：默认不落盘映射表、不写报告原文节选。内存 MappingStore 仍保留，
    # 用于跨文件一致性（同原文 -> 同假名），识别层与 spans 零变化。
    # 显式传入 mapping_path（沿用历史映射）视为用户已表达还原意图，照旧写出。
    should_write = (bool(getattr(cfg, "write_mapping", False))
                    or bool(mapping_path) or bool(mapping_override))
    report.write_mapping = should_write
    pairs = plan(inputs, cfg.recursive)
    # r102：复核台把产物重定向到独立的「_复核」输出根，避免覆盖原脱敏稿。
    # 仅改写 (src, dst, root) 三元组的输出侧，源与分组逻辑不变。
    if out_root_override:
        ov = os.path.abspath(out_root_override)
        try:
            os.makedirs(ov, exist_ok=True)
        except OSError:
            pass
        rewritten = []
        for src, dst, root in pairs:
            if root:
                rel = os.path.relpath(dst, root)
            else:
                rel = os.path.basename(dst)
            rewritten.append((src, os.path.join(ov, rel), ov))
        pairs = rewritten
    per_group: Dict[str, BatchReport] = {}

    # 按输出根分组
    groups: Dict[str, List[Tuple[str, str]]] = {}
    for src, dst, root in pairs:
        if not src or not os.path.isfile(src):
            r = FileResult(source=src)
            r.skipped = True
            r.notes.append("路径不存在或不是文件")
            report.results.append(r)
            continue
        groups.setdefault(root, []).append((src, dst))

    total_files = sum(len(v) for v in groups.values())
    done = 0
    for root, items in groups.items():
        # 每个输出根一份映射表 —— 同一案件全卷一致
        if mapping_override is not None:
            # r102：直接使用改写后的映射（深拷贝以免外部对象被重跑污染）。
            mapping = copy.deepcopy(mapping_override)
        elif mapping_path and os.path.isfile(mapping_path):
            try:
                mapping = MappingStore.load(mapping_path, cfg.password)
                _log(f"已载入历史映射表：{mapping_path}（{len(mapping)} 条）")
            except Exception as exc:
                # r416：静默改用新建会让「沿用历史编号」的意图无声落空，
                # 全批假名体系更换——必须显著告警让人工决断（重试/换表）。
                _log(f"⚠ 历史映射表载入失败，本批已改用全新映射表（假名编号"
                     f"将与历史批次不一致）：{mapping_path}（{exc}）")
                mapping = MappingStore(cfg.password, cfg.session_salt)
        else:
            if mapping_path:
                _log(f"⚠ 指定的映射表不存在：{mapping_path}——本批已改用全新"
                     f"映射表（假名编号将与历史批次不一致）")
            mapping = MappingStore(cfg.password, cfg.session_salt)

        ner = None
        if cfg.use_ner != "off":
            try:
                from . import ner as ner_mod

                ner = ner_mod.get_ner(cfg.use_ner, logger=_log)
            except Exception as exc:
                _log(f"NER 初始化失败，仅用规则识别：{exc}")

        # r136：按「输出根 + 本批次输入相对路径清单」确定性派生公式种子，
        # 同输入可复现、不同案卷系数不同；不含任何原文。默认关时不计算。
        formula_seed = ""
        if getattr(cfg, "formula_transform", False):
            base = os.path.abspath(root or "")
            rels = sorted(
                os.path.relpath(src, root) if root else os.path.basename(src)
                for src, _ in items)
            formula_seed = base + "|" + "|".join(rels)
        engine = RedactionEngine(cfg, ner=ner, logger=_log,
                                 formula_seed=formula_seed)
        grp = BatchReport(started=report.started)
        grp.groups = [root]

        # J-0309（r922）：密级标识入口检测。含密件默认只告警（记入报告，
        # 不参与替换、零明文）；cfg.block_secret=True 时从本组剔除，不预扫描、
        # 不建映射、不写产物——防密件静默脱敏后随稿外流。
        try:
            from .secret_marker import detect_secret_markers as _dsm
        except Exception:
            _dsm = None
        secret_tally: Dict[str, int] = {}
        secret_file_count = 0
        blocked_files = set()
        if _dsm is not None:
            for src, _dst in items:
                try:
                    _hits = {}
                    for folded in _prescan_folded(src):
                        for _cat, _n in _dsm(folded.folded).items():
                            _hits[_cat] = _hits.get(_cat, 0) + _n
                    if _hits:
                        secret_file_count += 1
                        for _cat, _n in _hits.items():
                            secret_tally[_cat] = secret_tally.get(_cat, 0) + _n
                        if getattr(cfg, "block_secret", False):
                            blocked_files.add(src)
                            _log(f"⛔ 阻断含密件：{os.path.basename(src)}"
                                 f"（类别 {','.join(sorted(_hits))}，本文件不脱敏不外发）")
                except Exception as exc:
                    _log(f"密级检测跳过 {os.path.basename(src)}：{exc}")
        if blocked_files:
            items = [(s, d) for s, d in items if s not in blocked_files]
            _log(f"密级阻断：本组 {len(blocked_files)} 个含密件已排除，其余照常处理")
        if secret_file_count:
            grp.secret_files = secret_file_count
            grp.secret_bars = "、".join(
                f"{k}×{v}" for k, v in sorted(secret_tally.items()))

        # r013：两遍处理——先全量探测建全映射，再统一替换。
        # 单遍处理下映射键随文件处理逐个建立：后面的文件建立的键（裸地名
        # 「烟台市蓬莱区」类，规则/NER 单独不识别、靠后续上下文才建键）
        # 无法作用于先处理的文件，其正文同形源值漏替换（under-mask，
        # 16侯颖唐辉 9 处实测）。先对全部文件做一遍只探测不写盘的 find()
        # 把整案映射建全，再走正常替换；候选缓存按文本命中，两遍总 NER
        # 开销与单遍持平（预扫描付一次 NER，主遍全部缓存命中）。
        for src, _dst in sorted(items, key=lambda sd: sd[0]):
            try:
                for folded in _prescan_folded(src):
                    engine.find(folded, mapping)
            except Exception as exc:
                _log(f"预扫描跳过 {os.path.basename(src)}：{exc}")
        # 预扫描会把 stats/detected/review/suspect 记一遍，主遍重新计数
        # 防报表翻倍（r013 实测：只清 stats/detected 会让疑似清单 x2）。
        engine.stats.clear()
        engine.detected.clear()
        engine.review.clear()
        engine.suspect.clear()

        # r015：文件名/目录段脱敏移到预扫描**之后**。原位置（r362）在映射表
        # 建全前执行——全新案卷映射为空，r007 字号召回与 r015 裸字号召回都
        # 拿不到键，文件名字号全部残留（r015 审计 P0：27新盛/202511康荀
        # 「事先告知11肥料康荀」类文件名未脱；r012 审计「文件名碎片」P2
        # 同根因）。预扫描只探测不写盘，此处改 dst 安全；文件名 pass 会经
        # _resolve_value 补建仅出现在文件名的实体键，属 r362 设计内。
        # 文件名 pass 的召回计数不进报表（正文主遍重新计数），用完即清。
        if getattr(cfg, "redact_filenames", False):
            items = [(src, _redact_output_path(dst, root, engine, mapping,
                                               log=_log))
                     for src, dst in items]
            engine.stats.clear()
            engine.detected.clear()
            engine.review.clear()
            engine.suspect.clear()

        # 文件级并行：同一输出根下的文件共享映射表，需保证「同原文->同假名」。
        # 检测是纯函数、不依赖映射状态，故 spans 与并行无关；仅 engine.find 写
        # 共享状态，用 _ThreadSafeEngine 串行化 find，OCR 在锁外真正并行。
        # 默认并发上限按机器分档（r110）：4 核机 min(cpu,3) 与历史口径逐字一致
        # （此为默认产物逐字节不变红线的基线档）；更多核按内存 8/12 封顶——OCR
        # 推理释放 GIL，文件级并行是多核吞吐杠杆。用户可显式传 max_workers 覆盖。
        # r362：显式参数优先；否则 cfg.max_workers>0 时用它，仍为 0 则自动分档。
        _cfg_workers = int(getattr(cfg, "max_workers", 0) or 0)
        workers = (max_workers if max_workers is not None
                   else (_cfg_workers if _cfg_workers > 0 else _default_workers()))
        parallel = workers > 1 and len(items) > 1
        if parallel:
            _apply_ort_thread_tuning(workers)
        safe_engine = _ThreadSafeEngine(engine) if parallel else engine
        _state_lock = threading.Lock()
        # r174：规范排序（与 collect_files 的 sorted 一致），使提交下标的语义
        # 固定为「按文件全路径升序」，无论 plan 实际返回顺序如何，闸门强制的
        # 映射写顺序都等同于单线程遍历顺序 —— 跨运行 / 分片 / 进程内恒一致。
        todo = sorted(items, key=lambda sd: sd[0])

        def _process_one(src: str, dst: str, eng, commit_index: int = 0) -> FileResult:
            nonlocal done
            # r174：本线程的提交下标——handler 内所有 engine.find 经闸门排队时
            # 以此下标决定提交顺序；必须在进入 _dispatch 前设置。
            _COMMIT_INDEX.set(commit_index)
            with _state_lock:
                done += 1
                cur = done
            if progress:
                progress(cur, total_files, os.path.basename(src))
            # r171：零原文进度心跳（只写时间戳/计数/阶段）。未启用时
            # beat() 首行即返回；不触碰 total/映射/spans 等任何处理状态。
            try:
                from . import diagnostics as _diag
                _diag.beat(cur, total_files, "progress")
            except ImportError:
                pass
            _log(f"[{cur}/{total_files}] {os.path.basename(src)}")
            # r121：材料类型路由。文件级 contextvar：线程池每个任务在各自
            # 线程内 set/reset 成对，同一线程内嵌套任务也不会互相污染；
            # engine.find 读取该值选策略，handler 无需改动。默认关时零行为。
            _mtoken = None
            _mkey = None
            if getattr(cfg, "material_routing", False):
                # r139：文件名自动判定 + 可选手动指定模板（默认空，零行为变化）。
                _mkey = resolve_material(
                    os.path.basename(src),
                    override=getattr(cfg, "material_profile", ""),
                )
                _mtoken = MATERIAL_CTX.set(_mkey)
            try:
                try:
                    res = _dispatch(src, dst, eng, mapping, cfg, log,
                                   page_progress=page_progress_callback,
                                   cancel=cancel)
                finally:
                    if _mtoken is not None:
                        MATERIAL_CTX.reset(_mtoken)
            finally:
                # r174：无论本文件是否真正调用过 find（跳过/异常/不支持类型），
                # 都必须释放提交权，否则后续文件永久阻塞在闸门上导致死锁。
                # 仅并行闸门模式（eng 带 release_file）需要。
                if getattr(eng, "release_file", None) is not None:
                    eng.release_file(commit_index)
            if _mkey is not None:
                res.notes.insert(0, note_for(_mkey))
            with _state_lock:
                report.results.append(res)
                grp.results.append(res)
            if res.replaced:
                _log(f"    替换 {res.replaced} 处")
            for note in res.notes:
                _log(f"    · {note}")
            return res

        if parallel:
            with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as _ex:
                futures = []
                for ci, (src, dst) in enumerate(todo):
                    if cancel and cancel():
                        _log("已取消（剩余任务不再提交）")
                        break
                    futures.append(
                        _ex.submit(_process_one, src, dst, safe_engine, ci))
                # r85：取消的第二检查点。900 文件场景下提交循环毫秒级跑完，
                # 用户点取消时全部任务往往已 submit 入队——原来的实现然后直接
                # f.result() 等全部完成，取消形同虚设。这里在进入等待前再查一次：
                # 撤回未启动的 future，已启动（running）的等其处理完当前文件，
                # 最坏情况只多跑 workers 个文件后即收。
                if futures and cancel and cancel():
                    _log("收到取消：撤回未开始的任务，等待运行中的文件处理完毕…")
                    for _f in futures:
                        _f.cancel()
                for f in futures:
                    # 被撤回（从未启动）的 future，result() 会抛 CancelledError；
                    # 已启动并完成的 future 正常取结果（_process_one 自吞异常）。
                    if f.cancelled():
                        continue
                    f.result()
        else:
            for ci, (src, dst) in enumerate(todo):
                if cancel and cancel():
                    _log("已取消")
                    report.elapsed = time.time() - report.started
                    return report
                _process_one(src, dst, engine, ci)

        # r93：只有开启开关（或显式指定历史映射路径）才落盘。
        if should_write:
            try:
                if mapping_path:
                    target = mapping_path
                else:
                    target = os.path.join(root, MAPPING_FILENAME)
                saved = mapping.save(target)
                report.mapping_files.append(saved)
                grp.mapping_files.append(saved)
            except Exception as exc:
                # r407：保存失败不能只记日志——render 首屏「本次已生成映射表」
                # 会误导用户以为可还原。置 False 后 render 如实显示
                # 「未成功写出映射表……产物不可还原」。
                _log(f"映射表保存失败：{exc}")
                grp.write_mapping = False

        grp.degraded_ocr = _degraded_ocr_frames()
        grp.degraded_ner = _ner_degraded_segments()
        grp.watermark_dropped = _watermark_dropped_frames()
        grp.red_seal_recovered = _red_seal_recovered_total()
        grp.ner_info = _last_ner_info()
        grp.blacklist_words = report.blacklist_words
        grp.stats = dict(engine.stats)
        grp.detected = {k: list(v) for k, v in engine.detected.items()}
        grp.review = {k: list(v) for k, v in engine.review.items()}
        grp.suspect = {k: list(v) for k, v in engine.suspect.items()}
        grp.strategy = cfg.strategy
        grp.write_mapping = should_write
        grp.seal_regions = _count_seal_notes(grp.results)
        grp.scan_unredacted = _count_scan_unredacted(grp.results)
        grp.face_mode = getattr(cfg, "face_mode", "off")
        grp.face_regions, grp.face_masked = _count_face_notes(grp.results)
        # r97：该输出根的 futures 已全部完成，映射表稳定，此处做产物自检。
        _attach_output_audit(grp, mapping, cfg)
        # r523：产出后修复 pass——批序暴露的残留（键由批内后处理文件
        # 创建，先处理文件的召回机会已过）在映射表稳定后补召。必须在
        # root_stats / report 聚合之前跑，迁移后的计数才如实进入报告。
        _fix_pass_residuals(grp, engine, mapping, cfg, log)
        grp.elapsed = time.time() - report.started
        per_group[root] = grp
        for k, v in engine.stats.items():
            report.stats[k] = report.stats.get(k, 0) + v
        for k, v in engine.detected.items():
            report.detected.setdefault(k, []).extend(v)
        for k, v in engine.review.items():
            report.review.setdefault(k, []).extend(v)
        for k, v in engine.suspect.items():
            report.suspect.setdefault(k, []).extend(v)
        report.degraded_ocr = max(report.degraded_ocr, grp.degraded_ocr)
        # 全局单调计数（同 r87 / r239），跨输出根取最终值而非累加
        report.degraded_ner = max(report.degraded_ner, grp.degraded_ner)
        report.watermark_dropped = max(report.watermark_dropped,
                                        grp.watermark_dropped)
        report.red_seal_recovered = max(report.red_seal_recovered,
                                        grp.red_seal_recovered)
        # J-0309：密级命中跨输出根累加（每个文件只属一组，累加不重复）
        report.secret_files += grp.secret_files
        if grp.secret_bars:
            report.secret_bars = (report.secret_bars + "、" + grp.secret_bars
                                  if report.secret_bars else grp.secret_bars)
        report.groups.append(root)

    report.strategy = cfg.strategy
    # r407：任一输出根映射表保存失败 → 总报告口径同步降级，避免首屏
    # 「已生成映射表」与实际无可用映射表自相矛盾。
    if should_write and any(not g.write_mapping for g in per_group.values()):
        report.write_mapping = False
    # r354：把各输出根计数挂到报告上（cli 标量回传 → 父编排器聚合批次报告）。
    try:
        report.root_stats = {
            root: {
                "files": len(grp.results),
                "ok": grp.ok_count,
                "skipped": grp.skipped_count,
                "replaced": grp.replaced_total,
                "audit_pass": grp.audit_pass,
                "audit_residual": grp.audit_residual,
                "audit_suspect": grp.audit_suspect,
                "audit_skipped": grp.audit_skipped,
                "audit_errors": grp.audit_errors,
                "audit_no_text": grp.audit_no_text,
                # r450：未脱敏扫描页数（整数，零原文）→ 父编排器聚合
                "scan_unredacted": grp.scan_unredacted,
            }
            for root, grp in per_group.items()
        }
    except Exception:  # noqa: BLE001
        report.root_stats = {}
    # r97：把各输出根的自检计数汇总到总报告（分报告在 grp.render() 里各自呈现）。
    for _grp in per_group.values():
        report.audit_pass += _grp.audit_pass
        report.audit_residual += _grp.audit_residual
        report.audit_suspect += _grp.audit_suspect
        report.audit_skipped += _grp.audit_skipped
        report.audit_errors += _grp.audit_errors
        report.audit_no_text += _grp.audit_no_text
    report.seal_regions = _count_seal_notes(report.results)
    report.scan_unredacted = _count_scan_unredacted(report.results)
    report.face_mode = getattr(cfg, "face_mode", "off")
    report.face_regions, report.face_masked = _count_face_notes(report.results)
    report.elapsed = time.time() - report.started

    # r362：是否落盘报告由 cfg.write_report 控制（默认 True 维持既有行为）。
    # 报告对象本身照常返回并展示在控制台/界面，只是不写文件。
    # r412（r002 审计 #12）：报告移出产物目录（report_path_for）——开映射表
    # 时报告含「原文→替换值」明文节选，与脱敏稿同目录会在整目录外发时泄漏。
    if getattr(cfg, "write_report", True):
        for root, grp in per_group.items():
            try:
                path = report_path_for(root)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(grp.render())
                _log(f"报告已写入：{path}")
            except Exception as exc:
                _log(f"报告写入失败：{exc}")

    # r171：正常收尾心跳，供外部看门狗区分「跑完」与「卡住」。
    try:
        from . import diagnostics as _diag_done
        _diag_done.finish(len(report.results), len(report.results))
    except ImportError:
        pass

    return report


# ---------------------------------------------------------------- 还原


def _read_text(path: str) -> str:
    """纯文本读取（还原路径用，r406）。

    utf-8 容错解码，避免非 utf-8 字节直接抛异常中断整批还原。
    """
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _write_text(path: str, text: str) -> None:
    """纯文本写入（还原路径用，r406）。父目录由调用方保证存在。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run_restore(inputs: Sequence[str], cfg: RedactConfig, mapping_path: str,
                log: Optional[Callable[[str], None]] = None,
                out_suffix: str = "_还原") -> BatchReport:
    """
    按映射表把脱敏稿还原回原文。

    用途是**内部核对**（确认某份脱敏稿对应哪份原件）。
    产物就是原文，绝不可以当脱敏稿外发。
    """
    from .formats import FileResult

    def _log(msg: str) -> None:
        if log:
            log(msg)

    report = BatchReport(started=time.time())
    mapping = MappingStore.load(mapping_path, cfg.password)
    _log(f"已载入映射表：{mapping_path}（{len(mapping)} 条）")

    for raw in inputs:
        root = os.path.abspath(raw)
        if os.path.isfile(root):
            files = [root]
        else:
            # r416（P1）：目录还原不能用 collect_files——它按「脱敏输出」口径
            # 排除 _脱敏 后缀产物/映射表/报告，而还原的输入恰是产物目录，
            # 会被排成空列表 → 静默返回 0（r406 只测了单文件输入，盲区）。
            # 还原口径：目录内全部受支持文件，仅排除映射表与报告。
            files = []
            for dirpath, _dirnames, filenames in os.walk(root):
                for fn in filenames:
                    if fn in (MAPPING_FILENAME, REPORT_FILENAME):
                        continue
                    p = os.path.join(dirpath, fn)
                    if os.path.splitext(p)[1].lower() in SUPPORTED_EXT:
                        files.append(p)
            files.sort()

        for f in files:
            ext = os.path.splitext(f)[1].lower()
            res = FileResult(source=f)

            if ext not in SUPPORTED_EXT:
                res.skipped = True
                res.notes.append("不支持的文件类型")
                report.results.append(res)
                continue

            stem = os.path.splitext(os.path.basename(f))[0]
            if stem.endswith(OUT_FILE_SUFFIX):
                stem = stem[: -len(OUT_FILE_SUFFIX)]
            dst = os.path.join(os.path.dirname(f), stem + out_suffix + ext)

            try:
                if ext in (".txt", ".md", ".csv"):
                    raw = _read_text(f)
                    new = restore_text(raw, mapping)
                    _write_text(dst, new)
                    count = 0 if new == raw else 1
                    # J-0282：还原校验（残留假名检测 + 覆盖统计，零明文）。
                    # 旧实现只有 `0 if new == raw else 1` 的粗糙计数，
                    # 还原不完整（假名残留）无从发现。
                    vr = verify_restore(raw, new, mapping)
                    res.notes.append(restore_note_for(vr))
                elif ext in (".docx", ".wps"):
                    count = _restore_docx(f, dst, mapping)
                    # J-0282 扩展：文件级还原校验（w:t 抽取口径）。docx 的
                    # r473 等长守卫会整块跳过占位符模式条目——假名留在产物
                    # 旧计数（changed 块数）无从发现，文件级 leftover 可捕获。
                    vr = verify_restore_file(f, dst, mapping, kind="docx")
                    res.notes.append(restore_note_for(vr))
                elif ext == ".xlsx":
                    count = _restore_xlsx(f, dst, mapping)
                    # J-0282 扩展：同上（<t> 抽取口径，与 _restore_xlsx 一致）。
                    vr = verify_restore_file(f, dst, mapping, kind="xlsx")
                    res.notes.append(restore_note_for(vr))
                elif ext == ".pdf":
                    from .formats import pdf_handler

                    n, pnotes = pdf_handler.restore_pdf(f, dst, mapping, cfg, log)
                    count = n
                    res.notes.extend(pnotes)
                else:
                    res.skipped = True
                    res.notes.append(
                        "doc / 图片 / 扫描件为不可逆脱敏（遮罩或像素级涂黑），"
                        "不支持自动还原；请保留原始文件用于核对"
                    )
                    report.results.append(res)
                    continue

                res.output = dst
                res.replaced = count
                res.ok = True
            except Exception as exc:
                res.ok = False
                res.notes.append(f"{type(exc).__name__}: {exc}")
            report.results.append(res)

    report.elapsed = time.time() - report.started
    return report


def _restore_xlsx(src: str, dst: str, mapping) -> int:
    """还原 xlsx 包内 XML 文本（sharedStrings/sheet 的 <t> 与内联串）。

    与 _restore_docx 同构：逐块取文本 → restore_text 反向替换 → 写回。
    <t> 节点是纯文本内容、无固定长度约束，占位符（不等长）与假名
    （等长）统一回写——r483 审计 P1：曾照搬 docx 的等长守卫把占位符
    还原整节点静默跳过（count=0 且 ok=True，用户误以为已还原）。
    仅处理 .xlsx（.xlsm 含宏，run_restore 不分派，勿在此声称支持）。
    """
    import zipfile

    from lxml import etree

    from .formats._common import ensure_safe_part_name
    from .formats.xlsx_handler import _T

    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    count = 0
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            # R881（R-0305）：恢复路径同样复制部件名，穿越名不得进产物。
            ensure_safe_part_name(name)
            info, data = zin.getinfo(name), zin.read(name)
            low = name.lower()
            if low.endswith(".xml") and (
                    "sharedstrings" in low or "sheet" in low):
                parser = etree.XMLParser(remove_blank_text=False,
                                         remove_comments=False)
                try:
                    root = etree.fromstring(data, parser)
                except Exception:
                    zout.writestr(info, data)
                    continue
                changed = False
                for el in root.iter(_T):
                    text = el.text or ""
                    if not text.strip():
                        continue
                    new = restore_text(text, mapping)
                    if new == text:
                        continue
                    el.text = new
                    count += 1
                    changed = True
                if changed:
                    data = etree.tostring(root, xml_declaration=True,
                                          encoding="UTF-8", standalone=True)
            zout.writestr(info, data)
    return count


def _restore_docx(src: str, dst: str, mapping) -> int:
    """对 docx 包内含 w:t 的 XML 部件做反向替换（覆盖层之外的真替换）。"""
    import zipfile

    from lxml import etree

    from .formats._common import ensure_safe_part_name
    from .formats.docx_handler import BLOCK_TAGS, TEXT_TAGS
    from .formats.ooxml_text import collect_blocks

    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    count = 0
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            # R881（R-0305）：恢复路径同样复制部件名，穿越名不得进产物。
            ensure_safe_part_name(name)
            info, data = zin.getinfo(name), zin.read(name)
            if name.lower().endswith(".xml") and b"<w:t" in data:
                parser = etree.XMLParser(remove_blank_text=False,
                                         remove_comments=False)
                root = etree.fromstring(data, parser)
                for els in collect_blocks(root, TEXT_TAGS, BLOCK_TAGS):
                    texts = [(e, e.text or "") for e in els]
                    joined = "".join(t for _, t in texts)
                    if not joined.strip():
                        continue
                    new = restore_text(joined, mapping)
                    if new == joined or len(new) != len(joined):
                        continue
                    pos = 0
                    for e, orig in texts:
                        ln = len(orig)
                        e.text = new[pos: pos + ln]
                        pos += ln
                    count += 1
                data = etree.tostring(root, xml_declaration=True,
                                      encoding="UTF-8", standalone=True)
            zout.writestr(info, data)
    return count
