# -*- coding: utf-8 -*-
"""
版本间 span 差分工具：把两个版本的识别结果放在同一批真实文档上逐条对比。

用途
----
改完规则/词典后，光看「探针全绿」不够——真实案卷里可能悄悄多脱或少脱。
本工具对同一批 docx 跑两个引擎，输出：
  * 新增命中（可能修好了漏脱，也可能引入了误报——需人工过一眼）
  * 消失命中（回退风险；若是前缀补全导致的「短串变长串」则属正常）

用法
----
    # 1) 先把某个历史版本还原成一个可导入的包目录（含 redact/ 子目录）
    python tests/spans_diff.py --old <旧版本包根目录> --new <当前包根目录> \
                              --docs "C:/Users/john/Desktop/某案卷目录"

    # 也可以直接对比「当前源码」与「某次归档补丁」：
    #   旧版本 = _patch_baseline/snapshot 叠加 dist/archive/*.zip 里的 app/redact/*.py

输出为终端报告 + 两份 JSON（--out-dir 可指定落盘目录）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import zipfile
from collections import Counter

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
TEXT_TAGS = ("{%s}t" % W, "{%s}delText" % W, "{%s}instrText" % W)
BLOCK_TAGS = ("{%s}p" % W,)


def _collect_docx_blocks(path: str):
    """从 docx 包里按「段落」切块，跨 run 拼接（与实际脱敏流程一致）。"""
    out = []
    try:
        zin = zipfile.ZipFile(path)
    except Exception:
        return out
    for name in sorted(zin.namelist()):
        if not name.lower().endswith(".xml"):
            continue
        data = zin.read(name)
        if b"<w:t" not in data[:20000] and b"<w:t" not in data[-20000:]:
            continue
        try:
            root = etree.fromstring(data, etree.XMLParser(remove_blank_text=False))
        except Exception:
            continue
        for els in _collect_blocks(root):
            joined = "".join((e.text or "") for e in els)
            if joined.strip():
                out.append((name, joined))
    return out


def _collect_blocks(root):
    from redact.formats.ooxml_text import collect_blocks
    return collect_blocks(root, TEXT_TAGS, BLOCK_TAGS)


def _dump(engine_root: str, docs_dir: str):
    """在指定引擎上跑一遍文档，返回 span 列表。"""
    sys.path.insert(0, os.path.abspath(engine_root))
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText
    from redact.ner import get_ner

    cfg = RedactConfig()
    cfg.use_ner = "dict"
    eng = RedactionEngine(cfg, ner=get_ner("dict"))

    spans = []
    for fn in sorted(os.listdir(docs_dir)):
        if not fn.lower().endswith((".docx", ".wps")):
            continue
        path = os.path.join(docs_dir, fn)
        for bi, (part, joined) in enumerate(_collect_docx_blocks(path)):
            folded = FoldedText(joined)
            for s in eng.find(folded, MappingStore()):
                rs, re_ = folded.to_raw_span(s.f_start, s.f_end)
                spans.append([fn, part, bi, s.type, joined[rs:re_]])
    return spans


def _key(x):
    return (x[0], x[1], x[2], x[3], x[4])


def main() -> None:
    ap = argparse.ArgumentParser(description="版本间 span 差分（真实文档回归）")
    ap.add_argument("--old", required=True, help="旧版本包根目录（含 redact/）")
    ap.add_argument("--new", required=True, help="新版本包根目录（含 redact/）")
    ap.add_argument("--docs", required=True, help="真实文档目录（docx/wps）")
    ap.add_argument("--out-dir", default=None, help="JSON 落盘目录（默认不落盘）")
    args = ap.parse_args()

    # 注意：两个引擎同名包 redact/，先算旧版，再切 sys.path 算新版。
    old_spans = _dump(args.old, args.docs)
    for m in [k for k in list(sys.modules) if k == "redact" or k.startswith("redact.")]:
        del sys.modules[m]
    sys.path = [p for p in sys.path if os.path.abspath(p) != os.path.abspath(args.old)]
    new_spans = _dump(args.new, args.docs)

    oc = Counter(_key(x) for x in old_spans)
    nc = Counter(_key(x) for x in new_spans)
    added, removed = nc - oc, oc - nc

    print(f"旧版 {len(old_spans)} span  ->  新版 {len(new_spans)} span"
          f"   (+{sum(added.values())} / -{sum(removed.values())})")
    print()
    print("--- 类型分布 ---")
    do, dn = Counter(x[3] for x in old_spans), Counter(x[3] for x in new_spans)
    for t in sorted(set(do) | set(dn)):
        a, b = do.get(t, 0), dn.get(t, 0)
        flag = "" if a == b else (f"  +{b - a}" if b > a else f"  -{a - b}")
        print(f"  {t:14s} 旧={a:<5d} 新={b:<5d}{flag}")
    print()
    print("--- 消失命中（回退检查）---")
    for k, v in sorted(removed.items()):
        print(f"  x{v} [{k[3]}] {k[0]} :: {k[4]!r}")
    print()
    print("--- 新增命中（人工核对误报）---")
    for k, v in sorted(added.items()):
        print(f"  x{v} [{k[3]}] {k[0]} :: {k[4]!r}")

    if args.out_dir:
        os.makedirs(args.out_dir, exist_ok=True)
        for name, data in (("spans_old.json", old_spans), ("spans_new.json", new_spans)):
            with open(os.path.join(args.out_dir, name), "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
        print(f"\nJSON 已落盘：{args.out_dir}")


if __name__ == "__main__":
    main()
