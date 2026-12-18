"""角色锚定召回 + 人名/范围扫描（r480：从 rules.py 抽出的自包含尾段）。

门面 rules.py 在所有符号定义完成后 re-export 本模块（避循环导入），
外部 `from redact.rules import _scan_persons` 等调用点保持不变。
"""

from __future__ import annotations

import bisect
import re
from typing import Iterable, List, Tuple

from .dictionary import (ADDR_TAIL_CHARS, COMPOUND_SURNAMES,
                         JUDICIAL_STOPWORDS, NAME_DOT, PERSON_BLOCK_WORDS,
                         PERSON_FORBIDDEN_CHARS, PERSON_TAIL_OK, SURNAMES)
from .rules import (G, GIVEN_TAIL, GX, PLACEHOLDER, RE_PERSON, RuleHit,
                    _ADDR_TAIL_EXTRA, _COMPOUND_FROZEN, _GIVEN_WORDS_2_SET,
                    _JUDICIAL_STOPWORDS_RE, _PERSON_BLOCK_WORDS_RE,
                    _PERSON_DENY_RE, _RARE_SURNAMES, _STOP_ALL_RE,
                    _SURNAME_FROZEN, _clean, _common_words_active,
                    _scan_dot_names, _tail_gate, is_plausible_person_name)
# r669：组合表从 rules_person 直取（rules.py 的 star import 在本模块
# import 时尚未执行到，循环 import 风险）——rules_person 无 rules_role 依赖。
from .rules_person import (
    _DIGIT_TAIL_COMPOUND,
    _FOREIGN_PERSON_NAMES_FROZEN,
    _FOREIGN_PLACE_NAMES_FROZEN,
    _FOREIGN_PERSON_NAMES_EN_FROZEN,
    _FOREIGN_PLACE_NAMES_EN_FROZEN,
    _FOREIGN_PERSON_NAMES_EN_NOSPACE,
    _FOREIGN_PLACE_NAMES_EN_NOSPACE,
    _CITY_NAME_PREFIXES,
)  # noqa: E402


# ---------------------------------------------------------------- 角色锚定召回
# r005（r428 P1 定向复现，法院公告语料）：识别层对「原告万良富」「被告陈碧珍」
# 「万良富诉吴建」这类角色词锚定的人名存在系统性漏召回——
#   * 「万」既是人名禁用字（防「三万元」切出「万」）又是真实姓氏，
#     is_plausible 的按字禁用守卫把「万良富」整体拒绝（NER 也未召回）；
#   * 标题「X诉Y」的原告位无任何角色词前缀，主扫描器缺乏起跳依据。
# 本路只在角色词（原告/被告/上诉人/被执行人…）或「X诉」锚点后补召人名，
# 锚点语境本身排除了「三万元」「万里长城」这类禁用字 FP 场景，故允许
# 首字「万」豁免（中尾字禁用字照常拒绝）。分数低于主路（0.56），仅补缺。

_ROLE_ANCHOR_RE = re.compile(
    r"(?:被上诉人|被执行人|再审申请人|被申请人|委托代理人|辩护人|犯罪嫌疑人"
    r"|受送达人|被询问人|被调查人|直接责任人|法定代表人|案件名称|原告人|上诉人|被告人"
    r"|申诉人|自诉人|起诉人|第三人|被害人|嫌疑人|受委托人|询问人|记录人|申请人"
    r"|经营者|员工|证人|当事人|姓名|原告|被告|代理人|委托人|负责人"
    # r019 审计 F001：「相对人名称:」字段标签（行政处罚相对人）——
    # 「祖丙路」类罕见姓+白名单外名字整名残留，锚定路原标签表没覆盖。
    # r021 审计 P0：「被举报人/被处罚人」字段标签（执法/处罚文书高频）
    # ——白录章/冀艳类整名残留（r021 F001/F006）。
    r"|相对人名称|相对人|当事人姓名|被举报人|被处罚人)"
    # 分隔符仅认字段符（冒号/竖线/空白）与「数字+字段符」（当事人2：张三）；
    # 逗号/顿号是子句边界不是字段边界——「项目负责人，费尽心机」类若容忍
    # 逗号会把后续子句头切成人名（neg_fuzz 实测 FP）。姓名/案件名称是
    # 字段表标签（被询问人：姓名王为民 / 案件名称王为民涉嫌），标签与
    # 字段符的先后两种顺序均容忍。
    r"(?:\d)?[：:|\s]{0,2}(?:姓名|案件名称)?[：:|\s]{0,2}"
    r"([一-鿿]{2,3})"
)
_SU_ANCHOR_RE = re.compile(r"(?:^|[^一-鿿])([一-鿿]{2,3})(?=诉)")
# r012（r012 审计 P1）：「1.王岩，身份证号3706…」枚举序号+人名+证件号
# 连排——语境极强（身份证号紧跟），锚定校验全放宽。序号后允许 .／、／：。
_ID_ANCHOR_RE = re.compile(
    r"(?:^|[^\d一-鿿])\d{1,3}[.、：:]\s*"
    r"([一-鿿]{2,3})"
    r"(?=，?\s*身份证号)"
)


def _role_anchored_name_ok(name: str, relax: bool = False) -> bool:
    """角色锚定路的放宽校验（首字豁免「万」、中字豁免「为」、3 字放开尾字）。

    与 is_plausible_person_name 的差异：
      * 首字「万」豁免——万既是禁用字（防「三万元」切「万」）又是真实姓氏，
        锚点语境排除「三万元」场景；
      * 中字「为」豁免——王为民/李为民类真实人名被按字禁用误杀；连词
        「与/和/及」仍拒（被告王与李类误切由中字守卫拦截）；
      * 3 字候选放开尾字白名单——「张铧镔」「王宏章」类罕见名尾字不在
        GIVEN_TAIL，但法定代表人/当事人锚点下「姓氏+2字」几乎必为人名；
        2 字候选无中字结构可用，尾字白名单照常（守卫更紧）。
    禁用字首/中/尾分层后，禁用字尾（王与/马到）与 2 字非常用尾仍被拒；
    「张某某」类已掩码占位名不二次脱敏。

    relax=True（r012）：仅放宽姓表门槛——罕见姓小集合（庚/修）在强字段锚
    （法定代表人/经营者等）下按人名放行。中字/尾字禁用与 2 字尾白名单
    一律不放松（neg_fuzz 实证：全程/王与李/马到成类 FP 必须靠这些门槛
    拦截；宋时钻类中字禁用名暂留缺口，见 r012 复核记录）。"""
    if not (2 <= len(name) <= 4) or NAME_DOT in name:
        return False
    if _JUDICIAL_STOPWORDS_RE.search(name) or _PERSON_DENY_RE.search(name):
        return False
    if _PERSON_BLOCK_WORDS_RE.search(name):
        return False
    if name in _common_words_active() or name[:2] in _common_words_active():
        return False
    if "某" in name:
        return False
    # 禁用字分层：首字仅豁免「万」；中字仅豁免「为」；尾字一律拒绝
    if name[0] in PERSON_FORBIDDEN_CHARS and name[0] != "万":
        return False
    if name[-1] in PERSON_FORBIDDEN_CHARS:
        return False
    if len(name) >= 3:
        middle = set(name[1:-1]) & PERSON_FORBIDDEN_CHARS
        # r021 审计 P0：中字「元」并入豁免——「徐元俊」（受委托人，7 文件
        # 16 处残留）元为金额单位字被连坐禁用；真实人名中字「元」（元杰/
        # 元辉/元俊）常见。FP 面：「X元Y」3 字且 Y∈名尾且 X∈姓——
        # 「三元店」（一∉姓）等金额语境由姓位判据拦截。
        if middle - {"为", "元"}:
            return False
    # 2 字候选仍守尾字白名单
    if len(name) == 2 and name[-1] not in GIVEN_TAIL and name not in _GIVEN_WORDS_2_SET:
        return False
    if name[0] not in SURNAMES and name[:2] not in COMPOUND_SURNAMES:
        if not (relax and name[0] in _RARE_SURNAMES):
            return False
    return True


def _scan_role_anchored(folded: str, masked: str,
                        exclude, protected) -> List[RuleHit]:
    """角色词锚定 / X诉 锚定的人名补召回（r005 P1）。

    folded 与 masked 等长（停用词掩码为等长占位符），锚点在 folded 上匹配、
    候选在 masked 上复核未被掩码，位置两相通用。
    """
    hits: List[RuleHit] = []
    # r012：字段锚与证件号锚走 relax（字段语义保证人名）；X诉锚维持严格。
    for rx, relax in ((_ROLE_ANCHOR_RE, True), (_SU_ANCHOR_RE, False),
                      (_ID_ANCHOR_RE, True)):
        for m in rx.finditer(folded):
            a = m.start(1)
            # r669（r668 攻坚续）：锚定路组合表优先——首两字构成组合表内
            # 2 字词（张三/李四类）时直接取 2 字，不再试 3 字「张三认」
            # （relax 轻口径放行 3 字尾字「认」类结构字的缺陷）。
            if a + 2 <= len(folded)                     and folded[a:a + 2] in _DIGIT_TAIL_COMPOUND:
                lengths = (2,)
            else:
                lengths = (3, 2)
            for length in lengths:
                b = a + length
                if b > len(folded):
                    continue
                seg = folded[a:b]
                if masked[a:b] != seg:
                    continue  # 候选含停用词掩码，非人名
                # r021 审计 P0：切片纯汉字守卫——锚定用手工切片（不受捕获组
                # [一-鿿] 限制），「被处罚人：冀艳，」的 3 字切片「冀艳，」
                # 把逗号切进候选（假名覆盖逗号、句子标点丢失）。候选须全汉字。
                if not all("一" <= ch <= "鿿" for ch in seg):
                    continue
                if not _role_anchored_name_ok(seg, relax):
                    continue
                # r015：右跨界守卫（与主路同款）——「询问人李强签字」的锚定
                # 3 字候选「李强签」跨过「签字」词界（签+字成词），须退到
                # 2 字真名。主路有此守卫而锚定路原无，r015 包含替换放大了
                # 该缺陷（锚定 3 字会把正确的主路 2 字覆盖掉）。
                if b < len(folded) and seg[-1] + folded[b] in _common_words_active():
                    continue
                if _overlaps_any(a, b, protected):
                    continue
                if exclude is not None and _overlaps_any(a, b, exclude):
                    continue
                hits.append(RuleHit("PERSON", a, b, seg, 0.56))
                break  # 该锚点取最长合理解即止
    # r005：锚定名同文传播——结构化字段（当事人/法定代表人等）命中的高置信
    # 人名，其在同文其余位置的叙述性出现（「王为民陈述」「对王为民进行调查」）
    # 一并收治；与主路命中的去重由 _scan_persons 收尾统一处理。
    for h in list(hits):
        for m in re.finditer(re.escape(h.text), folded):
            a, b = m.start(), m.end()
            if a == h.start:
                continue
            if masked[a:b] != h.text:
                continue
            if _overlaps_any(a, b, protected):
                continue
            if exclude is not None and _overlaps_any(a, b, exclude):
                continue
            hits.append(RuleHit("PERSON", a, b, h.text, 0.56))
    return hits


def _scan_foreign_names(masked: str):
    """r150：扫描外国人名中文音译名（词典命中即产出 span）。

    逐位置检查 masked[i:] 是否以某个 FOREIGN_PERSON_NAME 开头，
    由长到短取最长命中（避免「特朗普」被「特朗」截断——虽然「特朗」
    不在词典里，但通用逻辑保证长词优先）。
    """
    n = len(masked)
    i = 0
    while i < n:
        matched = False
        for length in range(min(8, n - i), 1, -1):
            seg = masked[i:i + length]
            if seg in _FOREIGN_PERSON_NAMES_FROZEN:
                yield i, i + length, seg
                i += length
                matched = True
                break
        if not matched:
            i += 1


def _scan_foreign_places(masked: str):
    """r150：扫描外国地名中文音译名（词典命中即产出 ORG span）。"""
    n = len(masked)
    i = 0
    while i < n:
        matched = False
        for length in range(min(10, n - i), 1, -1):
            seg = masked[i:i + length]
            if seg in _FOREIGN_PLACE_NAMES_FROZEN:
                yield i, i + length, seg
                i += length
                matched = True
                break
        if not matched:
            i += 1


def _scan_foreign_person_names_en(masked: str):
    """r150：扫描外国人名英文原文（词典命中即产出 PERSON span）。

    折叠文本中空格被删除（拉丁字符间），需同时检查原文与空格移除变体。
    """
    n = len(masked)
    i = 0
    while i < n:
        matched = False
        for length in range(min(40, n - i), 3, -1):
            seg = masked[i:i + length]
            if seg in _FOREIGN_PERSON_NAMES_EN_FROZEN:
                yield i, i + length, seg
                i += length
                matched = True
                break
            # 空格移除变体（折叠文本中 "New York" → "NewYork"）
            if seg in _FOREIGN_PERSON_NAMES_EN_NOSPACE:
                yield i, i + length, seg
                i += length
                matched = True
                break
        if not matched:
            i += 1


def _scan_foreign_place_names_en(masked: str):
    """r150：扫描外国地名英文原文（词典命中即产出 ORG span）。"""
    n = len(masked)
    i = 0
    while i < n:
        matched = False
        for length in range(min(40, n - i), 3, -1):
            seg = masked[i:i + length]
            if seg in _FOREIGN_PLACE_NAMES_EN_FROZEN:
                yield i, i + length, seg
                i += length
                matched = True
                break
            if seg in _FOREIGN_PLACE_NAMES_EN_NOSPACE:
                yield i, i + length, seg
                i += length
                matched = True
                break
        if not matched:
            i += 1


def _scan_persons(folded: str, exclude: "Iterable[Tuple[int, int]]" = None,
                 blacklist=()) -> List[RuleHit]:
    """
    逐位置扫描人名。
    为什么不用 finditer 一把梭：re.finditer 命中后会把游标直接推到匹配末尾，
    于是 "被询问人张伟" 这种长串一旦整体校验失败，里面的 "张伟" 就被跳过了。
    这里每个起点都试一次，失配只前进一个字符，保证不漏。

    两路捕获：
      * 主路：汉字姓氏起头的普通姓名（复姓/单姓 + 1~3 名），姓氏预筛省约 90% 试探；
      * 少数族裔/外族姓名路：含 · 分隔符（库尔班·买买提），不以汉字姓氏起头，
        单独用 _scan_dot_names 捕获，再过一遍 is_plausible_person_name 闸门。
    机构区间（exclude）内的人名片段不再单独识别——整段已被 ORG 覆盖脱敏，
    避免把机构名（如「中国共产党山东省委员会」里的「党山东」）误切成人名。
    """
    hits: List[RuleHit] = []
    masked = _mask_stopwords(folded)
    # r330：区间集一次预处理，_overlaps_any 每次查询从 O(m) 降到 O(log m)。
    # prepare_ranges 与旧线性实现经 10000 组随机差分验证完全等价。
    protected = prepare_ranges(_book_title_ranges(folded))
    exclude = prepare_ranges(exclude)
    n = len(masked)

    # 第一路：少数民族/外族姓名（含 · 分隔符，不以汉字姓氏起头）
    dot_spans: List[Tuple[int, int]] = []
    for s, e, seg in _scan_dot_names(masked):
        if PLACEHOLDER in seg:
            continue
        if _overlaps_any(s, e, protected):
            continue
        if exclude is not None and _overlaps_any(s, e, exclude):
            continue
        # r016（r016 审计 P2）：®/™ 商标语境的含「·」串不是人名——
        # 农药/化肥复配名「福杉®氟环·多菌灵」的成分名段被 · 路 当
        # 少数民族名换成人名假名（同文件「多菌灵」双假值，语义崩坏）。
        # 商标符号与人名互斥：真名前不会有注册商标标记。
        # r452 审计 P1：窗口 6 过宽——「福杉®。当事人库尔班·买买提」
        # 里 ® 与真名隔了句读+「当事人」，整名被压成漏脱（™ 同案只出
        # 「古丽」碎片）。收紧为 2：只压商标符号**紧邻**（同 token 内）
        # 的「·」串；中间隔句读/普通汉字的是不同语境，不压。
        if "®" in masked[max(0, s - 2):s] or "™" in masked[max(0, s - 2):s]:
            continue
        hits.append(RuleHit("PERSON", s, e, seg, 0.58))
        dot_spans.append((s, e))
    dot_covered = set()
    for s, e in dot_spans:
        dot_covered.update(range(s, e))

    # r150：第三路——外国人名中文音译名（词典命中即识别，不依赖姓氏起头）。
    # 大陆/台湾/香港三地译名全覆盖，跨译名一致性由引擎层映射统一处理。
    foreign_covered = set()
    for s, e, seg in _scan_foreign_names(masked):
        if PLACEHOLDER in seg:
            continue
        if _overlaps_any(s, e, protected):
            continue
        if exclude is not None and _overlaps_any(s, e, exclude):
            continue
        # r150：右边界守卫——下 2 字成常用词则跳过（「丘吉尔文献」里
        # 「文献」是复合名词续接段，非人名右边界）。
        if e + 2 <= n and masked[e:e + 2] in _common_words_active():
            continue
        hits.append(RuleHit("PERSON", s, e, seg, 0.60))
        foreign_covered.update(range(s, e))

    # r150：第四路——外国地名中文音译名（词典命中即识别为 ORG）
    place_covered = set()
    for s, e, seg in _scan_foreign_places(masked):
        if PLACEHOLDER in seg:
            continue
        if _overlaps_any(s, e, protected):
            continue
        if exclude is not None and _overlaps_any(s, e, exclude):
            continue
        # r150：右边界守卫——下 2 字成常用词则跳过（「沙特进口」里
        # 「进口」是动词续接段，非地名右边界）。
        if e + 2 <= n and masked[e:e + 2] in _common_words_active():
            continue
        # r150：城市名后跟汉字且不成常用词——可能是更长机构名的一部分
        # （如「青岛富硕」）。仅限中国城市名（青岛/北京/上海等），
        # 国名（美國/英國/日本）不受此守卫限制。
        if seg in _CITY_NAME_PREFIXES and e < n and _is_cjk_char(masked[e]) \
                and (e + 2 > n or masked[e:e + 2] not in _common_words_active()):
            continue
        hits.append(RuleHit("ORG", s, e, seg, 0.55))
        place_covered.update(range(s, e))

    # r150：第五路——外国人名英文原文（词典命中即识别为 PERSON）
    en_person_covered = set()
    for s, e, seg in _scan_foreign_person_names_en(masked):
        if PLACEHOLDER in seg:
            continue
        if _overlaps_any(s, e, protected):
            continue
        if exclude is not None and _overlaps_any(s, e, exclude):
            continue
        hits.append(RuleHit("PERSON", s, e, seg, 0.60))
        en_person_covered.update(range(s, e))

    # r150：第六路——外国地名英文原文。r947 起**降分保留**：0.55→0.50，
    # 仅作「地址打断器」——blind3 英文地址（Room 502, ..., Hangzhou）无
    # 专属检测路，全靠城市名命中打断 GT 串防漏脱（移除实测 ADDRESS +3、
    # ORG +4 漏脱回归）。降分让位一切真候选；PERSON 路含地名词守卫
    # （engine _EN_PLACE_NAMES_LOWER）防误判人名。
    en_place_covered = set()
    for s, e, seg in _scan_foreign_place_names_en(masked):
        if PLACEHOLDER in seg:
            continue
        if _overlaps_any(s, e, protected):
            continue
        if exclude is not None and _overlaps_any(s, e, exclude):
            continue
        hits.append(RuleHit("ORG", s, e, seg, 0.50))
        en_place_covered.update(range(s, e))

    # 第二路：汉字姓氏起头的普通姓名
    i = 0
    while i < n:
        if i in dot_covered or i in foreign_covered or i in place_covered \
                or i in en_person_covered or i in en_place_covered:
            i += 1
            continue
        # 起跳预筛：首字符非姓氏、且非复姓前缀 -> 不可能是人名起点，直接跳过。
        # 所有合法中文人名（含复姓）都以姓氏起头，故该预筛不损召回。
        if masked[i] not in _SURNAME_FROZEN and masked[i:i + 2] not in _COMPOUND_FROZEN:
            i += 1
            continue
        # 跨界误切守卫：候选首字与前一个字恰构成常用词（如「支付功能」里的
        # 「付功」——付∈姓氏、功∈名字尾字），说明切分边界落在词内，
        # 该位置不是人名起点。与 COMMON_WORDS 的头 2 字守卫同思路，只是
        # 词界在候选左侧一个字。
        if i > 0 and masked[i - 1] + masked[i] in _common_words_active():
            i += 1
            continue
        matched = False
        # 由长到短尝试，优先取最长的合理解
        for length in range(min(4, n - i), 1, -1):
            seg = masked[i: i + length]
            if PLACEHOLDER in seg:
                continue
            m = RE_PERSON.match(masked, i, i + length)
            if not m or m.end() != i + length:
                continue
            name = _clean(m.group(0))
            if not _tail_gate(name) and name not in _DIGIT_TAIL_COMPOUND:
                continue
            if not is_plausible_person_name(name):
                continue
            # r150：外文译名让位——「丘吉尔」虽以中文姓氏「丘」起头，但
            # 属外文译名，由第三路扫描处理（带右边界守卫）。第二路跳过，
            # 避免「丘吉尔文献展览」被中文姓氏路误报。
            if name in _FOREIGN_PERSON_NAMES_FROZEN:
                continue
            # r671（r669 回归修复）：组合表词让位 blacklist——用户显式
            # 黑名单（「李四」作为脱敏词）意图最高，组合表召回不得挤掉它
            # （r107 e2e 实测：黑名单李四被 PERSON 组合召回挤掉致 CUSTOM 少计）。
            if name in blacklist:
                continue
            if _overlaps_any(i, i + length, protected):
                continue
            if exclude is not None and _overlaps_any(i, i + length, exclude):
                continue
            # 右跨界守卫：候选末字与紧随其后的字构成常用词（「李娜达成和解」里
            # 的「达成」、「货车沿建设路」里的「建设」），说明右边界切在词内——
            # 退一档取短（「李娜」）才是真边界。真名末字恰与下字成词的情况
            # （「王阳明知…」）罕见，且退档后仍脱敏（过脱敏方向安全）。
            if i + length < n and name[-1] + masked[i + length] in _common_words_active():
                continue
            # r307 / Z-0040：地址片段误切人名守卫。
            # 「…路五号」「忠孝東路五段100號」里的「路五」会被当成
            # 「路∈姓氏 + 五∈名字尾字」误切成人名。判据：候选右邻是地址
            # 尾字（含繁体「號/段」），且该尾字后紧跟数字——这是门牌号形态，
            # 真实人名后极少紧跟「路5」「号100」。繁体地址因 RE_ADDRESS
            # 不识别繁体字形、没有 ADDRESS 区间可排除，必须靠本守卫。
            if i + length < n:
                nxt = masked[i + length]
                if nxt in _ADDR_TAIL_EXTRA and i + length + 1 < n \
                        and masked[i + length + 1].isdigit():
                    continue
            hits.append(RuleHit("PERSON", i, i + length, name, 0.58))
            i += length
            matched = True
            break
        if not matched:
            i += 1
    # r005：角色锚定补召回（原告X/被告X/X诉Y），仅补主路漏检、不与已有命中重叠。
    # r015 折叠：曾试「锚定严格包含主路即替换」修 2 字截断——但锚定 3 字
    # relax 无尾字白名单，「询问人李强签字」会越界成「李强签」覆盖正确的
    # 主路 2 字（r307 守卫测试实测）。截断改由 GIVEN_TAIL 补尾字（朋/亭/邦）
    # 在主路根治，锚定路维持 r005 仅补漏检语义；右跨界守卫保留（词界处
    # 退档，见锚定循环内 r015 注）。
    # r540：原实现每个锚定命中都对**当前全量 hits** 重建 _PreparedRanges
    # （sorted+前缀 max），0.1MB 实测 7 万次构造占规则层 49s——主路 hits
    # 在本循环内不变，循环外构建一次；锚定命中的增量区间单独小列表线性查
    # （锚定命中通常几十个），语义与「每次重建当前快照」逐位等价。
    _anchor_base = prepare_ranges([(x.start, x.end) for x in hits])
    _anchor_extra: List[Tuple[int, int]] = []
    for h in _scan_role_anchored(folded, masked, exclude, protected):
        if _overlaps_any(h.start, h.end, _anchor_base):
            continue
        if any(not (h.end <= s or h.start >= e) for s, e in _anchor_extra):
            continue
        hits.append(h)
        _anchor_extra.append((h.start, h.end))
    return hits


def _book_title_ranges(folded: str) -> List[Tuple[int, int]]:
    """书名号《》内的区间 —— 法律/文件名称，不参与人名识别。

    r59 性能优化：改用 C 层 str.find 跳扫书名号，省去逐字符 Python 循环。
    绝大多数块不含《》，一次 find 即返回 -1 退出，开销为 O(出现次数) 而非 O(n)。
    与原逐字符实现输出完全一致（spans_diff 校验零漂移）。
    """
    out: List[Tuple[int, int]] = []
    n = len(folded)
    i = 0
    start = None
    while True:
        i = folded.find("《", i)
        if i < 0:
            break
        if start is None:
            start = i
        j = folded.find("》", i + 1)
        if j < 0:
            out.append((start, n))
            break
        out.append((start, j + 1))
        start = None
        i = j + 1
    return out


def _overlaps_any(s: int, e: int, ranges: Iterable[Tuple[int, int]]) -> bool:
    """[s,e) 是否与任一 [rs,re_) 相交（半开区间，相邻不算相交）。

    r330 吞吐优化：原实现每次线性遍历全部区间；_scan_persons 对每段文本要
    调数千次，累计占规则层约 38%。改为「按 start 排序 + 前缀最大 end +
    二分」：一次预处理 O(m log m)，每次查询 O(log m)。预处理成本由调用方
    通过 prepare_ranges 承担；未预处理时退回线性，保证旧调用点零行为变化。
    """
    if ranges is None:
        return False
    if isinstance(ranges, _PreparedRanges):
        return ranges.overlaps(s, e)
    return any(not (e <= rs or s >= re_) for rs, re_ in ranges)


class _PreparedRanges:
    """预处理的只读区间集：bisect 查询是否与 [s,e) 相交。"""

    __slots__ = ("_starts", "_max_ends")

    def __init__(self, ranges):
        items = sorted(((rs, re_) for rs, re_ in ranges if rs < re_),
                       key=lambda x: x[0])
        self._starts = [a for a, _ in items]
        # 前缀最大 end：对任意 idx，max(ends[0..idx]) 覆盖所有 start<=该值的区间
        running = -1
        self._max_ends = []
        for _, b in items:
            running = max(running, b)
            self._max_ends.append(running)

    def overlaps(self, s: int, e: int) -> bool:
        if not self._starts:
            return False
        # 找最后一个 start < e 的区间下标；其前缀最大 end > s 即相交
        i = bisect.bisect_left(self._starts, e) - 1
        return i >= 0 and self._max_ends[i] > s


def prepare_ranges(ranges):
    """把静态区间列表预处理成 O(log m) 查询结构；空返回 None 走原路径。"""
    items = list(ranges)
    return _PreparedRanges(items) if items else None


def _is_cjk_char(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or 0x3005 <= code <= 0x3007
        or ch == NAME_DOT
    )


def build_loose_pattern(name: str, loose: bool = True,
                        extra_skip: str = "") -> "re.Pattern[str]":
    """
    把一个已知实体原文转成「允许字符间插入空白/连字符」的正则。
    loose=True 时允许任意数量分隔符（用于还原时回查），
    否则只允许 0~1 个（用于识别，避免误连）。
    r530：extra_skip 追加分隔符字符类（如 r"[*·]?"），仅限
    _add_known_org_spans 的纯 CJK 键字面召回使用——调研结论
    （sensitive-word / sensitive_content_filter / jishi / cn_pii 四项目
    互证「容忍分隔符匹配」是成熟标配）：星号/中点分隔的键形态
    （「绿*藤*生*物」）当前漏召。点号不进跳词集（版本号/小数/日期
    「2023.5.1」「v1.2.3」误连面大）；含 ASCII 字母数字的键不扩展
    （域名/缩写「A.B」误连面大）。
    """
    parts = [re.escape(ch) for ch in name if not is_blank(ch)]
    if not parts:
        return re.compile(r"(?!)")
    sep = (GX if loose else G) + extra_skip
    return re.compile(sep.join(parts))


def is_blank(ch: str) -> bool:
    from .textnorm import is_blank as _ib

    return _ib(ch)


def _mask_stopwords(folded: str) -> str:
    """
    把停用词/职务词/字段标签替换成等长占位符。

    效果：人名匹配时天然不会跨越这些词，
    于是 "被询问人张伟" 只会命中 "张伟"，而不是整段。

    性能：原实现逐词 .replace（_STOP_ALL 约 250 词 -> 每篇文档约 6.5 万次
    字符比较），改为一次正则交替扫描，开销降到 O(n)。交替按最长优先排列，
    行为与「逐词、长词先替换」完全等价（见 _STOP_ALL_RE 注释）。
    """
    if not _STOP_ALL_RE.search(folded):
        return folded
    return _STOP_ALL_RE.sub(lambda m: PLACEHOLDER * len(m.group(0)), folded)


def _plausible_person(name: str) -> bool:
    """人名合理性过滤：姓氏 + 禁用字 + 停用词 + 地名尾字。"""
    if not (2 <= len(name) <= 8):
        return False
    if name in JUDICIAL_STOPWORDS:
        return False
    # 公文术语 / 机构名片段：命中即否决（挡掉 "中华人民共和国" -> "华人民"）
    if any(w in name for w in PERSON_BLOCK_WORDS):
        return False
    # 以行政区划/门牌尾字结尾的，判为地名而非人名（如"青龙镇""丰收村"）
    if name[-1] in ADDR_TAIL_CHARS:
        return False
    # 尾字必须是常见名字用字（挡掉"文本框内""行政处罚"这类误报）
    if name[-1] not in PERSON_TAIL_OK:
        return False
    if any(ch in PERSON_FORBIDDEN_CHARS for ch in name):
        return False
    if any(ch.isdigit() or ch in "()（）【】[]" for ch in name):
        return False
    if NAME_DOT in name:
        # 少数民族姓名：库尔班·买买提
        segs = [s for s in name.split(NAME_DOT) if s]
        return len(segs) >= 2 and all(len(s) >= 1 for s in segs)
    return name[0] in SURNAMES


__all__ = [
    "_ROLE_ANCHOR_RE",
    "_SU_ANCHOR_RE",
    "_ID_ANCHOR_RE",
    "_role_anchored_name_ok",
    "_scan_role_anchored",
    "_scan_persons",
    "_book_title_ranges",
    "_overlaps_any",
    "_PreparedRanges",
    "prepare_ranges",
    "_is_cjk_char",
    "build_loose_pattern",
    "is_blank",
    "_mask_stopwords",
    "_plausible_person",
]
