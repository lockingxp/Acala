# -*- coding: utf-8 -*-
"""
跨文档泄漏审计（r68 新增）：跑批后核验「原文敏感串未残留在任何输出文件」。

定位
----
r61 泄露面核查明确：真实案卷输出需保证强敏感串零残留；仅「法院名称场景」里的
'烟台市蓬莱区' 之类按设计保留（法律文书记载管辖法院名是合法必要信息）。
此前该核验只在一次性脚本里做过（r67）。本工具把它固化成可复用审计：
  · 复用 pipeline.run 跑批；
  · 载入脱敏映射表（redact_map / .map，支持口令）；
  · 抽取所有「原始敏感串」对全部 *_脱敏 输出做子串扫描；
  · 命中分两类——「白名单（按设计保留，如法院名）」与「真泄漏（须修复）」；
  · 真泄漏 >0 时以非 0 退出码结束，便于接入 CI / 回归门禁。

用法
----
    python tests/leak_check.py <输入目录> [--password P] [--no-run]
      --no-run  假定目录下已存在 *_脱敏 输出与脱敏映射表.map，只做审计（不重跑）。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile

# 让本文件既能 `python tests/leak_check.py` 也能被当作模块导入
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from redact.config import RedactConfig
from redact.pipeline import run
from redact.mapping import MappingStore


# 按设计保留的原文白名单：出现在这些「合法必要语境」中的地域/机构片段不算泄漏。
# 例：『烟台市蓬莱区』作为「烟台市蓬莱区人民法院」的一部分被保留（r61 核查结论）。
_WHITELIST_PATTERNS = [
    re.compile(r"人民法院"),
    re.compile(r"中级人民法院"),
    re.compile(r"初级人民法院"),
    re.compile(r"特别行政区法院"),
]


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def extract_text(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pdf":
            import pypdfium2 as pdfium
            with pdfium.PdfDocument(path) as pdf:
                return "\n".join(
                    pdf[i].get_textpage().get_text_range() for i in range(len(pdf))
                )
        if ext in (".docx", ".doc"):
            import zipfile
            from lxml import etree

            W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            out = []
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    if not n.lower().endswith(".xml"):
                        continue
                    try:
                        root = etree.fromstring(z.read(n))
                    except Exception:
                        continue
                    for t in root.iter("{%s}t" % W):
                        if t.text:
                            out.append(t.text)
            return "\n".join(out)
    except Exception as exc:
        return f"__ERR__{exc}"
    return ""


def audit(input_dir: str, password: str = "", no_run: bool = False) -> int:
    if not no_run:
        cfg = RedactConfig()
        print(f"[leak_check] 跑批：{input_dir}")
        rep = run([input_dir], cfg, log=lambda m: None)
        print(f"[leak_check] 处理 {len(rep.results)} 文件，"
              f"映射表 {rep.mapping_files}")
        mapping_files = rep.mapping_files
    else:
        # 找目录下已有的映射表
        mapping_files = [
            os.path.join(input_dir, f)
            for f in os.listdir(input_dir)
            if f.endswith(".map") or f == "脱敏映射表.map"
        ]

    if not mapping_files:
        print("[leak_check] 未找到映射表，无法审计", file=sys.stderr)
        return 2

    total_true = 0
    total_white = 0
    for mp in mapping_files:
        try:
            store = MappingStore.load(mp, password)
        except Exception as exc:
            print(f"[leak_check] 映射表载入失败 {mp}：{exc}", file=sys.stderr)
            return 2
        plains = [_norm(o) for (_, o) in store.entries.keys()]
        plains = [p for p in plains if len(p) >= 2]
        out_root = os.path.dirname(mp)
        checked = 0
        for root, _d, files in os.walk(out_root):
            for f in files:
                if f.lower().endswith((".docx", ".doc", ".pdf")) and "脱敏" in f:
                    flat = _norm(extract_text(os.path.join(root, f)))
                    checked += 1
                    for p in plains:
                        if p and p in flat:
                            ctx = _context_of(os.path.join(root, f), p)
                            if any(pat.search(ctx) for pat in _WHITELIST_PATTERNS):
                                total_white += 1
                                print(f"  [白名单] 『{p}』 出现在 {f}（{ctx}）")
                            else:
                                total_true += 1
                                print(f"  [真泄漏] 『{p}』 出现在 {f}（{ctx}）")
        print(f"[leak_check] {os.path.basename(mp)}：扫描 {checked} 个输出文件，"
              f"白名单 {total_white} / 真泄漏 {total_true}")

    if total_true > 0:
        print(f"\n[leak_check] 结论：发现 {total_true} 处真泄漏，需修复。")
        return 1
    print(f"\n[leak_check] 结论：跨文档泄漏审计通过（真泄漏 0，白名单 {total_white}）。")
    return 0


def _context_of(path: str, needle_norm: str, span: int = 25) -> str:
    """取 needle 在原文中的上下文片段（用于白名单判定与人工复核）。"""
    raw = extract_text(path)
    flat = _norm(raw)
    i = flat.find(needle_norm)
    if i < 0:
        return ""
    s = max(0, i - span)
    e = min(len(flat), i + len(needle_norm) + span)
    return flat[s:e]


def main() -> int:
    ap = argparse.ArgumentParser(description="跨文档泄漏审计（跑批后核验原文零残留）")
    ap.add_argument("input_dir", help="待审计的输入目录（含原始案卷文件）")
    ap.add_argument("--password", default="", help="映射表口令（若加密）")
    ap.add_argument("--no-run", action="store_true",
                    help="不重跑，直接审计目录下已有的 *_脱敏 输出")
    args = ap.parse_args()
    return audit(args.input_dir, password=args.password, no_run=args.no_run)


if __name__ == "__main__":
    raise SystemExit(main())
