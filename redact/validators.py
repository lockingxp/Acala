"""校验位算法与格式合理性门控（r942 从 rules.py 迁出，J-0321 第 1 批）。

内容：身份证（GB 11643）、统一社会信用代码（GB 32100）、Luhn（银行卡）、
执法证号合理性门控、假证区划码生成。纯函数、无状态、无正则主扫描——
只做「候选值合法性判定」，与 rules.py 的识别主流程解耦。

迁移说明：
  * 4 个形态正则（_RE_NON_ID/_RE_NON_USCC/_RE_ID_SHAPE/_RE_NON_DIGIT）
    随迁（原 rules_person.py 定义、仅本模块校验函数使用）；
  * rules.py 保留 `from .validators import *` 转发，对外 API 零变化
    （__all__ 显式列出，含下划线内部符号——测试直接引用）。
"""

from __future__ import annotations

import re

from .dictionary import _PROVINCE_CODES, _valid_birth_date
from .textnorm import cn_digits_to_arabic

__all__ = [
    "make_id_region_code",
    "is_valid_id_card",
    "is_valid_uscc",
    "is_valid_iban",
    "luhn_ok",
    "plausible_officer_id",
    "_RE_NON_ID",
    "_RE_NON_USCC",
    "_RE_ID_SHAPE",
    "_RE_NON_DIGIT",
    "_ID_WEIGHTS",
    "_ID_CHECK",
    "_PROVINCE_CITY_CODES",
]

_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK = "10X98765432"

_RE_NON_ID = re.compile(r"[^0-9Xx]")              # 身份证提取数字与校验位字符
_RE_NON_USCC = re.compile(r"[^0-9A-Z]")           # USCC 提取合法字符
_RE_ID_SHAPE = re.compile(
    r"^[1-9]\d{5}(19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{3}[\dX]$"
)
_RE_NON_DIGIT = re.compile(r"\D")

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


_IBAN_STRIP_RE = re.compile(r"[^A-Z0-9]")


def is_valid_iban(text: str) -> bool:
    """IBAN mod-97 校验（ISO 13616，r948）。

    允许内部空格/连字符等分组分隔符（"FR18 6826 1710..." 与
    "GB15IJKC92954327313640" 两态）；前两位须字母（国家码）+ 两位数字校验位。
    非字母数字字符一律剔除后重排计算：右移 4 位（国家码+校验位）转 36 进制
    求模，余 1 为合法。
    """
    s = _IBAN_STRIP_RE.sub("", text.upper())
    if not 15 <= len(s) <= 34:
        return False
    if not (s[0].isalpha() and s[1].isalpha() and s[2].isdigit() and s[3].isdigit()):
        return False
    r = s[4:] + s[:4]
    try:
        return int("".join(str(int(c, 36)) for c in r)) % 97 == 1
    except ValueError:
        return False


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
