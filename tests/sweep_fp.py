#!/usr/bin/env python3
"""「姓+尾」常用词 FP 系统扫掠（r51）。

r47 三条死路（thulac 标签/自带词典/组合枚举）之后，r51 找到成词判官：
jieba 内置 dict.txt（34.9 万词条，纯本地）。双交叉定位 FP 全集——

  ① jieba 词典中「首字∈姓 + 次字∈名尾、2~4 字」的词 = 长得像人名的常用词
  ② 引擎判官：把这些词放回中性载体「关于X的情况」，仍被标 PERSON = 未设防
  ③ 已知歧义词（高峰/高明/王明/金山型：词与人名双义）按 r46/r47 惯例放行

输出：未设防 FP（按词频降序）+ 已设防清单核对。

运行：python tests/sweep_fp.py
依赖：pip install jieba（仅本开发工具用，run.py 不依赖）
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jieba

from redact.dictionary import SURNAMES, PERSON_TAIL_OK
from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText

# 已判定为「词与人名双义」按惯例放行（r46/r47 决策，附 fuzz_probe TP 锁定）
AMBIGUOUS放过 = {"高峰", "高明", "王明", "金山", "王成", "成功", "达成"}


def load_jieba_words():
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


def main() -> int:
    words = load_jieba_words()
    eng = RedactionEngine(RedactConfig())
    surname_set, tail_set = set(SURNAMES), set(PERSON_TAIL_OK)

    # ① jieba 词典中「姓+尾」形状的词
    shaped = {
        w: freq for w, freq in words.items()
        if 2 <= len(w) <= 4 and w[0] in surname_set and w[1] in tail_set
    }
    print(f"jieba 词典 349045 条中「姓+尾」形状词：{len(shaped)} 条")

    # ② 引擎判官：中性载体下是否仍误报（= 未设防）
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


if __name__ == "__main__":
    sys.exit(main())
