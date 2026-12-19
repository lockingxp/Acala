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
from .public_figures import is_public_org  # noqa: E402  r947 公开机构白名单



# r942（J-0321 第 1 批）：校验位算法族已迁至 validators.py（纯函数、无状态、
# 有独立测试）；此处转发 re-export 保持对外 API 零变化（测试直接引用这些符号）。
from .validators import *  # noqa: F401,F403,E402
from .validators import (  # noqa: F401  # 显式补下划线符号（* 不导出下划线名）
    _ID_WEIGHTS, _ID_CHECK, _PROVINCE_CITY_CODES,
    _RE_NON_ID, _RE_NON_USCC, _RE_ID_SHAPE, _RE_NON_DIGIT,
)

# r481：正则段已迁至 rules_patterns.py；r491 修误导性注释——
# 原「_PROVINCE_CODES/_valid_birth_date 已定义后 re-export 无循环」
# 是错的：rules_patterns 反向 import 门面时 re-export 尚未完成。
# 两符号已下沉 dictionary，此处 re-export 恢复真单向。
from .rules_patterns import *  # noqa: F401,F403,E402

# ---------------------------------------------------------------- J962：部委名后缀守卫
# J962（J-0346，噪声 rj961 实证）：完整部委名不作 lazy 左伸锚。
# 「水利部」等国家层级机构名是完整称谓而非后缀——无地域前缀参数
# （省级同类机构用 厅/局 后缀，如「XX省水利厅」），RE_ORG 的 lazy
# 左伸把它们当后缀锚时必然把前文卷进当字号（rj961 实证：表格
# 「品目值⏎采购单位⏎水利部水土保持监测中心」跨行补召把
# 「水文仪器设备采购单位水利部」注册成 ORG，压过真名「水利部水土
# 保持监测中心」的 CENTER 命中致整段残留）。凡匹配以完整部委名
# 结尾且左伸非空即弃：独立部委名本就无「前缀+部委」真实形态，
# 零召回损失；部委下属机构由自身尾缀（中心/委员会/分局/厅）正常
# 接管，不受影响。
_ORG_MINISTRY_NAMES = frozenset({
    "水利部", "财政部", "教育部", "司法部", "商务部", "民政部",
    "国家安全部", "工业和信息化部", "科学技术部", "人力资源社会保障部",
    "自然资源部", "住房城乡建设部", "交通运输部", "应急管理部",
    "农业农村部", "审计署", "国家发展和改革委员会",
    "全国人民代表大会常务委员会", "中国人民政治协商会议全国委员会",
})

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

# r943（J-0321 第 2 批）：机构/地址命中后处理族已迁至 rules_postprocess.py
# （纯文本进/文本出，r005/r007/r008 系列锁定行为）；此处转发 re-export
# 保持对外 API 零变化（match_rules 与测试直接引用这些符号）。
# ⚠️ 本转发必须位于 rules_person/rules_patterns import 之后（受控循环约束，
# 见文件头 r483 注释）——rules_postprocess 反向依赖两者。
from .rules_postprocess import *  # noqa: F401,F403,E402


# 人名：姓氏 + 1~3 个名字字（允许 · 与折叠空白）
_PERSON_CORE = (
    r"(?:[一-龥]{2}|[一-龥])"          # 复姓或单姓
    r"(?:" + G + r"[一-龥]){1,3}"
)
RE_PERSON = re.compile(_PERSON_CORE)

# r944（J-0332 借鉴项 2，源：Veil detect.py 三条 nick 规则）：
# 昵称/称呼形态——老李/小张、王总/李姐/罗老板/赵先生、老李（李国栋）。
# blind3 实测 PERSON 泄漏 353/630 的样例（小白/老张/刘姐/老周/Kevin/Tony 王）
# 全是**无上下文 cue 的裸形态**，cue 扩充治不了；Veil 同规则在 blind3
# 误伤仅 32 总数，风险可控。守卫：姓表字符类前置（老/小+姓）+ 称谓排除
# 词表（总(!结|计|共|体|额|量|部|行|监|裁|经理|公司) 等复合词）+后界
# 非 CN 断言。不走 is_plausible（「老/小」非姓会被拒），用形态守卫替代。
_NICK_SURNAME_CLS = "[" + "".join(sorted(set("".join(SURNAMES)))) + "]"
# r953：昵称基字扩展——blind3 泄漏「阿凯/阿杰/小葵/小宇/晓燕/燕姐」实证：
# 昵称基字不限于姓表（凯/杰/燕/葵是名字字）。单列名字字类（与姓字取并集
# 用于前缀路与称谓路），停用词挡复词（阿姨/大姐/空姐/小姐姐等）。
_NICK_GIVEN = "凯杰燕宇葵琳东强伟敏静丽红娟磊洋勇超飞鑫波涛宁乐欢喜斌华军明龙宝福贵峰鹏飞薇静娜晶云玲"
_NICK_BASE_CLS = "[" + "".join(sorted(set("".join(SURNAMES) + _NICK_GIVEN))) + "]"
_NICK_TITLE = (
    r"(?:总(?!结|计|共|体|额|量|部|行|监|裁|经理|公司)"
    r"|姐|哥|老板|先生|女士|小姐|行长|董(?!事长?秘)|工|律师|经理|医生"
    # r953：主任/总监——李主任/郭主任/吴总监类（姓字+称谓；「班主任」的
    # 「班」是姓字！停用词挡）；律/法官——周律/许律/方法官类（X+律 的
    # 「纪律」复词由停用词挡；X+法官 的「法」非姓字天然不命中）。
    r"|主任|总监|律|法官)"
)
RE_NICKNAME = re.compile(
    # r953：删后断言 (?![：:])——「HR 小蒋:」类电话转写体说话人名被误杀
    # （blind3 实测泄漏根因）；昵称形态+冒号在中文语境绝大多数是说话人
    # 而非字段标签，误伤面由停用词+金测兜底。
    r"(?:老|小|晓|阿)" + _NICK_BASE_CLS +
    r"|" + _NICK_BASE_CLS + _NICK_TITLE
)
# 括号全名联动：老李（李国栋）/王总（王海东，…）——昵称命中处紧邻
# 括号内的 2-3 字全名按高分 PERSON 登记（互证关系）。
RE_NICK_PAREN = re.compile(
    r"(?:(?:老|小|晓|阿)" + _NICK_BASE_CLS
    + r"|[一-龥]" + _NICK_TITLE + r")[（(]([一-龥]{2,3})[，,）)]"
)
# r945：昵称专属停用词——「老/小+姓字」恰为固定词的枚举（jieba 全姓表
# 碰撞扫描 + 手工复核）。r944 的 lookbehind 方案（前不能是任何汉字）
# 被「叫老张/说老张/给小白」类真实语境打脸——人名昵称前恰恰常有引导
# 动词，与复词形态完全同形无法用 lookbehind 区分；改为去前缀守卫、
# 全量枚举固定词（「老虎/老家/老总」类虎/家/总非姓字天然不命中）。
_NICK_STOPWORDS = frozenset({
    # 时间/量词/动词类
    "小时", "小于", "小解", "小费",
    # 固定搭配（r944 fuzz 实证）
    "小康",
    # r016 固有断言语料（陈年老荣——非人名 3 字不误脱）
    "老荣",
    # 地理/器物类
    "小路", "小车", "小门", "小池", "小井", "小河", "小桥", "小岛",
    # 生物类
    "小米", "小麦", "小曲", "小熊", "小牛", "小虾", "小鹅", "小燕",
    # 称谓/人物类转义
    "小苏", "小汤", "小温", "小童", "小包", "小商", "小孔", "小季",
    "小宫", "小房", "小景", "小毛", "小苗", "小范", "小董", "小项",
    "小陆", "小金", "小叶", "小史", "小伍", "小付", "小黎",
    # 老系固定词
    "老百姓", "老于", "老林", "老农", "老白",
    # r953：阿/晓/主任/总监扩展后的复词守卫
    "阿姨", "阿婆", "晓得", "大姐", "二姐", "三姐", "小姨",
    "空姐", "小姐姐", "班主任", "科主任", "财务总监",
    "销售总监", "运营总监", "技术总监", "艺术总监",
    # r953：X+律 复词（「纪」是姓字，「纪律」会被当「纪+律」人名）
    "纪律",
})

# 执法人员姓名：上下文关键词/职务词后紧跟的人名。
# r943（J-0332）：词表跨域扩充后必须长词优先排序——「书记员」「申请人」
# 「主治医师」类短前缀词若排在「书记」「申请执行人」等前面，Python 字面
# 交替取首个命中会吃掉长词头部（「书记员张三」→「书记」+「员张三」）。
RE_OFFICER_NAME_CTX = re.compile(
    r"(?:" + "|".join(sorted(POSITION_WORDS, key=len, reverse=True)) + r")"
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


def _org_trim_tail_start(folded: str, s: int, e: int, tail_len: int) -> int:
    """J965（J-0347）：trim 后尾段在 folded 区间内的起点（分隔符感知）。

    r632 跨行命中的 span 含换行，而 name 长度不含换行——原
    `s = e - len(name)` 会把起点右移 N 个换行位，name 与 span 文本错位
    （注册键变成移位伪串「法申请人民法院」）。从右往左数第 tail_len 个
    非分隔符字符即正确起点；仅收窄、不扩大。
    """
    seen = 0
    i = e - 1
    while i >= s:
        if folded[i] not in _SEP_CHARS:
            seen += 1
            if seen == tail_len:
                return i
        i -= 1
    return s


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
        # r948：滑动重扫。折叠删字母间空白后标签与值胶连（"USCC 9126..." ->
        # "USCC9126..."），RE_USCC 会从标签尾部错配出 18 字符窗（如
        # "CC912699642CBMFQU8"），校验失败后 finditer 直接跳到错配窗口末尾，
        # 真值起点永远轮不到匹配（blind3 USCC 漏 12/24 的主因）。
        # 改为失败窗口右移 1 字符重试，pos 单调递增保证有界。
        pos = 0
        while True:
            m = RE_USCC.search(folded, pos)
            if not m:
                break
            raw = _clean(m.group(0))
            # GB32100：首两位为登记管理部门/机构类别，必为数字。折叠胶连时
            # 滑动窗会从标签尾部起配（如 "C91118106J4FTDBBBK"），约 1/31 概率
            # 恰过校验——首字数字约束直接排除这类移位窗（真值必 9/1/5 开头）。
            ok = is_valid_uscc(raw) and raw[0].isdigit()
            if ok and raw.isdigit():
                # 纯数字 18 位串约 1/31 概率碰过 GB32100 校验（借鉴 Presidio
                # 上下文增强：弱形态命中必须有上下文背书）。真实 USCC 第 9 位
                # 起为组织机构代码、几乎必含字母，不受影响；纯数字候选要求
                # 附近有信用代码类关键词。
                ctx = folded[max(0, m.start() - 25): m.end() + 25]
                ok = any(k in ctx for k in ("信用代码", "纳税人", "纳税识别", "执照", "统一社会"))
            if ok:
                add("USCC", m, 1.0)
                pos = m.end()
            else:
                pos = m.start() + 1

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
        # r948：IBAN（ISO 13616，BANK_CARD 族的字母形态）。blind3 漏 9/9——
        # 产品原先只有纯数字卡规则。folded 删字母间空白后标签/前后词与值
        # 胶连成连续 run（"throughIBANNL25VPKK4975986661settles"），真值
        # 起点与终点都未必对齐 run 边界，故在 run 内枚举「2 字母+2 数字」
        # 对齐点、向后试 15~34 定长窗，mod-97 通过才收（校验即截断）。
        class _IbanSpan:
            __slots__ = ("_t", "_s", "_e")

            def __init__(self, t, s, e):
                self._t, self._s, self._e = t, s, e

            def group(self, _n=0):
                return self._t

            def span(self, _n=0):
                return (self._s, self._e)

        _iban_until = -1  # 已收窗口的 folded 终点：跳过其内部对齐点防重叠
        for _m in RE_IBAN.finditer(folded):
            _run = _m.group(0)
            _n = len(_run)
            for _s0 in range(0, _n - 14):
                if not (_run[_s0].isalpha() and _run[_s0 + 1].isalpha()
                        and _run[_s0 + 2].isdigit() and _run[_s0 + 3].isdigit()):
                    continue
                _abs = _m.start() + _s0
                if _abs < _iban_until:
                    continue
                # 从长到短试：真值是最长合法窗（短前缀约 1/97 概率碰过
                # mod-97，先短后长会把真值尾部截在外面）。
                for _L in range(min(34, _n - _s0), 14, -1):
                    _cand = _run[_s0:_s0 + _L]
                    if is_valid_iban(_cand):
                        add("BANK_CARD", _IbanSpan(_cand, _abs, _abs + _L), 0.95)
                        _iban_until = _abs + _L
                        break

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
            # r943（J-0332 借鉴项 5，源：Veil 私网段直抓规则）：私网保留段
            # （10.0.0.0/8、172.16.0.0/12、192.168.0.0/16）不可能是公网软件
            # 版本号（版本号不会用 10./172.16-31./192.168. 前缀段），跳过
            # 网络语境词要求直接收——blind3 实测 IP 泄漏 80% 主因是语境守卫
            # 漏掉「内网IP 10.2.3.4」无 cue 形态。版本守卫保持在前不放松。
            _o = m.group(1).split(".")
            if (_o[0] == "10"
                    or (_o[0] == "172" and 16 <= int(_o[1]) <= 31)
                    or (_o[0] == "192" and _o[1] == "168")):
                add("IP_ADDR", m, 0.90, group=1)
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
            # J965（J-0348）：头部括注是人名注记时剥出脱敏区——机关名槽
            # 会把标题括注「（古志鹏）」当机关名吃进 group(1)，左延展再
            # 把整行标题卷入，rebuild 只伪名化机关前缀与序号、括注内人
            # 名明文保留。
            s = _case_trim_head_bracket(folded, s)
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
                # J965（J-0348）：与主路径同口径——头部人名括注剥出脱敏区
                _s = _case_trim_head_bracket(folded, _s)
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

    # --- 编号族 ID_NO（r946 J-0332 借鉴项 4，源 Veil）：病历号/工号/合同
    #     编号等强语义标签+值。分数 0.75：与 CASE_NO（0.80，案件编号语义
    #     更专）/DOC_NO（0.85）/PHONE（0.85，医保号后接手机号形态）重叠时
    #     让位；无重叠时独立命中。
    if has_alnum and "ID_NO" in enabled:
        for m in RE_ID_NO_LABELED.finditer(folded):
            val = m.group("val") or m.group("val2")
            if not val:
                continue
            s, e = m.span("val") if m.group("val") else m.span("val2")
            hits.append(RuleHit("ID_NO", s, e, val, 0.75))

    # --- 内网主机名 HOST（r946 J-0332 借鉴项 5，源 Veil）：内网 TLD 与
    #     角色主机名。分数 0.70：URL（0.85）覆盖的 host 让位由 URL 承接。
    if has_alnum and "HOST" in enabled:
        for m in RE_HOST.finditer(folded):
            add("HOST", m, 0.70)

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
            # J962（J-0346）：完整部委名左伸弃用（见 _ORG_MINISTRY_NAMES 注）——
            # 「水文仪器设备采购单位水利部」类伪命中在此拦截，真名由
            # CENTER 路正常接管（不再被重叠抑制）。
            for _mn in _ORG_MINISTRY_NAMES:
                if name.endswith(_mn) and len(name) > len(_mn):
                    return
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
                s = _org_trim_tail_start(folded, s, e, len(_clean_org))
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
                s = _org_trim_tail_start(folded, s, e, len(_clean_org))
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
                s = _org_trim_tail_start(folded, s, e, len(_clean_org))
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
            # r947（J-0332 借鉴项 8，Veil PUBLIC_ORGS）：公开机构白名单——
            # 法院/仲裁委/国有大行等公共机构名非个人信息不脱敏。
            if is_public_org(name):
                return
            # r947：业务单据词混入（「缺少费用明细清单和银行」类跨词
            # 命中，机构名不含清单/明细/流水等单据词素）。
            if _ORG_DOCWORD_RE.search(name):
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

        # J965（J-0347）：跨行孤 fragment 守卫——视图前置构建。去换行视图
        # 上 RE_ORG 的跨行匹配（原文区间含换行）按 folded 结束位置建索引；
        # 主路径行首命中若与某跨行匹配同终点，即它是跨行整串的后缀碎片
        # （「并依⏎法申请人民法院」的行首「法申请人民法院」）。让位条件
        # 收窄：仅当整串 _post_org 即拒绝（救济句式/裸泛称/计数短语家族
        # ——整串不是机构，碎片必为伪键）才让位；整串被 docword/部委/
        # 公开机构等内容守卫拒绝时行首碎片可能是合法机构尾段（「费用
        # 明细清单和⏎银行股份有限公司」），保持主路径独立注册（旧行为）。
        # 整串合法则由 r632 注册整串（机构名跨行断开的真名）。
        _org_xl_ends = set()
        _org_xl_pairs = []
        if "\n" in folded:
            _org_chars, _org_pos = [], []
            for _i, _ch in enumerate(folded):
                if _ch in "\r\n":
                    continue
                _org_chars.append(_ch)
                _org_pos.append(_i)
            _org_norm = "".join(_org_chars)
            for _m in RE_ORG.finditer(_org_norm):
                _s0, _e0 = _m.span()
                _s, _e = _org_pos[_s0], _org_pos[_e0 - 1] + 1
                if "\n" not in folded[_s:_e]:
                    continue
                _org_xl_pairs.append((_s, _e))
                if _post_org(_clean(folded[_s:_e])) is None:
                    _org_xl_ends.add(_e)

        for m in RE_ORG.finditer(folded):
            # J965（J-0347）：行首孤 fragment 让位（见上方视图注释）
            if _org_xl_ends and m.start() > 0 \
                    and folded[m.start() - 1] == "\n" and m.end() in _org_xl_ends:
                continue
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
        # J955：简称括注（（下称恒泰））——简称裸名按 ORG 高分登记；
        # 与既有 ORG 命中重叠时让位（全称已覆盖时简称区间已在内）。
        for m in RE_ORG_ABBR.finditer(folded):
            _s, _e = m.start(1), m.end(1)
            if any(h.start < _e and h.end > _s for h in hits):
                continue
            hits.append(RuleHit("ORG", _s, _e, m.group(1), 0.75))
        # J955 记档：表格键值路（公司 华腾）已删——blind3 实测 +8 误伤
        # 只换 -2 泄漏（键+SEP+值的裸值与表格上下文动词/碎片同形，
        # 「公司 发布」类误抓），收益误伤比不成立；中文裸简称留 J-0339
        # 别名归一路（「下称 X」括注路保留，那是强 cue）。
        # J955：英文机构名走 engine 层 raw 通道（fold_text 删拉丁空格破坏
        # 词界，r732 同款结论）——见 engine.py _RE_ORG_EN 循环。
        # r632（网络语料跨行机构名补召）：md 文书排版换行把机构名
        # 打断（「中国证券监督管\n理委员会」），RE_ORG 字符类不含换行
        # 整串不命中，产物原文保留、审计折叠后拼回成键报真残留。
        # 与 r623 案号同范式：仅在 folded 含换行时构造去换行视图补召，
        # 只登记「原文区间含换行」的新候选；替身 match 的 group(0) 用
        # folded 原文区间（_apply_post 的 _SEP_CHARS 含 \n，坐标一致）。
        # J965（J-0347）：视图构建已前置到主循环之前（孤 fragment 守卫
        # 复用同一份），此处只消费 _org_xl_pairs。
        if _org_xl_pairs:
            class _NormSpan:
                def __init__(self, text, s, e):
                    self._t, self._s, self._e = text, s, e

                def group(self, _n=0):
                    return self._t

                def start(self, _n=0):
                    return self._s

                def end(self, _n=0):
                    return self._e

            for _s, _e in _org_xl_pairs:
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
            # r947：公开机构白名单（Veil PUBLIC_ORGS 口径）——法院/仲裁委等
            # 公共机构名非个人信息不脱敏，ORG/ADDRESS 两路一并跳过。
            if is_public_org(name):
                continue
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
        # J958（J-0343，噪声 rj957 实证）：段落换行切断的「X某」形态
        # 补召——J762 短行门控外的长行切断场景（「司\n某」5 处全漏：
        # 金融执法文书匿名形态「司某/王某」被排版换行拆开，fold 保留
        # CJK 间换行、RE_PERSON 字符类不含换行检测层不接，与 r632 ORG
        # 同构）。误连守卫：第二字锚定「某」——司法匿名化强模式
        # （X某/X某X），非「某」结尾的 2 字跨行不补（r016 风险不破）。
        # 性能：正则级扫描（不做全量 _scan_persons 去换行视图，J761
        # 实测 -55% 教训），仅 folded 含换行时执行，无换行零开销。
        # 分数对齐主路 2 字人名 0.60；与既有候选重叠让位。
        if "\n" in folded:
            for _m in re.finditer(r"([一-龥])\r?\n(某)", folded):
                _s, _e = _m.start(), _m.end()
                if any(h.start < _e and h.end > _s for h in hits):
                    continue  # 与既有候选重叠，不重复登记（r959 审计：
                    # 幂等防御——删后重复候选被 engine 仲裁消解，行为层
                    # 不可区分；保留为性能优化少生成候选）
                hits.append(RuleHit("PERSON", _s, _e,
                                    folded[_s:_e], 0.60))
                # r959 审计记档：常用词守卫（去换行后 in _common_words_active）
                # 已删——X某 2 字形态在常用词表中为零（守卫条件永假死代码）；
                # 「某」字尾组合不产生常用词（某些/某天为某开头），r016 误连
                # 面由「某」锚本身约束。
        # r944（J-0332 借鉴项 2）：昵称/称呼形态（老李/小张/王总/李姐）。
        # 与 ORG/ADDRESS 区间重叠让位（公司名内「X总」形态不当地址人名）。
        # 分数双轨：老/小分支 0.6（压主路径跨词误抓「李今天」），称谓分支
        # 0.55（低于主路径 0.58——「王立章同志」的「章同志」截断让位整名，
        # r452 实测；无主路径候选时「李姐/王总」照常命中）。
        # 常用词守卫（r486 同款）：「小康社会」的「小康」类固定词不抓
        # （fuzz 600 轮 FP=14 全为此类）。
        for m in RE_NICKNAME.finditer(folded):
            s, e = m.start(), m.end()
            if any(not (e <= cs or s >= ce)
                   for cs, ce in org_ranges + addr_ranges):
                continue
            nick = folded[s:e]
            if nick in _NICK_STOPWORDS:
                continue
            # r953：前 2 字常用词检查只对前缀形态（老/小/晓/阿+X）生效——
            # 称谓分支「方法官」（方+法官）的前缀「方法」是高频词但整体是
            # 真人名形态，前缀检查会误杀（blind3 legal 域实证）。
            if nick in _common_words_active() or (
                    nick[0] in "老小晓阿" and nick[:2] in _common_words_active()):
                continue
            score = 0.60 if nick[0] in "老小" else 0.55
            hits.append(RuleHit("PERSON", s, e, nick, score))
        # 括号全名联动：老李（李国栋）——括号内全名按高分登记
        # （昵称+全名互证，强于人名形态主路径的先验）。
        for m in RE_NICK_PAREN.finditer(folded):
            name = m.group(1)
            if not is_plausible_person_name(name):
                continue
            s, e = m.start(1), m.end(1)
            if any(not (e <= cs or s >= ce)
                   for cs, ce in org_ranges + addr_ranges):
                continue
            if any(h.start < e and h.end > s for h in hits):
                continue  # 已有候选覆盖（主路径/ctx 路），不重复登记
            hits.append(RuleHit("PERSON", s, e, name, 0.70))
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
    # --- 账号族（r949 J-0332 借鉴项 10）：原裸 16~25 位数字 + Veil 标签/
    #     IM handle/@handle/连接串 user 四路。blind3 ACCOUNT 漏 40/46。
    if has_digit and "ACCOUNT" in enabled:
        for m in re.finditer(r"(?<!\d)\d{16,25}(?!\d)", folded):
            # r949：18 位身份证形状（含校验位非法的）与 15 位旧证让位给
            # ID_CARD/SUSPECT 流——裸账号 0.70 会压过 SUSPECT 0.45 把疑似
            # 号直接替换掉，破坏「非法校验位进人工复核」机制。
            # J950 审计修正：让位须以「ID_CARD/SUSPECT 流确实接得住」为
            # 前提——原实现按形状无条件让位，而 RE_ID_CARD 有年码（19|20）
            # 结构门，工单号 240618123529920006（第 7-10 位 1235）过不了门，
            # ID_CARD/SUSPECT 都不接 → 两侧全漏（案卷实测 4 处工单号泄漏）。
            # 改为：合法证号（ID_CARD 接）或结构匹配（SUSPECT 接）才让位。
            _raw = m.group(0)
            if is_valid_id_card(_raw) or re.fullmatch(
                    r"[1-9]\d{5}(?:19|20)\d{2}\d{2}\d{2}\d{3}[\dXx]", _raw) \
                    or re.fullmatch(r"[1-9]\d{5}\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}", _raw):
                continue
            add("ACCOUNT", m, 0.70)
    if has_alnum and "ACCOUNT" in enabled:
        # 标签+值（对公账号 0378552190401 / Account 6230-5821-4417）
        for m in RE_ACCT_LABELED.finditer(folded):
            add("ACCOUNT", m, 0.90, group=1)
        # IM handle（家长微信 momo_xu88 / WeChat kev_1993 / 钉钉找 jiangwei_dev）：
        # 值须含 _/- 或数字（handle 形态）——排「WeChat export」类普通英文词。
        for m in RE_IM_HANDLE.finditer(folded):
            if not re.search(r"[_\-]", m.group(1)):
                continue
            add("ACCOUNT", m, 0.90, group=1)
        # @handle（@zhangsan_ops / @ty.xu）：域名形态整段丢弃——含 TLD 子串
        # 即滤（.combyWed 类胶连会把 TLD 吞进段内，endswith 检测失效）。
        for m in RE_AT_HANDLE.finditer(folded):
            _v = m.group(0).lower()
            if any(tld in _v for tld in AT_HANDLE_TLD_SUFFIXES):
                continue
            add("ACCOUNT", m, 0.85)
        # URL 查询串 user 参数（?user=svc_billing）
        for m in RE_ACCT_USERPARAM.finditer(folded):
            add("ACCOUNT", m, 0.90, group=1)
        # login is 用户名（the service login is svc_lantern）
        for m in RE_ACCT_LOGIN_IS.finditer(folded):
            add("ACCOUNT", m, 0.90, group=1)
        # 找+用户名（有事找 zhangwei_ops）
        for m in RE_ACCT_FIND.finditer(folded):
            add("ACCOUNT", m, 0.85, group=1)
        # 引号用户名（authentication failed for user "app_rw"）
        for m in RE_ACCT_USER_QUOTED.finditer(folded):
            add("ACCOUNT", m, 0.90, group=1)
        # handle 后置形态（ping xiaogao_claims on WeCom）
        for m in RE_IM_HANDLE_AFTER.finditer(folded):
            add("ACCOUNT", m, 0.90, group=1)

    # --- 密码/密钥/验证码族（r949 J-0332 借鉴项 11）：blind3 SECRET 漏 32/41。
    #     token 前缀族无需标签；密码标签+值；验证码；redis-cli -a；键值对；
    #     DB 连接串 password（user 由上面 ACCOUNT 路收）。
    if has_alnum and "SECRET" in enabled:
        for m in RE_SECRET_TOKEN.finditer(folded):
            add("SECRET", m, 0.95)
        # 标签+值（折叠胶连「tokentk_…」——独立前缀路的左边界进不去）
        for m in RE_SECRET_TOKEN_LABELED.finditer(folded):
            add("SECRET", m, 0.95, group=1)
        for m in RE_SECRET_PW.finditer(folded):
            _v = m.group(1)
            # 值须含数字或特殊字符——排「password policy」类纯英文短语；
            # 值以 2+ 小写字母开头时前 3 字符须含数字/特殊——折叠胶连把
            # 「pwd for the staging portal is X」的连接语吃进值（forthestaging…）
            if not re.search(r"[0-9!@#$%^&*()_+=?~]", _v):
                continue
            if re.match(r"[a-z]{2,}", _v) and not re.search(r"[0-9!@#$%^&*()_+=?~]", _v[:3]):
                continue
            add("SECRET", m, 0.95, group=1)
        for m in RE_SECRET_PW_GAP.finditer(folded):
            _v = m.group(1)
            # 间隔版更严：值须含特殊字符（间隔越长误伤风险越高）
            if re.search(r"[!@#$%^&*()_+=?~]", _v):
                add("SECRET", m, 0.90, group=1)
        for m in RE_SECRET_SMS.finditer(folded):
            add("SECRET", m, 0.95, group=1)
        for m in RE_SECRET_REDIS.finditer(folded):
            add("SECRET", m, 0.95, group=1)
        for m in RE_SECRET_KV.finditer(folded):
            add("SECRET", m, 0.90, group=1)
        # DB 连接串：user 走 ACCOUNT（非数字走 _social 保形）、password 走 SECRET
        class _DbUrlSpan:
            __slots__ = ("_t", "_s", "_e")

            def __init__(self, t, s, e):
                self._t, self._s, self._e = t, s, e

            def group(self, _n=0):
                return self._t

            def span(self, _n=0):
                return (self._s, self._e)

        for m in RE_DB_URL.finditer(folded):
            _u, _p = m.group(2), m.group(3)
            add("ACCOUNT", _DbUrlSpan(_u, m.start(2), m.end(2)), 0.90)
            add("SECRET", _DbUrlSpan(_p, m.start(3), m.end(3)), 0.95)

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
