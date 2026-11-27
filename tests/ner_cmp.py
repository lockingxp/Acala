# -*- coding: utf-8 -*-
"""NER 后端召回对比：在同一批真实文档上分别跑 dict / thulac 引擎，
对比最终 span 集合（type+text）与 NER 来源 span。

背景：get_ner() 单后端静默失效 bug 修复（第38轮）前，dict/thulac 单后端
模式的 NER 贡献全部被吞，两模式等效于纯规则；本脚本是修复后首次真实对比。
"""
from __future__ import annotations

import os
import sys
from collections import Counter

sys.path.insert(0, os.path.abspath("."))
from lxml import etree  # noqa: E402

from redact.config import RedactConfig  # noqa: E402
from redact.engine import RedactionEngine  # noqa: E402
from redact.mapping import MappingStore  # noqa: E402
from redact.textnorm import FoldedText  # noqa: E402
from redact.ner import get_ner  # noqa: E402

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
TEXT_TAGS = ("{%s}t" % W, "{%s}delText" % W, "{%s}instrText" % W)
BLOCK_TAGS = ("{%s}p" % W,)


def collect_docx_blocks(path):
    from redact.formats.ooxml_text import collect_blocks
    out = []
    import zipfile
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
        for els in collect_blocks(root, TEXT_TAGS, BLOCK_TAGS):
            joined = "".join((e.text or "") for e in els)
            if joined.strip():
                out.append((name, joined))
    return out


def dump(mode, docs_dir):
    cfg = RedactConfig()
    cfg.use_ner = mode
    eng = RedactionEngine(cfg, ner=get_ner(mode))
    spans = []
    for fn in sorted(os.listdir(docs_dir)):
        if not fn.lower().endswith((".docx", ".wps")):
            continue
        path = os.path.join(docs_dir, fn)
        for bi, (part, joined) in enumerate(collect_docx_blocks(path)):
            folded = FoldedText(joined)
            for s in eng.find(folded, MappingStore()):
                rs, re_ = folded.to_raw_span(s.f_start, s.f_end)
                spans.append((fn, part, bi, s.type, joined[rs:re_], s.source))
    return spans


def main():
    docs = os.environ.get("ACALA_BENCH_DOCS", "")
    if not docs:
        print("需设 ACALA_BENCH_DOCS=<案卷目录>")
        return
    print("=== 加载 dict 引擎 ===")
    d = dump("dict", docs)
    print(f"dict: {len(d)} span")
    print("=== 加载 thulac 引擎 ===")
    t = dump("thulac", docs)
    print(f"thulac: {len(t)} span")

    def key(x):
        return (x[0], x[3], x[4])  # fn, type, text —— 忽略 part/bi 跨段落重复

    dc = Counter(key(x) for x in d)
    tc = Counter(key(x) for x in t)
    only_d = dc - tc
    only_t = tc - dc
    common = dc & tc

    print(f"\n共有（fn+type+text）: {sum(common.values())}")
    print(f"dict 独有: {sum(only_d.values())}   thulac 独有: {sum(only_t.values())}")

    # NER 来源 span 统计（修复前应为 0）
    for name, data in (("dict", d), ("thulac", t)):
        ner_n = sum(1 for x in data if x[5] == "ner")
        print(f"  [{name}] source=ner 的 span: {ner_n}")

    print("\n--- 类型分布 ---")
    dt, tt = Counter(x[3] for x in d), Counter(x[3] for x in t)
    for ty in sorted(set(dt) | set(tt)):
        a, b = dt.get(ty, 0), tt.get(ty, 0)
        flag = "" if a == b else (f"  差{b - a:+d}" if b != a else "")
        print(f"  {ty:14s} dict={a:<5d} thulac={b:<5d}{flag}")

    print("\n--- dict 独有（thulac 漏识）---")
    for k, v in sorted(only_d.items()):
        print(f"  x{v} [{k[1]}] {k[0]} :: {k[2]!r}")

    print("\n--- thulac 独有（dict 漏识 / 或 thulac 误报）---")
    for k, v in sorted(only_t.items()):
        print(f"  x{v} [{k[1]}] {k[0]} :: {k[2]!r}")


if __name__ == "__main__":
    main()
