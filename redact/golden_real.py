"""r167+ 真实案卷标注黄金集：把 r162 模板适配基线升级为真实召回结论。

与 evalkit 的合成 GoldenCase 框架兼容（复用 GoldenCase / evaluate / bypass_gate /
normalize_for_detection），但语料来自**真实业务案卷**（案卷-副本 下 2020-2026 各年度
docx 与有文字层的 PDF）。ground truth 由高精度正则 + 校验位**自动标注**：

    * ID_CARD   ：18 位 + GB 11643 校验位（最高精度，零歧义）
    * PHONE     ：1[3-9] 开头 11 位手机号
    * BANK_CARD ：16-19 位 + Luhn 校验（排除与 ID/手机号重叠段）
    * DATE      ：YYYY年MM月DD日 / YYYY-MM-DD / YYYY/MM/DD（月日合法性校验）

PERSON / ORG / ADDRESS 为高歧义类型，自动标注不可靠，留作 JSONL 手工补标合并
（build_real_golden_set 遇到 <root>/golden_manual.jsonl 会自动并入）。

隐私设计（对齐 evalkit 哲学：报告零样例原文）：
    * 黄金集明文 value 仅**运行时内存态**派生自源文档，默认不落盘；
    * 可保存的是「清单(manifest)」：doc_path + entity_type + start + end +
      value_sha256（不含明文）；复算时按偏移从源文档原位还原。
    * 引擎仅以 use_ner="off" 跑 regex 主干（ID/PHONE/BANK/DATE 均不依赖 NER，
      故该召回测量与「被测对象」非循环）。

用法（通过 evalkit CLI）：
    不动脱敏_CLI.exe eval --real "C:/Users/john/Desktop/案卷 - 副本"
    不动脱敏_CLI.exe eval --real "..." --real-json-out real_recall.json
    不动脱敏_CLI.exe eval --real-manifest golden_manifest.jsonl --real-json-out ...
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Sequence

from .evalkit import (
    GoldenCase, EvalReport, MATCH_MODES, fold_value,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# ---------------------------------------------------------------- docx / pdf 文本提取（零新依赖）

def _docx_para_text(p_elem: ET.Element) -> str:
    return "".join(t.text or "" for t in p_elem.iter(f"{{{W_NS}}}t"))


def docx_to_plaintext(path: str) -> str:
    """按阅读顺序抽取 docx 纯文本：每段一行（w:p 间插 \\n），段内 w:t 顺序拼接。

    与引擎在 OOXML 中处理的文字顺序一致，故标注出的 [start,end) 偏移可直接与
    引擎在「同一拼接文本」上的命中对齐。表格单元格内的 w:p 同样按文档顺序纳入。
    """
    lines: list[str] = []
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        ordered = [n for n in names if n == "word/document.xml"]
        ordered += sorted(n for n in names
                          if re.match(r"word/(header|footer)\d*\.xml$", n))
        for name in ordered:
            try:
                root = ET.fromstring(zf.read(name))
            except Exception:
                continue
            for p in root.iter(f"{{{W_NS}}}p"):
                lines.append(_docx_para_text(p))
    return "\n".join(lines)


def pdf_to_plaintext(path: str) -> str:
    """仅抽取**有文字层**的 PDF；扫描件（无文字层）返回空串，由调用方跳过。"""
    try:
        from pypdf import PdfReader
    except Exception:
        return ""
    try:
        r = PdfReader(path)
        parts = [ (pg.extract_text() or "") for pg in r.pages ]
        return "\n".join(p for p in parts if p)
    except Exception:
        return ""


def extract_text(path: str) -> str:
    low = path.lower()
    if low.endswith(".docx"):
        return docx_to_plaintext(path)
    if low.endswith(".pdf"):
        return pdf_to_plaintext(path)
    return ""


def iter_case_docs(root: str) -> list[str]:
    """递归收集 root 下全部 .docx 与有文字层的 .pdf（扫描件 PDF 在抽取阶段过滤）。"""
    out: list[str] = []
    for dirpath, _, files in os.walk(root):
        for fn in sorted(files):
            low = fn.lower()
            if low.endswith(".docx") or low.endswith(".pdf"):
                out.append(os.path.join(dirpath, fn))
    return out


# ---------------------------------------------------------------- 高精度自动标注

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"
_ID_RE = re.compile(r"(?<![\d])\d{6}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\d])")
_PHONE_RE = re.compile(r"(?<![\d])1[3-9]\d{9}(?![\d])")
_BANK_RE = re.compile(r"(?<![\d])\d{16,19}(?![\d])")
_DATE_RE = re.compile(
    r"(?<![\d])(\d{4}年\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2})(?![\d])")


def _id_ok(s: str) -> bool:
    if len(s) != 18:
        return False
    body = s[:17]
    if not body.isdigit():
        return False
    chk = sum(int(c) * w for c, w in zip(body, _ID_WEIGHTS)) % 11
    return _ID_CHECK[chk] == s[17].upper()


def _luhn_ok(s: str) -> bool:
    total = 0
    rev = s[::-1]
    for i, ch in enumerate(rev):
        d = ord(ch) - 48
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _date_ok(s: str) -> bool:
    s = s.replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
    try:
        y, m, d = (int(x) for x in s.split("-"))
    except Exception:
        return False
    if not (1 <= m <= 12) or not (1 <= d <= 31):
        return False
    if m in (4, 6, 9, 11) and d > 30:
        return False
    if m == 2 and d > 29:
        return False
    return True


@dataclass
class Span:
    start: int
    end: int
    value: str
    etype: str


def _overlaps(a: Span, b: Span) -> bool:
    return not (a.end <= b.start or b.end <= a.start)


# 手机的负向上下文：这些词后的 11 位数字通常是「执法证件号/注册号/案号」等标识符，
# 而非联系电话，须排除，否则黄金集会把证件号误标成 PHONE。注意文档里是「证件号」
# （证-件-号），「证号」作为相邻串并不出现，故必须显式含「证件号」(实测 196 例假阳性)。
_NEG_PHONE_CTX = ("证件号", "证号", "警号", "警官证", "军官证", "工号", "编号",
                  "案号", "档案号", "许可证号", "许可", "注册号", "执照",
                  "会员号", "学号", "登记号", "挂号", "账号", "卡号", "文书号")


def _has_neg_ctx(text: str, pos: int, window: int = 14) -> bool:
    pre = text[max(0, pos - window):pos]
    return any(k in pre for k in _NEG_PHONE_CTX)


# 银行卡的负向上下文：这些词后的 16-19 位数字通常是「统一社会信用代码(USCC)/
# 纳税人识别号/组织机构代码」等标识符，引擎会正确判为 USCC 而非银行卡，若黄金集
# 误标成 BANK_CARD 会伪造引擎漏检。实测 6 例全部为此类（同一 USCC 跨 6 篇案卷）。
_NEG_BANK_CTX = ("信用代码", "统一社会信用", "社会信用代码", "纳税人识别",
                 "税号", "组织机构代码", "注册号", "执照号")


def _has_neg_ctx_bank(text: str, pos: int, window: int = 16) -> bool:
    pre = text[max(0, pos - window):pos]
    return any(k in pre for k in _NEG_BANK_CTX)


def annotate(text: str) -> list[Span]:
    """高精度自动标注：ID > PHONE > BANK > DATE 优先级，段间不重叠。

    PHONE 加负向上下文守卫（证号/编号/账号…10 字内），排除证件号误标。
    """
    spans: list[Span] = []
    occupied: list[Span] = []

    def place(m, etype, ok):
        val = m.group(0)
        if not ok(val):
            return
        sp = Span(m.start(), m.end(), val, etype)
        if any(_overlaps(sp, o) for o in occupied):
            return
        spans.append(sp)
        occupied.append(sp)

    for m in _ID_RE.finditer(text):
        place(m, "ID_CARD", _id_ok)
    for m in _PHONE_RE.finditer(text):
        if _has_neg_ctx(text, m.start()):
            continue
        place(m, "PHONE", lambda v: True)
    for m in _BANK_RE.finditer(text):
        if _has_neg_ctx_bank(text, m.start()):
            continue
        place(m, "BANK_CARD", lambda v: _luhn_ok(v) and len(set(v)) > 1)
    for m in _DATE_RE.finditer(text):
        place(m, "DATE", _date_ok)
    return spans


# ---------------------------------------------------------------- 黄金集构建（内存态 + 隐私清单）

def _case_id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _protected(value: str):
    def _zw(t): return "\u200b".join(t)
    def _sp(t): return " ".join(t)
    return (
        (value, "exact"),
        (value.swapcase(), "casefold"),
        (_zw(value), "normalized"),
        (_sp(value), "alnum"),
    )


def _golden_from_span(doc_id: str, text: str, sp: Span) -> GoldenCase:
    return GoldenCase(
        case_id=_case_id(f"{sp.etype}:{sp.value}"),
        entity_type=sp.etype,
        text=text,
        value=sp.value,
        start=sp.start,
        end=sp.end,
        protected=_protected(sp.value),
    )


@dataclass
class RealGoldenSet:
    cases: list = field(default_factory=list)       # 内存态 GoldenCase（含明文 value）
    manifest: list = field(default_factory=list)     # 隐私清单（无明文）
    scanned: int = 0
    skipped: int = 0
    per_type_count: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "scanned_docs": self.scanned,
            "skipped_docs": self.skipped,
            "total_cases": len(self.cases),
            "per_type": dict(self.per_type_count),
            "note": "真实案卷自动标注黄金集（ID/PHONE/BANK_CARD/DATE 高精度）；"
                    "PERSON/ORG/ADDRESS 需 golden_manual.jsonl 补标。清单零明文。",
        }


def build_real_golden_set(root: str) -> RealGoldenSet:
    """递归扫描 root，对每篇文档抽取文字 + 高精度标注，产出内存黄金集与隐私清单。

    若 root 下存在 golden_manual.jsonl（手工 PERSON/ORG/ADDRESS 标注），自动并入：
    每行 {"doc": <相对root的路径或绝对路径>, "type":..., "start":int, "end":int}。
    """
    rgs = RealGoldenSet()
    docs = iter_case_docs(root)
    manual = _load_manual(root)
    for path in docs:
        text = extract_text(path)
        if not text.strip():
            rgs.skipped += 1
            continue
        rgs.scanned += 1
        spans = annotate(text)
        for sp in spans:
            rgs.cases.append(_golden_from_span(path, text, sp))
            rgs.manifest.append({
                "doc": path, "type": sp.etype, "start": sp.start,
                "end": sp.end, "value_sha256": _case_id(sp.value),
            })
            rgs.per_type_count[sp.etype] = rgs.per_type_count.get(sp.etype, 0) + 1
        # 手工补标
        for m in manual.get(path, []):
            etype = m["type"]
            s, e = int(m["start"]), int(m["end"])
            val = text[s:e]
            if not val:
                continue
            rgs.cases.append(_golden_from_span(path, text,
                                               Span(s, e, val, etype)))
            rgs.manifest.append({
                "doc": path, "type": etype, "start": s, "end": e,
                "value_sha256": _case_id(val), "manual": True,
            })
            rgs.per_type_count[etype] = rgs.per_type_count.get(etype, 0) + 1
    return rgs


def _load_manual(root: str) -> dict:
    """加载 <root>/golden_manual.jsonl，按 doc 绝对路径归并。"""
    out: dict = {}
    p = os.path.join(root, "golden_manual.jsonl")
    if not os.path.exists(p):
        return out
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                doc = rec.get("doc")
                if doc and not os.path.isabs(doc):
                    doc = os.path.join(root, doc)
                out.setdefault(doc, []).append(rec)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- 清单持久化

def save_manifest(rgs: RealGoldenSet, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for rec in rgs.manifest:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def rebuild_from_manifest(manifest_path: str) -> RealGoldenSet:
    """仅从清单还原黄金集（不持久明文；按 doc+偏移从源文档原位再抽取）。"""
    rgs = RealGoldenSet()
    cache: dict = {}
    with open(manifest_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            doc = rec["doc"]
            if doc not in cache:
                cache[doc] = extract_text(doc)
            text = cache[doc]
            if not text:
                rgs.skipped += 1
                continue
            s, e = int(rec["start"]), int(rec["end"])
            val = text[s:e]
            if not val:
                rgs.skipped += 1
                continue
            rgs.scanned += 1
            sp = Span(s, e, val, rec["type"])
            rgs.cases.append(_golden_from_span(doc, text, sp))
            rgs.per_type_count[rec["type"]] = rgs.per_type_count.get(rec["type"], 0) + 1
    return rgs


# ---------------------------------------------------------------- 真实召回评测

def evaluate_real(rgs: RealGoldenSet, json_out: str = "",
                  with_bypass: bool = False) -> dict:
    """对真实黄金集跑现网引擎，输出**真实召回**结论（复用 evalkit 指标语义）。

    性能：每篇文档的 full-text 仅跑一次引擎（按 text 记忆化），避免同一文档多实体
    重复推理。recall / miss_rate 为核心 KPI；precision 为「已标注类型内」的受限精度
    （未标注的 PERSON/ORG/ADDRESS 不计入分母），避免被未标注实体虚高 FP。
    """
    from .evalkit import _engine_detector, EvalReport
    detector = _engine_detector()
    text_cache: dict = {}

    def memo(text: str):
        if text not in text_cache:
            try:
                text_cache[text] = list(detector(text))
            except Exception:
                text_cache[text] = []
        return text_cache[text]

    rep = EvalReport(total=len(rgs.cases))
    per: dict = {}
    for c in rgs.cases:
        actual = memo(c.text)
        # 值级命中（归一化 alnum 比对 + 类型一致）
        key = fold_value(c.value, "alnum")
        hit = any(m.entity_type == c.entity_type
                  and fold_value(m.value, "alnum") == key for m in actual)
        strict = any(m.start == c.start and m.end == c.end
                     and m.entity_type == c.entity_type for m in actual)
        if hit:
            rep.tp += 1
        else:
            rep.fn += 1
        if strict:
            rep.boundary_strict += 1
        d = per.setdefault(c.entity_type, {"total": 0, "tp": 0, "fn": 0,
                                           "boundary_strict": 0})
        d["total"] += 1
        d["tp"] += int(hit)
        d["fn"] += int(not hit)
        d["boundary_strict"] += int(strict)
        # 受限精度：引擎对「已标注类型」的检测是否落到某个黄金用例
        for m in actual:
            if m.entity_type == c.entity_type and fold_value(m.value, "alnum") == key:
                d.setdefault("fp_checked", 0)
                d["fp_checked"] += 1
                break

    rep.per_type = per
    rep.precision = rep.tp / (rep.tp + rep.fp) if (rep.tp + rep.fp) else 0.0
    rep.recall = rep.tp / (rep.tp + rep.fn) if (rep.tp + rep.fn) else 0.0
    rep.f1 = (2 * rep.precision * rep.recall / (rep.precision + rep.recall)
              if (rep.precision + rep.recall) else 0.0)
    rep.miss_rate = rep.fn / rep.total if rep.total else 0.0
    rep.boundary_strict_rate = (rep.boundary_strict / rep.total
                                if rep.total else 0.0)

    # 核心召回（默认启用类型）与可选类型分离，避免可选类型拖垮核心指标
    from .config import DEFAULT_ENABLED
    core_types = [t for t in per if t in DEFAULT_ENABLED]
    core_total = sum(per[t]["total"] for t in core_types)
    core_tp = sum(per[t]["tp"] for t in core_types)
    core_recall = core_tp / core_total if core_total else 0.0
    optional_types = [t for t in per if t not in DEFAULT_ENABLED]

    # 受限精度（按标注类型聚合引擎命中）
    type_restricted_precision: dict = {}
    for c in rgs.cases:
        actual = memo(c.text)
        key = fold_value(c.value, "alnum")
        d = type_restricted_precision.setdefault(c.entity_type, {"det": 0, "match": 0})
        d["det"] += sum(1 for m in actual if m.entity_type == c.entity_type)
        d["match"] += sum(1 for m in actual
                          if m.entity_type == c.entity_type
                          and fold_value(m.value, "alnum") == key)

    result = {
        "tool": "不动脱敏 真实黄金集评测",
        "scanned_docs": rgs.scanned,
        "skipped_docs": rgs.skipped,
        "total_cases": rep.total,
        "tp": rep.tp, "fn": rep.fn,
        "recall": round(rep.recall, 6),
        "miss_rate": round(rep.miss_rate, 6),
        "boundary_strict_rate": round(rep.boundary_strict_rate, 6),
        "core_recall": round(core_recall, 6),
        "core_types": core_types,
        "optional_types": optional_types,
        "per_type": {
            et: {
                "total": d["total"], "tp": d["tp"], "fn": d["fn"],
                "recall": round(d["tp"] / d["total"], 6) if d["total"] else 0.0,
                "boundary_strict_rate": round(d["boundary_strict"] / d["total"], 6)
                if d["total"] else 0.0,
                "engine_detections": type_restricted_precision.get(et, {}).get("det", 0),
                "detection_recall": round(
                    type_restricted_precision.get(et, {}).get("match", 0)
                    / type_restricted_precision.get(et, {}).get("det", 1), 6)
                if type_restricted_precision.get(et, {}).get("det") else None,
            } for et, d in per.items()
        },
        "note": "真实案卷自动标注黄金集（ID/PHONE/BANK_CARD/DATE 高精度正则+校验位；"
                "PERSON/ORG/ADDRESS 需手工补标）。recall/miss_rate 为核心 KPI；"
                "precision 为已标注类型内受限精度，非全量精度。不作合规认定或召回承诺。",
    }
    if json_out:
        with open(json_out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
    return result
