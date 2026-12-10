# -*- coding: utf-8 -*-
"""J770 乱序确定性失败诊断：逐实体打印 seq/假名，定位首个分叉点与触发条件。"""
import sys
from pathlib import Path

ROOT = Path(r"C:/Users/john/WorkBuddy/2026-10-31-21-02-36")
sys.path.insert(0, str(ROOT / "desensitizer"))

from redact.mapping import MappingStore, _stable_seq  # noqa: E402
from redact.pseudonym import PseudonymGenerator  # noqa: E402

SALT = "j770_fixture_salt"
ENTS = [
    ("PERSON", "李英静"), ("PERSON", "宋伟"), ("PERSON", "张长虹"),
    ("ORG", "深圳市税务局"), ("ORG", "临泉县人民法院"),
    ("ADDRESS", "北京市朝阳区建国路88号"),
    ("DATE", "2020年3月5日"), ("CASE_NO", "（2022）粤0304民初1234号"),
    ("AMOUNT", "人民币5000元"), ("PERSON", "王玫"),
]
print("=== SEQ per entity (pure, order-independent) ===")
for et, p in ENTS:
    print(f"  {et:8} {p:22} seq={_stable_seq(et, p, SALT)}")


def build(order, label):
    ms = MappingStore(session_salt=SALT)
    g = PseudonymGenerator()
    f = lambda et, plain, seq: g.generate(et, plain, seq)
    print(f"\n=== {label} ===")
    per = {}
    for et, p in order:
        v = ms.get_or_create(et, p, f)
        per[(et, p)] = v
        print(f"  {et:8} {p:22} -> {v}")
    return per, ms.sorted_pairs()


base, bp = build(ENTS, "BASE order")
import random
sh = ENTS[:]
random.Random(0).shuffle(sh)
shuf, sp = build(sh, "SHUFFLE 0")
print("\n=== DIFF ===")
for k in [x for x in base if base[x] != shuf.get(x)]:
    print("  DIVERGE", k, "base=", base[k], "shuffle0=", shuf.get(k))
print("pairs equal?", bp == sp)
print("\n=== per-entity isolated (fresh g each) ===")
for et, p in ENTS:
    g = PseudonymGenerator()
    seq = _stable_seq(et, p, SALT)
    v = g.generate(et, p, seq)
    print(f"  {et:8} {p:22} -> {v}  (base={base[(et,p)]}, {'OK' if v==base[(et,p)] else 'DIFF'})")
