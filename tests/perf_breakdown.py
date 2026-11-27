#!/usr/bin/env python3
"""r54：逐正则族耗时分解 + 门控否定率量化（供优化决策）。"""
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.rules import (RE_ORG, RE_ADDRESS, RE_ADDRESS_A, RE_OFFICER_NAME_CTX,
                          RE_PLATE, RE_PERSON, RE_CASE_NO, RE_PHONE_MOBILE,
                          _scan_persons, _mask_stopwords, _clean)
from redact.textnorm import FoldedText

DOCS = os.environ.get("ACALA_BENCH_DOCS", "")
if not DOCS:
    print("需设 ACALA_BENCH_DOCS=<案卷目录>")
    sys.exit(2)
if not DOCS:
    print("需设 ACALA_BENCH_DOCS=<案卷目录>")
    sys.exit(2)


def load_blocks():
    import zipfile
    from lxml import etree
    from redact.formats.ooxml_text import collect_blocks
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    TEXT_TAGS = ("{%s}t" % W, "{%s}delText" % W, "{%s}instrText" % W)
    BLOCK_TAGS = ("{%s}p" % W,)
    out = []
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
                j = "".join((e.text or "") for e in els)
                if j.strip():
                    out.append(j)
    return out


def bench(fn, blocks, repeat=5):
    best = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        n = fn(blocks)
        dt = time.perf_counter() - t0
        if best is None or dt < best[0]:
            best = (dt, n)
    return best


def main():
    blocks = load_blocks()
    print(f"语料：{len(blocks)} 块，{sum(len(b) for b in blocks)/1024:.1f} KB\n")

    def run_re(re_obj):
        def f(bs):
            n = 0
            for b in bs:
                n += sum(1 for _ in re_obj.finditer(b))
            return n
        return f

    def run_scan(bs):
        n = 0
        for b in bs:
            n += len(_scan_persons(b))
        return n

    def run_mask(bs):
        n = 0
        for b in bs:
            _mask_stopwords(b)
            n += 1
        return n

    tests = [
        ("RE_ORG", run_re(RE_ORG)),
        ("RE_ADDRESS(整)", run_re(RE_ADDRESS)),
        ("RE_ADDRESS_A", run_re(RE_ADDRESS_A)),
        ("RE_OFFICER_NAME_CTX", run_re(RE_OFFICER_NAME_CTX)),
        ("RE_PLATE", run_re(RE_PLATE)),
        ("RE_PERSON.finditer", run_re(RE_PERSON)),
        ("RE_CASE_NO", run_re(RE_CASE_NO)),
        ("RE_PHONE_MOBILE", run_re(RE_PHONE_MOBILE)),
        ("_scan_persons", run_scan),
        ("_mask_stopwords", run_mask),
    ]
    total = 0.0
    for name, f in tests:
        dt, n = bench(f, blocks)
        total += dt
        print(f"  {name:24s} {dt*1000:7.1f} ms  命中={n}")
    print(f"  {'合计（各分别计）':24s} {total*1000:7.1f} ms")

    # 门控否定率：块内不含 ORG 后缀/ADDR 词/职务词 的比例
    from redact.dictionary import ORG_SUFFIXES, POSITION_WORDS
    import re
    gate_org = re.compile("|".join(re.escape(s) for s in ORG_SUFFIXES))
    gate_pos = re.compile("|".join(re.escape(s) for s in POSITION_WORDS))
    gate_addr = re.compile(ADDR_WORDS)
    no_org = no_addr = no_pos = no_digit = 0
    for b in blocks:
        if gate_org.search(b) is None:
            no_org += 1
        if gate_addr.search(b) is None:
            no_addr += 1
        if gate_pos.search(b) is None:
            no_pos += 1
        if not any(c.isdigit() for c in b):
            no_digit += 1
    n = len(blocks)
    print(f"\n门控否定率（跳过 finditer 的块占比）：")
    print(f"  ORG 后缀缺失: {no_org}/{n} = {no_org/n:.0%}")
    print(f"  ADDR 词缺失 : {no_addr}/{n} = {no_addr/n:.0%}")
    print(f"  职务词缺失  : {no_pos}/{n} = {no_pos/n:.0%}")
    print(f"  数字缺失    : {no_digit}/{n} = {no_digit/n:.0%}")


ADDR_WORDS = r"(?:省|自治区|特别行政区|自治州|市|盟|区|县|旗|镇|乡|苏木|街道|办事处|村|社区|屯|寨|组|队|路|街|巷|大道|胡同|号|栋|幢|单元|室|楼|层|户|院)"

if __name__ == "__main__":
    main()
