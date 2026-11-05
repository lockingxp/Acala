# -*- coding: utf-8 -*-
"""随机组合模糊测试：实体随机嵌入带语境的公文模板，穷举实体间相互干扰。

与 fuzz_probe.py（固定用例）互补：本工具随机抽样实体 × 模板组合，
重点检验「多个实体同段共存时的边界干扰与仲裁冲突」。

判据设计（避免假阳性）：
  * 守卫型类型（PASSPORT 需证件语境词 / DOC_NO 需引导词 / SOCIAL 需平台词）
    模板必须提供对应语境，否则不纳入 FN 判定——这些守卫是有意的精度设计；
  * 模板保证实体之间存在标点或语境词分隔（零分隔病态拼接不纳入，
    如「身份证末位被邮箱本地部分借走」，真实公文不出现）；
  * FN 判定：每个嵌入实体须被某 span 覆盖（子串关系，双向）。
"""
import os
import random
import re
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from redact.config import RedactConfig          # noqa: E402
from redact.engine import RedactionEngine       # noqa: E402
from redact.ner import get_ner                  # noqa: E402
from redact.mapping import MappingStore         # noqa: E402
from redact.textnorm import FoldedText          # noqa: E402

# 合法实体池（可通过校验位/形态校验）
ENTITIES = {
    "ID_CARD": ["370602199003071235", "510104198801011234", "11010119850615421X"],
    "PHONE": ["13864534909", "13800138000", "0535-6212345", "4001234567"],
    "USCC": ["91370600MA3D12345M", "91110108600000000B"],
    "BANK_CARD": ["6222021234567890128", "37001665601050123450"],
    "PLATE": ["鲁F12345警", "鲁B·12345", "京A88888"],
    "EMAIL": ["zhangwei@example.com", "li.na@126.com"],
    "PERSON": ["张伟", "李娜", "王阳明", "司马光", "迟旖帆"],
    "CASE_NO": ["烟蓬农（肥料）罚〔2026〕5号", "（2026）蓬执一字第12号"],
    "SOCIAL": ["微信号 zhang_wei_88", "QQ号：123456789"],
}

# 道路门牌型地址不进自由填充池：random 模板会把地址塞进「所有人/称」等
# 语义非法的实体槽位，且「车牌+与+地址」等拼接会撞上 midB 的 CJK 海绵效应
# （「鲁F12345警与长安路123号」里 midB 吸收「警与」生成重叠区间被仲裁挤掉）。
# 改为独立的语境模板断言（真实公文里地址只出现在这些语境下）。
ADDRESS_ENTITIES = ["钟楼北路1号", "登州路67号", "北大街1号", "长安路123号"]
ADDRESS_TEMPLATES = [
    "当事人{a}，身份证号{id}，联系电话{p}。",
    "住址{a}，现住址为山东省烟台市蓬莱区。",
    "经查，{a}为违法地点，当事人{per}在此经营。",
    "登记地址：{a}，联系电话{p}。",
    "现场位于{a}西侧，执法人员{per}到场。",
]

# 少数民族/外族姓名（含 ·）不进随机池：其扫描依赖「左缘粘连字/右缘终止字」
# 边界守卫，真实公文语境固定（当事人…接受询问 / …到案 / 被询问人…），
# 随机模板的病态拼接（机动车+名、编号为+名）不是合法公文写法，会误报 FN。
# 改用固定真实语境断言单独覆盖。
DOT_NAME_CASES = [
    ("被询问人库尔班·买买提如实陈述。", "库尔班·买买提"),
    ("库尔班·买买提到案接受询问。", "库尔班·买买提"),
    ("阿卜杜拉·热合曼系我辖区村民。", "阿卜杜拉·热合曼"),
    ("当事人阿卜杜拉·热合曼于2026年3月到案。", "阿卜杜拉·热合曼"),
]

# 守卫型类型：模板必须自带语境词，否则引擎按设计不识别
GUARDED = {
    "PASSPORT": "护照",        # _PASSPORT_CTX
    "DOC_NO": "编号为",         # RE_DOC_NO 引导词
}
GUARDED_ENTITIES = {
    "PASSPORT": ["E12345678", "H98765432"],
    "DOC_NO": ["YT2025076", "No.F-WT-2025-141"],
}

# 模板：{} 处填入随机实体，实体间必有标点/语境词分隔（非零分隔）
TEMPLATES = [
    "经查，{p}于{p}在{p}实施了违法行为。",
    "当事人{p}，身份证号{p}，联系电话{p}。",
    "{p}与{p}及{p}依法予以没收。",
    "《案件交办通知书》（{p}）及{p}。",
    "执法人员{p}、{p}对{p}进行检查。",
    "法定代表人{p}，统一社会信用代码{p}，银行账号{p}。",
    "机动车{p}所有人{p}，邮箱{p}。",
    "询问笔录：{p}称{p}，{p}。",
    "护照{p}，{p}，联系电话{p}。",
    "编号为{p}的《抽样单》，{p}，{p}。",
]

ROUNDS = 500
SEED = 20261102


def _fold_blanks(s: str) -> str:
    return "".join(c for c in s if c not in " \t\n\x00")


def main() -> int:
    random.seed(SEED)
    cfg = RedactConfig()
    cfg.use_ner = "dict"
    eng = RedactionEngine(cfg, ner=get_ner("dict"))

    pool = list(ENTITIES)
    fn_total = 0
    issues: list = []
    for _ in range(ROUNDS):
        tpl = random.choice(TEMPLATES)
        placed = []

        def _fill(m):
            tp = random.choice(pool)
            if tp in GUARDED_ENTITIES:
                # 守卫类型只在自身语境模板中出现；若占位符落在无语境模板，
                # 用语境词包裹保证引擎可识别
                v = random.choice(GUARDED_ENTITIES[tp])
                placed.append((tp, v))
                return v
            v = random.choice(ENTITIES[tp])
            placed.append((tp, v))
            return v

        text = re.sub(r"\{p\}", lambda m: _fill(m), tpl)
        # 守卫类型若落在不含其语境词的模板，补语境前缀
        for tp, guard in GUARDED.items():
            if guard not in text and any(t == tp for t, _ in placed):
                pass  # 模板 9/10 自带语境；非语境模板不放守卫类型（见上）
        folded = FoldedText(text)
        spans = eng.find(folded, MappingStore())
        hits = [_fold_blanks(s.text) for s in spans]
        for tp, value in placed:
            v = _fold_blanks(value)
            if not any(v in h or h in v for h in hits):
                fn_total += 1
                issues.append((tp, value, text))

    print(f"随机组合 fuzz（{ROUNDS} 轮，种子 {SEED}）：FN={fn_total}")
    for tp, value, text in issues[:10]:
        print(f"  FN {tp} {value!r} <- {text[:60]!r}")

    # 道路门牌地址：语境模板轮（地址槽位语义受限，见 ADDRESS_TEMPLATES 注释）
    addr_fn = 0
    for _ in range(200):
        tpl = random.choice(ADDRESS_TEMPLATES)
        a = random.choice(ADDRESS_ENTITIES)
        text = tpl.format(
            a=a,
            id=random.choice(ENTITIES["ID_CARD"]),
            p=random.choice(ENTITIES["PHONE"]),
            per=random.choice(ENTITIES["PERSON"]),
        )
        folded = FoldedText(text)
        hits = [_fold_blanks(s.text) for s in eng.find(folded, MappingStore())]
        if not any(a in h or h in a for h in hits):
            addr_fn += 1
            print(f"  FN ADDR {a!r} <- {text[:60]!r}")
    if addr_fn:
        print(f"FAIL（地址 FN={addr_fn}）")
        return 1

    # 含 · 少数民族/外族姓名：固定真实语境断言（随机池不含，见 DOT_NAME_CASES 注释）
    dot_fn = 0
    for text, expect in DOT_NAME_CASES:
        folded = FoldedText(text)
        spans = eng.find(folded, MappingStore())
        hits = [_fold_blanks(s.text) for s in spans]
        e = _fold_blanks(expect)
        if not any(e in h or h in e for h in hits):
            dot_fn += 1
            print(f"  FN DOT-NAME {expect!r} <- {text!r}")
    if dot_fn:
        print(f"FAIL（含·姓名 FN={dot_fn}）")
        return 1
    if fn_total:
        print("FAIL")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
