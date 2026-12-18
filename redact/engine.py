"""
识别仲裁 + 假名/遮罩生成 —— 工具的大脑。

流程：
    原文 -> FoldedText（空白折叠）
        -> 规则候选（含校验位过滤）
        -> NER 候选（可选）
        -> 仲裁去重（优先级 + 长度贪心）
        -> 查/建映射（跨文件一致）
        -> 按原有空白模式重建替换串（等长，版式不变）
"""

from __future__ import annotations

import weakref
import re
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date  # noqa: F401 — 测试 r398 猴补丁 engine.date
from typing import Dict, List, Optional, Sequence, Tuple

from .config import RedactConfig, placeholder_label
from .dictionary import (
    DEFAULT_WHITELIST,
    ORG_SUFFIXES,
    FOREIGN_PLACE_NAMES_EN,
    surname_hidden_name,
)
from .textnorm import (
    FoldedText,
    cn_digits_to_arabic,
    is_blank,
    reapply_thousands,
    rebuild_with_blank_pattern,
    rebuild_with_separator_pattern,
    strip_blanks,
    strip_separators,
)
from .rules import (is_plausible_person_name, RE_SECURITY_CODE_BARE, RE_SECURITY_CODE_BOND,
                    RE_SECURITY_CODE_SUFFIXED, _BOND_CONTEXT_WORDS,
                    _ENTITY_PREFIX_NOISE_RE, _ORG_ROOM_NOISE_RE)
from .rules_person import SURNAMES as _CN_SURNAMES
from .public_figures import is_public_figure, is_public_org
from . import material, wordlist
from .pseudonym import (  # noqa: F401
    _USCC_CHARSET,
    _CN_AMOUNT_NUMERALS,
    _USCC_WEIGHTS,
    _ID_WEIGHTS,
    _ID_CHECK,
    _CASE_FAKE_CHARS,
    _CASE_KEEP,
    _CASE_PROC_CHARS,
    _PSEUDO_PROVINCES,
    _PSEUDO_CITIES,
    _GEO_POOLS_EXT,
    _CASE_DIGIT_CHARS,
    _PRODUCT_POOLS,
    _PRODUCT_ANCHORS,
    _PRODUCT_MODIFIERS,
    _PRODUCT_CATEGORY_HINTS,
    _PRODUCT_TAIL_ANCHORS,
    _product_category_of,
    _geo_alias,
    _MONTH_DAYS,
    _days_in_month,
    _BIRTH_RE,
    _BIRTH_YM_RE,
    _DateParts,
    _DateYmParts,
    _parse_date_parts,
    _parse_date_ym_parts,
    _id_birth_canon,
    _birth_drift_ymd,
    _format_birth_from_canon,
    _format_birth_ym_from_canon,
    PseudonymGenerator,
    _ORG_TYPE_WORDS,
    _ORG_INDUSTRY_WORDS,
    _ORG_INDUSTRY_RE,
    _STRUCTURE_TOKENS,
    _STRUCTURE_RE,
    _mask_structure_plain,
    _mask_structure_geo,
)


# r239：NER 后端运行时推理异常的降级段数。此前异常只记日志后丢弃，
# 流程「看起来成功」但识别覆盖率已下降 —— 属静默质量退化（fail-open）。
# 与 formats/ocr.py 的 _DEGRADED_FRAMES 同构：只计数、绝不记录原文/假名/
# 异常详情，由 pipeline 汇入报告显式提示，用户方能察觉可能漏脱。
_NER_DEGRADED_SEGMENTS = 0


def ner_degraded_segments() -> int:
    """本次运行中发生 NER 后端推理异常的文本段数（r239）。

    >0 意味着这些段只由词典与规则兜底，NER 召回未生效，报告需显式提示。
    """
    return _NER_DEGRADED_SEGMENTS


def reset_ner_degraded() -> None:
    """清零 NER 降级计数（每次批处理开始时调用）。"""
    global _NER_DEGRADED_SEGMENTS
    _NER_DEGRADED_SEGMENTS = 0

# 机构后缀按长度降序预排序（第54轮性能优化）：_org 假名生成每次调用都
# sorted(ORG_SUFFIXES) 71 项（865 次/篇 ⇒ 865 次重复排序 + 逐后缀 endswith
# 链）。模块级排序一次，调用处零排序开销，长后缀优先匹配的语义不变。
# 进一步按尾字分桶：plain 以 s 结尾 ⇒ s[-1] == plain[-1]，桶内保持长度
# 降序（多字后缀先于同尾单字后缀），与全表遍历的最早长匹配完全等价。
_ORG_SUFFIXES_BY_LEN = tuple(sorted(ORG_SUFFIXES, key=len, reverse=True))
_ORG_SUFFIX_BY_TAIL: dict = {}
for _s in _ORG_SUFFIXES_BY_LEN:
    _ORG_SUFFIX_BY_TAIL.setdefault(_s[-1], []).append(_s)
_ORG_SUFFIX_BY_TAIL = {k: tuple(v) for k, v in _ORG_SUFFIX_BY_TAIL.items()}


# ---------------------------------------------------------------- r015 裸字号召回

# 字号召回的片段黑名单：LCS 片段若整体是行业词/机构后缀/区划名/超常用词，
# 正文里同词的普通叙述（「购买化肥两袋」「这家超市」「烟台市辖区」）会被
# 误脱——可读性损伤远大于漏脱收益（区划/行业词本身不是身份信息）。
# 字号本身（烟百/春意/政华/同爱/润创）不在表内，正常召回。
_ORG_FRAG_WORD_BLOCK = frozenset((
    # 行业词（机构名中的经营内容，正文普通叙述高频）
    "商贸", "工贸", "经贸", "贸易", "科技", "农业", "农村", "农资", "化肥",
    "肥料", "农药", "种子", "种业", "饲料", "兽药", "农机", "建材", "建筑",
    "装饰", "装修", "五金", "机电", "机械", "电子", "电器", "食品", "农产品",
    "产品", "果品", "水产", "畜牧", "养殖", "种植", "批发", "零售", "经营",
    "服务", "综合", "市场", "百货", "日用", "物流", "运输", "餐饮", "住宿",
    "娱乐", "文化", "传媒", "广告", "教育", "培训", "咨询", "中介", "房产",
    "物业", "保洁", "维修", "加工", "制造", "生产", "工程", "环保", "化工",
    "石油", "塑料", "木材", "钢材", "生物", "医疗", "美容", "金融", "保险",
    "担保", "租赁", "劳务", "家政", "开发", "建设", "发展", "投资", "合作",
    "专业", "成员", "农民", "有限", "网点", "门店", "分店", "商场",
    # r457 审计轮补（r021 政府采购合同语料实测）：「办公设备」类通用
    # 词组恰为 chunk 尾 2-gram 时，正文孤立的「设备」「采购」被误召
    # （文件名「功能室设备采购项目合同」→「功能室某某采购项目合同」）。
    # 均为高频公文词，无字号语义。
    "办公", "设备", "采购", "教学", "功能", "项目", "合同", "用品",
    "耗材", "仪器", "印刷", "文体", "家具", "纸张", "打印", "复印",
    # r022 审计 P2：「价格认证中心」建键后裸字号 chunk 提取出「价格认」，
    # 2-gram 召回把正文「进行价格认定」的前 3 字误替成假名（产物
    # 「进行某某某定」）。价格/认定/认证是公文高频业务词、无字号语义。
    "价格", "认定", "认证", "评估", "鉴定", "检测", "检验",
    # LCS 扩展伪片段（chunk 无机构后缀可剥时整段当字号，3 字片段
    # 「价格认/格认证」不在 2-gram 挡词表内，须显式列出）
    "价格认", "格认证", "格认定", "证中心", "证协助",
    # 泛称/超常用词（单键场景唯一性守卫放行后的兜底）
    "中国", "国家", "中央", "人民", "公用", "民营", "私营", "国有",
    # r947（blind3 误伤治理）：通用叙述词混入 chunk 的裸片段误召——
    # 「联系电话」「材料」「清单」等作为映射键子串被 2-gram LCS 召回
    # 成 ORG（blind3 误伤 74 条主因）。均为高频业务词、无字号语义。
    "电话", "联系", "联系电话", "材料", "清单", "序号", "争议", "建议",
    "客户", "退款", "账户", "提交", "供应", "精密", "卫生", "劳动",
    "上周", "诉讼", "最高", "管理", "诉讼费退",
))
# 区划名（2 字简称形态；全称由 chunk 提取时的区划前缀剥离处理）：
# 正文独立出现的行政区划属公开信息，不随字号传播（与产品「裸区划不脱」口径一致）。
_ORG_FRAG_REGION_BLOCK = frozenset((
    # 直辖市/省级行政区
    "北京", "天津", "上海", "重庆", "河北", "山西", "辽宁", "吉林", "黑龙江",
    "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南",
    "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃", "青海", "广西",
    "西藏", "宁夏", "新疆", "内蒙古", "香港", "澳门", "台湾",
    # 全国主要城市
    "广州", "深圳", "南京", "苏州", "杭州", "成都", "武汉", "西安", "郑州",
    "长沙", "沈阳", "大连", "长春", "昆明", "贵阳", "南宁", "海口", "太原",
    "石家庄", "合肥", "福州", "南昌", "兰州", "乌鲁木齐", "银川", "西宁",
    "拉萨", "青岛", "济南", "烟台", "威海", "潍坊", "淄博", "临沂", "济宁",
    "泰安", "日照", "德州", "聊城", "滨州", "菏泽", "枣庄", "东营", "莱芜",
    # 烟台县市/区划（案卷语料所在地）
    "蓬莱", "登州", "龙口", "莱阳", "莱州", "招远", "栖霞", "海阳", "长岛",
    "芝罘", "福山", "牟平", "莱山",
))
_ORG_FRAG_BLOCK = (_ORG_FRAG_WORD_BLOCK | _ORG_FRAG_REGION_BLOCK
                   | frozenset(ORG_SUFFIXES))

# 键卫生：机构名不含虚词/叙述动词——含即视为「整句被误切进键」的脏键
# （「负责人隋忠刚陈述涉案农药产品为烟台烟百商贸有限公司」类），其片段
# 多为 prose，会在正文大量误召（陈述/移送/线索…），不参与字号召回。
# 全称召回（_add_known_org_spans）不受影响。
_ORG_KEY_BAD_RE = re.compile(
    r"[的了是在该其已未并与及或等被把从对向于之以则即将这那有个]"
    r"|移送|线索|发现|现场|经营|销售|提取|函称|提供|派驻|涉嫌|涉案|责令"
    r"|处罚|许可|登记|申请|办理|开展|实施|组织|指导|监督|检查|调查|询问"
    r"|勘验|扣押|查封|没收|罚款|送达|告知|陈述|申辩|审核|批准|主要|相关"
    r"|有关|负责|工作|情况|问题|当事人|单位"
)

# 区划前缀扫描：从键首连续剥「1~5 字 + 区划后缀」段（烟台市/蓬莱区/小门家镇/
# 村里集镇/钟楼南路…）。不含 路/街/巷（地址型机构名一并剥到叶子）。
_ORG_REGION_SCAN_RE = re.compile(
    r"省|自治区|市|盟|区|县|旗|镇|乡|苏木|街道|办事处|村|社区|屯|寨|路|街|巷"
)


def _org_fragment_chunk(key: str) -> Optional[Tuple[str, int]]:
    """从 ORG 键提取字号 chunk（区划前缀与机构后缀之间的部分）。

    返回 (chunk, chunk 在键中的起点)；无字号（纯区划+后缀，如
    「烟台市蓬莱区农业农村局」）或脏键返回 None——这类键没有可独立
    传播的字号，其子串召回只会带来 prose 误召。

    r015：裸字号召回（r012 P1 遗留）——「烟台烟百商贸有限公司」全称
    已脱而对话中的裸字号「烟百」残留；chunk 提取后按 2-gram+LCS 在
    正文字面补召，假名取值按键内偏移对齐（r198 等长保证）。
    """
    core = key
    for suf in _ORG_SUFFIXES_BY_LEN:
        if core.endswith(suf) and len(core) > len(suf):
            core = core[:-len(suf)]
            break
    if _ORG_KEY_BAD_RE.search(core):
        return None
    # r016：括号不成对的键不产 chunk——「笔录(友谊百货」类污染键（文件名
    # 括注被 ORG 卷入所建）的 chunk 2-gram 会扩散（实测「调查笔录」被召回
    # 成「调查汉江」）。源头由 rules.py 的 ORG 括号成对守卫拦截新键；此处
    # 拦已污染旧表的扩散。
    if core.count("(") != core.count(")") or core.count("（") != core.count("）"):
        return None
    # 连续剥「1~5 字 + 区划后缀」段：从 i 起找第一个段长合法的区划后缀
    # （最左匹配可能是镇名首字，如「村里集镇」的「村」，须跳过零长度段）。
    # 区划段可 consumes 整个 core（纯区划键）→ chunk 为空 → 上限挡下。
    i, n = 0, len(core)
    while i < n:
        seg = None
        for m in _ORG_REGION_SCAN_RE.finditer(core, i):
            if m.start() - i > 5:
                break
            if m.start() - i >= 1:
                seg = m
                break
        if seg is None:
            break
        i = seg.end()
    chunk = core[i:]
    if not (2 <= len(chunk) <= 10):
        return None
    # ≥2 汉字守卫：chunk 须含至少两个汉字——门牌号段（「262号」）、纯
    # 字母字号（「3M」）不具字号语义，召回只会误伤同形门牌/型号。
    if sum(1 for ch in chunk if "一" <= ch <= "鿿") < 2:
        return None
    return chunk, i


# ---------------------------------------------------------------- 数据结构

# r732（大功能·网络资料2 英文小说人名）：raw 文本英文称谓+人名模式。
# 折叠文本删除拉丁空格（词界丢失，r731 折叠通道实验失败回退）；raw 保留
# 真实空格——「Colonel Dent」「Mr. Edward」「COLONEL DENT」词界可靠。
# 称谓双形态枚举（Title 大小写 + 全大写）；ST/SAINT 剔除（St Louis 类
# 城市名风险）；称谓链/称谓词入块名单（Major General、MISSISSIPPI 类）。
_EN_TITLE_NAME_BLOCK = frozenset({
    "GENERAL", "ADMIRAL", "COLONEL", "MAJOR", "CAPTAIN", "SERGEANT",
    "LIEUTENANT", "BISHOP", "PROFESSOR", "REVEREND", "MISTER", "MISSES",
    "PRESIDENT", "GOVERNOR", "JUDGE", "CHANCELLOR", "MINISTER", "POPE",
    "KING", "QUEEN", "PRINCE", "PRINCESS", "EMPEROR", "SULTAN", "CZAR",
    "TSAR", "SENATOR", "AMBASSADOR", "DEACON",
    "PASTOR", "CLERGY", "PILGRIM", "NOBLE", "LORD", "LADY", "SIR",
    "SPEAKER", "CHAIRMAN", "MODERATOR", "PRESIDING",
})
_EN_TITLE_NAME_RE_RAW = re.compile(
    r"(?<![A-Za-z.])"
    r"(?:MRS|MISS|MS|DR|COLONEL|MAJOR|CAPTAIN|SIR|LORD|LADY"
    r"|PROFESSOR|MADAM|SERGEANT|LIEUTENANT|BISHOP|REVEREND|MR|SR"
    r"|Mrs|Miss|Dr|Colonel|Major|Captain|Sir|Lord|Lady|Professor"
    # r953：Ms 缺失——原表只有全大写 MS 与 Mrs/Miss，Ms. Du/Qiu/Gao
    # 类「Ms+短姓」全漏（blind3 实测零检出根因）。
    r"|Madam|Sergeant|Lieutenant|Bishop|Reverend|Mr|Ms|Sr"
    # r945（J-0332 借鉴项 3，源：Veil _EN_NAME_CUE）：角色/关系 cue——
    # 金融（Borrower/Applicant/Account holder/Cardholder）、医疗
    # （Patient/Pt/Guardian/Physician/Nurse）、法律（Plaintiff/
    # Defendant/Petitioner/Respondent/Claimant/Witness/Counsel/
    # Attorney）、通用（Client/Customer/Contact/Employee/Candidate/
    # Manager/Author/Reviewer/Owner）。cue 后允许冒号或空格。
    r"|Client|Customer|Borrower|Applicant|Patient|Pt|Guardian|Witness"
    r"|Counsel|Attorney|Employee|Candidate|Manager|Contact|Author"
    r"|Reviewer|Owner|Plaintiff|Defendant|Petitioner|Respondent"
    r"|Claimant|Nurse|Physician)"
    r"[:.．]?\s*"
    # r953：name 组 {2,20}→{1,20}——Ms. Du/Ms. Gao 类短姓（2 字符）被
    # {2,20}（小写计数）拒之门外，blind3 泄漏实证。
    r"(?P<name>[A-Z][a-z]{1,20}|[A-Z]{3,20})(?![A-Za-z])"
    # r733：bare 二人名（r786 折叠通道漏「saidKevin」类无称谓真名）——raw 空格
    # 切词可靠；守卫：不跟第三个大写词（New York City/Harvard University
    # 类多词专名防误召）、两词均 Title 大小写。r953：{2,20}→{1,20}——
    # Wu Hao/Li Na 类拼音短姓（W/L+1 小写）同形态。首词称谓/高频动词
    # 负断言——「Ask Ms. Gu」类 bname 消费位置后 cue 路无法接管（finditer
    # 不重叠），正则层排除让引擎前进到称谓处由 name 分支命中。
    r"|(?<![A-Za-z.])(?!(?:Mr|Mrs|Ms|Miss|Dr|Sr|Prof|Professor|"
    r"Ask|Call|Send|Sent|See|Tell|Meet|Give|Take|Get|Put|Let|Made|Make|"
    r"Find|Want|Need|Know|Think|Say|Said|Confirm|Forward|Ping|Email)\b)"
    r"(?P<bname>[A-Z][a-z]{1,20}\s+[A-Z][a-z]{1,20})"
    r"(?![A-Za-z])(?!\s+[A-Z][a-z])"
)

# r945：英文常用名表（源：Veil _EN_FIRST 200 名，剔除 Wei/Ming 类拼音歧义名
# 与 Tomas 类带变音符名）。裸单名形态（Kevin/Vivian/Lily 后跟小写词或标点，
# bare 双词与称谓路均不接）与中英混合（Tony 王/Kevin 张）的解药。
_EN_FIRST = (
    "James John Robert Michael William David Richard Joseph Thomas Charles Christopher Daniel Matthew Anthony Mark "
    "Donald Steven Paul Andrew Joshua Kenneth Kevin Brian George Timothy Ronald Edward Jason Jeffrey Ryan Jacob Gary "
    "Nicholas Eric Jonathan Stephen Larry Justin Scott Brandon Benjamin Samuel Gregory Alexander Frank Patrick Raymond "
    "Jack Dennis Jerry Tyler Aaron Jose Adam Nathan Henry Douglas Zachary Peter Kyle Ethan Walter Noah Jeremy Christian "
    "Keith Roger Terry Gerald Harold Sean Austin Carl Arthur Lawrence Dylan Jesse Jordan Bryan Billy Joe Bruce Gabriel "
    "Logan Albert Willie Alan Juan Wayne Elijah Randy Roy Vincent Ralph Eugene Russell Bobby Mason Philip Louis Marcus "
    "Owen Theodore Carlos Luis Miguel Raj Arjun Rahul Omar Ali Ahmed Ivan Dmitri Lars Hans "
    "Mary Patricia Jennifer Linda Elizabeth Barbara Susan Jessica Sarah Karen Lisa Nancy Betty Margaret Sandra Ashley "
    "Kimberly Emily Donna Michelle Carol Amanda Dorothy Melissa Deborah Stephanie Rebecca Sharon Laura Cynthia Kathleen "
    "Amy Angela Shirley Anna Brenda Pamela Emma Nicole Helen Samantha Katherine Christine Debra Rachel Carolyn Janet "
    "Catherine Maria Heather Diane Ruth Julie Olivia Joyce Virginia Victoria Kelly Lauren Christina Joan Evelyn Judith "
    "Megan Andrea Cheryl Hannah Jacqueline Martha Gloria Teresa Ann Sara Madison Frances Kathryn Janice Jean Abigail "
    "Alice Judy Sophia Grace Denise Amber Doris Marilyn Danielle Beverly Isabella Theresa Diana Natalie Brittany "
    "Charlotte Marie Kayla Alexis Lori Eleanor Nina Priya Elena Sofia Chloe Zoe Maya"
    # r945：Veil 200 名表未收录、blind3 泄漏样例实证的高频名（Vivian/Lily/
    # Tony）——名表须按泄漏样例持续补名（Veil 表同样不完整）。
    " Tony Vivian Lily"
    # r953（J953 大功能轮，blind3 泄漏 216 条 PERSON 形态统计驱动）：
    # ①高频英文短名（Leo/Jess/Kev/Rui/Hana/Weiming/Sam/Cathy/Lucy/Tina/
    #   Fang/Mike——blind3 finance 域裸单名主泄漏形态）；
    # ②拼音音节名（Xiao/Lin/Na/Tao/Haitao/Zhao/Lei/Yu/Jie/Mei——Wu Tao/
    #   Li Na/Liu Haitao/Zhao Lei/Fang Lin 类拼音双词的 first 侧；r945 曾
    #   剔除 Wei/Ming 类拼音歧义名，但 blind3 实证大写拼音音节在英文语境
    #   首现即人名，误伤面由 stop 表+尾断言兜底）。
    " Leo Jess Kev Rui Hana Weiming Sam Cathy Lucy Tina Fang Mike"
    " Xiao Lin Na Tao Haitao Zhao Lei Yu Jie Mei"
    # r953 第 2 批（hr/legal/software 域泄漏实证）：Rita/Eva/Echo/Wendy/
    # Lucas/Dalton/Sunny/Jay/Kelvin/Yuki/Lina/Fiona/Jo/Ada/Ben/Vivi/Dave/
    # Amy/Dana/Isabel/Ravi/Tom + 拼音名 Ming/Yan/Ping/Bin/Wei/Yuting/
    # Tianyi/Wenbo/Jiaqi/Jiaming/Jiawei/Dawei/Xiaoming/Xiaoling/
    # Xiaochen/Qiaoyu/Mingzhe（拼音音节在英文语境首现即人名，同上口径）。
    " Rita Eva Echo Wendy Lucas Dalton Sunny Jay Kelvin Yuki Lina Fiona"
    " Jo Ada Ben Vivi Dave Amy Dana Isabel Ravi Tom"
    " Ming Yan Ping Bin Wei Yuting Tianyi Wenbo Jiaqi Jiaming Jiawei"
    " Dawei Xiaoming Xiaoling Xiaochen Qiaoyu Mingzhe"
    # r953 第 3 批：拼音姓作名（Sun/Lao/Luo——Sun laoshi/Lao Liu/Luo ayi
    # 类；大写 Sun 与 Sunday 缩写歧义由 stop 表 Sunday 不在场+尾断言兜底）
    " Sun Lao Luo"
)
# 长名优先：防短名前缀截断（Christine vs Chris 类；本表无此歧义名，
# 排序防御与 POSITION_WORDS r943 同口径）。
_EN_FIRST_RE = "|".join(sorted(set(_EN_FIRST.split()), key=len, reverse=True))
# 名表裸命中：first（必选）+ 可选中名缩写 + 可选尾词（英文姓或单个中文姓）。
# 尾断言 (?![A-Za-z]) 防子串（Kevin 不吃 Kevinson）；尾词为中文姓时后界
# 排除称谓字（「王总/李经理」的称谓尾不吞）——不能用 (?![一-龥])，
# 「Tony 王要求」的动词尾会被误排（r945 实测）。
_RE_EN_FIRST_RAW = re.compile(
    r"(?<![A-Za-z.])(?P<first>" + _EN_FIRST_RE + r")"
    r"(?:\s+(?P<mid>[A-Z]\.))?"
    r"(?:\s+(?P<last>[A-Z][a-z]{1,20}|[一-龥](?![总经师姐哥妹律师医生教授老师])))?"
    r"(?![A-Za-z])"
)


@dataclass
class Span:
    """折叠文本上的一个待脱敏区间。"""

    f_start: int
    f_end: int
    type: str
    text: str          # 折叠后的原文（含 SEP）
    replacement: str   # 与 text 等长的替换串
    source: str = ""
    score: float = 0.0
    category: str = ""  # r488：PRODUCT 品类（类别保真假名用），其余恒空串

    @property
    def plain(self) -> str:
        """去空白后的原文。"""
        return re.sub(r"[\x00\s]", "", self.text)


@dataclass
class Candidate:
    type: str
    start: int
    end: int
    score: float
    source: str
    category: str = ""   # r488：PRODUCT 品类（类别保真假名用），其余恒空串


def _drop_contained_fragments(cands: Sequence[Candidate]) -> List[Candidate]:
    """丢弃被同类型更长候选**包含**的碎片候选（r412 / r002 审计 #2）。

    NER 分词把 3 字人名切成「姓」+「2 字名」时，2 字碎片按分数（0.80）
    优先于规则全名（0.58）胜出，真姓残留。包含关系下碎片没有独立信息量，
    一律让位给包含它的长候选——与分数、来源无关。

    r540：原实现每候选遍历全体 O(n²)（0.2MB 合成语料 211s 实测，王玉勇
    重型卷主路大头）。语义等价优化：类型分组 + (start 升序, end 降序)
    排序 + 维护 (max_end, max_start) 单遍扫描——被包含判定收缩为
    「同 start 短者删 / 跨 start end<=max_end 删」，等跨（区间完全相同）
    不删语义保持。3000 轮随机对拍与原版逐位一致（工程工具链
    _verify_r540_arbitrate.py 同源口径）。
    """
    if len(cands) < 2:
        return list(cands)
    by_type: dict = {}
    for idx, c in enumerate(cands):
        by_type.setdefault(c.type, []).append((c.start, c.end, idx))
    drop: set = set()
    for items in by_type.values():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x[0], -x[1]))
        max_end = -1
        max_start = -1
        for start, end, idx in items:
            if start == max_start:
                # 同 start：end 降序，短者被最长者严格包含；等跨不删
                if end < max_end:
                    drop.add(idx)
            else:
                # start 更大：max_end 来自 start 更小者，end<=max_end
                # 即严格包含（等跨只可能出现在同 start 组内）
                if end <= max_end:
                    drop.add(idx)
                if end > max_end:
                    max_end = end
                    max_start = start
    return [c for i, c in enumerate(cands) if i not in drop]


def _drop_contained_cross_type(cands: Sequence[Candidate]) -> List[Candidate]:
    """丢弃被**任意类型**更长候选严格包含的候选（J950 审计）。

    背景：折叠胶连「sheettoic-secretariat@…」使 EMAIL 候选超长（吞并前后
    词），其区间包含 IP_ADDR 命中——按分数仲裁 IP(0.9) 胜出、EMAIL(0.85)
    整条丢弃 → GT 邮箱「ic-」前缀泄漏（blind3 EMAIL 1 条实测）。包含关系
    下包含者覆盖面大，保它不会漏（under-mask 原则）；被包含者只是长候选
    的子段，无独立信息量。等跨（同 span 跨类型竞争）不删——「不同分高分
    优先」的既有仲裁语义由测试守卫，保持不变。与同类型版
    _drop_contained_fragments（r412）同思路、跨类型推广。
    """
    if len(cands) < 2:
        return list(cands)
    items = sorted(((c.start, c.end, i) for i, c in enumerate(cands)),
                   key=lambda x: (x[0], -x[1]))
    drop: set = set()
    max_end = -1
    max_start = -1
    for start, end, idx in items:
        if start == max_start:
            continue  # 同起点（等跨/头部对齐）：交回原分数仲裁
        if end < max_end:
            # 严格内含（起点在长者之内、终点在长者终点之前）——r488 实测
            # 尾部对齐（end 相等，如 LICENSE_NO 与 CASE_NO 同实体类型竞争）
            # 不算包含，须交回分数仲裁（0.9 胜 0.8），否则证号类型判错
            drop.add(idx)
            continue
        max_end, max_start = end, start
    return [c for i, c in enumerate(cands) if i not in drop]


def _drop_person_in_org(cands: Sequence[Candidate]) -> List[Candidate]:
    """丢弃被 ORG 区间**严格包含**的 PERSON/OFFICER_NAME 候选（r435/r009）。

    NER 把机构名内部的行业尾（「个旧市大屯海聪车行」的「车行」）当人名
    （0.80）时按分数胜出、机构全名被丢 → 特征段「大屯海聪」泄漏、行业尾
    被假名化成「蒋永」。人名是机构名的组成部分时无独立信息量，让位给
    ORG。等跨（同 span 的 ORG/PERSON 竞争）不在此列——「不同分高分优先」
    的仲裁语义由既有测试守卫，保持不变。
    """
    if len(cands) < 2:
        return list(cands)
    orgs = [(c.start, c.end) for c in cands if c.type == "ORG"]
    if not orgs:
        return list(cands)
    kept: List[Candidate] = []
    for c in cands:
        if c.type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME"):
            if any(s <= c.start and c.end <= e and (s, e) != (c.start, c.end)
                   for s, e in orgs):
                continue
        kept.append(c)
    return kept


def merge_same_type_intersections(cands: Sequence[Candidate],
                                  text_len: int = 0) -> List[Candidate]:
    """把**同类型**相交或相邻的候选并集合并（r293 / Z-0026）。

    对齐 Presidio 的 _merge_same_entity_type_intersections 与 scrubadub 的
    _merge_filths。当前 arbitrate 对同类型部分重叠也是二选一，会留下另一半
    明文（姓名被断成两段、同一地址被两次部分匹配）。本函数先把它们合成一条：
    start 取最小、end 取最大、score 取最高。

    三条硬约束（来自竞品源码注释，缺一就会留明文）：
      1. 桶内**必须**按 (start, end) 排序后再单次扫描；
      2. **相邻**（前段 end == 后段 start）也合并——正则常在空白/标点处断开；
      3. **不得跨越其它类型的实体**：若两段同类型候选之间存在一个别的类型的
         候选，跨越合并会把那个中间实体吞进同一区间。Presidio 源码原话：
         "Out of order, two results could be merged around a result that lies
         between them, and the text after that result would be left in clear."

    合并后调用方仍需做长度守恒断言（合并区间字符数 == 各子段覆盖字符数），
    以防折叠文本映射偏差产生破碎 span。
    """
    if len(cands) < 2:
        return list(cands)

    # 全局排序一次，用于判断两段之间是否有"别的类型"的实体挡路
    by_start = sorted(cands, key=lambda c: (c.start, c.end))

    # 按类型分桶；桶内按 (start, end) 排序（硬约束 1）
    buckets: dict = {}
    for c in cands:
        buckets.setdefault(c.type, []).append(c)
    for group in buckets.values():
        group.sort(key=lambda c: (c.start, c.end))

    merged: List[Candidate] = []
    for group in buckets.values():
        current = group[0]
        for nxt in group[1:]:
            gap_ok = nxt.start <= current.end      # 相交或相邻（硬约束 2）
            # 硬约束 3：中间不得夹着别的类型实体
            blocked = False
            if gap_ok and nxt.start > current.start:
                for other in by_start:
                    if other.type == current.type:
                        continue
                    if other.start >= current.end and other.end <= nxt.start:
                        blocked = True
                        break
            if gap_ok and not blocked:
                new_start = min(current.start, nxt.start)
                new_end = max(current.end, nxt.end)
                current = Candidate(current.type, new_start, new_end,
                                    max(current.score, nxt.score),
                                    current.source)
            else:
                merged.append(current)
                current = nxt
        merged.append(current)

    merged.sort(key=lambda c: (c.start, c.end))
    return merged


# ---------------------------------------------------------------- 假名生成

# 案号/文书编号假名的占位字（天干地支）：逐字等长替换机关代字与类别词。
def _reclassify_structured(text: str) -> Optional[str]:
    """NER 命中整体通过结构化校验时，返回应重分类到的强类型；否则返回 None。"""
    from . import rules

    plain = strip_separators(text)
    if not plain:
        return None
    # r113：中文数字（一三八…）归一为 ASCII 再做结构校验
    plain = cn_digits_to_arabic(plain)
    # 身份证：18 位（17 数字 + 校验位），GB11643 全格式 + 校验位
    if len(plain) == 18 and re.fullmatch(r"[\dXx]{18}", plain) \
            and rules.is_valid_id_card(plain):
        return "ID_CARD"
    # 统一社会信用代码：18 位，GB32100 校验
    if len(plain) == 18 and rules.is_valid_uscc(plain):
        return "USCC"
    # 银行卡：13~23 位纯数字，Luhn 校验
    if re.fullmatch(r"\d{13,23}", plain) and rules.luhn_ok(plain):
        return "BANK_CARD"
    return None


# r786 审计 P0：英文人名兜底正则——中文 NER（jieba/tagger）不识别英文人名
# （「Kevin Pead」标题残留）。FoldedText 折叠时剥离空格（「Kevin Pead」→
# 「KevinPead」），故正则按无空格连续 Title Case 词序列匹配（2-3 段），
# 停用词表排除常见普通词，与 NER 候选同口径过滤。
_RE_EN_PERSON = re.compile(r"(?<![a-zA-Z])[A-Z][a-z]+(?:[A-Z][a-z]+){1,2}(?![a-zA-Z])")
_EN_PERSON_STOP = frozenset({
    "The", "A", "An", "And", "Of", "For", "In", "On", "At", "To", "With",
    "From", "By", "As", "Or", "Not", "But", "If", "It", "This", "That",
    "These", "Those", "Report", "Reports", "Chinese", "English", "China",
    "Beijing", "Shanghai", "News", "Daily", "Weekly", "Times", "Post",
    "Government", "Ministry", "Court", "Police", "University", "School",
    "Company", "Group", "Association", "Committee", "Council", "Office",
    "Service", "Services", "Department", "Ministry", "Administration",
    "Analysis", "Analysis", "Opinion", "Editorial", "Interview", "Article",
    "Press", "Media", "State", "National", "International", "Global",
    "Annual", "Quarterly", "Monthly", "New", "Year", "First", "Second",
    "Third", "Last", "Next", "Major", "Key", "Top", "High", "Low", "New",
    # r733：动词/系词词首扩充——整句误当人名的第二「词」常是这些
    "Is", "Was", "Has", "Have", "Had", "Are", "Be", "Been", "Being",
    "Can", "Will", "Would", "Should", "Could", "May", "Might", "Must",
    "Do", "Does", "Did", "Done", "Go", "Gone", "See", "Seen", "Say",
    "Said", "Know", "Knew", "Think", "Thought", "Get", "Got", "Make",
    "Made", "Take", "Took", "Come", "Came", "Find", "Found", "Want",
    "Wanted", "Need", "Needed", "Use", "Used", "Tell", "Told", "Feel",
    "Felt", "Try", "Tried", "Ask", "Asked", "Show", "Shown", "Shows",
    "Leave", "Left", "Keep", "Kept", "Let", "Put", "Set", "Run", "Ran",
    "Add", "Added", "Turn", "Turned", "Start", "Started", "Stop",
    "Stopped", "Work", "Worked", "Play", "Played", "Live", "Lived",
    "Believe", "Believed", "Happen", "Happened", "Bring", "Brought",
    "Hold", "Held", "Catch", "Caught", "Carry", "Carried", "Meet",
    "Met", "Pay", "Paid", "Send", "Sent", "Sit", "Sat", "Speak",
    "Spoken", "Stand", "Stood", "Understand", "Understood", "Watch",
    "Watched", "Follow", "Followed", "Save", "Saved", "Remember",
    "Remembered", "Change", "Changed",
    # r953：bare 双词放宽到 2 字符词后的新增守卫——St Louis 类地名缩写
    # 与 2 字符虚词对（He Is/My Way 类）。
    "St", "He", "We", "Me", "Us", "So", "No", "My", "Up", "Out", "Off",
    "All", "Any", "Own", "Far", "Way", "Now", "Two", "One", "Six", "Ten",
    "Id", "Ok", "Ah", "Oh", "Hi", "Yo", "Ha", "Aw", "Eh", "Hm",
    # r733：报刊/机构尾词——Wall Street Journal 类多词专名第二词误召
    "Street", "Journal", "Wall", "Square", "Avenue", "Road", "Park",
    "Center", "Centre", "Plaza", "Market", "Plaza", "Garden", "Tower",
    "House", "Press", "Herald", "Gazette", "Courier", "Chronicle",
    "Tribune", "Globe", "Outlook", "Observer", "Guardian", "Post",
    "Times", "Sun", "Star", "Record", "News", "Daily", "Today",
})
# r733：停用表小写镜像——原查询 w.lower() not in _EN_PERSON_STOP_LOWER 大小写
# 不匹配（条目 Title 大小写、查询小写）致停用表整体失效（New York/It is
# 类从未被挡）。查询统一走本镜像。
_EN_PERSON_STOP_LOWER = frozenset(w.lower() for w in _EN_PERSON_STOP)

# r953：bare 双词前导词豁免——称谓/角色词后跟双词人名（Agent Lily Chen）
# 时，前导 Title 守卫（防 Greater London Authority 类链尾）会误杀真名。
# 仅收称谓/角色词（大小写不敏感），普通词不豁免。
_EN_ROLE_PRECEDERS_LOWER = frozenset(w.lower() for w in (
    "Mr Mrs Ms Miss Dr Prof Sir Lady Lord Madam Agent Manager Supervisor "
    "Director Officer Consultant Attorney Counsel Solicitor Barrister "
    "Partner Principal Associate Intern Trainee Client Customer Patient "
    "Employee Candidate Contact Author Reviewer Owner Witness Plaintiff "
    "Defendant Petitioner Respondent Claimant Nurse Physician Surgeon "
    "Attending Registrar UBO RM MD CEO CTO CFO COO VP Chairman President "
    "Secretary Treasurer Auditor Examiner Assessor Adjudicator Mediator "
    "Arbitrator Investigator Examiner Clerk Cashier Teller Underwriter "
    "Broker Dealer Trader Analyst Economist Actuary Adjuster Appraiser "
    "Notary Commissioner Inspector Marshal Sheriff Deputy Sergeant "
    "Lieutenant Captain Colonel Major General Admiral Commander Pilot "
    "Conductor Chef Barista Waiter receptionist Host Attendant Guide "
    "Coach Instructor Professor Lecturer Tutor Teacher Principal "
    "Counselor Therapist Pharmacist Dentist Veterinarian Therapist "
    "Assistant Deputy Chief Head Lead Senior Junior Executive"
).split())

# r947：英文地名小写镜像（源 dictionary.FOREIGN_PLACE_NAMES_EN）——
# Title 序列含地名即非人名（r786 守卫）。
_EN_PLACE_NAMES_LOWER = frozenset(
    w.lower() for w in FOREIGN_PLACE_NAMES_EN
)


# 强结构类型：格式固定、内容确定，里面不可能藏人名。
# NER 分层扫描时这些区间可整段跳过（省掉昂贵的分词算力）。
_STRONG_STRUCTURED_TYPES = frozenset({
    "ID_CARD", "USCC", "PHONE", "EMAIL", "BANK_CARD", "ACCOUNT",
    "PLATE", "CASE_NO", "PASSPORT", "OFFICER_ID", "URL", "IP_ADDR", "DOC_NO",
})

# r113：数字类实体——命中串可能用中文数字（一三八〇〇…）书写，
# 统一在入口归一为 ASCII，使位数校验/假名生成/映射 key 与 ASCII 写法
# 完全一致（同一手机号的「一三八〇〇…」与「13800…」归同一条映射）。
_NUMERIC_TYPES = frozenset({
    "PHONE", "BANK_CARD", "ACCOUNT", "OFFICER_ID", "ID_CARD", "USCC",
})

# r008：写回时保留内部连字符分隔符的类型——电话/案号常带「-」书写
# （「0535-5608128」「23-1号」），伪值需按分隔符骨架重建（见
# rebuild_with_separator_pattern）。映射键仍是归一形态。
# r488：证号三类入分隔符保留族——「PD2023-1234」「2024-370612-001」
# 的连字符与「（2023）第001号」的括号结构是证号形态的一部分，按原文
# 骨架重建（否则 plain 剥分隔符后假名长度差 1，重建出 ＊ 补尾）。
_SEPARATOR_KEPT_TYPES = frozenset(
    {"PHONE", "CASE_NO", "REG_NO", "RECORD_NO", "LICENSE_NO"})

# 上下文置信度增强（r58，借鉴 Presidio ContextAwareEnhancer 思路）：
# 候选实体前后窗口内若出现与其类型「配套」的标签词（如人名旁有「姓名：」、
# 身份证旁有「身份证号」），则提分。设计要点：
#   · 仅按「类型→标签词」严格匹配，不匹配的上下文绝不提分 → 不会误抬 FP；
#   · 只提分、不降分 → 候选集合不变、arbitrate 的去重结果不变
#     → spans_diff 必然零漂移（已验证）；仅把 legit 实体抬出「低置信复核」桶，
#     净化人工复核列表（现每个 NER 人名 0.65~0.75 都低于 0.8 阈值被刷屏）。
#   · ORG/ADDRESS 等宽类型故意不配「单位/地址」这类极易误触发的泛词，
#     只用其强专属标签（如统一社会信用代码之于 USCC），避免连锁误提。
_CONTEXT_LABELS: Dict[str, Tuple[str, ...]] = {
    "ID_CARD": ("身份证", "证件号", "证号", "身份證"),
    "OFFICER_ID": ("执法证号", "执法证件号", "警号", "工作证号"),
    "PHONE": ("电话", "手机", "联系电话", "手机号码", "手机号", "号码"),
    "PERSON": ("姓名", "当事人", "嫌疑人", "被处罚人", "被执行人", "法定代表人",
               "负责人", "联系人", "户主", "买受人", "姓名：", "姓名:"),
    "OFFICER_NAME": ("执法人员", "办案人", "调查人", "询问人", "记录人", "检查人"),
    # r612：司法监察系上下文标签（显式启用时提分用；默认关不参与）
    "JUDICIAL_NAME": ("审判长", "审判员", "法官", "书记员", "检察长",
                      "检察官", "公诉人", "监察员", "仲裁员"),
    "ADDRESS": ("地址", "住址", "住所地", "住所", "户籍地", "居住地", "现住"),
    "USCC": ("统一社会信用代码", "信用代码", "税号", "纳税人识别号"),
    "BANK_CARD": ("银行卡", "卡号", "账号", "银行账号", "卡"),
    "ACCOUNT": ("账号", "账户", "银行账号", "开户"),
    "EMAIL": ("邮箱", "电子邮件", "邮件"),
    "PLATE": ("车牌", "号牌"),
    "PASSPORT": ("护照", "通行证"),
    "CASE_NO": ("案号", "案号：", "案号:"),
    "DOC_NO": ("文书号", "编号", "证据编号", "登记号"),
}
_CONTEXT_WINDOW = 12   # 候选边界向两侧延展的字符数（folded 空间）


# 假名结构词：地址/机构假名中保留的成分——只保留“类别/层级/位置”字
# （“卖什么”不保护，“属哪类”才保护）：
#   · 行政区划层级 + 门牌建筑字（地址结构）
#   · 机构类别词（局/所/站/中心/单位/公司/合作社…）
# 保留结构词后，假名仍“像地址、像机构”（某某省某某市某某公司），
# 内容字逐字替换为「某」，长度严格 1:1，版式不跳。
class RedactionEngine:
    """统筹规则与 NER，产出最终脱敏区间。"""

    def __init__(self, cfg: RedactConfig, ner=None, logger=None,
                 formula_seed: str = ""):
        self.cfg = cfg
        self.ner = ner
        self.logger = logger
        # r364：业务词保护 / 地址清洗两项已固化为始终生效（纯 bug 修复，
        # 无开关）；规则层保持这两个守卫常开。
        from . import rules as _rules
        _rules.configure_noise_fixes()
        self.pseudo = PseudonymGenerator()
        # J-0331（r940）：日期统一偏移——N 由任务盐确定性派生（批内/跨分片
        # 同盐同 N；盐空时退化为常量偏移，确定性模式语义一致）。范围
        # [-3650, 3650] 天；0 无偏移意义（value==plain 会被去重拒绝）映射为 1。
        if getattr(cfg, "date_unified_shift", False):
            import hashlib as _hl
            _digest = _hl.sha256(
                ("date-shift|" + (cfg.session_salt or "")).encode("utf-8")
            ).digest()
            _n = int.from_bytes(_digest[:4], "big") % 7301 - 3650
            self.pseudo.date_shift_days = _n if _n != 0 else 1
        # r475：占位符序号按标签计数缓存（弱键按 mapping 隔离，O(1) 新建）
        self._placeholder_cache: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self.stats: Dict[str, int] = {}
        # 每类命中的 (原文, 替换值, 来源, 置信度)——来源+置信度构成
        # Presidio「decision process」式的最小审计依据链
        self.detected: Dict[str, List[Tuple[str, str, str, float]]] = {}
        self.review: Dict[str, List[Tuple[str, str, float, str]]] = {}
        # r86：疑似敏感信息（校验位不过的身份证号等）——只记清单、不替换。
        # 与 review 桶的区别：review 桶是「已替换但置信度低」，本桶是
        # 「未替换、待人工判断」，对应业界「校验失败降级为疑似」的实践。
        self.suspect: Dict[str, List[Tuple[str, float]]] = {}
        # 候选分析结果缓存：批量文书里抬头/落款/固定段落常整段重复，
        # 同一段文本的识别结果是确定的（工程实践：可缓存重复计算）。
        # 只缓存「候选集合」，替换值仍由映射表逐次生成，保证映射表完整。
        self._cand_cache: "OrderedDict[str, List[Candidate]]" = OrderedDict()
        self._cand_cache_max = 256
        # r013：已知键召回的 loose pattern 实例级缓存（键文本→编译后
        # pattern）——find 逐 run 调用召回，大文件数千 run × 数百键的
        # 现场正则编译曾把单文件卡到超时（02封廷业 实测）。
        self._known_key_patterns: Dict[str, object] = {}
        # r543：用户自定义正则的编译缓存（pattern 串→编译后 pattern）。
        # config.load_config 入库时已 compile 校验过，这里缓存只为
        # .doc 数千 run 场景免重复编译（与 _known_key_patterns 同款）。
        self._custom_pattern_cache: Dict[str, object] = {}
        # r015：裸字号召回的增量索引。引擎每案卷新建（pipeline），映射表
        # 随文件处理增长，索引只补新增键的 2-gram（每 find 调用摊销 O(新键)，
        # 避免 .doc 数千 run × 全量重建）。
        self._frag_index: Dict[str, List[Tuple[str, str, int]]] = {}
        self._frag_indexed: set = set()
        # 白名单合并表（默认 + 用户自定义），构造时算一次。
        # r293 / Z-0034：匹配时 text 侧做 strip_separators，白名单词必须
        # **同样归一**，否则用户词库里带分隔符的词（如「烟台市-蓬莱区」）
        # 永远匹配不上被归一后的 plain，白名单静默失效、该保留的词被误脱。
        # 构造时归一而非在 _allowed 热路径里逐词处理（该函数单篇调用上千次）。
        self._whitelist_all = tuple(
            strip_separators(w)
            for w in (tuple(DEFAULT_WHITELIST) + tuple(self.cfg.whitelist or ()))
            if w
        )
        # r412（r002 审计 #3）：两套豁免口径按来源分工——
        #   默认词表（人民法院等通用机构词）：整词或前缀命中才豁免。原子串
        #   口径把「烟台市蓬莱区人民法院」整条豁免，管辖法院真实地名泄漏。
        #   词在尾部的长候选（真实行政区划前缀 + 机构通名）照常脱敏。
        #   用户词库：保持子串豁免（r107 原口径）——用户填「青年路」的意图
        #   是保留该路上的完整地址（「北京市朝阳区青年路12号」）。
        self._whitelist_default = tuple(
            strip_separators(w) for w in DEFAULT_WHITELIST if w)
        self._whitelist_user = tuple(
            strip_separators(w) for w in (self.cfg.whitelist or ()) if w)
        # r107：强制脱敏词库（黑名单）——清洗后的生效词表。默认空 tuple →
        # _allowed 中一次真值检查即返回，find() 中 if 直接短路，
        # 不进任何默认热路径（默认产物逐字节不变红线的延续）。
        self._blacklist_all = tuple(
            wordlist.prepare(getattr(cfg, "blacklist", None) or ()))
        self._blacklist_re: Optional["re.Pattern"] = None  # 惰性编译，空词表永不编译
        # r119：生日链注册表。真生日（YYYYMMDD，8 位键）或真年月
        # （YYYYMM，6 位键）-> 假生日同构。纯内存、随 engine 生命周期，
        # 只在 find 串行区内读写（见模块注释）。
        self._birth_link: Dict[str, str] = {}
        self._birth_link_seeded = False
        # r136：金额/日期公式变形。默认关时连模块都不导入（完全离线、
        # 默认链路产物逐字节不变）；开启时每个案卷批次共享一份 plan，
        # 系数只存内存、不落盘。seed 由 pipeline 按输入清单确定性生成。
        self._formula_mod = None
        self._formula_plan = None
        if getattr(cfg, "formula_transform", False):
            from . import formula as _formula_mod

            self._formula_mod = _formula_mod
            self._formula_plan = _formula_mod.derive_plan(
                formula_seed or "default-case")
        # r121：材料路由——开关开时预建每类材料的 cfg 视图（只改 enabled），
        # 之后 find 只做一次 dict 查表；默认关时字典为空、零额外开销。
        # 用 replace 复制而非共享 mutable list，避免任何跨文件串味。
        self._material_cfgs: Dict[str, RedactConfig] = {}
        if getattr(cfg, "material_routing", False):
            from dataclasses import replace

            for key in material.PROFILES:
                enabled = list(material.effective_enabled(cfg.enabled, key))
                self._material_cfgs[key] = replace(cfg, enabled=enabled)

    def _find_cfg(self) -> Tuple[RedactConfig, Optional[str]]:
        """返回本次 find 应使用的 cfg 与材料类型标记（缓存分桶用）。

        默认关：直接返回 (self.cfg, None)，缓存键保持纯字符串、热路径零变化。
        开启时从 contextvar 读当前文件类型（由 pipeline._process_one 设置），
        拿到预建的 cfg 视图；未知 key 一律回退 general，绝不抛异常。
        """
        if not getattr(self.cfg, "material_routing", False):
            return self.cfg, None
        key = material.MATERIAL_CTX.get()
        if not key or key not in self._material_cfgs:
            return self._material_cfgs.get("general", self.cfg), "general"
        return self._material_cfgs[key], key

    def _log(self, msg: str) -> None:
        if self.logger:
            self.logger(msg)

    # ------------------------------------------------------------ 候选收集

    def candidates(self, folded: FoldedText, cfg: Optional[RedactConfig] = None,
                   profile_tag: Optional[str] = None) -> List[Candidate]:
        """识别候选实体（带 LRU 缓存：同一段文本在同一策略下结果确定可复用）。

        r121：材料路由开启时不同 profile 的启用实体集合不同，同一段文本必须
        分桶缓存，否则「笔录启用 DATE」的段会复用「通用」缓存而漏掉日期。
        默认 tag 为 None → key 仍是纯字符串，与旧实现逐字一致。
        """
        cfg = cfg if cfg is not None else self.cfg
        key = folded.folded if profile_tag is None else (profile_tag, folded.folded)
        cache = self._cand_cache
        hit = cache.get(key)
        if hit is not None:
            cache.move_to_end(key)
            return hit
        result = self._candidates_uncached(folded, cfg)
        cache[key] = result
        if len(cache) > self._cand_cache_max:
            cache.popitem(last=False)
        return result

    def _candidates_uncached(self, folded: FoldedText,
                             cfg: Optional[RedactConfig] = None) -> List[Candidate]:
        from . import rules

        cfg = cfg if cfg is not None else self.cfg
        out: List[Candidate] = []

        # 1) 规则先行（极快，且覆盖身份证/电话/USCC/地址等大头文本）
        rule_hits = []
        for hit in rules.match_rules(folded.folded, cfg):
            # r022 审计 P2：地址候选尾部泛称收窄——「山东省农村信用社联合社」
            # 的裸村名/链命中带「农村」尾（「农」非村名专名），产物
            # 「某村」脏串且吞掉后续机构名头。泛称尾截到区划级；后接
            # ORG 命中会自动收治机构全称。只收窄不扩大，绝不引入新命中。
            if hit.type == "ADDRESS" and hit.text.endswith(
                    ("农村", "城乡", "乡镇", "乡村")):
                _short = hit.text[:-2]
                if _short and any(c in "省市区县镇乡村" for c in _short):
                    hit = rules.RuleHit("ADDRESS", hit.start,
                                        hit.end - 2, _short, hit.score)
            if hit.type == "ID_CARD_SUSPECT":
                # 疑似候选（校验位不过的身份证号）：留在候选集里以便随
                # LRU 缓存一起复用，但**不进排除区**（它没被替换，不该让
                # NER 跳过该区间），也不参与后续仲裁与替换——find() 会把它
                # 摘出来单独记入疑似清单。
                if not self._allowed(hit.type, hit.text):
                    continue
                out.append(Candidate(hit.type, hit.start, hit.end, hit.score,
                                     "rule", getattr(hit, "category", "")))
                continue
            if not self._allowed(hit.type, hit.text):
                continue
            rule_hits.append(hit)
            out.append(Candidate(hit.type, hit.start, hit.end, hit.score,
                                 "rule", getattr(hit, "category", "")))
        # r732（大功能·网络资料2 英文小说人名）：raw 文本英文称谓+人名通道。
        # 折叠文本删除拉丁空格（词界丢失，r731 实验证明折叠通道不可行）；
        # raw 文本保留真实空格——「Colonel Dent」「Mr. Edward」「COLONEL
        # DENT」在 raw 上词界可靠。称谓双形态枚举（大小写/全大写），人名
        # Title 大小写或全大写 3-20 字母；称谓链（Major General）与称谓词
        # 入块名单防误召；ST/SAINT 剔除（城市名 St Louis 风险）。span 经
        # from_raw_span 换算回 folded 坐标。
        if "PERSON" in (cfg.enabled or []):
            for _m in _EN_TITLE_NAME_RE_RAW.finditer(folded.raw):
                _name = _m.group("name")
                _bname = _m.group("bname")
                if _name is not None:
                    if _name in _EN_TITLE_NAME_BLOCK:
                        continue
                elif _bname is not None:
                    # r733：bare 二人名两词均须非停用词（New York 类）且非称谓链；
                    # 前导词守卫——pair 前一个词若为 Title 大小写（Greater London
                    # Authority 类多词专名续接），说明是机构/地名链尾而非人名。
                    # r953：称谓词守卫——「Ask Ms. Gu」类 bname 把称谓当人名头
                    # 吃掉后抢走 cue 路（finditer 不重叠，Ms. Gu 永不再匹配）。
                    _bw = _bname.split()
                    if any(w in _EN_TITLE_NAME_BLOCK or
                           w.lower() in _EN_PERSON_STOP_LOWER or
                           w.lower() in _EN_ROLE_PRECEDERS_LOWER or
                           w.lower() in ("mr", "mrs", "ms", "miss", "dr",
                                         "sr", "prof", "professor")
                           for w in _bw):
                        continue
                    _prev = folded.raw[:_m.start()].rsplit(None, 1)
                    if _prev and re.fullmatch(r"[A-Z][a-z]+", _prev[-1]):
                        # r953：前导词豁免——「Agent Lily Chen」中 Agent 是
                        # 称谓/角色词而非人名链头，前导 Title 守卫误杀真名
                        # （blind3 实测 Lily 泄漏根因）。称谓词与角色 cue 表
                        # 内的前导词不触发链尾守卫。
                        if _prev[-1].lower() not in _EN_ROLE_PRECEDERS_LOWER:
                            continue
                _fs, _fe = folded.from_raw_span(_m.start(), _m.end())
                if _fe <= _fs:
                    continue
                _txt = folded.folded[_fs:_fe]
                if not _txt or not _txt.isascii() or not _txt.replace(".", "").replace(" ", "").isalpha():
                    continue
                rule_hits.append(rules.RuleHit("PERSON", _fs, _fe, _txt, 0.58))
                out.append(Candidate("PERSON", _fs, _fe, 0.58, "rule"))
            # r945：名表裸命中路（Kevin/Vivian/Lily 单名 + 中英混合 Tony 王）。
            # 守卫：①首词入 stop 表跳过（Will/May 类名/助词歧义——bare 守卫
            # 同源）；②命中串含中文姓时校验姓表（Tony 王 vs Tony 在）；
            # ③与已登记候选重叠则跳过（称谓路/bare 路已覆盖）。
            for _m in _RE_EN_FIRST_RAW.finditer(folded.raw):
                _first = _m.group("first")
                if _first in _EN_PERSON_STOP or _first.lower() in _EN_PERSON_STOP_LOWER:
                    continue
                _fs, _fe = folded.from_raw_span(_m.start(), _m.end())
                if _fe <= _fs:
                    continue
                _txt = folded.folded[_fs:_fe]
                if not _txt:
                    continue
                # 中英混合（Tony 王）时中文姓须在姓氏表——「Tony 在」类
                # 介词误接挡掉。不能走 is_plausible_person_name（中文名
                # 校验拒拼音串，「Tony王」整体必 False，r945 实测）。
                # 姓校验失败不弃整个命中：回退单名（Kevin 已核过 → Kevin，
                # r945 实测「已」介词被当姓候选整段丢弃的教训）。
                if re.search(r"[一-龥]", _txt):
                    _cn = re.search(r"[一-龥]", _txt).group()
                    if _cn not in _CN_SURNAMES:
                        _fs, _fe = folded.from_raw_span(
                            _m.start("first"), _m.end("first"))
                        _txt = folded.folded[_fs:_fe]
                if any(h.start < _fe and h.end > _fs for h in rule_hits):
                    continue
                rule_hits.append(rules.RuleHit("PERSON", _fs, _fe, _txt, 0.62))
                out.append(Candidate("PERSON", _fs, _fe, 0.62, "rule"))

        # J955：英文机构名（raw 通道）——RE_ORG 后缀锚只有中文表，英文尾缀
        # （Inc/Ltd/GmbH/Co.）与描述词（Bank/Hospital/Group）全漏（blind3
        # ORG 泄漏 55 条中英文类 33 条实证）。fold_text 删拉丁空格破坏词界
        # （r732 同款结论），须在 raw 上匹配、from_raw_span 换算。首词 stop
        # 守卫（The Group 类虚词头）；与既有 ORG/ADDRESS 命中重叠跳过。
        if "ORG" in (cfg.enabled or []):
            for _m in rules.RE_ORG_EN.finditer(folded.raw):
                _first = _m.group("name").split()[0]
                if _first in rules._ORG_EN_STOP:
                    continue
                # r955：首词地名守卫——Shanghai Bank/Peking 类城市+尾缀
                # 组合（r947 地名镜像表复用，PERSON bare 守卫同源）。
                if _first.lower() in _EN_PLACE_NAMES_LOWER:
                    continue
                _fs, _fe = folded.from_raw_span(_m.start(), _m.end())
                if _fe <= _fs:
                    continue
                _txt = folded.folded[_fs:_fe]
                if not _txt:
                    continue
                if any(h.start < _fe and h.end > _fs for h in rule_hits
                       if h.type in ("ORG", "ADDRESS")):
                    continue
                rule_hits.append(rules.RuleHit("ORG", _fs, _fe, _txt, 0.70))
                out.append(Candidate("ORG", _fs, _fe, 0.70, "rule"))

        # 规则已命中的区间：传给重模型(ONNX)作排除区，省掉重复算力
        exclude = [(h.start, h.end) for h in rule_hits]

        # 分层排除区（给 thulac 等轻量 NER 用）：只排除「强结构类型」的命中区间。
        # 身份证/电话/邮箱/USCC/车牌/案号这类内容里不可能藏人名，跳过它们可省掉
        # 大部分分词算力；而地址/机构/日期的命中跨度长、可能把人名裹进去
        # （曾出现「…1号张伟到市」），排除它们会造成漏识，故不排除。
        exclude_strong = [(h.start, h.end) for h in rule_hits
                          if h.type in _STRONG_STRUCTURED_TYPES]

        # r121：本函数所有 cfg 读取改用「本次 find 的 cfg 视图」——材料路由
        # 开启时不同文件的启用实体集合不同，不能混用全局 self.cfg。
        if self.ner is not None and cfg.use_ner != "off":
            try:
                for etype, s, e, sc in self.ner.predict(folded.folded,
                                                        exclude=exclude,
                                                        exclude_strong=exclude_strong):
                    if not cfg.is_enabled(etype):
                        continue
                    text = folded.folded[s:e]
                    # threshold 阶段（双阈值，借鉴 pii.engineer）：
                    # 低于丢弃线的候选直接不要——噪声连 review 桶都不值得进。
                    if sc < cfg.drop_line:
                        continue
                    # reclassify：NER 误标的结构化标识符重分类为强类型
                    rety = _reclassify_structured(text)
                    if rety is not None:
                        out.append(Candidate(rety, s, e, 1.0, "rule"))
                        continue
                    # NER 易把普通词/职务误判成人名，统一过一道合理性过滤
                    if etype in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME") \
                            and not is_plausible_person_name(strip_separators(text)):
                        continue
                    # r782：公开人物白名单——seatbelt 标注共识排除公众人物，
                    # 防过度脱敏（名人/机构名被误脱）。
                    if etype == "PERSON" and is_public_figure(strip_separators(text)):
                        continue
                    # r947（J-0332 借鉴项 8，Veil PUBLIC_ORGS）：公开机构
                    # 白名单——法院/仲裁委/国有大行等公共机构名非个人信息，
                    # 不脱敏（blind3 实测 4 条误伤：招商银行/最高法/法院/仲裁委）。
                    if etype == "ORG" and is_public_org(strip_separators(text)):
                        continue
                    # r435（r009 审计 P2）：NER 机构命中含门牌/楼层片段
                    # （「术中心L6层L602-L604号的XX公司」）整段拒绝——
                    # 规则层 lazy 匹配会另行 salvage 出干净公司名。
                    if etype == "ORG" and _ORG_ROOM_NOISE_RE.search(text):
                        continue
                    # r019 审计 F004/F005：法条泛指表述（「县级以上地方
                    # 人民政府」「中央人民政府」）被 NER 当具体机构名，
                    # 42 文件病句（「由县…人民政府农业主管部门」）。
                    # 规则层已有 _LEGAL_PROTECT_RE 保护，NER 分支同口径。
                    if etype == "ORG" and rules._LEGAL_PROTECT_RE.search(text):
                        continue
                    # r020 审计 P1：NER 边界吞字——ORG/ADDRESS 候选以
                    # 「执行人/申请执行人/民事判决确定的」等非实体前缀
                    # 开头（错误键进映射表 → r015 子串召回把「执行人」
                    # 单独替换成假名切片，产物「被青港海」类破坏）。
                    # 整段拒绝，规则层 lazy 匹配另行 salvage 干净实体。
                    if etype in ("ORG", "ADDRESS") \
                            and _ENTITY_PREFIX_NOISE_RE.search(text):
                        continue
                    if not self._allowed(etype, text):
                        continue
                    out.append(Candidate(etype, s, e, sc, "ner"))
            except Exception as exc:
                # r239：不中断批处理（可用性优先），但必须让降级可见 ——
                # 计数汇入报告，避免「流程成功、实际漏识别」的静默退化。
                global _NER_DEGRADED_SEGMENTS
                _NER_DEGRADED_SEGMENTS += 1
                self._log(f"NER 推理异常，已降级为规则与词典识别：{exc}")

        # r786 审计 P0：英文人名兜底——中文 NER（jieba/tagger）不识别英文
        # 人名（「Kevin Pead」标题残留）。对英文语源段加 Title Case 词序列
        # 正则兜底：2-3 个连续首字母大写英文词（排除常见英文停用词），
        # 与 NER 候选同口径过白名单/合理性过滤后入候选。
        if cfg.is_enabled("PERSON"):
            _ascii_ratio = sum(1 for c in folded.folded
                             if c.isascii() and c.isalpha()) / max(1, len(folded.folded))
            if _ascii_ratio > 0.4:
                for _m in _RE_EN_PERSON.finditer(folded.folded):
                    _s, _e = _m.start(), _m.end()
                    if any(not (_e <= rs or _s >= re_)
                           for rs, re_ in exclude):
                        continue
                    _w = folded.folded[_s:_e]
                    # r733 修复（r786 守卫失效）：折叠文本删除拉丁空格——
                    # 「ItisnotnecessarythatIshouldprolong…」整句被 [A-Z][a-z]+
                    # 切成 2 个「词」，_w.split() 无空格退化为单 token、停用词
                    # 守卫失效，整句英文被误当人名（rj730-rj732 PERSON 长键
                    # 残留主因，真实键值 ITISNOTNECESSARYTHAT…52 字）。守卫改用
                    # raw 文本真实空格切词：须 ≥2 个真实 Title-case 词且全部
                    # 不在停用表（Kevin Pead ✓；整句含 It/That 停用词 ✗）。
                    _rs, _re_ = folded.to_raw_span(_s, _e)
                    _raw_words = folded.raw[_rs:_re_].split()
                    if len(_raw_words) < 2:
                        continue
                    if not all(w[:1].isupper() and w.isalpha() and
                             w.lower() not in _EN_PERSON_STOP_LOWER
                             for w in _raw_words):
                        continue
                    # r947：含英文地名词的 Title 序列不是人名（Greater London
                    # Authority）——第六路英文地名 ORG 移除后此处失去 exclude
                    # 抑制，r786 回归实测；地名兼机构_metonym 不在此收治。
                    if any(w.lower() in _EN_PLACE_NAMES_LOWER
                           for w in _raw_words):
                        continue
                    out.append(Candidate("PERSON", _s, _e, 0.9, "rule"))

        # r612：司法监察系默认不脱敏——JUDICIAL_NAME 关闭时，从候选中剔除
        # 落在「司法职务词+人名」区间内的 PERSON/OFFICER_NAME（规则与 NER
        # 两通道都已跑完，此处统一抑制）。显式启用 JUDICIAL_NAME 时不抑制，
        # 让高分 JUDICIAL_NAME 候选经仲裁胜出并走脱敏。
        if not cfg.is_enabled("JUDICIAL_NAME"):
            out = self._suppress_judicial_names(folded, out)
        if cfg.context_enhance:
            from .context_enhancer import ContextEnhancer
            _ce = ContextEnhancer()
            _cs_validator = self._make_checksum_validator()
            out = _ce.enhance(folded.folded, out, _cs_validator)
            # r779 落地1/2：LLM 式混合仲裁 + 地址 POI 后处理（均只调分不删候选）
            from .llm_arbitrator import arbitrate_score
            from .address_postprocess import postprocess_address
            out = arbitrate_score(folded.folded, out)
            out = postprocess_address(folded.folded, out)
        return out

    def _suppress_judicial_names(self, folded: "FoldedText",
                                 cands: List[Candidate]) -> List[Candidate]:
        """剔除与司法称谓人名区间相交的 PERSON/OFFICER_NAME 候选（r612）。

        只削人名族候选，不动其他类型；相交即削（司法人名哪怕被 NER 拉宽
        边界，也不能让 PERSON 片段泄漏）。无司法职务词时零开销返回。
        """
        from .rules import judicial_name_ranges
        ranges = judicial_name_ranges(folded.folded)
        if not ranges:
            return cands
        kept = []
        for c in cands:
            if c.type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME") and any(
                    not (c.end <= s or c.start >= e) for s, e in ranges):
                continue
            kept.append(c)
        return kept

    def _make_checksum_validator(self):
        """r150 P1：校验和三态验证器（True 提分/False 丢弃/None 保留）。

        对 ID_CARD/USCC/BANK_CARD 三类做校验位验证：
          True  → 校验通过，ContextEnhancer 提分至 1.0
          False → 校验失败，ContextEnhancer 丢弃候选
          None  → 非校验和类型，保留原分
        """
        from . import rules as _rules

        def _validate(text: str, entity_type: str):
            plain = strip_separators(text)
            if not plain:
                return None
            plain = cn_digits_to_arabic(plain)
            if entity_type == "ID_CARD":
                if len(plain) == 18 and re.fullmatch(r"[\dXx]{18}", plain):
                    return _rules.is_valid_id_card(plain)
                return None
            if entity_type == "USCC":
                if len(plain) == 18:
                    return _rules.is_valid_uscc(plain)
                return None
            if entity_type == "BANK_CARD":
                if re.fullmatch(r"\d{13,23}", plain):
                    return _rules.luhn_ok(plain)
                return None
            return None

        return _validate

    def _boost_by_context(self, folded: FoldedText, cands: List[Candidate],
                          cfg: Optional[RedactConfig] = None) -> None:
        """按类型匹配的上下文标签词给候选提分（仅提不降，候选集合与去重结果不变）。

        遍历 folded.folded 的窗口，命中候选类型的专属标签词则 c.score += 0.25
        （上限 1.0）。规则候选本就 1.0 不受影响，受益的是 0.65~0.75 的 NER 候选——
        把它们抬出「低置信复核」桶，净化人工复核列表。

        r121：cfg 参数与 candidates 保持同一份视图，避免材料路由下串味。
        """
        cfg = cfg if cfg is not None else self.cfg
        if not cfg.context_enhance:
            return
        text = folded.folded
        for c in cands:
            labels = _CONTEXT_LABELS.get(c.type)
            if not labels:
                continue
            # 只看候选【左侧】紧邻区：中文表单标签均在值之前（"姓名：张伟"、
            # "身份证号3706…"）。若左右都看，宽窗口会越过本实体吃到隔壁实体
            # 的标签（例："执法证号1506…088 电话138…000" 中第一个号码的窗口
            # 会误吃第二个号码的"电话"标签 → 错提成 PHONE 压过 OFFICER_ID），
            # 即 r52 教训的"跨界链"变体。左邻限制可彻底杜绝跨实体上下文泄漏。
            win = text[max(0, c.start - _CONTEXT_WINDOW):c.start]
            for lab in labels:
                if lab in win:
                    c.score = min(1.0, c.score + 0.25)
                    break

    def _allowed(self, entity_type: str, text: str) -> bool:
        plain = strip_separators(text)
        if not plain:
            return False
        # r412（r002 审计 #3）：豁免口径按白名单来源分工（见构造函数注释）。
        # 黑名单优先于白名单（r107）：任一口径命中且黑名单也命中 → 不豁免。
        blocked = bool(self._blacklist_all) and any(
            b in plain for b in self._blacklist_all)
        if not blocked:
            for w in self._whitelist_user:
                if w and w in plain:
                    return False
            for w in self._whitelist_default:
                if w and (plain == w or plain.startswith(w)):
                    return False
        # 过短的数字串不脱敏（避免把"2026年"里的年份、序号误伤）
        if entity_type in ("PHONE", "BANK_CARD", "ACCOUNT", "OFFICER_ID", "ID_CARD", "USCC"):
            # r113：中文数字（一三八…）计位——纯人名/白名单路径不受影响
            digits = re.sub(r"\D", "", cn_digits_to_arabic(plain))
            # 身份证纯数字，位数不足即拒；统一社会信用代码含字母，须按总长判断
            if entity_type == "ID_CARD" and len(digits) < 15:
                return False
            if entity_type == "USCC" and len(plain) < 18:
                return False
            if entity_type == "PHONE" and len(digits) < 7:
                return False
            if entity_type == "BANK_CARD" and len(digits) < 12:
                return False
            # r949：ACCOUNT 分形态门——纯数字（卡/账号号段）须 ≥10 位数字
            # （「30-221-889045」11 位数字曾整条丢弃）；用户名形态
            # （app_rw/@handle/微信号）无数字语义，只要求总长 ≥4。
            if entity_type == "ACCOUNT":
                if plain.isdigit():
                    if len(digits) < 10:
                        return False
                elif len(plain) < 4:
                    return False
            if entity_type == "OFFICER_ID" and len(digits) < 9:
                return False
        if entity_type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME") and len(plain) < 2:
            return False
        return True

    # ------------------------------------------------------------ 仲裁

    # r273（对齐 presidio 的 REMOVE_INTERSECTIONS 语义）：允许「裁剪后保留」的
    # 实体类型。只收录 CJK 长文本实体——它们边界最模糊、跨类型重叠最高发
    # （r89 实测的「地址 vs 机构名」即典型），裁剪后剩余部分仍是合法的同类实体。
    # 编号/号码类（身份证/统一社会信用代码/银行卡/电话/案号等，含校验位或位数
    # 语义）一律不裁：截断后既过不了校验位、语义也碎了，保留只会制造破碎 span。
    _TRIM_ELIGIBLE = frozenset({"ADDRESS", "ORG", "PERSON", "OFFICER_NAME", "JUDICIAL_NAME"})

    def arbitrate(self, cands: Sequence[Candidate], text: Optional[str] = None,
                  trim: bool = False) -> List[Candidate]:
        """按「分数降序 -> 长度降序 -> 规则层优先 -> 位置升序」贪心消解重叠。

        默认（trim=False）重叠的**整条丢弃**，与历史行为逐字节一致。

        trim=True 时（r273）改走「裁剪式消解」：落败候选不整条消失，而是先从
        已选区间的并集里减掉相交部分，剩余子段通过类型资格门控（白名单 + 最小
        长度）的才保留——胜者吃重叠区、败者只失去重叠那一段。这是 under-mask
        的根因级修法：r89 只处理了「地址完全包含机构名」这一种情形（靠
        _promote_containing_address 抬分），**跨类型部分重叠至今仍整段漏脱敏**。

        性能：主循环仍用 bisect 做 O(log k) 相邻检查；裁剪分支只在 trim 开启且
        确实出现落败候选时进入，默认关闭时多出的判断仅是 `if trim`。

        :param text: 折叠后的全文，裁剪子段需要它做资格门控；trim=False 可省。
        """
        # r293 / Z-0026：同类型相交/相邻候选先并集合并（默认关闭，产物不变）
        if getattr(self.cfg, "merge_same_type", False) and len(cands) > 1:
            cands = merge_same_type_intersections(cands)

        # r412（r002 审计 #2）：同类型包含候选先收敛——短候选是长候选的
        # 碎片时，若按分数仲裁（NER 碎片 0.80 > 规则全名 0.58），碎片胜出、
        # 全名被丢，真姓残留（「戚余波」→「戚钱学」实测 15+ 处）。包含
        # 关系下长者胜出，与分数无关。
        if len(cands) > 1:
            cands = _drop_contained_fragments(cands)
        # J950 审计：跨类型包含收敛——EMAIL 超掩命中包含 IP 时按分数仲裁
        # 会丢掉 EMAIL 致 GT 泄漏（ic-secretariat 实测）。包含关系下长者
        # 胜出与分数无关（under-mask 原则），等跨竞争不在此列。
        if len(cands) > 1:
            cands = _drop_contained_cross_type(cands)
        # r435（r009 审计 P2）：ORG 区间内的 PERSON/OFFICER_NAME 碎片让位
        # （「车行」在「大屯海聪车行」内被 NER 当人名、0.80 胜出致机构名
        # 特征段泄漏）。
        if len(cands) > 1:
            cands = _drop_person_in_org(cands)

        ordered = sorted(
            cands,
            key=lambda c: (-c.score, -(c.end - c.start),
                           0 if c.source == "rule" else 1, c.start),
        )
        taken: List[Candidate] = []
        starts: List[int] = []   # 与 taken 一一对应、按起点有序
        ends: List[int] = []
        losers: List[Candidate] = []
        for c in ordered:
            cs, ce = c.start, c.end
            idx = bisect_right(starts, cs) - 1        # 前驱：start <= cs 的最大者
            if idx >= 0 and ends[idx] > cs:           # 前驱区间越过 cs -> 相交
                if trim:
                    losers.append(c)
                continue
            nxt = idx + 1
            if nxt < len(starts) and starts[nxt] < ce:  # 后继起点落在 [cs, ce) -> 相交
                if trim:
                    losers.append(c)
                continue
            starts.insert(idx + 1, cs)
            ends.insert(idx + 1, ce)
            taken.append(c)
        taken.sort(key=lambda c: c.start)

        if not (trim and losers and text is not None):
            return taken

        extra: List[Candidate] = []
        for c in losers:
            if c.type not in self._TRIM_ELIGIBLE:
                continue
            for s, e in self._subtract_span(c.start, c.end, starts, ends):
                if e - s < 2:
                    # 单字残片既无脱敏价值、又会在正文里留下突兀的遮罩
                    continue
                if not self._allowed(c.type, text[s:e]):
                    continue
                extra.append(Candidate(c.type, s, e, c.score, c.source))
        if not extra:
            return taken
        # 二次仲裁：子段之间、子段与已胜出区间之间仍可能相交（两个落败候选
        # 被裁进同一空隙），复用同一贪心再消解一次。此次必须 trim=False，
        # 否则会在极小空隙上反复裁剪。
        return self.arbitrate(taken + extra, text, trim=False)

    @staticmethod
    def _subtract_span(s: int, e: int, starts: Sequence[int],
                       ends: Sequence[int]) -> List[Tuple[int, int]]:
        """从区间 [s, e) 中减去已选区间的并集，返回剩余子段（按起点升序）。

        依赖 arbitrate 主循环维持的不变量：starts/ends 与 taken 一一对应、
        按起点有序、且区间两两不重叠。因此单次线性扫描即可，无需建区间树。
        """
        out: List[Tuple[int, int]] = []
        cur = s
        for ts, te in zip(starts, ends):
            if te <= cur:          # 完全在游标左侧，无交集
                continue
            if ts >= e:            # 完全在目标右侧，后面的更靠右
                break
            if ts > cur:
                out.append((cur, ts))
            cur = te
            if cur >= e:
                break
        if cur < e:
            out.append((cur, e))
        return out

    # ------------------------------------------------------------ 主识别

    @staticmethod
    def _promote_containing_address(cands: List[Candidate]) -> List[Candidate]:
        """r89：当地址**完全包住**另一个候选时，让地址胜出（长实体优先）。

        实测（202606泽丰 / 202607康荀，27 处地址残留）的完整机制：
          · 带「地址：」标签的段落 → 上下文增强把 ADDRESS 提到 0.88，匹配完美；
          · **无标签**的段落 → 词典 NER 会识别出高置信机构名（如
            「烟台市农业农村局」ORG 0.85），它**嵌在**地址区间内部，
            仲裁按分数优先 → ORG 胜、ADDRESS 因重叠被丢 → 地址整段残留；
          · 仅规则档（无 NER）没有这个竞争者 → 残留从 39 降到 26、16 降到 4。

        修法：仅当某候选**完全落在**地址区间内部（而非部分重叠）时，把地址
        抬到该候选之上——即「长实体覆盖短实体」，与 Presidio 的覆盖式消解
        一致。**部分重叠不处理**（如「…村南 某某公司」里的公司名在地址之外，
        牺牲它反而会造成新的漏脱）。

        r540：原实现两层都是全表遍历 O(n²)（0.2MB 合成语料 211s 实测的
        次要平方点）。语义等价优化：
          * r89 层——非 ADDRESS 候选按 (start, idx) 排序建索引，每个
            ADDRESS 用 bisect 筛出 start 落在 [c.start, c.end) 的子集，
            子集内按 **cands 原序（idx 升序）** 取第一个满足者（保持原
            break 取首语义；5000 轮随机对拍与原版逐位一致）；
          * r007 层——同起点分组（dict start→idx 列表），组内 ORG/ADDRESS
            交叉比较（o 用 r89 抬分后的 out 值，与原实现一致）。
        """
        non_addr = [(c.start, i) for i, c in enumerate(cands)
                    if c.type != "ADDRESS"]
        non_addr.sort()
        starts = [x[0] for x in non_addr]
        out: List[Candidate] = []
        for i, c in enumerate(cands):
            if c.type == "ADDRESS":
                lo = bisect_left(starts, c.start)
                hi = bisect_left(starts, c.end)
                subset = sorted(non_addr[j][1] for j in range(lo, hi))
                best = None
                for idx in subset:
                    o = cands[idx]
                    # 完全包含：o 落在 c 内部，且 c 更长
                    if (o.start >= c.start and o.end <= c.end
                            and (c.end - c.start) > (o.end - o.start)
                            and c.score <= o.score):
                        best = o
                        break
                if best is not None:
                    c = Candidate(c.type, c.start, c.end,
                                  best.score + 0.001, c.source)
            out.append(c)
        # r007：同起点包含——短候选只是长候选的**前缀解析**（如地址通道
        # 认出「烟台市蓬莱区」而机构通道认出「烟台市蓬莱区英睿农资店」，
        # 两者同起点）。按分数短地址胜出会把机构的字号留在原地（r007
        # 实测「英睿农资店」27 类残留）；这里让更长的实体抬分胜出。
        # 与上面 r89 的「地址包住别的实体」不同起点包含互不影响。
        # 只对 ORG↔ADDRESS 对生效——其余类型（身份证 vs 执法证号等）
        # 有各自的强校验语义，仍按分数仲裁（r007 回归：19 位证号串里
        # 18 位合法身份证不得被更长的执法证号命中盖掉）。
        # r540：同起点分组——组内 ORG/ADDRESS 交叉比较（o 用 r89 抬分后
        # 的 out 值，与原实现一致），复杂度 O(Σ组内积) 替代全表 O(n²)。
        groups: dict = {}
        for i, c in enumerate(out):
            groups.setdefault(c.start, []).append(i)
        out2: List[Candidate] = list(out)
        for idxs in groups.values():
            if len(idxs) < 2:
                continue
            for i in idxs:
                c = out2[i]
                for j in idxs:
                    if j == i:
                        continue
                    o = out[j]
                    if o.type == c.type:
                        continue
                    if {c.type, o.type} != {"ORG", "ADDRESS"}:
                        continue
                    if (o.start == c.start and o.end < c.end
                            and c.score <= o.score):
                        out2[i] = Candidate(c.type, c.start, c.end,
                                            o.score + 0.001, c.source)
                        break
        return out2

    def find(self, folded: FoldedText, mapping) -> List[Span]:
        """返回可直接用来替换的 Span 列表。"""
        # r121：材料路由按文件（contextvar）取本次识别的 cfg 视图；默认关时
        # 直接返回 (self.cfg, None)，candidates 的缓存键与旧版逐字一致。
        _cfg, _tag = self._find_cfg()
        all_cands = self.candidates(folded, _cfg, _tag)
        # r86：疑似候选先摘出——它们**不参与仲裁、不替换原文**，只记入
        # 疑似清单交人工判断。放在仲裁前摘出，避免它们占位挤掉真命中。
        suspects = [c for c in all_cands if c.type == "ID_CARD_SUSPECT"]
        # r89：地址完全包住高置信机构名时，让地址胜出（须在 arbitrate 之前）
        real_cands = [c for c in all_cands if c.type != "ID_CARD_SUSPECT"]
        real_cands = self._promote_containing_address(real_cands)
        cands = self.arbitrate(
            real_cands, folded.folded,
            trim=bool(getattr(_cfg, "overlap_trim", False)))
        # r119：预链接——解析循环前先登记本块全部身份证的真->假生日，
        # 使「出生日期...身份证号码...」这类日期在前的同段句式也对齐
        # （循环内先解析的日期拿到的才是已登记的假生日）。
        self._seed_birth_link_once(mapping)
        for c in cands:
            if c.type == "ID_CARD":
                text = folded.folded[c.start: c.end]
                # 与解析循环同一归一（r113：中文数字身份证归一为 ASCII）
                self._link_id_birthday(
                    mapping, cn_digits_to_arabic(strip_separators(text)))
        # J862（J-0276）：司法公开保留白名单——默认关（零行为变化）。
        # 开启时引擎侧跳过：CASE_NO 全部 / ORG 尾「人民法院」/ PERSON
        # 带审判角色前缀锚。识别照常、替换跳过——键不入 mapping，
        # 审计无残留误报；保留数量记 stats 供日志显式记档（防误用）。
        if getattr(_cfg, "judicial_public_mode", False):
            kept = []
            for c in cands:
                text = folded.folded[c.start: c.end]
                if c.type == "CASE_NO":
                    self.stats["JUDICIAL_KEEP_CASE_NO"] = \
                        self.stats.get("JUDICIAL_KEEP_CASE_NO", 0) + 1
                    continue
                if c.type == "ORG" and text.endswith("人民法院"):
                    self.stats["JUDICIAL_KEEP_COURT"] = \
                        self.stats.get("JUDICIAL_KEEP_COURT", 0) + 1
                    continue
                if c.type == "PERSON":
                    # 审判角色锚：span 自身带前缀（「审判员张三」整段召出）
                    # 或 span 前文紧邻角色词（NER 只召「张三」）——两者择一。
                    prefix = folded.folded[max(0, c.start - 4):c.start]
                    if re.match(r"^(?:审判长|审判员|书记员|执行员|陪审员)", text) \
                            or re.search(r"(?:审判长|审判员|书记员|执行员|陪审员)$",
                                         prefix):
                        self.stats["JUDICIAL_KEEP_JUDGE"] = \
                            self.stats.get("JUDICIAL_KEEP_JUDGE", 0) + 1
                        continue
                kept.append(c)
            cands = kept
        spans: List[Span] = []
        for c in cands:
            text = folded.folded[c.start: c.end]
            # r006：DATE 键保留原分隔符形态——strip_separators 会把
            # 「2025-06-30」的连字符剥成「20250630」，假名生成器拿不到
            # 分隔符形态，重建时被 ＊ 填充成「42472852＊＊」非日期形态
            # （r005 审计 P2：伪日期应保持日期形态）。strip_blanks 只去
            # 空白哨兵，年月日/连字符/点号形态原样进键与生成器。
            plain = strip_blanks(text) if c.type == "DATE" else strip_separators(text)
            if c.type in _NUMERIC_TYPES:
                # r113：中文数字电话（一三八〇〇…）归一为 ASCII 再走
                # 假名/映射/位数校验——两种写法归同一映射键
                plain = cn_digits_to_arabic(plain)
            value = self._resolve_value(c.type, plain, mapping,
                                        category=getattr(c, "category", ""))
            # r117：金额跨写法归一映射键后，假名的千分位书写形态可能与
            # 当前原文不一致。先把原文与假名的逗号都临时剥离、按空白
            # 模式对齐，再按原文逗号位置插回，避免「34,567.8 9」错位串。
            raw_s, raw_e = folded.to_raw_span(c.start, c.end)
            raw_text = folded.raw[raw_s: raw_e]
            if self.cfg.strategy_for(c.type) == "placeholder":
                # r473：占位符模式不严格等长（用户拍板）——占位值原样
                # 写入，不走金额千分位/分隔符骨架/空白模式等长重建
                # （等长截断会把「人名1」截成「人名」，序号语义丢失）。
                # 与 _resolve_value 同用 strategy_for 口径（per_type
                # 混配时两处判断一致）。
                replacement = value
            elif c.type == "AMOUNT":
                skeleton = raw_text.replace(",", "")
                aligned = rebuild_with_blank_pattern(
                    skeleton, value.replace(",", ""))
                replacement = reapply_thousands(raw_text, aligned)
            elif c.type in _SEPARATOR_KEPT_TYPES:
                # r008（r007 审计 P2）：电话/案号内部常带连字符（
                # 「0535-5608128」「〔2023〕23-1号」），映射键是去分隔符的
                # 归一形态、伪值按纯数字生成——按空白模式重建会把连字符
                # 位 ＊ 补尾（「52917245817＊」非号码形态）。改走分隔符
                # 骨架重建：连字符原样保留、伪值数字逐位填入。
                replacement = rebuild_with_separator_pattern(raw_text, value)
            else:
                # 注意：替换串要按 **原始文本** 的空白模式重建。
                # folded 里的 SEP 只是占位符，直接拿它当空白写回会把哨兵字符写进文件。
                replacement = self._rebuild(raw_text, value)
            spans.append(
                Span(c.start, c.end, c.type, text, replacement, c.source,
                     c.score, self._effective_category(c, text))
            )
            self.stats[c.type] = self.stats.get(c.type, 0) + 1
            bucket = self.detected.setdefault(c.type, [])
            if len(bucket) < 200:
                bucket.append((plain, value, c.source, c.score))
            # 低置信度命中：规则类通常 1.0（身份证/证号/电话均过校验位），
            # 词典 NER 命中 0.65~0.75，落到阈值以下的「软识别」单独列出，
            # 供人工重点核对（借鉴基石 jishi 的仲裁器分桶思路）。
            if c.score < self.cfg.low_conf_threshold:
                self.review.setdefault(c.type, []).append(
                    (plain, value, c.score, c.source)
                )
        # r104：人工补录漏项——映射表里标记为 manual 的键，识别器没覆盖到的
        # 出现位置由这里主动检索补上（详见 _add_manual_spans）。
        if getattr(mapping, "manual_keys", None):
            self._add_manual_spans(folded, mapping, spans)
        # r107：强制脱敏词库（黑名单）——识别器没覆盖到的出现由这里补上
        # （填缝隙语义，与人工补录一致；与已有 span 重叠一律跳过）。
        if self._blacklist_all:
            self._add_blacklist_spans(folded, mapping, spans)
        # r006：案卷级跨文传播——同批已确认人名键字面补召（长名优先，
        # 与已有 span 重叠跳过；须在 manual/blacklist 之后，显式意图优先）。
        self._add_known_person_spans(folded, mapping, spans)
        # r013：已知 ORG/ADDRESS 键字面召回——长实体识别边界不稳定时
        # （超长机构名被 ADDRESS 认走中段、首尾源明文残留），按映射表
        # 已有键补召并让长键覆盖局部误切（详见 _add_known_org_spans）。
        self._add_known_org_spans(folded, mapping, spans)
        # r015：裸字号召回——ORG 键字号 chunk 的 LCS 子串补召（全称
        # 已脱而对话/截断形态里的裸字号残留，r012 P1）。
        self._add_org_fragment_spans(folded, mapping, spans)
        # r486 审计 P1：「以下简称X」括号内简称系统性漏替换——NER 对括注
        # 简称的识别不稳定（同批有的归并、有的原文保留），且简称漏替换会
        # 与已脱全称形成「假全称+真简称」错配。确定性规则兜底（填缝隙语义，
        # 与 blacklist/manual 同构）：简称按 ORG 走 _resolve_value，自动
        # 复用 r456 同源假名归并。
        self._add_alias_spans(folded, mapping, spans)
        # r432：证券代码联动脱敏（须在主循环之后——联动信号是映射表
        # 已有的 ORG 键，含本文档刚建立的同批先处理文件建立的）。
        self._add_security_code_spans(folded, mapping, spans)
        # r543：用户自定义正则（补漏模式）——全部识别/补召层之后、疑似
        # 过滤之前。与 blacklist 同构的填缝隙语义（重叠让位、CUSTOM 假名），
        # 只补所有层都没覆盖的漏；放最后保证用户显式规则的优先级最低
        # （主路与既有补召永远优先）。
        if getattr(_cfg, "custom_patterns", None):
            self._add_custom_pattern_spans(folded, _cfg, mapping, spans)
        if suspects:
            for s in suspects:
                # 已被其他类型命中并替换的区间不再报疑似——否则会出现
                # 「这一串既被替换了、又提示未替换」的自相矛盾
                # （实测：18 位数字可能同时命中执法证号规则）。
                # r105：过滤范围从仲裁候选扩展到最终 spans（含人工补录）——
                # 复核人把疑似证件号补录为正式实体后，不应再同时报「疑似未替换」。
                # 默认（无补录）时 spans 与 cands 区间完全一致，行为不变。
                if any(not (s.end <= sp.f_start or s.start >= sp.f_end)
                       for sp in spans):
                    continue
                plain = strip_separators(folded.folded[s.start: s.end])
                if not plain:
                    continue
                bucket = self.suspect.setdefault(s.type, [])
                if len(bucket) < 200:
                    bucket.append((plain, s.score))
        # r666（standing 旧账②）：人名 span 首字「于」的介词修剪——
        # 「于张伟到庭」「送达于张伟」里 span 吞掉介词于（于∈姓，匹配器
        # 把「于+名」拼成整体），替换后介词丢失、句子语义损坏（under-mask
        # 风险的镜像：不是漏脱而是多脱）。守卫：左邻为介词动词（送达/通知/
        # 告知/转交/移交/呈/批/发/给/送/转/递交/提交）或句读/换行 → 剥掉
        # 首字于；句首无左邻保守保留（「于娜，女」类真姓氏名不误伤）。
        _YU_PREP_LEFT = set("达知告交呈批发送转递交")
        # r675：句首于按右邻动词守卫——「于张伟到庭」「于张伟签收」介词读法
        # 剥于；「于张伟，男」真姓氏名、「于张伟诉李四」X诉Y 锚定名、
        # 「于娜，女」2 字保守保留（右邻不在动词集）。
        _YU_VERB_RIGHT = set("到签受交带归往")
        _out = []
        for sp in spans:
            txt = folded.folded[sp.f_start: sp.f_end]
            if (sp.type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME")
                    and len(txt) >= 3 and txt[0] == "于"):
                if sp.f_start > 0:
                    _left = folded.folded[sp.f_start - 1]
                    _prep = (_left in _YU_PREP_LEFT
                             or _left in "。，；：、！？《》\n")
                else:
                    # r675：句首按右邻动词守卫——「于张伟到庭」「于张伟签收」
                    # 介词读法剥于；「于张伟，男」真姓氏名、「于张伟诉李四」X诉Y
                    # 锚定名、「于娜，女」2 字保守保留（右邻不在动词集）。
                    _prep = (len(txt) >= 3
                             and sp.f_end < len(folded.folded)
                             and folded.folded[sp.f_end] in _YU_VERB_RIGHT)
                if _prep:
                    _rs, _re_ = folded.to_raw_span(sp.f_start + 1, sp.f_end)
                    _rtext = folded.raw[_rs:_re_]
                    _value = self._resolve_value(sp.type, txt[1:], mapping,
                                               category=sp.category)
                    if self.cfg.strategy_for(sp.type) == "placeholder":
                        _repl = _value
                    else:
                        _repl = self._rebuild(_rtext, _value)
                    _trimmed = Span(sp.f_start + 1, sp.f_end, sp.type,
                                   txt[1:], _repl, sp.source,
                                   sp.score, sp.category)
                    if not any(not (_trimmed.f_end <= o.f_start
                                   or _trimmed.f_start >= o.f_end)
                               for o in spans if o is not sp):
                        _out.append(_trimmed)
                        continue
            _out.append(sp)
        return _out

    @staticmethod
    def _effective_category(c, text: str) -> str:
        """Span 记录用的实际品类：显式编码优先，PRODUCT 缺省时回填自检结果
        （词典命中的 category 为空，生成器内部自检选池——记录层如实反映）。"""
        cat = getattr(c, "category", "") or ""
        if not cat and c.type == "PRODUCT":
            cat = _product_category_of(text)
        return cat

    def _resolve_value(self, entity_type: str, plain: str, mapping,
                       category: str = "") -> str:
        """按策略解析一条实体的最终替换值（候选与人工补录共用，保证口径一致）。

        * mask 策略：等长遮罩（不看映射值，全局输出格式决策）；
        * surname 策略且为姓名类：公示隐名（多对一、不入映射表），
          非中文姓名回退常规假名；
        * 其余：映射表取/建假名 —— 复核改写后的值、补录自定义值都从这里生效。

        r119：DATE / ID_CARD 在 pseudonym 策略下走生日链感知工厂
        （_birth_aware_generate），保证同一人的假身份证生日段与假出生
        日期一致；已存映射键优先命中映射表，工厂不被调用，行为与旧版
        完全一致（即加载历史映射重跑时既有产物逐字节不变）。
        r488：PRODUCT 的 category 透传给假名工厂（类别保真：农药假名
        仍是农药名）。category 只参与生成，不进映射键——同原文同假名。
        """
        strategy = self.cfg.strategy_for(entity_type)
        if strategy == "mask":
            return self._masked(entity_type, plain)
        if strategy == "placeholder":
            # r473：类型占位符（人名1/地址1/电话1/机构1）。走同一映射表
            # （同原文同占位值、跨文件一致、可还原），仅替换值形态不同。
            # 序号按标签计数（_placeholder_factory），新建时才走工厂。
            return mapping.get_or_create(
                entity_type, plain, self._placeholder_factory(mapping))
        if strategy == "surname" and entity_type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME"):
            hidden = surname_hidden_name(plain)
            if hidden is not None:
                return hidden
        if entity_type in ("DATE", "ID_CARD"):
            self._seed_birth_link_once(mapping)
            return mapping.get_or_create(
                entity_type, plain, self._birth_aware_generate)
        # r006：金额映射键千分位归一——「10000元」与「10,000元」是同一
        # 金额，键不同会生成两个假值（r005 审计 P2：同金额文书内两假值）。
        # 替换值的千分位形态由 find() 的 reapply_thousands 按原文重建，
        # 键归一不影响书写形态。全角逗号一并归一。
        if entity_type == "AMOUNT":
            plain = plain.replace(",", "").replace("，", "")
        # r136：金额公式变换。mask / surname 已在上面提前返回，此处只影响
        # pseudonym 与 per_type 策略；默认关时该分支恒为假、零开销。
        if entity_type == "AMOUNT" and self._formula_plan is not None:
            return mapping.get_or_create(
                entity_type, plain, self._formula_amount_generate)
        if entity_type == "PRODUCT" and category:
            # r488：品类经闭包透传给假名工厂（类别保真）。
            return mapping.get_or_create(
                entity_type, plain,
                lambda t, p, s, _cat=category: self.pseudo.generate(
                    t, p, s, category=_cat))
        # r150：外国人名中文音译名跨译名一致性——同一英文名的不同译名
        # 规范化到同一规范形再生成假名（特朗普/川普 → 同假名）。
        if entity_type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME"):
            from .dictionary import TRANSLIT_CANON
            plain = TRANSLIT_CANON.get(plain, plain)
        return mapping.get_or_create(entity_type, plain, self.pseudo.generate)

    def _rebuild(self, raw_text: str, value: str, entity_type: str = "") -> str:
        """r473：替换串等长重建的统一出口。

        占位符模式**不严格等长**（用户拍板）：占位值（人名1/地址1…）
        原样写入，版式跳动是该模式的显式代价——等长截断会把「人名1」
        截成「人名」，序号语义完全丢失，比版式跳动严重得多。
        其余策略维持按原文空白模式等长重建（版式不变，.doc OLE 结构安全）。
        与 _resolve_value 同用 strategy_for 口径（per_type 混配一致）。
        """
        if entity_type and self.cfg.strategy_for(entity_type) == "placeholder":
            return value
        if not entity_type and self.cfg.strategy == "placeholder":
            return value
        return rebuild_with_blank_pattern(raw_text, value)

    def _placeholder_state(self, mapping) -> dict:
        """r475：取 mapping 的占位计数缓存，entries 变化时自愈重算（O(n) 一次）。

        弱键字典按 mapping 实例隔离——engine 重建/多 mapping 并存不串号；
        snapshot len 与 entries 实际长度不符（外部直写如 review 补录、
        新建写入）即全量重算一次，保证序号与真实条目数同步。
        r483 审计 P2：重算按「占位形态的**去重值数**」而非条目行数——
        r410 人名族跨类型复用（OFFICER_NAME 复用 PERSON 假名）会让同一
        占位值占两行 entries，按行数计数会跳号（人名2 缺失）。
        """
        st = self._placeholder_cache.get(mapping)
        cur = len(mapping.entries)
        if st is None or st[0] != cur:
            seen: Dict[str, set] = {}
            for (t, _k), v in mapping.entries.items():
                lb = placeholder_label(t)
                # 仅计入占位形态值（^标签\d+$）——per_type 混配时假名
                # 值（李洋类）不占占位序号。
                if isinstance(v, str) and v.startswith(lb) \
                        and v[len(lb):].isdigit():
                    seen.setdefault(lb, set()).add(v)
            counts = {lb: len(vs) for lb, vs in seen.items()}
            st = (cur, counts)
            self._placeholder_cache[mapping] = st
        return st[1]

    def _placeholder_factory(self, mapping):
        """r473：占位符工厂（r475 提速：O(1) 计数 + 预测递增）。

        get_or_create 仅在新建键时调用工厂（已有键直接命中返回），
        工厂返回后 mapping 必写一条——故在此**预先递增**缓存计数与
        长度快照，下次调用直接命中 O(1)；若写入未发生（异常路径），
        len 与快照不符会自愈重算，不会串号。
        """

        def _gen(entity_type: str, plain: str, seq: int) -> str:
            label = placeholder_label(entity_type)
            counts = self._placeholder_state(mapping)
            n = counts.get(label, 0) + 1
            counts[label] = n
            st = self._placeholder_cache[mapping]
            self._placeholder_cache[mapping] = (st[0] + 1, counts)
            return f"{label}{n}"

        return _gen

    def _formula_amount_generate(self, entity_type: str, plain: str,
                                 seq: int) -> str:
        """r136 金额映射表工厂：统一系数缩放；失败回退既有逐位假名。

        签名与 ``pseudo.generate`` 一致，可直接交给 ``get_or_create``。
        回退不是静默吞异常——它只是「这一条金额无法在等长约束下表达」，
        依然会产出合法的既有假名，不破坏版式与报告。
        """
        out = self._formula_mod.transform_amount(plain, self._formula_plan)
        if out is not None:
            return out
        return self.pseudo.generate(entity_type, plain, seq)

    # ------------------------------------------------------------ r119 生日链

    def _seed_birth_link_once(self, mapping) -> None:
        """首次使用时从映射表已存的身份证假名回灌注册表（历史映射兼容）。

        --mapping 载入历史表重跑新文件时，新解析的出生日期能对齐到历史
        假身份证的生日段，而不是另起一个假生日。entries 的 key 是已归一
        化串、value 是假名原串，两侧都过 _id_birth_canon 提取；
        假名==原文（异常数据）或解析失败一律跳过。只执行一次（惰性），
        调用点均在 find 串行区内。
        """
        if self._birth_link_seeded:
            return
        self._birth_link_seeded = True
        for (etype, key), value in list(mapping.entries.items()):
            if etype != "ID_CARD":
                continue
            canon_real = _id_birth_canon(key)
            canon_fake = _id_birth_canon(value)
            if canon_real and canon_fake and canon_real != canon_fake:
                self._birth_link.setdefault(canon_real, canon_fake)
                self._birth_link.setdefault(canon_real[:6], canon_fake[:6])

    def _link_id_birthday(self, mapping, plain: str) -> None:
        """登记一个身份证号的真->假生日（find 预链接调用）。

        优先级：映射表已存假名 > 已登记 > 确定性漂移新建。
        映射表里假名与原文生日段相同视为异常（如手动覆写成原号），不登记。
        """
        canon_real = _id_birth_canon(plain)
        if canon_real is None or canon_real in self._birth_link:
            return
        stored = mapping.get("ID_CARD", plain)
        if stored is not None:
            canon_fake = _id_birth_canon(stored)
            if canon_fake is not None and canon_fake != canon_real:
                self._birth_link[canon_real] = canon_fake
                self._birth_link.setdefault(canon_real[:6], canon_fake[:6])
                return
        # 无可用已存假名：确定性漂移。
        # 15 位一代证只能表达 19YY，漂移钳到 1999，使 YY 后缀与联动日期
        # 展示的世纪一致。
        # r364：证件生日确定性已固化（纯 bug 修复无开关）。种子恒为
        # (证件原文, 盐) 的纯函数——原来是 len(mapping.order)+1（映射规模的
        # 函数），跨分片/跨运行规模不同 → 同一人多个互斥号码；年份上界钳到
        # 固定 2025，消除 2056/2098 这类未来出生年。历史映射表已有假名时上面
        # stored 分支直接读回，不受本算法更换影响。
        # r398/r399（协作机复核）+ r400（ZJL 复核）：上界不得随
        # date.today() 变化，否则同一证件跨日得不同假生日，击穿确定性派生。
        from .mapping import _stable_seq
        seed = _stable_seq("ID_CARD", plain,
                           getattr(mapping, "session_salt", ""))
        y_hi = 1999 if len(plain) == 15 else 2025
        linked = _birth_drift_ymd(canon_real, seed, y_hi=y_hi)
        self._birth_link[canon_real] = linked
        self._birth_link.setdefault(canon_real[:6], linked[:6])

    def _birth_aware_generate(self, entity_type: str, plain: str, seq: int) -> str:
        """映射表工厂：DATE / ID_CARD 假名走生日链（签名同 pseudo.generate）。

        DATE：解析出真实生日后查注册表，命中则按原串形态重排假生日（等长）；
        未命中走 pseudo.generate 原路径，再把可解析为合法日历的结果回填
        注册表（回填值与实际展示的假名严格一致；假名与原生日相同则不登记，
        避免身份等同泄漏）。出生年月（无日）作同样查询但不回填——其 legacy
        生成是逐位替换，不保证日历合法，不能作为注册表来源。

        ID_CARD：_id_birth_canon 判出生日段则按注册表假生日段构造假证；
        判不出（非常规号段）回退 pseudo.generate。
        """
        if entity_type == "ID_CARD":
            canon_real = _id_birth_canon(plain)
            if canon_real is None:
                return self.pseudo.generate(entity_type, plain, seq)
            linked = self._birth_link.get(canon_real)
            if linked is None or linked == canon_real:
                y_hi = 1999 if len(plain) == 15 else 2099
                linked = _birth_drift_ymd(canon_real, seq, y_hi=y_hi)
                self._birth_link[canon_real] = linked
                self._birth_link.setdefault(canon_real[:6], linked[:6])
            fake = self.pseudo._fake_id(plain, seq, birth=linked)
            if len(fake) == len(plain) and fake != plain:
                return fake
            return self.pseudo.generate(entity_type, plain, seq)

        # ---- DATE ----
        parts = _parse_date_parts(plain)
        if parts is not None:
            linked = self._birth_link.get(parts.canon)
            if linked is not None:
                out = _format_birth_from_canon(linked, parts)
                if out is not None:
                    return out
            value = self.pseudo.generate(entity_type, plain, seq)
            if self._formula_plan is not None:
                # r136：未命中生日链的**普通**日期统一整年平移。
                # 身份等同优先——命中的出生日期已在上面 return，不受影响。
                # 失败（非法日历 / 位数溢出）回退，下面的回填照常执行，
                # 保证身份证假生日与实际展示的假日期始终一致。
                shifted = self._formula_mod.transform_date(
                    plain, self._formula_plan)
                if shifted is not None:
                    value = shifted
            # 回填：只登记实际展示值能解析为合法日历的情形
            vparts = _parse_date_parts(value)
            if vparts is not None:
                y2, mo2, d2 = vparts.y, vparts.mo, vparts.d
                canon_fake = f"{y2:04d}{mo2:02d}{d2:02d}"
                if (canon_fake != parts.canon
                        and 1 <= mo2 <= 12
                        and 1 <= d2 <= _days_in_month(y2, mo2)):
                    self._birth_link.setdefault(parts.canon, canon_fake)
                    self._birth_link.setdefault(parts.canon[:6], canon_fake[:6])
            return value
        ymp = _parse_date_ym_parts(plain)
        if ymp is not None:
            linked = self._birth_link.get(ymp.canon6)
            if linked is not None:
                out = _format_birth_ym_from_canon(linked[:6], ymp)
                if out is not None:
                    return out
        return self.pseudo.generate(entity_type, plain, seq)

    def _add_manual_spans(self, folded: "FoldedText", mapping,
                          spans: List[Span]) -> None:
        """r104：人工补录漏项——在折叠文本中主动检索补录键的出现位置。

        背景：映射表只在识别器产出候选后被查询，识别器漏掉的实体
        （补录的全部意义）即使写进映射也不会命中。这里对映射表中
        ``manual_keys`` 的每个键，用「允许字符间 0~1 个空白/连字符」的
        精确模式（与识别同精度，不跨行）检索 folded 文本，把未覆盖的
        出现补成 Span。

        语义（填缝隙，安全优先）：
          * 与任一已有 span **位置重叠**的出现一律跳过——该区域已被整体
            替换，再叠加会破坏等长写入；人工未见的部分其实已被自动脱敏
            覆盖（如补录「李四」落在已识别的「李四丰」里）。
          * 补录之间也不重叠（按 (类型, 原文) 字典序先到先得，可复现）。
          * 替换值经 _resolve_value 走同一策略路径；auto 补录（无自定义
            值）由 get_or_create 在命中时自然生成假名，与普通实体同路径。
        """
        from .rules import build_loose_pattern

        covered = [(s.f_start, s.f_end) for s in spans]
        for key in sorted(getattr(mapping, "manual_keys", ())):
            etype, original = key
            if not original:
                continue
            pattern = build_loose_pattern(original, loose=False)
            for m in pattern.finditer(folded.folded):
                if any(not (m.end() <= cs or m.start() >= ce) for cs, ce in covered):
                    continue
                text = folded.folded[m.start(): m.end()]
                plain = strip_separators(text)
                if not plain:
                    continue
                value = self._resolve_value(etype, plain, mapping)
                raw_s, raw_e = folded.to_raw_span(m.start(), m.end())
                raw_text = folded.raw[raw_s:raw_e]
                replacement = self._rebuild(raw_text, value, etype)
                spans.append(
                    Span(m.start(), m.end(), etype, text, replacement, "manual", 1.0)
                )
                covered.append((m.start(), m.end()))
                self.stats[etype] = self.stats.get(etype, 0) + 1
                bucket = self.detected.setdefault(etype, [])
                if len(bucket) < 200:
                    bucket.append((plain, value, "manual", 1.0))

    def _add_known_person_spans(self, folded: "FoldedText", mapping,
                                spans: List[Span]) -> None:
        """r006：案卷级跨文传播——同批文件共享映射表，先处理文件里确认过的
        人名键，在后续文件中漏识别（无角色锚、NER 未召回）时按字面补召。

        背景：r102 起 pipeline 每个输出根（案卷）一份映射表，同案号同假值
        已成立；但「同假值」只对**被识别**的出现生效——B 文里同样的名字
        若识别器漏掉，仍残留明文。这里把映射表中已确认的 PERSON 键做
        字面检索（同文传播的跨文件版），填缝隙语义与人工补录一致。

        安全性：键来自同案卷先处理文件的已确认命中（锚定路/NER/主路），
        同串同人是案卷常态；长名优先排序避免「王刚」吃掉「王刚烈」前缀；
        与已有 span 重叠一律跳过（该区域已整体替换）。仅 PERSON 键、
        长度 ≥2；其他类型（证件/电话等）各有强校验，不在此传播。
        """
        from .rules import build_loose_pattern

        # r534c：covered 用平行数组+bisect——线性 any() 是 O(匹配数²)
        # （合成 150 键 2MB 实测 1.2 万匹配 → 7200 万次比较卡死；
        # bisect 查询 O(log n)）。PERSON 无 contained/del 分支，
        # 平行数组安全（ORG 有 del，保持原线性结构）。
        # r537 审计：spans 此刻含 manual（按键名序）与 blacklist（按模式
        # 序）追加的 span，**位置无序**——bisect 二分要求有序，否则重叠
        # 漏判、known 与 manual/blackspan 重叠双重替换。入口先排序一次。
        _cov = sorted((s.f_start, s.f_end) for s in spans)
        cov_starts = [x[0] for x in _cov]
        cov_ends = [x[1] for x in _cov]
        keys = [(k[1], v) for k, v in mapping.entries.items()
                if k[0] == "PERSON" and len(k[1]) >= 2]
        # 长名优先：先让「王刚烈」占位，短键「王刚」因重叠被跳过
        keys.sort(key=lambda kv: (-len(kv[0]), kv[0]))
        # r534c：pattern 缓存（与 ORG 路径 r013 同款——PERSON 路径漏了
        # 缓存，王玉勇 7.26MB doc 实测栈采样 5/9 落在本函数的
        # build_loose_pattern 现场编译）+ 首 2 字快筛——键前 2 字不在
        # 文本中直接跳过 finditer（str.in 是 C 级子串搜索，比正则扫描
        # 快百倍），把逐键全文正则扫描从 O(键数×文本) 压到 O(出现键数×
        # 文本)。中文人名前 2 字（姓+名首字）区分度高，快筛有效。
        cache = self._known_key_patterns
        for original, _fake in keys:
            if original[:2] not in folded.folded:
                continue
            pattern = cache.get(original)
            if pattern is None:
                pattern = build_loose_pattern(original, loose=False)
                cache[original] = pattern
            for m in pattern.finditer(folded.folded):
                s0, e0 = m.start(), m.end()
                i = bisect_right(cov_starts, s0) - 1
                if i >= 0 and cov_ends[i] > s0:
                    continue
                j = i + 1
                if j < len(cov_starts) and cov_starts[j] < e0:
                    continue
                text = folded.folded[s0:e0]
                plain = strip_separators(text)
                if not plain:
                    continue
                value = self._resolve_value("PERSON", plain, mapping)
                raw_s, raw_e = folded.to_raw_span(s0, e0)
                raw_text = folded.raw[raw_s:raw_e]
                replacement = self._rebuild(raw_text, value, "PERSON")
                spans.append(
                    Span(s0, e0, "PERSON", text, replacement,
                         "known", 1.0)
                )
                pos = bisect_left(cov_starts, s0)
                cov_starts.insert(pos, s0)
                cov_ends.insert(pos, e0)
                self.stats["PERSON"] = self.stats.get("PERSON", 0) + 1
                bucket = self.detected.setdefault("PERSON", [])
                if len(bucket) < 200:
                    bucket.append((plain, value, "known", 1.0))

    def _add_known_org_spans(self, folded: "FoldedText", mapping,
                             spans: List[Span]) -> None:
        """r013：已知 ORG/ADDRESS 键字面召回——长实体识别边界不稳定的兜底。

        背景：案卷级共享映射表后，超长机构名/地址（如 22 字
        「肥料登记证专项执法检查中发现蓬莱市小门家镇玉君化肥店」）在
        建键文件中被整体识别替换，在后续文件同串却可能被 ADDRESS 认走
        中段 11 字（「查中发现蓬莱市小门家镇」）——部分替换后首尾残留
        源明文（r013 邢金臣 4 文件 fail-closed 拒产实测）。

        做法：映射表中已有 ORG/ADDRESS 键（≥4 字）按字面检索（允许字符
        间 0~1 空白/连字符，与 manual 同精度），长键优先。与已有 span 的
        关系分三档：
          * 召回区间**完全包含**已有 span → 移除被包含者（整体键优先于
            局部误切；被包含 span 尚未写盘，移除安全）；
          * 部分重叠 → 跳过（保守，不与相邻实体抢地盘）；
          * 无重叠 → 正常补召。
        替换值走 _resolve_value 同路径（命中已有键即得既有假值，同串同假）。

        安全性：键来自本卷已确认命中（识别器建键），字面同串同实体是
        案卷常态；长键优先避免「蓬莱支行」吃掉「恒丰银行蓬莱支行」；
        仅 ORG/ADDRESS（这两类超长边界不稳定实证在案），证件/电话等
        强校验类型不在此传播。
        """
        from .rules import build_loose_pattern

        covered = [(s.f_start, s.f_end) for s in spans]
        # r951 压测：重叠/包含查询排序加速。covered 与 spans 平行（删除
        # 同步），另维护按起点排序的视图（_ov_starts/_ov_ends/_ov_cidx，
        # _ov_cidx 指回 covered 下标）。covered 无重叠（仲裁后 span 本就
        # 无重叠；追加路径先查重叠）时区间端点随起点单调，包含/重叠查询
        # 可二分化；一旦出现重叠（包含分支补召可能部分压到别的 span）置
        # _ov_dirty 单向退回线性扫描——语义与原线性扫描逐位一致。
        # r534c 首 2 字快筛之后本函数仍是 dense 文档最大热点（J951 压测
        # 实测占引擎 80%：any() 生成器 358 万次恢复 + m.start/end 1080 万
        # 次调用，O(匹配数×covered 数) 平方复杂度）。
        _ov_order = sorted(range(len(covered)), key=lambda _i: covered[_i])
        _ov_starts = [covered[_i][0] for _i in _ov_order]
        _ov_ends = [covered[_i][1] for _i in _ov_order]
        _ov_cidx = list(_ov_order)
        _ov_dirty = any(_ov_ends[_j] > _ov_ends[_j + 1]
                        or _ov_starts[_j + 1] < _ov_ends[_j]
                        for _j in range(len(_ov_starts) - 1))
        # r013：类型范围从 ORG/ADDRESS 扩展到全部长键——AMOUNT「160元」、
        # DATE「2023年8月30日」、长数字单号等识别漏网之鱼同样需要字面
        # 召回（rescan 的源值字面检索会报、替换层必须能补）。CASE_NO 走
        # 主识别（含连字符形态分隔符骨架重建）、PERSON 走 r006 传播，
        # 均排除防双召回冲突。
        # r500：3 字 ORG/ADDRESS 键放行——NER 软识别建的 3 字地址键
        # （实测「青龙山」型，纯中文 zz 形态）主规则按上下文时中时不中，
        # 残留出现原先无任何层补召（自检 residual 实证：杨正朋卷 2 文件
        # 同串泄漏）。4 字门槛对 CJK 短键过严：中文无词界、3 字专名误召
        # 面小，且 contained/overlap 守卫原样生效。
        # r505：降至 2 字——r504 两案实测 2 字 ADDRESS 键（纯中文，
        # 假名同在）各残留 1 处原样未动出现；三案卷实测 2 字召回精准
        # firing（各 +1/+2 span 恰在泄漏位，suspect 清零，无 3 字键案卷
        # 零变化），新增 span 上下文为数字邻接道路名形态，未见误召进
        # 人名形态。PERSON 仍排除（r006 传播负责），CASE_NO 仍排除。
        # r517：AMOUNT 降至 3 字——r516 佳果缘卷 4 文件实测 3 字 AMOUNT
        # 键（「壹佰元」型中文大写）残留无补召（AMOUNT 原门槛 ≥4 未随
        # r501/r505 下调）。数字键有 ASCII 边界守卫防「500」在「1500」
        # 中间误召；中文大写 3 字（壹佰元）专名性强、误召面小。
        keys = [(k[1], k[0]) for k, v in mapping.entries.items()
                if k[0] not in ("CASE_NO", "PERSON")
                and (len(k[1]) >= 4
                     or (len(k[1]) >= 3 and k[0] in ("ORG", "ADDRESS", "AMOUNT"))
                     or (len(k[1]) >= 2 and k[0] in ("ORG", "ADDRESS")))
                # r016：括号不成对的 ORG 键不召回（污染键，见
                # _org_fragment_chunk 同款守卫）
                and not (k[0] == "ORG"
                         and (k[1].count("(") != k[1].count(")")
                              or k[1].count("（") != k[1].count("）")))]
        # 长键优先：先让超长 key 占位，短键因重叠被跳过
        keys.sort(key=lambda kv: (-len(kv[0]), kv[0]))
        # r013：pattern 缓存——find 逐 run 调用本函数，大文件数千 run ×
        # 193 键的 build_loose_pattern 现场编译曾把单文件卡到超时
        # （02封廷业 实测）。pattern 只依赖键文本，实例级缓存一次编译。
        # r534c：首 2 字快筛——键前 2 字不在文本中直接跳过 finditer
        # （str.in 是 C 级子串搜索），把逐键全文正则扫描从
        # O(键数×文本) 压到 O(出现键数×文本)。王玉勇 7.26MB doc
        # 实测 60 分钟跑不完，栈采样 5/9 落在 known 召回路径。
        cache = self._known_key_patterns
        for original, etype in keys:
            if original[:2] not in folded.folded:
                continue
            pattern = cache.get(original)
            if pattern is None:
                pattern = build_loose_pattern(original, loose=False)
                cache[original] = pattern
            _c0, _c1 = original[0], original[-1]
            # r013：边界守卫——键首/尾是 ASCII 字母数字时，匹配处的外侧
            # 邻字不得也是字母数字，防「15060899094」在长号中间、「1978.10.28」
            # 在版本号「v1978.10.28」中间被召回（r410 版本号守卫只护识别器，
            # 召回是字面检索必须自带）。CJK 键无此约束（中文无词界）。
            _edge_l = _c0.isascii() and _c0.isalnum()
            _edge_r = _c1.isascii() and _c1.isalnum()
            _ff = folded.folded
            _ff_len = len(_ff)
            for m in pattern.finditer(_ff):
                ms = m.start()
                me = m.end()
                if _edge_l and ms > 0:
                    _nb = _ff[ms - 1]
                    if _nb.isascii() and _nb.isalnum():
                        continue
                if _edge_r and me < _ff_len:
                    _nb = _ff[me]
                    if _nb.isascii() and _nb.isalnum():
                        continue
                # r523：数字延续守卫（与 output_audit._boundary_hit 同款）——
                # 键缘为数字时，外侧「.数字」/「数字.」是同一长数字串的
                # 延续（版本号/构建号「2052-12.1.0」折叠后与金额键
                # 「205212.1」前缀碰撞），不得召回替换（会改坏原串）。
                if (_edge_l and _c0.isdigit() and ms >= 2
                        and _ff[ms - 1] == "."
                        and _ff[ms - 2].isdigit()):
                    continue
                if (_edge_r and _c1.isdigit()
                        and me + 1 < _ff_len
                        and _ff[me] == "."
                        and _ff[me + 1].isdigit()):
                    continue
                # r951：包含/重叠查询——covered 排序视图二分；_ov_dirty
                #（covered 出现重叠，无重叠不变量破坏）时退回线性扫描。
                # 无重叠不变量下端点随起点单调：包含=起点二分∩终点二分，
                # 重叠=前缀最大终点>ms。语义与原线性扫描逐位一致。
                contained = None
                _p = bisect_left(_ov_starts, me)
                if _p == 0:
                    pass  # 无 cs < me → 包含与重叠皆空，直接补召
                elif not _ov_dirty:
                    _lo = bisect_right(_ov_starts, ms)
                    _hi = min(_p, bisect_left(_ov_ends, me))
                    if _lo < _hi:
                        contained = [_ov_cidx[_j] for _j in range(_lo, _hi)]
                    elif _ov_ends[_p - 1] > ms:
                        continue
                else:
                    contained = [i for i, (cs, ce) in enumerate(covered)
                                 if ms < cs and ce < me]
                    if not contained:
                        _ov_hit = False
                        for cs, ce in covered:
                            if not (me <= cs or ms >= ce):
                                _ov_hit = True
                                break
                        if _ov_hit:
                            continue
                if contained:
                    # 整体键覆盖局部误切：移除被严格包含的已有 span
                    # （等区间不算包含——主识别已覆盖该区间，召回重加会
                    # 双计 stats/detected、且绕过主循环的分隔符骨架重建，
                    # r013 电话/身份证/黑名单用例实测）。
                    for i in sorted(set(contained), reverse=True):
                        removed = spans[i]
                        del spans[i]
                        del covered[i]
                        # r013：撤销主循环已记的 stats/detected——被覆盖的
                        # 局部 span 不再替换，报表不得残留其计数。plain
                        # 口径与主循环逐字一致（DATE strip_blanks、数字类
                        # 中文数字归一）。
                        _pr = (strip_blanks(removed.text)
                               if removed.type == "DATE"
                               else strip_separators(removed.text))
                        if removed.type in _NUMERIC_TYPES:
                            _pr = cn_digits_to_arabic(_pr)
                        self.stats[removed.type] = max(
                            0, self.stats.get(removed.type, 0) - 1)
                        bucket = self.detected.get(removed.type)
                        if bucket:
                            try:
                                bucket.remove((
                                    _pr,
                                    self._resolve_value(
                                        removed.type, _pr, mapping),
                                    removed.source, removed.score))
                            except ValueError:
                                pass
                    # r951：删除后 covered 下标整体移位，排序视图重建
                    _ov_order = sorted(range(len(covered)),
                                       key=lambda _i: covered[_i])
                    _ov_starts = [covered[_i][0] for _i in _ov_order]
                    _ov_ends = [covered[_i][1] for _i in _ov_order]
                    _ov_cidx = list(_ov_order)
                    _ov_dirty = any(_ov_ends[_j] > _ov_ends[_j + 1]
                                    or _ov_starts[_j + 1] < _ov_ends[_j]
                                    for _j in range(len(_ov_starts) - 1))
                text = _ff[ms: me]
                plain = strip_separators(text)
                if not plain:
                    continue
                value = self._resolve_value(etype, plain, mapping)
                raw_s, raw_e = folded.to_raw_span(ms, me)
                raw_text = folded.raw[raw_s:raw_e]
                replacement = self._rebuild(raw_text, value, etype)
                spans.append(
                    Span(ms, me, etype, text, replacement,
                         "known", 1.0)
                )
                covered.append((ms, me))
                _pos = bisect_right(_ov_starts, ms)
                _ov_starts.insert(_pos, ms)
                _ov_ends.insert(_pos, me)
                _ov_cidx.insert(_pos, len(covered) - 1)
                if not _ov_dirty and (
                        (_pos > 0 and _ov_ends[_pos - 1] > ms)
                        or (_pos + 1 < len(_ov_starts)
                            and _ov_starts[_pos + 1] < me)):
                    _ov_dirty = True
                self.stats[etype] = self.stats.get(etype, 0) + 1
                bucket = self.detected.setdefault(etype, [])
                if len(bucket) < 200:
                    bucket.append((plain, value, "known", 1.0))

        # J761c（2026-12-09 J766 batch-06 实证）：跨行已知键补召——换行
        # 把 ORG/ADDRESS 键拆到两行（表格窄列逐字换行或段落换行行尾行首
        # 拆分，如「深\n圳市税务局」），folded 换行硬边界（r016 防误连）
        # 致主路径 pattern 漏匹配，产物原文保留、审计报真残留。与 J762
        # 跨行人名同范式：去换行视图跑同一 pattern，坐标映射回原 folded。
        # 门控（J761c 三次修订）：性能-覆盖权衡。全键视图跑吞吐 10.2
        # KB/s（<12 阈值，压测实测）；收敛到**仅 2 字键**——三轮噪声
        # 抽样（J764/J765/J766）跨行拆键实证均为 2 字形态（「深圳」），
        # 3+ 字键跨行拆分零案例；2 字键数量少（通常 <20），视图 finditer
        # 成本约为全键的十分之一。3+ 字键跨行拆分留待后续审计报出再扩
        # （与 J762 门控演进同策略）。视图补召自带「原文区间含换行」
        # 守卫，连续命中跳过、只补跨行，正确性不依赖门控。
        if "\n" in folded.folded:
            _view_keys = [(o, t) for o, t in keys if len(o) == 2]
        else:
            _view_keys = []
        if _view_keys:
            _v_chars, _v_pos = [], []
            for _i, _ch in enumerate(folded.folded):
                if _ch in "\r\n":
                    continue
                _v_chars.append(_ch)
                _v_pos.append(_i)
            _v_norm = "".join(_v_chars)
            for original, etype in _view_keys:
                if original not in _v_norm:
                    continue  # C 级快筛：视图中无此键，省掉 regex finditer
                pattern = cache.get(original)
                if pattern is None:
                    pattern = build_loose_pattern(original, loose=False)
                    cache[original] = pattern
                for m in pattern.finditer(_v_norm):
                    s = _v_pos[m.start()]
                    e = _v_pos[m.end() - 1] + 1
                    if "\n" not in folded.folded[s:e]:
                        continue  # 普通形态主路径已覆盖
                    # r951：重叠查询排序二分（同主循环口径，dirty 回退线性）
                    _p = bisect_left(_ov_starts, e)
                    if _p > 0:
                        if not _ov_dirty:
                            if _ov_ends[_p - 1] > s:
                                continue
                        else:
                            _ov_hit = False
                            for cs, ce in covered:
                                if not (e <= cs or s >= ce):
                                    _ov_hit = True
                                    break
                            if _ov_hit:
                                continue  # 与既有 span 重叠跳过
                    text = folded.folded[s:e]
                    plain = strip_separators(text)
                    if not plain:
                        continue
                    value = self._resolve_value(etype, plain, mapping)
                    raw_s, raw_e = folded.to_raw_span(s, e)
                    raw_text = folded.raw[raw_s:raw_e]
                    replacement = self._rebuild(raw_text, value, etype)
                    spans.append(
                        Span(s, e, etype, text, replacement, "known", 1.0))
                    covered.append((s, e))
                    _pos = bisect_right(_ov_starts, s)
                    _ov_starts.insert(_pos, s)
                    _ov_ends.insert(_pos, e)
                    _ov_cidx.insert(_pos, len(covered) - 1)
                    if not _ov_dirty and (
                            (_pos > 0 and _ov_ends[_pos - 1] > s)
                            or (_pos + 1 < len(_ov_starts)
                                and _ov_starts[_pos + 1] < e)):
                        _ov_dirty = True
                    self.stats[etype] = self.stats.get(etype, 0) + 1
                    bucket = self.detected.setdefault(etype, [])
                    if len(bucket) < 200:
                        bucket.append((plain, value, "known", 1.0))

    def _index_org_fragments(self, mapping) -> None:
        """r015：增量索引映射表中新增 ORG/ADDRESS 键的字号 chunk。

        引擎每案卷新建、映射表随文件处理单调增长（get_or_create 只增），
        索引按键文本去重后只补新键——.doc 逐 run 调 find 时全量重建是
        r013 同款超时陷阱（数千 run × 数百键）。假名片段按键内偏移切自
        映射值（r198 等长 + r390 结构对齐保证 chunk[x]↔value[off+x]）。
        ADDRESS 键一并索引：地理前缀机制下同一门店可能被仲裁成 ADDRESS
        （「烟台市蓬莱区春意超市」实测两态），纯地址键经区划扫描剥空后
        无 chunk、门牌号片段被 ≥2 汉字守卫挡下，不会误召。
        """
        # 映射表对象身份检查：引擎若被复用到新映射（测试/deepcopy/load），
        # 旧索引残留会让同片段命中两个映射的 chunk、被歧义守卫误杀——
        # 换表即重建（真实管线每案新引擎+新映射，此处只作防御）。
        if getattr(self, "_frag_mapping", None) is not mapping:
            self._frag_mapping = mapping
            self._frag_index = {}
            self._frag_indexed = set()
        for k, v in mapping.entries.items():
            if k[0] not in ("ORG", "ADDRESS") or k[1] in self._frag_indexed:
                continue
            self._frag_indexed.add(k[1])
            if len(k[1]) < 4 or len(v) != len(k[1]):
                continue
            ext = _org_fragment_chunk(k[1])
            if ext is None:
                continue
            chunk, off = ext
            fake = v[off:off + len(chunk)]
            for j in range(len(chunk) - 1):
                self._frag_index.setdefault(
                    chunk[j:j + 2], []).append((chunk, fake, j))

    def _add_org_fragment_spans(self, folded: "FoldedText", mapping,
                                spans: List[Span]) -> None:
        """r015：裸字号召回——ORG 键字号 chunk 的 LCS 子串补召（r012 P1）。

        背景：全称「烟台烟百商贸有限公司」被 ORG 规则整体脱敏后，对话里
        无后缀的裸字号「烟百」（『包场给烟百经营』）不在词典、规则层认不
        出，正文残留明文；同批不一致（r012 审计 烟百/同爱/春意/政华化肥
        四案实测）。全称召回（_add_known_org_spans）只认完整键，截断形态
        （「对烟台市蓬莱区春意」「蓬莱市小门家镇政华化肥」）同样漏。

        做法：映射表 ORG 键提取字号 chunk（剥区划前缀+机构后缀+脏键过滤，
        见 _org_fragment_chunk），chunk 的 2-gram 建索引，正文逐位匹配后
        向两侧扩展成最长公共子串（LCS，≥2 字），按 chunk 在键内偏移取
        对应假名片段作替换值——与 r007 文件名回收（_mapping_recall_segment）
        同机制、换到正文层。片段守卫五道：
          * 歧义跳过——同段被多个 chunk 命中且假名片段不一致（「肥料」类
            通用词散布多键）；
          * 黑名单——行业词/机构后缀/区划名/超常用词不作片段（正文普通
            叙述的「化肥」「超市」「烟台」不随字号误脱）；
          * 纯 ASCII/数字片段不召回（无 CJK 的片段交给识别器与边界守卫）；
          * 假名片段与原文同形时跳过（无变化不记 span）；
          * 与已有 span 重叠一律跳过（填缝隙语义，全称召回优先）。
        应用按片段长度降序、互不重叠（长片段优先，双字号文件名 r462 同款）。

        安全性：chunk 只来自本卷已确认建键的 ORG（识别器产出），字号在
        同卷指同一主体是案卷常态；假名片段取自同一映射值的对齐切片，
        跨文件同源同假值。过度方向（春意类常用词恰为字号时被一并脱敏）
        是保守方向，与 under-mask 相比可接受。
        """
        self._index_org_fragments(mapping)
        if not self._frag_index:
            return
        covered = [(s.f_start, s.f_end) for s in spans]
        text = folded.folded
        n = len(text)
        # 每个正文片段区间 → 候选假名片段集合（唯一性滤通用词，r007 同款）
        span_reps: Dict[Tuple[int, int], set] = {}
        for i in range(n - 1):
            hits = self._frag_index.get(text[i:i + 2])
            if not hits:
                continue
            for chunk, fake, off in hits:
                a, b = i, off
                while a > 0 and b > 0 and text[a - 1] == chunk[b - 1]:
                    a -= 1
                    b -= 1
                c, d = i + 2, off + 2
                while c < n and d < len(chunk) and text[c] == chunk[d]:
                    c += 1
                    d += 1
                span_reps.setdefault((a, c), set()).add(fake[b:d])
        if not span_reps:
            return
        applied: List[Tuple[int, int, str]] = []
        for (a, c), reps in sorted(span_reps.items(),
                                   key=lambda kv: -(kv[0][1] - kv[0][0])):
            if len(reps) != 1:
                continue
            rep = next(iter(reps))
            frag = text[a:c]
            if rep == frag or frag in _ORG_FRAG_BLOCK:
                continue
            # ≥2 汉字：挡门牌号/型号片段（「262号」「3M」），见
            # _org_fragment_chunk 同款守卫
            if sum(1 for ch in frag if "一" <= ch <= "鿿") < 2:
                continue
            if any(a < ce and c > cs for cs, ce in covered):
                continue
            if any(a < cc and ac < c for ac, cc, _ in applied):
                continue
            applied.append((a, c, rep))
        for a, c, rep in applied:
            raw_s, raw_e = folded.to_raw_span(a, c)
            raw_text = folded.raw[raw_s:raw_e]
            replacement = self._rebuild(raw_text, rep, "ORG")
            spans.append(
                Span(a, c, "ORG", text[a:c], replacement, "known", 1.0)
            )
            self.stats["ORG"] = self.stats.get("ORG", 0) + 1
            bucket = self.detected.setdefault("ORG", [])
            if len(bucket) < 200:
                bucket.append((text[a:c], rep, "known", 1.0))

    def _add_security_code_spans(self, folded: "FoldedText", mapping,
                                 spans: List[Span]) -> None:
        """r432：证券代码联动脱敏（口径 C，用户选定）。

        激活条件（二选一）：
        * 显式开启——SECURITY_CODE 进了 cfg.enabled（GUI 勾选/配置文件），
          全量识别（口径 A）；
        * 联动——映射表已有 ORG 键（本卷已有公司名被脱敏，含同批先处理
          文件建立的）。公司名脱了而公开证券代码留着，拿代码一查行情
          即可反查公司，伪名化失效；纯行情文本（无公司名脱敏）保留，
          避免「公开标识过度脱敏」。

        识别范围：带交易所后缀形态无条件；可转债 11/12 段需债券语境词；
        段位裸码（60/00/30/68/43/83/87 开头）仅联动/显式模式使用。

        键归一：映射键取 6 位核心（「600000.SH」与「600000」同键同假值）；
        假值保持段位前缀，替换时按原文形态（后缀/前缀）原样回填。

        时序语义：单遍流水线——若本卷首份文件只有代码没有公司名，该份
        不联动（与 _add_known_person_spans 的单遍语义一致，极端场景
        由复核兜底）。
        """
        explicit = "SECURITY_CODE" in self.cfg.enabled
        if not explicit and not any(k[0] == "ORG" for k in mapping.entries):
            return
        covered = [(s.f_start, s.f_end) for s in spans]
        text = folded.folded

        def _emit(m, core: str) -> None:
            if any(not (m.end() <= cs or m.start() >= ce)
                   for cs, ce in covered):
                return
            value = self._resolve_value("SECURITY_CODE", core, mapping)
            raw_s, raw_e = folded.to_raw_span(m.start(), m.end())
            raw_text = folded.raw[raw_s:raw_e]
            if core in raw_text:
                replacement = raw_text.replace(core, value)
            else:
                # 理论兜底：核心不在原文（异常归一），等长遮罩绝不留原文
                replacement = PseudonymGenerator._fit("", len(raw_text))
            spans.append(
                Span(m.start(), m.end(), "SECURITY_CODE", m.group(0),
                     replacement, "security", 0.9)
            )
            covered.append((m.start(), m.end()))
            self.stats["SECURITY_CODE"] = self.stats.get("SECURITY_CODE", 0) + 1
            bucket = self.detected.setdefault("SECURITY_CODE", [])
            if len(bucket) < 200:
                bucket.append((core, value, "security", 0.9))

        # ① 带交易所后缀形态（无条件）
        for m in RE_SECURITY_CODE_SUFFIXED.finditer(text):
            core = m.group(1) or m.group(2)
            _emit(m, core)
        # ② 可转债：需债券语境词在近邻 ±8 字
        for m in RE_SECURITY_CODE_BOND.finditer(text):
            ctx = text[max(0, m.start() - 8): m.end() + 8]
            if any(w in ctx for w in _BOND_CONTEXT_WORDS):
                _emit(m, m.group(0))
        # ③ 段位裸码（仅联动/显式模式——方法入口已把关）
        for m in RE_SECURITY_CODE_BARE.finditer(text):
            _emit(m, m.group(0))

    def _add_alias_spans(self, folded: "FoldedText", mapping,
                         spans: List[Span]) -> None:
        """r486 审计 P1：「以下简称X」括号内简称确定性补召。

        背景（r486 地址数据案卷）：NER 对「(以下简称北部资产)」括注简称
        的识别不稳定——同批有的简称走了 r456 归并（假名尾段），有的原文
        保留，形成「假全称+真简称」错配行（重识别线索）。

        语义（填缝隙，与 blacklist/manual 完全一致）：
          * 正则匹配「以下简称」后紧邻的 2-12 字非标点串（含引号形态）；
          * 与任一已有 span 位置重叠的出现跳过（该区域已被整体替换）；
          * 简称按 ORG 走 _resolve_value——r456 归并自动生效（简称与全称
            同 chunk 同假名），读者看到「假全称(以下简称假简称)」前后一致。
        """
        if not hasattr(self, "_alias_re"):
            self._alias_re = re.compile(
                r"以下简称[\s\x00]*[「『\"']?([一-鿿]{2,12})[」』\"']?")
        covered = [(s.f_start, s.f_end) for s in spans]
        for m in self._alias_re.finditer(folded.folded):
            s, e = m.start(1), m.end(1)
            if any(not (e <= cs or s >= ce) for cs, ce in covered):
                continue
            plain = m.group(1)
            if not plain or plain in _ORG_FRAG_BLOCK:
                continue
            value = self._resolve_value("ORG", plain, mapping)
            raw_s, raw_e = folded.to_raw_span(s, e)
            raw_text = folded.raw[raw_s: raw_e]
            replacement = self._rebuild(raw_text, value, "ORG")
            spans.append(
                Span(s, e, "ORG", plain, replacement, "alias", 1.0))
            covered.append((s, e))
            self.stats["ORG"] = self.stats.get("ORG", 0) + 1
            bucket = self.detected.setdefault("ORG", [])
            if len(bucket) < 200:
                bucket.append((plain, value, "alias", 1.0))

    def _add_blacklist_spans(self, folded: "FoldedText", mapping,
                             spans: List[Span]) -> None:
        """r107：强制脱敏词库（黑名单）——在折叠文本中补上词库命中的出现。

        背景：词库里的词是用户**事前**指定必脱的（与 r104 补录的「事后
        纠错」互补）。识别器可能完全没见过这些词（如本地项目代号、
        特定单位简称），若只靠识别则永远不会被覆盖。

        语义（填缝隙，与人工补录完全一致，安全优先）：
          * 与任一已有 span **位置重叠**的出现一律跳过——该区域已被整体
            替换，再叠加会破坏等长写入；被覆盖的部分其实已被自动脱敏。
          * 全部词编译成**单个**交替正则、一次 finditer 扫描（长词优先，
            避免「张三」吃掉「张三丰」的前缀），默认空词表时本方法不进入。
          * 命中统一记 CUSTOM（强制脱敏词），替换值经 _resolve_value 走
            同一策略路径（pseudonym 下为通用等长遮罩）。
          * 黑名单还在 _allowed 中优先于白名单豁免（见该方法）。
        """
        if self._blacklist_re is None:
            self._blacklist_re = wordlist.build_pattern(self._blacklist_all)
        pattern = self._blacklist_re
        if pattern is None:
            return
        covered = [(s.f_start, s.f_end) for s in spans]
        for m in pattern.finditer(folded.folded):
            if any(not (m.end() <= cs or m.start() >= ce) for cs, ce in covered):
                continue
            text = folded.folded[m.start(): m.end()]
            plain = strip_separators(text)
            if not plain:
                continue
            value = self._resolve_value("CUSTOM", plain, mapping)
            raw_s, raw_e = folded.to_raw_span(m.start(), m.end())
            raw_text = folded.raw[raw_s: raw_e]
            replacement = self._rebuild(raw_text, value, "CUSTOM")
            spans.append(
                Span(m.start(), m.end(), "CUSTOM", text, replacement,
                     "blacklist", 1.0)
            )
            covered.append((m.start(), m.end()))
            self.stats["CUSTOM"] = self.stats.get("CUSTOM", 0) + 1
            bucket = self.detected.setdefault("CUSTOM", [])
            if len(bucket) < 200:
                bucket.append((plain, value, "blacklist", 1.0))

    def _masked(self, entity_type: str, plain: str) -> str:
        """等长遮罩：头尾保留位数按类型配置（执法证号为 0/0，整串全遮）。"""
        head, tail = self.cfg.keep(entity_type)
        n = len(plain)
        h = max(0, min(head, n - tail))
        t = max(0, min(tail, n - h))
        mid = self.cfg.mask_char * max(0, n - h - t)
        return plain[:h] + mid + (plain[n - t:] if t else "")

    def _add_custom_pattern_spans(self, folded: FoldedText, cfg, mapping,
                                  spans: List[Span]) -> None:
        """r543：用户自定义正则补召（J-0248，补漏模式）。

        背景：识别器与全部补召层（manual/blacklist/known/fragment/alias/
        security）都覆盖不到的形态（用户领域特有的编号、代号、行文惯例），
        允许用户在 config.json 的 custom_patterns 里自写正则兜底。调研
        先例：wrannaman custom_rules、chandika custom_scanners+
        exclude_spans——「用户规则与主路重叠时让位」是成熟语义。

        语义（与 blacklist 同构，安全优先）：
          * 在折叠文本上 finditer；与任一已有 span 位置重叠的出现一律
            跳过——该区域已被整体替换，再叠加会破坏等长写入；
          * 命中统一记 CUSTOM，替换值经 _resolve_value 走同一策略路径
            （pseudonym 下为通用等长遮罩），同原文同假名、可还原；
          * 空匹配（零宽断言）跳过防死循环；enabled=False 的规则不跑；
          * pattern 由 config.load_config 入库时 compile 校验，非法条目
            已整条丢弃；本方法只做缓存编译（.doc 数千 run 免重复编译）。
          * 默认空列表 → 本方法不进入，引擎行为零变化。
        """
        items = getattr(cfg, "custom_patterns", None) or []
        if not items:
            return
        cache = self._custom_pattern_cache
        covered = [(s.f_start, s.f_end) for s in spans]
        for item in items:
            if not item.get("enabled", True):
                continue
            pattern_str = item.get("pattern") or ""
            pattern = cache.get(pattern_str)
            if pattern is None:
                try:
                    pattern = re.compile(pattern_str)
                except re.error:
                    # load_config 已过滤；此处防御运行期被直接改 cfg
                    continue
                # r613：防御运行期绕过 config 直改 cfg 的嵌套量词规则
                # （标准 re 无 timeout，运行期挂死代价远高于入库时拒绝）。
                from .regex_guard import has_nested_repeat
                if has_nested_repeat(pattern_str):
                    continue
                cache[pattern_str] = pattern
            rule_name = item.get("name") or "自定义规则"
            for m in pattern.finditer(folded.folded):
                s0, e0 = m.start(), m.end()
                if e0 <= s0:
                    continue  # 空匹配（零宽断言）跳过
                if any(not (e0 <= cs or s0 >= ce) for cs, ce in covered):
                    continue  # 重叠让位：主路/补召优先，自定义只补漏
                text = folded.folded[s0:e0]
                plain = strip_separators(text)
                if not plain:
                    continue
                value = self._resolve_value("CUSTOM", plain, mapping)
                raw_s, raw_e = folded.to_raw_span(s0, e0)
                raw_text = folded.raw[raw_s:raw_e]
                replacement = self._rebuild(raw_text, value, "CUSTOM")
                spans.append(
                    Span(s0, e0, "CUSTOM", text, replacement,
                         "custom", 1.0)
                )
                covered.append((s0, e0))
                self.stats["CUSTOM"] = self.stats.get("CUSTOM", 0) + 1
                bucket = self.detected.setdefault("CUSTOM", [])
                if len(bucket) < 200:
                    bucket.append((plain, value, "custom:" + rule_name, 1.0))


# ---------------------------------------------------------------- 应用替换


def apply_spans_to_chars(folded: FoldedText, spans: Sequence[Span], chars: List[str],
                         pad_equal_length: bool = True) -> int:
    """
    把 spans 的替换串写进 chars（原文的字符数组），返回替换个数。
    等长写入，chars 长度不变；调用方无需重新计算分段。

    r473：pad_equal_length=False 时（占位符模式）替换串不等长——
    倒序写入保证前面 span 的坐标不受影响，chars 总长度自然变化，
    由调用方（ooxml 整块写回 / txt join）适配；其他模式保持等长
    兜底重建（r95 防御不变）。
    """
    count = 0
    for span in sorted(spans, key=lambda s: s.f_start, reverse=True):
        rs, re_ = folded.to_raw_span(span.f_start, span.f_end)
        if rs >= re_ or re_ > len(chars):
            continue
        new = span.replacement
        if len(new) != (re_ - rs):
            if not pad_equal_length:
                # r473：占位值原样写入（人名1/地址1…），序号语义优先
                chars[rs:re_] = list(new)
                count += 1
                continue
            # 兜底：按原始片段的空白模式重新适配一次
            new = rebuild_with_blank_pattern(
                "".join(chars[rs:re_]), "".join(ch for ch in new if not is_blank(ch))
            )
        chars[rs:re_] = list(new)
        count += 1
    return count
