# -*- coding: utf-8 -*-
"""
脱敏质量评测脚本（借鉴 Presidio 的"小标注集量化阈值"思路）。

用法：
  python tests/eval.py            # 默认 auto 档（词典+thulac）
  python tests/eval.py --ner full # ONNX 大模型档
  python tests/eval.py --ner dict # 仅词典

输出：每类的 TP/FP/FN、P/R/F1，并列出 FP、FN 与负样本违例，便于定位误报来源。
"""

import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText
from redact.ner import get_ner
from eval_corpus import load as load_corpus


def _overlap(a_s, a_e, b_s, b_e):
    return a_s < b_e and a_e > b_s


def _clean(p1, p2, g1, g2):
    """预测区间是否「干净」匹配 gold：完全落入，或 IoU>=0.9。
    用来暴露「预测远大于 gold」的过度贪婪（如把『可依法向』也吞进地址）。"""
    if p1 >= g1 and p2 <= g2:
        return True
    inter = max(0, min(p2, g2) - max(p1, g1))
    union = max(p2, g2) - min(p1, g1)
    return union > 0 and inter / union >= 0.9


def _norm(t: str) -> str:
    """OFFICER_NAME 与 PERSON 脱敏等价，归并为同一类便于评测。"""
    return "PERSON" if t == "OFFICER_NAME" else t


def run(ner_mode: str):
    corpus = load_corpus()
    cfg = RedactConfig()
    cfg.use_ner = ner_mode
    ner = get_ner(ner_mode) if ner_mode != "off" else None
    eng = RedactionEngine(cfg, ner=ner)

    stats = {}          # type -> [tp, fp, fn]
    fps, fns, neg_hits = [], [], []

    for idx, item in enumerate(corpus):
        text = item["text"]
        ft = FoldedText(text)
        spans = eng.find(ft, MappingStore())
        preds = []
        for s in spans:
            rs, re_ = ft.to_raw_span(s.f_start, s.f_end)
            preds.append((_norm(s.type), rs, re_, text[rs:re_]))
        # 去重同区间同类型（保留最高分）
        seen = {}
        for p in preds:
            k = (p[0], p[1], p[2])
            if k not in seen:
                seen[k] = p
        preds = list(seen.values())

        # gold
        golds = []
        for gtype, gsub in item["gold"]:
            gs = text.index(gsub)
            ge = gs + len(gsub)
            golds.append((_norm(gtype), gs, ge, gsub))

        # 匹配
        gold_hit = [False] * len(golds)
        for p in preds:
            best_gi, best_clean = -1, False
            for gi, g in enumerate(golds):
                if g[0] == p[0] and _overlap(p[1], p[2], g[1], g[2]):
                    if _clean(p[1], p[2], g[1], g[2]):
                        best_gi, best_clean = gi, True
                        break
                    best_gi = gi if best_gi < 0 else best_gi
            if best_clean:
                gold_hit[best_gi] = True
                st = stats.setdefault(p[0], [0, 0, 0])
                st[0] += 1  # tp
            else:
                tag = "边界过大" if best_gi >= 0 else ""
                fps.append((p[0], p[3], tag))
                st = stats.setdefault(p[0], [0, 0, 0])
                st[1] += 1  # fp
        for gi, g in enumerate(golds):
            if not gold_hit[gi]:
                fns.append((g[0], g[3]))
                st = stats.setdefault(g[0], [0, 0, 0])
                st[2] += 1  # fn

        # 负样本违例：neg 片段被任意实体覆盖 -> 误报
        for neg in item.get("neg", []):
            ns = text.index(neg)
            ne = ns + len(neg)
            for p in preds:
                if _overlap(p[1], p[2], ns, ne):
                    neg_hits.append((neg, p[0], p[3]))
                    break

    # 汇总
    print(f"\n===== 评测结果（ner={ner_mode}）=====")
    tot = [0, 0, 0]
    for t in sorted(stats):
        tp, fp, fn = stats[t]
        p = tp / (tp + fp) if (tp + fp) else 1.0
        r = tp / (tp + fn) if (tp + fn) else 1.0
        f1 = 2 * p * r / (p + r) if (p + r) else 0.0
        tot[0] += tp
        tot[1] += fp
        tot[2] += fn
        print(f"  {t:12} TP={tp:2} FP={fp:2} FN={fn:2}  P={p:.2f} R={r:.2f} F1={f1:.2f}")
    if tot[0] + tot[1]:
        P = tot[0] / (tot[0] + tot[1])
    else:
        P = 1.0
    if tot[0] + tot[2]:
        R = tot[0] / (tot[0] + tot[2])
    else:
        R = 1.0
    F1 = 2 * P * R / (P + R) if (P + R) else 0.0
    print(f"  {'ALL':12} TP={tot[0]:2} FP={tot[1]:2} FN={tot[2]:2}  P={P:.2f} R={R:.2f} F1={F1:.2f}")

    if fps:
        print(f"\n--- 误报 FP（{len(fps)}）---")
        for t, x, tag in fps:
            print(f"  [{t}] {x!r} {tag}")
    if fns:
        print(f"\n--- 漏报 FN（{len(fns)}）---")
        for t, x in fns:
            print(f"  [{t}] {x!r}")
    if neg_hits:
        print(f"\n--- 负样本违例（应为非敏感，却被识别，{len(neg_hits)}）---")
        for neg, t, x in neg_hits:
            print(f"  期望不命中 {neg!r} 却被 [{t}] 命中为 {x!r}")
    return F1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ner", default="auto", choices=["auto", "full", "dict", "off"])
    a = ap.parse_args()
    run(a.ner)
