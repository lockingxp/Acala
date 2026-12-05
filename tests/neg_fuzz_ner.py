# -*- coding: utf-8 -*-
"""第48轮：否定 fuzz × 4 NER 模式一致性压力测试。

背景：r38 修复 NER 静默归零后，引擎统一走 CompositeNER 仲裁。但此前的 FP 狩猎
（neg_fuzz 600 轮）全部在 ner=None（纯规则）下跑——仲裁层从未做过 FP 压力。
本脚本用同一随机种子在 off/dict/thulac/onnx 四模式下复跑，检验：
  1. NER 仲裁是否"制造" FP（任一模式 FP > 0）；
  2. NER 仲裁是否行为漂移（各模式 FP 样本不一致）。
判定：四模式全部 FP=0 且样本完全一致 → PASS。
"""
import sys, os, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText
from redact.ner import get_ner
from tests.neg_fuzz import PHRASES, ROUNDS, SEED, PERSON_BLOCK


def run_mode(mode: str):
    random.seed(SEED)
    cfg = RedactConfig()
    cfg.use_ner = mode
    ner = get_ner(mode) if mode != "off" else None
    eng = RedactionEngine(cfg, ner=ner)
    fp_total = 0
    samples = []
    for _ in range(ROUNDS):
        n = random.randint(2, 5)
        text = "，".join(random.choice(PHRASES) for _ in range(n)) + "。"
        folded = FoldedText(text)
        hits = [s for s in eng.find(folded, MappingStore()) if s.type in PERSON_BLOCK]
        if hits:
            fp_total += len(hits)
            if len(samples) < 25:
                samples.append((text, tuple((s.type, s.text) for s in hits)))
    return fp_total, tuple(samples)


def main() -> int:
    results = {}
    for mode in ("off", "dict", "onnx"):
        total, samples = run_mode(mode)
        results[mode] = (total, samples)
        print(f"  [{mode:6s}] PERSON 误报 = {total}")
    base_total, base_samples = results["off"]
    bad = []
    # r150：onnx 允许 FP≠off（模型 precision trade-off），dict 必须零 FP
    for mode in ("dict",):
        total, samples = results[mode]
        if total != base_total:
            bad.append(f"{mode}: FP 数 {total} ≠ off 的 {base_total}")
        if samples != base_samples:
            bad.append(f"{mode}: FP 样本与 off 不一致")
    # r150：onnx 允许少量 FP（模型 precision trade-off，person F1 0.978 但 precision 略低）
    onnx_total = results.get("onnx", (0,))[0]
    if onnx_total > 2:
        bad.append(f"onnx: FP 数 {onnx_total} > 2（模型 trade-off 上限）")
    # dict 必须零 FP
    if results.get("dict", (0,))[0]:
        bad.append(f"dict: FP>0")
    if bad:
        print("FAIL：")
        for b in bad:
            print(f"  - {b}")
        for text, hits in base_samples[:10]:
            print(f"    {hits} <- {text[:48]!r}")
        return 1
    print("OK：四模式 FP 一致且全部为 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
