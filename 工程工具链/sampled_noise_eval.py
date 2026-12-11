# -*- coding: utf-8 -*-
"""每轮抽样脱敏评估噪声（六相位循环固定动作）。

每轮：
  1. 双源按 SOP v1.0 **文件级** 1:15 抽样（案卷 1 文件夹 N 文件 → 网络资料
     15×N 散文件；网络资料2 已并入网络资料）——案卷来自桌面「案卷副本」，
     网络资料来自桌面「网络资料」六分类；均用轮次号作种子，复用 real_case_e2e
     在临时副本上跑端到端（只读原件、聚合计数、零明文）；
  2. 自动生成 1 份带已知真实值的执法文书语料，跑引擎 find，
     对比期望命中算漏脱率/噪声率（假名只影响替换值不影响 span，可稳定比对）；
  3. 结果落 JSON，只回摘要——驱动下一轮「根据评估结果迭代优化」。

用法：
  python 工程工具链/sampled_noise_eval.py --round 494
  python 工程工具链/sampled_noise_eval.py --round 494 --json
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
WS = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(WS / "desensitizer"))

from real_case_e2e import run_e2e  # noqa: E402
from _dep_guard import ensure_deps  # noqa: E402  r633：环境教训守卫

# r686：双机自适应语料路径——按存在性探测：协作机优先，
# ZJL 机回退；双机各自可用、零硬编码分叉。
def _pick_root(candidates: list[str]) -> Path:
    for c in candidates:
        p = Path(c)
        if p.is_dir():
            return p
    return Path(candidates[0])


CASES_ROOT = _pick_root([
    r"C:/Users/john/Desktop/案卷副本",   # 协作机（桌面实际目录名）
    r"C:/Users/john/Desktop/案卷 - 副本",  # 兼容旧名
    r"./Desktop/案卷副本",  # ZJL 机
])
# 2026-12-09 用户令（SOP v1.0 r830 口径）：网络资料 与 网络资料2 已合并为
# 单一语料根（本机 网络资料 六分类：网络资料2 内容已并入，网络资料2 目录已空）。
_WEB_CANDIDATES = [
    r"C:/Users/john/Desktop/网络资料",       # 协作机·合并后六分类
    r"./Desktop/网络资料",   # ZJL 机·合并后六分类
]
WEB_ROOTS = [Path(c) for c in _WEB_CANDIDATES if Path(c).is_dir()]
WEB_ROOT = WEB_ROOTS[0] if WEB_ROOTS else Path(_WEB_CANDIDATES[-1])
OUT_DIR = WS / "desensitizer" / "dist"
PROCESSABLE = (".doc", ".docx", ".pdf", ".txt", ".xlsx", ".xls")
# 2026-12-09 用户令（SOP v1.0 r830）：文件级配比 案卷 1 : 网络资料 15。
# 先从案卷抽 1 个文件夹（N 个可处理文件）；再从网络资料抽 15×N 个散文件
# （跨六个一级分类），不是抽 15 个文件夹。种子 = 轮次号，可复现。
CASE_QUOTA = 1
WEB_VOLUME_RATIO = 15  # 网络资料 : 案卷（文件级 15×N）
WEB_UNIT_FILES = 30   # 网络文件分批上限（SOP v1.0：30 文件/批）
MAX_BYTES_PER_CASE = 2 * 1024 * 1024  # SOP v1.0 r010：2MB 总字节预算
WEB_PROCESSABLE = PROCESSABLE + (".md", ".csv")  # 管线 1105 行原生支持

# 自动生成语料：每行一条「原文实体 → 期望类型」，期望即已知真实值。
SYNTHETIC_LINES = [
    ("当事人张伟，男，1988年3月7日出生。", "PERSON", "张伟"),
    ("身份证号370602199003071235，联系电话13864534909。", "ID_CARD", "370602199003071235"),
    ("联系邮箱zhangwei@example.com。", "EMAIL", "zhangwei@example.com"),
    ("住址为山东省烟台市蓬莱区钟楼北路1号。", "ADDRESS", "山东省烟台市蓬莱区钟楼北路1号"),
    ("烟台市蓬莱区农业农村局立案调查。", "ORG", "烟台市蓬莱区农业农村局"),
    ("执法人员迟荣海、宋先鹏到场。", "OFFICER_NAME", "迟荣海"),
    ("案号：（2026）蓬执一字第12号。", "CASE_NO", "（2026）蓬执一字第12号"),
    ("车牌鲁F1234警，统一社会信用代码91370600MA3D12345M。", "USCC", "91370600MA3D12345M"),
    ("处以罚款人民币壹万陆仟元整。", "AMOUNT", "壹万陆仟元整"),
    ("查明于2026年10月1日立案。", "DATE", "2026年10月1日"),
]
SYNTHETIC_TEXT = "\n".join(line[0] for line in SYNTHETIC_LINES)


def _collect_case_dirs() -> List[Path]:
    """案卷副本下的叶级案卷夹（直接含可处理文件），排除照片等子目录。"""
    dirs = []
    for year in sorted(CASES_ROOT.iterdir()):
        if not year.is_dir() or not year.name.endswith("案卷"):
            continue
        for case in sorted(year.iterdir()):
            if not case.is_dir():
                continue
            if any(p.is_file() and p.suffix.lower() in PROCESSABLE
                   for p in case.iterdir()):
                dirs.append(case)
    return dirs


def _collect_web_dirs(roots: List[Path] = None) -> List[Path]:
    """网络语料下的可抽样单元（r788：多源合并——网络资料 + 网络资料2
    各自一级分类/二级子目录，直接含可处理文件者）。roots 缺省 WEB_ROOTS。"""
    dirs = []
    for web_root in (roots if roots is not None else WEB_ROOTS):
        if not web_root.is_dir():
            continue
        for cat in sorted(web_root.iterdir()):
            if not cat.is_dir():
                continue
            if any(p.is_file() and p.suffix.lower() in WEB_PROCESSABLE
                   for p in cat.iterdir()):
                dirs.append(cat)
            for sub in sorted(cat.iterdir()):
                if sub.is_dir() and any(
                        p.is_file() and p.suffix.lower() in WEB_PROCESSABLE
                        for p in sub.iterdir()):
                    dirs.append(sub)
    return dirs


def _collect_web_files(rng: random.Random,
                       roots: List[Path] = None) -> List[Path]:
    """网络语料全部叶子目录下的可处理文件，按种子打乱（只读）。

    SOP v1.0：网络资料与网络资料2 已合并为单一语料根（六分类）。
    """
    files = []
    for d in _collect_web_dirs(roots):
        files.extend(p for p in d.iterdir()
                     if p.is_file() and p.suffix.lower() in WEB_PROCESSABLE
                     and not p.name.startswith("_DELETED_"))
    rng.shuffle(files)
    return files


def _web_batches(files: List[Path],
                 manifest: Dict[int, List[Dict[str, str]]] | None = None) -> List[Path]:
    """SOP v1.0：把网络文件按 30 文件/2MB 分批复制到临时目录。

    字节护栏（r010 教训）：文件数护栏挡不住「30 个 1MB 大文件」——
    按文件名排序累加，超 2MB 即止（批内截断，余量入下一批）。
    原件只读；run_e2e 内部会再复制一次；本函数产物由调用方用后清理。

    r757（P0 可复现性）：manifest 非空时写入「批次号(1-based) → 批内文件名 →
    源文件相对路径」映射（零明文，只有路径不含正文），使诊断可 replay
    精确重建同一批文件，彻底摆脱 rng.shuffle 对目录顺序的依赖。
    """
    import shutil
    import tempfile
    batches = []
    i = 0
    while i < len(files):
        work = Path(tempfile.mkdtemp(prefix="wb_web_sample_")) / "case"
        work.mkdir()
        size = 0
        idx = 0
        batch_items: List[Dict[str, str]] = []
        while i < len(files) and idx < WEB_UNIT_FILES:
            p = files[i]
            try:
                size += p.stat().st_size
            except OSError:
                size += 0
            # J791：网络资料文件名可能跨目录重名，且 basename 常含明文
            # PII；改用序号 + 相对路径指纹 + 扩展名，跨目录重名仍唯一
            try:
                rel = str(p.relative_to(WEB_ROOT))
            except ValueError:
                rel = str(p)
            arc_name = safe_batch_name(idx, p, rel)
            shutil.copy2(str(p), str(work / arc_name))
            batch_items.append({
                "batch_file": arc_name,
                "source_rel": "rel-" + rel_fingerprint(rel),
            })
            i += 1
            idx += 1
            if size >= MAX_BYTES_PER_CASE:
                break
        batches.append(work)
        if manifest is not None:
            manifest[len(batches)] = batch_items
    return batches


# r684：诊断画像固定密码（仅临时目录内 .map 加密用，产物零明文落盘、用完即清）
_DIAG_PW = "wb-noise-diag-20261205"


def src_fingerprint(src: str) -> str:
    """J787/J-0272/J789：源文件零明文指纹（sha256 前 32 位）。

    供 residual 画像附加，使源文件随语料滚动不在后仍能凭内容指纹定点
    replay。J789 审计修正：初版返回文件名 + 哈希，但真实文件名常含机构名
    或人名（如「处罚〔2026〕46号」），文件名本身就是明文 PII 落盘——与
    J781 同型缺陷。改为只返回不可逆哈希：内容寻址已足够 replay，文件名
    并非必需。源不可读返回空串，不抛异常。
    """
    import hashlib as _hl
    if not src:
        return ""
    try:
        p = Path(src)
        if not p.is_file():
            return ""
        return _hl.sha256(p.read_bytes()).hexdigest()[:32]
    except Exception:  # noqa: BLE001
        return ""


def rel_fingerprint(rel: str) -> str:
    """J791：相对路径零明文指纹（sha256 前 32 位）。

    案卷夹名与文件名常含机构名、人名（J789 已在 residual 画像实证）。
    路径哈希不可逆但确定性，可凭当前语料的相对路径反查 replays，
    无需把明文路径写进轮次 JSON 或日志。
    """
    import hashlib as _hl
    if not rel:
        return ""
    return _hl.sha256(rel.encode("utf-8")).hexdigest()[:32]


def safe_batch_name(idx: int, path: Path, rel: str) -> str:
    """J791：批内文件名只保留序号、路径指纹与扩展名，绝不写 basename。"""
    suffix = path.suffix.lower()
    return "%04d_%s%s" % (idx, rel_fingerprint(rel)[:20], suffix)


def safe_case_dir(case: Path, source_root: Path) -> str:
    """J791：案卷夹相对路径改写为不可逆指纹令牌。"""
    try:
        rel = str(case.relative_to(source_root))
    except ValueError:
        rel = str(case)
    return "dir-" + rel_fingerprint(rel)


def safe_manifest_items(files: List[Path], source_root: Path) -> List[Dict[str, str]]:
    """J791：抽样清单零明文化——批内名/相对路径均为指纹令牌。"""
    items: List[Dict[str, str]] = []
    for p in files:
        try:
            rel = str(p.relative_to(source_root))
        except ValueError:
            rel = str(p)
        items.append({
            "batch_file": "%s%s" % (rel_fingerprint(rel)[:20], p.suffix.lower()),
            "source_rel": "rel-" + rel_fingerprint(rel),
        })
    return items


def _residual_profile(src_dir: Path, ner_mode: str = "max_recall") -> List[Dict[str, Any]]:
    """r684：残留/疑似批次的画像采集（用户 12-05 令：噪声轮产物直接落盘，
    免二次诊断复跑）。进程内重跑管线（映射表落临时产物目录）→ 逐产物文件
    提取残留键画像。**零明文口径**：仅类型/长度/首尾字画像，原文绝不落盘；
    临时目录用完即清。"""
    import shutil as _shutil
    import tempfile as _tf
    from redact.config import ENTITY_LABELS as _EL
    from redact.config import RedactConfig as _RC
    from redact.pipeline import run as _run
    from redact.mapping import MappingStore as _MS
    from redact.formats.output_audit import (
        build_audit_context as _bctx, find_residual_keys as _frk,
        normalize_for_key as _nfk, extract_output_text as _eot)
    from redact.formats import classify as _cls

    work = _tf.mkdtemp(prefix="wb_noise_profile_")
    profile: List[Dict[str, Any]] = []
    try:
        inputs = sorted(str(p) for p in Path(src_dir).iterdir()
                        if p.is_file() and not p.name.startswith("_DELETED_"))
        if not inputs:
            return profile
        cfg = _RC(use_ner=ner_mode, write_mapping=True)
        cfg.password = _DIAG_PW  # r684：诊断画像用固定密码（临时产物零明文落盘）
        cfg.enabled = list(_EL.keys())
        r = _run(inputs=inputs, cfg=cfg, out_root_override=str(work),
                 log=lambda m: None)
        maps = sorted(Path(work).glob("*.map"))
        if not maps:
            return profile
        mp = _MS().load(str(maps[0]), password=_DIAG_PW)  # r687：load 是
        # classmethod、返回新实例——不能 mp.load(...) 丢弃返回值（致 entries 空）
        ctx = _bctx(mp)
        # 键→类型映射（画像标注用）
        type_of: Dict[str, str] = {}
        for (etype, key) in getattr(mp, "entries", {}):
            if isinstance(key, str):
                type_of[key] = etype
        for f in getattr(r, "results", []):
            status = getattr(f, "audit_status", "")
            if status not in ("residual", "suspect"):
                continue
            out = getattr(f, "output", "") or ""
            if not out or not Path(out).is_file():
                continue
            kind = _cls(out)
            try:
                if kind == "text":
                    text = Path(out).read_text(encoding="utf-8",
                                             errors="replace")
                else:
                    text = _eot(out, kind)
            except Exception:  # noqa: BLE001
                continue
            folded = _nfk(text)
            hits = _frk(folded, ctx)
            real = [k for k in hits
                    if k not in ctx.collision_keys
                    and (len(k) >= 8
                         or not any(p in folded
                                    for p in ctx.pseudos.get(k, ())))]
            if not real:
                continue
            keys_img = []
            for k in real[:12]:
                masked = (k[0] + "*" if len(k) <= 2
                          else k[0] + "*" * (len(k) - 2) + k[-1])
                keys_img.append({"type": type_of.get(k, "?"),
                                "len": len(k), "masked": masked})
            # J787/J-0272：画像附源文件指纹（零明文：sha256 + 文件名），
            # 使后续轮次源文件随语料滚动不在时仍能凭指纹定点 replay 重建
            # 源↔产物同偏移对照（J772 铁律：先实证再判守卫，禁止产物文本盲判）。
            src_sha = src_fingerprint(getattr(f, "source", "") or "")
            # J789：产物文件名同样可能含机构名/人名（如「处罚〔2026〕46号」），
            # 按 J781 范式指纹化——只留扩展名 + 内容哈希，绝不写 basename。
            out_p = Path(out)
            profile.append({"status": status,
                            "file_ext": out_p.suffix,
                            "file_sha256": src_fingerprint(out),
                            "src_sha256": src_sha,
                            "keys": keys_img})
    finally:
        _shutil.rmtree(work, ignore_errors=True)
    return profile


def _synthetic_eval() -> Dict[str, Any]:
    """自动语料：跑引擎 find，按已知真实值算召回/噪声聚合。"""
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    from redact.config import ENTITY_LABELS
    cfg = RedactConfig()
    cfg.use_ner = "max_recall"  # 12-05 用户令：噪声迭代用最高召回档
    # 脱敏轮全类型开启（用户 2026-11-28 明令）：等于 ENTITY_LABELS 全部键
    cfg.enabled = list(ENTITY_LABELS.keys())
    eng = RedactionEngine(cfg, ner=None)
    spans = eng.find(FoldedText(SYNTHETIC_TEXT), MappingStore())
    hit_types = {}
    for s in spans:
        hit_types[s.type] = hit_types.get(s.type, 0) + 1

    expected_types = {}
    for _line, etype, _value in SYNTHETIC_LINES:
        expected_types[etype] = expected_types.get(etype, 0) + 1
    missed = []
    for etype, n in expected_types.items():
        got = hit_types.get(etype, 0)
        if got < n:
            missed.append({"type": etype, "expected": n, "got": got})
    total_expected = sum(expected_types.values())
    total_got = sum(min(hit_types.get(t, 0), n) for t, n in expected_types.items())
    return {
        "expected_total": total_expected,
        "matched_total": total_got,
        "recall_rate": round(total_got / total_expected, 4) if total_expected else 0,
        "missed_types": missed,
        "hit_types": hit_types,
        "span_count": len(spans),
        "text_len": len(SYNTHETIC_TEXT),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="每轮抽样脱敏评估噪声")
    # r690 用户令：协作机轮次用 rjXXXX（ZJL 机 rXXXX）——参数接受两种，
    # 种子取数字部分（双机种子口径不变），产物/JSON 记原样 label。
    ap.add_argument("--round", type=str, required=True,
                    help="轮次号（Jxxx=本机 John / rxxx=ZJL 机），作抽样种子")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    ap.add_argument("--source", choices=["both", "web"], default="both",
                    help="both=双源文件级（案卷1文件夹N文件→网络15N散文件）；web=仅网络资料")
    ap.add_argument("--web-files", type=int, default=0,
                    help="仅网络源模式下的抽样文件数（默认 50）")
    args = ap.parse_args()

    # J770（J-0261）：噪声评估固定盐——按轮次号派生，同一轮重跑判定完全一致，
    # 跨轮仍是不同盐（保留 r334「批间假名不同、防映射表长期反推」的安全语义）。
    # 根因实证：J769 同一批文件随机盐下 audit 状态在 1 residual / 2 suspect /
    # 全 pass 之间漂移，auto_action 误触发 fix_residual；固定盐连跑两次均
    # 30 pass / 0 residual / 0 suspect。pipeline.py:1843 优先读此环境变量，
    # run_e2e 子进程继承、synthetic 同进程直读，无需改产品代码。
    import hashlib
    import os
    os.environ["ACALA_SESSION_SALT"] = hashlib.sha256(
        (args.round + "|noise-eval").encode("utf-8")).hexdigest()[:32]

    # r633：依赖自检（WorkBuddy 应用更新会重置 python 环境，12-02 实测
    # 七项依赖同时失效致整轮白跑）——缺失自动补齐后再评估。
    ensure_deps()

    # 抽样比例（SOP v1.0）：文件级 案卷 1 : 网络资料 15（案卷 N 文件 →
    # 网络 15×N 散文件，跨六分类）
    ratio = WEB_VOLUME_RATIO

    t0 = time.time()
    if args.source == "web":
        dirs = []
    else:
        dirs = _collect_case_dirs()
        if len(dirs) < CASE_QUOTA:
            print(f"[FAIL] 可用案卷夹不足 {CASE_QUOTA} 个：{len(dirs)}")
            return 2
    _seed = int("".join(ch for ch in args.round if ch.isdigit()))
    rng = random.Random(_seed)
    web_only = args.source == "web"
    # r757（P0 可复现性）：批次源文件清单——零明文，只记相对路径，
    # 写进 JSON 供 replay 精确重建，诊断不再依赖 rng 重跑。
    batch_manifest: Dict[int, List[Dict[str, str]]] = {}
    if web_only:
        # 仅网络源模式：按指定数（默认 50）抽样网络资料文件
        n_web = args.web_files or 50
        web_all = _collect_web_files(rng)
        if len(web_all) < n_web:
            print(f"[FAIL] 网络资料文件不足 {n_web} 个（现有 {len(web_all)}）")
            return 2
        web_picked = rng.sample(web_all, n_web)
        web_batches = _web_batches(web_picked, manifest=batch_manifest)
        picked = [(b, "web_material", WEB_ROOT) for b in web_batches]
        n_case = 0
        case_files = []
    else:
        case_dir = rng.sample(dirs, CASE_QUOTA)[0]
        # 文件级基准：案卷单元的可处理文件数 N
        case_files = [p for p in case_dir.iterdir()
                      if p.is_file() and p.suffix.lower() in PROCESSABLE
                      and not p.name.startswith("_DELETED_")]
        n_case = len(case_files)
        if not n_case:
            print("[FAIL] 抽中的案卷夹无可处理文件")
            return 2
        # SOP v1.0 文件级配比：网络资料 15×N 散文件（跨六分类）
        web_all = _collect_web_files(rng)
        n_web = ratio * n_case
        if len(web_all) < n_web:
            print(f"[FAIL] 网络资料文件不足 {n_web} 个（现有 {len(web_all)}）")
            return 2
        web_batches = _web_batches(web_all[:n_web], manifest=batch_manifest)
        picked = [(case_dir, "case_bundle", CASES_ROOT)]
        picked += [(b, "web_material", WEB_ROOT) for b in web_batches]

    cases = []
    web_temps = []
    for case, source, source_root in picked:
        # 网络批次已是临时副本（原件只读）；案卷单元沿用原案件夹
        e2e_src = case
        if source in ("web_material",):
            web_temps.append(case.parent)
        # r757（P0）：零明文抽样清单——诊断按此 replay 精确重建同一批文件
        # J791：J789 只指纹化 residual 画像，case_dir/manifest/日志仍明文；
        # 此处统一改写为不可逆指纹令牌，replay 侧按当前语料相对路径反查。
        if source == "case_bundle":
            sample_manifest = safe_manifest_items(case_files, source_root)
        else:
            _bno = web_temps.index(case.parent) + 1  # 1-based，与 batch-XX 一致
            sample_manifest = list(batch_manifest.get(_bno, []))
        try:
            r = run_e2e(str(e2e_src), python=sys.executable,
                        product_dir=str(WS / "desensitizer"), ner_mode="max_recall",
                        enable_all=True,  # 脱敏轮全类型开启（用户 2026-11-28 明令）
                        timeout_s=600)  # r519：重型案卷 10 分钟封顶，超时记失败不中断
        except Exception as exc:  # r519：单案卷异常不中断整个评估
            r = {"input_count": 0, "ok": 0, "failed": 1, "skipped": 0,
                 "total": 0, "error": type(exc).__name__ + ": " + str(exc)[:80]}
        # r684：残留/疑似批次补画像落盘（用户 12-05 令：免二次诊断复跑）
        residual_profile: List[Dict[str, Any]] = []
        if not r.get("error") and (
                int(r.get("audit_residual") or 0)
                + int(r.get("audit_suspect") or 0)) > 0:
            try:
                residual_profile = _residual_profile(Path(e2e_src))
            except Exception as exc:  # noqa: BLE001
                residual_profile = [{"error": type(exc).__name__ + ": " + str(exc)[:100]}]
        cases.append({
            "source": source,
            "case_dir": (
                safe_case_dir(case, source_root) if source == "case_bundle"
                else "batch-%02d" % (web_temps.index(case.parent) + 1)),
            "input_count": r.get("input_count"),
            "returncode": r.get("returncode"),
            # r532：timeout 必须进 case 字典——quality_fail_sum（auto_action
            # 口径）靠它区分容量失败与质量失败
            "timeout": r.get("timeout"),
            "ok": r.get("ok"), "failed": r.get("failed"), "skipped": r.get("skipped"),
            "total": r.get("total"),
            "suspect": r.get("suspect"), "review": r.get("review"),
            "audit_pass": r.get("audit_pass"),
            "audit_residual": r.get("audit_residual"),
            "audit_suspect": r.get("audit_suspect"),
            "audit_skipped": r.get("audit_skipped"),
            "audit_errors": r.get("audit_errors"),
            "audit_no_text": r.get("audit_no_text"),
            "audit_hits_total": r.get("audit_hits_total"),
            "span_total": r.get("span_total"),
            "known_span_total": r.get("known_span_total"),
            "span_sources": r.get("span_sources"),
            "produced_count": r.get("produced_count"),
            "source_untouched": r.get("source_untouched"),
            "temp_cleaned": r.get("temp_cleaned"),
            # r757（P0）：源文件清单（零明文，只有相对路径）——replay 用
            "sample_manifest": sample_manifest,
            # r684：残留键画像（零明文）——直接分析用，免二次复跑
            "residual_profile": residual_profile,
        })

    synth = _synthetic_eval()
    fail_sum = sum(int(c.get("failed") or 0) for c in cases)
    # r532：质量失败与容量失败分离——超时（timeout=True）案卷的 failed
    # 不计入质量信号（auto_action 口径），仅保留在 fail_sum 展示。
    quality_fail_sum = sum(
        int(c.get("failed") or 0) for c in cases if not c.get("timeout"))
    ok_sum = sum(int(c.get("ok") or 0) for c in cases)
    case_total = sum(
        int(c.get("total") or 0)
        or int(c.get("input_count") or 0)
        for c in cases
    )
    # 自动判定口径（用户 2026-11-28 指令：不要人工复核）：
    # 质量信号 = 产物残留自检五态（机器可判定），低置信命中只作追溯计数。
    a_pass = sum(int(c.get("audit_pass") or 0) for c in cases)
    a_residual = sum(int(c.get("audit_residual") or 0) for c in cases)
    a_suspect = sum(int(c.get("audit_suspect") or 0) for c in cases)
    a_error = sum(int(c.get("audit_errors") or 0) for c in cases)
    a_nocode = sum(int(c.get("audit_no_text") or 0) for c in cases)
    audited = a_pass + a_residual + a_suspect + a_error + a_nocode
    denom = max(1, case_total)
    noise = {
        "case_fail_rate": round(fail_sum / denom, 4),
        "audit_pass": a_pass,
        "audit_residual": a_residual,
        "audit_suspect": a_suspect,
        "audit_error": a_error,
        "audit_no_text": a_nocode,
        "audit_pass_rate": round(a_pass / max(1, audited), 4),
        "audit_residual_rate": round(a_residual / max(1, audited), 4),
        "synthetic_recall": synth["recall_rate"],
        "case_total": case_total,
        # r509：召回侧（过度脱敏暴露面）——known=字面召回 span，
        # share 异常升高即提示误召风险，需结合上下文类别复核。
        "span_total": sum(int(c.get("span_total") or 0) for c in cases),
        "known_span_total": sum(int(c.get("known_span_total") or 0)
                                for c in cases),
        "recall_share": round(
            sum(int(c.get("known_span_total") or 0) for c in cases)
            / max(1, sum(int(c.get("span_total") or 0) for c in cases)), 4),
        # 自动决策：残留/自检错误 > 0 时，下一轮大功能相优先处理；
        # r509：fail-closed 拒产（failed>0）同属残留类质量信号——文件被
        # 拒绝产出（宁拒不泄），同样是需修复的替换缺口。
        # r532：超时案卷的 failed 是容量信号（600s 封顶）不是质量缺陷，
        # 不触发 fix_residual（r533 春意王玉勇卷 30 分钟跑不完实测误触发）。
        "auto_action": "fix_residual"
        if (a_residual or a_error or quality_fail_sum) else (
            "fix_recall" if synth["missed_types"] else "none"),
    }
    result = {
        "round": args.round,
        "source_mix": {
            "ratio": ("web-only %d files" % n_web) if web_only
                     else ("1:%d file-level (case folder N files -> web 15N files)" % ratio),
            "case_bundle": sum(1 for c in cases if c.get("source") == "case_bundle"),
            "web_material": sum(1 for c in cases if c.get("source") == "web_material"),
            "case_files": n_case,
            "web_files": n_web,
            "ratio_by_files": ("1:%d" % (n_web // n_case))
                              if (n_case and not web_only)
                              else ("web-only %d" % n_web if web_only else "?"),
            "case_bytes": sum(p.stat().st_size for p in case_files),
            "web_bytes": sum(p.stat().st_size for p in
                             (web_picked if web_only else web_all[:n_web])),
            "web_root": str(WEB_ROOT),
            "web_batch_files": WEB_UNIT_FILES,
            "max_bytes_per_case": MAX_BYTES_PER_CASE,
        },
        "cases": cases,
        "synthetic": synth,
        "noise": noise,
        "elapsed_s": round(time.time() - t0, 1),
    }
    OUT_DIR.mkdir(exist_ok=True)
    out = OUT_DIR / f"sampled_noise_{args.round}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # 网络抽样临时副本清理（零明文落盘）
    import shutil as _shutil
    for _t in web_temps:
        _shutil.rmtree(_t, ignore_errors=True)

    picked_names = ["%s/%s" % (c["source"], c["case_dir"]) for c in cases]
    mix = result["source_mix"]
    print(f"[{args.round}] 抽样语料（{'仅网络' if web_only else '文件级 案卷1:网络%d' % ratio} = {n_case}:{n_web} 文件）: "
          f"{picked_names}")
    if not web_only:
        print(f"  抽样比例: 文件级 案卷1:网络{ratio}（案卷 N 文件 → 网络 15N 散文件，无升档）")
    print(f"  体量旁证: 案卷 {mix['case_bytes']} B / 网络 {mix['web_bytes']} B")
    print(f"  真实语料: ok={ok_sum} failed={fail_sum} skipped={case_total - ok_sum - fail_sum}")
    print(f"  自动判定: 自检通过 {a_pass}/{audited}，残留 {a_residual}，"
          f"自检错误 {a_error}，通过率 {noise['audit_pass_rate']:.0%}")
    print(f"  自动语料: 召回 {noise['synthetic_recall']:.0%}，漏脱类型 {[m['type'] for m in synth['missed_types']]}")
    print(f"  召回侧: known span {noise['known_span_total']}/{noise['span_total']}"
          f"（占比 {noise['recall_share']:.1%}）")
    print(f"  下一轮自动决策: {noise['auto_action']}")
    print(f"  结果: {out}")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
