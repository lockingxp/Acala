# -*- coding: utf-8 -*-
"""脱敏引擎性能基准（可复现）。

用途：每轮性能优化前后跑同一基准，用数字判断是否真的变快、有没有把
正确性优化坏（bench 同时跑一遍评测语料的类型计数做一致性校验）。

用法：
    python tests/bench.py                 # 基准 + 摘要
    python tests/bench.py --save out.json  # 保存基线便于对比
    python tests/bench.py --compare out.json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.config import RedactConfig            # noqa: E402
from redact.engine import RedactionEngine          # noqa: E402
from redact.mapping import MappingStore            # noqa: E402
from redact.ner import get_ner                     # noqa: E402
from redact.textnorm import FoldedText             # noqa: E402

# 一段接近真实执法文书的样本（覆盖各实体类型，含重复段落以贴近长文档）
SAMPLE = (
    "当事人张伟，男，1988年3月7日出生，身份证370602199003071235，"
    "联系电话13864534909，联系邮箱zhangwei@example.com，"
    "住址为山东省烟台市蓬莱区钟楼北路1号。\n"
    "经查，烟台市蓬莱区农业农村局于2026年10月1日对烟台环众农业服务有限公司"
    "立案调查，执法人员迟荣海、宋先鹏。\n"
    "案号：（2026）蓬执一字第12号，车牌鲁F1234警，"
    "统一社会信用代码91370600MA3D12345M。\n"
) * 12


def _make_engine(ner_mode: str = "auto"):
    cfg = RedactConfig()
    cfg.use_ner = ner_mode
    ner = get_ner(ner_mode) if ner_mode != "off" else None
    return RedactionEngine(cfg, ner=ner)


def bench_once(eng, text: str, rounds: int = 10) -> dict:
    """返回 ms/次、吞吐、命中数与类型分布。

    口径说明：
      * CPU 基准受系统负载影响，中位数抖动可达 ±10%，因此以 **最小值**
        （min-of-N）作为主口径——它代表「无干扰时的稳定性能」。
      * **每轮使用不同文本**（追加无害的页码标记），避免「同一段文本重复
        N 次」被结果缓存命中而虚高（曾测出 30x 的假象）。
      * 另测「重复文本」模式，反映批量文书中重复段落（抬头/落款）的真实收益。
    """
    eng.find(FoldedText(text), MappingStore())          # 预热
    times = []
    spans = []
    for k in range(rounds):
        # 追加「（第 k 页）」这类不含实体的标记，保证每轮文本不同
        probe = text + f"\n（本页第{k + 1}页）"
        t0 = time.perf_counter()
        spans = eng.find(FoldedText(probe), MappingStore())
        times.append((time.perf_counter() - t0) * 1000.0)
    types = {}
    for s in spans:
        types[s.type] = types.get(s.type, 0) + 1
    best = min(times)
    return {
        "chars": len(text),
        "ms_min": round(best, 3),
        "ms_median": round(statistics.median(times), 3),
        "ms_p95": round(sorted(times)[int(len(times) * 0.95) - 1], 3),
        "kb_per_s": round(len(text) / (best / 1000.0) / 1024.0, 2),
        "spans": len(spans),
        "types": types,
    }


def bench_repeat(eng, text: str, rounds: int = 10) -> dict:
    """重复文本模式：同一段文本跑 N 次，衡量「重复段落」的缓存收益。"""
    eng.find(FoldedText(text), MappingStore())
    times = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        eng.find(FoldedText(text), MappingStore())
        times.append((time.perf_counter() - t0) * 1000.0)
    return {"ms_min": round(min(times), 3),
            "ms_median": round(statistics.median(times), 3)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ner", default="auto")
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--save")
    ap.add_argument("--compare")
    args = ap.parse_args()

    eng = _make_engine(args.ner)
    res = bench_once(eng, SAMPLE, args.rounds)
    rep = bench_repeat(eng, SAMPLE, args.rounds)
    res["repeat_ms_min"] = rep["ms_min"]
    print(json.dumps(res, ensure_ascii=False, indent=2))

    if args.save:
        with open(args.save, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=2)
        print(f"已保存基线 -> {args.save}")

    if args.compare:
        with open(args.compare, encoding="utf-8") as fh:
            base = json.load(fh)
        base_ms = base.get("ms_min", base.get("ms_median"))
        speed = base_ms / res["ms_min"] if res["ms_min"] else 0
        same = base["types"] == res["types"]
        print(f"\n基线 {base_ms} ms -> 现在 {res['ms_min']} ms "
              f"(加速 {speed:.2f}x, 主口径 min-of-{args.rounds})")
        print("命中类型分布一致：" + ("是" if same else f"否 {base['types']} -> {res['types']}"))
        if not same:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
