#!/usr/bin/env python3
"""「姓+尾」常用词 FP 系统扫掠（r51/r52，r492 合并两批次）。

r47 三条死路（thulac 标签/自带词典/组合枚举）之后，r51 找到成词判官：
jieba 内置 dict.txt（34.9 万词条，纯本地）。双交叉定位 FP 全集——

  ① jieba 词典中「首字∈姓 + 次字∈名尾、2~4 字」的词 = 长得像人名的常用词
  ② 引擎判官：把这些词放回中性载体「关于X的情况」，仍被标 PERSON = 未设防
  ③ 已知歧义词（高峰/高明/王明/金山型：词与人名双义）按 r46/r47 惯例放行

运行：python sweep_fp.py [--batch 1|2]（1=全量形状词，2=freq 分层甄别）
依赖：jieba（仅本开发工具用，run.py 不依赖）
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jieba

from redact.dictionary import SURNAMES, PERSON_TAIL_OK
from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText

# 已判定为「词与人名双义」按惯例放行（r46/r47 决策，附 fuzz_probe TP 锁定）
AMBIGUOUS放过 = {"高峰", "高明", "王明", "金山", "王成", "成功", "达成"}


def load_words():
    """jieba 词频表（两批次共用）。"""
    p = os.path.join(os.path.dirname(jieba.__file__), "dict.txt")
    words = {}
    with open(p, encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 2 and parts[0]:
                try:
                    words[parts[0]] = int(parts[1])
                except ValueError:
                    continue
    return words


def batch1() -> int:
    """r51 全量形状词：未设防 FP（按词频降序）+ 已设防清单核对。"""
    words = load_words()
    eng = RedactionEngine(RedactConfig())
    surname_set, tail_set = set(SURNAMES), set(PERSON_TAIL_OK)

    shaped = {
        w: freq for w, freq in words.items()
        if 2 <= len(w) <= 4 and w[0] in surname_set and w[1] in tail_set
    }
    print(f"jieba 词典 349045 条中「姓+尾」形状词：{len(shaped)} 条")

    unguarded, guarded = [], []
    batch = list(shaped.items())
    CHUNK = 300
    for i in range(0, len(batch), CHUNK):
        part = batch[i:i + CHUNK]
        text = "".join(f"关于{w}的情况，" for w, _ in part)
        hits = {sp.plain[:2] for sp in eng.find(FoldedText(text), MappingStore())
                if sp.type in ("PERSON", "OFFICER_NAME")}
        for w, freq in part:
            (unguarded if w[:2] in hits else guarded).append((w, freq))

    unguarded.sort(key=lambda x: -x[1])
    print(f"  已设防（引擎不再误报）：{len(guarded)} 条")
    print(f"  未设防（仍误报）：{len(unguarded)} 条")
    print("\n== 未设防「姓+尾」常用词（按词频降序，前 60）==")
    for w, freq in unguarded[:60]:
        tag = " [歧义放行]" if w in AMBIGUOUS放过 else ""
        print(f"  {w}  freq={freq}{tag}")
    if len(unguarded) > 60:
        print(f"  ... 另有 {len(unguarded) - 60} 条低频词")
    return 0


def batch2() -> int:
    """r52 批次二：freq 100~600 二字 + freq≥100 三字，输出待甄别清单。"""
    words = load_words()
    eng = RedactionEngine(RedactConfig())
    S, T = set(SURNAMES), set(PERSON_TAIL_OK)
    from redact.rules import COMMON_WORDS, PERSON_FORBIDDEN_CHARS, PERSON_BLOCK_WORDS

    def immune(w):
        return (any(c in PERSON_FORBIDDEN_CHARS for c in w)
                or any(b in w for b in PERSON_BLOCK_WORDS))

    c2 = [(w, f) for w, f in words.items()
          if len(w) == 2 and w[0] in S and w[1] in T
          and 100 <= f < 600 and w not in COMMON_WORDS and not immune(w)]
    c3 = [(w, f) for w, f in words.items()
          if len(w) == 3 and w[0] in S and w[1] in T
          and f >= 100 and w[:2] not in COMMON_WORDS and w not in COMMON_WORDS
          and not immune(w)]

    def oracle(cands, label):
        fps = []
        for i in range(0, len(cands), 300):
            part = cands[i:i + 300]
            text = "".join(f"会议讨论了{w}的相关情况，" for w, _ in part)
            hits = {sp.plain for sp in eng.find(FoldedText(text), MappingStore())
                    if sp.type in ("PERSON", "OFFICER_NAME")}
            for w, f in part:
                if any(h[: len(w)] == w or w in h for h in hits):
                    fps.append((w, f))
        fps.sort(key=lambda x: -x[1])
        print(f"\n== {label}：{len(cands)} 候选 → {len(fps)} 当前误报 ==")
        for w, f in fps:
            print(f"  {w}({f})")
        return fps

    f2 = oracle(c2, "2字 freq100~600")
    f3 = oracle(c3, "3字 freq>=100")
    print(f"\n合计：{len(f2) + len(f3)} 条待甄别")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="姓+尾常用词 FP 扫掠")
    ap.add_argument("--batch", type=int, choices=(1, 2), default=1,
                    help="1=全量形状词（默认），2=freq 分层甄别")
    args = ap.parse_args()
    return batch1() if args.batch == 1 else batch2()


if __name__ == "__main__":
    sys.exit(main())
