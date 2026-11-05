#!/usr/bin/env python3
"""r53 SURNAMES 缺漏补姓扫掠：对候选新姓 X，先动态注入 SURNAMES（+重建
起跳预筛集合 + 清判定缓存），再用引擎判官扫 X 开头的 2 字/3 字「姓+尾」
词——得到的就是加姓后真实新增的 FP，必须同步入挡。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jieba

from redact import rules as R
from redact.dictionary import SURNAMES, PERSON_TAIL_OK
from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText

CANDS = "丘鹿慕杭权凤贝双"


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


def with_surname(x, fn):
    """临时把 x 注入 SURNAMES，执行 fn，再恢复。"""
    SURNAMES.add(x)
    R._SURNAME_FROZEN = frozenset(SURNAMES)
    R.is_plausible_person_name.cache_clear()
    try:
        return fn()
    finally:
        SURNAMES.discard(x)
        R._SURNAME_FROZEN = frozenset(SURNAMES)
        R.is_plausible_person_name.cache_clear()


def main() -> int:
    words = load_words()
    eng = RedactionEngine(RedactConfig())
    T = set(PERSON_TAIL_OK)

    def immune(w):
        return (any(c in R.PERSON_FORBIDDEN_CHARS for c in w)
                or any(b in w for b in R.PERSON_BLOCK_WORDS))

    for x in CANDS:
        # 2 字：X+尾；3 字：X 开头且次字∈尾
        c2 = [(w, f) for w, f in words.items()
              if len(w) == 2 and w[0] == x and w[1] in T
              and f >= 20 and w not in R.COMMON_WORDS and not immune(w)]
        c3 = [(w, f) for w, f in words.items()
              if len(w) == 3 and w[0] == x and w[1] in T
              and f >= 20 and w[:2] not in R.COMMON_WORDS and w not in R.COMMON_WORDS
              and not immune(w)]
        cands = sorted(c2 + c3, key=lambda p: -p[1])

        def run(part):
            fps = []
            text = "".join(f"会议讨论了{w}的相关情况，" for w, _ in part)
            hits = {sp.plain for sp in eng.find(FoldedText(text), MappingStore())
                    if sp.type in ("PERSON", "OFFICER_NAME")}
            for w, f in part:
                if any(h[: len(w)] == w or w in h for h in hits):
                    fps.append((w, f))
            return fps

        fps = with_surname(x, lambda: sum(
            [run(cands[i:i + 300]) for i in range(0, len(cands), 300)], []))
        fps.sort(key=lambda p: -p[1])
        print(f"\n===== {x}：{len(c2)} 2字 + {len(c3)} 3字候选 → "
              f"{len(fps)} 条加姓后误报 =====")
        for w, f in fps:
            print(f"  {w}({f})")
        if not fps:
            print("  （零 FP 面）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
