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
import hashlib
import re
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date  # noqa: F401 — 测试 r398 猴补丁 engine.date
from typing import Dict, List, Optional, Sequence, Tuple
import zlib

from .config import RedactConfig, placeholder_label
from .dictionary import (
    ADDR_TAIL,
    ADMIN_LEVELS,
    CASE_PROC_CHARS,
    COMPOUND_SURNAMES,
    DEFAULT_WHITELIST,
    FAKE_SURNAMES,
    GIVEN_CHARS_1,
    NAME_DOT,
    ORG_SUFFIXES,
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
from .rules import (is_plausible_person_name, make_id_region_code,
                    RE_SECURITY_CODE_BARE, RE_SECURITY_CODE_BOND,
                    RE_SECURITY_CODE_SUFFIXED, _BOND_CONTEXT_WORDS,
                    _ENTITY_PREFIX_NOISE_RE, _ORG_ROOM_NOISE_RE)
from . import material, wordlist

_USCC_CHARSET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
# r435：中文大写金额数字位（_amount 大写分支置换表）
_CN_AMOUNT_NUMERALS = "零壹贰叁肆伍陆柒捌玖"
_USCC_WEIGHTS = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK = "10X98765432"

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


def _drop_contained_fragments(cands: Sequence[Candidate]) -> List[Candidate]:
    """丢弃被同类型更长候选**包含**的碎片候选（r412 / r002 审计 #2）。

    NER 分词把 3 字人名切成「姓」+「2 字名」时，2 字碎片按分数（0.80）
    优先于规则全名（0.58）胜出，真姓残留。包含关系下碎片没有独立信息量，
    一律让位给包含它的长候选——与分数、来源无关。
    """
    if len(cands) < 2:
        return list(cands)
    kept: List[Candidate] = []
    for c in cands:
        contained = False
        for d in cands:
            if d is c or d.type != c.type:
                continue
            if d.start <= c.start and c.end <= d.end \
                    and (d.start, d.end) != (c.start, c.end):
                contained = True
                break
        if not contained:
            kept.append(c)
    return kept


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
        if c.type in ("PERSON", "OFFICER_NAME"):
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
_CASE_FAKE_CHARS = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥"
# 案号骨架虚词（号/字/第）零辨别力、决定文体可读性，保留不换。
_CASE_KEEP = frozenset("号字第")
# r412（r002 审计 #10）：案号程序类别字——年份段之前的中间 cjk 段若逐字
# 皆此类用字（罚告听/民终/刑初/执异…），是案件程序代字而非机关地域，
# 保留不假名化（与 r390「类别词保留」口径一致）。整段判定防误伤：
# 「烟蓬综执」含非类别字「烟蓬」照常假名化地域。
# r007：定义挪至 dictionary.CASE_PROC_CHARS（规则层前缀延展也要用）。
_CASE_PROC_CHARS = CASE_PROC_CHARS

# 假地名库（r390）：虚构行政区划，用于地址/机构假名的省、市两级与案号机关
# 代字的**地域段**。口径——仅收录「XX 省 / XX 市」形态在现实县级以上行政区
# 划中不存在者（县区同名无碍，因产品中始终以层级组合出现，如「汉东省江城
# 市」）。来源：影视剧/短剧/都市小说的已成共识虚构地名 + 诗意向补位，
# 长度覆盖 2~4 字（真实地名有 3 字市如牡丹江、4 字市如呼伦贝尔）。
# 长度仍不匹配或更长 → 调用方按「某」补位。
_PSEUDO_PROVINCES: Dict[int, Tuple[str, ...]] = {
    2: ("汉东", "东川", "天南", "江南", "北源", "南岭"),
    3: ("北疆原", "南屏岭", "东岑川"),
}
_PSEUDO_CITIES: Dict[int, Tuple[str, ...]] = {
    2: ("滨海", "江州", "江城", "滨江", "海河", "江中",
        "京州", "津港", "绿藤", "霖海", "江潭", "汉江",
        "北江", "松江", "南州", "宁州", "榕州", "燕州",
        "西红", "鹅城", "洋城", "海平", "青港", "星海"),
    3: ("鹿鸣原", "听涛湾", "栖梧谷", "云岭峰", "汀兰清", "鹤鸣川"),
    4: ("雪岭苍原", "漠北青川"),
}

# r474：拼合专用扩容池（≥5 字内容的段间拼合）。精确池（≤4 字内容）
# 保持 _PSEUDO_CITIES 原样——r390/r006 锁值断言依赖其取模结果，扩池
# 会改变模数连带全部既有假名。拼合段间去重（r022）+ 扩容双管齐下：
# 原 2 字池仅 24 词，6 段拼合高概率重复（「汉江燕州星海江中汉江燕州」
# 实测）；扩至 40/16 后去重空间充足。新词为生僻玉字/水意诗意向组合
# （璇玑璐璋琰琅瑶瑾瑜 + 川州溪湾澜洲），逐一核对与现实县级以上
# 区划无重名（r390 口径：层级组合出现，县区同名无碍）。
_GEO_POOLS_EXT: Dict[int, Tuple[str, ...]] = {
    2: _PSEUDO_CITIES[2] + (
        "璇州", "玑川", "璐川", "璋州", "琰川", "琅溪",
        "瑶湾", "瑾川", "瑜州", "淇澜", "溟川", "泓湾",
        "潋川", "浥溪", "沄洲", "汐川"),
    3: _PSEUDO_CITIES[3] + (
        "碧漪湾", "青梧岭", "素湍滩", "紫澜湾", "漱玉川",
        "枕流湾", "听澜湾", "栖云岫", "沐月洲", "潋碧原"),
    4: _PSEUDO_CITIES[4],
}
# 案号机关段中疑似序数/层级字（一中/二审）：前 2 字规则不得吞掉，只换第 1 字。
_CASE_DIGIT_CHARS = frozenset("一二三四五六七八九十百零壹贰叁肆伍陆柒捌玖拾")


def _geo_alias(content: str, table: Dict[int, Tuple[str, ...]],
               variant: int = 0) -> str:
    """按字数从假地名库取等长虚构地名，长度无匹配则「某」补位。

    用 ``zlib.crc32`` 做确定性选择（非内置 ``hash``——后者每进程随机种子，
    会破坏跨进程/跨批次稳定性与映射表还原）。同一原文 → 同一假名，
    全文一致、可逆向映射。

    r015：≥5 字内容无现成池时用 2/3 字假地名**拼合**（奇数长度末段取
    3 字词，保证恰好填满）——长机构名内容字不再堕全「某」（用户
    2026-11-24 可读性反馈：「烟台环众→某某某某」）。≤4 字维持既有
    精确池（语料断言值不变）；拼合词随 content 与 variant 变化，
    r395 撞车重试仍能真正改值。
    """
    pool = table.get(len(content))
    if pool:
        return pool[(zlib.crc32(content.encode("utf-8")) + variant) % len(pool)]
    n = len(content)
    if n < 5:
        return "某" * n
    base = zlib.crc32(content.encode("utf-8")) + variant
    out: List[str] = []
    used: set = set()
    i = 0
    while n - i >= 2:
        take = 3 if (n - i) == 3 else 2
        # r474：段池用扩容池（_GEO_POOLS_EXT），传入 table 仅作缺段兜底
        # ——精确池取模语义不变（≤4 字内容与 r390/r006 锁值不受影响）。
        seg_pool = _GEO_POOLS_EXT.get(take) or table.get(take)
        if not seg_pool:
            break
        idx = (base + i * 0x9E37) % len(seg_pool)
        w = seg_pool[idx]
        # r022 P2（ZJL 断言实测）：拼合段间去重——2 字池仅 24 词，6 段
        # 独立取模高概率重复（「汉江燕州星海江中汉江燕州」实测），读者
        # 会误以为是重复地名。撞词时按 idx+off 顺延取未用词（确定性
        # 不变：同 content 同结果）。r483 审计 P2：顺延扫全池（池 ≤40，
        # 代价可忽略）——原固定 3 偏移在极端 4 连用窗口下会放弃去重。
        # 全池耗尽（超长内容段数 > 池容量）时接受重复，防死循环。
        _start = idx
        while w in used:
            idx = (idx + 1) % len(seg_pool)
            w = seg_pool[idx]
            if idx == _start:
                break
        used.add(w)
        out.append(w[:take])
        i += take
    if not out or i != n:            # 池缺 2/3 字词（现池不会）→ 兜底全某
        return "某" * n
    return "".join(out)


# 月份天数表（非闰年；闰年在 _days_in_month 内单独判）
_MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _days_in_month(year: int, month: int) -> int:
    """该月真实天数（含闰年二月），month 为 1-12。"""
    if month == 2 and (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
        return 29
    return _MONTH_DAYS[month - 1]


# ---------------------------------------------------------------- r119 生日链

# 身份证号 <-> 出生日期 假名一致性（birthday link）。
#
# 案卷里同一个人的身份证号与出生日期常成对出现（询问笔录标准句式：
# 「出生日期1943.08.16，身份证号码370622194308163117」）。r117 后日期
# 假名是真实合法日历日期，但身份证假名的生日段（_fake_id 的 seq 算术）
# 与日期假名各自独立生成——校对者一眼就能看出「这两处不是同一个人」。
#
# 方案：RedactionEngine 上维护一张「真生日 -> 假生日」注册表（纯内存、
# 不落盘、不改映射表结构、不影响 seq 分配与 restore_text 语义）：
#   * 身份证假名的生日段改为按真实生日段查注册表，命中即用、未命中则
#     确定性漂移后登记；
#   * 日期假名解析出真实生日后查注册表，命中则把假生日按原串形态重排
#     （等长），未命中走 _date 原路径并把可解析的结果回填注册表；
#   * find() 在解析循环前先对本块所有身份证候选预登记（先信映射表已存
#     假名，其次漂移），使「日期在前、身份证在后」的同段句式也对齐。
# 跨块/跨文件顺序差异是流式处理的固有边界，同一段落内保证一致。
# 注册表只在 _resolve_value / find 预链接（均在 _ThreadSafeEngine 串行
# 区内）读写，线程安全。

# 与 _date 完全相同的日期解析（分隔符 \D{1,2} 兼容「年/月/日」与「.」
# 「/」「-」去除后的形态）；plain 已 strip_separators，无 \s 出现。
_BIRTH_RE = re.compile(r"^(\d{4})(\D{1,2})(\d{1,2})(\D{1,2})(\d{1,2})(日?)$")
# 出生年月（无日，RE_DATE_YM 形态）：「1970年1月」。
_BIRTH_YM_RE = re.compile(r"^(\d{4})(\D{1,2})(\d{1,2})(月?)$")


@dataclass
class _DateParts:
    """解析后的完整日期：字段 + 原串形态（分隔符与各字段原位数）。"""

    y: int
    mo: int
    d: int
    mo_w: int          # 原串月位数（1 或 2）
    d_w: int           # 原串日位数（1 或 2）
    sep1: str
    sep2: str
    tail: str

    @property
    def canon(self) -> str:
        return f"{self.y:04d}{self.mo:02d}{self.d:02d}"


@dataclass
class _DateYmParts:
    """解析后的出生年月（无日）。"""

    y: int
    mo: int
    mo_w: int
    sep: str
    tail: str

    @property
    def canon6(self) -> str:
        return f"{self.y:04d}{self.mo:02d}"


def _parse_date_parts(plain: str) -> Optional[_DateParts]:
    m = _BIRTH_RE.match(plain)
    if m is None:
        return None
    return _DateParts(
        y=int(m.group(1)), mo=int(m.group(3)), d=int(m.group(5)),
        mo_w=len(m.group(3)), d_w=len(m.group(5)),
        sep1=m.group(2), sep2=m.group(4), tail=m.group(6),
    )


def _parse_date_ym_parts(plain: str) -> Optional[_DateYmParts]:
    m = _BIRTH_YM_RE.match(plain)
    if m is None:
        return None
    return _DateYmParts(
        y=int(m.group(1)), mo=int(m.group(3)),
        mo_w=len(m.group(3)), sep=m.group(2), tail=m.group(4),
    )


def _id_birth_canon(s: str) -> Optional[str]:
    """从身份证号提取 8 位生日段 YYYYMMDD。

    18 位：第 7-14 位；15 位一代证：第 7-12 位（YYMMDD，年份取 19YY）。
    RE_ID_CARD 正则只约束年份头两位与位数，不校验月日日历合法性
    （如 20260231 也能过正则与校验位），故这里按真实日历兜底校验，
    非法日历或非身份证形态一律返回 None（回退 legacy 假名路径）。
    """
    if len(s) == 18 and s[:17].isdigit() and s[17] in "0123456789Xx":
        b = s[6:14]
    elif len(s) == 15 and s.isdigit():
        b = "19" + s[6:12]
    else:
        return None
    if len(b) != 8 or not b.isdigit():
        return None
    y, mo, d = int(b[:4]), int(b[4:6]), int(b[6:8])
    if not (1920 <= y <= 2099 and 1 <= mo <= 12
            and 1 <= d <= _days_in_month(y, mo)):
        return None
    return b


def _birth_drift_ymd(canon: str, seq: int, y_hi: int = 2099) -> str:
    """真实生日 canon(YYYYMMDD) -> 假生日。与 _date 同族漂移公式（确定性），
    月按 2 位完整空间漂移（假身份证生日段固定位数）；漂移结果恰等于
    原值时换种子重试，绝不登记身份等同（假名 == 原文即泄漏）。

    y_hi 为假年份上界：15 位一代证只能表达 19YY，由其发起的漂移传 1999，
    使「YY 后缀」与联动日期展示的世纪一致（20xx 年用在一代证上会让
    生日段读作 19xx，与出生日期对不上）。"""
    span = min(180, y_hi - 1920 + 1)
    y, mo, d = int(canon[:4]), int(canon[4:6]), int(canon[6:8])
    for attempt in range(8):
        s = seq + attempt * 17
        y2 = 1920 + (y - 1920 + s * 37 + 5) % span
        mo2 = (mo - 1 + s * 5 + 2) % 12 + 1
        maxd = _days_in_month(y2, mo2)
        d2 = (d - 1 + s * 11 + 7) % maxd + 1
        out = f"{y2:04d}{mo2:02d}{d2:02d}"
        if out != canon:
            return out
    # 兜底（8 次重试全撞的概率约 1/10^13）：年份进一位
    return f"{min(y + 1, y_hi):04d}{mo:02d}{d:02d}"


def _format_birth_from_canon(canon: str, parts: _DateParts) -> Optional[str]:
    """把假生日 canon 按目标日期串的形态重排（等长）。

    月/日放不进原位数（如假月 11 遇到 1 位月原串）或日历非法时返回
    None，由调用方回退各自原路径——1 位写法只能表达 1-9 月/日，属于
    书写形态的固有限制，不强行补零破坏等长。
    """
    mo, d = int(canon[4:6]), int(canon[6:8])
    y = int(canon[:4])
    if mo >= 10 ** parts.mo_w or d >= 10 ** parts.d_w:
        return None
    if d > _days_in_month(y, mo):
        return None
    return (f"{y:04d}{parts.sep1}{mo:0{parts.mo_w}d}"
            f"{parts.sep2}{d:0{parts.d_w}d}{parts.tail}")


def _format_birth_ym_from_canon(canon6: str,
                                ymp: _DateYmParts) -> Optional[str]:
    """假生日 canon 的年月部分按目标出生年月串形态重排（等长）。"""
    mo = int(canon6[4:6])
    if mo >= 10 ** ymp.mo_w:
        return None
    return f"{canon6[:4]}{ymp.sep}{mo:0{ymp.mo_w}d}{ymp.tail}"


class PseudonymGenerator:
    """
    生成与原文**等长**、且不残留原文特征的假名。

    等长是硬要求：
      * docx/xlsx 里等长 -> 版式不跳；
      * .doc 二进制里等长 -> 字节数不变，不破坏 OLE 结构。
    """

    def __init__(self, seed: int = 20261031):
        # seed 仅保留作向后兼容的接口参数；假名现已改为「纯 seq 算术」生成，
        # 完全确定（同输入必得同输出），无需随机源——既去掉每调用的 Random
        # 对象分配，又让跨文件映射表天然可复现（零随机漂移）。
        self._used: set = set()
        self._counter = 0

    # ------------------------------------------------------------ 对外

    def generate(self, entity_type: str, plain: str, seq: int) -> str:
        """plain 为去空白后的原文；返回等长假名（最多重试 12 次避免撞车）。

        r395：ADDRESS/ORG 的假地名池小（crc32 取模多对一），撞车时须让重试
        真正改选假地名，否则 12 次重试产出同一值 → 兜底全掩码。故对这两类
        把 attempt 作为改选偏移显式下传；其余实体类型签名与行为完全不变。
        """
        geo = entity_type in ("ADDRESS", "ORG")
        for attempt in range(12):
            value = (self._build(entity_type, plain, seq + attempt * 17,
                                 variant=attempt) if geo
                     else self._build(entity_type, plain, seq + attempt * 17))
            if len(value) != len(plain):
                value = self._fit(value, len(plain))
            # r008（r007 审计 P2 复核）：人名假名不得与原文同姓——
            # 「蒋红波→蒋磊云」假名恰好复用真姓，单字部分泄漏；重试改选。
            if entity_type == "PERSON" and value[:1] == plain[:1]:
                continue
            if value not in self._used and value != plain:
                self._used.add(value)
                return value
        # 兜底：全掩码，绝不留原文
        return self._fit("", len(plain))

    # ------------------------------------------------------------ 分发

    def _build(self, entity_type: str, plain: str, seq: int,
               variant: int = 0) -> str:
        if entity_type in ("PERSON", "OFFICER_NAME"):
            return self._person(plain, seq)
        if entity_type == "ID_CARD":
            return self._fake_id(plain, seq)
        if entity_type == "OFFICER_ID":
            return self._officer_id(plain, seq)
        if entity_type == "PHONE":
            return self._phone(plain, seq)
        if entity_type == "USCC":
            return self._fake_uscc(plain, seq)
        if entity_type in ("BANK_CARD", "ACCOUNT"):
            return self._fake_luhn(plain, seq)
        if entity_type in ("CASE_NO", "DOC_NO", "PROPERTY_CERT"):
            return self._case_no(plain, seq)
        if entity_type == "SOCIAL":
            return self._social(plain, seq)
        # J-0205/J-0192：证件号族复用「同形态等长」生成（字母位→字母、数字位→数字、
        # 结构字符保留），保持与 SOCIAL 一致的可读形态，不残留原文。
        if entity_type in ("DRIVER_LICENSE", "TAX_ID", "MEDICAL_ID", "PROFESSIONAL_ID",
                           "MAC", "VIN", "IMEI", "MILITARY_ID", "ORG_CODE",
                           "BUSINESS_REG", "HOME_PERMIT", "CUSTOMS_NO", "MED_INST"):
            return self._social(plain, seq)
        if entity_type == "PLATE":
            return self._plate(plain, seq)
        if entity_type == "COORD":
            return self._coord(plain, seq)
        if entity_type == "EMAIL":
            return self._email(plain, seq)
        if entity_type == "ADDRESS":
            return self._address(plain, seq, variant)
        if entity_type == "ORG":
            return self._org(plain, seq, variant)
        if entity_type == "DATE":
            return self._date(plain, seq)
        if entity_type == "AMOUNT":
            return self._amount(plain, seq)
        if entity_type == "SECURITY_CODE":
            return self._security_code(plain, seq)
        return self._generic(plain, seq)

    # ------------------------------------------------------------ 各类生成

    def _person(self, plain: str, seq: int) -> str:
        """中文人名等长假名：保留 · 结构，长度严格对齐。"""
        if NAME_DOT in plain:
            segs = plain.split(NAME_DOT)
            return NAME_DOT.join(
                self._person_seg(s, seq + i * 31) for i, s in enumerate(segs)
            )
        return self._person_seg(plain, seq)

    def _person_seg(self, seg: str, seq: int) -> str:
        """中文人名等长假名：保留 · 结构，长度严格对齐。

        r389 功能轮修复：假名各位改用**独立 hash 派生**（同一 seq 经
        sha256 分域取模），取代旧的 ``(seq*k) % 池长`` 线性同余。
        原实现里姓与名的取模由同一 seq 的线性倍数决定，组合分布存在结构
        相关（实测跨分片 11% 的不同真人脱成同一假名，即“错误合并”）；
        且三字假名空间仅 32×30=960，√960≈31 个实体即达碰撞临界。
        独立分域后：保持确定性（同 seq 同结果）、保持等长，组合空间
        扩至 32×63×63≈12.7 万（三字名）。rest==2 不再只用 30 词池，
        改为两位独立取字（可读性略降，唯一性提升两个数量级）。
        """
        n = len(seg)
        if n <= 1:
            return GIVEN_CHARS_1[self._pick(seq, "g1", len(GIVEN_CHARS_1))]
        # 复姓优先
        if n >= 4 and seg[:2] in COMPOUND_SURNAMES:
            surname = COMPOUND_SURNAMES[
                self._pick(seq, "s2", len(COMPOUND_SURNAMES))][:2]
        else:
            surname = FAKE_SURNAMES[
                self._pick(seq, "s1", len(FAKE_SURNAMES))]
        rest = n - len(surname)
        if rest <= 0:
            return seg  # 长度对不上，交回上层 fit
        if rest == 1:
            given = GIVEN_CHARS_1[self._pick(seq, "g1", len(GIVEN_CHARS_1))]
        elif rest == 2:
            given = (GIVEN_CHARS_1[self._pick(seq, "ga", len(GIVEN_CHARS_1))]
                     + GIVEN_CHARS_1[self._pick(seq, "gb", len(GIVEN_CHARS_1))])
        else:
            given = "".join(
                GIVEN_CHARS_1[self._pick(seq, "g%d" % i, len(GIVEN_CHARS_1))]
                for i in range(rest)
            )
        return surname + given

    @staticmethod
    def _pick(seq: int, domain: str, pool_len: int) -> int:
        """假名取字：seq + 域名经 sha256 分域取模，各位独立均匀。

        确定性：同一 (seq, domain) 必得同一结果；不同域互不相关，
        消除旧的线性同余组合相关。纯算术、无随机源、无联网。
        """
        if pool_len <= 0:
            return 0
        material = "%d\x00%s" % (seq, domain)
        digest = hashlib.sha256(material.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % pool_len

    def _digits(self, n: int, seq: int, first_nonzero: bool = True) -> str:
        if n <= 0:
            return ""
        # 确定性数字串：用 32 位整型混合哈希（无随机源）把 (seq, 位序) 雪崩式映射为
        # 十进制位。不同 seq 几乎必得不同串、输出空间约 10^n，远大于 retry 窗口与
        # 单文档实体数，故本生成器输出近乎不重复（残余碰撞由 generate 的 _used 兜底）。
        out = []
        for i in range(n):
            h = (seq * 0x9E3779B1 + i * 0x85EBCA77 + 0x165667B1) & 0xFFFFFFFF
            h ^= h >> 13
            h = (h * 0x85EBCA6B) & 0xFFFFFFFF
            h ^= h >> 16
            out.append(str(h % 10))
        if first_nonzero and out[0] == "0":
            out[0] = str(1 + (seq % 8))
        return "".join(out)

    def _fake_id(self, plain: str, seq: int,
                 birth: Optional[str] = None) -> str:
        """生成校验位合法的假身份证号（长度与原串一致）。

        r119：birthday link——birth 为与同一人出生日期一致的假生日段
        （8 位 YYYYMMDD，来自 RedactionEngine._birth_link 注册表），
        由调用方显式传入；不传时保持旧版 seq 算术生日段（mask 策略等
        不经引擎联动的路径，以及 _id_birth_canon 判不出的非常规号段）。

        r365：地区码改用 rules.make_id_region_code()——此前 6 位地区码由纯
        算术派生，前两位不保证是真实省级码，导致 62% 的假证被产品自带的
        is_valid_id_card 判为非法（假证连自身校验都过不了，与「格式保真」
        主张冲突）。现改为「真实省级码 + 真实市级码 + 派生县级码」。
        """
        n = len(plain)
        if n == 18:
            # 6 位地区码 + 8 位生日 + 3 位顺序码
            head = make_id_region_code(seq)
            if birth is None:
                birth = ("19" + str(60 + (seq % 40))
                         + f"{(seq % 12) + 1:02d}{(seq % 28) + 1:02d}")
            seq3 = self._digits(3, seq + 5, first_nonzero=False)
            body = head + birth + seq3
            total = sum(int(body[i]) * _ID_WEIGHTS[i] for i in range(17))
            return body + _ID_CHECK[total % 11]
        if n == 15 and birth is not None:
            # 一代证：6 地区 + 6 位生日(YYMMDD) + 3 顺序码，无校验位
            head = make_id_region_code(seq)
            seq3 = self._digits(3, seq + 5, first_nonzero=False)
            return head + birth[2:] + seq3
        return self._digits(n, seq)

    def _officer_id(self, plain: str, seq: int) -> str:
        """
        执法证号假名：等长确定性数字串。
        硬性要求 —— 尾部 2 位不得与原文相同，生成后显式校验，撞了就换（换种子重试）。
        """
        n = len(plain)
        for attempt in range(20):
            seed = (seq + attempt * 101) % 10000
            value = self._digits(n, seq * 1000 + seed, first_nonzero=False)
            if n >= 2 and value[-2:] == plain[-2:]:
                continue
            return value
        # 极端兜底
        value = list(self._digits(n, seq + 7777))
        if n >= 2:
            value[-1] = str((int(plain[-1]) + 5) % 10)
            value[-2] = str((int(plain[-2]) + 3) % 10)
        return "".join(value)

    def _phone(self, plain: str, seq: int) -> str:
        n = len(plain)
        if n == 11 and plain.startswith("1"):
            return "1" + self._digits(10, seq + 3, first_nonzero=False)
        return self._digits(n, seq)

    def _fake_uscc(self, plain: str, seq: int) -> str:
        n = len(plain)
        if n != 18:
            return self._digits(n, seq)
        # 纯确定性（去掉随机源）：第 9 位起的机构代码位按 (seq, 位置) 算术选取，
        # 校验位由 body 推导，恒为合法 GB32100 校验值。输出形态与原随机版一致。
        head = "9" + "1239"[seq % 4]
        body = head
        for k in range(6):
            body += str((seq * 13 + k * 5 + 3) % 10)
        tail_base = len(_USCC_CHARSET) - 10
        for k in range(9):
            body += _USCC_CHARSET[10 + ((seq * 7 + k * 3 + k) % tail_base)]
        total = sum(_USCC_CHARSET.find(body[i]) * _USCC_WEIGHTS[i] for i in range(17))
        rem = 31 - (total % 31)
        return body + _USCC_CHARSET[rem % 31]

    def _fake_luhn(self, plain: str, seq: int) -> str:
        """生成 Luhn 校验合法的假卡号，长度与原串一致（纯确定性）。"""
        n = len(plain)
        if n < 13:
            return self._digits(n, seq)
        # 确定性 body：首位 6（卡 bin 形态），其余位按 (seq, 位置) 雪崩式
        # 哈希推导（与 _digits 同族）；校验位由 Luhn 算法计算得到，恒合法。
        # r435（r009 审计 P2）：旧实现 (seq*13+k*5+7)%10 的步长 5 在 mod 10
        # 下产生 0/5 交替（「6505050505050505」），全批账号假值同构、一眼
        # 可辨脱敏痕迹——改雪崩哈希后各位独立。
        body = "6"
        for k in range(n - 2):
            h = (seq * 0x9E3779B1 + k * 0x85EBCA77 + 0x165667B1) & 0xFFFFFFFF
            h ^= h >> 13
            h = (h * 0x85EBCA6B) & 0xFFFFFFFF
            h ^= h >> 16
            body += str(h % 10)
        digits = [int(c) for c in body]
        total, parity = 0, (n - 1) % 2
        for i, d in enumerate(digits):
            if i % 2 == parity:
                d *= 2
                if d > 9:
                    d -= 9
            total += d
        check = (10 - (total % 10)) % 10
        return body + str(check)

    def _case_no(self, plain: str, seq: int) -> str:
        """案号假名（r390 可读版）：保留案件结构，仅假名化地域与序号。

        规则（用户 2026-11-19 明确）：机关代字中的**地域段**是唯一准标识
        符（如「烟蓬」=烟台市蓬莱区、「沪」=上海），用虚构地名等长替换；
        案件类别词（农/罚告听/民终/一中）与案由（（种子））全国通用、无地
        域定位力，保留以恢复可读性；年份 20xx 与「号/字/第」保留，序号数
        字假名化。

        切分判据：地域段 = 开头 CJK 段 + 首个年份段后的首个 CJK 段
        （覆盖两类形态：「烟蓬农（种子）罚告听〔2026〕33号」与
        「(2026)沪01民终123号」，后者地域在年份后）。地域段前 2 字假名化，
        若第 2 字为序数字（一中/二审）则只换第 1 字。

        例：烟蓬农（种子）罚告听〔2026〕33号 → 江城农（种子）罚告听〔2026〕41号
            (2026)沪01民终123号            → (2026)江01民终456号
        """
        # 段切分：d=数字串 br=括号对 cjk=连续汉字 o=其他字符
        segs = []
        i = 0
        close_of = {"（": "）", "(": ")", "[": "]", "〔": "〕", "【": "】"}
        while i < len(plain):
            ch = plain[i]
            if ch.isdigit():
                j = i
                while j < len(plain) and plain[j].isdigit():
                    j += 1
                segs.append(("d", plain[i:j]))
                i = j
            elif ch in close_of:
                j = plain.find(close_of[ch], i + 1)
                j = j if j != -1 else i + 1
                segs.append(("br", plain[i:j + 1]))
                i = j + 1
            elif "一" <= ch <= "龥":
                j = i
                while j < len(plain) and "一" <= plain[j] <= "龥":
                    j += 1
                segs.append(("cjk", plain[i:j]))
                i = j
            else:
                segs.append(("o", ch))
                i += 1

        def _is_year_seg(text: str) -> bool:
            inner = text[1:-1].strip() if text and text[0] in close_of else text
            return len(inner) == 4 and inner.startswith("20")

        # 需地域化的段：首个 cjk 段 + 首个年份段后的首个 cjk 段
        # （跳过「号/字/第」这类纯骨架虚字段，避免误当地域）
        def _is_skeleton(tx: str) -> bool:
            return bool(tx) and all(c in _CASE_KEEP for c in tx)

        geo_idx = set()
        first_cjk = next((k for k, (t, tx) in enumerate(segs)
                          if t == "cjk" and not _is_skeleton(tx)), None)
        # r016：首 cjk 段同样过文种词守卫——「（农药）罚没〔2024〕18号」
        # 的「罚没」是 first_cjk（前面只有括号段），无条件地域化会把
        # 文种词「罚没」换成假地名（「西红」，6 文件实测）。r435 的
        # issuperset 跳过只覆盖了年份前循环，未覆盖本路径。
        if (first_cjk is not None
                and not _CASE_PROC_CHARS.issuperset(segs[first_cjk][1])):
            geo_idx.add(first_cjk)
        year_seg = next((k for k, (t, tx) in enumerate(segs)
                         if (t == "d" and len(tx) == 4 and tx.startswith("20"))
                         or (t == "br" and _is_year_seg(tx))), None)
        if year_seg is not None:
            after = next((k for k in range(year_seg + 1, len(segs))
                          if segs[k][0] == "cjk" and not _is_skeleton(segs[k][1])), None)
            if after is not None:
                geo_idx.add(after)
            # r412（r002 审计 #10）：年份段之前的中间 cjk 段（机关代字段）
            # 同样假名化地域——「星海产品案（农业）烟蓬综执〔2023〕54号」
            # 里代字「烟蓬」居于案由名与年份之间，原逻辑只覆盖首段与
            # 年份后段，真实代字残留（15 处实测泄漏）。纯程序类别词整段
            # 跳过（罚告听/民终等，保可读性）。
            for k in range(year_seg):
                t, tx = segs[k]
                if (t == "cjk" and not _is_skeleton(tx)
                        and not _CASE_PROC_CHARS.issuperset(tx)):
                    geo_idx.add(k)

        out = []
        for k, (t, tx) in enumerate(segs):
            if t == "cjk" and k in geo_idx:
                if len(tx) >= 2 and tx[1] in _CASE_DIGIT_CHARS:
                    # 「沪一中」类：第 2 字为序数字，只换第 1 字
                    pool = _PSEUDO_CITIES[2]
                    out.append(pool[zlib.crc32(tx.encode("utf-8")) % len(pool)][0]
                               + tx[1:])
                elif len(tx) >= 2:
                    out.append(_geo_alias(tx[:2], _PSEUDO_CITIES) + tx[2:])
                else:
                    pool = _PSEUDO_CITIES[2]
                    out.append(pool[zlib.crc32(tx.encode("utf-8")) % len(pool)][0])
            elif t == "d":
                if len(tx) == 4 and tx.startswith("20"):
                    out.append(tx)              # 年份不敏感，保留
                else:
                    fake = self._digits(len(tx), seq + k)
                    if fake == tx:
                        # r012（r012 审计 P2）：序号假值与源值自撞
                        # （「罚〔2025〕1号」→ 假号同为 1 号）——换域重取，
                        # 保证假序号与源不同（视觉可辨已脱敏）。
                        for _off in range(1, 12):
                            fake = self._digits(len(tx), seq + k + _off * 7)
                            if fake != tx:
                                break
                    out.append(fake)
            else:
                out.append(tx)                  # 括号/类别词/其他字符保留
        return "".join(out)

    def _social(self, plain: str, seq: int) -> str:
        """社交通信账号：字母位换字母、数字位换数字、_-/ 结构保留，等长。

        微信号/QQ 等账号没有公开的校验算法，保留「形态像账号」即可；
        首字符若原为字母则仍为字母（微信 ID 必须字母起头，保持可读形态）。
        """
        out = []
        for i, ch in enumerate(plain):
            if ch.isdigit():
                out.append(self._digits(1, seq + i, first_nonzero=False))
            elif "a" <= ch <= "z":
                out.append(chr(ord("a") + (seq + i) % 26))
            elif "A" <= ch <= "Z":
                out.append(chr(ord("A") + (seq + i) % 26))
            else:
                out.append(ch)          # _ - 等结构字符保留
        return "".join(out)

    def _plate(self, plain: str, seq: int) -> str:
        out = []
        for i, ch in enumerate(plain):
            if ch.isdigit():
                out.append(self._digits(1, seq + i, first_nonzero=False))
            elif "A" <= ch <= "Z":
                out.append(chr(ord("A") + (seq + i) % 26))
            else:
                out.append(ch)
        return "".join(out)

    def _coord(self, plain: str, seq: int) -> str:
        """经纬度假名：保留北纬/东经等标注、分隔符与整数度，小数位全换。

        整数度保留的理由：度级精度约 100km，不足以定位个人，且若整数位也
        乱数需按纬 0-90 / 经 0-180 夹取，否则假坐标出界反而破坏「看起来像
        坐标」的版式可信度。小数位（百米级以下定位能力）全部替换 ——
        行踪轨迹不可复现，而形态保真。中文标注（北纬/东经/南纬/西经/度/°）
        属方向/单位词，不构成定位信息，保留。
        """
        out = []
        i = 0
        n = len(plain)
        while i < n:
            ch = plain[i]
            if ch.isdigit():
                j = i
                while j < n and plain[j].isdigit():
                    j += 1
                # 小数部分 = 紧跟「.」之后的数字段；整数段保留
                if i > 0 and plain[i - 1] == ".":
                    out.append(self._digits(j - i, seq + i, first_nonzero=False))
                else:
                    out.append(plain[i:j])
                i = j
            else:
                out.append(ch)
                i += 1
        return "".join(out)

    def _email(self, plain: str, seq: int) -> str:
        """邮箱：保留 @ 与 . 结构，字母数字位替换，长度对齐。"""
        out = []
        for i, ch in enumerate(plain):
            if ch in "@._-+" or ch.isspace():
                out.append(ch)
            elif ch.isdigit():
                out.append(self._digits(1, seq + i, first_nonzero=False))
            else:
                out.append(chr(ord("a") + (seq + i) % 26))
        return "".join(out)

    def _address(self, plain: str, seq: int, variant: int = 0) -> str:
        """地址假名（r390 可读地名版）：省/市两级用虚构地名，其后一律「某」，等长保版式。

        用「结构词」定义版式骨架：行政区划层级字（省/市/区/县/镇/乡/街道/村/社区/
        馆/寨/组/队/路/街/巷/大道/胡同/工业园区/开发区/旗）和门牌字（号/栋/幢/单元/
        室/楼/层/户/院/排/间）。骨架词原样保留，其余字逐字替换为「某」，保证
        等长（docx/.doc 版式不跳）。

        例：山东省烟台市蓬莱区大辛店镇 -> 汉东省江城市某某区某某某镇
            幸福花园3栋2单元101室     -> 某某某某某栋某单元某某某室（无省市）
        """
        return _mask_structure_geo(plain, variant)

    def _org(self, plain: str, seq: int, variant: int = 0) -> str:
        """机构假名（r390）：与地址同规则——省/市两级虚构地名，其余内容字「某」。

        例：烟台市蓬莱区市场监督管理局 -> 江城市某某区某某某某某某局
            XX农业科技有限公司        -> 某某某某某某某有限公司（无省市）

        r007：variant>0（撞车重试）且原文无省/市级时改用别名风格——
        同构机构（XX银行/XX超市）确定性派生会产出同一假名，重试必须
        真正改值，否则 12 次全同后堕成＊串（详见 _mask_structure_geo）。

        r015：原文**无省/市字**的机构键基础路径也走地名别名风格——
        全「某」无可读性（用户 2026-11-24 反馈：「烟台环众→某某某某」
        实测；带市字的键本就有江城市这类假地名锚，无市字的键整串落「某」
        桶失去全部可读性）。别名等长且随 variant 变化，r395 撞车重试
        仍能真正改值。有省/市字的键维持 r390 口径不变。
        """
        alias_base = "省" not in plain and "市" not in plain
        if variant:
            alt = _mask_structure_geo(plain, variant, alias_content=True,
                                      industry_keep=True)
            if alt != plain:
                return alt
        return _mask_structure_geo(plain, variant,
                                   alias_content=alias_base,
                                   industry_keep=True)

    def _date(self, plain: str, seq: int) -> str:
        """日期：保持 年/月/日 结构与其余分隔符，数字位替换。

        r117：旧版逐位替换会产生 56月75日 这类**不存在**的日历日期，
        产物是坏数据。改为生成真实存在的日期：解析年/月/日（兼容
        ``2026年5月12日`` 与 ``2025-11-01`` 两种分隔），年/月/日各自
        在合法范围内做确定性漂移，并保持各字段**原位数**（年 4 位、
        月日 1-2 位）以维持整体等长。解析失败（非日期形态）时回退
        逐位替换，保证任何输入都有输出。
        """
        m = re.match(r"^(\d{4})\s*(\D{1,2})\s*(\d{1,2})\s*(\D{1,2})\s*(\d{1,2})(日?)$", plain)
        if m is None:
            # r008：年月形态（无日）——「自2025年4月至…」的起始年月。
            # 逐位替换兜底会产出 9792 年这类非法年份，年月分支走同一条
            # 确定性漂移（年 1920-2025、月 1-12、保持原位数）。
            m_ym = re.match(r"^(\d{4})\s*(\D{1,2})\s*(\d{1,2})\s*月$", plain)
            if m_ym is not None:
                y, sep1, mo = (int(m_ym.group(1)), m_ym.group(2),
                               int(m_ym.group(3)))
                y_span = max(2, 2025 - 1920 + 1)
                y2 = 1920 + (y - 1920 + seq * 37 + 5) % y_span
                mo2 = (mo - 1 + seq * 5 + 2) % min(
                    12, 10 ** len(m_ym.group(3)) - 1) + 1
                return f"{y2:04d}{sep1}{mo2:0{len(m_ym.group(3))}d}月"
            # r012：日期时间（含区间）——询问笔录标准形态
            # 「2022年6月7日10时00分至6月7日10时20分」。旧逻辑落入下方逐位
            # 替换兜底，产出 4244年/32时 这类非法值（r012 审计 P2 实证）。
            # 时 0-23、分 0-59 确定性漂移；年月日复用上方同一漂移公式。
            m_dt = re.match(
                r"^(\d{4})([年\-/\.])(\d{1,2})([月\-/\.])(\d{1,2})日?\s*"
                r"(?:(\d{1,2})[时点]\s*(\d{1,2})分?)?\s*"
                r"(?:至\s*(\d{1,2})\s*([月\-/\.])\s*(\d{1,2})日?\s*"
                r"(?:(\d{1,2})[时点]\s*(\d{1,2})分?)?)?$", plain)
            if m_dt is not None:
                g = m_dt.groups()
                y, mo, d = int(g[0]), int(g[2]), int(g[4])
                y_span = max(2, 2025 - 1920 + 1)
                y2 = 1920 + (y - 1920 + seq * 37 + 5) % y_span
                mo2 = (mo - 1 + seq * 5 + 2) % min(
                    12, 10 ** len(g[2]) - 1) + 1
                maxd = min(_days_in_month(y2, mo2), 10 ** len(g[4]) - 1)
                d2 = (d - 1 + seq * 11 + 7) % maxd + 1
                out = (f"{y2:04d}{g[1]}{mo2:0{len(g[2])}d}"
                       f"{g[3]}{d2:0{len(g[4])}d}日")

                def _drift_t(hv, mv, s2):
                    if not hv:
                        return ""
                    h2 = (int(hv) + s2 * 7 + 3) % 24
                    body = "{:0%dd}" % len(hv)
                    if mv:
                        m2 = (int(mv) + s2 * 13 + 5) % 60
                        return body.format(h2) + "时" + ("{:0%dd}" % len(mv)).format(m2) + "分"
                    return body.format(h2) + "时"
                if g[5]:
                    out += _drift_t(g[5], g[6], seq)
                if g[7]:
                    mo_b = (int(g[7]) - 1 + seq * 5 + 2) % min(
                        12, 10 ** len(g[7]) - 1) + 1
                    maxd_b = min(_days_in_month(y2, mo_b),
                                 10 ** len(g[9]) - 1)
                    d_b = (int(g[9]) - 1 + seq * 11 + 7) % maxd_b + 1
                    out += "至%d%s%s日" % (
                        mo_b, g[8], ("{:0%dd}" % len(g[9])).format(d_b))
                    if g[10]:
                        out += _drift_t(g[10], g[11], seq + 1)
                return out
            return re.sub(r"\d", lambda c: str((int(c.group(0)) + 3 + seq) % 10), plain)
        y, sep1, mo, sep2, d, tail = (
            int(m.group(1)), m.group(2), int(m.group(3)),
            m.group(4), int(m.group(5)), m.group(6),
        )
        # 年：在 [1920, 2025] 内确定性漂移，保持 4 位。
        # r392（P1，IMA 噪声）：上界原为 2099，假生日会漂出「2094 年出生」
        # 这类未来值；r398（协作机复核）：上界不得随 date.today() 变化，
        # 否则同一原文同一 seq 跨日得不同假年，击穿确定性派生。固定常数 2025。
        y_hi = 2025
        y_span = max(2, y_hi - 1920 + 1)
        y2 = 1920 + (y - 1920 + seq * 37 + 5) % y_span
        # 月：1-12 内漂移，保持原位数（原 1 位则限 1-9，避免补零变长）
        mo2 = (mo - 1 + seq * 5 + 2) % min(12, 10 ** len(m.group(3)) - 1) + 1
        # 日：与年月联动取该月真实天数上限，1..maxd 内漂移；
        # 同样按原位数限界（「8」→「26」合法，「8」→「17」则变长）
        maxd = min(_days_in_month(y2, mo2), 10 ** len(m.group(5)) - 1)
        d2 = (d - 1 + seq * 11 + 7) % maxd + 1
        return f"{y2:04d}{sep1}{mo2:0{len(m.group(3))}d}{sep2}{d2:0{len(m.group(5))}d}{tail}"

    def _amount(self, plain: str, seq: int) -> str:
        """金额：保持格式（货币符号、千分位、单位），数字位替换。

        r435（r009 审计 P2，1701 处量级）：整数部分首位不得出现前导零——
        「2000.00」→「0888.88」不是合法金额形态（源首位非零时）。
        假值首位为 0 时按 1-9 确定性重映射；源首位本来就是 0（「0.50」）
        则不干预。中文大写金额（叁佰壹拾捌元整）数字位在
        零壹贰叁肆伍陆柒捌玖内置换，结构字保留。
        """
        out = []
        int_first = True
        for ch in plain:
            cn_idx = _CN_AMOUNT_NUMERALS.find(ch)
            if cn_idx >= 0:
                out.append(_CN_AMOUNT_NUMERALS[(cn_idx + 1 + seq) % 10])
                continue
            if not ch.isdigit():
                out.append(ch)
                continue
            if int_first:
                int_first = False
                if ch == "0":
                    # 源首位本来就是 0（「0.50 元」）：假值保持 0 开头，
                    # 量级不变（0.5 元 ↛ 4.9 元）。
                    out.append("0")
                    continue
                d = (int(ch) + 1 + seq) % 10
                if d == 0:
                    d = 1 + (seq % 9)
                out.append(str(d))
            else:
                out.append(str((int(ch) + 1 + seq) % 10))
        return "".join(out)

    def _security_code(self, plain: str, seq: int) -> str:
        """r432：证券代码假值——入参为 6 位核心（映射键已归一到核心），
        保留段位前缀（60/00/30/68/11/12…交易所板块特征），后 4 位算术
        扰动；同卷同代码同假值由映射表保证。非 6 位数字回退通用遮罩。"""
        if len(plain) != 6 or not plain.isdigit():
            return self._generic(plain, seq)
        prefix, tail = plain[:2], plain[2:]
        nt = (int(tail) + 7919 + seq * 131) % 10000
        fake = prefix + "%04d" % nt
        if fake == plain:
            fake = prefix + "%04d" % ((nt + 1) % 10000)
        return fake

    def _generic(self, plain: str, seq: int) -> str:
        """通用：非空白字符一律替换为掩码，绝不留原文。"""
        return "".join("＊" if not is_blank(ch) else ch for ch in plain)

    @staticmethod
    def _fit(value: str, n: int, pad: str = "＊") -> str:
        """长度对齐：不足补 pad，超长截断。"""
        if len(value) == n:
            return value
        if len(value) < n:
            return value + pad * (n - len(value))
        return value[:n]


# ---------------------------------------------------------------- 重分类

# 借鉴 pii.engineer 的 8 阶段后处理管线（reclassify 阶段）：
# NER（统计模型）常把整串数字标识符误标为人名/机构等软类型；
# 若命中整体恰好通过结构化校验，则说明它其实是强类型，应重分类
# 并升为规则级置信度（校验位验证的精度远高于任何统计模型）。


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
_SEPARATOR_KEPT_TYPES = frozenset({"PHONE", "CASE_NO"})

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
_ORG_TYPE_WORDS = frozenset({
    "局", "所", "厅", "院", "校", "厂", "场", "站", "中心", "单位",
    "公司", "合作社", "联合社", "集团", "大学", "学院", "学校", "医院",
})

# r015：行业词——机构名中「卖什么」的行业成分（商贸/农资/科技/化肥…）。
# 用户 2026-11-24 反馈：假名保留行业词后读得出「这是干什么的」（如
# 「烟台环众农资经销处→星海江中汉江经销处」的「农资」若被别名吞掉，
# 产物读不出行业）。行业词是公开的类别信息、零定位力，与后缀同级保留。
# 仅用于 _mask_structure_geo（pseudonym 假名路径）；mask 策略维持全某。
_ORG_INDUSTRY_WORDS = frozenset((
    "商贸", "工贸", "经贸", "贸易", "科技", "农业", "农资", "化肥", "肥料",
    "农药", "种子", "种业", "饲料", "兽药", "农机", "建材", "建筑", "装饰",
    "装修", "五金", "机电", "机械", "电子", "电器", "食品", "农产品", "产品",
    "果品", "水产", "畜牧", "养殖", "种植", "批发", "零售", "经营", "服务",
    "综合", "市场", "日用", "物流", "运输", "餐饮", "住宿", "娱乐", "文化",
    "传媒", "广告", "教育", "培训", "咨询", "中介", "房产", "物业", "保洁",
    "维修", "加工", "制造", "生产", "工程", "环保", "化工", "石油", "塑料",
    "木材", "钢材", "生物", "医疗", "美容", "金融", "保险", "担保", "租赁",
    "劳务", "家政", "开发", "建设", "发展", "投资", "专业", "合作", "信息",
    "网络", "软件", "数据", "智能", "新能源",
))
# 长词优先（「农产品」先于「产品」），单条交替正则一次扫描。
_ORG_INDUSTRY_RE = re.compile(
    "|".join(sorted(map(re.escape, _ORG_INDUSTRY_WORDS), key=len, reverse=True)))

# 按长度降序排列：`|`  Alternation 在每一匹配位置先试长的，
# 保证「工业园区」先于「区」、「市政府」先于「市」。
_STRUCTURE_TOKENS = tuple(sorted(
    set(list(ADMIN_LEVELS) + list(ADDR_TAIL) + list(ORG_SUFFIXES)
        + list(_ORG_TYPE_WORDS)),
    key=len, reverse=True,
))
# 短 token 可被完整包含在长 token 中（「街」⊂「街道」、「区」⊂「行政区划」），
# 所有字符 take 取并集，覆盖即保留。
_STRUCTURE_RE = re.compile("|".join(re.escape(t) for t in _STRUCTURE_TOKENS))


def _mask_structure_plain(plain: str) -> str:
    """地址/机构假名：保留原文结构词（省/市/区/村/路/街/号/栋/单元/室/有限公司…），
    非结构词逐字替换为「某」，等长，不改版式。

    所有原文中的内容字（地名/名/号）一律变成「某」，结构词原样保留——
    此时只泄露「第几级行政/门牌/机构类型」这种零定位力信息，
    不泄露任何具体名称、编号。

    若原文本身就全由结构词组成（如「农民专业合作社」），
    则为保障「绝不留原文」，统一全「某」掩码。
    """
    keep = [False] * len(plain)
    for m in _STRUCTURE_RE.finditer(plain):
        for k in range(m.start(), m.end()):
            keep[k] = True
    masked = "".join(plain[k] if keep[k] else "某" for k in range(len(plain)))
    if masked == plain:                      # 没有内容字可脱敏 → 全「某」
        return "某" * len(plain)
    return masked


def _mask_structure_geo(plain: str, variant: int = 0,
                        alias_content: bool = False,
                        industry_keep: bool = False) -> str:
    """地址/机构假名（r390 可读地名版）：保留结构词；**省、市两级**内容字
    用虚构地名等长替换（长度无匹配「某」补位），其后的内容字一律「某」，
    等长保版式。

    规则（用户 2026-11-19 明确）：省市两级负责「像地名」的可读性，之后
    层级（区/县/镇/乡/村/路/门牌）定位力已足够低，一律「某」直到最后一级。

    r015：industry_keep=True 时行业词（农资/商贸/科技…）与结构词同级
    保留——仅机构路径启用（_org）；地址不启用（「文化东街」的「文化」
    是街名内容字，保留会漏真实地名）。

    例：山东省烟台市蓬莱区大辛店镇   → 汉东省江城市某某区某某某镇
        烟台市蓬莱区市场监督管理局   → 江城市某某区某某某某某某局
        幸福花园3栋2单元101室        → 某某某某某栋某单元某某某室（无省市，同旧规则）
    """
    n = len(plain)
    keep = [False] * n
    for m in _STRUCTURE_RE.finditer(plain):
        for k in range(m.start(), m.end()):
            keep[k] = True
    # r015：行业词保留（仅机构路径）——「农资/商贸/科技」类行业成分与
    # 后缀同为公开类别信息，保留后假名读得出行业（用户反馈）。
    if industry_keep:
        for m in _ORG_INDUSTRY_RE.finditer(plain):
            for k in range(m.start(), m.end()):
                keep[k] = True

    # 省层结束位置：第一个「省」或「自治区」（含层级词本身）。
    prov_end = -1
    p_prov = plain.find("省")
    p_auto = plain.find("自治区")
    for cand in (p_prov, p_auto):
        if cand != -1 and (prov_end == -1 or cand + (2 if cand == p_auto else 1) < prov_end):
            prov_end = cand + (3 if cand == p_auto else 1)
    # 市层结束位置：省层之后第一个「市」；无省层则从头取第一个「市」。
    city_end = -1
    if prov_end != -1:
        rel = plain[prov_end:].find("市")
        if rel != -1:
            city_end = prov_end + rel + 1
    else:
        rel = plain.find("市")
        if rel != -1:
            city_end = rel + 1

    out = list(plain)
    # 省段内容字 → 等长假省名
    if prov_end != -1:
        chars = [k for k in range(prov_end) if not keep[k]]
        if chars:
            name = _geo_alias("".join(plain[k] for k in chars),
                              _PSEUDO_PROVINCES, variant)
            for i, k in enumerate(chars):
                out[k] = name[i]
    # 市段内容字 → 等长假市名
    if city_end != -1:
        strt = prov_end if prov_end != -1 else 0
        chars = [k for k in range(strt, city_end) if not keep[k]]
        if chars:
            name = _geo_alias("".join(plain[k] for k in chars),
                              _PSEUDO_CITIES, variant)
            for i, k in enumerate(chars):
                out[k] = name[i]
    # 省市之后一律「某」
    tail = city_end if city_end != -1 else (prov_end if prov_end != -1 else 0)
    content_pos = [k for k in range(tail, n) if not keep[k]]
    if content_pos and alias_content:
        # r007：无省市级的机构在假名撞车重试时改用**地名别名**风格——
        # 「齐鲁银行」「白沙银行」同构，首个「某某银行」，次个若仍生成
        # 「某某银行」会与 _used 撞车、12 次重试全同（确定性派生）后堕成
        # ＊串（r005 审计 P2 ＊串根源）。别名风格等长且随 variant 变化，
        # 撞车时产出可区分的结构化假名。
        blob = "".join(plain[k] for k in content_pos)
        name = _geo_alias(blob, _PSEUDO_CITIES, variant)
        if len(name) == len(blob):
            for i, k in enumerate(content_pos):
                out[k] = name[i]
            return "".join(out)
    for k in content_pos:
        out[k] = "某"
    result = "".join(out)
    if result == plain:                      # 无内容字 → 全「某」兜底
        return "某" * n
    return result



# ---------------------------------------------------------------- 识别引擎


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
                out.append(Candidate(hit.type, hit.start, hit.end, hit.score, "rule"))
                continue
            if not self._allowed(hit.type, hit.text):
                continue
            rule_hits.append(hit)
            out.append(Candidate(hit.type, hit.start, hit.end, hit.score, "rule"))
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
                    if etype in ("PERSON", "OFFICER_NAME") \
                            and not is_plausible_person_name(strip_separators(text)):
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

        if cfg.context_enhance:
            self._boost_by_context(folded, out, cfg)
        return out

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
            if entity_type in ("BANK_CARD", "ACCOUNT") and len(digits) < 12:
                return False
            if entity_type == "OFFICER_ID" and len(digits) < 9:
                return False
        if entity_type in ("PERSON", "OFFICER_NAME") and len(plain) < 2:
            return False
        return True

    # ------------------------------------------------------------ 仲裁

    # r273（对齐 presidio 的 REMOVE_INTERSECTIONS 语义）：允许「裁剪后保留」的
    # 实体类型。只收录 CJK 长文本实体——它们边界最模糊、跨类型重叠最高发
    # （r89 实测的「地址 vs 机构名」即典型），裁剪后剩余部分仍是合法的同类实体。
    # 编号/号码类（身份证/统一社会信用代码/银行卡/电话/案号等，含校验位或位数
    # 语义）一律不裁：截断后既过不了校验位、语义也碎了，保留只会制造破碎 span。
    _TRIM_ELIGIBLE = frozenset({"ADDRESS", "ORG", "PERSON", "OFFICER_NAME"})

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
        """
        out: List[Candidate] = []
        for c in cands:
            if c.type == "ADDRESS":
                for o in cands:
                    if o is c or o.type == "ADDRESS":
                        continue
                    # 完全包含：o 落在 c 内部，且 c 更长
                    if (o.start >= c.start and o.end <= c.end
                            and (c.end - c.start) > (o.end - o.start)
                            and c.score <= o.score):
                        c = Candidate(c.type, c.start, c.end,
                                      o.score + 0.001, c.source)
                        break
            out.append(c)
        # r007：同起点包含——短候选只是长候选的**前缀解析**（如地址通道
        # 认出「烟台市蓬莱区」而机构通道认出「烟台市蓬莱区英睿农资店」，
        # 两者同起点）。按分数短地址胜出会把机构的字号留在原地（r007
        # 实测「英睿农资店」27 类残留）；这里让更长的实体抬分胜出。
        # 与上面 r89 的「地址包住别的实体」不同起点包含互不影响。
        # 只对 ORG↔ADDRESS 对生效——其余类型（身份证 vs 执法证号等）
        # 有各自的强校验语义，仍按分数仲裁（r007 回归：19 位证号串里
        # 18 位合法身份证不得被更长的执法证号命中盖掉）。
        out2: List[Candidate] = []
        for c in out:
            for o in out:
                if o is c or o.type == c.type:
                    continue
                if {c.type, o.type} != {"ORG", "ADDRESS"}:
                    continue
                if (o.start == c.start and o.end < c.end
                        and c.score <= o.score):
                    c = Candidate(c.type, c.start, c.end,
                                  o.score + 0.001, c.source)
                    break
            out2.append(c)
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
            value = self._resolve_value(c.type, plain, mapping)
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
                Span(c.start, c.end, c.type, text, replacement, c.source, c.score)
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
        return spans

    def _resolve_value(self, entity_type: str, plain: str, mapping) -> str:
        """按策略解析一条实体的最终替换值（候选与人工补录共用，保证口径一致）。

        * mask 策略：等长遮罩（不看映射值，全局输出格式决策）；
        * surname 策略且为姓名类：公示隐名（多对一、不入映射表），
          非中文姓名回退常规假名；
        * 其余：映射表取/建假名 —— 复核改写后的值、补录自定义值都从这里生效。

        r119：DATE / ID_CARD 在 pseudonym 策略下走生日链感知工厂
        （_birth_aware_generate），保证同一人的假身份证生日段与假出生
        日期一致；已存映射键优先命中映射表，工厂不被调用，行为与旧版
        完全一致（即加载历史映射重跑时既有产物逐字节不变）。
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
        if strategy == "surname" and entity_type in ("PERSON", "OFFICER_NAME"):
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

        covered = [(s.f_start, s.f_end) for s in spans]
        keys = [(k[1], v) for k, v in mapping.entries.items()
                if k[0] == "PERSON" and len(k[1]) >= 2]
        # 长名优先：先让「王刚烈」占位，短键「王刚」因重叠被跳过
        keys.sort(key=lambda kv: (-len(kv[0]), kv[0]))
        for original, _fake in keys:
            pattern = build_loose_pattern(original, loose=False)
            for m in pattern.finditer(folded.folded):
                if any(not (m.end() <= cs or m.start() >= ce)
                       for cs, ce in covered):
                    continue
                text = folded.folded[m.start(): m.end()]
                plain = strip_separators(text)
                if not plain:
                    continue
                value = self._resolve_value("PERSON", plain, mapping)
                raw_s, raw_e = folded.to_raw_span(m.start(), m.end())
                raw_text = folded.raw[raw_s:raw_e]
                replacement = self._rebuild(raw_text, value, "PERSON")
                spans.append(
                    Span(m.start(), m.end(), "PERSON", text, replacement,
                         "known", 1.0)
                )
                covered.append((m.start(), m.end()))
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
        # r013：类型范围从 ORG/ADDRESS 扩展到全部长键——AMOUNT「160元」、
        # DATE「2023年8月30日」、长数字单号等识别漏网之鱼同样需要字面
        # 召回（rescan 的源值字面检索会报、替换层必须能补）。CASE_NO 走
        # 主识别（含连字符形态分隔符骨架重建）、PERSON 走 r006 传播，
        # 均排除防双召回冲突。
        keys = [(k[1], k[0]) for k, v in mapping.entries.items()
                if k[0] not in ("CASE_NO", "PERSON") and len(k[1]) >= 4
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
        cache = self._known_key_patterns
        for original, etype in keys:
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
            for m in pattern.finditer(folded.folded):
                if _edge_l and m.start() > 0:
                    _nb = folded.folded[m.start() - 1]
                    if _nb.isascii() and _nb.isalnum():
                        continue
                if _edge_r and m.end() < len(folded.folded):
                    _nb = folded.folded[m.end()]
                    if _nb.isascii() and _nb.isalnum():
                        continue
                contained = [i for i, (cs, ce) in enumerate(covered)
                             if m.start() < cs and ce < m.end()]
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
                elif any(not (m.end() <= cs or m.start() >= ce)
                         for cs, ce in covered):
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
                    Span(m.start(), m.end(), etype, text, replacement,
                         "known", 1.0)
                )
                covered.append((m.start(), m.end()))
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
                r"以下简称\s*[「『\"']?([一-鿿]{2,12})[」』\"']?")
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
