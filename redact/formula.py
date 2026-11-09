"""r136：金额 / 日期公式变形脱敏（全文同公式保比例）。

业务口径（用户拍板）：同一份案卷内**所有金额共用同一个变换系数**、
**所有（普通）日期共用同一个平移量**，从而保留金额之间的比例关系与
日期之间的间隔关系，便于脱敏后继续核对案情逻辑（如分项之和、时间线）。

工程红线：
  * 完全离线——只用标准库，不引入任何联网调用；
  * 默认关——``RedactConfig.formula_transform=False`` 时本模块不被导入，
    默认链路产物逐字节不变；
  * 等长——``redact_blocks`` 有三层等长硬断言，替换串长度必须与原文
    严格一致。因此金额按「原整数位数 / 原小数位数 / 原千分位 / 原货币
    符号与单位」重新序列化，日期只平移年份、月日原样带回；
  * 精度内保比例——金额按原文小数位数四舍五入，舍入误差不超过原文的
    最小单位（如「0.5」的 0.1、「12.34」的 0.01）。这是等长约束下的
    必然取舍，比强行改变位数更安全；
  * 身份等同优先——与身份证联动的出生日期仍走 r119 生日链，不参与
    统一平移（否则会与假身份证的生日段脱节）；
  * 失败可见地回退——任何无法等长 / 无法解析 / 结果等于原文的情形
    一律返回 ``None``，由调用方回退既有逐位假名，绝不产出坏数据或
    静默吞掉。

系数与平移量只存在于内存的 ``FormulaPlan`` 中，随批次结束消失，
不写进映射表、不写进报告、不落盘 —— 与 r93「默认不可还原」同向。
"""

from __future__ import annotations

import calendar
import hashlib
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Optional

__all__ = [
    "FormulaPlan",
    "derive_plan",
    "transform_amount",
    "transform_date",
]

# 与 rules.RE_AMOUNT 同族，但要求整串匹配（span 原文已去空白）。
# 分支顺序：千分位写法必须在连写数字之前，否则会被 \d+ 先吃掉前 3 位。
_AMOUNT_RE = re.compile(
    r"^(?P<prefix>[¥￥]?)"
    r"(?P<int_part>\d{1,3}(?:,\d{3})+|\d+)"
    r"(?P<frac_part>\.\d+)?"
    r"(?P<suffix>万元|亿元|元|圆|块)?$"
)

# 与 engine.PseudonymGenerator._date 同一形态，保证月/日原位数可原样带回。
_DATE_RE = re.compile(
    r"^(?P<year>\d{4})(?P<sep1>\D{1,2})(?P<month>\d{1,2})"
    r"(?P<sep2>\D{1,2})(?P<day>\d{1,2})(?P<tail>日?)$"
)

# 系数区间 1.2 ~ 1.8（步长 0.1），整数年平移 1 ~ 5 年。
# 由案卷种子确定性派生：同案卷同公式、不同案卷不同公式，降低可推测性。
_RATIO_MIN_TENTHS = 12
_RATIO_SPAN = 7
_SHIFT_MAX = 5

# r137：金额数字总位数上限。超过它的只能是长编号 / 流水号 / OCR 噪声，
# 不可能是金额；且在等长硬约束下乘以 k>1 必然进位，本来就表达不了。
# 设守卫既挡住病态超长输入构造巨大整数，也让回退语义显式化。
_MAX_AMOUNT_DIGITS = 18


@dataclass(frozen=True)
class FormulaPlan:
    """一份案卷共享的公式参数（纯内存、不落盘）。"""

    ratio: Fraction          # 金额系数，所有金额统一
    year_shift: int          # 日期整年平移量，所有普通日期统一
    seed_digest: str         # 种子摘要（只用于展示/审计，不含任何原文）

    @property
    def ratio_text(self) -> str:
        """人类可读系数，如 3/2 显示为 1.5。"""
        return str(float(self.ratio))


def derive_plan(seed_material: str) -> FormulaPlan:
    """从案卷种子派生公式参数。

    ``seed_material`` 由调用方用「输出根路径 + 该批次输入相对路径列表」
    拼成，保证同输入可复现、不同案卷系数不同；不含任何原文内容。
    """
    digest = hashlib.sha256(seed_material.encode("utf-8")).digest()
    tenths = _RATIO_MIN_TENTHS + digest[0] % _RATIO_SPAN
    shift = 1 + digest[1] % _SHIFT_MAX
    return FormulaPlan(
        ratio=Fraction(tenths, 10),
        year_shift=shift,
        seed_digest=digest.hex()[:16],
    )


def _scaled_units(value: Fraction, frac_len: int) -> int:
    """把非负精确有理数按原文小数位数做 ROUND_HALF_UP，返回最小单位整数。

    r137：原实现是 ``Decimal(n) / Decimal(d)`` 后再 ``quantize``，受
    decimal 默认上下文精度 28 位限制——整数部分超过 28 位时 quantize 抛
    ``InvalidOperation``，异常一路冒泡到 ``RedactionEngine.find()``，让
    「无法表达就回退假名」的设计口径变成整批脱敏失败。改为纯整数运算
    ``floor(value * 10**frac_len + 1/2)``：任意位数都不抛异常，也不会像
    Decimal 除法那样在量化之前先悄悄丢一次精度。
    """
    scale = 10 ** frac_len
    numerator = value.numerator * scale
    denominator = value.denominator
    return (2 * numerator + denominator) // (2 * denominator)


def _format_int_with_commas(int_text: str, had_commas: bool) -> str:
    """按原千分位模式重新插入逗号；整数位数不变时逗号数量必然相同。

    r137：改为纯字符串分组，不再走 ``int()`` 转换——既避开 CPython 对
    超长整数字符串的位数限制，也不会因前导零改变位数。
    """
    if not had_commas:
        return int_text
    groups = [int_text[max(i - 3, 0):i]
              for i in range(len(int_text), 0, -3)]
    return ",".join(reversed(groups))


def transform_amount(plain: str, plan: FormulaPlan) -> Optional[str]:
    """金额按统一系数缩放，并按原文格式等长序列化。

    成功返回替换串；无法解析、位数溢出、结果等于原文时返回 ``None``，
    由调用方回退既有逐位假名。
    """
    m = _AMOUNT_RE.match(plain)
    if m is None:
        return None

    prefix = m.group("prefix")
    int_raw = m.group("int_part")
    frac_raw = m.group("frac_part") or ""
    suffix = m.group("suffix") or ""

    had_commas = "," in int_raw
    int_digits = int_raw.replace(",", "")
    int_len = len(int_digits)
    frac_len = len(frac_raw) - 1 if frac_raw else 0

    # r137：病态超长数字串直接回退，既不参与公式也不构造巨大整数。
    if int_len + frac_len > _MAX_AMOUNT_DIGITS:
        return None

    # 原数值（Fraction 支持十进制字符串，全程精确，无浮点误差）
    try:
        original = Fraction(int_digits + frac_raw)
    except (ValueError, ZeroDivisionError):
        return None
    if original == 0:
        # 0 乘任何系数还是 0，无法产生有效脱敏值，回退。
        return None

    units = _scaled_units(original * plan.ratio, frac_len)
    if units <= 0:
        return None

    if frac_len:
        scale = 10 ** frac_len
        int_text = str(units // scale)
        rebuilt_frac = "." + str(units % scale).zfill(frac_len)
    else:
        int_text = str(units)
        rebuilt_frac = ""

    # 等长硬约束：整数位数必须与原文一致（前导零不补、溢出不截断）
    if len(int_text) != int_len:
        return None

    result = (prefix + _format_int_with_commas(int_text, had_commas)
              + rebuilt_frac + suffix)
    if len(result) != len(plain) or result == plain:
        return None
    return result


def transform_date(plain: str, plan: FormulaPlan) -> Optional[str]:
    """日期整体平移整年，月/日原样带回 —— 严格等长且保持间隔。

    只平移年份是为了保住月、日的原位数（1 位月不会变成 2 位月）。
    平移后为非法日历（如 2024-02-29 落到平年）时返回 ``None`` 回退。
    """
    m = _DATE_RE.match(plain)
    if m is None:
        return None

    year = int(m.group("year"))
    month = int(m.group("month"))
    day = int(m.group("day"))
    if not (1 <= month <= 12 and 1 <= day <= calendar.monthrange(year, month)[1]):
        return None

    # 默认往前平移（案卷日期多为过去时点）；越界则反向，仍越界则回退。
    shifted = year - plan.year_shift
    if shifted < 1920:
        shifted = year + plan.year_shift
    if not (1920 <= shifted <= 2099):
        return None
    if day > calendar.monthrange(shifted, month)[1]:
        return None

    result = (f"{shifted:04d}{m.group('sep1')}{m.group('month')}"
              f"{m.group('sep2')}{m.group('day')}{m.group('tail')}")
    if len(result) != len(plain) or result == plain:
        return None
    return result
