#!/usr/bin/env python3
"""r54 性能基线：cProfile 规则引擎热点 + 真实案卷 e2e 计时。

输出：热点函数 Top30（tottime 排序）+ 各阶段耗时，供优化前后对比。
"""
import sys
import os
import time
import cProfile
import pstats
import io

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText

DOCS = os.environ.get("ACALA_BENCH_DOCS", "")
if not DOCS:
    print("需设 ACALA_BENCH_DOCS=<案卷目录>")
    sys.exit(2)
if not DOCS:
    print("需设 ACALA_BENCH_DOCS=<案卷目录>")
    sys.exit(2)


def load_corpus():
    """读真实案卷 docx（zipfile+lxml 直读，与 spans_diff 同法）。"""
    import zipfile
    from lxml import etree
    from redact.formats.ooxml_text import collect_blocks
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    TEXT_TAGS = ("{%s}t" % W, "{%s}delText" % W, "{%s}instrText" % W)
    BLOCK_TAGS = ("{%s}p" % W,)
    texts = []
    for name in sorted(os.listdir(DOCS)):
        p = os.path.join(DOCS, name)
        if not os.path.isfile(p) or not name.lower().endswith(".docx"):
            continue
        try:
            zin = zipfile.ZipFile(p)
        except Exception:
            continue
        for zname in sorted(zin.namelist()):
            if not zname.lower().endswith(".xml"):
                continue
            data = zin.read(zname)
            if b"<w:t" not in data[:20000] and b"<w:t" not in data[-20000:]:
                continue
            try:
                root = etree.fromstring(data, etree.XMLParser(remove_blank_text=False))
            except Exception:
                continue
            for els in collect_blocks(root, TEXT_TAGS, BLOCK_TAGS):
                joined = "".join((e.text or "") for e in els)
                if joined.strip():
                    texts.append(joined)
    return texts


def eng_only(texts):
    """只用规则引擎（ner=None）跑 find，profile 规则热路径。"""
    eng = RedactionEngine(RedactConfig(), ner=None)
    t0 = time.perf_counter()
    n_spans = 0
    for t in texts:
        n_spans += len(eng.find(FoldedText(t), MappingStore()))
    dt = time.perf_counter() - t0
    total_kb = sum(len(t) for t in texts) / 1024
    return dt, total_kb, n_spans


def eng_full(texts):
    """完整脱敏路径：find + 假名生成（_org/_person 等在 generate 路径上）。"""
    from redact.engine import PseudonymGenerator
    eng = RedactionEngine(RedactConfig(), ner=None)
    fk = PseudonymGenerator()
    t0 = time.perf_counter()
    n_spans = 0
    for t in texts:
        spans = eng.find(FoldedText(t), MappingStore())
        n_spans += len(spans)
        for i, s in enumerate(spans):
            fk.generate(s.type, s.plain, i)
    dt = time.perf_counter() - t0
    return dt, sum(len(t) for t in texts) / 1024, n_spans


def bench(fn, texts, repeat=7):
    """7 次取样取中位数（抗机器抖动）。"""
    ts = []
    ns = 0
    for _ in range(repeat):
        dt, kb, ns = fn(texts)
        ts.append(dt)
    ts.sort()
    return ts[len(ts) // 2], ns


def main() -> int:
    texts = load_corpus()
    total_kb = sum(len(t) for t in texts) / 1024
    print(f"语料：{len(texts)} 块，{total_kb:.1f} KB 文本\n")

    for label, fn in (("规则口径 find", eng_only), ("完整脱敏 find+假名", eng_full)):
        dt, ns = bench(fn, texts)
        print(f"{label}（7 次中位数）：{dt*1000:.0f} ms，{ns} spans，"
              f"吞吐 {total_kb/dt:.1f} KB/s")
    print()

    # ---- cProfile ----
    eng = RedactionEngine(RedactConfig(), ner=None)
    pr = cProfile.Profile()
    pr.enable()
    for t in texts:
        eng.find(FoldedText(t), MappingStore())
    pr.disable()
    s = io.StringIO()
    ps = pstats.Stats(pr, stream=s).sort_stats("tottime")
    ps.print_stats(30)
    print("==== cProfile Top30（tottime）====")
    out = s.getvalue()
    # 精简输出
    lines = out.splitlines()
    keep = []
    for ln in lines:
        if ln.startswith(" ") and ("redact" in ln or "[" in ln and "/" not in ln[:20]):
            keep.append(ln.rstrip())
    print("\n".join(lines[:34]))
    with open(os.path.join(os.environ.get("TEMP", "/tmp"), "r54_profile.txt"), "w", encoding="utf-8") as f:
        f.write(out)
    print("\n完整 profile 已写 %TEMP%/r54_profile.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
