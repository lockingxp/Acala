"""假名池与假名工厂（r489：自 engine.py 抽取，逻辑零改动）。

所有池与生成器集中于此，engine.py 门面 re-export——既有调用点
（含 17 处活跃测试）无需改动 import 路径。确定性 crc32/纯 seq 算术
生成口径不变，等长与可还原语义不变。
"""

from __future__ import annotations

import hashlib
import re
import zlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .dictionary import (ADDR_TAIL, ADMIN_LEVELS, CASE_PROC_CHARS,
                         COMPOUND_SURNAMES, FAKE_SURNAMES, GIVEN_CHARS_1,
                         NAME_DOT, ORG_SUFFIXES)
from .rules import make_id_region_code
from .textnorm import is_blank

# r937（外部评审 D3 核验坐实）：r150 为繁体人名识别追加的用字（偉/強/傑/
# 紅/鵬/輝/國…）与假名生成共用 GIVEN_CHARS_1——简体文书会稳定产出
# 「錢鵬成/呂偉春/孫斌輝」类繁体假名（实测 300 个假名 23% 含繁体），
# 成品观感差且「这是脱敏稿」的暴露度高。修法：生成侧繁→简归一映射，
# 表长与索引不变——仅原取到繁体字的值变为对应简体（其余锁值不动），
# 识别侧仍用含繁体的原表（r150 能力不受影响）。
_TRAD_TO_SIMP = str.maketrans(
    "偉強傑瑩麗豔軍濤剛華飛峯紅鵬輝斌皓蘭曉國學",
    "伟强杰莹丽艳军涛刚华飞峰红鹏辉斌皓兰晓国学")
_GIVEN_CHARS_1_GEN = [c.translate(_TRAD_TO_SIMP) for c in GIVEN_CHARS_1]

_USCC_CHARSET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
# r435：中文大写金额数字位（_amount 大写分支置换表）
_CN_AMOUNT_NUMERALS = "零壹贰叁肆伍陆柒捌玖"
_USCC_WEIGHTS = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK = "10X98765432"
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
# r489（2026-11-28 用户令）：地名池统一「都市短剧」风格，去掉原
# 诗意向/仙侠风补位词（栖梧谷/璇玑州/雪岭苍原），全池收敛到
# 「汉东省 / 京州市 / 江城 / 绿藤 / 滨海」这类影视都市剧共识虚构地名。
# 2 字精确池保持原样（r390/r006 锁值断言依赖其取模结果，且本就是
# 都市剧风）；3/4 字桶一换一（桶长度不变→取模语义不变）；扩容只在
# EXT 拼合池做（仅 ≥5 字内容使用，不触碰 ≤4 字精确池）。
_PSEUDO_PROVINCES: Dict[int, Tuple[str, ...]] = {
    2: ("汉东", "东川", "天南", "江南", "北源", "南岭"),
    3: ("京海湾", "汉东港", "绿藤城"),
}
_PSEUDO_CITIES: Dict[int, Tuple[str, ...]] = {
    2: ("滨海", "江州", "江城", "滨江", "海河", "江中",
        "京州", "津港", "绿藤", "霖海", "江潭", "汉江",
        "北江", "松江", "南州", "宁州", "榕州", "燕州",
        "西红", "鹅城", "洋城", "海平", "青港", "星海"),
    3: ("江城湾", "京州港", "滨海城", "绿藤园", "云州湾", "汉东港"),
    4: ("京州新城", "江城半岛"),
}

# r474：拼合专用扩容池（≥5 字内容的段间拼合）。精确池（≤4 字内容）
# 保持 _PSEUDO_CITIES 原样——r390/r006 锁值断言依赖其取模结果，扩池
# 会改变模数连带全部既有假名。拼合段间去重（r022）+ 扩容双管齐下：
# 原 2 字池原 24 词，6 段拼合高概率重复（「汉江燕州星海江中汉江燕州」
# 实测）；扩至 40/16 后去重空间充足。r489 起新词统一都市剧地名风格，
# 不再使用诗意向组合（玉字/水意）——长机构假名读感与短地名一致。
_GEO_POOLS_EXT: Dict[int, Tuple[str, ...]] = {
    2: _PSEUDO_CITIES[2] + (
        "云澜", "瑞川", "景州", "安澜", "锦川", "和川",
        "盛川", "宁川", "华州", "裕川", "朗州", "泰川",
        "康州", "福川", "瀚州", "润城",
        # r489 扩池：长机构拼合去重空间（40→48），都市剧地名风格一致
        "海州", "江湾", "云港", "锦城", "澜州", "华川", "明州", "宁海"),
    3: _PSEUDO_CITIES[3] + (
        "星海湾", "临港城", "云澜湾", "锦江城", "嘉州湾",
        "宁江港", "望海城", "澜江湾", "平海湾", "东江城",
        "江州府", "滨海港", "云州城", "京州湾"),
    4: _PSEUDO_CITIES[4],
}
# 案号机关段中疑似序数/层级字（一中/二审）：前 2 字规则不得吞掉，只换第 1 字。
_CASE_DIGIT_CHARS = frozenset("一二三四五六七八九十百零壹贰叁肆伍陆柒捌玖拾")

# r488（2026-11-27 用户令）：产品名假名池——**类别保真**：农药假名仍是
# 农药名、鱼的假名仍是鱼名，绝不能把「草克星」脱成「张三」。
# 结构：品类 -> 字数桶 -> 真实通用名（不涉本案的常见名）。
# 生成时池优先（读感最好）；无等长桶走组合式兜底（_PRODUCT_ANCHORS/
# _PRODUCT_MODIFIERS：修饰字×(n-1)+锚字），任意字数都保品类形态。
_PRODUCT_POOLS: Dict[str, Dict[int, Tuple[str, ...]]] = {
    "农药": {
        2: ("硫磺",),
        3: ("克菌丹", "百菌清", "敌敌畏", "氧乐果", "灭多威",
            "三唑酮", "甲霜灵", "噻嗪酮", "稻瘟灵", "异丙威",
            "多菌灵", "乙草胺", "丁草胺", "吡虫啉", "氟铃脲",
            "敌百虫", "辛硫磷", "吡蚜酮", "噻虫嗪", "戊唑醇"),
        4: ("代森锰锌", "井冈霉素", "春雷霉素", "中生菌素",
            "宁南霉素", "嘧菌环胺", "甲基硫菌灵",
            "溴氰菊酯", "阿特拉津", "氯氰菊酯", "螺虫乙酯"),
    },
    "水产": {
        2: ("鲈鱼", "鳜鱼", "鲢鱼", "鳙鱼", "鲶鱼", "鳟鱼",
            "草鱼", "青鱼", "黑鱼", "鲂鱼", "鳊鱼", "鲮鱼", "鳡鱼"),
        3: ("黄颡鱼", "罗非鱼", "大口鲶", "小龙虾", "中华鳖",
            "基围虾", "斑节虾", "梭子蟹", "石斑鱼",
            "武昌鱼", "虹鳟鱼", "鳜鱼苗", "鲈鱼苗"),
        4: ("青石斑鱼", "大黄鱼苗", "南美白鲳", "斑点叉尾鮰"),
    },
    "肥料": {
        2: ("尿素", "钾肥", "磷肥", "氮肥", "绿肥",
            "钙肥", "镁肥", "锌肥", "硼肥"),
        4: ("磷酸二铵", "硫酸钾镁", "有机肥料", "复混肥料",
            "过磷酸钙", "硝酸磷肥", "碳酸氢铵", "硝酸铵钙", "腐殖酸肥"),
    },
    # r488 池扩展（用户追加）：饲料独立成池——豆粕/麸皮等原料与
    # 浓缩料/配合饲料等成品，假名仍是饲料形态。
    "饲料": {
        2: ("豆粕", "麸皮", "米糠", "鱼粉", "骨粉", "秸秆", "青贮", "草粉",
            "麦麸", "豆渣", "酒糟", "青草"),
        3: ("浓缩料", "预混料", "配合料", "全价料", "乳猪料", "育肥料",
            "蛋鸡料", "肉鸡料", "鱼饲料", "兔饲料", "猪饲料", "鸡饲料"),
        4: ("全价饲料", "配合饲料", "浓缩饲料", "乳猪教槽料", "育肥猪饲料"),
    },
    "种子": {
        2: ("麦种", "稻种", "豆种", "菜种", "棉种",
            "花生种", "谷子种", "油菜种"),
        5: ("登海608", "浚单598", "济研728", "中单909",
            "郑单958", "先玉335", "京科968"),
    },
    # r488 池扩展：兽药独立于农药（兽药≠农药）；动物/植物覆盖家畜
    # 家禽与苗木花卉果树。单字桶（动物）接住单字输入（鱼→鲂同款语义：
    # 换仍是动物名的单字，不用全掩码）。
    "兽药": {
        3: ("土霉素", "双黄连", "板蓝根", "小柴胡", "穿心莲", "杨树花",
            "黄连素", "败毒散", "清瘟散"),
        4: ("阿莫西林", "氟苯尼考", "环丙沙星", "恩诺沙星", "多西环素",
            "替米考星", "泰乐菌素", "伊维菌素", "阿维菌素", "黄芪多糖",
            "猪瘟疫苗", "蓝耳疫苗", "口蹄疫苗",
            "头孢噻呋", "泰妙菌素", "沃尼妙林"),
        5: ("新城疫疫苗", "禽流感疫苗", "清瘟败毒散", "猪繁殖疫苗"),
    },
    "动物": {
        1: ("猪", "牛", "羊", "犬", "兔", "貂", "狐", "鹿", "马", "驴"),
        2: ("生猪", "肉牛", "山羊", "绵羊", "蛋鸡", "肉鸡", "母猪", "仔猪",
            "肉鸭", "蛋鸭", "肉鹅", "獭兔", "水貂", "肉狗", "黄牛", "奶牛",
            "肉兔", "羔羊", "牛犊", "马驹", "仔鹅"),
        3: ("长白猪", "大约克", "杜洛克", "皮特兰", "夏洛莱", "安格斯",
            "藏香猪", "巴克夏", "二元猪", "三元猪", "土黄牛"),
        4: ("西门塔尔", "波尔山羊", "小尾寒羊", "杜寒杂交"),
    },
    "植物": {
        2: ("杨树", "柳树", "松树", "柏树", "槐树", "榆树", "桂花", "月季",
            "牡丹", "杜鹃", "山茶", "冬青", "黄杨", "银杏", "樱花", "绿萝",
            "枫树", "桦树", "棕榈", "丁香", "芍药"),
        3: ("苹果树", "樱桃树", "核桃树", "白蜡苗", "法桐苗", "国槐苗",
            "金银花", "一品红", "发财树", "广玉兰",
            "桂花树", "白玉兰", "红叶李"),
        4: ("大叶黄杨", "金叶女贞", "红叶石楠", "小叶黄杨"),
    },
    "通用": {
        2: ("货品", "物品", "商品", "杂件", "物料", "器具"),
        3: ("农资品", "投入品", "日用品", "消耗品"),
        4: ("农资商品", "百货杂品", "日杂用品"),
    },
}

# 组合式兜底：锚字（品类特征尾字）+ 修饰字（该品类命名常用字）。
# 任意字数 n = 修饰字×(n-1) + 锚字，产出「形态像该品类」的可读假名。
_PRODUCT_ANCHORS: Dict[str, str] = {
    "农药": "灵",
    "水产": "鱼",
    "肥料": "肥",
    "饲料": "料",
    "种子": "种",
    "兽药": "药",
    "动物": "畜",
    "植物": "树",
    "通用": "品",
}
_PRODUCT_MODIFIERS: Dict[str, Tuple[str, ...]] = {
    "农药": ("克", "灭", "杀", "净", "敌", "抑", "抗", "除",
             "防", "噻", "吡", "氟", "溴", "螨"),
    "水产": ("鲈", "鳜", "鲢", "鳙", "鲶", "鳟", "鲤", "草",
             "青", "黄", "黑", "鳊", "鲮", "鲂"),
    "肥料": ("硫", "氯", "磷", "尿", "有", "机", "复", "混",
             "氮", "钾", "锌", "硼", "锰", "钼"),
    "饲料": ("豆", "粕", "糠", "麸", "粉", "秸", "贮", "青",
             "精", "浓", "预", "混", "配", "全"),
    "种子": ("良", "杂", "交", "选", "育", "原", "新", "抗",
             "丰", "产", "高", "稳"),
    "兽药": ("毒", "瘟", "虫", "菌", "疫", "苗", "磺", "沙",
             "素", "清", "败", "禽"),
    "动物": ("生", "肉", "母", "仔", "蛋", "长", "大", "白",
             "山", "绵", "杂", "育"),
    "植物": ("杨", "柳", "松", "柏", "槐", "榆", "桃", "杏",
             "梨", "枣", "桂", "樟"),
    "通用": ("农", "百", "杂", "日", "用", "百", "货", "杂"),
}

# 品类自检特征字：category 显式传入优先；缺省时从产品名文本自检。
# 顺序敏感（先命中先得）：具体特征在前、泛化字在后——「尿素」先被
# 「肥」命中肥料、轮不到泛化字；「树苗」的「苗」归植物（苗木花卉），
# 不再归种子。r490 审计补：词典新增词必须在此有对应特征，否则词典
# 命中会静默降级通用池（类别保真失效）——「鱼粉」是饲料不是水产，
# 整词特征必须放在泛化单字「鱼」之前。
_PRODUCT_CATEGORY_HINTS: Tuple[Tuple[str, str], ...] = (
    # r490：整词/复合特征优先（鱼粉→饲料，不能先被「鱼」判水产）
    ("鱼粉", "饲料"), ("骨粉", "饲料"), ("秸秆", "饲料"), ("青贮", "饲料"),
    ("阿莫西林", "兽药"), ("氟苯尼考", "兽药"), ("黄芪多糖", "兽药"),
    ("板蓝根", "兽药"),
    ("月季", "植物"), ("牡丹", "植物"), ("杜鹃", "植物"), ("山茶", "植物"),
    ("冬青", "植物"), ("黄杨", "植物"), ("银杏", "植物"), ("绿萝", "植物"),
    ("广玉兰", "植物"),
    ("鱼", "水产"), ("虾", "水产"), ("蟹", "水产"), ("鳖", "水产"),
    ("蚌", "水产"), ("螺", "水产"),
    # 兽药特征在农药前（更具体优先）：X 霉素/X 菌素是兽用抗生素命名式
    # （土霉素/泰乐菌素）；井冈霉素等农用抗生素误入兽药池——同为药名，
    # 大类保真可接受。
    ("霉素", "兽药"), ("菌素", "兽药"), ("疫苗", "兽药"),
    ("磺胺", "兽药"), ("沙星", "兽药"),
    ("菌", "农药"), ("虫", "农药"), ("螨", "农药"), ("蛾", "农药"),
    ("蚜", "农药"), ("螟", "农药"),
    ("肥", "肥料"), ("铵", "肥料"), ("钾", "肥料"), ("磷", "肥料"),
    ("粕", "饲料"), ("糠", "饲料"), ("麸", "饲料"), ("料", "饲料"),
    ("种", "种子"), ("穗", "种子"),
    ("猪", "动物"), ("牛", "动物"), ("羊", "动物"), ("鸡", "动物"),
    ("鸭", "动物"), ("鹅", "动物"), ("犬", "动物"), ("猫", "动物"),
    ("兔", "动物"), ("貂", "动物"), ("狐", "动物"), ("鹿", "动物"),
    ("狗", "动物"),
    ("树", "植物"), ("苗", "植物"), ("卉", "植物"), ("花", "植物"),
    ("果", "植物"), ("木", "植物"),
)

# 组合式兜底的「尾字锚」全集：原文尾字命中则保留（虾名假名仍是 X 虾）。
_PRODUCT_TAIL_ANCHORS = frozenset(
    "鱼虾蟹鳖蚌螺菌虫螨蛾蚜螟肥铵钾磷种苗穗灵酮威丹"
    "猪牛羊犬猫兔貂狐鹿马驴骡鸡鸭鹅畜"
    "树花卉杨柳松柏槐榆桃杏梨枣桂樟"
    "料粕糠麸"
)


def _product_category_of(text: str) -> str:
    """从产品名文本自检品类（r488）：含「鱼/虾」→ 水产、含「菌/虫」→ 农药…。"""
    for hint, cat in _PRODUCT_CATEGORY_HINTS:
        if hint in text:
            return cat
    return ""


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
        # 不变：同 content 同结果）。r483 审计 P2：顺延扫全池（池 ≤48，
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
        # J-0330（r942）：geo 类（ADDRESS/ORG）plain→假名缓存——同一段文本
        # 在同批内无论被哪个类型检出、检出几次，都返回同一个假名（跳过
        # _used 撞车重试），兑现「同批次内同原文同假名」承诺。
        self._geo_by_plain: dict = {}
        # J-0331（r940）：日期统一偏移天数。0 = 关闭（默认，逐日期独立漂移）；
        # 非 0 = 同批所有日期平移同一 N 天（N 由 engine 从 session_salt 确定性
        # 派生，批内/跨分片一致）。批内时间线间隔保留，抗链接性让渡见 config。
        self.date_shift_days = 0

    # ------------------------------------------------------------ 对外

    def generate(self, entity_type: str, plain: str, seq: int,
                 category: str = "") -> str:
        """plain 为去空白后的原文；返回等长假名（最多重试 12 次避免撞车）。

        r395：ADDRESS/ORG 的假地名池小（crc32 取模多对一），撞车时须让重试
        真正改选假地名，否则 12 次重试产出同一值 → 兜底全掩码。故对这两类
        把 attempt 作为改选偏移显式下传；其余实体类型签名与行为完全不变。
        r488：PRODUCT 的 category（品类）参与假名选择——同类替换是硬要求。
        r783 审计 P1：英文/拉丁语源文本（人名/地名/机构）生成**同语种**假名，
        避免中文假名嵌入外文句（中英/中葡混杂损害可读性，如 Macau→宁川汉东港）。
        """
        # r783：ASCII 字母占比过半 = 外文语源 → 同语种假名
        if (entity_type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME",
                            "ADDRESS", "ORG")
                and sum(c.isascii() and c.isalpha() for c in plain) * 2 > len(plain)):
            return self._latin_pseudonym(entity_type, plain, seq)
        geo = entity_type in ("ADDRESS", "ORG")
        # J-0330：geo 类同文同值——缓存命中直接返回（同文第二次检出不再
        # 走生成/撞车重试，杜绝「谁先用谁定值」的跨类型漂移）。
        if geo:
            cached = self._geo_by_plain.get(plain)
            if cached is not None:
                return cached
        for attempt in range(12):
            value = (self._build(entity_type, plain, seq + attempt * 17,
                                 variant=attempt) if geo
                     else self._build(entity_type, plain, seq + attempt * 17,
                                      category=category))
            if len(value) != len(plain) and not (
                    entity_type == "DATE" and self.date_shift_days):
                # J-0331：统一偏移模式下 DATE 允许自然变宽（月日进位，如
                # 5月→12月），不做 _fit 截断/补齐——截断会砍掉「日」破坏
                # 日期形态。独立漂移分支按构造等长，不受此豁免影响。
                value = self._fit(value, len(plain))
            # r008（r007 审计 P2 复核）：人名假名不得与原文同姓——
            # 「蒋红波→蒋磊云」假名恰好复用真姓，单字部分泄漏；重试改选。
            if entity_type == "PERSON" and value[:1] == plain[:1]:
                continue
            if value not in self._used and value != plain:
                self._used.add(value)
                if geo:
                    self._geo_by_plain[plain] = value
                return value
        # 兜底：全掩码，绝不留原文
        if geo:
            self._geo_by_plain[plain] = self._fit("", len(plain))
        return self._fit("", len(plain))

    # ------------------------------------------------------------ 分发

    def _build(self, entity_type: str, plain: str, seq: int,
               variant: int = 0, category: str = "") -> str:
        if entity_type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME"):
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
            # r948：IBAN（含字母的银行账号）走同形态等长假名（字母位换字母、
            # 数字位换数字，保国家码+校验位形态）；r949 扩为含任何非数字
            # （连字符分组账号 6230-5821-4417 等）都走 _social 保结构——
            # _fake_luhn 生成纯数字串会丢连字符形态；纯数字卡号仍走 Luhn 假卡。
            if not plain.isdigit():
                return self._social(plain, seq)
            return self._fake_luhn(plain, seq)
        if entity_type == "SECRET":
            # r949：密码/密钥/验证码——同形态等长（字母位换字母、数字位换
            # 数字、!@# 等结构字符保留），假名仍是密码形态不残留原文。
            return self._social(plain, seq)
        if entity_type in ("CASE_NO", "DOC_NO", "PROPERTY_CERT"):
            return self._case_no(plain, seq)
        if entity_type == "SOCIAL":
            return self._social(plain, seq)
        # r946（J-0332 借鉴项 4/5）：编号族与内网主机名——字母位换字母、
        # 数字位换数字、-_/. 结构保留（格式保真：HT-2024-0371 假名仍是
        # 字母数字-连字符形态）。
        if entity_type == "ID_NO":
            return self._social(plain, seq)
        if entity_type == "HOST":
            return self._fake_host(plain, seq)
        # J-0205/J-0192：证件号族复用「同形态等长」生成（字母位→字母、数字位→数字、
        # 结构字符保留），保持与 SOCIAL 一致的可读形态，不残留原文。
        if entity_type in ("DRIVER_LICENSE", "TAX_ID", "MEDICAL_ID", "PROFESSIONAL_ID",
                           "MAC", "VIN", "IMEI", "MILITARY_ID", "ORG_CODE",
                           "BUSINESS_REG", "HOME_PERMIT", "CUSTOMS_NO", "MED_INST"):
            return self._social(plain, seq)
        # r488：登记证号/备案号/许可证号——同形态假名（数字位换数字、
        # 字母位换字母、「（〕-」等结构字符保留），形态仍是证号。
        if entity_type in ("REG_NO", "RECORD_NO", "LICENSE_NO"):
            return self._social(plain, seq)
        # r488：产品名——类别保真（农药假名仍是农药名、鱼假名仍是鱼名）。
        if entity_type == "PRODUCT":
            return self._product(plain, seq, category)
        if entity_type == "PLATE":
            return self._plate(plain, seq)
        if entity_type == "COORD":
            return self._coord(plain, seq)
        if entity_type == "EMAIL":
            return self._email(plain, seq)
        if entity_type in ("ADDRESS", "ORG"):
            return self._geo_unified(plain, variant)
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

    def _latin_pseudonym(self, entity_type: str, plain: str, seq: int) -> str:
        """r783 审计 P1：英文/拉丁语源文本的同语种假名（人名/地名/机构）。

        确定性派生（sha256 分域）、等长、保留原文大小写模式与空格结构——
        「Jordan-Coleman」→「Martin-Williams」类可读拉丁名，而非中文假名嵌入
        英文句。中文语源完全不受影响（ASCII 占比门槛）。
        """
        import hashlib as _hl
        seed = _hl.sha256(f"latin:{seq}:{entity_type}".encode()).digest()
        def _idx(off: int, mod: int) -> int:
            return seed[off % len(seed)] % mod
        # 保留原文的连字符/空格/点结构，只换字母位
        out = []
        li = [i for i, c in enumerate(plain) if c.isascii() and c.isalpha()]
        if not li:
            return self._fit("", len(plain))
        n = len(li)
        # 人名：首字母大写其余小写；地名/机构同理
        for pos, i in enumerate(li):
            c = plain[i]
            upper = c.isupper()
            if entity_type in ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME") and pos == 0:
                letter = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[_idx(pos, 26)]
            else:
                letter = "abcdefghijklmnopqrstuvwxyz"[_idx(pos + 7, 26)]
            out.append(letter.upper() if upper else letter)
            last = i
        res = "".join(out)
        # 重组回原文结构（非字母位保留原文）
        rebuilt = list(plain)
        for k, i in enumerate(li):
            rebuilt[i] = res[k]
        value = "".join(rebuilt)
        if value not in self._used and value != plain:
            self._used.add(value)
            return value
        return self._fit(value, len(plain))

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
            return _GIVEN_CHARS_1_GEN[self._pick(seq, "g1", len(GIVEN_CHARS_1))]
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
            given = _GIVEN_CHARS_1_GEN[self._pick(seq, "g1", len(GIVEN_CHARS_1))]
        elif rest == 2:
            given = (_GIVEN_CHARS_1_GEN[self._pick(seq, "ga", len(GIVEN_CHARS_1))]
                     + _GIVEN_CHARS_1_GEN[self._pick(seq, "gb", len(GIVEN_CHARS_1))])
        else:
            given = "".join(
                _GIVEN_CHARS_1_GEN[self._pick(seq, "g%d" % i, len(GIVEN_CHARS_1))]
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

    def _fake_host(self, plain: str, seq: int) -> str:
        """内网主机名假名（r946）：主机段字母换字母、数字换数字，
        点结构与最右 TLD（.internal/.corp/.local 等）保真——假名仍是
        「xxx-yyy01.internal」形态，网管可读、机器可解析。"""
        parts = plain.split(".")
        if len(parts) >= 2:
            head, tail = parts[:-1], parts[-1]
        else:
            head, tail = parts, ""
        out = []
        for seg in head:
            buf = []
            for i, ch in enumerate(seg):
                if ch.isdigit():
                    buf.append(self._digits(1, seq + i, first_nonzero=False))
                elif "a" <= ch <= "z":
                    buf.append(chr(ord("a") + (seq + i) % 26))
                elif "A" <= ch <= "Z":
                    buf.append(chr(ord("A") + (seq + i) % 26))
                else:
                    buf.append(ch)
            out.append("".join(buf))
        result = ".".join(out + [tail]) if tail else ".".join(out)
        # 极端兜底：全数字主机段等长数字
        if result == plain and any(c.isdigit() for c in plain):
            result = self._digits(len(plain), seq)
        return result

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

    def _product(self, plain: str, seq: int, category: str = "") -> str:
        """产品假名（r488）：**类别保真**——农药假名仍是农药名、鱼的假名
        仍是鱼名，绝不能把「草克星」脱成「张三」（用户 2026-11-27 明确）。

        品类判定三级来源：
          1. category 显式传入（规则层引号品牌名匹配时按邻接品类词编码，
             如「草克星」除草剂 → 农药）；
          2. 文本自检（含「鱼/虾」→ 水产、含「菌/虫」→ 农药、
             含「肥/铵」→ 肥料、含「种/穗」→ 种子、含「树/苗/花」→ 植物）；
          3. 兜底通用池。

        生成两级：
          a. 池优先——同品类同字数桶取真实通用名（读感最好）；
          b. 无等长桶 → 组合式（修饰字×(n-1) + 锚字，如鱼名「鲈鳜鱼」、
             农药「克螨灵」）——任意字数都保品类形态。
        数字位（品种名「登海608」）按同形态保留数字（换数字值）。
        """
        cat = category or _product_category_of(plain) or "通用"
        pool = _PRODUCT_POOLS.get(cat) or _PRODUCT_POOLS["通用"]
        n = len(plain)
        # a) 池优先：等长桶取模选值，撞原文则顺延
        bucket = pool.get(n)
        if bucket:
            base = self._pick(seq, "prod", len(bucket))
            for k in range(len(bucket)):
                cand = bucket[(base + k) % len(bucket)]
                if cand != plain:
                    return cand
        # b) 组合式兜底：修饰字×(n-1) + 锚字（数字位保数字形态）。
        # 锚字取「原文尾字若是品类特征字（鱼/虾/蟹/肥/灵/酮…）则保留」
        # ——虾名假名仍是 X 虾、鱼名仍是 X 鱼，品类最准；否则用品类默认锚。
        # n==1 特例：1 字品类名（「鱼」「虾」「肥」）本身就是锚字，锚=原文
        # 会被 generate 的 value != plain 拒尽 → 全掩码——改用修饰字池选
        # 一个 ≠ 原文的单字（「鱼」→「鲈」，单字仍是鱼名，品类保真）。
        anchor = _PRODUCT_ANCHORS.get(cat, "品")
        tail = plain[-1] if plain else ""
        anchor_char = tail if tail in _PRODUCT_TAIL_ANCHORS else anchor
        mods = _PRODUCT_MODIFIERS.get(cat, ("货", "品", "物"))
        if n == 1 and "一" <= plain <= "龥":
            base = self._pick(seq, "prod1", len(mods))
            for k in range(len(mods)):
                cand = mods[(base + k) % len(mods)]
                if cand != plain:
                    return cand
        out = []
        for i, ch in enumerate(plain):
            if ch.isdigit():
                out.append(self._digits(1, seq + i, first_nonzero=False))
            elif "a" <= ch <= "z":
                out.append(chr(ord("a") + (seq + i) % 26))
            elif "A" <= ch <= "Z":
                out.append(chr(ord("A") + (seq + i) % 26))
            elif i == n - 1 and "一" <= ch <= "龥":
                out.append(anchor_char)
            else:
                out.append(mods[(seq + i) % len(mods)])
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

    def _geo_unified(self, plain: str, variant: int = 0) -> str:
        """J-0330（r942）：ADDRESS/ORG 统一 geo 假名——假名由 plain 决定，
        与检出类型完全无关（同文同值，配合 _geo_by_plain 缓存兑现
        「同批次内同原文同假名」承诺；第三份外部评审 D2 坐实：
        「蓬莱区」ORG→南州区 / ADDRESS→某某区 两套假名池）。

        口径按 plain 形态二分（不是按类型；两类各自保持既有锁值行为）：
        * 含机构结构词（ORG_SUFFIXES/ORG_TYPE_WORDS/大队/政府）→
          **机构口径**（原 ORG 行为逐字节保持）：无省/市字走 r015
          地名别名+行业词保留，有省/市字走 r390 省市虚构地名；
        * 否则（纯区划/地址形态）→ **地址口径**（原 ADDRESS 行为）：
          省市换虚构地名、内容字「某」、行业词不保留（「文化东街」的
          「文化」∈行业词表，保留会漏真实街名）。
        两类只会被各自形态检出，同文两类型并存的只有纯区划短名
        （「蓬莱区」），其走地址口径→两类型同值。
        variant>0（撞车重试）改用别名风格真正改值（r007/r395）。
        """
        if _DOORPLATE_RE.search(plain):
            alias_base = False
            industry_keep = False
        elif _ORG_FORM_RE.search(plain):
            alias_base = "省" not in plain and "市" not in plain
            industry_keep = True
        else:
            alias_base = False
            industry_keep = False
        if variant:
            alt = _mask_structure_geo(plain, variant, alias_content=True,
                                      industry_keep=True)
            if alt != plain:
                return alt
        return _mask_structure_geo(plain, variant,
                                   alias_content=alias_base,
                                   industry_keep=industry_keep)

    def _shift_date(self, y: int, mo: int, d: int):
        """J-0331：统一偏移——真实历法平移 date_shift_days 天。

        返回 (year, month, day)；非法日历（如 2 月 30 日，OCR 坏值）返回
        None，调用方回退独立漂移。datetime 局部导入避免模块级开销。
        """
        days = getattr(self, "date_shift_days", 0)
        from datetime import date as _date_cls, timedelta as _td
        try:
            base = _date_cls(y, mo, d)
        except ValueError:
            return None
        shifted = base + _td(days=days)
        return shifted.year, shifted.month, shifted.day

    def _date(self, plain: str, seq: int) -> str:
        """日期：保持 年/月/日 结构与其余分隔符，数字位替换。

        r117：旧版逐位替换会产生 56月75日 这类**不存在**的日历日期，
        产物是坏数据。改为生成真实存在的日期：解析年/月/日（兼容
        ``2026年5月12日`` 与 ``2025-11-01`` 两种分隔），年/月/日各自
        在合法范围内做确定性漂移，并保持各字段**原位数**（年 4 位、
        月日 1-2 位）以维持整体等长。解析失败（非日期形态）时回退
        逐位替换，保证任何输入都有输出。
        """
        # r940：防御式读取——测试存在 __new__ 绕过 __init__ 的构造路径，
        # 实例属性不可假设存在。
        shift = getattr(self, "date_shift_days", 0)
        m = re.match(r"^(\d{4})\s*(\D{1,2})\s*(\d{1,2})\s*(\D{1,2})\s*(\d{1,2})(日?)$", plain)
        if m is None:
            # r008：年月形态（无日）——「自2025年4月至…」的起始年月。
            # 逐位替换兜底会产出 9792 年这类非法年份，年月分支走同一条
            # 确定性漂移（年 1920-2025、月 1-12、保持原位数）。
            m_ym = re.match(r"^(\d{4})\s*(\D{1,2})\s*(\d{1,2})\s*月$", plain)
            if m_ym is not None:
                y, sep1, mo = (int(m_ym.group(1)), m_ym.group(2),
                               int(m_ym.group(3)))
                # J-0331：统一偏移——年月形态按当月 1 日平移后取年月。
                # 注意年月形态无「日」信息：偏移未跨月时平移值与原值相同
                #（value==plain 会被去重拒绝→重试耗尽→打码），故此时回退
                # 独立漂移（该值时间线近似，安全兜底优先）。
                if shift:
                    _s = self._shift_date(y, mo, 1)
                    if _s is not None and (_s[0], _s[1]) != (y, mo):
                        return (f"{_s[0]:04d}{sep1}"
                                f"{_s[1]:0{len(m_ym.group(3))}d}月")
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
                # J-0331：统一偏移——日期部分平移；时刻（时不含日期信息）
                # 原样保留以维持时间线可读；「至…」区间第二日期以首日期
                # 平移后年份推算（跨年区间近似），非法日历回退独立漂移。
                if shift:
                    _s = self._shift_date(y, mo, d)
                    if _s is not None:
                        sy, smo, sd = _s
                        out = (f"{sy:04d}{g[1]}{smo:0{len(g[2])}d}"
                               f"{g[3]}{sd:0{len(g[4])}d}日")
                        if g[5]:
                            out += f"{g[5]}时" + (f"{g[6]}分" if g[6] else "")
                        if g[7]:
                            _sb = (self._shift_date(sy, int(g[7]), int(g[9]))
                                   or self._shift_date(sy + 1, int(g[7]),
                                                       int(g[9])))
                            if _sb is not None:
                                out += (f"至{_sb[1]:0{len(g[7])}d}{g[8]}"
                                        f"{_sb[2]:0{len(g[9])}d}日")
                                if g[10]:
                                    out += (f"{g[10]}时"
                                            + (f"{g[11]}分" if g[11] else ""))
                                return out
                        return out
                    # 非法日历（OCR 坏值）→ 落回下方独立漂移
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
        # J-0331（r940）：统一偏移模式——同批所有日期平移同一 N 天（N 由
        # session_salt 确定性派生，见 engine）。真实历法平移保证产物恒为
        # 合法日期；月日按原位宽格式化，进位时自然变宽（如 5月→12月），
        # 版式或轻微移动（opt-in 明示代价）。非法日历（OCR 坏值）回退下方
        # 独立漂移。
        if shift:
            _s = self._shift_date(y, mo, d)
            if _s is not None:
                return (f"{_s[0]:04d}{sep1}{_s[1]:0{len(m.group(3))}d}"
                        f"{sep2}{_s[2]:0{len(m.group(5))}d}{tail}")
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

# J-0330（r942）：机构形态词——geo 统一口径的判定依据。plain 含任一机构
# 结构词（后缀/类型词/大队/政府）即按机构口径（原 ORG 行为：r015 别名按
# 省市字判定+行业词保留）；否则按地址口径（原 ADDRESS 行为：内容字某化、
# 行业词不保留防「文化东街」类泄漏）。「大队」「政府」不在两表中，实测
# 锁值（北京海淀区…执法大队/昌黎县人民政府）须按机构口径，显式补充。
_ORG_FORM_WORDS = (list(ORG_SUFFIXES) + list(_ORG_TYPE_WORDS)
                   + ["大队", "政府"])
_ORG_FORM_RE = re.compile(
    "|".join(sorted(map(re.escape, _ORG_FORM_WORDS), key=len, reverse=True)))
# 门牌形态优先：含「数字+门牌尾」即地址口径——「文化东街56号院」的「院」
# 撞机构类型词（医院/法院的「院」），门牌语境下须按地址口径脱「文化」。
_DOORPLATE_RE = re.compile(r"\d+\s*(?:号|栋|幢|单元|室|楼|层|户|院|排|间)")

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


