"""
正则规则库 + 校验位算法。

要点：
  * 所有正则都跑在「折叠文本」上 —— 字符之间统一允许 `[\\x00\\-]?`，
    因此 "张  伟"、"5101 0419 8801 0112 34"、"138-0013-8000" 全部自动容错。
  * 带校验位的类型（身份证 / 统一社会信用代码 / 银行卡）用校验算法过滤，
    这是把误报压到可用户级的关键。
  * 执法证号用「上下文关键词优先 + 裸号兜底」两级，与手机号做消歧。
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .dictionary import (
    ADDR_SUFFIX_RE,
    _PROVINCE_CODES,
    _valid_birth_date,
    ADDR_VILLAGE_ORIENT_RE,
    ADDR_TAIL_CHARS,
    CASE_PROC_CHARS,
    COMPOUND_SURNAMES,
    GIVEN_CHARS_1,
    GIVEN_WORDS_2,
    JUDICIAL_STOPWORDS,
    JUDICIAL_POSITION_WORDS,
    NAME_DOT,
    is_minority_translit_name,
    OFFICER_ID_KEYWORDS,
    ORG_SUFFIXES,
    PERSON_BLOCK_WORDS,
    PERSON_FORBIDDEN_CHARS,
    PERSON_TAIL_OK,
    POSITION_WORDS,
    SURNAMES,
)
from .textnorm import cn_digits_to_arabic

# r480：人名过滤/词表段已迁至 rules_person.py；显式 __all__ 保证
# 门面 re-export 全部 44 个符号（含下划线内部符号，测试直接引用）。
# ⚠️ 导入顺序约定（r483 审计 P2）：三门面子模块（rules_person/
# rules_patterns/rules_role）反向 import 门面符号，构成受控循环——
# 必须**先 import redact.rules**（或经 engine/pipeline 间接加载），
# 禁止直接 `import redact.rules_patterns` / `rules_role`（会以部分
# 初始化的门面状态炸 NameError / 静默丢符号）。现网全部经门面导入，
# 无触发路径；新代码一律 `from redact.rules import X`。
from .rules_person import *  # noqa: F401,F403



_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK = "10X98765432"

# 省级码 → 该省真实存在的市级码（GB/T 2260 第 3-4 位）。
# 只收录各地「省辖市/自治州」通行的 01（省会是 01，其余市多在 01-20 区间）
# 与少数已知市码，保证「省+市」两级组合真实可查；县级码（第 5-6 位）由
# 假名生成侧按 seq 派生（县码表体量大且变动频繁，离线项目无法内嵌全量，
# 派生值仅作版式保真用，不参与合法性判定）。
_PROVINCE_CITY_CODES = {
    "11": ("01",), "12": ("01",), "13": ("01", "02", "03", "04", "05"),
    "14": ("01", "02", "03", "04", "05"), "15": ("01", "02", "03", "04", "05"),
    "21": ("01", "02", "03", "04", "05"), "22": ("01", "02", "03", "04", "05"),
    "23": ("01", "02", "03", "04", "05"), "31": ("01",),
    "32": ("01", "02", "03", "04", "05"), "33": ("01", "02", "03", "04", "05"),
    "34": ("01", "02", "03", "04", "05"), "35": ("01", "02", "03", "04", "05"),
    "36": ("01", "02", "03", "04", "05"), "37": ("01", "02", "03", "04", "05"),
    "41": ("01", "02", "03", "04", "05"), "42": ("01", "02", "03", "04", "05"),
    "43": ("01", "02", "03", "04", "05"), "44": ("01", "02", "03", "04", "05"),
    "45": ("01", "02", "03", "04", "05"), "46": ("01", "02", "03", "04", "05"),
    "50": ("01",), "51": ("01", "02", "03", "04", "05"),
    "52": ("01", "02", "03", "04", "05"), "53": ("01", "02", "03", "04", "05"),
    "54": ("01", "02"), "61": ("01", "02", "03", "04", "05"),
    "62": ("01", "02", "03", "04", "05"), "63": ("01", "02", "03"),
    "64": ("01", "02", "03", "04"), "65": ("01", "02", "03", "04"),
    "71": ("01",), "81": ("01",), "82": ("01",),
}


def make_id_region_code(seq: int) -> str:
    """生成 6 位真实省级行政区划码（供假名生成侧构造合法身份证号）。

    r365：此前 engine._fake_id 的地区码由纯算术派生（``_digits(6, seq+1)``），
    前两位并不保证落在 ``_PROVINCE_CODES`` 内——实测 200 个假证中 124 个
    （62%）会被本模块的 ``is_valid_id_card`` 判为非法。这与「可逆假名 +
    格式保真」的核心主张冲突：假证连产品自带的合法性判定都过不了。

    修法：前 2 位取真实省级码，第 3-4 位取该省真实市级码，第 5-6 位
    （县级码）按 seq 确定性派生。全程确定性（同 seq 同结果），不引入
    随机源，不破坏跨文件映射表可复现性。

    参数 seq 为实体派生序号（mapping._stable_seq 产出）。
    返回 6 位数字串，首位非 0。
    """
    provinces = sorted(_PROVINCE_CODES)
    prov = provinces[seq % len(provinces)]
    cities = _PROVINCE_CITY_CODES[prov]
    city = cities[(seq // len(provinces)) % len(cities)]
    # 县级码：01-99 确定性派生（避免 00 与单数字导致形态不一致）
    county = "%02d" % (1 + (seq // 97) % 99)
    return prov + city + county


def is_valid_id_card(text: str) -> bool:
    """GB 11643 身份证校验码验证（18 位）+ 省级区划码 + 出生日期合法性。

    r113：入口先把中文数字（若候选经中文数字路径送入）归一为 ASCII，
    校验按数字语义执行。
    r297：补出生日期真实历法校验——校验位正确但日期不存在（如 1990-02-30）
    此前会被判合法，现予以拒绝。
    """
    s = _RE_NON_ID.sub("", cn_digits_to_arabic(text)).upper()
    if len(s) != 18:
        return False
    if not _RE_ID_SHAPE.match(s):
        return False
    if s[:2] not in _PROVINCE_CODES:
        return False
    # 出生日期位于第 7-14 位：YYYYMMDD
    year, month, day = int(s[6:10]), int(s[10:12]), int(s[12:14])
    if not _valid_birth_date(year, month, day):
        return False
    total = sum(int(s[i]) * _ID_WEIGHTS[i] for i in range(17))
    return _ID_CHECK[total % 11] == s[17]


_USCC_CHARSET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_WEIGHTS = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]


def is_valid_uscc(text: str) -> bool:
    """GB 32100 统一社会信用代码校验码验证（18 位）。"""
    s = _RE_NON_USCC.sub("", text.upper())
    if len(s) != 18:
        return False
    total = 0
    for i in range(17):
        val = _USCC_CHARSET.find(s[i])
        if val < 0:
            return False
        total += val * _USCC_WEIGHTS[i]
    check_val = _USCC_CHARSET.find(s[17])
    if check_val < 0:
        return False
    rem = 31 - (total % 31)
    return check_val == (rem % 31)


def luhn_ok(text: str) -> bool:
    """Luhn 校验（银行卡号）。"""
    digits = [int(c) for c in _RE_NON_DIGIT.sub("", cn_digits_to_arabic(text))]
    if not 13 <= len(digits) <= 20:
        return False
    total, parity = 0, len(digits) % 2
    for i, d in enumerate(digits):
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def plausible_officer_id(text: str) -> bool:
    """r779 落地4：执法证号格式合理性校验（无国标，采用保守格式门控）。

    调研确认执法证号「无公开标准正则」——不臆造校验位算法，只做**排除式**
    合理性门控，宁可漏放也不误杀：
      · 长度 9-20 位纯数字（与 RE_OFFICER_ID_CTX 一致）
      · 全同数字（11111111111）拒绝
      · 连续递增/递减（12345678901 / 10987654321）拒绝
      · 电话号段（1[3-9] 开头 11 位）已由调用方 RE_PHONE_MOBILE 排除
    返回 True 表示「格式合理，可作为执法证号候选」。
    """
    plain = _RE_NON_DIGIT.sub("", cn_digits_to_arabic(text))
    if not 9 <= len(plain) <= 20:
        return False
    if len(set(plain)) == 1:                       # 全同数字
        return False
    if plain in ("12345678901", "123456789012", "10987654321", "98765432101"):
        return False
    # 严格等差序列（步长 1 或 -1）拒绝
    ds = [int(c) for c in plain]
    if all(ds[i + 1] - ds[i] in (1, -1) for i in range(len(ds) - 1)):
        return False
    return True


# r481：正则段已迁至 rules_patterns.py；r491 修误导性注释——
# 原「_PROVINCE_CODES/_valid_birth_date 已定义后 re-export 无循环」
# 是错的：rules_patterns 反向 import 门面时 re-export 尚未完成。
# 两符号已下沉 dictionary，此处 re-export 恢复真单向。
from .rules_patterns import *  # noqa: F401,F403,E402

# ---------------------------------------------------------------- r452：地址私密层级
# 依据 r452 搜索轮（funstory-ai/aifw 11 层级地址模型：隐私阈值=L5 门牌号起，
# 小区/楼栋/楼层/房号须脱敏）+ r015/r016 审计证据（小区名/楼栋/镇村名残留，
# r009 P2 遗留）。三型全部要求地址锚或强后缀，弱后缀（花园/广场/中心/大厦）
# 的日常语义太常见（购物中心/花园餐厅/市民广场），无锚必误伤。
_ADDR_PRIVACY_STRONG = frozenset({
    "小区", "苑", "山庄", "别墅", "庄园", "园区", "庭院", "家园",
})
# 小区/POI 型（+可选楼栋尾）与独立楼栋型（前置数字，aifw 守卫）
_ADDR_PRIVACY_RE = re.compile(
    r"([一-龥A-Za-z0-9]{2,10})"
    r"(小区|花园|广场|苑|大厦|公寓|庄园|园区|写字楼|商城|山庄|别墅|庭院|家园"
    r"|府|馆|塔|阁|岛|居|庄村|城|庄)"
    # r466 修复（John 审计）：楼栋尾只收**数字**楼号——原可选组混入汉字
    # 数词 [一二三四五六七八九十]{1,3}，与下方注释「汉字数词是无限指
    # 泛指、不是可定位门牌」自相矛盾（实测「幸福家园一栋」整段命中）。
    # 泛指语义由既有 `[这那每一两半某]栋楼?$` 守卫兜底。
    r"(?:(?:\d{1,3})(?:号楼|号院|栋|幢|座|单元|室))?"
    # r452 审计 P2：独立楼栋型只收**数字**楼号（「3号楼/11栋」）——
    # 汉字数词（「一栋/两座」）是无限指泛指（「一栋楼着火了」），
    # 不是可定位门牌；前置泛指守卫（这/那/每一…）因此成为死代码，删除。
    r"|(?:\d{1,3})(?:号楼|号院|栋|幢|座)"
)
# 裸村名：1~4 字 + 村（r015 审计：果*/张*/乐*/姜*/白* 类村名残留）
_VILLAGE_RE = re.compile(r"[一-龥]{1,4}村")
# r022 审计 P1：单级区划——2-3 字专名 + 区/县。左边界禁汉字/字母数字
# （「XX区」前是动词/标点才起）；右边界放开（模板句「蓬莱区所有」
# 后跟汉字）。泛称（辖区/景区/园区/社区/城区/厂区/校区…）由前一字
# 挡词表拦截；「市」单级不做（本市/城市/都市 类泛称面太大）。
_DIV_SINGLE_RE = re.compile(r"(?<![一-龥A-Za-z0-9])[一-龥]{2,3}[区县]")
_DIV_SINGLE_BLOCK = frozenset(
    "辖景园社城郊山矿林牧市县分战赛考商住验试开保风度业民产活公化育生"
    "疗事戒航护管制冲渡缘中集华水火震灾安特经技军警库学医诊禁防盐渔垦"
    "边海路桥街巷村屯寨组队户室号栋幢层间房铺厂店站场校部处所里外前后"
    "左右上下东北南西北工老新旧发示济开"
    # r022：代词/范围字——「本市各区/全县/该区/我区」类指示组合不是专名
    "我该本你他她其此这那每某全各")
# 通用村名/泛称（「农村」「村庄」类不是具体村名）
_VILLAGE_COMMON = frozenset({
    "农村", "村庄", "乡村", "村落", "村口", "村里", "村东", "村西", "村南",
    "村北", "村民", "村镇", "村委", "村委会", "村部", "村小", "山村", "渔村",
    "新农村", "村容", "村貌", "全村", "各村", "本村", "该村", "进村", "上岗村",
    # r452 审计 P2：动词/代词+村（「张某回村」「到咱村」）不是具体村名
    "回村", "我村", "某村", "俺村", "咱村", "到村", "离村", "驻村", "去村",
    "过村", "沿村",
    # r466 修复（John 审计）：人称代词+村（「我们村/他们村/你们村」）——
    # 「们」不在原 [-2:] 表中（「们村」未收录），实测整段命中当村名。
    # 同族一并补。
    "我们村", "你们村", "他们村", "咱们村", "人家村", "自己村",
    "俺们村", "咱这村", "那个村", "这个村", "哪个村", "全村人",
})
# r452 审计 P1：group1 自锚定必须形态完整——「我县/该市/全市/我市」类
# 「代词+区划」与「回村/张家」类动词/地名碎片不是行政区划，泛搜会把
# 「我县城」「张某回村后并未在家居」整段误锚成地址。仅接受 ≥2 汉字+
# 区划尾（「莱阳市/北京市/朝阳区」）；不含「村」——村名锚由裸村名
# 分支自管（_addr_anchor_near 前窗）。
_GROUP1_DIV_RE = re.compile(r"[一-龥]{2,6}(?:省|市|县|区|镇|乡|旗|盟|街道)")


# r017 审计 F003：纯区划链（「曲靖市麒麟区」「仙游县榜头镇」）——
# 分支A 强制门牌尾（ADDR_SUFFIX_RE），纯区划链完全不覆盖；采购公告/
# 导航栏的区镇名整段残留（源∩产物）。两级链（市+区/县+镇）是完整
# 行政区划形态，免锚；单级（「榜头镇」）须锚防「城区/辖区」泛称。
# r470 审计 P1：第一级 [一-龥]{2,6} 原本不排村级字——「大柳行村烟台市
# 蓬莱区大辛店镇」被连吞成一级「大柳行村烟台市」（村当区划字）+
# 二级「蓬莱区大辛店镇」，「村」进地址键（裸村名型 _VILLAGE_RE 本应
# 单独收治「大柳行村」）。第一级排除村/组/队/寨/屯——「XX村」由
# 裸村名型负责，区划链从高级头（市/区/县）起算。
_DIV_CHAIN_RE = re.compile(
    r"(?:(?![村组队寨屯])[一-龥]){2,6}(?:省|市|县|区|镇|乡|街道)"
    r"(?:[一-龥]{2,6}(?:省|市|县|区|镇|乡|街道|社区))?"
)
# 代词首字（「我县城区」「该市郊区」类泛指不是具体地址）；「本溪市」
# 类真地名第二字非区划字，不受影响。
_DIV_PRONOUN_RE = re.compile(r"[我该本你他她其此这那每某全各][省市县区镇乡村]")


def _addr_anchor_near(folded: str, pos: int) -> bool:
    """r452：pos 前 30 字窗口内是否有地址锚（区划词/道路/引导词）。

    弱后缀（花园/广场/中心/大厦/城/馆/塔/阁/岛/居/庄/府）必须有锚才报，
    防「购物中心」「花园餐厅」「城会玩」类日常语义误伤。"""
    lo = max(0, pos - 30)
    window = folded[lo:pos]
    if not window:
        return False
    if _ADDR_ANCHOR_RE.search(window):
        return True
    return False


_ADDR_ANCHOR_RE = re.compile(
    r"(?:省|自治区|市|区|县|旗|镇|乡|街道|村|社区|屯|寨|组|队"
    r"|路|街|道|巷|弄|大道|胡同|号|栋|幢|座|单元|室|层"
    r"|位于|地址|住址|现住|住在|坐落于|地处|家|门牌|户籍地|籍贯|籍)"
)

# ---------------------------------------------------------------- 机构/地址：命中后前置清洗（去过度贪婪）
#
# 后缀正则容易把前文动词、甚至日期一并卷进实体区间，生成大段「某某某」且可能误伤
# 非敏感信息（如把「未发现2025年10月22日」「当事人」「可自收到本决定书之日起
# 六十日内依法向」整段脱敏）。这里在命中后做两件事：
#   1) 去掉开头的日期/数字残留与前导功能词/动词；
#   2) 若机构把前置地址也吞了（村/镇/乡 + 公司），切出真正的机构部分。
# 仅「收窄」区间，绝不扩大，不会引入漏报。

_ORG_LEAD_BLOCK = [
    # 长句型（行政复议/送达等法定表述）
    "可自收到本决定书之日起六十日内依法向",
    "人民政府申请行政复议或自收到本决定书之日起六个月内依法向",
    "自收到本决定书之日起六十日内依法向",
    # 介词 / 动词 / 公文词
    "当事人", "根据", "依据", "按照", "关于", "对于", "由于", "未发现", "经查",
    "现查明", "执法人员", "调查", "申请人", "被申请人", "被处罚人", "处罚人",
    # r585：现场叙述动词引导——lazy RE_ORG 从「执法检查现场发现安徽舒俊
    # 生物科技有限公司」的「执」起跳，整段前导被卷进机构键（实测兽药卷
    # 「执法检查现场发现XX公司」整体假名化，叙述语境全毁）。只收多字
    # 短语不收裸「发现/查获」——「发现者科技有限公司」类名字面不误伤。
    "执法检查现场发现", "现场检查发现", "执法检查发现", "现场发现",
    "现场查获",
    "本机关", "本局", "该局", "我局", "相对人", "结合", "鉴于", "通过",
    "对", "向", "由", "经", "因", "在", "将", "把", "为", "其", "此",
    "该", "这", "那",
    # r441：「受XX委托」「受XX指派」的「受」是介词前导——不剥会生成脏键
    # 「受烟台XX有限公司」，与干净键并存造成文件名裸字号召回双键歧义跳过
    # （金案卷「环众_脱敏」文件名漏脱实测）。与「对/向/由」同族，仅前导
    # 剥离，不影响真名以「受」起头的机构（机构名极少以此起首）。
    "受委托", "受指派", "受送达", "受",
    # r006：救济条款/送达句式前导（法规固定搭配）。RE_ORG 左滑前缀会把
    # 「本处罚决定书之日起六十日内向昌黎县人民政府」整段吞成一个机构命中，
    # 救济路径完全不可辨（r005 审计 P2）。前导剥离后只剩具体机构名
    # （昌黎县人民政府）；裸泛称（人民法院/人民政府）另由 _post_org 丢弃。
    # 长分支必须排在短分支前（Python 字面交替取首个命中分支）。
    "本处罚决定书之日起六十日内向",
    "处罚决定书之日起六十日内向",
    "决定书之日起六十日内向",
    "本处罚决定书之日起",
    "处罚决定书之日起",
    "决定书之日起",
    "之日起六十日内向", "之日起六日内向", "之日起十五日内向", "之日起三十日内向",
    "六十日内向", "六日内向", "十五日内向", "三十日内向",
    "六个月内依法直接向", "个月内依法直接向", "日内依法直接向", "内依法直接向",
    "六个月内依法向", "个月内依法向", "日内依法向", "内依法向",
    "个月内依法直接",     "依法直接向", "可以依法向", "并依法申请", "依法申请",
    "依法向", "直接向", "日内向",
    # r006：经营/店铺引导词——「我现经营一家农资店」整串被 ORG 左滑
    # 前缀吞成命中（r005 审计 P2 越界吞字）。
    "我现经营", "现经营", "经营一家", "经营着一家", "开了一家",
    "开设一家", "店名是", "暂存于", "暂存", "一家",
    # r007：指示词前导——后缀表扩个体户行业词后，「这家超市/每家药房」
    # 类指示短语会整串成 ORG 命中，剥掉指示词只留真店名。
    "这家", "每家", "各家", "哪家", "那家",
    # 款项/账户类前导（"将罚款缴至XX公司""汇入XX账户"）
    "罚款缴至", "缴至", "汇入", "转入", "转入至", "划拨至", "支付至", "转入账户",
    "账号", "账户", "开户行", "汇入", "退还至", "退还",
    # r008（r007 审计 P2）：合同/诉讼语境前导——「向甲方所在地人民法院提起
    # 诉讼」的机构命中吞入「甲方所在地」（管辖条款不可读）；「知悉当事人
    # 名称变更为XX公司」吞入「名称变更为」；「考核目标为市对区」「考核依据
    # 为市生态环境局…」地址通道吞入考核前导。
    "甲方", "乙方", "所在地", "名称变更为", "考核目标为", "考核依据为",
    # r435（r009 审计 P2）：机关切割后的动词链——「农业农村局移送东营市…」
    # 切掉机关名后头部剩「移送」，真地址不起于「移送」。
    "移送",
    # r435（r008 遗留 P2 经开区简称修复的连带）：「考核对象为长沙经开区」
    # —经开区入机构后缀表后左端吞入「考核对象为」，与考核目标为/考核依据为同族。
    "考核对象为",
]
# r84 速度轮：前导块匹配由「逐条 startswith 线性扫描」改为单条锚定正则。
# Python re 的字面量交替按书写顺序取首个成功分支，与本列表原 break-on-first
# 语义逐位等价（含「经查」优先于单字「经」这类长前缀优先顺序）；命中路径上
# _trim_leading_org 每段会被迭代调用数十次，改后每次少一轮 O(len) 的
# Python 级循环，实测每段节省可观的解释器开销。
_ORG_LEAD_BLOCK_RE = re.compile(
    r"^(?:" + "|".join(re.escape(b) for b in _ORG_LEAD_BLOCK)
    # r470 审计 P1：单字「被」从块表移到这里——「被告济宁市宏图化工中心」
    # 原被剥成「告济宁市宏图化工中心」（「被告」完整角色词被拆一半，
    # 「告」悬尾进键）。负向 lookahead：被告/被诉/被申/被执行 不剥单字，
    # 完整词由 _ENTITY_PREFIX_NOISE_RE（r020 表）与 r470 salvage 处理。
    + r"|被(?![告诉申执]))"
)
_ORG_SPLIT_ADDR = set("村屯寨组队镇乡")

# 地址起点锚点：中文地址必以行政区划/道路门牌起首。
# 用「首个行政令牌」定位真实地址起点，把其前的前导动词/介词/日期全部丢弃。
# 注意：前瞻式锚点（^.*?(?=[一-龥]*?省)）在位置 0 必成功（前导字也是一-龥），
# 故这里改为「搜索首个行政令牌并切到其前」，才能稳定收窄。
_ADDR_TOKEN = re.compile(
    r"[一-龥]{1,6}(?:省|自治区|市|区|县|旗|镇|乡|民族乡|街道|村|社区|行政村|"
    r"屯|寨|组|队|路|道|街|巷|弄|号|栋|幢|单元|室|大厦|广场|园区|苑|庄|桥)"
)
# 地址前导短语（农业执法文书常见「送达地址为 / 住址为 / 位于 …」）。
# 这些固定公文短语直接作为边界截掉，仅收窄不扩大，不会引入漏报。
_ADDR_LEAD_BLOCK = [
    "处罚决定送达地址为", "送达地址为", "现住址为", "住址为", "地址为",
    "居住地址为", "通讯地址为", "家庭住址为", "户籍地址为", "注册地址为",
    "位于", "住在", "居住于", "其住址", "其地址", "其住所", "住所为",
    "其现住址", "其家庭住址",
    # 场所类前导（公文常用「经营场所位于…」「经营场所：…」）
    "经营场所位于", "经营场所为", "经营场所：", "经营场所",
    # 道路门牌型地址（分支B）常带的无「为」字标签前导
    "住址", "住所", "地址", "现场位于", "登记地址", "联系地址", "单位地址",
    "通讯地址", "居住地", "经营地点", "场所地", "案发地", "违法地点",
]
# r84 速度轮：同 _ORG_LEAD_BLOCK_RE，地址前导短语也改为锚定正则
# （_post_addr 每次命中都调用两遍 _trim_addr_lead，原为 O(50) 线性扫描）。
_ADDR_LEAD_BLOCK_RE = re.compile(
    r"^(?:" + "|".join(re.escape(b) for b in _ADDR_LEAD_BLOCK) + r")"
)
# 「标签：地址」剥离：形如「登记地址：登州路67号」的命中，冒号及其前
# 的短标签（≤6 汉字）一律剥掉——冒号本身绝不属于地址。仅收窄不扩大。
_ADDR_LABEL_RE = re.compile(r"^[一-龥]{0,6}[：:]")
# 前置介词剥离：「于/在/到/至…北大街1号在…」里 midB 海绵会吸收句首介词
# 造出「于北大街1号」。真实地址从不起于介词，剥掉它（仅收窄）。
# 可选前缀「号」：分支B 前缀类含 CJK，匹配可能从前置案号尾字「…〔2026〕5号于」
# 起步（「号于北大街1号」）——号属案号不属于地址，一并剥掉。
_ADDR_PREP_RE = re.compile(r"^号?[于在到至向自从由经]")
# 功能字集合：地址前缀若含这些字，说明是被动词/介词前导「卷」进来的，可安全截断；
# 地名（如「新疆」的「新」）不含这些字，故不会误伤真实长地名。
_FUNC_CHARS = set("为对向经因为在将把被由据依按关于与及其本该此这那现查未已至从自拟请结合鉴于通过调查收到之日日内的着过等和或之而于则若如")
_ORG_COMMERCIAL = (
    "有限公司", "有限责任公司", "股份有限公司", "公司", "合作社", "联合社",
    "集团", "企业", "商行", "经营部", "门市部", "经销处", "批发部", "农资店", "服务站",
)
_SEP_CHARS = set("\x00 \t\n\r\v\f")

# 前导功能词/动词（借鉴 Presidio 上下文增强：去掉实体前的介词/动词，收窄边界）。
_LEAD_FUNCS = re.compile(
    r"^(?:可|依法|向|根据|依据|按照|关于|对于|由于|未发现|经查|现查明|"
    # r008（r007 审计 P2）：证据/核查/变更类动词引导——「证明当事人经营
    # 青岛某生物科技有限公司」「购进XX公司」「执法人员核查烟台XX公司」
    # 「知悉当事人名称变更为XX公司」整段卷进机构名（证据链描述不可读）。
    # 必须排在单字分支（经/到/来…）之前——Python 字面交替取首个命中，
    # 「经营」若排在单字「经」之后会被拆成「经」+「营」。
    r"证明|经营|购进|核查|知悉|须提供|变更为|"
    # r435（r009 审计 P2）：动词+机构后缀 FP——「同意公司使用募集资金」
    # 205 处、「优化公司」——动词在机构后缀前被 lazy 前缀卷进命中，
    # 剥离后剩 2 字拒。排单字分支前（同「经营」教训）。
    r"同意|优化|"
    r"对|由|经|因|在|将|把|被(?![告诉申执])|为|其|此|该|这|那|自|至|从|让|使|请|拟|"
    # r007：人称代词与趋向动词——「我开了一家店」「他去药店买药」整串
    # 成 ORG 命中后代词/动词跟着店名一起被假名化（r007 实测）。
    # r435（r009 审计 P2）：复数代词必须排单字前——「我们是烟台市农业
    # 农村局」被单字「我」抢先剥成「们是烟台市…」（r433「经营」同类教训）。
    r"我们|你们|他们|她们|我|你|他|她|它|去|到|来|开设|开了|开办|"
    # r435：「是烟台市农业农村局」——判断句式的「是」卡住剥离链。
    r"是|"
    r"申请人|被申请人|被处罚人|当事人|本机关|本局|该局|我局|相对人|"
    # r412（r002 审计 #4）：叙述角色词——「询问举报人鲍长林和烟台佳果缘…」
    # 的「举报人」卡住前导剥离链，机构名候选整段过度延伸后输给 NER 人名
    # 碎片，公司名裸奔。角色词随功能词一并剥离。
    r"举报人|询问人|投诉人|反映人|报告人|经办人|联系人|"
    r"委托代理人|代理人|代表人|法定代表人|被询问人|被委托人|"
    r"结合|鉴于|通过|调查|执法人员|收到|本决定书之日起|六十日内|"
    r"之日起|之日|内|的|了|着|过|等|和|与|及|或|之|而|于|则|若|如|"
    # 第44轮补：缴款指引类动词引导（「电脑登录山东省财政厅官方网站」
    # 中 ORG 前缀吸收了「电脑登录」二字，属过脱敏方向的边界不精确）。
    r"电脑登录|登陆|登录|"
    # r412（r002 审计 #4）：叙述动词引导——惰性 RE_ORG 会把「戚余波陈述
    # 烟台佳果缘…有限公司」「询问举报人鲍长林和…」整段卷进机构名；人名
    # 剥离步（步骤5）只认功能字后继，「陈述」卡住剥离链致公司名裸奔泄漏。
    r"陈述|询问|举报|委托|代理|申请|投诉|反映|检查|来电|来访|接到)+"
)


# 预编译（原为函数体内 re.sub/re.match 每次走 re 缓存查找，
# _trim_leading_org 对每个机构/地址命中都会迭代调用多次）
# r006：机构命中开头的日期/数字残留（「2024年5月XX公司」「（2024）XX公司」）。
# r470 审计 P1：字符类原本允许纯汉字残留（「日/月/年」单字即可剥），
# 实测「日照市康荀环保集团有限公司」首字「日」被当天数残留剥掉，
# 产出「照市康荀…」断头键（r006 注释记过「一家农资店」的「一」同型坑，
# 当时不救了「一」未救「日」）。日期残留必含数字/字母/左括号锚——
# 纯汉字头（日照/一人/三立）是机构名字面，不剥。
_LEAD_DATE_RESIDUE_RE = re.compile(
    r"^(?=[\dA-Za-z（(])[\dA-Za-z年月日时分秒（）()\-一二三四五六七八九十百千万零〇]+")
_LEAD_PUNCT_RE = re.compile(r"^[、，,。；;：: \t]+")
_CJK_HEAD_2_4_RE = re.compile(r"^[一-龥]{2,4}")

# r412（r002 审计 #4）：人名后接叙述动词 → 前缀人名可安全剥离。
# 只收「人名+动词+机构名」叙述结构的动词，不含机构名内用字
# （销售/贸易等是公司名字面，不入表，防误剥「XX销售有限公司」）。
_ORG_STRIP_VERBS = frozenset({
    "陈述", "询问", "举报", "委托", "代理", "申请", "投诉", "反映",
    "检查", "来电", "来访", "接到", "委派", "安排", "汇报",
})

# r362：strict_addr_trim 开启时用的扩展前导正则——补「以」字与阿拉伯数字
# 期限（60日内/6个月内），修「可以自收到本决定书之日起60日内向烟台…」在
# 「以」处卡死、"日内向"被吞成"某某某"的问题。默认关闭，既有产物不变。
_LEAD_FUNCS_STRICT = re.compile(
    r"^(?:可|以|依法|向|根据|依据|按照|关于|对于|由于|未发现|经查|现查明|"
    # r008：证据/核查/变更类动词引导（顺序在单字分支前，同 _LEAD_FUNCS）。
    r"证明|经营|购进|核查|知悉|须提供|变更为|"
    # r435：动词+机构后缀 FP（同 _LEAD_FUNCS：同意公司/优化公司）。
    r"同意|优化|"
    r"对|由|经|因|在|将|把|被(?![告诉申执])|为|其|此|该|这|那|自|至|从|让|使|请|拟|"
    # r007：人称代词与趋向动词（与 _LEAD_FUNCS 同步）——复数排单字前
    # （r435：「我们是烟台市」被单字「我」抢先拆分）。
    r"我们|你们|他们|她们|我|你|他|她|它|去|到|来|开设|开了|开办|"
    r"是|"
    r"申请人|被申请人|被处罚人|当事人|本机关|本局|该局|我局|相对人|"
    r"举报人|询问人|投诉人|反映人|报告人|经办人|联系人|"
    r"委托代理人|代理人|代表人|法定代表人|被询问人|被委托人|"
    r"陈述|询问|举报|委托|代理|申请|投诉|反映|检查|来电|来访|接到|"
    r"结合|鉴于|通过|调查|执法人员|收到|本决定书之日起|六十日内|六十日|六个月内|"
    r"\d+日内|\d+个月内|日内向|之日起|之日|内|的|了|着|过|等|和|与|及|或|之|"
    r"而|于|则|若|如|电脑登录|登陆|登录)+"
)
# r362：严格模式的机构前导块（阿拉伯数字法定表述 + 中文章节句）
_STRICT_ORG_LEAD_RE = re.compile(
    r"^(?:可自收到本决定书之日起\d+日内依法向|"
    r"自收到本决定书之日起\d+日内依法向|"
    r"自收到本决定书之日起\d+个月内依法向|"
    r"\d+日内依法向|\d+个月内依法向|日内向依法向|日内向)"
)


def _trim_leading_org(name: str) -> str:
    """去掉开头的日期/数字残留、前导功能词/动词，以及被误卷进来的前置人名。

    例如「执法人员迟荣海、宋先鹏对烟台环众农业服务有限公司」会被收窄为
    「烟台环众农业服务有限公司」。仅收窄、绝不扩大，不会引入漏报。

    迭代直到稳定：每次剥一层前缀（数字/功能词/机构前导块/标点/人名），
    直到头部不再有可剥离的非机构内容。
    """
    prev = None
    while prev != name:
        prev = name
        # 1) 机构前导块（当事人 / 根据 / 罚款缴至 / 救济句式 / 经营引导…）
        #    r006：提到日期残留**之前**——残留正则含「一」等数字字，会把
        # 「一家农资店」的「一」当天数残留吃掉只剩「家农资店」；块词表
        # 更精确（一家/我现经营），先剥块再剥残留。
        m = _ORG_LEAD_BLOCK_RE.match(name)
        if m:
            name = name[m.end():]
            continue
        # 2) 开头日期/数字残留
        name = _LEAD_DATE_RESIDUE_RE.sub("", name)
        # 3) 前导功能词/动词（可依法向 / 对 / 经 / 因 …）
        #    r362：strict_addr_trim 开启时用扩展表（含「以」/阿拉伯数字期限），
        #    避免清洗在「可以自…60日内向」的「以」处卡死吞掉法定期间。
        lead_re = _LEAD_FUNCS_STRICT if _STRICT_ADDR_TRIM else _LEAD_FUNCS
        m = lead_re.match(name)
        if m:
            name = name[m.end():]
            continue
        if _STRICT_ADDR_TRIM:
            sm = _STRICT_ORG_LEAD_RE.match(name)
            if sm:
                name = name[sm.end():]
                continue
        # 4) 前导标点（、，,。；;：: 等）
        name = _LEAD_PUNCT_RE.sub("", name)
        # 5) 前导人名（如「迟荣海」「宋先鹏」）—— 仅当其后紧跟标点/动词/「的」时才切，
        #    避免误切「苏宁电器」「海尔集团」这类以姓氏起头的真机构名。
        #    注意：[一-龥]{2,4} 贪婪可能把「宋先鹏对」整段吃掉，故从右收缩到最长的人名前缀。
        hm = _CJK_HEAD_2_4_RE.match(name)
        if hm:
            head = hm.group(0)
            for L in range(len(head), 1, -1):
                cand = head[:L]
                if is_plausible_person_name(cand):
                    head = cand
                    break
            else:
                head = ""
            if head:
                after = name[len(head):]
                if after and (
                    after[0] in "、，,。；;：:（(（"
                    # r007：补「等/是」系连接词——「张骏良等对烟台市蓬莱区」
                    # 的人名头因「等」不在边界表而剥不掉，整段被当地址吞掉
                    # （r007 实测：执法人员名被换成人名+区划假串）。
                    or after[0] in "对向与和及或与把被为至从自经因在将等是其"
                    or after[:2] in ("等对", "等向", "等和", "等与", "等及",
                                     "以及", "或是", "但是", "而是", "却是")
                    or after.startswith("的")
                    # r412（r002 审计 #4）：人名后接叙述动词（「戚余波陈述
                    # 烟台佳果缘…」）同样证明前缀是被卷进来的，剥人名留机构。
                    or after[:2] in _ORG_STRIP_VERBS
                ):
                    name = after.lstrip("、，,。；;：: \t等是")
                    continue
    return name


def _split_org_address(name: str) -> str:
    """机构名把前置地址也卷进来（村/镇/乡 + 公司）时，切出真正的机构部分。"""
    idx = -1
    for ch in _ORG_SPLIT_ADDR:
        p = name.rfind(ch)
        if p > idx:
            idx = p
    if idx < 0:
        return name
    tail = name[idx + 1:].lstrip("东南西北中")
    # 仅当尾部是商业后缀时才切分，避免误切「XX镇人民政府」之类
    if any(s in tail for s in _ORG_COMMERCIAL):
        return tail
    return name


# r006：裸泛称——前导剥离后不带任何专名前缀的机构泛称。救济条款
# 「并依法申请人民法院强制执行」剥离「并依法申请」后只剩「人民法院」，
# 无任何可识别性，保留只会把救济句式打成星串（r005 审计 P2）。
_ORG_BARE_GENERIC = (
    "人民法院", "人民政府", "行政机关", "有关机关", "司法机关",
    "权力机关", "监察机关", "检察机关", "审判机关",
)
# r006：单字泛称前缀（县/市/省/区/乡/镇/旗）+法院/政府——「县人民政府」
# 「县人民法院」在文内不指名具体县，替换后救济句式成「向某某某某某申请」
# 不可辨；专名前缀（昌黎县人民政府）不受影响照常替换。
_ORG_GENERIC_PREFIX_RE = re.compile(r"[县市区省乡镇旗](?:人民政府|人民法院)")
# r006：≤2 字功能字/助词前缀 + 裸法院/政府（「者向人民法院」）
_ORG_BARE_JUNK_RE = re.compile(
    r"[为对向经因为在将把被由据依按关与及本该此这那现查未已至从自拟请合鉴通调查收到的着过等和或之而则若如者其各每]{0,2}"
    r"(?:人民法院|人民政府)")
# r008：机构后缀集合（裸结构词判定用）与泛称银行词。
_ORG_SUFFIX_SET = frozenset(ORG_SUFFIXES)
_ORG_BANK_GENERIC_RE = re.compile(r"(?:开户|代收|收款|非税收入代收|指定)银行$")

# r469 审计 P2：r021 中心类后缀扩容（管理中心/信息中心/商贸中心…）引入
# prose 脏键——lazy 左滑把叙述成分卷进命中：「车辆归他的管理中心」「栋楼是
# 社区管理中心」「消息由信息中心」整段命中进映射表（句式被掩毁 + r015
# 子串召回扩散）。dictionary.py 注释声称 _ORG_KEY_BAD_RE 兜底，实际它只拦
# 子串召回的 chunk（engine._org_fragment_chunk），不拦命中本身。
# 判据用**中段虚词单字**：剥机构后缀、再剥内嵌「XX有限公司」段后，
# 残余 core 含句法虚词即拒绝。表内只收与真实机构名无冲突的虚词——
# 有/个（国有/个体）、未/之/向（未来/之光/向阳）等兼属内容字的已剔除，
# 2 字叙述动词（组织/登记/工作/行政等）也剔除（「组织部/登记处/
# 工作委员会/行政执法局」类真机构实测会被全量表误杀）。
_ORG_CORE_TAIL_JUNK = "的了是在该其已并与及或等被把从对于以则即将这那由"
_ORG_INNER_LTD_RE = re.compile(r"[一-龥]{2,12}有限公司")


def _org_key_hygiene_bad(name: str) -> bool:
    """r469：机构命中键卫生复核（详见 _ORG_CORE_TAIL_JUNK 注）。"""
    core = name
    _m = _ORG_SUFFIX_TAIL_RE.search(core)
    if _m and _m.start() > 0:
        core = core[:_m.start()]
    core = _ORG_INNER_LTD_RE.sub("", core)
    return bool(_ORG_CORE_TAIL_JUNK) and any(
        ch in _ORG_CORE_TAIL_JUNK for ch in core)


# r470 审计 P1：hygiene 纯拒绝引入 FN 回归——「与济宁市恒丰物流经营部」
# 「系被告潍坊市悠果服装专业合作社」类含连接词/角色词前缀的 ORG 命中
# 被整段拒绝（v1.0.230 无 hygiene 虽产脏键但至少脱敏；拒绝＝明文泄漏）。
# 与 r468 prefix-noise salvage 同构：枚举噪声词匹配终点，取能产出干净
# 尾段的最右切点（多字角色词优先于单字连接词，防「被告」被单字「被」
# 切出「告」悬尾）。尾段须以机构后缀结尾、剥后缀 core≥4 字——
# 「栋楼是社区管理中心」的「社区」类纯设施词头不过验，保持 r469 拒绝。
_ORG_HYGIENE_NOISE_MULTI_RE = re.compile(
    r"被执行人?|申请执行人?|被申请人?|申请人?|被上诉人|上诉人|申诉人"
    r"|第三人|被告|原告|民事判决确定的|已经于|称为在|称在|标注了进口商"
    r"|车辆归他的|栋楼是|消息由"
)
_ORG_HYGIENE_NOISE_SINGLE_RE = re.compile(
    r"[与由系和及或把被将为到从向于以则即这那在]"
)


def _hygiene_clean_tail(tail: str) -> bool:
    """salvage 尾段验证：有后缀、非裸后缀、core≥4 字、core 无虚词。"""
    if len(tail) < 4:
        return False
    _m = _ORG_SUFFIX_TAIL_RE.search(tail)
    if not _m or _m.start() == 0:
        return False
    core = tail[:_m.start()]
    core = _ORG_INNER_LTD_RE.sub("", core)
    if len(core) < 4:
        return False
    return not any(ch in _ORG_CORE_TAIL_JUNK for ch in core)


def _org_strip_hygiene_noise(name: str) -> Optional[str]:
    """r470：hygiene 拒绝前的 salvage，返回干净尾段或 None（详见上方注）。"""
    for m in _ORG_HYGIENE_NOISE_MULTI_RE.finditer(name):
        tail = name[m.end():]
        if _hygiene_clean_tail(tail):
            return tail
    for m in _ORG_HYGIENE_NOISE_SINGLE_RE.finditer(name):
        tail = name[m.end():]
        if _hygiene_clean_tail(tail):
            return tail
    return None


# r006：救济条款结构化前导剥离。RE_ORG 的左滑前缀（≤24 字）会把
# 「也可以在六个月内依法直接向昌黎县人民法院」整句吞成一个机构命中；
# 前导块是枚举式（r84 起），而句式前缀可以任意长（可自收到…/或者…/
# 你也可以在…），枚举必漏。这里对**法院/政府结尾**的命中改为结构化
# 剥离：找到前缀里最后一个救济标记词，整段砍到标记词之后——只留
# 具体机构名（昌黎县人民法院），句式骨架（也可以在六个月内依法直接向）
# 原样保留。仅收窄不扩大；非法院/政府结尾的命中不走此路。
_ORG_RELIEF_MARKERS = (
    "决定书之日起", "日内向", "月内依法直接向", "月内依法向",
    "日内依法直接向", "日内依法向", "依法直接向", "依法向", "直接向",
)


def _trim_relief_lead(name: str) -> str:
    if not (name.endswith("人民法院") or name.endswith("人民政府")):
        return name
    best = 0
    for mk in _ORG_RELIEF_MARKERS:
        p = name.rfind(mk)
        if p >= 0:
            end = p + len(mk)
            if end > best:
                best = end
    return name[best:] if best else name


def _post_org(name: str) -> Optional[str]:
    t = _trim_relief_lead(name)
    t = _split_org_address(_trim_leading_org(t))
    if t in _ORG_BARE_GENERIC:
        return None
    # r636（网络语料大样本）：计数短语误召——「上述18家公司」「前述16家
    # 公司」类（数字+量词+公司，无字号）不是机构名；RE_ORG lazy 左端还会
    # 吞「销售业务应收金额及回款」等长叙述前缀成脏键，产物原文保留、
    # 审计按键报残留。判定：整名以「数字+量词?+公司?」收尾（字号不可能
    # 是纯数字——「3M公司」中间有字母、「12345部队」尾非公司，均不误伤）。
    if re.search(r"\d+[家户名]?公司?$", t):
        return None
    if _ORG_GENERIC_PREFIX_RE.fullmatch(t):
        return None
    # r006：≤2 字垃圾前缀 + 裸法院/政府（「者向人民法院」——「或者向」
    # 被前导剥到只剩功能字）同样按裸泛称丢弃。
    m = _ORG_BARE_JUNK_RE.fullmatch(t)
    if m:
        return None
    # r008（r007 审计 P2）：裸结构词命中——lazy RE_ORG 从「股份有限公司」
    # 起跳时整个命中就是后缀本身（无字号部分），假名化会产出孤立
    # 「某某某某某某」。真实机构必有字号，整串==后缀的一律丢弃。
    if t in _ORG_SUFFIX_SET:
        return None
    # r008（r007 审计 P2）：泛称银行词——「开户银行」「（非税收入）代收
    # 银行」是业务字段不是银行名（r433 银行入后缀表后的新 FP 面），
    # 「持20位缴款码自行到非税收入代收银行」类整段吞入同样在此拦截。
    if _ORG_BANK_GENERIC_RE.search(t):
        return None
    return t or None


# r006：法规/公文固定搭配保护表——这些短语是法律条文的**通用表述**，
# 出现在任何案卷里都不指向具体对象，零隐私价值；被 ORG/地址通道整段
# 吃掉只会摧毁可读性（「县级以上地方人民政府农业主管部门」→
# 「由县某某某某某人民政府农业主管部门」，r005 审计 P2）。命中区间
# 在 match_rules 里对 ORG/ADDRESS 直接跳过。
_LEGAL_PROTECT_RE = re.compile(
    r"县级以上地方各级人民政府"
    r"|县级以上地方人民政府"
    r"|县级以上各级人民政府"
    r"|县级以上人民政府"
    r"|地方各级人民政府"
    r"|各级人民代表大会"
    r"|人民代表大会常务委员会"
    r"|人民代表大会"
    r"|中央人民政府"
    r"|党(?:组|委|支部|总支)(?:会议|成员|书记)?"
)


def _trim_addr_lead(name: str) -> str:
    """截掉地址前导的固定公文短语（送达地址为 / 住址为 / 位于 …）。仅收窄不扩大。"""
    m = _ADDR_LEAD_BLOCK_RE.match(name)
    return name[m.end():] if m else name


def _trim_addr_head(name: str) -> str:
    """地址命中常把前文动词/介词一并卷进来（如「可依法向烟台市蓬莱区」「处罚决定送达地址为山东省…」）。

    借鉴 Presidio 的上下文边界修正：以「第一个行政区划/道路门牌令牌」重定起点，
    丢弃其前的所有前导词（动词/介词/日期），只保留真实地址部分。

    关键约束：仅当被截掉的前缀里含有功能字（为/对/向/经/因…）时才截断——
    这能证明前缀是动词/介词「卷」进来的；真实长地名（如「新疆维吾尔自治区」
    的「新」）不含功能字，故不会被误伤。
    """
    m = _ADDR_TOKEN.search(name)
    if m and m.start() > 0:
        prefix = name[: m.start()]
        if any(ch in _FUNC_CHARS for ch in prefix):
            start = m.start()
            # r470 合并后修复：日期尾字被 _ADDR_TOKEN 的 [一-龥]{1,6}
            # 吞进令牌起点（「...22日烟台市」→ 令牌「日烟台市」），
            # 重定起点后留下「日烟台市农业农村」脏串。日期「日」前
            # 若紧邻数字（月日链），把起点右移到真正的区划字。
            while (start < len(name) and name[start] in "年月日"
                   and start > 0 and name[start - 1].isdigit()):
                start += 1
            return name[start:]
    return name


# 门牌「终端后缀」：真实地址若含门牌，通常终止于它；其后出现的
# 市/区等行政字多半是后续叙述（「1号张伟到市里开会」）被贪婪中段卷入。
_ADDR_TERMINAL_RE = re.compile(r"\d{0,4}(?:号|室|层|户|幢|栋|单元|楼)")
# 叙述特征：尾巴里出现动词（到/来/去/见/说/开/找/带/办/住/在）
_ADDR_TAIL_VERB_RE = re.compile(r"(?:到|来|去|见|说|开|找|带|办|住|在)")


def _trim_addr_tail(name: str) -> str:
    """贪婪中段可能把后续叙述卷进地址（「…1号张伟到市」）。

    若地址含门牌终端后缀且其后尾巴带有动词痕迹，截到最后一个终端后缀；
    无动词痕迹则保留（防误截「1号楼下超市」类真地址描述）。
    """
    last = None
    for m in _ADDR_TERMINAL_RE.finditer(name):
        last = m
    if last and last.end() < len(name) and _ADDR_TAIL_VERB_RE.search(name[last.end():]):
        return name[: last.end()]
    return name


# r007：地址越界截断——贪婪中段把后续机构前缀/连接词/第二地址卷进来
# （r007 实测：「…村西对烟台市蓬莱区」把「对+区划」吞进地址后与机构
# 命中相撞，两败俱伤；「…村南蓬莱市大辛店镇」把下一节地址也吞进来）。
# 叶子终端（村/庄+方位、号/栋/室等门牌尾）之后地址已完整；其后若跟
# 「连接词? + 新区划头」，截到该头之前。Python lookbehind 不允许变宽
# 分支，按前置叶子宽度拆两条（村/庄+方位宽 2、门牌尾宽 1）。
# r470 审计 P1：叶子类原含「区/社/庄」——「兰山区北沟镇」的「区北」被
# 误当「叶子+方位」（村北/庄南），「沟镇」被当越界新区划截断，
# 真地址右端整段丢失。与下方 _ADDR_OVERMATCH_LEAF2_RE 对齐：
# 只收真终端级（村/屯/寨/组/队），「区」是链中级、「庄」是城市名尾
# （石家庄市），均不可作切断锚点。
_ADDR_OVERMATCH_LEAF_RE = re.compile(
    r"(?<=[村屯寨组队][东西南北中侧])"
    r"[对在于是和与及或把被将为到从向于]?"
    r"[一-龥]{1,3}(?:省|市|区|县)"
)
# r008（r007 审计 P1）：叶子终端**直接**接新区划头（无方位字）——
# 「大柳行村烟台市蓬莱区」的地址贪心匹配吞过村级叶子、把后续机构名的
# 行政前缀一并卷进地址（产物「村」后真地址整段残留或机构名整段泄漏）。
# 村/组是最低行政级，其后紧跟省/市/区/县必是新实体起点。
# 注意叶子集合只收**真终端级**（村/屯/寨/组/队）——「区」是链中级
# （「蓬莱区大辛店镇」是合法连续地址，实测审计用例 c.docx）、「庄」
# 是城市名尾（「石家庄市」），均不可作切断锚点。
# r470 审计 P1：新区划头原含镇/乡/街道——「蓬莱区村里集镇解放路137号」
# 的「村里集镇」是真镇名（烟台市蓬莱区村里集镇实际存在），「村」是
# 镇名首字不是叶子，「里集镇」被当「村叶子+新区划头」截断，镇以下
# 地址整段残留。村后跟镇/乡/街道是合法连续地址（镇辖村）或镇名首字，
# 头表只收高级区划（省/市/区/县）——「大柳行村烟台市」类真越界仍截。
_ADDR_OVERMATCH_LEAF2_RE = re.compile(
    r"(?<=[村屯寨组队])"
    r"[一-龥]{1,3}(?:省|市|区|县)"
)
# r018 审计 F002：POI 叶子（店/厂/场/超市/公司）后接谓语动词链——
# 「…李四光商店经营外包装未写农药登记证号」被地址贪心中段整段吞入。
# 真地址不含谓语动词，遇到即截断（仅收窄，真实叶子保留）。
# r466 修复（John 审计）：lookbehind 原写「店厂场馆店超」——「店」重复、
# 「超」是「市」的笔误（超市的尾字是市不是超），实测「XX超市经营/销售」
# 完全不截断（None），地址贪心把谓语链整段吞入——正是本守卫要防的 FP 形态。
_ADDR_POI_PRED_RE = re.compile(
    r"(?<=[店厂场馆市])"
    r"(?:经营|销售|生产|从事|未写|未标注|登记|使用|销售|违法)"
)
_ADDR_OVERMATCH_DOOR_RE = re.compile(
    r"(?<=[号栋幢单元室楼层户院])"
    r"[对在于是和与及或把被将为到从向于]?"
    r"[一-龥]{1,3}(?:省|市|区|县)"
)
# r008：行政级/对比表述守卫（「省级」「市级」「市对区」「以上市」——
# 省/市/区前是功能字而非专名，是级别词不是地名）。
_ADDR_LEVEL_WORD_RE = re.compile(
    r"省[级]|市[级]|区[级]|县[级]"
    r"|[省市县区镇乡][对至与和及或][省市县区镇乡]"
    r"|[以上下面]级|[省市县区]级以上|[省市县区]级以下"
)
# r435（r008 遗留 P2）：地址命中尾部落到谓语动词上——贪心中段把
# 「农业农村局提供的编」卷进地址（号 后缀收尾），的截断后残留「提供」。
# 真实地址不含尾动词；只收文书高频双字谓语，单字动词不收（误伤面大）。
_ADDR_TAIL_PRED_RE = re.compile(r"(?:提供|公布|出具|出示|提交|印发|颁发|报送)$")
# r435：地址命中经全部后处理后以机关尾字收尾（「烟台市农业农村局」）——
# 本质是机构名而非地址，转 ORG 类型走机构假名（同跨度 ORG 候选合并），
# 避免机构名被当地址假名化。只收单字机关尾（局/厅/委/办/署）；
# 队/所/中心等兼作地址尾（生产队/招待所/xx中心），不收。
_ADDR_ORG_TAIL_RE = re.compile(r"(?:局|厅|委|办|署)$")
# r435（r009 审计 P1）：地址命中内部的机关名尾——用于 [机关][动词链]
# [真地址] 结构的切割（见 _post_addr 注释）。多字机关尾全收；「法院街」
# 类街名其后无区划令牌，切割条件不触发，安全。
_ADDR_ORG_PREFIX_TAIL_RE = re.compile(
    r"(?:管委会|办事处|派出所|检察院|法院|中心|集团|公司|银行|医院|学校|"
    r"大学|大队|中队|支队|局|厅|委|署)"
)
# r435：强地址令牌——道路/门牌/村级（机关切割的触发条件，见 _post_addr）。
# 故意不含 市/区（「全市/全区」是范围词不是地址）。
_ADDR_STRONG_TOKEN_RE = re.compile(
    r"[一-龥]{0,6}(?:路|道|街|巷|弄|号|栋|幢|单元|室|大厦|广场|园区|苑|庄|"
    r"桥|村|镇|乡|县|省|社区|屯|寨|组|队)"
)


def _addr_tail_of_prefix(prefix: str) -> str:
    """r007：机构命中被 _split_org_address 剥掉的前缀里取地址式尾部。

    前缀形态：「蓬莱市大辛店镇」（纯区划）、「张骏良等对烟台市蓬莱区」
    （人名+连接词+区划）、「当事人：XX市XX镇」（标签+区划）。取最后一个
    区划词向左扩展到连接词/标点/非 CJK 边界——保证地址前缀不再两头落空。
    """
    last = None
    for mm in re.finditer(r"(?:省|市|区|县|镇|乡|街道|村|社区|屯|寨|组|队|旗)", prefix):
        last = mm
    if last is None or last.end() != len(prefix):
        return ""
    start = 0
    for j in range(last.start() - 1, -1, -1):
        ch = prefix[j]
        if ch in "对向与和及或把被为至从自经因在将等是其，。、；：：（()）【】〔〕【】！？\t\x00" \
                or not ("一" <= ch <= "鿿"):
            start = j + 1
            break
    tail = prefix[start:]
    return tail if len(tail) >= 3 else ""


def _post_addr(name: str) -> Optional[str]:
    # r006：法院/政府结尾的「地址」命中先做救济前导剥离——救济句式
    # 「依法直接向昌黎县人民法院」会被地址通道左滑吞成
    # 「法直接向昌黎县人民法院」，剥离后与 ORG 命中同 span，仲裁时
    # ORG（0.64）胜出，句式骨架「依法直接向」原样保留。
    name = _trim_relief_lead(name)
    # 注意顺序：先剥 _ADDR_LEAD_BLOCK 的精确公文短语（「经营场所位于」等），
    # 再走 _trim_leading_org 的通用功能词——否则「经」字会先被 _LEAD_FUNCS
    # 吃掉（经∈功能字），导致「经营场所」块词表匹配不上。
    t = _trim_addr_lead(name)
    t = _trim_leading_org(t)
    # r435（r009 审计 P1）：地址命中吞入「机关名+动词链」前缀——
    # 「武汉市文化和旅游局执法人员依法对位于武汉市硚口区…」「农业农村局
    # 移送东营市…」整段卷进地址；_trim_addr_head 的功能字重定起点被机关
    # 名内部的区划令牌（武汉市）卡住（前缀含「对」但首个令牌落在机关名
    # 里）。机关名之后若仍出现区划头，必是 [机关][动词链][真地址] 结构，
    # 切到最后一个机关尾之后（仅收窄；真地址不含机关尾字）。
    _org_cut = None
    for _om in _ADDR_ORG_PREFIX_TAIL_RE.finditer(t):
        _rest = t[_om.end():]
        # 切割触发（任一）：
        #   ① 强地址令牌（路/号/村/镇级）——「…旅游局执法人员依法对位于
        #      武汉市硚口区解放大道628号」；
        #   ② 后继以引导词链开头（执法人员/核查/移送…）——「农业农村局
        #      执法人员核查烟台市」的「烟台市」是裸市名、无道路令牌。
        # 「市生态环境局公布的全市」类机关谓语两条都不满足，不切割。
        if (_ADDR_STRONG_TOKEN_RE.search(_rest)
                or _ORG_LEAD_BLOCK_RE.match(_rest)
                or _LEAD_FUNCS.match(_rest)):
            _org_cut = _om
    if _org_cut is not None:
        t = t[_org_cut.end():]
        t = _trim_addr_lead(t)
        t = _trim_leading_org(t)
    # 二次剥块：前一轮剥掉「当事人」等功能词后，可能暴露出「住在 / 住址」
    # 这类当初因不处在串首而没被剥掉的短语（如「当事人住在钟楼北路1号」）。
    t = _trim_addr_lead(t)
    t = _trim_addr_head(t)
    t = _trim_addr_tail(t)
    # r007：叶子终端之后的越界截断（详见 _ADDR_OVERMATCH_*_RE 注释）
    _cands_om = [m for m in (_ADDR_OVERMATCH_LEAF_RE.search(t),
                             _ADDR_OVERMATCH_LEAF2_RE.search(t),
                             _ADDR_OVERMATCH_DOOR_RE.search(t),
                             _ADDR_POI_PRED_RE.search(t)) if m]
    if _cands_om:
        _om = min(_cands_om, key=lambda mm: mm.start())
        t = t[:_om.start()]
    # r008（r007 审计 P2）：地址命中中部的「的」截断——「考核依据为市生态
    # 环境局公布的全市」类贪心匹配把动宾/偏正结构卷进地址；真实地址几乎
    # 不含「的」，在其前截断保留真实地址段。
    _de = t.find("的")
    if _de > 0:
        t = t[:_de]
    # r435（r008 遗留 P2）：的截断后残留的尾动词——「烟台市农业农村局提供」
    # 的贪心中段吃到「编号」的「号」（地址后缀收尾），的截断把尾部停在
    # 「提供」上；真实地址不含尾动词，截掉后由机构尾守卫转 ORG 接管。
    t = _ADDR_TAIL_PRED_RE.sub("", t)
    # r008（r007 审计 P2）：行政级词守卫——「省级或省级以上市」「市对区」
    # 是**级别/对比**表述而非地名（省/市/区前是「级/对/以上」等功能字），
    # 整段拒绝，避免「须提供省级…市」被当成五级地址假名化。
    if _ADDR_LEVEL_WORD_RE.search(t):
        return None
    # 「标签：地址」收尾（「登记地址：登州路67号」→「登州路67号」）
    t = _ADDR_LABEL_RE.sub("", t, count=1)
    # 前置介词收尾（「于北大街1号」→「北大街1号」）
    t = _ADDR_PREP_RE.sub("", t, count=1)
    # 地址尾部冗余行政级（"区市" -> "区"，"市区" -> "市"，"区县" -> "区"）
    if t.endswith("区市") or t.endswith("市区"):
        t = t[:-2] + t[-2:-1]
    elif t.endswith("区县"):
        t = t[:-2] + "区"
    # r022 审计 P2：尾部泛称收窄——「山东省农村信用社联合社」的分支A
    # 地址命中贪心吃到「农村」（「农」落中段、「村」作后缀），产出
    # 「某村」脏串且吞掉后续机构名头。真实地址不以泛称「农村」收尾
    # （具体村名是「农村」前的专名，如「大辛店镇康荀村」）；泛称尾巴
    # 截掉后由 ORG 路收治机构全称。同族「城乡/乡镇」泛称一并处理。
    if t.endswith(("农村", "城乡", "乡镇")):
        _short = t[:-2]
        if _short and any(c in _DIV_TAILS for c in _short):
            t = _short
    return t or None


def _apply_post(raw: str, m: "re.Match", proc, min_len: int):
    """对正则命中做前置清洗并重算区间；返回 (new_start, new_end, trimmed) 或 None。

    raw 可能含折叠哨兵 \\x00 与空白，清洗时一并跳过，并把清洗后的区间映射回原文坐标。
    """
    mapping = [ri for ri, ch in enumerate(raw) if ch not in _SEP_CHARS]
    clean = "".join(raw[ri] for ri in mapping)
    trimmed = proc(clean)
    if not trimmed or len(trimmed) < min_len:
        return None
    ci = clean.find(trimmed)
    if ci < 0:
        return None
    new_start = m.start() + mapping[ci]
    new_end = m.start() + mapping[ci + len(trimmed) - 1] + 1
    return new_start, new_end, trimmed

# 人名：姓氏 + 1~3 个名字字（允许 · 与折叠空白）
_PERSON_CORE = (
    r"(?:[一-龥]{2}|[一-龥])"          # 复姓或单姓
    r"(?:" + G + r"[一-龥]){1,3}"
)
RE_PERSON = re.compile(_PERSON_CORE)

# 执法人员姓名：上下文关键词/职务词后紧跟的人名
RE_OFFICER_NAME_CTX = re.compile(
    r"(?:" + "|".join(POSITION_WORDS) + r")"
    r"[\x00\s:：]*"
    r"([一-龥]{2,4})"
)

# r612：司法监察系称谓后人名（与行政执法系同构）。默认不启用；
# 引擎候选层在 JUDICIAL_NAME 关闭时**仍用本正则**抑制 PERSON 误脱。
RE_JUDICIAL_NAME_CTX = re.compile(
    r"(?:" + "|".join(sorted(JUDICIAL_POSITION_WORDS, key=len, reverse=True)) + r")"
    r"[\x00\s:：]*"
    # r612：懒惰 2-4 字——首版贪婪把「审判长张伟宣布」吞成「张伟宣布」，
    # is_plausible 拒→区间空→抑制失效（实测）。职务标签本身是强信号，
    # 与 _RESPONSIBLE_TITLE 同口径优先取短名；显式启用侧由
    # _judicial_name_at 按 is_plausible 在 2~4 字内取最长合法值。
    r"([一-龥]{2,4}?)"
)

# r486 审计 P1：负责人/法定代表人栏人名确定性规则——NER 对「法定代表人:
# 某某」的短人名识别不稳定（r486 实测 4/30 处漏替：罕见姓+2 字名、表格
# 单元格短名），同批其余同格式均已替换，形成「假信用代码+真人名」错配行。
# 与 OFFICER_NAME_CTX 同构（标签+冒号+人名），按 PERSON 高分命中。
_RESPONSIBLE_TITLE = (
    r"法定代表人姓名|法定代表人|主要负责人|负责人|经营者|"
    r"业主|投资人|执行董事|监事"
)
RE_RESPONSIBLE_CTX = re.compile(
    r"(?:" + _RESPONSIBLE_TITLE + r")"
    r"[\x00\s:：]*"
    r"([一-龥]{2,4})(?![一-龥])"
)

# ---------------------------------------------------------------- 规则结果


class RuleHit:
    __slots__ = ("type", "start", "end", "text", "score", "category")

    def __init__(self, type_: str, start: int, end: int, text: str, score: float,
                 category: str = ""):
        self.type = type_
        self.start = start
        self.end = end
        self.text = text
        self.score = score
        # r488：PRODUCT 品类（农药/水产/肥料/种子/通用）——引号品牌名匹配时
        # 按邻接品类词编码，驱动假名池选品（类别保真：农药假名仍是农药名）。
        # 其余类型恒为 ""。
        self.category = category

    def __repr__(self) -> str:  # pragma: no cover
        return f"<{self.type} {self.text!r} {self.score}>"


def _clean(text: str) -> str:
    """去掉匹配串中的折叠哨兵与分隔符，得到纯实体文本。"""
    return _RE_CLEAN.sub("", text)


# ---------------------------------------------------------------- 主入口

# CJK 族必要字门控（第54轮性能优化）：与 @ / http 门控同构的单向安全门控——
# 正则必含的词在块内不存在 ⇒ 该正则必无匹配，直接跳过 finditer：
#   · RE_ORG 的实体必以 ORG_SUFFIXES 某后缀结尾
#   · RE_ADDRESS / RE_ADDRESS_A 分支A 必含区划词（省/市/区/…）、分支B 必含
#     门牌尾词（号/楼/室/…）——两者都在 ADDR_SUFFIX_RE 词集内
#   · RE_OFFICER_NAME_CTX 必含 POSITION_WORDS 某职务词
#   · RE_PLATE 第二字必为字母（has_alnum 门控）
# 真实案卷门控否定率（tests/perf_breakdown.py）：ORG 87%、ADDR 80%、职务 92%。
# 门控只做「否定跳过」，通过时行为与原正则完全一致（perf_diff 校验语义不变）。
_GATE_ORG_SUF = re.compile(_ORG_SUFFIX_RE + r"|[一-龥]{2}中心")
_GATE_ADDR_WORD = re.compile(ADDR_SUFFIX_RE)
_GATE_POSITION = re.compile("|".join(re.escape(w) for w in POSITION_WORDS))
# r612：司法监察系门控——长词优先（书记员先于书记，避免司法词被行政词抢）。
_GATE_JUDICIAL = re.compile("|".join(
    re.escape(w) for w in sorted(JUDICIAL_POSITION_WORDS, key=len, reverse=True)))


def judicial_name_ranges(folded: str) -> List[Tuple[int, int]]:
    """司法监察称谓后的人名区间（r612，供引擎候选层抑制 PERSON 用）。

    只返回**人名本体**的 (start, end)，不含职务词；名字须过人名合理性
    守卫，与规则层 OFFICER_NAME 同口径，避免把「审判长宣布」这类叙述
    误当姓名。默认关时本函数照常调用——正是「不脱敏」得以成立的关键。
    """
    from .rules_person import is_plausible_person_name
    if not _GATE_JUDICIAL.search(folded):
        return []
    out: List[Tuple[int, int]] = []
    for m in RE_JUDICIAL_NAME_CTX.finditer(folded):
        seg = _clean(m.group(1))
        if not is_plausible_person_name(seg):
            continue
        # 懒惰首次命中的 2 字必合法时只取一个区间；否则按最长合法前缀
        # 扩展（如「欧阳明月」4 字名），用 (start, start+len) 覆盖所有形态。
        best = seg
        for extra in range(len(seg), 4):
            nxt = folded[m.start(1): m.start(1) + extra + 1]
            if is_plausible_person_name(_clean(nxt)):
                best = _clean(nxt)
            else:
                break
        out.append((m.start(1), m.start(1) + len(best)))
    return out


def match_rules(folded: str, cfg) -> List[RuleHit]:
    """
    在折叠文本上跑全部启用的规则，返回候选命中。

    score 越大优先级越高：
        1.00 带校验位通过的（身份证/统一社会信用代码/银行卡）
        0.95 上下文强命中（执法证号、执法人员姓名）
        0.80 结构化弱校验（手机、邮箱、车牌、案号）
        0.60 词典/形态（人名、机构、地址）
    """
    hits: List[RuleHit] = []

    def add(type_: str, m: re.Match, score: float, group: int = 0) -> None:
        text = m.group(group)
        s, e = m.span(group)
        if s < 0:
            return
        if not text:
            return
        hits.append(RuleHit(type_, s, e, text, score))

    enabled = cfg.enabled

    # --- 字符类门控（性能：真实案卷约 78% 段落是纯 CJK 散文，无数字无字母，
    #     但下方 15+ 条数字/字母依赖型正则仍会对每段做全量 finditer。
    #     门控为**单向安全**设计：门控否定 ⇒ 对应正则在该文本上必无匹配。
    #     · 必含数字的族（USCC 有 6 位区划码、CASE_NO 有 20xx 年份、
    #       DOC_NO 中段强制 \d、PASSPORT 有 8 位数字…）：has_digit
    #     · SOCIAL 账号可纯字母（zhang_wei）：has_alnum（⊇ has_digit）
    #     · EMAIL 必含 @ / URL 前缀只有 http(s):// 与 www.：C 层子串判定
    #     · ORG/ADDRESS/PERSON/OFFICER_NAME/PLATE 由 CJK 锚定，不做门控。
    #     perf_diff 会逐字节校验开关前后语义一致。
    has_digit = _GATE_DIGIT.search(folded) is not None
    has_alnum = has_digit or _GATE_ALNUM.search(folded) is not None
    # r113：中文数字电话唤醒（仅电话族，见上方门控注释）
    has_cn_run = _GATE_CN_RUN.search(folded) is not None
    # CJK 族必要字门控（r54）：上部门控正则的否定 ⇒ 对应正则必无匹配
    has_org_suf = _GATE_ORG_SUF.search(folded) is not None
    has_addr_word = _GATE_ADDR_WORD.search(folded) is not None
    # r006：法规固定搭配保护区间（ORG/ADDRESS 命中与其重叠即跳过）。
    legal_protected = prepare_ranges(
        [(m.start(), m.end()) for m in _LEGAL_PROTECT_RE.finditer(folded)])
    has_position = _GATE_POSITION.search(folded) is not None

    # --- 身份证（校验位）
    if has_digit and "ID_CARD" in enabled:
        _id_hits = list(RE_ID_CARD.finditer(folded))
        # J-0204：扫描件 OCR 常把 0 读成 O/Q/D、1 读成 l/I 等，原串不匹配
        # 纯数字正则。仅当原串**没有任何合法证件号命中**且含混淆字符时，
        # 用等长归一化串兜底再跑一次——span 位置一一对应，不破坏等长替换。
        if not _id_hits:
            from .ocr_confusable import has_confusable as _has_conf
            from .ocr_confusable import normalize_for_detection as _norm_conf
            if _has_conf(folded):
                _norm = _norm_conf(folded)
                _id_hits = list(RE_ID_CARD.finditer(_norm))
        for m in _id_hits:
            raw = _clean(m.group(0))
            from .ocr_confusable import normalize_for_detection as _norm_raw
            if is_valid_id_card(_norm_raw(raw)):
                add("ID_CARD", m, 1.0)
            else:
                # r86：校验位不过的 18 位号不再静默丢弃。
                # 业界通行做法是「降级为疑似 + 人工复核」而不是直接放过：
                # 格式全对但校验位错的，可能是手写笔误/历史录入错误，也可能是
                # 订单号/内部工号这类长数字——两种情况都不能由程序替人拍板。
                # 这里只产出「疑似」候选：engine 会把它单独收进疑似清单，
                # **不参与替换**（原文保持不动），由人工核对后决定。
                # r362：loose_detection 开启时，若号码左邻是明确证件语境词
                # （身份证号/公民身份号码等），视为确系证件号并强制替换——
                # 这类位置几乎不可能是订单号，残留完整号码风险更高。
                ctx = folded[max(0, m.start() - 12): m.start()]
                if (getattr(cfg, "loose_detection", False)
                        and re.search(r"身份证|公民身份|身份证件|身份号码", ctx)):
                    add("ID_CARD", m, 0.80)
                else:
                    add("ID_CARD_SUSPECT", m, 0.45)

        # 15 位旧版身份证：格式+区划合法，且需证件语境词（无校验位，防流水号误伤）
        for m in RE_ID_CARD_15.finditer(folded):
            raw = _clean(m.group(1))
            if not is_valid_id_card_15(raw):
                # 同样降级为疑似：15 位无校验位，格式对但区划/日期不合法的，
                # 可能是一串流水号，也可能是旧证号写错——交给人看。
                add("ID_CARD_SUSPECT", m, 0.45, group=1)
                continue
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _ID15_CTX_RE.search(ctx):
                add("ID_CARD", m, 0.90, group=1)

    # --- 统一社会信用代码（校验位）
    if has_digit and "USCC" in enabled:
        for m in RE_USCC.finditer(folded):
            raw = _clean(m.group(0))
            if not is_valid_uscc(raw):
                continue
            # 纯数字 18 位串约 1/31 概率碰过 GB32100 校验（借鉴 Presidio 上下文增强：
            # 弱形态命中必须有上下文背书）。真实 USCC 第 9 位起为组织机构代码、
            # 几乎必含字母，不受影响；纯数字候选要求附近有信用代码类关键词。
            if raw.isdigit():
                ctx = folded[max(0, m.start() - 25): m.end() + 25]
                if not any(k in ctx for k in ("信用代码", "纳税人", "纳税识别", "执照", "统一社会")):
                    continue
            add("USCC", m, 1.0)

    # --- 银行卡号（Luhn）
    if has_digit and "BANK_CARD" in enabled:
        for m in RE_BANK_CARD.finditer(folded):
            if luhn_ok(m.group(0)):
                add("BANK_CARD", m, 0.95)
        # r70：空格/间隔号分组变体（OCR 扫描件）
        for m in RE_BANK_CARD_SP.finditer(folded):
            raw = _clean(m.group(0))
            if not luhn_ok(raw):
                continue
            # 18 位身份证恰好落在 13~19 位区间，可能同时满足本变体形状；
            # 若本身是合法身份证则让 ID_CARD 独占，避免双标（见身份证分支）。
            if len(raw) == 18 and is_valid_id_card(raw):
                continue
            add("BANK_CARD", m, 0.95)

    # --- 执法证号：上下文优先
    if has_digit and "OFFICER_ID" in enabled:
        for m in RE_OFFICER_ID_CTX.finditer(folded):
            # r779 落地4：格式合理性门控（排除全同/等差噪声号）
            if not plausible_officer_id(_clean(m.group(1))):
                continue
            add("OFFICER_ID", m, 0.96, group=1)
        # 裸号兜底：11 位数字且窗口内有"执法"字样
        for m in RE_OFFICER_ID_BARE.finditer(folded):
            raw = _clean(m.group(1))
            # 排除手机号（1[3-9] 开头的 11 位）：它们应判为电话而非执法证号
            if RE_PHONE_MOBILE.fullmatch(raw):
                continue
            # r779 落地4：格式合理性门控
            if not plausible_officer_id(raw):
                continue
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if "执法" in ctx or "证号" in ctx or "证件" in ctx:
                add("OFFICER_ID", m, 0.90, group=1)

    # --- 电话（r113：含中文数字混淆形态，门控单独放宽）
    if (has_digit or has_cn_run) and "PHONE" in enabled:
        for m in RE_PHONE_INTL.finditer(folded):
            add("PHONE", m, 0.85)
        # r362：宽松模式用多分隔符正则替换标准手机号正则（不是追加，避免重复命中）
        mobile_re = (RE_PHONE_MOBILE_LOOSE
                     if getattr(cfg, "loose_detection", False)
                     else RE_PHONE_MOBILE)
        for m in mobile_re.finditer(folded):
            add("PHONE", m, 0.85)
        for m in RE_PHONE_400.finditer(folded):
            add("PHONE", m, 0.85)
        # r150：国际电话格式——+1-202-555-0123 / +44-20-7946-0958
        for m in RE_PHONE_INTL_GENERIC.finditer(folded):
            add("PHONE", m, 0.70)
        for m in RE_PHONE_LAND.finditer(folded):
            add("PHONE", m, 0.70)

    # --- 邮箱（必含 @，C 层子串门控）
    if "@" in folded and "EMAIL" in enabled:
        for m in RE_EMAIL.finditer(folded):
            add("EMAIL", m, 0.85)

    # --- 网址/链接（在线文书、证据链接；正则即可靠，借鉴 pii.engineer
    #     "Simple regex for emails/IPs beats NER every time"）
    #     前缀只有 http(s):// 与 www. 两种，C 层子串门控绝对安全。
    if ("http" in folded or "www" in folded) and "URL" in enabled:
        for m in RE_URL.finditer(folded):
            add("URL", m, 0.90)

    # --- IP 地址：格式合法 + 上下文词（防软件版本号 2.3.1.4 误伤）
    if has_digit and "IP_ADDR" in enabled:
        for m in RE_IP.finditer(folded):
            if not is_valid_ipv4(m.group(1)):
                continue
            # 版本号守卫：点分串紧邻「版本」且非网络语境（无 IP/地址 词）时，
            # 视为软件版本号而非 IP（如 软件版本号2.3.1.4）。
            pre = folded[max(0, m.start() - 6): m.start()]
            if "版本" in pre and "IP" not in pre and "地址" not in pre:
                continue
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _IP_CTX_RE.search(ctx):
                add("IP_ADDR", m, 0.90, group=1)

    # --- 护照/通行证（字母+8 位数字，需证件语境词守卫）
    if has_digit and "PASSPORT" in enabled:
        for m in RE_PASSPORT.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _PASSPORT_CTX_RE.search(ctx):
                add("PASSPORT", m, 0.85, group=1)

    # --- 证件号族补全（J-0205/J-0192，均需证件语境词守卫防流水号误报）
    # 上下文窗口取 ±25 字，与护照同口径；各类型默认关（OPTIONAL_ENTITIES），
    # 不影响默认产物字节（e2e digest 零变化）。
    if has_digit and "DRIVER_LICENSE" in enabled:
        for m in RE_DRIVER_LICENSE.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _DRIVER_LICENSE_CTX_RE.search(ctx):
                add("DRIVER_LICENSE", m, 0.82, group=1)
    if has_alnum and "TAX_ID" in enabled:
        for m in RE_TAX_ID.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _TAX_ID_CTX_RE.search(ctx):
                add("TAX_ID", m, 0.80, group=1)
    if has_digit and "MEDICAL_ID" in enabled:
        for m in RE_MEDICAL_ID.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _MEDICAL_ID_CTX_RE.search(ctx):
                add("MEDICAL_ID", m, 0.78, group=1)
    if has_alnum and "PROFESSIONAL_ID" in enabled:
        for m in RE_PROFESSIONAL_ID.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _PROFESSIONAL_ID_CTX_RE.search(ctx):
                add("PROFESSIONAL_ID", m, 0.80)

    # --- 竞品实体字典对照补齐（J-0163，全部需语境词守卫防误报）
    # MAC 形态自带分隔符，误报极低但仍要求网络语境；其余纯数字/字母串一律语境锚定。
    if has_alnum and "MAC" in enabled:
        for m in RE_MAC.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _MAC_CTX_RE.search(ctx):
                add("MAC", m, 0.85, group=1)
    if has_alnum and "VIN" in enabled:
        for m in RE_VIN.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _VIN_CTX_RE.search(ctx):
                add("VIN", m, 0.82, group=1)
    if has_digit and "IMEI" in enabled:
        for m in RE_IMEI.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _IMEI_CTX_RE.search(ctx):
                add("IMEI", m, 0.80, group=1)
    if has_alnum and "MILITARY_ID" in enabled:
        for m in RE_MILITARY_ID.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _MILITARY_ID_CTX_RE.search(ctx):
                add("MILITARY_ID", m, 0.85, group=1)
    if has_alnum and "ORG_CODE" in enabled:
        for m in RE_ORG_CODE.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _ORG_CODE_CTX_RE.search(ctx):
                add("ORG_CODE", m, 0.80, group=1)
    if has_digit and "BUSINESS_REG" in enabled:
        for m in RE_BUSINESS_REG.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _BUSINESS_REG_CTX_RE.search(ctx):
                add("BUSINESS_REG", m, 0.80, group=1)
    if has_digit and "HOME_PERMIT" in enabled:
        for m in RE_HOME_PERMIT.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _HOME_PERMIT_CTX_RE.search(ctx):
                add("HOME_PERMIT", m, 0.80, group=1)
    if has_digit and "CUSTOMS_NO" in enabled:
        for m in RE_CUSTOMS_NO.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _CUSTOMS_NO_CTX_RE.search(ctx):
                add("CUSTOMS_NO", m, 0.80, group=1)
    if has_alnum and "MED_INST" in enabled:
        for m in RE_MED_INST.finditer(folded):
            ctx = folded[max(0, m.start() - 25): m.end() + 25]
            if _MED_INST_CTX_RE.search(ctx):
                add("MED_INST", m, 0.78, group=1)

    # --- 车牌（第二字必字母，has_alnum 门控）
    if has_alnum and "PLATE" in enabled:
        for m in RE_PLATE.finditer(folded):
            add("PLATE", m, 0.80)
        # r150：国际车牌格式——英式 AB12 CDE / 美式 ABC-1234 / 欧盟 AB 1234 CD
        # 需上下文词守卫（车牌/Plate/号牌），防裸字母数字串误报
        _PLATE_CTX = ("车牌", "車牌", "plate", "Plate", "号牌", "車牌號", "license plate")
        for m in RE_PLATE_INTL.finditer(folded):
            ctx = folded[max(0, m.start() - 20): m.end() + 20]
            if any(k in ctx for k in _PLATE_CTX):
                add("PLATE", m, 0.60)

    # --- 案号（年份锚定，必含数字）
    if has_digit and "CASE_NO" in enabled:
        for m in RE_CASE_NO.finditer(folded):
            # group 1 = 去掉「案号：」标签后的案号本体（标签保留可读性）
            if not (m.group(1) and m.group(1).strip()):
                continue
            s, e = m.span(1)
            # 向左延展机构简称前缀（烟农肥料交 / 烟蓬农（肥料）罚告）：
            # 逐字守卫挡掉句首动词（避免「当事人收到…」整段吞入），
            # 且能成对跨过括号，使「（肥料）」这类夹在类型里的括号留在脱敏区内。
            ls = _extend_case_prefix(folded, s)
            hits.append(RuleHit("CASE_NO", ls, e, folded[ls:e], 0.80))
        # r623（网络语料换行案号补召）：FoldedText 把换行当硬边界（防跨行
        # 人名误连，r016 决策），但 md 文书里「〔\n2013\n〕\n16\n号」
        # 这类排版换行案号因此漏识别，审计按 normalize_for_key 去空白后
        # 又拼回成键报真残留。这里仅在 folded 含换行时构造去换行视图，
        # 用同一 RE_CASE_NO 补召，只登记「原文区间含换行」的新候选；
        # 无换行文本零行为变化、零性能开销。
        if "\n" in folded:
            _case_chars, _case_pos = [], []
            for _i, _ch in enumerate(folded):
                if _ch in "\r\n":
                    continue
                _case_chars.append(_ch)
                _case_pos.append(_i)
            _case_norm = "".join(_case_chars)
            for _m in RE_CASE_NO.finditer(_case_norm):
                if not (_m.group(1) and _m.group(1).strip()):
                    continue
                _s0, _e0 = _m.span(1)
                _s, _e = _case_pos[_s0], _case_pos[_e0 - 1] + 1
                _raw = folded[_s:_e]
                if "\n" not in _raw:
                    continue  # 普通形态已由上面的主路径覆盖
                if any(h.start < _e and h.end > _s for h in hits):
                    continue  # 与既有候选重叠，不重复登记
                # r626：与主路径同口径收纳机关名前缀（跨行形态也一样）
                _ls = _extend_case_prefix(folded, _s)
                hits.append(RuleHit("CASE_NO", _ls, _e, folded[_ls:_e], 0.80))

    # --- 文书/证据编号（抽样单、检验报告等附随文书流水号，须带 编号/No. 引导词）
    if has_digit and "DOC_NO" in enabled:
        for m in RE_DOC_NO.finditer(folded):
            if m.group(1) and m.group(1).strip():
                add("DOC_NO", m, 0.85, group=1)
        # 无引导词但紧跟文书标题的编号（YT2025076的《……抽样单》）
        for m in RE_DOC_NO_BARE.finditer(folded):
            if m.group(1) and m.group(1).strip():
                add("DOC_NO", m, 0.85, group=1)

    # --- 社交通信账号（微信号/QQ/支付宝）：平台词+分隔符+账号形态 三重守卫。
    #     分数低于电话（0.85）：「微信号：13800138000」这类电话形态账号
    #     仲裁时让位给 PHONE，避免同一串被两种类型争抢。
    #     账号本体必含字母或数字（字母起头 ID 或纯数字），has_alnum 门控安全。
    if has_alnum and "SOCIAL" in enabled:
        for m in RE_SOCIAL.finditer(folded):
            if m.group(1) and m.group(1).strip():
                add("SOCIAL", m, 0.82, group=1)

    # --- 机构（实体必含机构后缀，无后缀词的块直接跳过 finditer）
    if has_org_suf and "ORG" in enabled:
        # r470：主循环原始匹配区间——中心循环的重叠判据（主循环 salvage
        # 会收窄 name 区间，「购物艺术中心L6层…公司」salvage 后只剩尾部，
        # 与中心短命中不重叠；但原始匹配含地标，中心命中必须让位）。
        _org_raw_spans = []

        def _emit_org(m):
            res = _apply_post(m.group(0), m, _post_org, 4)
            if res is None:
                return
            s, e, name = res
            # r696（大功能·CASE_NO 全形态残留根治）：案号尾字「号」不卷入机构名——
            # 「（南环马罚告字〔2025〕2号江城半岛合作社」形态中 ORG 正则左端吞案号
            # 尾字「号」成「号江城半岛合作社」，与案号 span 重叠仲裁致案号整体漏脱
            # （rj696-rj717 CASE_NO 全形态残留主因）。命中以「号」起且前文是案号尾
            # （年份括号+代字+序号+号）→ 收窄起点跳过「号」，案号 span 得以存活。
            if name.startswith("号") and s > 0 and folded[s - 1].isdigit():
                _tail = folded[max(0, s - 25):s]
                if re.search(
                        r"(?:[（(\[〔]\s*20\d{2}\s*[）)\]〕]|第\s*20\d{2}\s*年)"
                        r"[\u4e00-\u9fa5A-Za-z0-9\x00\-‐-―_]{0,20}?_?\d{1,6}$",
                        _tail):
                    s += 1
                    name = name[1:]
            # r435（r009 审计 P2）：门牌/楼层噪声——lazy 左端匹配会把噪声段
            # 连同公司后缀整段卷进；切到最后噪声片之后 salvage，失败才拒绝。
            # 注意局部变量不可叫 _clean（与模块级 _clean() 清洗函数撞名，
            # 会让整个 match_rules 里对它的既有调用变 UnboundLocal）。
            if _ORG_ROOM_NOISE_RE.search(name):
                _clean_org = _org_strip_room_noise(name)
                if _clean_org is None:
                    return
                s = e - len(_clean_org)
                name = _clean_org
            # r020 审计 P1：边界吞字——lazy 左端把「执行人/申请执行人/
            # 民事判决确定的」等角色词前缀卷进机构名（「执行人刘震与被
            # 执行人合肥众投…」），错误键进映射表后 r015 子串召回把
            # 「执行人」单独替换成假名切片（「被青港海」类破坏）。
            # r468 审计 P1：不能整段拒绝——finditer 非重叠扫描会连内部
            # 干净机构名一起跳过（恒丰银行/悠果园公司明文泄漏实测），
            # 改为 salvage 收窄到干净尾段，收窄失败才拒绝。
            if _ENTITY_PREFIX_NOISE_RE.search(name):
                _clean_org = _org_strip_prefix_noise(name)
                if _clean_org is None:
                    return
                s = e - len(_clean_org)
                name = _clean_org
            # r469 审计 P2：键卫生复核（详见 _ORG_CORE_TAIL_JUNK 注）——
            # r021 中心类后缀扩容后 prose 脏键（「车辆归他的管理中心」类）
            # 整段命中进映射表，剥后缀残余 core 含虚词/叙述动词即拒绝。
            # r470 审计 P1：不能整段拒绝——「与济宁市恒丰物流经营部」类
            # 含连接词/角色词前缀的命中拒绝即明文泄漏（v1.0.230 脏键但
            # 至少脱敏）；与 r468 prefix-noise salvage 同构，切到噪声词
            # 终点后的干净尾段，收窄失败才拒绝。
            if _org_key_hygiene_bad(name):
                _clean_org = _org_strip_hygiene_noise(name)
                if _clean_org is None:
                    return
                s = e - len(_clean_org)
                name = _clean_org
            # r016：括号不成对的 ORG 命中拒绝——ORG 正则字符类含「（）()」，
            # 「笔录(于瑞莲」类左括号会被卷进机构名（右括号是边界），建立
            # 「笔录(友谊百货」类污染键后其 2-gram 继续扩散（实测
            # 「调查笔录」被召回成「调查汉江」）。文件名括注（人物注记/
            # 序号）是结构分隔符不是机构名成分；正常含括号机构名
            # 「XX公司（分公司）」成对保留。
            # J851 记档：噪声 851 case1「合同包1(2026年度XX部分）」形态
            # 残留——lazy 28 字长候选吞掉短键区域，r016 拒绝后短键一并
            # 漏召；但剥后键含嵌套括注不成对，salvage 三验未改变行为
            # （_post_org 对「2(2026年」起候选已有剥离能力），维持原语义
            # 待 J852 instrument 深挖（monkeypatch spy 逐守卫定位）。
            if name.count("(") != name.count(")") or name.count("（") != name.count("）"):
                return
            if name in JUDICIAL_STOPWORDS:
                return
            # r006：法规固定搭配（县级以上人民政府等）不作为机构命中
            if legal_protected and _overlaps_any(s, e, legal_protected):
                return
            # r006：法院/政府类机构 0.64 压地址 0.63——救济句式
            # 「依法直接向昌黎县人民法院」会被地址通道左滑吞成
            # 「法直接向昌黎县人民法院」，法院/政府机构让 ORG 胜出后
            # 地址命中因重叠被弃，句式骨架「依法直接向」得以保留。
            score = 0.64 if name.endswith(("人民法院", "人民政府")) else 0.62
            hits.append(RuleHit("ORG", s, e, name, score))
            # r007：机构命中被 _split_org_address 剥掉的地理前缀（「蓬莱市
            # 大辛店镇康荀农资经销处」剥出「康荀农资经销处」后前缀落地）
            # 不再两头发空——前缀含区划时补一条 ADDRESS 命中，走同一映射
            # 键（独立出现的镇名同键同假值），消除「半换半留」。
            if s > m.start() and "ADDRESS" in enabled:
                atail = _addr_tail_of_prefix(folded[m.start():s])
                if atail:
                    hits.append(RuleHit("ADDRESS", s - len(atail), s,
                                        atail, 0.63))

        for m in RE_ORG.finditer(folded):
            _org_raw_spans.append(m.span())
            _emit_org(m)
        # J848（J-0289）：股份类机构全称补召——r632 同范式（第二循环）。
        # RE_ORG lazy 左端在「中国银行」处最短完成（「银行」是后缀锚），
        # 中段「股份有限公司」整串==后缀被 r008 丢弃、尾段「福州市分行」
        # 独立成键——全称被切 3 段，中段 6 字系统性漏召（J827 T1/T3 双证）。
        # 全称长键直接登记（不查重叠——与既有短命中同类型包含），由仲裁层
        # r412 长者胜出自动收敛为单键。
        for m in RE_ORG_LTD_FULL.finditer(folded):
            _emit_org(m)
        # r632（网络语料跨行机构名补召）：md 文书排版换行把机构名
        # 打断（「中国证券监督管\n理委员会」），RE_ORG 字符类不含换行
        # 整串不命中，产物原文保留、审计折叠后拼回成键报真残留。
        # 与 r623 案号同范式：仅在 folded 含换行时构造去换行视图补召，
        # 只登记「原文区间含换行」的新候选；替身 match 的 group(0) 用
        # folded 原文区间（_apply_post 的 _SEP_CHARS 含 \n，坐标一致）。
        if "\n" in folded:
            _org_chars, _org_pos = [], []
            for _i, _ch in enumerate(folded):
                if _ch in "\r\n":
                    continue
                _org_chars.append(_ch)
                _org_pos.append(_i)
            _org_norm = "".join(_org_chars)

            class _NormSpan:
                def __init__(self, text, s, e):
                    self._t, self._s, self._e = text, s, e

                def group(self, _n=0):
                    return self._t

                def start(self, _n=0):
                    return self._s

                def end(self, _n=0):
                    return self._e

            for _m in RE_ORG.finditer(_org_norm):
                _s0, _e0 = _m.span()
                _s, _e = _org_pos[_s0], _org_pos[_e0 - 1] + 1
                if "\n" not in folded[_s:_e]:
                    continue  # 普通形态已由主路径覆盖
                if any(h.start < _e and h.end > _s for h in hits):
                    continue  # 与既有候选重叠，不重复登记
                _emit_org(_NormSpan(folded[_s:_e], _s, _e))
        # r470：中心类通用分支第二循环——只填主循环（枚举后缀）没有
        # 覆盖的缝隙。与主循环**原始匹配**或既有 ORG/ADDRESS 命中重叠的
        # 中心短命中一律让位（「购物艺术中心L6层…公司」类地标场景
        # 主循环已卷到公司后缀，中心短命中若采纳会把地标名独立
        # 假名化，r009 契约破坏）。
        for m in RE_ORG_CENTER.finditer(folded):
            if any(not (m.end() <= rs or m.start() >= re_)
                   for rs, re_ in _org_raw_spans):
                continue
            if _overlaps_any(m.start(), m.end(),
                             [(h.start, h.end) for h in hits
                              if h.type in ("ORG", "ADDRESS")]):
                continue
            _emit_org(m)

    # --- 地址（必含区划词或门牌尾词，无则跳过 finditer；
    #     分支B 门牌尾必含 \d，无数字段只跑分支A）
    if has_addr_word and "ADDRESS" in enabled:
        addr_re = RE_ADDRESS if has_digit else RE_ADDRESS_A
        for m in addr_re.finditer(folded):
            res = _apply_post(m.group(0), m, _post_addr, 5)
            if res is None:
                continue
            s, e, name = res
            # r468 审计 P1：r020 噪声守卫漏护规则 ADDRESS 路——NER 路与
            # ORG 路都有 _ENTITY_PREFIX_NOISE_RE 守卫，唯此处没有，实测
            # 「执行人程云名下位于合肥市瑶海区」脏键原样进映射表（r015
            # 子串召回把「执行人」切片替换，产「被青港海」类破坏）。
            # 同款守卫 + 尾段 salvage：收窄到区划锚起的干净地址，前缀
            # 角色词/人名保持可读（人名由 PERSON 路另行收治）。
            if _ENTITY_PREFIX_NOISE_RE.search(name):
                _clean_addr = _org_strip_prefix_noise(name)
                if _clean_addr is None:
                    continue
                s = e - len(_clean_addr)
                name = _clean_addr
            if name in JUDICIAL_STOPWORDS:
                continue
            # 「我辖区/本辖区/该辖区」是指示代词+泛称（谓语宾语），不是可定位的
            # 具体地址；真实地址写全名（蓬莱区某村）。不挡会与人名重叠争抢：
            # 「阿卜杜拉·热合曼系我辖区村民」里 ADDRESS 0.60 胜 PERSON 0.58，
            # 人名整体被仲裁挤掉（实测漏脱）。
            if _ADDR_PRONOUN_RE.search(name):
                continue
            # r452 审计 P2：泛指楼栋尾不是门牌地址——通用地址正则会把
            # 「张家庄村村委会旁一栋楼」整段卷入（修剪后残「会旁一栋楼」
            # 误脱）。「一/这/那/每/两/半/某+栋(楼)」是无限指楼栋。
            if re.search(r"[这那每一两半某]栋楼?$", name):
                continue
            # r006：法规固定搭配（县级以上人民政府等）不作为地址命中
            if legal_protected and _overlaps_any(s, e, legal_protected):
                continue
            # r89：0.60 → 0.63。实测（202606泽丰/202607康荀共 27 处地址残留）
            # 的根因是**仲裁优先级**：地址 0.60 < 机构名 0.62，而「地址」常被
            # 「机构名」包含（…烟台市农业农村局 / …泽丰农业生产资料有限公司），
            # 仲裁按分数优先 → 机构名胜出、地址因重叠被丢 → 地址整段没脱敏。
            # 地址是准标识符（单条不唯一，但组合后风险高），机构名漏掉的代价
            # 相对低（通常与地址同段已被覆盖），故让地址优先于机构名。
            # 仍低于 ID_CARD 1.0 / PHONE 0.85 / OFFICER_NAME 0.95 等强类型。
            # r435（r008 遗留 P2）：后处理落到机关尾字（「烟台市农业农村局」
            # ——的截断+尾动词截断后的剩余）是机构名而非地址，转 ORG 走
            # 机构假名；同跨度已有 ORG 候选时仲裁合并，语义正确不再误当地址。
            if _ADDR_ORG_TAIL_RE.search(name):
                hits.append(RuleHit("ORG", s, e, name, 0.62))
                continue
            hits.append(RuleHit("ADDRESS", s, e, name, 0.63))

    # --- r452 大功能：地址私密层级扩展（小区/POI、独立楼栋、裸村名） ---
    # 依据 r452 搜索轮（11 层级地址模型，隐私阈值=L5 门牌号起）+ r015/r016
    # 审计证据（小区名/楼栋/镇村名残留，r009 P2 遗留）。三型全部要求
    # **地址锚**（前 30 字窗口出现区划词/道路/引导词）——花园/广场/中心/
    # 大厦这类弱后缀的日常语义太常见（购物中心/花园餐厅/市民广场），
    # 无锚必误伤；强后缀（小区/苑/山庄/别墅/庄园/园区）自带地址语义可免锚。
    if "ADDRESS" in enabled and has_addr_word:
        for m in _ADDR_PRIVACY_RE.finditer(folded):
            s, e = m.span()
            name = m.group(0)
            # r452：引导词剥离——group1 贪婪左滑会把「他住在/位于/坐落于」
            # 卷进候选（「他住在阳光花园3号楼」整段匹配），剥离后锚窗口
            # 才落在真实前文上。
            for _lead in ("住在", "位于", "坐落", "地处", "家在", "家住", "住到",
                          "现住", "住址", "地址", "户籍地", "门牌"):
                _i = name.find(_lead)
                if _i != -1 and _i < len(name) - 2:
                    s += _i + len(_lead)
                    name = name[_i + len(_lead):]
                    break
            if legal_protected and _overlaps_any(s, e, legal_protected):
                continue
            # r452：「人民政府/县政府」类机构尾「府」不是小区——match 全文
            # 含「政府」时整段是机构名，交 ORG 通道处理。
            if "政府" in m.group(0):
                continue
            # 与已有 ORG/ADDRESS 命中重叠则跳过（既有全称优先，本分支只填缝隙）
            if _overlaps_any(s, e, [(h.start, h.end) for h in hits
                                    if h.type in ("ORG", "ADDRESS")]):
                continue
            suffix = m.group(2) or ""
            strong = suffix in _ADDR_PRIVACY_STRONG
            # 锚判定：前文窗口 OR group1 自身含**形态完整的行政区划**——
            # group1 贪婪左滑常把「莱阳市」这类区划吞进候选（「莱阳市姜格庄」），
            # 区划词本身就是地址锚。r452 审计 P1：不能用泛区划正则——
            # 「我县/该市/全市/我市」（代词+区划）与「回村」（动词+村）
            # 会被误当锚，产生「我县城」「张某回村后并未在家居」类整段误脱。
            if not strong and not (
                    _addr_anchor_near(folded, s)
                    or _GROUP1_DIV_RE.search(m.group(1) or "")):
                continue
            hits.append(RuleHit("ADDRESS", s, e, name, 0.63))
        # 裸村名型：[一-龥]{1,4}村，排除通用词，需锚或强村名结构
        for m in _VILLAGE_RE.finditer(folded):
            s, e = m.span()
            name = m.group(0)
            if legal_protected and _overlaps_any(s, e, legal_protected):
                continue
            if _overlaps_any(s, e, [(h.start, h.end) for h in hits
                                    if h.type in ("ORG", "ADDRESS")]):
                continue
            if name in _VILLAGE_COMMON or name[1:] in _VILLAGE_COMMON \
                    or name[-2:] in _VILLAGE_COMMON:
                continue
            if not _addr_anchor_near(folded, s):
                continue
            hits.append(RuleHit("ADDRESS", s, e, name, 0.63))
        # r017 审计 F003：纯区划链（市+区/县+镇）——两级链免锚，单级须锚
        for m in _DIV_CHAIN_RE.finditer(folded):
            s, e = m.span()
            name = m.group(0)
            if legal_protected and _overlaps_any(s, e, legal_protected):
                continue
            if _overlaps_any(s, e, [(h.start, h.end) for h in hits
                                    if h.type in ("ORG", "ADDRESS")]):
                continue
            if _DIV_PRONOUN_RE.match(name):
                continue
            # 泛指/占位成分不是具体地址：「烟台市辖区」（{2,6} 前缀可吞
            # 区划字，烟台市辖+区）、「XX市某区」「XX市城区」类。
            if any(g in name for g in ("某", "辖区", "城区", "乡村",
                                       "城镇", "郊区", "农村")):
                continue
            # 两级链（含两个区划词）形态完整免锚；单级须前窗锚
            n_div = len(re.findall(r"(?:省|市|县|区|镇|乡|街道|社区)", name))
            if n_div < 2 and not _addr_anchor_near(folded, s):
                continue
            hits.append(RuleHit("ADDRESS", s, e, name, 0.63))

        # r022 审计 P1：单级区划裸出现补召（须在 _DIV_CHAIN_RE 之后——
        # 「仙游县榜头镇」两级链 0.63 整体优先，单级短命中若先入 hits
        # 会因重叠让位把链命中挤掉，r017 县镇链实测回归）。分支A 要求
        # 「区划+地址后缀」连用，模板句「三、蓬莱区所有…」7 案卷一致
        # 残留；补 2-3 字专名+区/县 的单级命中。泛称由前一字挡词表拦截
        # （辖区/景区/园区/社区/城区/山区/厂区/校区/本市各区…）。
        # 分数 0.55 低于 ORG 0.62/链 0.63——只收治无竞争的裸区划。
        for m in _DIV_SINGLE_RE.finditer(folded):
            if m.group(0)[-2] in _DIV_SINGLE_BLOCK:
                continue
            if _overlaps_any(m.start(), m.end(),
                             [(h.start, h.end) for h in hits
                              if h.type in ("ORG", "ADDRESS")]):
                continue
            hits.append(RuleHit("ADDRESS", m.start(), m.end(),
                                m.group(0), 0.55))

    # --- 人名（形态 + 姓氏）
    if "PERSON" in enabled:
        # 机构区间整段已被 ORG 覆盖脱敏，其内部的人名片段（如「党山东」出自
        # 「中国共产党山东省委员会」）不再单独识别，避免把机构名误切成人名。
        org_ranges = [(h.start, h.end) for h in hits if h.type == "ORG"]
        # r307 / Z-0040：地址区间内的人名片段同样不该单独识别——
        # 「北京市朝阳区建国路五号」的 ADDRESS 覆盖整串，其内部
        # 「阳区建」「路五」会被误切成 PERSON。ORG 已如此处理，地址同理。
        addr_ranges = [(h.start, h.end) for h in hits if h.type == "ADDRESS"]
        hits.extend(_scan_persons(folded, exclude=org_ranges + addr_ranges,
                                 blacklist=getattr(cfg, "blacklist", ())))
        # J762（网络语料逐字换行人名补召）：表格窄列/签名栏把人名逐字
        # 换行（「王\n某\n银秘书臧\n某\n运」），FoldedText 把换行当硬边界
        # （r016 防误连决策），人名整串不识别，产物原文保留、审计
        # normalize_for_key 去空白后拼回成键报真残留（J760 batch-04
        # 「王某银」实证，单上下文可识别、全文件因换行漏识别）。与
        # r623 案号/r632 机构名同范式：仅在 folded 含换行时构造去换行
        # 视图跑同一路 _scan_persons，只登记「原文区间含换行」且去换行
        # 后 ≥3 字的新候选——2 字跨行误连面过大（换行点落在两个人名
        # 之间时姓+单字即可拼出假名），r016 风险不破；去换行后 ≥3 字
        # 与连续形态的主路径行为对齐（王某银 3 字可识别、王某 2 字豁免）。
        # 无换行文本零行为变化、零性能开销。
        # J761 压测相（AB/BA 实测）：无门控时去换行视图全量跑
        # _scan_persons 使规则吞吐 18-19→8-8.6 KB/s（-55%，跌破 12 阈值）——
        # 段落换行文档（perf 语料即此类）白付一次全量人名扫描。实测漏脱
        # 唯一来源是窄列表格的逐字/逐二字换行（行长 ≤2），故加短行门控：
        # 仅存在 ≤2 字短行时才构造视图补召，段落换行文档零开销、表格
        # 文档才付成本。段落换行切断的人名（长行）不在门控内——九轮噪声
        # 抽样零案例，若后续审计报出再扩门控。
        if "\n" in folded and any(
                0 < len(_ln) <= 2 for _ln in folded.split("\n")):
            _p_chars, _p_pos = [], []
            for _i, _ch in enumerate(folded):
                if _ch in "\r\n":
                    continue
                _p_chars.append(_ch)
                _p_pos.append(_i)
            _p_norm = "".join(_p_chars)
            # ORG/ADDRESS 排除区间换算到去换行视图坐标（视图下标 =
            # 该位置前的非换行字符数；r632 补召的机构命中自身含换行，
            # 同样按非换行字符数折算）。
            _p_view_exclude = []
            for _cs, _ce in org_ranges + addr_ranges:
                _vcs = 0
                for _ch in folded[:_cs]:
                    if _ch not in "\r\n":
                        _vcs += 1
                _vce = _vcs
                for _ch in folded[_cs:_ce]:
                    if _ch not in "\r\n":
                        _vce += 1
                _p_view_exclude.append((_vcs, _vce))
            for _h in _scan_persons(_p_norm, exclude=_p_view_exclude,
                                    blacklist=getattr(cfg, "blacklist", ())):
                if _h.type != "PERSON":
                    continue  # 外族地名路产 ORG，不归本补召
                _s, _e = _p_pos[_h.start], _p_pos[_h.end - 1] + 1
                if sum(1 for _ch in folded[_s:_e] if _ch not in "\r\n") < 3:
                    continue  # 去换行后 2 字：跨行误连风险高，不补召
                if "\n" not in folded[_s:_e]:
                    continue  # 普通形态已由主路径覆盖
                if any(h.start < _e and h.end > _s for h in hits):
                    continue  # 与既有候选重叠，不重复登记
                hits.append(RuleHit("PERSON", _s, _e, folded[_s:_e], _h.score))
        # r486 审计 P1：负责人/法定代表人栏人名确定性规则（高置信，
        # 与 NER 候选同区间时仲裁按高分胜出；与 ORG/ADDRESS 区间重叠时
        # 同样让位——表格键值行人名通常不在机构区间内，此守卫防误伤）。
        # 守卫用轻口径（纯汉字 2-4 字 + 非 ORG 后缀结尾）：is_plausible
        # 的字级守卫（姓氏表/禁用字）会拒掉「王醒/綦晓亮」等真实短名
        # （r486 实测 4/30 漏替正是这批），标签上下文本身已是强信号。
        for m in RE_RESPONSIBLE_CTX.finditer(folded):
            s, e = m.start(1), m.end(1)
            if any(not (e <= cs or s >= ce)
                   for cs, ce in org_ranges + addr_ranges):
                continue
            name = m.group(1)
            if name.endswith(tuple(ORG_SUFFIXES)):
                continue
            if not _CJK_CHAR_SET.issuperset(name):
                continue
            # r821：本路用轻口径（不跑 is_plausible 字级守卫）以保住
            # 「王醒/綦晓亮」等真实短名（r486 实测），但原实现缺业务词
            # 守卫——「农业行政处罚机关负责人意见」把「意见」当人名
            # (0.92)，再经 known 路跨文传播污染标题「案件处理意见书」。
            # 与角色锚定路同款业务词守卫：真实短名不在词表，不受影响。
            if name in _common_words_active() or name[:2] in _common_words_active():
                continue
            hits.append(RuleHit("PERSON", s, e, name, 0.92))

    # --- 执法人员姓名（上下文；职务词缺失的块跳过 CTX 正则）
    if "OFFICER_NAME" in enabled:
        if has_position:
            for m in RE_OFFICER_NAME_CTX.finditer(folded):
                name = _clean(m.group(1))
                if is_plausible_person_name(name):
                    add("OFFICER_NAME", m, 0.95, group=1)
        # 用户手动指定的执法人员名单，全局命中（不受职务词门控影响）
        for name in getattr(cfg, "officer_names", []) or []:
            pat = build_loose_pattern(name)
            for m in pat.finditer(folded):
                add("OFFICER_NAME", m, 0.99)

    # --- 司法监察人员姓名（默认关：不启用时不产出 span，由引擎层抑制 PERSON）
    if "JUDICIAL_NAME" in enabled and _GATE_JUDICIAL.search(folded):
        for m in RE_JUDICIAL_NAME_CTX.finditer(folded):
            name = _clean(m.group(1))
            if is_plausible_person_name(name):
                add("JUDICIAL_NAME", m, 0.95, group=1)

    # --- 日期 / 金额 / 账号（默认关闭）
    if has_digit and "DATE" in enabled:
        # r006：时间段与紧凑日期是更长的 DATE 形态，必须先于 RE_DATE
        # 登记（同区间仲裁高分/长实体优先，RE_DATE 的子串命中被吸收）。
        for m in RE_DATE_RANGE.finditer(folded):
            add("DATE", m, 0.56)
        for m in RE_DATE_COMPACT.finditer(folded):
            if _is_valid_compact_date(m.group(1)):
                add("DATE", m, 0.56, group=1)
        for m in RE_DATE.finditer(folded):
            add("DATE", m, 0.55)
        # r150：英文日期格式——December 5, 2026 / 2026-12-05
        for m in RE_DATE_EN.finditer(folded):
            add("DATE", m, 0.55)
        # r008（r007 审计 P2）：年月变体（无日）——「自2025年4月至2026年
        # 2月02日」的起始年月原只认全格式，行为期间被拆成一半真一半假。
        # RE_DATE_YM 自带「后跟日」负前瞻（全格式由 RE_DATE 整段覆盖），
        # 此处开放到通用 DATE 语境；出生语境 0.95 增强分支保持不变，
        # 同区间仲裁按高分胜出。
        for m in RE_DATE_YM.finditer(folded):
            add("DATE", m, 0.55)

    # 出生日期上下文增强（Presidio ContextEnhancer 思路）：PIPL 将出生日期
    # 列为敏感个人信息，日期附近出现「出生/生日」语境词时默认高置信识别
    # （不受 DATE 可选开关限制）；同区间可选 DATE 候选（0.55）会被仲裁按
    # 高分胜出合并，不会重复脱敏。出生年月（无日）仅在出生语境下识别。
    # 窗口取 ±12：真实写法中语境词紧邻日期；过宽会把相邻事件日期误卷入。
    # 性能：绝大多数段落没有出生语境词，先用 C 层 `in` 预筛，
    # 避免每段都白跑两遍日期正则（match_rules 是每段都会调用的热路径）。
    # 日期正则必含数字，has_digit 门控同向安全。
    if has_digit and ("出生" in folded or "生日" in folded or "诞" in folded):
        for m in RE_DATE.finditer(folded):
            ctx = folded[max(0, m.start() - 12): m.end() + 12]
            if any(k in ctx for k in ("出生", "生日", "诞")):
                add("DATE", m, 0.95)
        for m in RE_DATE_YM.finditer(folded):
            ctx = folded[max(0, m.start() - 12): m.end() + 12]
            if any(k in ctx for k in ("出生", "生日", "诞")):
                add("DATE", m, 0.95)
    # r410（P1，r002 审计）：孤立日期块兜底。表格 cell 常把出生日期单独成块
    # （w:t 独立一节），语境词「出生日期」落在相邻块 → 上面的语境增强失效、
    # 通用 DATE（0.55）又默认关闭 → 两头落空、真值残留（实测审批表
    # 「出生日期1978.10.28」与同句身份证假值出生段自相矛盾）。
    # 整块 strip 后**完全**等于一个标准日期串时按高置信 DATE 处理：独立成段
    # 的 10 位日期在案卷语境几乎必然是出生/文书日期；版本号（1.2.3）不满足
    # 4 位年份、编号不会整段只有日期，fullmatch 约束下误伤面极小。
    if has_digit:
        _s = folded.strip()
        if _s and len(_s) <= 14 and RE_DATE.fullmatch(_s):
            for m in RE_DATE.finditer(folded):
                add("DATE", m, 0.95)
    def _doc_id_span_end(text, start):
        """编号串终点：从 start 吞数字/斜杠/连字符/点号，遇汉字或空白止。"""
        i = start
        while i < len(text) and text[i] in "0123456789/-.":
            i += 1
        return max(i, start + 1)

    # r627：编号类引导词（无货币标记的短数字不是金额）
    _RE_DOC_ID_LEAD = re.compile(r"(?:索引号|文号|编号|代码|序号|No\.?)[：:\s]*")

    if has_digit and "AMOUNT" in enabled:
        # r136：公式变形模式下，两位数字的短金额（如「40 元」「0.5 元」）
        # 也需要参与同一公式，否则同案卷只剩长金额、比例无从核对。
        # 仅在显式开启该模式时放宽，且必须带小数点或货币/单位标记，
        # 避免把裸页码「12」、序号「3」误判成金额；默认链路行为不变
        #（AMOUNT 默认关闭，本分支默认根本不执行）。
        formula_mode = bool(getattr(cfg, "formula_transform", False))
        # r006：数量表达式区间（件x120=120）与日期形态数字对 AMOUNT 跳过
        qty_ranges = prepare_ranges(
            [(m.start(), m.end()) for m in _QTY_EXPR_RE.finditer(folded)])
        # r006：公共服务热线区间（无货币标记时跳过）
        hot_ranges = prepare_ranges(
            [(m.start(), m.end()) for m in _HOTLINE_RE.finditer(folded)])
        # r627：编号串区间——引导词起，吞数字/斜杠/连字符/点号，止于汉字
        # 或空白；与 AMOUNT 候选重叠即跳过（覆盖 325/2017-02253 全串）。
        doc_id_ranges = prepare_ranges([
            (m.start(), _doc_id_span_end(folded, m.end()))
            for m in _RE_DOC_ID_LEAD.finditer(folded)])
        for m in RE_AMOUNT.finditer(folded):
            txt = m.group(0).strip()
            digits = re.sub(r"\D", "", txt)
            _has_currency = any(k in txt for k in ("元", "万", "圆", "块", "¥", "￥"))
            # r636（网络语料大样本）：百分比值不是金额——「日均值16.98%」
            # 「上涨9.54%」的裸小数被收键，产物原文保留、审计按键报残留；
            # 紧跟 % 的无货币标记候选一律跳过（带元/万等照常）。
            if not _has_currency and folded[m.end():m.end() + 1] == "%":
                continue
            if qty_ranges and _overlaps_any(m.start(), m.end(), qty_ranges):
                continue
            # r150：国际货币格式——$100 / €100 / 100 USD / 100 RMB
            # r627：编号类引导词后的短数字（索引号：325/2017-02253）不是
            # 金额——无货币标记且左邻命中引导词即跳过；带元/万等照常。
            if not _has_currency and doc_id_ranges and _overlaps_any(
                    m.start(), m.end(), doc_id_ranges):
                continue
            # r006：热线号（12345/12315/110 等）非金额——无货币标记即跳过
            if not _has_currency and hot_ranges and _overlaps_any(
                    m.start(), m.end(), hot_ranges):
                continue
            # r670（standing 旧账③）：品名表数量单元格的零值不是金额——
            # 「数量：0.00」「含量：0.00%」的 0.00 是数值单元格（r117 取舍落地），
            # 左邻数量语境词（数量/含量/总数量/净含量/毛重/件数/箱数）且值为
            # 零形态（0.00/0.0/0.000）→ 跳过；金额语境（罚款0.00元）带元照常。
            if (not _has_currency and re.fullmatch(r"0(?:\.0+)?", txt)
                    and any(_q in folded[max(0, m.start() - 6):m.start()]
                           for _q in ("数量", "含量", "净含量", "毛重",
                                     "件数", "箱数"))):
                continue
            # r006：无货币标记的 4 位年份（2025）与 8 位合法紧凑日期
            # （20250630）不是金额——排除（带元/万/¥ 标记者照常）。
            if not _has_currency:
                if len(digits) == 8 and _is_valid_compact_date(digits):
                    continue
                if len(digits) == 4 and (digits.startswith("19")
                                         or digits.startswith("20")):
                    continue
                # r432：无货币标记的 6 位证券段位码不是金额——留给
                # SECURITY_CODE 联动判定（纯行情保留、联动卷替换）。
                if len(digits) == 6 and digits[:2] in _SECURITY_SEGMENTS:
                    continue
            if len(digits) >= 3:
                add("AMOUNT", m, 0.50)
            elif formula_mode and len(digits) >= 2 and (
                    "." in txt
                    or any(k in txt for k in ("元", "圆", "块", "¥", "￥"))):
                # r019 审计 F006 记档：1~2 位小额（零售价7元/货值66元）
                # 默认全漏。收编需打破 r444 门控（「货值 40 元」空格形态
                # 在折叠层与「40元」不可区分），架构限制，维持 formula
                # 专属；待 raw 层改造后再收编。
                add("AMOUNT", m, 0.50)
    # r150：国际货币格式——$100 / €100 / 100 USD / 100 RMB
    # 需有货币符号或货币代码（防裸数字误报）
    if "AMOUNT" in enabled:
        for m in RE_AMOUNT_INTL.finditer(folded):
            txt = m.group(0).strip()
            if any(k in txt for k in ("$", "€", "£", "₹",
                    "USD", "EUR", "GBP", "JPY", "CNY", "RMB",
                    "HKD", "AUD", "CAD", "CHF", "SGD", "KRW", "INR")):
                add("AMOUNT", m, 0.55)
    # r435（r009 审计 P1）：中文大写金额通道（无 ASCII 位，独立扫描；
    # 须含大写数字防「万元」单位词误伤）。
    if "AMOUNT" in enabled and _CN_NUMERAL_RE.search(folded):
        for m in RE_AMOUNT_CN.finditer(folded):
            if _CN_NUMERAL_RE.search(m.group(0)):
                add("AMOUNT", m, 0.50)
        # J854（J-0294）：跨行中文大写金额补召——r632 同范式。md 文书
        # 排版换行把大写金额打断（「伍万玖仟陆\n佰元整」），RE_AMOUNT_CN
        # 字符类不含换行整串不命中，罚款/赔偿大写金额原样残留（J853
        # 噪声轮 P1 实证：case4 两条全为跨行形态）。仅在 folded 含换行
        # 时构造去换行视图补召，只登记「原文区间含换行」的新候选；
        # 替身 match 的 group(0) 用 folded 原文区间（坐标一致）。
        if "\n" in folded:
            _amt_chars, _amt_pos = [], []
            for _i, _ch in enumerate(folded):
                if _ch in "\r\n":
                    continue
                _amt_chars.append(_ch)
                _amt_pos.append(_i)
            _amt_norm = "".join(_amt_chars)

            class _AmtNormSpan:
                def __init__(self, text, s, e):
                    self._t, self._s, self._e = text, s, e

                def group(self, _n=0):
                    return self._t

                def start(self, _n=0):
                    return self._s

                def end(self, _n=0):
                    return self._e

                def span(self, _n=0):
                    return (self._s, self._e)

            for _m in RE_AMOUNT_CN.finditer(_amt_norm):
                _s0, _e0 = _m.span()
                _s, _e = _amt_pos[_s0], _amt_pos[_e0 - 1] + 1
                if "\n" not in folded[_s:_e]:
                    continue  # 普通形态已由主路径覆盖
                if not _CN_NUMERAL_RE.search(_m.group(0)):
                    continue
                add("AMOUNT", _AmtNormSpan(folded[_s:_e], _s, _e), 0.50)
    if has_digit and "ACCOUNT" in enabled:
        for m in re.finditer(r"(?<!\d)\d{16,25}(?!\d)", folded):
            add("ACCOUNT", m, 0.70)

    # --- 权属证书编号（可选，默认关；r60）
    #     关键词 C 层预筛：无证书类词的段不跑正则（match_rules 热路径）。
    if has_digit and "PROPERTY_CERT" in enabled and any(
        k in folded for k in _PROPERTY_KEYWORDS
    ):
        for m in RE_PROPERTY_CERT.finditer(folded):
            s, e = m.span()
            # 左收缩：证名路径可能途经「证书为/权证为」等连接字（为/的/是/有），
            # 收缩到最后一个连接字之后，只留证书名本体；收缩失败（本体不再
            # 含关键词+「第+流水号」锚）则放弃收缩保留原区间。
            name = folded[s:e]
            cuts = [name.rfind(w) for w in ("为", "的", "是", "有", "持")]
            cut = max(cuts)
            if cut > 0:
                cand = name[cut + 1:]
                if any(k in cand for k in _PROPERTY_KEYWORDS) and re.search(
                    r"第\s*\d{4,}", cand
                ):
                    s += cut + 1
            hits.append(RuleHit("PROPERTY_CERT", s, e, folded[s:e], 0.85))

    # --- 经纬度坐标（可选，默认关；个保法「行踪轨迹」；r60）
    if has_digit and "COORD" in enabled:
        for m in RE_COORD_CN.finditer(folded):
            add("COORD", m, 0.88)
        for m in RE_COORD_PAIR.finditer(folded):
            add("COORD", m, 0.85)
        # 标签写法：必须一纬一经成对（一个纬度 + 一个经度）才收
        for m in RE_COORD_LABELED.finditer(folded):
            if {m.group(1), m.group(3)} == {"纬度", "经度"}:
                # 数值合法性：纬 0-90 / 经 0-180（含标签对调的两种顺序）
                lat = float(m.group(2)) if m.group(1) == "纬度" else float(m.group(4))
                lon = float(m.group(4)) if m.group(1) == "纬度" else float(m.group(2))
                if lat <= 90 and lon <= 180:
                    add("COORD", m, 0.85)

    # --- r488 产品名（默认关；假名类别保真） ---
    if "PRODUCT" in enabled:
        # A) 引号品牌名 + 邻接品类词：「草克星」除草剂——品类词编码进
        # category 驱动假名池（农药假名仍是农药名）。
        for m in _RE_PRODUCT_QUOTED.finditer(folded):
            brand = m.group(1)
            if not brand:
                continue
            category = PRODUCT_CATEGORY_WORDS.get(m.group(2), "通用")
            s, e = m.span(1)
            hits.append(RuleHit("PRODUCT", s, e, brand, 0.9, category=category))
        # B) 涉案高频物品词典直接命中（category 留空——生成器按文本自检，
        # 「鲫鱼」含鱼字自动归水产池）。
        for m in _RE_PRODUCT_DICT.finditer(folded):
            hits.append(RuleHit("PRODUCT", m.start(), m.end(), m.group(1), 0.88))
        # C) r563：剂型词右锚定——「0.5%氯吡脲可溶液剂」型（浓度%+成分名
        # +剂型尾），成分名无法穷举靠剂型词右锚定。category 按剂型映射
        # （水溶肥料/肥类→肥料，其余剂型→农药），假名品类保真。over-mask
        # 方向安全（剂型词是专业术语，日常文本罕见）。
        for m in _RE_PRODUCT_FORMULATION.finditer(folded):
            brand = m.group(1)
            if not brand or len(brand) < 3:
                continue
            cat = "肥料" if "肥料" in brand else "农药"
            hits.append(RuleHit("PRODUCT", m.start(1), m.end(1), brand,
                                0.85, category=cat))
        # C2) r563：化学浓度路——浓度%+成分名+化学尾字（无剂型尾的
        # 「18%d-柠檬烯」「链霉素」型），浓度必选防「酸/酮」日常高频误伤。
        for m in _RE_PRODUCT_CHEM.finditer(folded):
            brand = m.group(1)
            if not brand or len(brand) < 4:
                continue
            hits.append(RuleHit("PRODUCT", m.start(1), m.end(1), brand,
                                0.85, category="农药"))

    # --- r488 登记证号/备案号/许可证号（默认关；同形态假名） ---
    if has_digit and "REG_NO" in enabled:
        for m in _RE_REG_NO.finditer(folded):
            add("REG_NO", m, 0.9, group=1)
    if has_digit and "RECORD_NO" in enabled:
        for m in _RE_RECORD_NO.finditer(folded):
            add("RECORD_NO", m, 0.9, group=1)
    if has_digit and "LICENSE_NO" in enabled:
        for m in _RE_LICENSE_NO.finditer(folded):
            add("LICENSE_NO", m, 0.9, group=1)
        # r559：药品批准文号（国药准字H/Z/S+8位）——固定前缀形态，
        # 值部分（H37021948）收治，前缀「国药准字」保留（无个人信息）。
        for m in _RE_DRUG_APPROVAL_NO.finditer(folded):
            add("LICENSE_NO", m, 0.95, group=2)

    # r006：PERSON 机构词素边界守卫——「白沙银」「齐鲁银」「商银行」
    # 「司目前」「简称海」类低置信人名命中实际是机构名/普通词被从中
    # 切开（r005 审计 P2：误替成人名）。检查命中与相邻字构成的跨切
    # 窗口：头两字成词、前字+首字成词、尾字+后字成词，任一命中
    # 机构/公文词素即丢弃。仅用双字词素——单字职务尾缀（王伟院长/
    # 张三队长）是职务标题不是机构，一并拦截会把真人名连职务漏脱。
    if hits:
        hits = _filter_person_morpheme_cuts(folded, hits)

    # r695：CASE_NO 延展与 ORG span 重叠时钳制在 ORG 尾边界——
    # 「汉东港市生态环境局某县分局平郏环审（2022）1号」：左延展向左吞入
    # ORG「某县分局」，仲裁按重叠整段否决 CASE_NO、回退基 span「（2022）1
    # 号」，致「平郏环审」成孤儿残留（rj690-rj693 CASE_NO 残留主因）。
    # ORG 段在案号段之后收集，故后置钳制：span 起点钳到重叠 ORG 的尾边界
    # ——代字入脱敏区、ORG 完整保留、两者零重叠。
    if hits:
        for h in hits:
            if h.type == "CASE_NO":
                _org_ends = [o.end for o in hits
                             if o.type == "ORG" and h.start < o.end <= h.end]
                if _org_ends:
                    _ns = max(_org_ends)
                    if _ns > h.start:
                        h.start = _ns
                        h.text = folded[_ns:h.end]

    return hits


# r006：机构/公文双字词素——人名命中与相邻字跨切成这些词，说明切进
# 了词内部。词表取自 r005 审计实测案例与高频机构词素。
_PERSON_CUT_MORPHEMES = frozenset({
    "公司", "简称", "全称", "目前", "披露", "属于",
    "银行", "医院", "支行", "分行", "健委",
    "集团", "大学", "学院", "中心", "政府", "法院", "检察",
    "机关", "单位", "委员", "办公", "研究", "大队", "中队",
    "分局", "派出", "合作", "药业", "科技", "贸易", "实业",
    "执法", "市场", "监督", "管理", "有限", "股份", "证券",
    "保险", "学校",
    # r435（r009 审计 P2）：上市公司公告跨词片段 FP——「金净」（资金净额）
    # 「明如下」（说明如下）「余本金」（剩余本金）「全体成」（全体成员）
    # 「尚未明」（尚未明确）「应调整」（相应调整）「汽车高」（汽车高强度）
    # 等被判成人名（96-205 处/词）。词素相交即丢弃：净额/本金/如下/尚未/
    # 调整/全体/说明/资金/汽车/发行/募集/手续/鉴于/上述/实际/控股。
    "资金", "净额", "本金", "如下", "发行", "尚未", "调整", "全体",
    "说明", "汽车", "募集", "手续", "鉴于", "上述", "实际", "控股",
    # r021 审计 P0（F003）：「下落不明人林恭良」的「明人林」跨界误切
    # （「明」作姓起跳、人/林名尾）——「不明」词素与人名命中相交即丢弃；
    # 真名「下落不明」语境由 DATE/公告体例另行处理。
    "不明",
    # r020 审计 P1：「明李政」（证明李政华）、「包土地」（承包土地）——
    # 词素「证明」「承包」与人名命中区间相交即丢弃（「证明」尾字「明」
    # 被当姓起跳切出「明李政」、「承包」尾字「包」切出「包土地」）。
    # 两词均无人名重叠面（真名不含证明/承包二字组合）。
    "证明", "承包",
    # r020 neg_fuzz：姓表补「计」后「金额合计整数」切出「计整数」（6 处/
    # 600 轮）——「整数」词素相交即丢弃，真名不含整数字组合。
    "整数",
    # r457 审计轮：「标注了进口商中国农业生产资料集团公司」的 ORG 命中
    # 被前缀噪声拒绝后，「商中国」被人名路跨界命中（「进口商」尾字「商」
    # 作姓起跳）——「进口商」词素相交即丢弃。
    "进口商",
})

_PERSON_CUT_MORPH_RE = re.compile(
    "|".join(re.escape(x) for x in
             sorted(_PERSON_CUT_MORPHEMES, key=len, reverse=True)))


def _filter_person_morpheme_cuts(folded: str, hits: List[RuleHit]) -> List[RuleHit]:
    """过滤跨词素切出的 PERSON 命中（详见 match_rules 尾部注释）。

    重叠语义：命中与任一词素区间相交即丢弃——「商银行」与「银行」相交、
    「简称海」与「简称」相交，比仅查跨切窗口更能覆盖词素嵌在命中内部
    的情形（中国工商银行 → 商银行）。词素区间一次扫描共享。
    """
    ranges = prepare_ranges(
        [(m.start(), m.end()) for m in _PERSON_CUT_MORPH_RE.finditer(folded)])
    out: List[RuleHit] = []
    for h in hits:
        if h.type != "PERSON":
            out.append(h)
            continue
        if _overlaps_any(h.start, h.end, ranges):
            continue
        out.append(h)
    return out


# 含 · 的少数族裔/外族姓名（库尔班·买买提、阿卜杜拉·热合曼）边界字符集。
# 这类姓名不以汉字姓氏起头、且嵌在连续 CJK 文本里，纯正则易把相邻的职务词/动词
# 一起吞进来（"人阿卜杜拉·热合曼到场接"）。故改用「以 · 为中心向两侧延展 +
# 边界收缩」的扫描：
#   * 左缘粘连字：常作为职务/称谓词尾紧挨人名（"被询问人"->"人"、"当事人"->"人"），
#     要从姓名左缘剔除，否则 "人阿卜杜拉" 会被当成名字一部分；
#   * 右缘终止字：人名后紧跟这些字（动词/介词/称谓）即视为姓名结束，不再向右延展，
#     否则会吞掉 "到场接受" 之类紧跟的动词。
_DOT_NAME_LEFT_EDGE = frozenset("人员者的是称叫为系谓说名姓号与及和同被对向给")
_DOT_NAME_RIGHT_TERM = frozenset(
    "，。；：、？！“”‘’（）《》（）\n\r\t "
    "到在经由被已将于将经对从与及该本各某此其接受调查审理认为系为称叫"
    "的姓名当事人被询问被调嫌疑受害原告被告申请证人"
)


def _scan_dot_names(masked: str) -> List[Tuple[int, int, str]]:
    """
    含 · 的少数族裔/外族姓名扫描。

    以每个 · 为中心，向左右延展 CJK 段（最多各 6 字，遇占位符/非 CJK 即停），
    再左去粘连字、右遇终止字即止，最后用 is_plausible_person_name 闸门。
    返回 [(start, end, text), ...]。
    """
    out: List[Tuple[int, int, str]] = []
    covered: set = set()
    n = len(masked)
    i = 0
    while i < n:
        if masked[i] != NAME_DOT:
            i += 1
            continue
        if i in covered:
            i += 1
            continue
        # 左延展
        ls = i
        while (
            ls > 0
            and masked[ls - 1] != PLACEHOLDER
            and _is_cjk_char(masked[ls - 1])
            and (i - ls) < 6
        ):
            ls -= 1
        # 右延展（遇终止字即停，避免吞掉紧跟的动词）
        rs = i + 1
        while (
            rs < n
            and masked[rs] != PLACEHOLDER
            and _is_cjk_char(masked[rs])
            and (rs - (i + 1)) < 6
            and masked[rs] not in _DOT_NAME_RIGHT_TERM
        ):
            rs += 1
        # 左缘去粘连字
        while ls < i and masked[ls] in _DOT_NAME_LEFT_EDGE:
            ls += 1
        cand = masked[ls:rs]
        if NAME_DOT in cand and is_plausible_person_name(cand):
            out.append((ls, rs, cand))
            covered.update(range(ls, rs))
        i += 1
    return out


def _tail_gate(name: str) -> bool:
    """is_plausible_person_name 的尾字必要条件预筛（单向安全，不改变判定结果）：
    返回 False 时 is_plausible_person_name 必返 False。

    依据 is_plausible 内部分支：含 · 的少数民族姓名走专有结构判定、
    复姓（core[:2] 命中）直接放行——这两类不做尾字检查，故预筛一律放行；
    其余候选的尾字必须通过 GIVEN_TAIL / GIVEN_WORDS_2 任一守卫，
    否则 is_plausible 必在其最后的尾字分支拒绝。
    性能：_scan_persons 的多数候选（姓氏+任意字）在此挡掉，
    省去 is_plausible 内两趟大词表交替正则搜索（停用词 + PERSON_DENY）。
    r016：3 字候选（首字∈姓氏、中字∈GIVEN_TAIL）尾字不在白名单时放行
    ——is_plausible 已同步放行（over-mask 优于截半 under-mask，见该处
    注释），本预筛必须与之一致，否则 3 字候选在这里被挡、扫描器回退
    2 字截半（祝海润/姚春腾/侯俊屏 五案实测）。"""
    if NAME_DOT in name:
        return True
    core = name.replace(NAME_DOT, "")
    if not core:
        return True  # 交由 is_plausible 拒（其内部 if not core: return False）
    if core[:2] in COMPOUND_SURNAMES:
        return True
    if (len(core) == 3 and core[0] in SURNAMES and core[1] in GIVEN_TAIL):
        return True
    # r614 审计：官方隐名形态「姓+某」「姓+某某」预筛放行（与 is_plausible
    # r614 豁免分支保持一致——r016 教训：预筛与主判不一致会让扫描器回退
    # 截半）。交 is_plausible 同款分支判定，后续守卫全部保留。
    if core[-1] == "某" and core[0] in SURNAMES and len(core) in (2, 3):
        return True
    return core[-1] in GIVEN_TAIL or core in _GIVEN_WORDS_2_SET \
        or (len(core) >= 3 and core[1:] in _GIVEN_WORDS_2_SET)


# r480：尾段已迁至 rules_role.py（门面末尾 re-export 避循环导入）
from .rules_role import *  # noqa: E402,F401,F403

# r491：门面延迟解析兜底（PEP 562）。
# 历史门面风险：rules_role 反向 import rules 的 20 个符号；若调用方先
# import redact.rules_role，则本模块执行到末尾 `from .rules_role import *`
# 时对方尚未初始化完——门面里 _scan_persons 等符号静默缺失（实测）。
# 正常路径不受影响（属性已存在，不触发 __getattr__）；异常路径下按名
# 动态取，保证门面契约在任何导入顺序下都成立，零调用点改动。
def __getattr__(name: str):
    from . import rules_role as _role
    if hasattr(_role, name):
        return getattr(_role, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
