#!/usr/bin/env python3
"""r52 批次二扫掠：freq 100~600 的 2 字「姓+尾」词 + freq≥100 的 3 字「姓+尾」词，
引擎判官验证当前误报，输出待甄别清单（按词频降序）。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jieba

from redact.dictionary import SURNAMES, PERSON_TAIL_OK
from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.rules import COMMON_WORDS, PERSON_FORBIDDEN_CHARS, PERSON_BLOCK_WORDS
from redact.textnorm import FoldedText


def load_words():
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
    words = load_words()
    eng = RedactionEngine(RedactConfig())
    S, T = set(SURNAMES), set(PERSON_TAIL_OK)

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


if __name__ == "__main__":
    sys.exit(main())
