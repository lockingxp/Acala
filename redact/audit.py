"""
不动脱敏审计 —— "脱敏是否干净" 的自动化核验（r77：把 tests/leak_check.py
升格为 `redact/audit.py`，成为不动脱敏的“一等公民”）。

审计两重门：
  1）原文残留扫描：载入脱敏映射表（*.map）里记录的全部「原文敏感串」，
     扫描所有 `*_脱敏` 输出文件，确认原文敏感串没有残留在输出中；
     命中分两类 ——「白名单（按设计保留，如法院名）」与「真泄漏」；
  2）引擎重扫描：对文本型输出文件（docx/txt/doc）重新跑规则引擎检测，
     核验是否还有未脱敏的实体残留（脱敏后的假名按设计不触发原文型实体）。

真泄漏或重扫描遗漏 > 0 时以非 0 退出码结束，可接入 CI / 回归门禁。

用法
----
    python -m redact.cli audit -i <由脱敏批处理产出的目录> [--password P] --no-run
    redact audit -i <脱敏输出根目录> (--password P) (--whitelist A,B)
                 (--out report.txt) (--json-out report.json)
"""
from __future__ import annotations

import argparse
import json
import os
import re as _re  # noqa: F401  (审计内部使用 _re 前缀)
import sys
import time as _time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

# 可选依赖（PDF 文本周期性 / 办公文档 用），正常情况下都会装。
try:
    import pypdfium2 as pdfium  # noqa: F401
except Exception:
    pdfium = None

try:
    from lxml import etree  # noqa: F401
except Exception:
    etree = None

from .config import MAPPING_FILENAME, RedactConfig
from .engine import RedactionEngine
from .formats import ole_handler
from .mapping import MappingStore
from .textnorm import FoldedText

# 按设计保留的原文白名单（仅「合法必要语境」中的片段算白名单）：
# 例：「烟台市蓬莱区 人民法院」—— 法院名称按设计保留（r61 核查结论）。
_DEFAULT_WHITELIST_PATTERNS = [
    _re.compile(r"人民法院"),
    _re.compile(r"中级人民法院"),
    _re.compile(r"基层人民法院"),
    _re.compile(r"特别行政区法院"),
    _re.compile(r"人民检察院"),
    _re.compile(r"公安机关"),
    _re.compile(r"司法行政机关"),
]

# 输出文件名判定：`*_脱敏.*`（对应 OUT_FILE_SUFFIX）
_OUT_SUFFIX = "_脱敏"
# 上下文取字数（用于白名单判定和人工复核）
_CONTEXT_SPAN = 25


class AuditHit:
    """一次「原文敏感串」在脱敏输出中的命中。"""

    __slots__ = ("file", "needle", "context", "kind", "score")

    def __init__(self, file_: str, needle: str, context: str, kind: str,
                 score: float = 0.0):
        self.file = file_  # type: ignore[assignment]
        self.needle = needle
        self.context = context
        self.kind = kind       # "whitelist" / "leak" / "re-scan"
        self.score = score

    def to_dict(self) -> dict:
        return {
            "file": self.file,
            "needle": self.needle,
            "context": self.context,
            "kind": self.kind,
            "score": self.score,
        }


class AuditReport:
    """一次审计的结论。"""

    def __init__(self, title: str = "不动脱敏审计报告",
                 created: str = ""):
        self.title = title
        self.created = created
        self.roots: List[str] = []
        self.files_checked: int = 0
        self.mapping_keys_checked: int = 0
        self.white_listed: List[AuditHit] = []
        self.leaks: List[AuditHit] = []
        self.re_scan_hits: int = 0
        # r401：抽取失败/空文本的产物文件——**不可判定 ≠ 通过**。
        # 旧实现两重扫描都 continue 静默跳过，产物含明文仍判 passed，
        # 与 output_audit.py「解析失败不假装干净、明确标 error」口径
        # 自相矛盾。登记后 passed=False（须人工复核），杜绝静默放行。
        self.unverifiable: List[str] = []
        self.suggestions: List[str] = []
        # 每份输出文件的详细扫描结果
        self.files: Dict[str, Dict[str, object]] = {}
        self._start: Optional[float] = None
        self._end: Optional[float] = None

    @property
    def total_true(self) -> int:
        return len(self.leaks)

    @property
    def total_white(self) -> int:
        return len(self.white_listed)

    @property
    def passed(self) -> bool:
        """结论：全部通过（无 true leak、无重扫描遗漏、无不可判定文件）。"""
        return (self.total_true == 0 and self.re_scan_hits == 0
                and not self.unverifiable)

    @property
    def elapsed(self) -> float:
        if self._start is not None and self._end is not None:
            return self._end - self._start
        return 0.0

    def render(self) -> str:

        lines: List[str] = []
        lines.append("=" * 60)
        lines.append(self.title or "不动脱敏审计报告")
        lines.append("=" * 60)
        verdict = "通过（无 true leak）" if self.passed else "未通过（发现 true leak）"
        lines.append(f"审计结论：{verdict}")
        lines.append(f"耗时：{self.elapsed:.1f} 秒")
        lines.append(f"已扫描输出文件数：{self.files_checked}")
        lines.append(f"原文敏感串数：{self.mapping_keys_checked}")
        lines.append(f"白名单命中：{self.total_white}（按设计保留，非泄漏）")
        lines.append(f"真泄漏：{self.total_true}")
        lines.append(f"引擎重扫描遗漏：{self.re_scan_hits}")
        if self.unverifiable:
            lines.append(f"⚠ 无法判定（抽取失败/空文本）：{len(self.unverifiable)} 个文件")
        lines.append("")
        if self.white_listed:
            lines.append("--- 白名单命中（按设计保留） ---")
            for h in self.white_listed[:50]:
                lines.append(f"  [白名单] 『{h.needle}』 在 {os.path.basename(h.file)}"
                             f"（{h.context}）")
            lines.append("")
        if self.leaks:
            lines.append("--- ⚠ 真泄漏（须修复） ---")
            for h in self.leaks[:50]:
                # r359：h.context 已在括号内给出，此前下一行再原样输出一次
                # （同一段上下文连续重复两遍），删掉重复行。
                lines.append(f"  [真泄漏] 『{h.needle}』 在 {os.path.basename(h.file)}"
                             f"（{h.context}）")
            lines.append("")
        if self.re_scan_hits:
            lines.append(f"--- ⚠ 引擎重扫描：发现 {self.re_scan_hits} 处未脱敏实体 ---")
            if self.suggestions:
                lines.append("  建议：")
                for s in self.suggestions:
                    lines.append(f"    · {s}")
            lines.append("")
        if self.unverifiable:
            lines.append("--- ⚠ 无法判定（抽取失败/空文本，须人工复核） ---")
            for fp in self.unverifiable[:50]:
                lines.append(f"  [无法判定] {os.path.basename(fp)}")
            if len(self.unverifiable) > 50:
                lines.append(f"  …… 另有 {len(self.unverifiable) - 50} 个")
            lines.append("")
        if self.suggestions and not self.leaks and not self.re_scan_hits:
            lines.append("--- 建议 ---")
            for s in self.suggestions:
                lines.append(f"  · {s}")
        lines.append("")
        lines.append("--- 合规提醒 ---")
        lines.append("  1. 任何工具识别率都不是 100%，审计通过 ≠ 人工确认。")
        lines.append("  2. 脱敏时若开启「生成映射表」，映射表就是还原的唯一凭据，")
        lines.append("     须本机妥善保管；加密表丢失密码无法恢复。r93 起默认不生成映射表，")
        lines.append("     此时缺少原文清单，审计只能依赖引擎重扫。")
        lines.append("  3. 脱敏稿件对外提供须按本单位保密与案件管理制度执行。")
        lines.append("")
        return "\n".join(lines)


def _norm(s: str) -> str:
    return _re.sub(r"\s+", "", s or "").lower()


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except Exception as exc:
        return f"__ERR__{exc}"


def _extract_docx_text(path: str) -> str:
    """docx 包：所有 w:t XML 文本拼接（跳过修订/批注区）。"""
    if etree is None:
        return ""
    try:
        import zipfile
        out = []
        W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if not name.lower().endswith(".xml"):
                    continue
                data = z.read(name)
                if b"<w:t" not in data and b"<t" not in data:
                    continue
                try:
                    root = etree.fromstring(data)
                except Exception:
                    continue
                for t in root.iter("{%s}t" % W):
                    if t.text:
                        out.append(t.text)
        return "\n".join(out)
    except Exception as exc:
        return f"__ERR__{exc}"


def _extract_ole_text(path: str) -> str:
    """二进制 .doc/.wps：按 UTF-16LE 0/1 两个对齐位解码，取文本度高的。

    r401：修复与 ole_handler 同族的奇偏移死代码——padded 恒为偶数长度，
    旧代码 padded[1:] 恒为奇数长度，UTF-16LE 解码恒抛 truncated data，
    奇偏移视图从不执行：文本恰落在奇偏移的 .doc 抽取出全乱码，残留
    自检因抽不到真实文本而静默放行（明文残留漏报）。复用 ole_handler
    ._utf16_views 的偶长度视图生成，两对齐位都可解码。
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except Exception as exc:
        return f"__ERR__{exc}"
    texts = ole_handler._utf16_views(raw)
    # 只取文本度高于阈值的对齐位（低质文档可能全是乱码）
    kept = []
    for text in texts:
        ratio = len(ole_handler._TEXTY.findall(text)) / max(1, len(text))
        if ratio >= 0.15:
            kept.append(text)
    return "\n".join(kept) if kept else ""


def extract_text(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pdf" and pdfium is not None:
            with pdfium.PdfDocument(path) as pdf:
                return "\n".join(
                    pdf[i].get_textpage().get_text_range() for i in range(len(pdf))
                )
        if ext == ".docx":
            return _extract_docx_text(path)
        if ext in (".doc", ".wps"):
            return _extract_ole_text(path)
        if ext in (".txt", ".md", ".csv"):
            return _read_text(path)
        if ext in (".xlsx", ".xlsm"):
            # Excel 按所有表单文本拼接
            try:
                import zipfile
                W = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                out = []
                with zipfile.ZipFile(path) as z:
                    for name in z.namelist():
                        if not name.lower().endswith(".xml"):
                            continue
                        try:
                            root = etree.fromstring(z.read(name))
                        except Exception:
                            continue
                        for sh in root.iter("{%s}sheetData" % W):
                            for row in sh:
                                cells = [c.text or "" for c in row.iter("{%s}c" % W)]
                                out.append("\t".join(cells))
                return "\n".join(out)
            except Exception as exc:
                return f"__ERR__{exc}"
    except Exception as exc:
        return f"__ERR__{exc}"
    return ""


def _context_of(path: str, needle: str, span: int = _CONTEXT_SPAN,
                *, include_needle: bool = True) -> str:
    """取 needle 在脱敏输出中的上下文片段（用于白名单判定与人工复核）。

    Args:
        path: 文件路径。
        needle: 命中原文。
        span: 左右各取多少字。
        include_needle: True=窗口含 needle 全文（白名单判定需要——
            「人民法院」等白名单词可能正是 needle 的组成部分，去掉就误判）；
            False=只返回 needle 之外的左右两段，供展示，避免与「原文」列重复。
    """
    raw = extract_text(path)
    flat = _norm(raw)
    needle_n = _norm(needle)
    i = flat.find(needle_n)
    if i < 0:
        return ""
    s = max(0, i - span)
    e = min(len(flat), i + len(needle_n) + span)
    if include_needle:
        return flat[s:e]
    # r359：展示口径——排除 needle 本身，左右两段用省略号连接。
    left = flat[s:i].strip()
    right = flat[i + len(needle_n):e].strip()
    if left and right:
        return left + " …… " + right
    return left or right


def context_of(path: str, needle: str, span: int = _CONTEXT_SPAN) -> str:
    """公开包装：取 needle 的展示用上下文（不含 needle 本身，避免重复显示）。"""
    return _context_of(path, needle, span, include_needle=False)


def norm_text(s: str) -> str:
    """公开包装：文本归一化（供复核台「上下文预览」复用）。"""
    return _norm(s)


def _find_output_files(root: str) -> List[str]:
    """找 `*_脱敏.*` 输出文件（含子目录）"""
    out = []
    if not os.path.isdir(root):
        return out
    for dp, dn, fn in os.walk(root):
        for f in fn:
            if f.lower().endswith(
                (".docx", ".doc", ".wps", ".pdf", ".txt", ".md", ".csv",
                 ".xlsx", ".xlsm")
            ) and _OUT_SUFFIX in f:
                out.append(os.path.join(dp, f))
    return sorted(out)


def _find_mapping_files(root: str) -> List[str]:
    """找映射表（当前目录 + 子目录各输出根下）"""
    out = []
    if not os.path.isdir(root):
        return out
    for dp, dn, fn in os.walk(root):
        for f in fn:
            if f == MAPPING_FILENAME or f.endswith(".map"):
                out.append(os.path.join(dp, f))
    return sorted(out)


def build_whitelist_patterns(user_words: Optional[Sequence[str]] = None,
                             extra: Sequence[_re.Pattern] = ()) -> List[_re.Pattern]:
    patterns = list(extra)
    for w in user_words or []:
        if w.strip():
            patterns.append(_re.compile(w.strip()))
    return _DEFAULT_WHITELIST_PATTERNS + patterns


def audit_verify(output_root: str, mapping_files: Optional[Sequence[str]] = None,
                 password: str = "", whitelist_words: Optional[Sequence[str]] = None,
                 no_run: bool = False, log: Optional[Callable[[str], None]] = None) -> AuditReport:
    """对脱敏输出做审计核验（核心入口）。

    :param output_root: 脱敏输出所在的根目录
    :param mapping_files: 映射表路径列表（不传则从 output_root 自动查找）
    :param password: 映射表密码
    :param whitelist_words: 额外白名单词（逗号 / 空格分隔）
    :param no_run: 审计本身不重跑脱敏（在 CLI 意义下，这里总是 true）
    :param log: 回调日志
    """
    created = _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(_time.time()))
    report = AuditReport(title="不动脱敏审计报告", created=created)
    report._start = _time.time()
    report.roots.append(output_root)
    if log:
        log(f"[audit] 审计输出根：{output_root}")

    if mapping_files is None:
        mapping_files = _find_mapping_files(output_root)
    if not mapping_files:
        if log:
            log("[audit] 未找到映射表，无法审计")
        report.suggestions.append(
            "未找到脱敏映射表（.map），审计无法进行。r93 起本工具默认不生成映射表；"
            "如需做原文残留审计，请在脱敏前开启「生成映射表」。")
        return report

    out_files = _find_output_files(output_root)
    report.files_checked = len(out_files)
    whitelist_pats = build_whitelist_patterns(whitelist_words)

    # ---- 第一重：原文敏感串残留扫描 ----
    # r585：命中口径与 pipeline 产物自检（output_audit.audit_output）合一——
    # 边界守卫（r498/r523）+ 假名覆盖判定（r585）走同一核心
    # find_residual_keys，CLI 报告与五态自检不再各报各的。
    from .formats.output_audit import build_audit_context, find_residual_keys
    from .textnorm import normalize_for_key
    for mp in mapping_files:
        try:
            store = MappingStore.load(mp, password)
        except Exception as exc:
            if log:
                log(f"[audit] 映射表载入失败 {mp}：{exc}")
            report.suggestions.append(f"映射表载入失败：{mp} ({exc})")
            continue
        report.mapping_keys_checked += len(store.entries)
        actx = build_audit_context(store)
        for fp in out_files:
            if not os.path.isfile(fp):
                continue
            raw = extract_text(fp)
            if not raw or raw.startswith("__ERR__"):
                # r401：不可判定 ≠ 通过。登记为 unverifiable，passed 判 False，
                # 产物含明文也不会被静默放行（旧实现直接 continue）。
                # r585 修正：错误前缀判定改在归一化**之前**——_norm 会把
                # __ERR__ 小写化，旧判据永远不命中，本登记实为死代码。
                if fp not in report.unverifiable:
                    report.unverifiable.append(fp)
                if log:
                    log(f"  [无法判定] 抽取失败/空文本：{os.path.basename(fp)}")
                continue
            flat = normalize_for_key(raw)
            for p in find_residual_keys(flat, actx):
                ctx = _context_of(fp, p)
                kind = "whitelist" if any(pat.search(ctx) for pat in whitelist_pats) \
                    else "leak"
                hit = AuditHit(fp, p, ctx, kind)
                if kind == "whitelist":
                    report.white_listed.append(hit)
                else:
                    report.leaks.append(hit)
                # r401：日志按实际 kind 分流（旧代码打印字面量
                # " else [leak]"，白名单命中也挂错联，泄漏命中无记录）。
                if log:
                    tag = "白名单" if kind == "whitelist" else "⚠真泄漏"
                    log(f"  [{tag}] {p} 在 {os.path.basename(fp)}")
                # 记录磁盘上的单份文件详细扫描结果
                report.files.setdefault(fp, {})
                report.files[fp][p] = kind

    # ---- 第二重：引擎重扫描 ----
    # 扫描“脱敏后”的文本时，已知假名与原文型实体混在一起（假名本身也是合法
    # 汉语姓名/机构名，会被引擎重新识别为代表原名的实体）——会误报出 73 处“重
    # 扫描遗漏”，把假名全数 token 化后再扫，才能看到真正的未脱敏原文：
    # 1) 把全部假名替换成不可视的 "PN_<t>_<i>" 记号（字面不匹配人名等模式）；
    # 2) 用空映射跑规则引擎，扫出来的所有实体 = 假名覆盖不到的原文 = 漏脱。
    # 注意：输出文件的行内可能有换行/空格断开假名（docx run 断裂），因此 token
    # 化不是简单的字符串替换，而是用「每字中间均可有空白」的正则来匹配。
    cfg = RedactConfig()
    cfg.use_ner = "off"          # 纯规则口径，确定性最高
    eng_cache: Optional[RedactionEngine] = None
    pseudonyms: List[Tuple[str, str]] = []
    for mp in mapping_files:
        try:
            _s = MappingStore.load(mp, password)
        except Exception:
            continue
        _i = 0
        # 按从长到短排序，避免短假名先 token 化把长剑（原文）截断
        for (t, o), v in sorted(_s.entries.items(), key=lambda kv: -len(kv[1])):
            pseudonyms.append((v, "PN_%s_%d" % (t, _i)))
            _i += 1

    def _tokenize(text: str) -> str:
        for pn, token in pseudonyms:
            if not pn:
                continue
            # 把各字符拆开，字符间允许任意空白（换行/空格/制表/\x00）
            chars = [_re.escape(ch) + r"(?:[ \t\n\r\x00]*)" for ch in pn]
            pattern = _re.compile("(" + "".join(chars) + ")")
            text = pattern.sub(lambda m: token, text)
        return text

    for fp in out_files:
        if not os.path.isfile(fp):
            continue
        text = extract_text(fp)
        if not text or text.startswith("__ERR__"):
            # r401：同第一重——登记不可判定，不静默跳过
            if fp not in report.unverifiable:
                report.unverifiable.append(fp)
            if log:
                log(f"  [无法判定] 抽取失败/空文本：{os.path.basename(fp)}")
            continue
        try:
            text = _tokenize(text)
            eng = eng_cache or RedactionEngine(cfg)
            if eng_cache is None:
                eng_cache = eng
            ft = FoldedText(text)
            spans = eng.find(ft, MappingStore())
            # J-0273：逐文件计数（旧实现把全局累计值 report.re_scan_hits
            # 存进每份文件的 dict，多文件时前序文件数字被后续命中污染，
            # 文档级门禁据此判定会误扩散）。
            file_rescan = 0
            for s in spans:
                report.re_scan_hits += 1
                file_rescan += 1
                if log:
                    log(f"  [重扫描] '{s.text}' ({s.type}) in {os.path.basename(fp)}")
            if file_rescan:
                report.files.setdefault(fp, {})
                report.files[fp]["re_scan"] = file_rescan
        except Exception as exc:
            if log:
                log(f"[audit] 重扫描 {os.path.basename(fp)} 失败：{exc}")

    report._end = _time.time()

    # ---- 结论 ----
    if report.total_true > 0:
        report.suggestions.append("发现原文敏感串残留在脱敏输出中，须人工复核并修复。")
    if report.re_scan_hits > 0:
        report.suggestions.append("引擎重扫描发现未脱敏实体，检查脱敏覆盖范围或重新跑批。")
    if not report.total_true and not report.re_scan_hits and not report.unverifiable:
        report.suggestions.append("审计通过。建议仍需人工抽检（map + 输出文件）。")
    if report.unverifiable:
        report.suggestions.append(
            "%d 个产物文件文本抽取失败或为空，无法自动判定是否残留，"
            "请人工复核（--use-com 转换路径重跑，或改用可抽取格式归档）。"
            % len(report.unverifiable))
    if log:
        log(f"[audit] 结论：白名单 {report.total_white} / 真泄漏 {report.total_true} / "
            f"重扫描 {report.re_scan_hits} / 无法判定 {len(report.unverifiable)}")
    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="audit",
        description="不动脱敏审计：核验原文敏感串是否残留于脱敏输出中",
    )
    p.add_argument("-i", "--input", required=True,
                   help="脱敏输出所在的根目录（含 *_脱敏 文件 + 脱敏映射表.map）")
    p.add_argument("--password", default="",
                   help="映射表口令（若加密）")
    p.add_argument("--whitelist", default="",
                   help="额外白名单词，逗号分隔")
    p.add_argument("--no-run", action="store_true",
                   help="审计本地下已有 *_脱敏 输出（不重跑脱敏）")
    p.add_argument("--out", default="",
                   help="文本报告输出路径")
    p.add_argument("--json-out", default="",
                   help="JSON 报告输出路径")
    p.add_argument("--title", default="不动脱敏审计报告",
                   help="报告标题")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)

    if not os.path.isdir(args.input):
        print(f"[audit] 目录不存在：{args.input}", file=sys.stderr)
        return 2

    # 让 stdout 支持中文（Windows 控制台）
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    ret = 0
    report = audit_verify(
        args.input,
        password=args.password,
        whitelist_words=[w.strip() for w in args.whitelist.split(",") if w.strip()],
        no_run=args.no_run,
        log=lambda m: print(m, flush=True),
    )
    print(report.render())
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(report.render())
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump({
                "title": report.title,
                "created": report.created,
                "passed": report.passed,
                "total_true": report.total_true,
                "total_white": report.total_white,
                "re_scan_hits": report.re_scan_hits,
                "unverifiable": report.unverifiable,
                "suggestions": report.suggestions,
                "leaks": [h.to_dict() for h in report.leaks],
                "whitelisted": [h.to_dict() for h in report.white_listed],
            }, fh, ensure_ascii=False, indent=2)
    if not report.passed:
        ret = 1
    return ret


if __name__ == "__main__":
    sys.exit(main())
