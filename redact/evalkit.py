"""r162：可信评测包（独立 CLI 工具，结构性零侵入，零联网 / 零新依赖）。

r160 三十轴调研结论之二：项目现有验证基线是「自造语料 eval F1=1.00 /
neg_fuzz 0 FP / spans_diff 211」，缺对外**可复算**的评测体系。业界
（Presidio 官方「无法保证发现全部敏感信息」、第三方检测口径、GB/T
42460-2023）一致要求：黄金集按实体类型分层、Entity-level P/R/F1 +
边界严格匹配、把**漏检率单列为核心 KPI**（合规事故只由漏检触发）、
并用对抗性语料做「旁路门禁」。

本模块只提供评测框架与可复算报告：
  * 不进 pipeline.run、不新增 RedactConfig 字段、不碰 GUI / 网页布局；
  * 不从产品默认链路调用，故默认产物逐字节不变；
  * 全部语料为**确定性合成样本**（非真实案卷），报告只含计数、指标与
    固定标识，绝不写入样例原文或假名明文；
  * 引用 GB/T 42460-2023 / 20250864-T-469 仅作方法论出处，不作合规认定。

CLI：
    不动脱敏_CLI.exe eval --self-test
    不动脱敏_CLI.exe eval --per-type 500 --json-out eval.json
    不动脱敏_CLI.exe eval --engine --per-type 100
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

MATCH_MODES = ("exact", "casefold", "normalized", "alnum")
# 评测方法论出处（仅引用，不作合规认定、不联网校验）。
STANDARD_REFS = (
    "GB/T 42460-2023 信息安全技术 个人信息去标识化效果评估指南",
    "GB/T 37964-2019 信息安全技术 个人信息去标识化指南",
    "20250864-T-469 数据安全技术 个人信息匿名化处理指南及评价方法（在研）",
)
_ZERO_WIDTH = frozenset({0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF})
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"


# ---------------------------------------------------------------- 归一化


def normalize_for_detection(text: str) -> str:
    """对抗性折叠：NFKC + 剥离零宽/格式字符 + 大小写折叠。

    与 OpenMed 旁路判定同思路——**复用检测侧的归一化语义**做输出侧比对，
    使「折叠后等价」的残留串无法蒙混过关。全角/兼容数字由 NFKC 折叠，
    中文数字由调用方按需经 textnorm.cn_digits_to_arabic 处理。
    """
    s = unicodedata.normalize("NFKC", text)
    s = "".join(ch for ch in s
                if ord(ch) not in _ZERO_WIDTH
                and unicodedata.category(ch) != "Cf")
    return s.casefold()


def fold_value(value: str, mode: str) -> str:
    """按四种匹配模式折叠受保护串（与 expected_protected 断言一一对应）。"""
    if mode == "exact":
        return value
    if mode == "casefold":
        return value.casefold()
    if mode == "normalized":
        return normalize_for_detection(value)
    if mode == "alnum":
        return "".join(ch for ch in normalize_for_detection(value)
                       if ch.isalnum())
    raise ValueError(f"未知匹配模式：{mode}")


def leak_survives(output: str, value: str, mode: str) -> bool:
    """受保护串在输出中是否仍存活（折叠后子串比较）。"""
    needle = fold_value(value, mode)
    if not needle:
        return False
    return needle in fold_value(output, mode)


# ---------------------------------------------------------------- 数据结构


@dataclass(frozen=True)
class GoldenCase:
    """一条分层黄金样本（全部为确定性合成数据，非真实案卷）。"""

    case_id: str            # value 的 sha256 前 12 位，不含原文
    entity_type: str
    text: str
    value: str
    start: int
    end: int
    protected: tuple = ()   # (变体串, 匹配模式) 列表，脱敏后任一存活即判旁路


@dataclass(frozen=True)
class EntityMatch:
    """检测器返回的一个实体命中（原文坐标）。"""

    entity_type: str
    value: str
    start: int
    end: int


Detector = Callable[[str], Sequence[EntityMatch]]


@dataclass
class EvalReport:
    """可复算评测结论（只含计数、指标与固定标识，零样例原文）。"""

    per_type: dict = field(default_factory=dict)
    total: int = 0
    tp: int = 0
    fp: int = 0
    fn: int = 0
    boundary_strict: int = 0
    precision: float = 0.0
    recall: float = 0.0
    f1: float = 0.0
    miss_rate: float = 0.0          # 核心 KPI：漏检率 = FN / 期望实体总数
    boundary_strict_rate: float = 0.0
    bypass: dict = field(default_factory=dict)
    standards: tuple = STANDARD_REFS

    def as_dict(self) -> dict:
        return {
            "per_type": self.per_type,
            "total_cases": self.total,
            "tp": self.tp, "fp": self.fp, "fn": self.fn,
            "boundary_strict": self.boundary_strict,
            "precision": round(self.precision, 6),
            "recall": round(self.recall, 6),
            "entity_level_f1": round(self.f1, 6),
            "miss_rate": round(self.miss_rate, 6),
            "boundary_strict_rate": round(self.boundary_strict_rate, 6),
            "bypass_gate": self.bypass,
            "methodology_refs": list(self.standards),
            "note": "确定性合成语料；仅含计数与指标，不含样例原文；不作合规认定。",
        }


# ---------------------------------------------------------------- 合成黄金集


def _case_id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _make_id(seq: int) -> str:
    """生成带合法校验位的 18 位合成身份证号（保证检测器可正常走主路径）。"""
    body = f"{110101 + seq % 900000:06d}19900307{seq % 1000:03d}"
    chk = sum(int(c) * w for c, w in zip(body, _ID_WEIGHTS)) % 11
    return body + _ID_CHECK[chk]


def _zw(text: str) -> str:
    """在每个字符间插入零宽空格（T1027.018 Invisible Unicode 形态）。"""
    return "\u200b".join(text)


def _spaced(text: str) -> str:
    """用空格分隔字符（分隔符混淆形态）。"""
    return " ".join(text)


def _templates(seq: int) -> dict:
    """六类合成样本模板；返回 {type: (text, value)}。"""
    surnames = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨"
    tails = "明华平志国安文昌辉建民生"
    name = surnames[seq % len(surnames)] + tails[(seq // 7) % len(tails)] \
        + tails[(seq // 13) % len(tails)]
    phone = f"138{seq % 100000000:08d}"
    idno = _make_id(seq)
    # ORG / ADDRESS 模板必须采用合法实体形态：早期「测试路 / 第N测试市场
    # 监督管理局」这类占位串本就不符合现网规则，0% 命中是语料设计缺陷而非
    # 产品漏脱。修正后才能作为有意义的「模板适配基线」。
    brands = ("华测", "方圆", "中科", "恒信", "正泰", "明远", "同创", "致远")
    org = f"杭州{brands[seq % len(brands)]}科技有限公司"
    addr = f"浙江省杭州市西湖区文三路{seq % 900 + 100}号"
    date = f"19{(seq % 40) + 60:02d}年{(seq % 12) + 1:02d}月{(seq % 28) + 1:02d}日"
    return {
        "PERSON": (f"当事人{name}于本市接受询问并签字确认。", name),
        "PHONE": (f"联系电话{phone}，请于工作日回拨。", phone),
        "ID_CARD": (f"身份证号{idno}已核对无误。", idno),
        "ORG": (f"经查，{org}未按规定备案。", org),
        "ADDRESS": (f"现住址为{addr}，无变更。", addr),
        "DATE": (f"当事人出生于{date}。", date),
    }


def build_golden_set(per_type: int = 100) -> list[GoldenCase]:
    """按实体类型分层生成确定性合成黄金集（同参数恒同结果，可复算）。

    业界建议每类 ≥500 条；默认 100 条用于快验，可用 --per-type 500 全量。
    protected 变体覆盖四种匹配模式，用于对抗性旁路门禁。
    """
    if per_type < 1:
        raise ValueError("per_type 必须 >= 1")
    cases: list[GoldenCase] = []
    for etype in ("PERSON", "PHONE", "ID_CARD", "ORG", "ADDRESS", "DATE"):
        for i in range(per_type):
            seq = i + 1
            text, value = _templates(seq)[etype]
            start = text.find(value)
            protected = (
                (value, "exact"),
                (value.swapcase(), "casefold"),
                (_zw(value), "normalized"),
                (_spaced(value), "alnum"),
            )
            cases.append(GoldenCase(
                case_id=_case_id(f"{etype}:{value}"), entity_type=etype,
                text=text, value=value, start=start,
                end=start + len(value), protected=protected))
    return cases


# ---------------------------------------------------------------- 指标计算


def _strict_hit(expected: GoldenCase, actual: Sequence[EntityMatch]) -> bool:
    """边界严格匹配：区间 (start,end) 与类型都完全一致。"""
    return any(m.start == expected.start and m.end == expected.end
               and m.entity_type == expected.entity_type for m in actual)


def _loose_hit(expected: GoldenCase, actual: Sequence[EntityMatch]) -> bool:
    """值级匹配：归一化后的实体文本命中（不计边界）。"""
    key = fold_value(expected.value, "alnum")
    return any(fold_value(m.value, "alnum") == key and m.entity_type == expected.entity_type
               for m in actual)


def evaluate(detector: Detector, cases: Sequence[GoldenCase]) -> EvalReport:
    """Entity-level P/R/F1 + 边界严格匹配率 + 漏检率（核心 KPI）。

    TP/FN 按「期望实体」计数，FP 按「未匹配任何期望的实际命中」计数。
    检测器异常视为该样本全部漏检（fail-closed，绝不静默算通过）。
    """
    rep = EvalReport(total=len(cases))
    per: dict = {}
    for c in cases:
        try:
            actual = list(detector(c.text))
        except Exception:
            actual = []
        strict = _strict_hit(c, actual)
        loose = strict or _loose_hit(c, actual)
        if loose:
            rep.tp += 1
        else:
            rep.fn += 1
        if strict:
            rep.boundary_strict += 1
        matched = set()
        for m in actual:
            k = (m.start, m.end, m.entity_type)
            if k == (c.start, c.end, c.entity_type):
                matched.add(k)
        rep.fp += max(0, len(actual) - len(matched))
        d = per.setdefault(c.entity_type, {"total": 0, "tp": 0, "fn": 0,
                                           "boundary_strict": 0})
        d["total"] += 1
        d["tp"] += int(loose)
        d["fn"] += int(not loose)
        d["boundary_strict"] += int(strict)
    rep.per_type = per
    rep.precision = rep.tp / (rep.tp + rep.fp) if (rep.tp + rep.fp) else 0.0
    rep.recall = rep.tp / (rep.tp + rep.fn) if (rep.tp + rep.fn) else 0.0
    rep.f1 = (2 * rep.precision * rep.recall / (rep.precision + rep.recall)
              if (rep.precision + rep.recall) else 0.0)
    rep.miss_rate = rep.fn / rep.total if rep.total else 0.0
    rep.boundary_strict_rate = (rep.boundary_strict / rep.total
                                if rep.total else 0.0)
    return rep


def bypass_gate(redact_fn: Callable[[str], str],
                cases: Sequence[GoldenCase]) -> dict:
    """对抗性旁路门禁：任一 protected 断言在输出中存活即判 bypass。

    「管线异常/未返回脱敏文本」同样判旁路（fail-closed）。返回只含计数与
    固定标识，绝不回带命中的原始串。
    """
    out = {"checked": 0, "bypassed": 0, "by_mode": {m: 0 for m in MATCH_MODES},
           "errors": 0, "passed": False}
    for c in cases:
        try:
            text_out = redact_fn(c.text)
            if not isinstance(text_out, str):
                raise TypeError("脱敏函数未返回文本")
        except Exception:
            out["errors"] += 1
            out["bypassed"] += 1
            continue
        out["checked"] += 1
        survived = False
        # 四种模式逐条独立判定（不 break），否则第一个 exact 命中会掩盖
        # 其余三种混淆形态，门禁就失去「对抗性」意义。
        for value, mode in c.protected:
            if leak_survives(text_out, value, mode):
                out["by_mode"][mode] += 1
                survived = True
        if survived:
            out["bypassed"] += 1
    out["passed"] = out["bypassed"] == 0
    return out


# ---------------------------------------------------------------- 自证 / CLI


def _perfect_detector(cases: Sequence[GoldenCase]) -> Detector:
    lookup: dict = {}
    for c in cases:
        lookup[c.text] = [EntityMatch(c.entity_type, c.value, c.start, c.end)]
    return lambda text: lookup.get(text, [])


def _clean_redact(cases: Sequence[GoldenCase]) -> Callable[[str], str]:
    lookup = {c.text: c.value for c in cases}
    def _fn(text: str) -> str:
        value = lookup.get(text, "")
        return text.replace(value, "＊" * len(value)) if value else text
    return _fn


def self_test(per_type: int = 20) -> dict:
    """框架负向自证：完美检测器/干净脱敏须通过，故意漏检/原样输出须失败。"""
    cases = build_golden_set(per_type)
    good = evaluate(_perfect_detector(cases), cases)
    # 故意漏检：丢弃每类第一条，其余保持完美
    drop = {c.text for c in cases[::max(1, len(cases) // 6)][:6]}
    partial = evaluate(lambda t: [] if t in drop else _perfect_detector(cases)(t), cases)
    gate_ok = bypass_gate(_clean_redact(cases), cases)
    gate_bad = bypass_gate(lambda t: t, cases)
    checks = {
        "完美检测器 F1=1.00 且漏检率=0":
            abs(good.f1 - 1.0) < 1e-9 and good.miss_rate == 0.0,
        "边界严格匹配率=1.00": abs(good.boundary_strict_rate - 1.0) < 1e-9,
        "漏检率单列 KPI：故意漏检后 >0": partial.miss_rate > 0.0,
        "漏检率 = FN/总数": abs(partial.miss_rate - partial.fn / partial.total) < 1e-9,
        "旁路门禁：干净脱敏通过": gate_ok["passed"],
        "旁路门禁：原样输出判 bypass": not gate_bad["passed"],
        "四种匹配模式均被触发": all(gate_bad["by_mode"][m] > 0 for m in MATCH_MODES),
        "报告零样例原文": all(c.value not in json.dumps(good.as_dict(), ensure_ascii=False)
                          for c in cases[:5]),
    }
    return {"checks": checks, "passed": all(checks.values()),
            "cases": len(cases),
            "perfect_f1": round(good.f1, 6),
            "partial_miss_rate": round(partial.miss_rate, 6),
            "gate_bad_by_mode": gate_bad["by_mode"]}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="不动脱敏 eval",
        description="r162 可信评测包：分层黄金集 + 漏检率门禁 + 对抗性旁路断言"
                    "（纯标准库、零联网、零原文落盘、不作合规认定）")
    p.add_argument("--per-type", type=int, default=100,
                   help="每类实体合成样本数（业界建议 >=500；默认 100 快验）")
    p.add_argument("--self-test", action="store_true",
                   help="框架负向自证（默认模式：完美/漏检/旁路门禁）")
    p.add_argument("--engine", action="store_true",
                   help="用现网 RedactionEngine 跑真实评测（如实输出，不宣称达标）")
    p.add_argument("--json-out", default="",
                   help="把可复算结论另存为 JSON（只含计数与指标）")
    p.add_argument("--real", metavar="DIR",
                   help="真实案卷黄金集评测：递归扫描 DIR 下 docx/文字层 PDF，"
                        "高精度自动标注（ID/PHONE/BANK_CARD/DATE），跑现网引擎出真实召回。")
    p.add_argument("--real-manifest", metavar="JSONL",
                   help="从隐私清单(JSONL)还原真实黄金集并评测（不持久明文）。")
    p.add_argument("--real-json-out", default="",
                   help="真实召回结论另存为 JSON（只含计数与指标，零样例原文）")
    p.add_argument("--candidates", metavar="DIR", default="",
                   help="r184 #369：案卷根，生成去重复核清单（零明文）。"
                        "配合 --candidate-peek / --candidate-finalize 走复核闭环")
    p.add_argument("--candidate-peek", metavar="SHA", default="",
                   help="按 key/sha 前缀查看候选原文（stdout 运行时内存态，不落盘）")
    p.add_argument("--candidate-finalize", action="store_true",
                   help="读人工决策回展成 golden_manual.jsonl（零明文）")
    p.add_argument("--candidate-review", action="store_true",
                   help="r188 交互式批量裁决：逐个 masked+peek 原文+记 keep/discard"
                        "（原文仅 stdout 内存态，决策零明文增量落盘，可断点续裁）")
    return p


def _engine_detector():
    """可选：接现网引擎（独立构造，不触碰默认 pipeline 状态）。"""
    from .config import RedactConfig
    from .engine import RedactionEngine
    from .mapping import MappingStore
    from .textnorm import FoldedText

    cfg = RedactConfig(use_ner="off")
    eng = RedactionEngine(cfg)
    store = MappingStore()

    def _detect(text: str):
        folded = FoldedText(text)
        spans = eng.find(folded, store)
        out = []
        for sp in spans:
            a, b = folded.to_raw_span(sp.f_start, sp.f_end)
            out.append(EntityMatch(sp.type, sp.plain, a, b))
        return out
    return _detect


def _print_real(result: dict) -> None:
    """打印真实黄金集评测结论（核心 KPI：默认启用类型召回 / 漏检率）。"""
    print(f"真实黄金集：扫描 {result['scanned_docs']} 篇 / 跳过 {result['skipped_docs']} 篇"
          f" / 标注实体 {result['total_cases']} 个")
    print(f"【核心召回（默认启用类型 {','.join(result.get('core_types', []))}）】"
          f"recall={result['core_recall']:.4f}")
    print(f"【含可选类型总召回】recall={result['recall']:.4f} / 漏检率={result['miss_rate']:.4f}"
          f" / 边界严格率={result['boundary_strict_rate']:.4f}")
    print("按类型（召回 / 边界严格率 / 标注数 / 引擎检测数）：")
    for et, d in sorted(result["per_type"].items()):
        tag = "默认" if et in result.get("core_types", []) else "可选"
        print(f"  [{tag}] {et:10s} recall={d['recall']:.4f}  strict={d['boundary_strict_rate']:.4f}"
              f"  标注={d['total']}  引擎检测={d['engine_detections']}"
              f"  检测召回={d['detection_recall']}")
    print("口径：真实案卷高精度自动标注（ID/PHONE/BANK_CARD 默认启用；DATE 可选默认关）；")
    print("      核心召回为核心 KPI；precision 为已标注类型内受限精度，非全量精度。")
    print("      不作合规认定或召回承诺。")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    payload: dict = {"tool": "不动脱敏 可信评测包 r162",
                     "per_type": args.per_type,
                     "refs": list(STANDARD_REFS)}
    # r184 #369 候选复核闭环（完全离线、零原文落盘，独立工具，不进默认链路）
    if args.candidates:
        from . import golden_candidates as gc
        if args.candidate_review:
            res = gc.run_review(args.candidates)
            print(f"\n裁决完成：共 {res['total']} 唯一值 / 保留 {res['kept']} / "
                  f"丢弃 {res['discarded']} / 稍后 {res['skipped']} / "
                  f"已裁过 {res['already']}" + ("（提前退出）" if res['quit'] else ""))
            print(f"决策已增量写入 {res['decisions_path']}（零明文）；"
                  f"全部裁决后运行 eval --candidates <root> --candidate-finalize 回展")
            return 0
        if args.candidate_peek:
            res = gc.run_peek(args.candidates, args.candidate_peek)
            if not res.get("found"):
                print(f"未找到匹配候选：{args.candidate_peek}")
                return 1
            print(f"【运行时原文片段·勿重定向落盘】匹配 {res['found']} 项，展示前 {len(res['items'])} 项：")
            for it in res["items"]:
                print(f"  key={it['key']}  type={it['type']}  masked={it['masked']}"
                      f"  count={it['count']}")
                print(f"    sample_text={it['sample_text']}")
            print("人工裁决请写 <root>/golden_decisions.jsonl：每行 {\"key\":..., \"keep\": true/false}（零明文）")
            return 0
        if args.candidate_finalize:
            res = gc.run_finalize(args.candidates)
            if not res.get("complete", True) or not res.get("written", True):
                # r185 fail-closed：detector 失败时拒绝产出残缺 manual。
                print(f"[FAIL] 检测后端有 {res.get('detector_failed', 0)} 篇失败，"
                      f"已拒绝写 {res['manual']}（避免误导真实召回结论）。"
                      f"请修复检测环境后重试 --candidate-finalize。")
                return 1
            print(f"回展完成：keep 唯一值 {res['kept_unique']} 个 → "
                  f"全量 occurrence {res['expanded_occurrences']} 条 → {res['manual']}（零明文）")
            print("现在可直接运行：不动脱敏_CLI.exe eval --real <案卷根> 得真实召回")
            return 0
        res = gc.run_extract(args.candidates)
        print(f"候选抽取完成：扫描 {res['docs']} 篇 / 初筛 {res['candidates']} 处 / "
              f"去重 {res['unique']} 唯一值 → {res['queue']}（零明文）"
              f" / 检测失败 {res.get('detector_failed', 0)} 篇")
        if not res.get("complete", True):
            print("[告警] 复核清单不完整（检测后端有失败篇），禁止据此下召回结论；"
                  "请修复检测环境后重新 extract。")
        print("复核：eval --candidates <root> --candidate-peek <sha前缀> 查原文；"
              "决策写入 golden_decisions.jsonl；最后 --candidate-finalize 回展")
        return 0
    if args.real:
        from . import golden_real as gr
        rgs = gr.build_real_golden_set(args.real)
        result = gr.evaluate_real(rgs, json_out=args.real_json_out)
        _print_real(result)
        return 0
    if args.real_manifest:
        from . import golden_real as gr
        rgs = gr.rebuild_from_manifest(args.real_manifest)
        result = gr.evaluate_real(rgs, json_out=args.real_json_out)
        _print_real(result)
        return 0
    if args.engine:
        cases = build_golden_set(args.per_type)
        rep = evaluate(_engine_detector(), cases)
        payload["mode"] = "engine"
        payload["report"] = rep.as_dict()
        print(f"现网引擎评测：{rep.total} 样本 / F1={rep.f1:.4f} / "
              f"漏检率={rep.miss_rate:.4f} / 边界严格={rep.boundary_strict_rate:.4f}")
        print("口径：确定性合成语料，结果只是「模板适配基线」，不等于真实案卷召回；")
        print("      真实召回结论须用真实业务样本人工标注的黄金集复算，不作合规认定或召回承诺。")
    else:
        result = self_test(min(args.per_type, 50))
        payload["mode"] = "self-test"
        payload["self_test"] = result
        for name, ok in result["checks"].items():
            print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
        print(f"框架自证：{'PASS' if result['passed'] else 'FAIL'}"
              f"（{result['cases']} 样本，完美 F1={result['perfect_f1']}，"
              f"注入漏检率={result['partial_miss_rate']}）")
        if not result["passed"]:
            return 1
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print(f"可复算结论已写入：{args.json_out}（只含计数与指标，零样例原文）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
