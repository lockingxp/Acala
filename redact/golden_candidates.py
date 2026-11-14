"""r184 大功能轮：#369 链路解阻塞——真实案卷去重候选复核工具。

背景（r179 诊断 / r183 搜索轮候选 1）
------------------------------------
``golden_real.build_real_golden_set`` 会消费 ``<root>/golden_manual.jsonl``
（每行 ``{doc, type, start, end}``）作为 PERSON/ORG/ADDRESS 的人工标注，从而
把「高精度自动标注（ID/PHONE/BANK/DATE）+ 人工标注」合成真实召回黄金集。但
面对上千篇案卷，人不可能逐条盲标；历史设想的「13988 候选 → 1309 唯一值」
去重候选清单在本工程从未落盘（r179 判定「链路第一环断裂」）。

本模块补上这一环，且严格遵守项目两条不可变红线：

1. **完全离线**：只用标准库 + 现网本地引擎，零联网调用。
2. **零原文落盘**：落盘的复核清单只记「doc 相对路径 + 类型 + start/end +
   sha256 短指纹 + 等长掩码」，**不含任何完整敏感明文**。人工需要看原文时，
   用 ``peek`` 按偏移从只读案卷原位抽取，仅打印到 stdout（运行时内存态，
   严禁重定向落盘），与 ``golden_real`` 既有「明文仅内存态、清单零明文」
   哲学完全一致。

闭环三步
--------
    extract  案卷 → 引擎初筛候选 → 按 (类型, sha256(value)) 去重 → 复核清单
    peek     人工按短指纹查看某候选的原文（stdout，不落盘）+ 逐条裁决 keep
    finalize 读人工决策 → 把 keep 的唯一值**回展到全量 occurrence** →
             生成 <root>/golden_manual.jsonl，直接被 eval --real 消费

方法论澄清（防「自我印证的循环论证」）
--------------------------------------
候选来自引擎初筛，目的是**降低人工标注负担**，不是 ground truth。最终
``golden_manual.jsonl`` 的真值由**人工独立裁决**背书（keep/discard 是人做的
决定），因此用它评测引擎召回不构成循环论证；这一点与 ``golden_real`` 用
「独立于被测 NER 的高精度正则」标注结构化类型的严谨口径一致。

用法（CLI 见 evalkit / cli 的 eval 子命令）::

    不动脱敏_CLI.exe eval --candidates "<案卷根>"                # 生成复核清单
    不动脱敏_CLI.exe eval --candidates "<案卷根>" --candidate-peek <sha前缀>
    不动脱敏_CLI.exe eval --candidates "<案卷根>" --candidate-finalize
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Sequence

from .evalkit import EntityMatch

REVIEW_QUEUE_NAME = "golden_review_queue.jsonl"
DECISIONS_NAME = "golden_decisions.jsonl"
MANUAL_NAME = "golden_manual.jsonl"   # 与 golden_real._load_manual 约定一致

# 需要人工裁决的高歧义类型（结构化类型由 golden_real 高精度正则自动标注，不在此列）
CANDIDATE_TYPES: tuple[str, ...] = ("PERSON", "ORG", "ADDRESS")

Detector = Callable[[str], Sequence[EntityMatch]]


# ------------------------------------------------------------------ 数据结构

@dataclass(frozen=True)
class Occurrence:
    """一个候选值在源文档中的一处出现（相对路径 + 字符偏移，零明文）。"""

    doc: str
    start: int
    end: int


@dataclass(frozen=True)
class Candidate:
    """内存态候选（含明文 value）——**仅运行时存在，绝不落盘**。"""

    etype: str
    value: str
    doc: str
    start: int
    end: int


@dataclass(frozen=True)
class ReviewItem:
    """落盘的去重待复核项（零明文：掩码 + 指纹 + 代表性偏移）。"""

    etype: str
    key: str          # "<etype>:<sha16>"，决策与回展的稳定主键
    masked: str       # 等长掩码，PERSON 保留姓氏
    count: int        # 全案卷该值出现次数
    sample: Occurrence


def value_fingerprint(value: str) -> str:
    """候选值短指纹（16 位 hex，取自 sha256），仅用于分组/匹配，不可逆。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def item_key(etype: str, value: str) -> str:
    return f"{etype}:{value_fingerprint(value)}"


def masked_display(etype: str, value: str) -> str:
    """等长掩码：PERSON 保留姓氏（与最高法隐名口径、引擎 surname 口径一致），
    ORG/ADDRESS 全部打星，零字面泄露。长度信息保留，便于人工估计。"""
    n = len(value)
    if n == 0:
        return ""
    if etype == "PERSON":
        return value[0] + "*" * (n - 1)
    return "*" * n


# ------------------------------------------------------------------ 核心纯函数（可测、与 IO 解耦）

def extract_candidates(docs: Iterable[tuple[str, str]],
                       detector: Detector,
                       types: tuple[str, ...] = CANDIDATE_TYPES,
                       failed_docs: Optional[list[str]] = None) -> list[Candidate]:
    """从 (相对路径, 文本) 序列抽取候选（内存态，含 value，不落盘）。

    docs 与文件 IO 解耦，便于注入合成语料测试；生产侧用 iter_case_texts 适配。
    越界/空命中一律跳过；单篇 detector 失败不中断整批（既定设计），但**绝不
    静默吞**：失败篇的相对路径会追加进 failed_docs（可选输出参数），由上层
    汇总计数并告警。r185 修：原实现 ``except Exception: continue`` 静默吞掉
    检测后端异常，若 NER 系统性失败会产出空/残缺候选清单却无任何信号，进而
    误导 eval --real 的「真实召回」结论（对应项目历史教训：engine 曾吞 NER
    后端 TypeError 而测试全绿）。failed_docs 只记路径、零原文、零异常明细，
    异常类型名仅进运行时 stderr（不落盘）。
    """
    out: list[Candidate] = []
    for rel, text in docs:
        if not text or not text.strip():
            continue
        try:
            matches = detector(text)
        except Exception as exc:  # noqa: BLE001 —— detector 后端异常类型不可预知
            if failed_docs is not None:
                failed_docs.append(rel)
            import sys
            print(f"[候选抽取告警] 检测失败已跳过：doc={rel!r} "
                  f"异常类型={type(exc).__name__}（不落盘、不含原文/明细）",
                  file=sys.stderr)
            continue
        for m in matches:
            if m.entity_type not in types:
                continue
            if m.start < 0 or m.end > len(text) or m.start >= m.end:
                continue
            val = text[m.start:m.end]
            if not val:
                continue
            out.append(Candidate(m.entity_type, val, rel, m.start, m.end))
    return out


def dedupe(cands: Sequence[Candidate]) -> list[ReviewItem]:
    """按 (类型, sha256(value)) 去重成唯一值清单（零明文，稳定排序）。"""
    groups: dict[str, dict] = {}
    for c in cands:
        key = item_key(c.etype, c.value)
        g = groups.get(key)
        if g is None:
            g = {"etype": c.etype, "key": key,
                 "masked": masked_display(c.etype, c.value), "occ": []}
            groups[key] = g
        g["occ"].append(Occurrence(c.doc, c.start, c.end))
    items = [
        ReviewItem(g["etype"], g["key"], g["masked"], len(g["occ"]), g["occ"][0])
        for _, g in sorted(groups.items())
    ]
    return items


def save_review_queue(items: Sequence[ReviewItem], path: str) -> int:
    """写复核清单 JSONL（零明文）。返回条数。"""
    with open(path, "w", encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps({
                "type": it.etype, "key": it.key, "masked": it.masked,
                "count": it.count,
                "sample": {"doc": it.sample.doc,
                           "start": it.sample.start, "end": it.sample.end},
            }, ensure_ascii=False) + "\n")
    return len(items)


def load_review_queue(path: str) -> list[ReviewItem]:
    """读回复核清单；坏行（JSON 错误/字段缺失）跳过，不静默吞整体失败。"""
    items: list[ReviewItem] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                s = rec["sample"]
                items.append(ReviewItem(
                    rec["type"], rec["key"], rec["masked"], int(rec["count"]),
                    Occurrence(s["doc"], int(s["start"]), int(s["end"]))))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
    return items


def load_decisions(path: str) -> dict[str, bool]:
    """读人工决策 JSONL：每行 ``{key, keep: bool}``，零明文。文件不存在=空决策。"""
    out: dict[str, bool] = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                out[str(rec["key"])] = bool(rec["keep"])
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
    return out


def finalize_manual(cands: Sequence[Candidate],
                    decisions: dict[str, bool]) -> list[dict]:
    """把 keep 的唯一值回展成全量 occurrence 的 golden_manual 记录（零明文）。

    返回可直接 JSONL 落盘、且被 golden_real._load_manual 消费的记录列表：
    每行 {doc, type, start, end}。discard/未裁决的唯一值不回展。
    """
    keep = {k for k, v in decisions.items() if v}
    recs: list[dict] = []
    for c in cands:
        if item_key(c.etype, c.value) not in keep:
            continue
        recs.append({"doc": c.doc, "type": c.etype,
                     "start": c.start, "end": c.end})
    return recs


def write_manual(records: Sequence[dict], path: str) -> int:
    """写 <root>/golden_manual.jsonl（零明文），返回条数。"""
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(records)


# ------------------------------------------------------------------ 生产侧 IO 适配（带路径防穿越）

def _safe_join(root: str, rel: str) -> str:
    """把清单里的相对路径拼回绝对路径，并硬校验不越出 root（防 ../ 穿越）。"""
    base = os.path.abspath(root)
    target = os.path.abspath(os.path.join(base, rel))
    if target != base and not target.startswith(base + os.sep):
        raise ValueError(f"doc 路径越出案卷根，拒绝读取：{rel!r}")
    return target


def iter_case_texts(root: str) -> Iterable[tuple[str, str]]:
    """生产适配器：递归案卷下 docx / 有文字层 pdf → (相对路径, 文本)。

    复用 golden_real 的文档遍历与文本抽取，保证偏移口径与 eval --real 完全一致。
    """
    from . import golden_real

    for path in golden_real.iter_case_docs(root):
        text = golden_real.extract_text(path)
        if text and text.strip():
            yield os.path.relpath(path, root), text


def default_detector() -> Detector:
    """现网引擎检测器（默认配置，含 NER，纯本地离线、零联网）。

    与 evalkit._engine_detector（故意 use_ner=off 以避免与被测对象循环）不同：
    本工具是「人工复核初筛」，追求召回率，故用默认配置尽量多给候选；最终
    ground truth 由人工裁决背书，不构成自我印证（见模块 docstring）。
    """
    from .config import RedactConfig
    from .engine import RedactionEngine
    from .mapping import MappingStore
    from .textnorm import FoldedText

    cfg = RedactConfig()
    eng = RedactionEngine(cfg)
    store = MappingStore()

    def _detect(text: str) -> Sequence[EntityMatch]:
        folded = FoldedText(text)
        out: list[EntityMatch] = []
        for sp in eng.find(folded, store):
            a, b = folded.to_raw_span(sp.f_start, sp.f_end)
            out.append(EntityMatch(sp.type, sp.plain, a, b))
        return out

    return _detect


def peek_value(root: str, item: ReviewItem) -> str:
    """按代表性 occurrence 的偏移，从只读案卷原位抽取原文（运行时内存态）。

    仅供人工当场核对，调用方（CLI）只把它打印到 stdout；**不得重定向落盘**。
    """
    text = ""
    target = _safe_join(root, item.sample.doc)
    from . import golden_real

    text = golden_real.extract_text(target)
    return text[item.sample.start:item.sample.end]


# ------------------------------------------------------------------ 高层动作（供 evalkit.main 调用）

def review_candidates(items: Sequence[ReviewItem],
                      peek_fn: Callable[[ReviewItem], str],
                      existing: dict[str, bool],
                      decision_sink: Callable[[str, bool], None],
                      input_fn: Callable[[str], str],
                      output_fn: Callable[[str], None] = print) -> dict:
    """r188：交互式批量裁决（可注入 IO 的纯决策循环，便于测试）。

    逐项展示 masked + 类型 + 出现次数 + peek 原文（原文由 peek_fn 提供，**只经
    output_fn 进运行时内存态/终端，绝不落盘**）。人工输入：
      y / yes / 1 / k / keep  -> keep=True
      n / no  / 0 / d / discard -> keep=False
      s / skip -> 跳过该项（不写决策，留待下次续裁）
      q / quit -> 提前结束（已决策项已增量落盘，不丢失）
    已有决策的项默认跳过（断点续裁）。每条决策通过 decision_sink 立即持久化，
    中断/退出不丢已完成部分。零明文：决策只含 key + keep 布尔。

    r192 健壮性（r189/r191 反复登记项，r190 已证数据完整性成立、此为体验收尾）：
      * 用户 Ctrl-C（KeyboardInterrupt）/ stdin EOF（EOFError）时**优雅收尾**——
        打印「已中断、可断点续裁」并置 quit=True 返回，不再 traceback 逃逸到调用方；
      * peek_fn 单篇异常（如 sample 文档被移走）按**可观测跳过**：告警进
        output_fn（仅异常类型名，不落原文/明细）、计入 peek_failed/skipped，
        不中断整轮、不写决策（与 r185 detector 失败可观测哲学一致）。

    Args:
        items: 复核清单；peek_fn: 取原文（生产侧=peek_value）；
        existing: 已有决策 {key: keep}；decision_sink: 决策落盘回调；
        input_fn: 读一行人工输入；output_fn: 输出一行（默认 print）。
    Returns:
        统计 dict：total / kept / discarded / skipped / already / quit /
        peek_failed。
    """
    _KEEP = {"y", "yes", "1", "k", "keep", "是", "保留"}
    _DROP = {"n", "no", "0", "d", "discard", "否", "丢弃"}
    _SKIP = {"s", "skip", "", "跳过"}
    _QUIT = {"q", "quit", "exit", "退出"}

    stat = {"total": len(items), "kept": 0, "discarded": 0,
            "skipped": 0, "already": 0, "quit": False, "peek_failed": 0}

    def _finish(reason: str) -> dict:
        stat["quit"] = True
        output_fn(f"  {reason}；此前决策均已增量落盘，下次可断点续裁。")
        return stat

    for idx, it in enumerate(items, 1):
        if it.key in existing:
            stat["already"] += 1
            continue
        output_fn(f"\n[{idx}/{stat['total']}] key={it.key} type={it.etype} "
                  f"masked={it.masked} count={it.count}")
        # peek 单篇失败：可观测跳过，不中断整轮、不写决策、零原文/明细
        try:
            plain = peek_fn(it)
        except Exception as exc:  # noqa: BLE001 —— peek 后端异常类型不可预知
            stat["peek_failed"] += 1
            stat["skipped"] += 1
            output_fn(f"  [跳过] 原文抽取失败（{type(exc).__name__}），该项留待续裁；"
                      f"不写入决策、不含原文/明细。")
            continue
        output_fn(f"  原文（运行时展示，勿重定向落盘）：{plain}")
        output_fn("  裁决 [y=保留 / n=丢弃 / s=稍后 / q=退出]：")
        # Ctrl-C / EOF：优雅收尾（r190 已证中断不丢数据），不再 traceback 逃逸
        try:
            ans = (input_fn("") or "").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return _finish("已中断（Ctrl-C / 输入结束）")
        if ans in _QUIT:
            stat["quit"] = True
            output_fn("  已退出；此前决策均已增量落盘，下次可断点续裁。")
            break
        if ans in _SKIP:
            stat["skipped"] += 1
            continue
        if ans in _KEEP:
            decision_sink(it.key, True)
            stat["kept"] += 1
        elif ans in _DROP:
            decision_sink(it.key, False)
            stat["discarded"] += 1
        else:
            # 未识别输入按 skip 处理，绝不默认 keep（fail-closed，避免误纳入黄金集）
            stat["skipped"] += 1
            output_fn("  未识别输入，按「稍后」处理（不写入决策）。")
    return stat


def run_review(root: str) -> dict:
    """r188 动作四：交互式批量裁决（生产 IO 包装，完全离线、零明文落盘）。

    依赖 run_extract 先产出复核清单；决策增量写 <root>/golden_decisions.jsonl。
    原文仅按偏移从只读案卷原位抽取、打印到 stdout（运行时内存态，不落盘）。
    """
    qpath = os.path.join(root, REVIEW_QUEUE_NAME)
    dpath = os.path.join(root, DECISIONS_NAME)
    if not os.path.exists(qpath):
        raise FileNotFoundError(f"复核清单不存在，请先 extract：{qpath}")
    items = load_review_queue(qpath)
    existing = load_decisions(dpath)

    def _sink(key: str, keep: bool) -> None:
        # 增量追加（append），已有决策不改写；每条零明文
        with open(dpath, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"key": key, "keep": keep},
                                ensure_ascii=False) + "\n")

    stat = review_candidates(
        items=items,
        peek_fn=lambda it: peek_value(root, it),
        existing=existing,
        decision_sink=_sink,
        input_fn=input,
        output_fn=print,
    )
    stat["decisions_path"] = DECISIONS_NAME
    stat["zero_plaintext"] = True
    return stat


def run_extract(root: str, detector: Optional[Detector] = None) -> dict:
    """动作一：生成去重复核清单（零明文）。

    r185：detector 失败篇数纳入 detector_failed 并置 complete 标志；
    complete=False 时复核清单不完整，禁止据此下任何召回结论（fail-closed）。
    """
    det = detector or default_detector()
    docs = list(iter_case_texts(root))
    failed: list[str] = []
    cands = extract_candidates(docs, det, failed_docs=failed)
    items = dedupe(cands)
    qpath = os.path.join(root, REVIEW_QUEUE_NAME)
    n = save_review_queue(items, qpath)
    return {"docs": len(docs), "candidates": len(cands), "unique": n,
            "queue": REVIEW_QUEUE_NAME, "zero_plaintext": True,
            "detector_failed": len(failed), "complete": not failed}


def run_peek(root: str, sha_prefix: str) -> dict:
    """动作二：按 key/sha 前缀查一个候选，返回原文片段（stdout 展示，不落盘）。"""
    qpath = os.path.join(root, REVIEW_QUEUE_NAME)
    items = load_review_queue(qpath)
    hits = [it for it in items
            if it.key.startswith(sha_prefix) or sha_prefix in it.key]
    if not hits:
        return {"found": 0, "items": []}
    out = []
    for it in hits[:5]:
        out.append({"key": it.key, "type": it.etype, "masked": it.masked,
                    "count": it.count,
                    "sample_text": peek_value(root, it)})
    return {"found": len(hits), "items": out, "stdout_only": True}


def run_finalize(root: str, detector: Optional[Detector] = None) -> dict:
    """动作三：读人工决策 → 回展全量 occurrence → 写 golden_manual.jsonl。"""
    qpath = os.path.join(root, REVIEW_QUEUE_NAME)
    dpath = os.path.join(root, DECISIONS_NAME)
    if not os.path.exists(qpath):
        raise FileNotFoundError(f"复核清单不存在，请先 extract：{qpath}")
    decisions = load_decisions(dpath)
    det = detector or default_detector()
    docs = list(iter_case_texts(root))
    failed: list[str] = []
    cands = extract_candidates(docs, det, failed_docs=failed)
    recs = finalize_manual(cands, decisions)
    mpath = os.path.join(root, MANUAL_NAME)
    # r185 fail-closed：detector 有失败篇时不写残缺 manual，避免 eval --real
    # 基于不完整 occurrence 得出误导性召回。stderr 已逐篇告警，此处明确拒绝。
    if failed:
        return {"kept_unique": sum(1 for v in decisions.values() if v),
                "expanded_occurrences": 0, "manual": MANUAL_NAME,
                "zero_plaintext": True, "detector_failed": len(failed),
                "complete": False, "written": False}
    n = write_manual(recs, mpath)
    kept = sum(1 for v in decisions.values() if v)
    return {"kept_unique": kept, "expanded_occurrences": n,
            "manual": MANUAL_NAME, "zero_plaintext": True,
            "detector_failed": 0, "complete": True, "written": True}
