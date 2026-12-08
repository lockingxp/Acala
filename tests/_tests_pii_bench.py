# -*- coding: utf-8 -*-
"""PII Bench ZH 噪声格式回归测试（r782 引入）。

来源：PII Bench ZH chat 子集（HuggingFace asgdaudahu/pii-bench-zh），
压力测试噪声格式：空格手机号、emoji 穿插、中英混杂、无正式标记。

目标：确保规则层对噪声格式不漏脱（不要求精确率，只要求召回）。
"""
from __future__ import annotations

from _harness import check  # noqa: F401


def test_pii_bench_noise() -> None:
    """PII Bench ZH 噪声格式回归（空格手机号/emoji/中英混杂）。"""
    print("\n=== PII Bench ZH 噪声格式回归 ===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    def find_spans(text: str) -> list:
        cfg = RedactConfig(use_ner="off", session_salt="")
        cfg.enabled = list(ENTITY_LABELS.keys())
        return [s.text for s in RedactionEngine(cfg, ner=None).find(FoldedText(text), MappingStore())]

    # 1. 空格分隔手机号
    spans = find_spans("联系电话 138 1234 5678")
    check("PII-Bench 空格手机号-脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 2. 横杠分隔手机号
    spans = find_spans("手机 138-1234-5678")
    check("PII-Bench 横杠手机号-脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 3. Emoji 穿插
    spans = find_spans("张三📱13800138000")
    check("PII-Bench emoji穿插-手机号脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 4. 中英混杂 + 手机号
    spans = find_spans("pls contact 张三 phone:13812345678")
    check("PII-Bench 中英混杂-人名脱敏",
          any("张三" in s for s in spans), f"spans={spans}")
    check("PII-Bench 中英混杂-手机号脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 5. 无正式标记（口语化）
    spans = find_spans("我的电话是13800138000")
    check("PII-Bench 口语化-手机号脱敏",
          any("138" in s for s in spans), f"spans={spans}")

    # 6. 空格分隔身份证
    spans = find_spans("身份证 3706 8401 0112 3456")
    check("PII-Bench 空格身份证-脱敏",
          any("3706" in s for s in spans), f"spans={spans}")

    # 7. 邮箱含 emoji
    spans = find_spans("邮箱 zhang🐱san@example.com")
    check("PII-Bench emoji邮箱-脱敏",
          any("@" in s for s in spans), f"spans={spans}")

    # 8. 地址含空格
    spans = find_spans("住址 山东省 烟台市 芝罘区 中山路123号")
    check("PII-Bench 空格地址-脱敏",
          len(spans) > 0, f"spans={spans}")


__all__ = ["test_pii_bench_noise", "test_latin_pseudonym", "test_en_person_names", "test_en_title_names_r732", "test_email_glue_r825", "test_adjacent_pii_glue_r826", "test_rare_tail_names_r828", "test_r829_person_recall_fixes", "test_r830_rare_tail_names"]


def test_en_person_names() -> None:
    """r786 审计 P0：英文人名兜底（tagger 不识别英文名）。"""
    print("\n=== 英文人名回归（r786）===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig(use_ner="max_recall", session_salt="")
    cfg.enabled = list(ENTITY_LABELS.keys())
    eng = RedactionEngine(cfg, ner=None)
    # 英文人名（Title Case 词序列）→ PERSON
    for t in ["Kevin Pead – sentence", "Jonathan Swift proposal", "Daniel Watkins case"]:
        spans = [s for s in eng.find(FoldedText(t), MappingStore()) if s.type == "PERSON"]
        check(f"r786 {t!r} → 英文人名脱敏", len(spans) >= 1, f"spans={spans}")
    # 机构/普通 Title Case 不误判
    for t in ["The Report of the Chinese Government", "Greater London Authority"]:
        spans = [s for s in eng.find(FoldedText(t), MappingStore()) if s.type == "PERSON"]
        check(f"r786 {t!r} → 不误判", not spans, f"spans={spans}")
    # 中文署名行仍生效
    spans = [s for s in eng.find(FoldedText("本报记者 陶軍飛"), MappingStore()) if s.type == "PERSON"]
    check("r786 中文署名行生效", len(spans) == 1, f"spans={spans}")


def test_en_title_names_r732() -> None:
    """r732/r733（协作机交接合入）：英文称谓+人名 raw 通道、全大写、
    bare 二人名；守卫防整句/多词专名误召。"""
    print("\n=== 英文称谓人名回归（r732/r733）===")
    from redact.config import RedactConfig, ENTITY_LABELS
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig(use_ner="max_recall", session_salt="")
    cfg.enabled = list(ENTITY_LABELS.keys())
    eng = RedactionEngine(cfg, ner=None)
    # 称谓+人名（Title Case 与全大写双形态）
    for t in ["Colonel Dent went home.", "Mr. Edward arrived.",
              "COLONEL DENT retired.", "Major General Smith spoke."]:
        spans = [s for s in eng.find(FoldedText(t), MappingStore()) if s.type == "PERSON"]
        check(f"r732 {t!r} → 称谓人名脱敏", len(spans) >= 1, f"spans={spans}")
    # bare 二人名（无称谓，r733）
    for t in ["said Kevin Pead.", "asked Jonathan Swift."]:
        spans = [s for s in eng.find(FoldedText(t), MappingStore()) if s.type == "PERSON"]
        check(f"r733 {t!r} → bare 二人名脱敏", len(spans) >= 1, f"spans={spans}")
    # 守卫：整句/多词专名/停用词不误判
    for t in ["It is not necessary that they go.",
              "New York City is big.",
              "He said That was wrong."]:
        spans = [s for s in eng.find(FoldedText(t), MappingStore()) if s.type == "PERSON"]
        check(f"r733 {t!r} → 不误判", not spans, f"spans={spans}")
    # to_raw_span/from_raw_span 互逆（r732 textnorm 新增）
    ft = FoldedText("Hello Colonel Dent.")
    rs = ft.to_raw_span(5, 15)  # folded「ColonelDent」→ raw 坐标
    check("r732 from_raw_span 互逆", ft.from_raw_span(*rs) == (5, 15),
          f"{rs} -> {ft.from_raw_span(*rs)}")


def test_latin_pseudonym() -> None:
    """r783 审计 P1：英文/拉丁语源文本生成同语种假名（不嵌入中文假名）。"""
    print("\n=== 拉丁假名回归（r783）===")
    from redact.pseudonym import PseudonymGenerator

    gen = PseudonymGenerator(seed=783)
    # 英文人名/地名/机构 → 拉丁假名（等长、保留结构、无中文字符）
    for plain, typ in [("Jordan-Coleman", "PERSON"), ("Macau", "ADDRESS"),
                       ("Ireland", "ADDRESS"), ("Jonathan Swift", "PERSON"),
                       ("Greater London Authority", "ORG")]:
        v = gen.generate(typ, plain, seq=100)
        check(f"r783 {plain!r} → 拉丁假名",
              all(c.isascii() and (c.isalpha() or c in "- ") for c in v)
              and len(v) == len(plain), f"{plain!r} -> {v!r}")
    # 中文语源不受影响
    v = gen.generate("PERSON", "张三丰", seq=100)
    check("r783 中文人名仍中文假名", not v.isascii(), f"张三丰 -> {v!r}")


def test_email_glue_r825() -> None:
    """r825 审计 P1：相邻邮箱折叠粘连致第二个域名明文残留。

    FoldedText 对字母间空格一律删除，「a@x.com b@x.com」被折成
    「a@x.comb@x.com」，RE_EMAIL 吞成一个 span，第二个邮箱只替用户名、
    域名明文残留。修复：两侧 token 均含 @ 时保留 SEP 哨兵。
    """
    print("\n=== 邮箱粘连回归（r825）===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.textnorm import FoldedText
    from redact.mapping import MappingStore

    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None)

    # 折叠层：两侧含 @ 的空白保留 SEP，其他空白删除（行为不变）
    ft = FoldedText("电子信箱 ir@dencare.com.cn ir@dencare.com.cn")
    check("r825 邮箱间空白保留 SEP", "\x00" in ft.folded,
          f"folded={ft.folded!r}")
    for s in ["5101 0419 8801 0112 34", "张  伟", "John Smith 说"]:
        f2 = FoldedText(s)
        check(f"r825 非邮箱场景折叠不变 {s!r}", "\x00" not in f2.folded or s == "张  伟",
              f"folded={f2.folded!r}")

    # 识别层：两个邮箱各自独立 span，域名不残留
    hits = [s for s in eng.find(FoldedText(
        "电子信箱 ir@dencare.com.cn ir@dencare.com.cn"), MappingStore()) if s.type == "EMAIL"]
    check("r825 两个邮箱各自识别", len(hits) == 2, f"hits={len(hits)}")


def test_adjacent_pii_glue_r826() -> None:
    """r826 审计 P1：相邻同类 PII 折叠粘连致漏检 + 假名不稳。

    字母/数字间空格一律删除时，「021-69136448 021-69136448」被折成
    「021-69136448021-69136448」，两条固话规则同时失配；手机号同理。
    修复：两侧 token 都像完整 PII 时保留 SEP 哨兵。
    """
    print("\n=== 相邻 PII 粘连回归（r826）===")
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None)

    f = FoldedText("电话 021-69136448 021-69136448")
    check("r826 相邻固话保留 SEP", "\x00" in f.folded, f"folded={f.folded!r}")
    f2 = FoldedText("身份证 5101 0419 8801 0112 34")
    check("r826 身份证分组仍折叠", "\x00" not in f2.folded,
          f"folded={f2.folded!r}")

    for t in ["电话 021-69136448 021-69136448",
              "手机 13800138000 13800138000"]:
        hits = [s for s in eng.find(FoldedText(t), MappingStore())
                if s.type == "PHONE"]
        check(f"r826 相邻 PII 各自识别 {t[:8]!r}", len(hits) == 2,
              f"hits={len(hits)}")


def test_r829_person_recall_fixes() -> None:
    """r829 审计：冷僻尾字人名 + 人名边界吞功能字。

    「李欢」（执行裁定公告当事人）、「廖世剖」（家装文书「姓名为」）
    尾字不在 GIVEN_TAIL，产品默认 auto 亦漏——补欢剖。
    「被告黄涛买卖合同」→「黄涛买」吞功能字「买」，产物断字成
    「被告华嘉超卖合同纠纷」——3 字分支尾字未排除动词/功能字，
    补 _VERB_FUNC_TAILS 排除后回退 2 字「黄涛」正确脱敏。
    """
    print("\n=== r829 人名召回与边界回归 ===")
    from redact import rules_person as rp

    # 尾字白名单：欢剖补入，业务词不受影响
    for n in ["李欢", "廖世剖"]:
        check(f"r829 冷僻尾字 {n!r} 放行", rp.is_plausible_person_name(n),
              f"plausible={rp.is_plausible_person_name(n)}")
    for n in ["欢迎", "社会", "欢乐"]:
        check(f"r829 业务词 {n!r} 拦截", not rp.is_plausible_person_name(n),
              f"plausible={rp.is_plausible_person_name(n)}")

    # 功能字边界：姓+名+功能字不放行（回退 2 字），真实 3 字名不受影响
    for n in ["黄涛买", "黄涛于", "黄涛向", "黄涛和"]:
        check(f"r829 功能字尾 {n!r} 拦截", not rp.is_plausible_person_name(n),
              f"plausible={rp.is_plausible_person_name(n)}")
    for n in ["黄涛", "曹胜奎", "陈增社"]:
        check(f"r829 真名 {n!r} 放行", rp.is_plausible_person_name(n),
              f"plausible={rp.is_plausible_person_name(n)}")

    # 端到端：公文句式产物不断字
    import subprocess
    import sys
    import tempfile
    from pathlib import Path as _P

    with tempfile.TemporaryDirectory() as td:
        src = _P(td) / "n.md"
        src.write_text("被告黄涛买卖合同纠纷一案，黄涛于本判决生效之日。",
                       encoding="utf-8")
        subprocess.run(
            [sys.executable, "main.py", "redact", "-i", str(src),
             "--strategy", "pseudonym", "-p", "AcalaSelfImp2026",
             "--json-report", str(_P(td) / "r.json"),
             "--no-ocr", "--skip-images", "--skip-pdf", "--skip-ofd"],
            check=True, capture_output=True, cwd=str(_P(__file__).resolve().parent.parent))
        out = (_P(td) / "n_脱敏.md").read_text(encoding="utf-8")
        check("r829 公文句式产物完整", "买卖合同纠纷一案" in out
              and "于本判决生效之日" in out, f"out={out!r}")


def test_rare_tail_names_r828() -> None:
    """r825~r828 审计：冷僻尾字人名（朱沙/陈增社/刘溦）整名漏召回。

    尾字「沙/社/溦」不在 GIVEN_TAIL 白名单，产品默认 auto 模式亦漏，
    同段其他人名已伪化形成半脱敏。补入白名单后须保证业务词
    （社会/沙漠/沙场）不被误判成人名。
    """
    print("\n=== 冷僻尾字人名回归（r828）===")
    from redact.rules_person import is_plausible_person_name

    for name in ["朱沙", "陈增社", "刘溦"]:
        check(f"r828 冷僻尾字人名放行 {name}",
              is_plausible_person_name(name), f"{name} 仍被拒")
    for word in ["社会", "沙漠", "沙场", "社团"]:
        check(f"r828 业务词不误判 {word}",
              not is_plausible_person_name(word), f"{word} 误判为人名")


def test_r830_rare_tail_names() -> None:
    """r830 审计：尾字白名单再补 4 字（澍革铮伊）。

    「汪澍」「韩革」「孙铮」（2字）、「乔伊威」（3字，中字「伊」缺失）
    ——产品默认 auto 亦漏。预检姓+澍/革/铮/伊与常用词零碰撞。
    「赵中华」「刘万超」被 PERSON_FORBIDDEN_CHARS 的「中」「万」拦截
    （真名与常用词冲突，需 NER 语境，放开风险高）——记档不改码。
    """
    print("\n=== r830 尾字白名单回归 ===")
    from redact import rules_person as rp

    for n in ["汪澍", "韩革", "孙铮", "乔伊威"]:
        check(f"r830 补字 {n!r} 放行", rp.is_plausible_person_name(n),
              f"plausible={rp.is_plausible_person_name(n)}")
    # 禁字冲突：赵中华/刘万超保持拦截（已知张力，不强行放开）
    for n in ["赵中华", "刘万超"]:
        check(f"r830 禁字冲突 {n!r} 保持拦截",
              not rp.is_plausible_person_name(n),
              f"plausible={rp.is_plausible_person_name(n)}")
