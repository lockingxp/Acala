"""证件/号码/日期/金额正则与轻量校验函数（r481：从 rules.py 下沉）。

r491：本模块依赖的 _PROVINCE_CODES / _valid_birth_date 已从门面
rules.py 下沉到 dictionary.py——依赖恢复单向，任何模块可独立导入。
"""

from __future__ import annotations

import re
from typing import Optional

from .dictionary import (ADDR_SUFFIX_RE, ADDR_VILLAGE_ORIENT_RE,
                         CASE_PROC_CHARS, OFFICER_ID_KEYWORDS, ORG_SUFFIXES,
                         _PROVINCE_CODES, _valid_birth_date)
from .rules_person import (GS, GX, PLACEHOLDER, _D0, _D1, _D2, _DCN,
                           _alt_pattern, is_plausible_person_name)
from .textnorm import cn_digits_to_arabic, strip_separators


def _is_cjk_char(ch: str) -> bool:
    """汉字判定（与 rules_role 同口径；正则段自身依赖，避免门面循环）。"""
    if not ch:
        return False
    code = ord(ch)
    return (0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF
            or 0xF900 <= code <= 0xFAFF)


# ---------------------------------------------------------------- 正则

RE_ID_CARD = re.compile(
    r"[1-9]\d{5}" + GS + r"(?:19|20)\d{2}" + GS + r"\d{2}" + GS + r"\d{2}" + GS + r"\d{3}" + GS + r"[\dXx]"
)

# 15 位旧版身份证（一代证，1999 年停发）：6 地区码 + 6 出生日期(YYMMDD，19YY)
# + 3 顺序码，**无校验位**。前后向断言防命中 18 位号码的内部子串。
RE_ID_CARD_15 = re.compile(r"(?<![\dXx])([1-9]\d{5}\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3})(?![\dXx])")

# 15 位号无校验位、纯数字流水串极易撞形（单据号/案卷号），必须上下文词守卫
_ID15_CTX = ("身份证", "身份证明", "证件", "一代证", "旧证", "号码为")


def is_valid_id_card_15(text: str) -> bool:
    """15 位旧版身份证：省级区划码合法 + 出生日期合法（年份视作 19YY）。"""
    s = re.sub(r"\D", "", cn_digits_to_arabic(text))
    if len(s) != 15 or not re.match(r"^[1-9]\d{5}\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{3}$", s):
        return False
    if s[:2] not in _PROVINCE_CODES:
        return False
    # r297：15 位年份为 YY，按 19YY 还原后校验真实历法（此前只查形态）
    return _valid_birth_date(1900 + int(s[6:8]), int(s[8:10]), int(s[10:12]))

RE_PHONE_MOBILE = re.compile(
    r"(?<!\d)[" + _D1 + r"][" + _D2 + r"][" + _DCN + r"]"
    + GS + r"[" + _DCN + r"]{4}" + GS + r"[" + _DCN + r"]{4}"
    + r"(?!\d)"
)
# +86 / 86 国际前缀（可与其后号码以空白/连字符分隔）；
# 与国内 11 位候选重叠时由仲裁按「更长优先」取整段
RE_PHONE_INTL = re.compile(
    r"(?<![\d+])(?:\+?86)" + GS
    + r"[" + _D1 + r"][" + _D2 + r"][" + _DCN + r"]" + GS
    + r"[" + _DCN + r"]{4}" + GS + r"[" + _DCN + r"]{4}"
    + r"(?!\d)"
)
RE_PHONE_LAND = re.compile(
    r"(?<!\d)[" + _D0 + r"][" + _DCN + r"]{2,3}"
    + GS + r"[" + _DCN + r"]{7,8}"
    + r"(?!\d)"
)
RE_PHONE_400 = re.compile(r"(?<!\d)400" + GS + r"\d{3}" + GS + r"\d{4}(?!\d)")

# r150：国际电话格式——+国家码-区号-号码（不硬编码 +86）
RE_PHONE_INTL_GENERIC = re.compile(
    r"(?<![\d+])\+\d{1,3}"
    + r"[\s\-]?"
    + r"(?:\d{1,4}[\s\-]){1,3}"
    + r"\d{4,10}"
    + r"(?!\d)"
)

# r362：loose_detection 开启时的宽松手机号——允许多个分隔符（含空格/连字符
# 混排），覆盖 OCR 把号码拆成「138-0013 8000」这类形态。默认不使用。
_GS_LOOSE = r"[\s\-‐-―－]*"
RE_PHONE_MOBILE_LOOSE = re.compile(
    r"(?<!\d)[" + _D1 + r"][" + _D2 + r"][" + _DCN + r"]"
    + _GS_LOOSE + r"[" + _DCN + r"]{4}" + _GS_LOOSE + r"[" + _DCN + r"]{4}"
    + r"(?!\d)"
)

# 统一社会信用代码：GB 32100 字符集（无 I/O/S/V/Z）。OCR 扫描件常见小写，
# 故正则同时收小写字母，由 is_valid_uscc 的 .upper() 归一化后校验。
RE_USCC = re.compile(r"[0-9A-HJ-NPQRTUWXYa-hj-npqrtuwxy]{2}\d{6}[0-9A-HJ-NPQRTUWXYa-hj-npqrtuwxy]{10}")

# 字符类门控（match_rules 热路径预筛，见 match_rules 注释）：单次 C 层搜索，
# 门控否定 ⇒ 对应正则族必无匹配（单向安全，只跳过不可能命中的段落）。
_GATE_DIGIT = re.compile(r"\d")
_GATE_ALNUM = re.compile(r"[A-Za-z0-9]")
# r113：连续中文数字（≥4 位，电话族下限是 11 位故 4 绝对安全）才唤醒
# 电话族扫描——「一个」「第一」这类单字不触发，性能与门控否定率不退化。
_GATE_CN_RUN = re.compile(r"[〇一二三四五六七八九]{4,}")

RE_BANK_CARD = re.compile(r"[1-9]\d{12,19}")

# r70：银行卡号空格/间隔号变体（OCR 扫描件常见「6222 0212 1212 3456」式分组）。
# 每个数字组之间允许 0 或 1 个空格/·/-；数字总数 13~19，且必须过 Luhn。
# 边界：左侧不得紧跟数字或空格（避免从更长数字串中部截取），右侧不得紧跟
# 数字或空格（避免吞入后续数字）。Luhn 校验在 match_rules 中执行。
RE_BANK_CARD_SP = re.compile(
    r"(?<!\d)[1-9](?:[ \u00b7\-]?\d){12,18}(?!\d)"
)

# r948：IBAN（ISO 13616 国际银行账号，BANK_CARD 族的字母形态）。
# folded 已删字母间空白（"FR18 6826 1710..." -> "FR1868261710..."），故
# folded 里 IBAN 是连续字母数字串。不加左右边界——标签/前后词胶连
# （"throughIBANNL25...settles"）是常态，由 match_rules 的「对齐点+定长窗
# mod-97」扫描截断；本正则只框候选 run（2 字母+2 数字头 + 11~32 字母数字
# 体，总长 15~36）。
RE_IBAN = re.compile(r"[A-Za-z]{2}[0-9]{2}[0-9A-Za-z]{11,32}")

# ---------------------------------------------------------------------------
# r949（J-0332 借鉴项 10/11）：ACCOUNT 编号族二批 + SECRET 密码/密钥/验证码族。
# 形态来源：Veil detect.py account/handle/secret 规则族 + blind3 泄漏样例。

# ACCOUNT 标签+值（对公账号 0378552190401 / Account 6230-5821-4417 /
# acct 30-221-889045）：值 7~26 位字母数字连字符、首位字母数字、末位数字。
# 折叠已删标签与值之间空白（「对公账号 0378…」→「对公账号0378…」）；
# [找是为加]? 吃「钉钉找xxx」式单字连接。值不含 CJK/空格，天然止于正文。
RE_ACCT_LABELED = re.compile(
    r"(?i)(?:资金账号|证券账号|对公账号|对公账户|个人账号|基本户|一般户"
    r"|账号|帐号|账户|帐户|户号|卡号|保单号"
    r"|acct(?:\s*(?:no\.?|number|#))?|account(?:\s*(?:no\.?|number|#))?|a/c)"
    r"[找是为加]?[:：#]?\s*"
    r"([0-9A-Z][0-9A-Z\-]{5,24}[0-9])"
)

# IM handle（家长微信 momo_xu88 / WeChat kev_1993 / 钉钉找 jiangwei_dev）：
# 平台词+用户名，用户名 4~30 位字母数字._- 。左边界防 wxPython 类误配。
RE_IM_HANDLE = re.compile(
    r"(?i)(?:微信号?|QQ号?|钉钉号?|飞书|企业微信|WeChat(?:\s*ID)?|WeCom"
    r"|Telegram|WhatsApp|Skype)"
    r"\s*[:：]?[找是为加]?\s*[(（]?\s*"
    r"([A-Za-z0-9_][A-Za-z0-9_.\-]{3,23})"
)

# IM handle 后置形态（ping xiaogao_claims on WeCom）：handle 在台词条之前，
# 折叠胶连「onWeCom」——值+on+平台词。值须含 _ 或 - 分隔（排普通英文词）。
RE_IM_HANDLE_AFTER = re.compile(
    r"(?i)(?<![a-z0-9])([a-z][a-z0-9]*(?:[_\-][a-z0-9]+){1,4})\s*on\s*"
    r"(?:WeChat|WeCom|Slack|Discord|Telegram|Teams|Skype)\b"
)

# @handle（Slack/工单提及 @zhangsan_ops / @ty.xu）：折叠把前词与 @ 胶连
# （「Ping @lchen_sec」→「Ping@lchen_sec」），故不能设左词边界——靠
# 「域名形态整段丢弃」后过滤排邮箱（ir@dencare.com.cn 匹配 @dencare.com.cn
# 以 .cn 结尾被滤；@163.com 同理）。长度上限 16 压折叠吞词。
RE_AT_HANDLE = re.compile(
    r"@[A-Za-z][A-Za-z0-9_\-]{1,14}(?:\.[A-Za-z0-9_]{1,6})?"
)
AT_HANDLE_TLD_SUFFIXES = (".com", ".cn", ".net", ".org", ".io", ".co", ".gov",
                          ".edu", ".info", ".biz", ".dev", ".app", ".me",
                          ".tv", ".cc", ".xyz", ".top", ".vip", ".club")

# DB 连接串（postgres://app_rw:Qx7!mR2p@10.8.3.41:5432/orders）：
# user 走 ACCOUNT、password 走 SECRET（两条 GT 分开计）。RE_URL 只认
# http/www，与本模式无重叠。
RE_DB_URL = re.compile(
    r"(?i)(postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|rediss|amqps?|ftps?|ssh)://"
    r"([A-Za-z0-9_.$\-]+):([^\s/@]+)@"
)

# SECRET token 前缀族（tk_9Qx2LmA7 / tk-8f3a91c27be04d / sk_test_9fQ2xLmP7 /
# glpat-… / ghp_… / AKIA… / xox…- / JWT eyJ…）：前缀即语义。左边界
# (?<![A-Za-z0-9])——CJK/标点/空格前可命中；「token tk_9Qx2LmA7」折叠胶连成
# 「tokentk_…」时由 RE_SECRET_TOKEN_LABELED（标签锚定）兜住。
RE_SECRET_TOKEN = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_\-]{8,}|(?:sk|pk|rk)_(?:live|test|prod)_[A-Za-z0-9]{6,}"
    r"|AKIA[0-9A-Z]{12,}|gh[pous]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_\-]{10,}"
    r"|xox[bporsa]-[A-Za-z0-9\-]{10,}|tk[-_][A-Za-z0-9]{6,}"
    r"|eyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,})"
)

# SECRET token 标签+值（巡检token tk_9Qx2LmA7 / 接口调用密钥暂用sk_test_…）：
# 折叠删空格后标签与值胶连（tokentk_…），标签锚定无需边界。
RE_SECRET_TOKEN_LABELED = re.compile(
    r"(?i)(?:token|令牌|密钥|apikey|api[_-]?key|access[_-]?key)\s*[:：=是为暂用]{0,3}\s*"
    r"(tk[-_][A-Za-z0-9]{6,}|sk-[A-Za-z0-9_\-]{8,}"
    r"|(?:sk|pk|rk)_(?:live|test|prod)_[A-Za-z0-9]{6,}"
    r"|glpat-[A-Za-z0-9_\-]{10,}|gh[pous]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{12,})"
)

# SECRET 密码/口令 标签+值（紧邻：临时口令Hq#7203xv / 交易密码806421 /
# pw is Kestrel#2291 / 密码已改成Tr!ng0#2024）。值须含数字或特殊字符——
# 排「password policy/change required」类纯英文短语误伤。
RE_SECRET_PW = re.compile(
    r"(?i)(?:初始|临时|旧|新|交易|登录|访问|管理员|数据库|server|db)?"
    r"(?:密码|口令|passcode|password|passwd|pwd|pw)\s*"
    r"(?:已改成|改成|改为|设为|设置为|重置为|是|为|is|was|:|：|=)?\s*"
    r"([A-Za-z0-9!@#$%^&*()_+=\-?.~]{6,32})"
)

# SECRET 密码标签+间隔+is/was（pwd for the staging portal is Welc0me#Jul24）：
# 标签后允许 24 字符连接语，值须含特殊字符（比紧邻版更严——间隔越长误伤
# 风险越高）。
RE_SECRET_PW_GAP = re.compile(
    r"(?i)(?:密码|口令|passcode|password|passwd|pwd|pw)\s*"
    r"(?:已改成|改成|改为|设为|设置为|重置为)?"
    r"[^\n]{0,24}?(?:是|为|is|was|:|：|=)\s*"
    r"([A-Za-z0-9!@#$%^&*()_+=\-?.~]{6,32})"
)

# SECRET 短信/动态验证码（验证码538216 / SMS code 604918）：标签+4~8 位数字。
RE_SECRET_SMS = re.compile(
    r"(?i)(?:验证码|校验码|动态码|动态密码|短信码|sms\s*code|verification\s*code"
    r"|one[- ]time\s*code|otp|2fa\s*code|security\s*code)"
    r"[^\d\n]{0,10}(?<![拨拨打电])(\d{4,8})(?!\d)"
)

# SECRET redis-cli -a <pw>（redis-cli -a Rk9#vT2mQ）：折叠删空格后
# 「redis-cli-aRk9#vT2mQ」，\s+ 全部放宽为 \s*。
RE_SECRET_REDIS = re.compile(
    r"(?i)redis-cli\s*(?:-\s*u\s*\S+\s*)?-\s*a\s*([^\s,，;；]+)"
)

# SECRET 键值对（password=Xk9#mP2vL / token=abc123…）：URL 查询串/配置行。
RE_SECRET_KV = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\s*[=:]\s*[\"']?"
    r"([A-Za-z0-9!@#$%^&*()_+=\-?.~]{6,})"
)

# ACCOUNT login is 用户名（the service login is svc_lantern）：值须含 _ 或 -
# 分隔（排普通英文词——login is required 不收）。
RE_ACCT_LOGIN_IS = re.compile(
    r"(?i)(?:login|username|account)\s*(?:is|:|=)\s*"
    r"([a-z][a-z0-9]{0,11}(?:[_\-][a-z0-9]{1,10}){1,2})"
)

# ACCOUNT 找+用户名（有事找 zhangwei_ops）：单字「找」+分隔用户名，窄口径。
RE_ACCT_FIND = re.compile(
    r"找\s*([a-z][a-z0-9]*(?:[_\-][a-z0-9]+){1,3})"
)

# ACCOUNT 引号用户名（authentication failed for user "app_rw"）
RE_ACCT_USER_QUOTED = re.compile(
    r"(?i)user\s*\"\s*([A-Za-z0-9_.$\-]{2,40})\s*\""
)

# ACCOUNT URL 查询串 user 参数（?user=svc_billing）
RE_ACCT_USERPARAM = re.compile(
    r"(?i)[?&;](?:user(?:name)?|uid|login|account)=([A-Za-z0-9_.$\-]{2,40})"
)

RE_OFFICER_ID_CTX = re.compile(
    r"(?:" + "|".join(OFFICER_ID_KEYWORDS) + r")"
    r"[\x00\s:：是为]*"
    r"(\d{9,20})"
)

RE_OFFICER_ID_BARE = re.compile(r"(?<!\d)(\d{11})(?!\d)")

RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+" + GS + r"@" + GS + r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# 网址：http(s):// 或 www. 起头；路径字符集不含 CJK 与中文标点，天然在中文边界截断
RE_URL = re.compile(
    r"(?:https?://|www\.)[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+(?::\d{1,5})?"
    # r689：路径字符集补 `/`——原字符集无斜杠致多段路径在第一个 `/` 后截断
    # （实测 https://a.cn/07/ARTICLE_6601999654149319780.HTML 只匹配到 /07，
    # 尾部 /ARTICLE_...HTML 整段漏脱，r684-r686 三轮噪声评估 URL 残留 76% 的根因）。
    # URL 路径天然以 `/` 分段、无空格，补斜杠不会越界吞中文正文。
    r"(?:/[A-Za-z0-9\-._~!$&'()*+,;=:@%?=&/]*)?"
)

# IPv4：四段点分；匹配后再过 is_valid_ipv4（每段 0-255、无前导零）
RE_IP = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")

# 护照/通行证号：中国普通护照 E+8位；港澳居民来往内地通行证 H(港)/M(澳)+8位；
# 台湾居民来往大陆通行证 T+8位（新版）、L+8位（旧版）。
# 数字串本身太通用（单据流水、编号），必须附近出现证件语境词才收。
RE_PASSPORT = re.compile(r"(?<![A-Za-z0-9])([EHMTehmt]\d{8})(?!\d)")
_PASSPORT_CTX = ("护照", "通行证", "证件号码", "证件号", "证号")

# J-0205/J-0192：证件号族补全（默认关，需上下文锚定防误报）。
# 这些号码裸串与流水号/单据编号形态重叠，单独数字串误报率极高，
# 故一律要求前文/近旁出现证件语境词才收（同 USCC/PASSPORT 守卫思路）。
#   驾驶证号：第一代 9~12 位数字；第二代与身份证同形（已由 ID_CARD 覆盖），
#             这里只收带「驾驶证」语境的 12~15 位档案号。
#   纳税人识别号：15/17/18/20 位大写字母数字（统一社会信用代码已单列）。
#   医保卡号：10 位数字；社保卡号 18 位与身份证同形（ID_CARD 覆盖）。
#   职业资格证号：律师执业证（省简称+7~8位）/ 公证员/医师执业编码 / 人大代表证。
RE_DRIVER_LICENSE = re.compile(r"(?<![0-9A-Za-z])([0-9]{12,15})(?![0-9A-Za-z])")
RE_TAX_ID = re.compile(r"(?<![0-9A-Za-z])([0-9A-HJ-NPQRTUWXY]{15}|[0-9A-HJ-NPQRTUWXY]{17}|[0-9A-HJ-NPQRTUWXY]{18}|[0-9A-HJ-NPQRTUWXY]{20})(?![0-9A-Za-z])")
RE_MEDICAL_ID = re.compile(r"(?<![0-9])([0-9]{10})(?![0-9])")
RE_PROFESSIONAL_ID = re.compile(
    r"(?<![0-9A-Za-z])"
    r"(?:(?:[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]"
    r"[0-9A-Z]{6,14})|(?:\d{8,14}))"
    r"(?![0-9A-Za-z])"
)
_DRIVER_LICENSE_CTX = ("驾驶证", "驾照", "驾驶执照", "机动车驾驶证")
_TAX_ID_CTX = ("纳税人识别号", "纳税识别号", "税号", "纳税人识别号")
_MEDICAL_ID_CTX = ("医保卡", "医保号", "医疗保障", "社保卡", "医保编号")
_PROFESSIONAL_ID_CTX = ("执业证", "执业资格", "资格证", "公证员", "医师执业",
                        "律师执业", "人大代表", "代表证号", "证书编号")

# J-0163 竞品实体字典对照补齐（全部默认关 + 语境守卫，防误报）。
# 来源：安华金和 DMS V3.2 敏感数据特征库与竞品对标情报；产品原有 USCC/护照/
# 身份证/银行卡/车牌等已覆盖，这里补的是确实缺失的结构化强标识。
# 每条都要求证件/设备语境词在近旁（±25 字），裸串不收（同 USCC 守卫思路）。
RE_MAC = re.compile(r"(?<![0-9A-Fa-f:_\-])((?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2})(?![0-9A-Fa-f:_\-])")
RE_VIN = re.compile(r"(?<![0-9A-Za-z])([A-HJ-NPR-Z0-9]{17})(?![0-9A-Za-z])")  # 车架号：不含 I/O/Q
RE_IMEI = re.compile(r"(?<![0-9])([0-9]{14,15})(?![0-9])")                    # IMEI 15 / MEID 14
RE_MILITARY_ID = re.compile(
    r"(?<![一-龥0-9])((?:[陆海空武警]|解放军|[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼])"
    r"字第?[0-9A-Z]{4,12}号?)(?![0-9A-Za-z])")
RE_ORG_CODE = re.compile(r"(?<![0-9A-Za-z])([0-9A-Z]{9})(?![0-9A-Za-z])")     # 组织机构代码 9 位
RE_BUSINESS_REG = re.compile(r"(?<![0-9])([0-9]{15})(?![0-9])")               # 工商注册号 15 位
RE_HOME_PERMIT = re.compile(r"(?<![0-9])([0-9]{11})(?![0-9])")                 # 回乡证 11 位
RE_CUSTOMS_NO = re.compile(r"(?<![0-9])([0-9]{18})(?![0-9])")                  # 海关编号 18 位
RE_MED_INST = re.compile(r"(?<![0-9A-Za-z])([0-9A-Z]{10,18})(?![0-9A-Za-z])") # 医疗机构登记号
_MAC_CTX = ("MAC", "mac", "网卡", "物理地址", "硬件地址")
_VIN_CTX = ("车架", "VIN", "vin", "车辆识别", "车辆代号")
_IMEI_CTX = ("IMEI", "imei", "MEID", "meid", "手机串号", "设备识别")
_MILITARY_ID_CTX = ("军官证", "士兵证", "警官证", "部队", "军籍")
_ORG_CODE_CTX = ("组织机构代码", "机构代码", "组织代码")
_BUSINESS_REG_CTX = ("工商注册号", "注册号", "工商登记")
_HOME_PERMIT_CTX = ("回乡证", "返乡证", "港澳居民来往")
_CUSTOMS_NO_CTX = ("海关编号", "海关编码", "报关单", "进出口")
_MED_INST_CTX = ("医疗机构登记", "医疗机构执业", "医院登记号")

# IP 的上下文关键词（借鉴 USCC 守卫思路）：纯数字点分串可能是软件版本号
# （如 2.3.1.4），必须附近出现网络语境词才收。
_IP_CTX = ("IP", "ip", "Ip", "iP", "地址", "服务器", "主机", "网络",
           "内网", "外网", "访问", "日志", "端口", "节点")

# 上下文关键词 -> 单次正则交替（性能：见 _alt_pattern）
_ID15_CTX_RE = _alt_pattern(_ID15_CTX)
_PASSPORT_CTX_RE = _alt_pattern(_PASSPORT_CTX)
_IP_CTX_RE = _alt_pattern(_IP_CTX)
_DRIVER_LICENSE_CTX_RE = _alt_pattern(_DRIVER_LICENSE_CTX)
_TAX_ID_CTX_RE = _alt_pattern(_TAX_ID_CTX)
_MEDICAL_ID_CTX_RE = _alt_pattern(_MEDICAL_ID_CTX)
_PROFESSIONAL_ID_CTX_RE = _alt_pattern(_PROFESSIONAL_ID_CTX)
_MAC_CTX_RE = _alt_pattern(_MAC_CTX)
_VIN_CTX_RE = _alt_pattern(_VIN_CTX)
_IMEI_CTX_RE = _alt_pattern(_IMEI_CTX)
_MILITARY_ID_CTX_RE = _alt_pattern(_MILITARY_ID_CTX)
_ORG_CODE_CTX_RE = _alt_pattern(_ORG_CODE_CTX)
_BUSINESS_REG_CTX_RE = _alt_pattern(_BUSINESS_REG_CTX)
_HOME_PERMIT_CTX_RE = _alt_pattern(_HOME_PERMIT_CTX)
_CUSTOMS_NO_CTX_RE = _alt_pattern(_CUSTOMS_NO_CTX)
_MED_INST_CTX_RE = _alt_pattern(_MED_INST_CTX)


def is_valid_ipv4(text: str) -> bool:
    """严格 IPv4：四段、0-255、无前导零（01.2.3.4 视为非法写法）。"""
    parts = text.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p.isdigit() or (len(p) > 1 and p[0] == "0"):
            return False
        if int(p) > 255:
            return False
    return True

RE_PLATE = re.compile(
    r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]"
    r"[A-HJ-NP-Z]"
    + GS + r"·?"                       # 省牌字母与号码间允许「·」（鲁F·12345警）
    + r"[A-HJ-NP-Z0-9]{4,6}"
    # 特型车牌尾缀：警（警车）/挂（挂车）/学（教练）/港/澳（跨境）——是号牌的一部分
    r"(?:警|挂|学|港|澳)?"
)
# r150：国际车牌格式——英式 AB12 CDE / 美式 ABC-1234 / 欧盟 AB 1234 CD
# 需上下文词守卫（车牌/Plate/号牌），防裸字母数字串误报
RE_PLATE_INTL = re.compile(
    r"(?:[A-Z]{2}\s*\d{2}\s*[A-Z]{3}"       # 英式：AB12 CDE
    r"|[A-Z]{3}" + GS + r"\d{3,4}"          # 美式：ABC-1234
    r"|[A-Z]{2}\s*\d{3,4}\s*[A-Z]{2})"     # 欧盟：AB 1234 CD
)

# ---------------------------------------------------------------- r60 可选类型
# 权属证书编号（默认关）：不动产权/房产/土地承包经营权等证书流水号。
#   形态：鲁（2020）蓬莱区不动产权第0012345号 / 蓬房权证蓬莱字第012345号 /
#         农地承包权（蓬莱）第370600123号。
#   依据：《公安机关执法公开规定》第十五条、行政执法公示办法（福州）第七条
#   均将「动产或不动产权属证书编号」列入文书公开删除清单。
#   三重锚定防误伤：证书类关键词 + 年份括号（可选）/「第/字第/No」+ 4 位以上
#   流水号 +「号」（可省）；扫描前再做关键词 C 层预筛（无关键词不跑正则）。
RE_PROPERTY_CERT = re.compile(
    # 前缀：省简称起头（鲁（2020）…）或空 —— 不用宽 CJK 前缀，防止把
    # 「当事人持有/该户的」这类动词短语整段吞入脱敏区。
    r"(?:[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][一-龥]{0,8})?"
    r"(?:[（(][12]\d{3}[）)])?[一-龥]{0,6}"
    r"(?:不动产权|房权证|房产证|房地产权|土地承包经营权|农地承包权|承包经营权"
    r"|宅基地使用权|林权|草原使用权|海域使用权|房地证)"
    r"[一-龥]{0,8}(?:[（(][一-龥0-9]{0,8}[）)])?[一-龥]{0,4}"
    r"(?:字第|第|No\.?|no\.?)\s*\d{4,12}\s*号?"
)
_PROPERTY_KEYWORDS = (
    "不动产权", "房权证", "房产证", "房地产权", "承包经营权", "农地承包权",
    "宅基地使用权", "林权", "草原使用权", "海域使用权",
    # r83 补漏（gap1）：「沪房地证字第…」的不动产权证简称，与「房权证」并存的实务形态。
    "房地证",
)

# 经纬度坐标（默认关）：个保法「行踪轨迹」敏感个人信息。土地/渔业/草原执法
# 勘验笔录常出现点位坐标。两种可靠形态：
#   A. 中文标注对：北纬36.51度 东经117.23°（成对出现才收——单「北纬30度」
#      在地理描述中常见，单独不构成行踪轨迹）；
#   B. 纯数字对（逗号分隔）：36.5123,117.2345 —— 两侧均 ≥3 位小数排开金额/
#      百分比（一般 1~2 位），纬度 0-90 / 经度 0-180 范围排开普通小数对。
RE_COORD_CN = re.compile(
    r"(?:北纬|南纬)\s*\d{1,2}(?:\.\d{1,6})?\s*[°度]?"
    r"[^\u4e00-\u9fa5\d]{0,4}"
    r"(?:东经|西经)\s*\d{1,3}(?:\.\d{1,6})?\s*[°度]?"
)
RE_COORD_PAIR = re.compile(
    r"(?<![\d.])"
    r"(?:[0-8]?\d|90)\.\d{3,6}"                    # 纬度 0-90，≥3 位小数
    r"\s*[,，]\s*"
    r"(?:1[0-7]\d|\d{1,2})\.\d{3,6}"               # 经度 0-180，≥3 位小数
    r"(?![\d.])"
)
# 「纬度：37.865，经度：120.751」标签写法：标签必须一纬一经成对
# （匹配后 Python 校验 group1/group3），单个「纬度37.5」不构成坐标对。
RE_COORD_LABELED = re.compile(
    r"(纬度|经度)\s*[:：]?\s*(\d{1,3}(?:\.\d{1,6})?)"
    r"[^\u4e00-\u9fa5\d]{1,6}"
    r"(纬度|经度)\s*[:：]?\s*(\d{1,3}(?:\.\d{1,6})?)"
)

# 案号：年份锚定，容忍标签/冒号/括号/折叠分隔符的各种写法。
# 结构：(2026) 法院代字 案件类型 序号 号
#   · 可选前缀「案号：」「案号:」；
#   · 年份可用 （）() [ ] 〔〕 包裹；
#   · 法院代字与案件类型之间允许出现 PDF 抽取产生的折叠分隔符(\x00)；
#   · 序号后允许「之一/之三」等分案后缀。
# 案号前缀左延展守卫：挡掉句首动词/连词，避免把「向当事人送达了」「当事人收到」
# 整段吞入案号脱敏区（precision 守卫；recall 优先保证年份括号+序号+号本体必中）。
# 延展在 match_rules 里「命中位置向左逐字扫描」实现（O(命中数×12)），不走正则前缀，
# 否则每次全文扫描都做逐字负向前瞻，开销是 O(文本长)（曾实测 RE_CASE_NO.finditer 占满 5.6ms）。
_LEAD_VERB = (
    "到收了是即将已经由被对向与及该本各某此其在从把给为称叫系谓说名姓人员者的"
    "送达接收查审调处作制据依按关于经因故并且而如若曾受获取使令命"
    "了者地"
)
_LEAD_VERB_SET = frozenset(_LEAD_VERB)

RE_CASE_NO = re.compile(
    r"(?:案号[:：]?)?"                                   # 可选标签「案号：」——不进脱敏区
    + GX                                                 # 标签与年份间的任意分隔
    + r"("                                               # group 1：脱敏区从机关名/年份起
    + r"(?:[（(][^（）()]{0,8}[）)])?"                   # 可选前置机关名，如（肥料）
    + GX                                                 # 与前段间的分隔
    + r"(?:[（(\[〔]\s*20\d{2}\s*[）)\]〕]"              # 年份 A：括号形态（2026 / 〔2026〕）
    + r"|第\s*20\d{2}\s*年)"                             # 年份 B（r83 gap3）：无括号「第2025年」——
                                                          # 强制年份前有「第」，避免「2025年5月1号」
                                                          # 这类日期里的「1号」被当案号序号吞入
    + r"[一-龥A-Za-z0-9\x00\-‐-―_]{0,20}?"              # 法院代字 + 案件类型（含折叠分隔），允许为空；
                                                          # r486 审计：容忍下划线分隔（「罚_2_号」形态）
    + r"_?\d{1,6}_?"                                     # 序号（r486 审计：两侧下划线可选——
                                                          # 「烟蓬农（肥料）罚〔2024〕_2_号」实测漏替）
    + r"(?:\s*[-—－]\s*[？?＊*]\s*)?"                    # r412（r002 审计 #7）：缺日占位变体
                                                          # 「8-？号」——源文即以？占位（OCR 不可读位），
                                                          # 原正则要求序号后紧跟之/号而整体漏识别
    + r"(?:之[一二三四五六七八九十百零\d]+)?"            # 之分案后缀
    + r"\s*号"
    + r")"
)

# 文书/证据编号：抽样单、检验报告等附随文书的流水号（如 YT2025076、
# No.F-WT-2025-141）。须紧跟引导词，且引导词须带「为」或冒号，避免误伤
# 「单据编号E12345678」「物流单号SF1234567890」这类普通单据/物流单号（非敏感）。
RE_DOC_NO = re.compile(
    r"(?:编号为|编号[:：]\s*|单号[:：]\s*|N[oO]\.?\s*)"
    + r"("
    # r017 审计 F010：纯数字证号（「NO.23011282」动物检疫证号）——
    # 旧式首字限字母，纯数字编号整段漏检；首字放宽为字母/数字。
    + r"[A-Za-z0-9][A-Za-z0-9\-]{1,30}?\d[A-Za-z0-9\-]*"
    + r")"
    + r"(?![A-Za-z0-9])"
)

# 无引导词的文书编号：形如「…每瓶300克。YT2025076的《……抽样单》记录…」——
# 前面没有「编号为/No.」，靠「紧跟文书标题」这一上下文判定。
# 形态收紧为「2~3 位大写字母 + 年份 + 2~6 位流水号」，且必须紧邻「的《」/「《」，
# 因此不会误伤「订单号20261102001」「物流单号SF1234567890」「GB/T 15063-2020」。
RE_DOC_NO_BARE = re.compile(
    r"(?<![A-Za-z0-9\-])"                          # 左侧不是编号字符
    + r"([A-Z]{2,3}(?:19|20)\d{2}\d{2,6})"         # 代字 + 年份 + 流水号
    + r"(?![A-Za-z0-9\-])"                         # 右侧不是编号字符
    + r"(?=的?《)"                                 # 紧跟文书标题
)

# --- 社交通信账号（微信号/QQ/支付宝等） ---
# 强上下文守卫：必须有「微信号/QQ号/支付宝」等平台词 + 冒号（或「号」字），
# 账号本体两种形态：①字母起头的 6~20 位 ID（微信 ID 规则，可带 _-）；
# ②5~11 位纯数字（QQ 号）。自然语句（如「微信支付已开通」「加微信聊」）
# 不满足「平台词+分隔符+账号形态」的三重条件，不会误报。
RE_SOCIAL = re.compile(
    r"(?:微信号?|微信账号|VX号?|vx号?|QQ号?|ｑｑ号?|扣扣号?|支付宝账号?|支付宝号)"
    r"[:：\s]{0,2}"
    r"("
    r"[A-Za-z][A-Za-z0-9_\-]{5,19}"                # ① 字母起头 ID（微信风格）
    r"|\d{5,11}"                                   # ② 纯数字（QQ 风格）
    r")"
    r"(?![A-Za-z0-9_\-])"
)

# --- r946（J-0332 借鉴项 4，源：Veil detect.py ID_NO 标签族）编号族 ---
# 病历号/工号/学号/合同编号等标签 + 值（字母数字+连字符/点）。
# blind3 实测 ID_NO 漏 67/68（98.5%），是规则层最大未落地泄漏源。
# 精度要点：①标签全为强语义编号词（「编号」裸词不收——太泛）；
# ②长词优先（「会员编号」列「会员号」前；「案号」不收——CASE_NO 专管）；
# ③值后界 (?![A-Za-z0-9]) 防吞后续；④与 PHONE 重叠（「医保号
# 13800138000」电话形态）由仲裁高分 PHONE 胜出。
_ID_NO_LABELS = (
    "病历号|病案号|住院号|门诊号|就诊卡号|就诊号|医保卡号|医保号|社保卡号|社保号|健康卡号|床号"
    "|工号|员工编号|员工号|职工号|人员编号|学号|考生号|护照号码?|港澳通行证号?|驾驶证号|执业证号|执业证书编号|律师证号|会员编号|会员号"
    "|合同编号|协议编号|合同号|保单号|理赔号|报案号|赔案号|立案编号|案件编号|档案号|客户号|坐席号?"
    "|工牌号|胸卡号|胸牌号|门禁卡号|饭卡号"
    "|工单号|运维单号|事件单号|问题单号|变更单号"
    "|投资者编号|投资编号|资金账号|股东代码"
    "|问诊单号|诊疗卡号|挂号号|处方号|检查号|检验号|影像号|病理号|体检号"
)
# 英文标签（folded 无空格，标签与值粘连：passportE7731904K / empno.E20419）
_RE_ID_NO_EN = (
    r"(?:passport|employee|staff|badge|member|patient|policy|student|"
    r"empno|empno\.|employeeno|staffid|memberid|patientid|mrn)"
    r"(?:no\.?|number|id)?"
)
RE_ID_NO_LABELED = re.compile(
    r"(?i)(?:" + _ID_NO_LABELS + r")[:：号为是]?\s*"
    r"(?=[一-龥A-Za-z0-9\-_.]{2,20}\d)"
    r"(?P<val>"
    r"[一-龥]{1,4}-[A-Za-z0-9][A-Za-z0-9\-_.]{1,18}"
    r"|[A-Za-z0-9][A-Za-z0-9\-_.]{2,19}"
    r")"
    r"(?![A-Za-z0-9])"
    r"|" + _RE_ID_NO_EN + r"[:#]?\s*"
    r"(?P<val2>[A-Za-z0-9][A-Za-z0-9\-_.]{2,19})(?![A-Za-z0-9])"
)
# --- r946（J-0332 借鉴项 5，源：Veil detect.py HOST 五条收敛为两条）内网主机名 ---
# ①内网 TLD：xxx.internal / xxx.corp / xxx.local 等（blind3 HOST 漏 54/55
#   的主力形态：legal-oa.hongde.local、pay-admin.int.r... 类）；
# ②角色主机名：前缀-角色-编号（oa-app01 / mysql-db02）。
# 分数 0.70 让位 URL（0.85，URL 里的 host 由整段 URL 承接）。
RE_HOST = re.compile(
    r"[a-z0-9][a-z0-9\-]{1,30}(?:\.[a-z0-9\-]+){0,6}"
    r"\.(?:internal|corp|intra|local|lan|priv|svc\.cluster\.local)(?![A-Za-z0-9_\-])"
    r"|(?:[a-z0-9\-]{1,30}\.){1,6}(?:int|intra|internal|corp|priv|private)\.[a-z0-9\-]+\.[a-z]{2,}(?![A-Za-z0-9_\-])"
    r"|(?:[a-z0-9\-]{1,30}\.){1,6}[a-z0-9]+-(?:inner|internal|intra|corp|office)\.[a-z]{2,}(?![A-Za-z0-9_\-])"
    r"|(?<![A-Za-z0-9_.\-])[a-z]{2,10}(?:-[a-z0-9]{1,10}){0,3}"
    r"-(?:app|db|web|api|srv|svc|node|cache|redis|mq|kafka|es|gw|lb|vm|nas|fs|bastion|jump|proxy|mysql|pg)-?\d{1,3}(?![A-Za-z0-9_\-])"
)

# --- r488 产品名/证号（默认关，用户 2026-11-27 令） ---
# 产品名两条识别路：
#   A) 引号品牌名 + 邻接品类词：「草克星」除草剂、「高产 888」玉米种子——
#      品类词同时决定假名池品类（类别保真：农药假名仍是农药名）；
#   B) 品类物品词典直接命中（涉案高频：水产品、常见农资）。
# 证号三类走关键词引导（值内必有数字守卫，防「许可证号是重要」误报）。

# 邻接品类词 → 假名池品类（引号品牌名的 category 编码用）。
# r488 池扩展：兽药独立于农药（兽药≠农药，原映射是错的）；
# 新增动物（家畜家禽）与植物（苗木花卉果树）两池。
PRODUCT_CATEGORY_WORDS = {
    "农药": "农药", "杀虫剂": "农药", "杀菌剂": "农药",
    "除草剂": "农药",
    "兽药": "兽药", "兽用药": "兽药", "疫苗": "兽药",
    "种子": "种子", "苗种": "种子", "鱼苗": "水产", "虾苗": "水产",
    "肥料": "肥料", "复合肥": "肥料", "饲料": "饲料", "饲料原料": "饲料",
    "家畜": "动物", "家禽": "动物", "牲畜": "动物", "活禽": "动物",
    "苗木": "植物", "花卉": "植物", "果树": "植物", "树苗": "植物",
}

# 引号品牌名 + 邻接品类词（组1=品牌名；品类词在组外，供 category 提取）。
# 品类词前允许 0-4 个修饰字（「玉米种子」「小麦复合肥」——品类词不必
# 紧贴闭引号，「高产 888」玉米种子 才能命中）。
_RE_PRODUCT_QUOTED = re.compile(
    r"[「『\"']([^「」『』\"']{2,12})[」』\"']"
    r"\s{0,2}牌?\s{0,2}[一-龥]{0,4}?(种子|农药|杀虫剂|杀菌剂|除草剂|兽药|疫苗|"
    r"肥料|复合肥|饲料|鱼苗|虾苗|家畜|家禽|牲畜|活禽|苗木|花卉|果树|树苗)"
)

# 涉案高频物品词典（直接命中；通用名——假名池同品类等长替换）。
# r488 池扩展：水产/肥料之外，补动物（家畜家禽）、植物（苗木花卉果树）、
# 兽药；全部 ≥2 字（单字「猪/鱼」误伤面大，不入词典；单字输入由生成器
# 的 1 字桶/组合兜底接住）。
PRODUCT_DICT = (
    # 水产
    "鲫鱼", "草鱼", "鲢鱼", "鳙鱼", "鲤鱼", "鲈鱼", "黑鱼", "鲶鱼",
    "鳜鱼", "黄颡鱼", "罗非鱼", "小龙虾", "中华鳖", "河蟹", "青虾",
    "克氏原螯虾", "梭子蟹", "基围虾", "石斑鱼", "甲鱼",
    # 肥料
    "磷酸二铵", "尿素", "复合肥", "过磷酸钙", "硫酸钾", "氯化钾",
    "有机肥", "农家肥", "叶面肥", "冲施肥",
    # 饲料
    "豆粕", "麸皮", "米糠", "鱼粉", "骨粉", "秸秆", "青贮",
    "浓缩料", "预混料", "配合饲料", "全价饲料", "乳猪料", "育肥料",
    # 动物（家畜家禽特种养殖）
    "生猪", "仔猪", "母猪", "公猪", "肉牛", "奶牛", "黄牛",
    "山羊", "绵羊", "肉羊", "蛋鸡", "肉鸡", "公鸡",
    "鸡苗", "肉鸭", "蛋鸭", "鸭苗", "肉鹅", "鹅苗",
    "水貂", "獭兔", "肉狗", "肉驴", "梅花鹿",
    # 植物（苗木花卉果树）
    "杨树", "柳树", "松树", "柏树", "槐树", "榆树", "樟树",
    "桂花", "月季", "牡丹", "杜鹃", "山茶", "冬青", "黄杨",
    "银杏", "樱花", "绿萝", "苹果树", "樱桃树", "核桃树",
    "树苗", "苗木", "果树", "花卉", "金银花", "广玉兰",
    # 兽药
    "疫苗", "兽药", "土霉素", "阿莫西林", "氟苯尼考", "链霉素", "庆大霉素", "黏菌素",
    "伊维菌素", "泰乐菌素", "黄芪多糖", "板蓝根",
    "猪瘟疫苗", "蓝耳疫苗", "禽流感疫苗", "新城疫疫苗",
)
# r563：农药/肥料剂型词表（国标剂型有限集，右锚定用）——「0.5%氯吡脲
# 可溶液剂」型品名 = 浓度%+成分名+剂型尾，成分名无法穷举（成千上万种
# 农药），靠剂型词右锚定向前吞。佳果缘卷 8-12 个品名串零识别实证
# （under-mask 盲区：未识别→未建键→自检无键可比）。
PRODUCT_FORMULATION_WORDS = (
    "可溶液剂", "水溶肥料", "水分散粒剂", "可湿性粉剂", "微囊悬浮剂",
    "悬乳剂", "油悬浮剂", "干悬浮剂", "可分散油悬浮剂", "可溶粉剂",
    "缓释剂", "泡腾片剂", "种衣剂", "颗粒剂", "悬浮剂", "水乳剂",
    "微乳剂", "乳油", "粉剂", "片剂", "大粒剂", "细粒剂", "微粒剂",
    "饵剂", "气雾剂", "烟剂", "熏蒸剂", "挥散剂", "展膜油剂",
)
# 浓度前缀可选并入 group（「0.5%氯吡脲可溶液剂」整串 / 「含腐植酸
# 水溶肥料」无浓度两态），成分主体 1~12 汉字**贪婪**（非贪婪会把
# 「氯吡脲」截成「吡脲」——r563 首版实测），剂型尾右锚定。
_RE_PRODUCT_FORMULATION = re.compile(
    r"((?:\d+(?:\.\d+)?%[一-鿿]?)?"
    r"[一-鿿]{1,12}"
    r"(?:" + "|".join(PRODUCT_FORMULATION_WORDS) + r"))"
)
# r563 化学浓度路：浓度% + 成分名 + 化学尾字（烯/酯/霉素/酮/胺/脲/
# 灵/丹）——无剂型尾的纯成分名（「18%d-柠檬烯」「注射用硫酸链霉素」
# 的「链霉素」）。浓度必选（「酸」「酮」日常高频，无浓度锚定误伤大）。
PRODUCT_CHEM_TAIL_WORDS = ("烯", "酯", "霉素", "酮", "胺", "脲", "灵", "丹", "酸")
_RE_PRODUCT_CHEM = re.compile(
    r"(\d+(?:\.\d+)?%[一-鿿A-Za-z]?[一-鿿·-]{1,10}?"
    r"(?:" + "|".join(PRODUCT_CHEM_TAIL_WORDS) + r"))"
)

_RE_PRODUCT_DICT = re.compile(
    "(" + "|".join(sorted(PRODUCT_DICT, key=len, reverse=True)) + ")"
)

# 登记证号：农药登记证 PD2023-1234 / 农肥（2023）准字0123号 / 通用字母数字串
_RE_REG_NO = re.compile(
    r"(?:农药登记证号?|肥料登记证号?|登记证号)\s*[:：]?\s*("
    r"PD\d{4,8}(?:[-—]\d+)*"
    r"|[一-龥]{0,6}[（(]\d{4}[）)][一-龥]{0,4}\s*\d{2,8}\s*号?"
    r"|[A-Za-z0-9]{2,20}(?:[-—][A-Za-z0-9]+)*"
    r")"
)

# 备案号/许可证号：关键词 + 值。值双守卫（r488 审计轮补）：
#   ① 必有数字（证号形态）；② 值内禁叙述虚词（的了是在和与及）——
# 「备案号是2024年的事」的值「是2024年的事」含是/的 → 拒，防叙述句误报。
_RE_CERT_VALUE_GUARD = r"(?![^，。；、\s]{0,12}[的了是在和与及])"

# 备案号：备案号/备案编号 + 值（值内必有数字）
_RE_RECORD_NO = re.compile(
    # r559：备案号之外扩「产品批号/批号」——农药/药品包装高频
    # （「产品批号：22051601」佳果缘卷残留实证），标签锚定下 8 位
    # 纯数字误伤面小。
    r"(?:备案(?:号|编号)|(?:产品)?批号)\s*[:：]?\s*("
    r"(?=[^，。；、\s]{2,30}\d)" + _RE_CERT_VALUE_GUARD +
    r"[一-龥A-Za-z0-9（）()〔〕\-—·]{2,30}"
    r")"
)

# 许可证号：许可证号/生产经营许可证号 + 值（值内必有数字）
_RE_LICENSE_NO = re.compile(
    r"(?:生产经营许可证号?|经营许可证号?|许可证号|许可证编号|许可证号)"
    r"\s*[:：]?\s*("
    r"(?=[^，。；、\s]{2,30}\d)" + _RE_CERT_VALUE_GUARD +
    r"[一-龥A-Za-z0-9（）()〔〕\-—·]{2,30}"
    r")"
)

# r559：药品批准文号——「国药准字H37021948」固定前缀形态（无许可证
# 标签），LICENSE_NO 族收治（同形态假名）。前缀字面有限集合 +
# H/Z/S/B（化学药/中成药/保健食品/进口）+ 8 位数字。
_RE_DRUG_APPROVAL_NO = re.compile(
    r"(国药准字|国食健字|卫食准字|食药监准字)\s*([HZSB]\d{8})"
)

# --- 案号前缀左延展辅助 ---
# 案号本体形如「烟农肥料交〔2026〕2号」「烟蓬农（肥料）罚告〔2026〕5号」：
# 年份括号之前还有机关代字 + 案件类型，且类型中可能夹带括号（如「（肥料）」）。
# RE_CASE_NO 只锚定年份起（保证召回与性能），前缀由下面两个函数逐字补齐。
_PAREN_CLOSE = "）)"
_PAREN_OPEN = "（("

# r625：前一完整案号尾部判据——左延展遇「号」且左侧窗口已是完整案号时停，
# 防止「〔2013〕16号〔2013〕16号」两个案号被合并成一个 span。
_RE_PREV_CASE_TAIL = re.compile(
    r"(?:[（(\[〔]\s*20\d{2}\s*[）)\]〕]|第\s*20\d{2}\s*年)"
    r"\s*[\u4e00-\u9fa5A-Za-z0-9]{0,10}号$"
)


def _match_open_paren(folded: str, close_idx: int) -> int:
    """close_idx 指向右括号，返回其配对左括号下标；无配对返回 -1。"""
    depth = 0
    i = close_idx
    while i >= 0:
        c = folded[i]
        if c in _PAREN_CLOSE:
            depth += 1
        elif c in _PAREN_OPEN:
            depth -= 1
            if depth == 0:
                return i
        i -= 1
    return -1


def _extend_case_prefix(folded: str, s: int, limit: int = 16) -> int:
    """从 s 向左延展案号的机关/类型前缀，返回新的起点下标。

    规则：
      · 遇占位符（已脱敏区）即停，不跨段吞字；
      · 遇引导动词/助词（送达、向、本、了…）即停，避免把整句吞进脱敏区；
      · 遇右括号时成对跨过（含括号内文字），使「烟蓬农（肥料）罚告」中的
        「（肥料）」留在脱敏区内；
      · 遇未闭合的左括号即停（属于外层包裹，如「（烟农肥料交〔2026〕2号）」）。
    """
    ls = s
    run = 0
    while ls > 0 and run < limit:
        ch = folded[ls - 1]
        if ch == PLACEHOLDER:
            break
        # r625：遇「号」且左侧已是完整案号 → 这是前一个案号的尾字，停止
        # 延展。不挡机关名中的「号」（左侧无年份锚点，判据不命中）。
        # r626：跨行案号 folded 里含 \n（FoldedText 硬边界），判据窗口
        # 先归一化再去匹配，与主路径同口径。
        if ch == "号" and _RE_PREV_CASE_TAIL.search(
                strip_separators(folded[max(0, ls - 20):ls])):
            break
        # r020 审计 P1（F017/F019/F020/F041 同型）：「本院(2025)X民初X号」
        # 的「院」被左延展吞入案号脱敏区，键=「院(2025)…」与标题处裸案号
        # 「(2025)…」不同键 → 同一案号两套假案号。自称「本院」不是机关名，
        # 「院」前遇「本」即停；「人民法院(2025)…」的「院」同理停（法院名
        # 属机构实体由 ORG 路完整收治，不进案号区——否则 ORG 被 CASE_NO
        # 截成「XX区人」残串）。
        # r468 审计 P1：「察」并入——「烟台市人民检察院烟检刑诉〔2025〕…」
        # 的院停只认本/法，左延展吞掉「民检察院」，ORG 被截成「烟台市人」
        # 残串（正是本守卫要防的形态）；检察院与法院同由 ORG 路收治。
        if ch == "院" and ls >= 2 and folded[ls - 2] in ("本", "法", "察"):
            break
        if ch in _PAREN_CLOSE:
            op = _match_open_paren(folded, ls - 1)
            if op < 0:
                break
            inner = folded[op:ls]
            if len(inner) > 12 or PLACEHOLDER in inner:
                break
            if any(c in inner for c in "。！？；，、："):
                break
            # J965（J-0348）：括注内是人名（文书标题括注「（古志鹏）」）
            # 时停止跨越——人名括注是标题成分不是机关代字，跨过去会把
            # 整个标题行卷进案号脱敏区（rebuild 只伪名化机关前缀与序号，
            # 括注内人名明文保留）。「（肥料）」类机关代字括注不受影响。
            if is_plausible_person_name(inner[1:-1]):
                break
            run += ls - op
            ls = op
            continue
        if ch in _PAREN_OPEN:
            break
        if not _is_cjk_char(ch):
            break
        # r007：案号类型字（罚告听决处执监…）不当前导动词——「丹振市监
        # 处罚〔2026〕34号」的「处」命中停用表会把延展截在「罚」，机关
        # 代字「丹振市监」漏在门外，假名只换「罚」产出「处滨」缝补串。
        if ch in _LEAD_VERB_SET and ch not in CASE_PROC_CHARS:
            break
        ls -= 1
        run += 1
    return ls


def _case_trim_head_bracket(folded: str, s: int) -> int:
    """J965（J-0348）：案号 group(1) 头部括注是人名注记时剥出脱敏区。

    RE_CASE_NO 的可选前置机关名槽 [（(]…[）)] 会把文书标题的人名括注
    （「决定书（古志鹏）〔2023〕39号」）当机关名吃进 group(1)，左延展
    再把整行标题卷入脱敏区，rebuild 只伪名化机关前缀与序号、括注内
    人名明文保留。头部括注内容是人名时，脱敏区从括注之后（年份括号）
    起算；「（肥料）」类机关代字括注不受影响，原样保留。
    """
    if s < len(folded) and folded[s] in _PAREN_OPEN:
        depth = 0
        for i in range(s, min(len(folded), s + 14)):
            c = folded[i]
            if c in _PAREN_OPEN:
                depth += 1
            elif c in _PAREN_CLOSE:
                depth -= 1
                if depth == 0:
                    core = folded[s + 1:i]
                    if core and is_plausible_person_name(core):
                        return i + 1
                    break
    return s

RE_DATE = re.compile(
    r"(?:19|20)\d{2}\s*[年\-/\.]\s*\d{1,2}\s*[月\-/\.]\s*\d{1,2}\s*日?"
)
# r150：英文日期格式——Month DD, YYYY / DD Month YYYY / YYYY-MM-DD
_RE_MONTH_NAMES = (
    r"(?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)"
)
RE_DATE_EN = re.compile(
    # Month DD, YYYY  /  DD Month YYYY
    r"(?:" + _RE_MONTH_NAMES + r"\s+\d{1,2},?\s*(?:19|20)\d{2}"
    r"|\d{1,2}\s+" + _RE_MONTH_NAMES + r"\s+(?:19|20)\d{2})"
    # YYYY-MM-DD
    r"|(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}"
)

# r006：时间段「A至B」——笔录时间段『1990年5月23日10时20分至8月19日11时30分』
# 后半（至8月19日…）无年份，RE_DATE 不认、整段只脱前半（r005 审计 P2）。
# 整体识别 A 至 B；后半的月/日/时/分与 A 共享语境。
RE_DATE_RANGE = re.compile(
    r"(?:19|20)\d{2}\s*[年\-/\.]\s*\d{1,2}\s*[月\-/\.]\s*\d{1,2}\s*日?"
    r"(?:\s*\d{1,2}[时点]\s*\d{1,2}分?)?"
    r"\s*至\s*"
    r"\d{1,2}\s*月\s*\d{1,2}\s*日?"
    r"(?:\s*\d{1,2}[时点]\s*\d{1,2}分?)?"
)

# r006：8 位紧凑日期（20250630）——字段表『处罚日期：20250630』会被
# AMOUNT 通道当 8 位数字吃掉变成假金额（r005 审计 P2）。可解析为合法
# yyyymmdd 的 8 位串按 DATE 处理；AMOUNT 侧同步排除（见 AMOUNT 扫描段）。
RE_DATE_COMPACT = re.compile(r"(?<!\d)((?:19|20)\d{2}[01]\d[0-3]\d)(?!\d)")


def _is_valid_compact_date(digits: str) -> bool:
    if len(digits) != 8 or not digits.isdigit():
        return False
    y, m, d = int(digits[:4]), int(digits[4:6]), int(digits[6:])
    return 1900 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31


# r006：数量表达式保护——进销存语义『蚊香1件x120=120』里的数字被
# AMOUNT 通道替换会破坏数量关系（r005 审计 P2）。表达式内的全部数字
# 区间对 AMOUNT 跳过。
_QTY_EXPR_RE = re.compile(
    r"\d+\s*[件盒瓶斤箱袋头只亩株包桶台支辆间套张片份名次]"
    r"\s*[xX×*]\s*\d+\s*=\s*\d+"
)

# r006：公共服务热线保护表——12345 政务热线/12315 市场监管/110 报警等
# 是公共服务号码，零隐私价值；全开口径下被 AMOUNT 通道当裸数字吃掉
# 且每处假值不同（r005 审计 P2）。带货币标记（元/万/¥）的金额照常
# 替换（「罚款110元」不受保护表影响）。
_HOTLINE_RE = re.compile(
    r"(?<!\d)(?:110|114|119|120|122|12315|12333|12345|12348|12369|12379|"
    r"96119)(?!\d)"
)

# 出生年月（无日）：仅出生语境下识别（原先是 match_rules 内每次调用重新
# compile，现提到模块级编译一次——match_rules 是每段都跑的热路径）。
RE_DATE_YM = re.compile(r"(?:19|20)\d{2}\s*年\s*\d{1,2}\s*月(?!\s*\d{1,2}\s*日)")

RE_AMOUNT = re.compile(
    # r117：金额两种写法都要整段匹配、不被拆成两个实体：
    #   ① 千分位：\d{1,3}(?:,\d{3})*   如 12,345.67
    #   ② 连写：\d{4,}                 如 12345.67（旧版只匹配前 3 位，
    #      把「12345.67 元」拆成「123」+「45.67 元」两个实体，中段漏脱）
    # 分支顺序：长匹配（千分位/连写）必须在前，否则 \d{1,3} 会先吃掉前 3 位。
    # 边界保护（r117 自查回归）：前导不能是「数字.」（如 损坏日期 9758.89.89、
    # 版本号 1.2.3 的第二段），且整段后不能紧跟「.数字」——点分隔多段数字
    # 不是金额（它是损坏日期/IP/版本号形态，归 IP_ADDR/DATE 路径处理）。
    # 千分位分支不受影响（逗号分隔者本身就是金额写法）。
    r"(?:[¥￥]\s*)?(?<![\d.])(?:\d{1,3}(?:,\d{3})+|\d{4,}|\d{1,3})"
    # r017 审计 F004：小数位 1~6——政府采购合同「0.003000万元」6 位小数
    # （万元计价保精度）整段漏检；前导/后随数字边界不变，版本号/损坏
    # 日期（1.2.3 / 9758.89.89）仍被 ?![\d.] 排除。
    # r840（J-0288）：尾随点金额形态「2000.元」——数字后点直接接元
    # （源文异常书写，J827 batch-06 实证真漏脱）。点后无数字但前瞻是
    # 货币单位时吞点入 span；「2000.」句尾点（后随非元）仍不召，
    # 版本号 1.2.3 / 损坏日期 9758.89.89 的点后数字边界不变。
    r"(?:\.\d{1,6}|\.(?=\s*(?:元|万元|亿元|圆|块)))?(?![\d.])\s*(?:元|万元|亿元|圆|块)?"
)
# r150：国际货币符号 + 货币代码——不硬编码中文单位
# 有货币符号($€£₹)或有货币代码(USD等)才匹配，防裸数字误报
RE_AMOUNT_INTL = re.compile(
    r"(?:[\$€£₹]\s*)?(?<![\d.])(?:\d{1,3}(?:,\d{3})+|\d{4,}|\d{1,3})"
    r"(?:\.\d{1,6})?(?![\d.])\s*"
    r"(?:USD|EUR|GBP|JPY|CNY|RMB|HKD|AUD|CAD|CHF|SGD|KRW|INR)?"
)

# r435（r009 审计 P1）：中文大写金额——「叁佰壹拾捌元整」完全漏检，与同句
# 已替换的阿拉伯数字金额（￥318.00）矛盾时可反推真实金额（武汉公示 csv
# 6 处实测）。必须含大写数字（零壹贰…玖）——纯「拾/佰/万元」是单位词
# （「百万元」的「万元」）不算金额本体；结构字（拾佰仟万亿元角分整）保留。
RE_AMOUNT_CN = re.compile(
    r"(?:人民币)?[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{2,14}[元圆]"
    r"(?:整|[零壹贰叁肆伍陆柒捌玖角分]{1,4})?"
)
_CN_NUMERAL_RE = re.compile(r"[零壹贰叁肆伍陆柒捌玖]")

# r432：证券代码（联动脱敏口径，扫描在 engine._add_security_code_spans——
# 联动信号是「本卷映射表已有 ORG 键」，属文档/批次级而非单文本级，
# 故不走 match_rules 的 enabled 开关，由 engine 侧按映射表状态激活）。
# 带交易所后缀形态：600000.SH / 000523.SZ / SZ300584 / sh600000 / BJ:833171。
# 间隔用 [\x00\s]——folded 文本中空白是 \x00 哨兵（SEP）。
RE_SECURITY_CODE_SUFFIXED = re.compile(
    r"(?<![0-9A-Za-z])"
    r"(?:(?:SH|SZ|SS|BJ)[\x00\s]*[:#]?[\x00\s]*(\d{6})"
    r"|(\d{6})[\x00\s]*\.[\x00\s]*(?:SH|SZ|SS|BJ))"
    r"(?![0-9A-Za-z])",
    re.IGNORECASE,
)
# 可转债/交割凭证：11/12 段 6 位（沪转债 11xxxx、深转债 12xxxx），
# 需债券语境词在近邻（防误伤普通 6 位编号）。
# 边界：前后不能是数字或小数点——「10.000000万」注册资本的小数部分
# 不是证券码（r432 实测误伤案例）；「第000001号」类文书编号排除。
RE_SECURITY_CODE_BOND = re.compile(r"(?<![\d.第])1[12]\d{4}(?![\d.号])")
_BOND_CONTEXT_WORDS = ("转债", "债券", "可转", "换债", "赎回", "交割")
# A 股段位裸码：60 沪主板 / 00 深主板 / 30 创业板 / 68 科创板 /
# 43·83·87 北交所。仅联动/显式模式下使用（普通文书 6 位编号不误伤）。
RE_SECURITY_CODE_BARE = re.compile(r"(?<![\d.第])(?:60|00|30|68|43|83|87)\d{4}(?![\d.号])")
# 证券段位集合（含可转债 11/12）——AMOUNT 通道排除无货币标记的段位
# 裸码用（r432：否则联动模式下代码先被 AMOUNT 吃掉，SECURITY_CODE
# 因重叠被跳过；带元/万/¥ 者照常按金额）。
_SECURITY_SEGMENTS = frozenset({"60", "00", "30", "68", "43", "83", "87", "11", "12"})

# 机构：后缀优先长匹配
# r470 审计 P1：中心类后缀枚举不完——r021 只枚举双字前缀中心（管理中心/
# 商贸中心…），实测「物流中心/食品中心/化工中心/服装中心/贸易中心/
# 能源中心/建材中心/农药中心/机械制造中心」等行业词+中心整段漏识
# （RE_ORG 无后缀锚不匹配）。通用分支 [一-龥]{2}中心 若直接并入
# _ORG_SUFFIX_RE 会破坏 r435 门牌噪声 salvage 的 lazy 前提——
# 「购物艺术中心L6层L602-L604号的武汉星熠辉娱乐有限公司」lazy 左端
# 会先短命中「购物艺术中心」（艺术+中心），不再卷到公司后缀，
# 地标名被独立假名化（r009 实测回归）。故独立成 RE_ORG_CENTER 第二
# 正则：ORG 路先跑枚举主循环，中心循环只采纳与既有 ORG/ADDRESS 命中
# 不重叠的缝隙（地标场景主循环已卷到公司，中心短命中重叠被弃）。
# prose FP（「消息由信息中心」类）由 r469 key-hygiene + r470 salvage 兜底。
_ORG_SUFFIX_RE = "|".join(re.escape(s) for s in sorted(ORG_SUFFIXES, key=len, reverse=True))
RE_ORG = re.compile(r"[一-龥A-Za-z0-9（）()·\-]{2,24}?(?:" + _ORG_SUFFIX_RE + r")")
RE_ORG_CENTER = re.compile(r"[一-龥A-Za-z0-9（）()·\-]{2,24}?(?:[一-龥]{2}中心)")
# J848（J-0289）：股份类机构全称——「中国银行股份有限公司福州市分行」。
# RE_ORG lazy 左端在「银行」锚最短完成切出「中国银行」，中段「股份有限
# 公司」整串==后缀被 r008 丢弃，尾段「福州市分行」独立成键——全称被切
# 3 段，中段 6 字系统性漏召（J827 T1/T3 双证）。全称形态（字号+股份有限
# 公司+分支锚）独立成则，rules.py 第二循环补召；与既有短命中重叠由仲裁
# 层 r412 同类型包含长者胜出自动收敛。分支锚不含裸「公司」（叙述
# 「股份有限公司是好公司」类不误连）；不带分支的「XX银行股份有限公司」
# 形态有歧义（可能接「发布公告」类谓语），留待噪声轮实证再收。
RE_ORG_LTD_FULL = re.compile(
    r"[一-龥]{2,12}股份有限公司[一-龥]{2,10}?(?:分行|支行|分公司|支公司|营业部|分中心)"
)
# J955：英文机构名——RE_ORG 后缀锚只有中文表（ORG_SUFFIXES），英文尾缀
# （Inc/Ltd/GmbH/Co.）与描述词（Bank/Hospital/Group）完全不接（blind3
# 泄漏 55 条 ORG 中英文类 33 条实证：Baltic Harbor Trading Ltd/Nordvik
# GmbH/Yuxin Trading Co. 全部零检出）。Veil _ORG_EN 同款表（尾缀+描述词）。
# 守卫：首词 Title+非 stop（The Group 类虚词头）；尾缀强锚本身过滤大部分
# 普通词组合。
_ORG_EN_SUFFIX_RE = (
    r"(?:Inc|Ltd|LLC|LLP|L\.P\.|LP|Corp|Corporation|PLC|plc|GmbH|AG|AB|SE|NV|BV"
    r"|S\.A\.|Pty Ltd|Co|Company|Bank|Holdings|Securities|Logistics|Hospital"
    r"|Clinic|Fund|Pharma|Biotech|Diagnostics|Healthcare|Labs|Laboratories"
    r"|Industries|Trading)"
)
# r955 收紧记录：初版含 University/College/Foundation（抓公开大学——公开
# 机构设计内不脱，误伤）与 Capital/Group/Trust/Management/Technologies/
# Systems/Solutions/Media/Studios/Energy/Consulting/Advisory/Associates/
# Ventures/Labs 前的泛词组（the Group/Project Capital 类普通词组合误伤），
# blind3 实测 +13 误伤后裁剪——只留强机构信号尾缀。
_ORG_EN_STOP = frozenset({
    "The", "A", "An", "And", "But", "Or", "If", "In", "On", "At", "To",
    "Of", "For", "With", "From", "By", "As", "Is", "Was", "Are", "Be",
    "This", "That", "These", "Those", "It", "Its", "He", "She", "They",
    "We", "I", "You", "My", "Our", "Your", "Their", "His", "Her",
    "All", "Any", "Some", "No", "Not", "Now", "Then", "There", "Here",
})
RE_ORG_EN = re.compile(
    r"(?<![A-Za-z.&])"
    # r956 审计（ReDoS 探针实锤 742.8ms，O(n^2)~O(n^3)）：词内字符类
    # possessive 化（++）——字符类不含空格/逗号，贪婪吃满后回溯产生的
    # 子串候选必失败于后续 [ ]+/逗号需求，possessive 语义等价且消除
    # O(n^2) 回溯（J950 ReDoS 审计同款方法论）。
    r"(?P<name>[A-Z][A-Za-z&'\-]++(?:[ ]+[A-Z][A-Za-z&'\-]++){0,3})"
    r"(?:,)?[ ]+"
    r"(?P<suffix>" + _ORG_EN_SUFFIX_RE + r")\.?"
    r"(?![A-Za-z])"
)
# J955：简称括注——「（下称恒泰）」「以下简称XX」法律文书全称后括注简称，
# 全称已脱而简称裸奔（blind3 实证：浙江恒泰精密科技股份有限公司（下称恒泰）
# 简称泄漏）。简称按 ORG 高分登记。
RE_ORG_ABBR = re.compile(r"[（(](?:以下简称|下称|简称)([一-龥A-Za-z0-9]{2,6})[)）]")
# J955：表格转文字键值——「公司 华腾，」「就诊医院 市三院。」表格列键+
# 空格+裸值（无后缀锚的机构简称，RE_ORG 不接）。值限 2-6 字+后界标点。
RE_ORG_KV = re.compile(
    r"(?:公司|单位|机构|医院|学校|律所|事务所)[：:\s\x00]"
    r"([一-龥A-Za-z0-9]{2,6})(?=[，,。；：\s\x00]|$)"
)
# r470：机构后缀匹配（含「XX中心」通用分支）——hygiene 剥后缀与
# salvage 尾段验证共用，与 _ORG_SUFFIX_RE（纯枚举，RE_ORG 用）并行；
# 「物流中心」类新形态不在枚举表但必须可剥。
_ORG_SUFFIX_TAIL_RE = re.compile(
    "(?:" + _ORG_SUFFIX_RE + r"|[一-龥]{2}中心)$")

# r435（r009 审计 P2）：机构命中里的门牌/楼层噪声——lazy 前缀含字母数字
# （[一-龥A-Za-z0-9…]{2,24}），会从地标中段（「购物艺术中心」的「术」）
# 一直卷到公司后缀（「术中心L6层L602-L604号的XX公司」）。机构名不含
# 楼层/室号/字母数字连号，命中即拒（规则层与 NER 层共用）。
_ORG_ROOM_NOISE_RE = re.compile(
    r"[A-Za-z]\d+|-\d+号|\d+(?:层|号楼|栋|幢|单元|室)"
)

# r020 审计 P1：NER 实体边界吞字——机构/地址候选以「执行人/申请执行人/
# 民事判决确定的」等**非实体前缀**开头（NER 把角色词/连接词卷进实体）：
#   「执行人湖北浅渊新材料有限公司」「申请执行人浙江洪昌企业管理有限公司」
#   「民事判决确定的龙岩食安达农业发展有限公司」
#   「执行人程云名下位于合肥市瑶海区…」（ADDRESS 吞人名+动词）
# 这些错误键进映射表后，r015 子串召回把「执行人」等片段单独替换成假名
# 切片，产物出现「被青港海」类破坏。真机构名/地址不以这些词开头或包含
# 「名下位于」动词链，命中即整段拒绝（规则层 lazy 匹配另行 salvage 出
# 干净实体——与 r435 门牌噪声同策略）。
_ENTITY_PREFIX_NOISE_RE = re.compile(
    r"(?:^(?:民事)?判决确定的"
    r"|^(?:被?申请)?执行人"
    r"|名下(?:所有)?位于"
    r"|名下所有的"
    # r457 审计轮：ORG 归并审计发现的动词链前缀（错误键作归并源，
    # 把切片假名传染给真名键）——
    #   「鲍长林称在悠果园农业科技有限公司」（人名+称在+公司）
    #   「司销售给青岛富硕农业科技有限公司」（公司销售给+公司）
    #   「标注了进口商中国农业生产资料集团公司」（标注了进口商+公司）
    #   「已经于2020年12月2日将罚款上缴至恒丰银行」（句子级：日期+上缴至）
    # 机构名不含「称在/销售给/了进口商/上缴至」与日期。
    r"|称在"
    r"|销售给"
    r"|了进口商"
    r"|上缴至"
    r"|20\d{2}年"
    # r022 审计 P2（2024005 农药案）：NER 把「现场发现当事人经营的
    # 青岛XX生物科技有限公司」整段吞成 ORG（谓语链+机构），产物
    # 「燕场州星海江中经营汉江燕州星海…」主语动作全丢。机构名不含
    # 「现场发现/发现当事人/当事人经营的」等叙述谓语，命中即整段拒绝，
    # 规则层 lazy 匹配另行 salvage 出干净机构名。
    r"|现场发现"
    r"|发现当事人"
    r"|当事人经营的"
    # J761（2026-12-09 J761 轮残留实证）：司法文书句式把「本院在执行
    # 申请执行人临泉通海置业有限公司」整段吞成 NER ORG（0.82 胜词典
    # ORG 0.74），超长键致 r015 字号 chunk 提取失败（>10 字上限），
    # 裸字号「临泉」无任何层补召而残留。机构名不含「在执行…执行人」
    # 司法句式链，无锚命中即拒（词典 ORG 随后正常胜出）。
    r"|在执行(?:被?申请)?执行人"
    # r947（blind3 误伤治理）：NER 机构候选左边界吞叙述动词/量词——
    # 「并按人民银行」「前向人民银行」「外汇备案材料要交国家外汇管理局
    # 当地分局」「缺少费用明细清单和银行」「没走公司」「边套公司」
    # 「家关联公司」「序号2银行」「分11笔把公司」「诉讼费退款退到客户
    # 银行」「就诊医院」。机构名不含这些动词/量词/序号词素，命中即拒。
    r"|并按|前向|要交|缺少|没走|边套|家关联|退到|就诊"
    r"|序号\d|\d+笔把|外的"
    r")"
)

# r468 审计 P1（r020 守卫的补救）：_ENTITY_PREFIX_NOISE_RE 的锚定备选
# （^执行人 等）只认候选**起点**，中段出现的「被执行人」不受它管；
# salvage 切点必须用**无锚**硬噪声表枚举，否则会把「被执行人」切成
# 悬尾「人…」（实测 A1：按软表切点 salvage 出「人合肥众投…」脏键）。
# 全部为非实体词素，真机构名/地址不含这些子串。
_ORG_NOISE_HARD_RE = re.compile(
    r"判决确定的|执行人|名下(?:所有)?位于|名下所有的"
    r"|称在|销售给|了进口商|上缴至|20\d{2}年"
    # r470 合并后修复：日期必须整段 swallow——只切到「2025年」会把
    # 后面的「10月22日」留在尾段，_trim_leading_org 剥完后 ORG 主循环
    # 的非重叠扫描把「10月22」当机构键输出（金案卷 e2e 实测
    # 「2025年10月22日」→「2025年星海鹤鸣川日」，日期被毁）。
    # 整日期（含月日）作为单一噪声片，切点在「日」后，不留数字残渣。
    r"(?:[0-9]{1,2}月[0-9]{1,2}日)?"
)


def _org_strip_prefix_noise(name: str, min_len: int = 4) -> Optional[str]:
    """r468：r020 噪声守卫的 salvage——把含噪声命中收窄到干净实体尾段。

    背景：RE_ORG/RE_ADDRESS 的 finditer 是**非重叠**扫描，左端 lazy 匹配
    一旦消费了含噪声前缀的整段（「被执行人刘震与被执行人合肥众投新
    材料有限公司」），守卫整段拒绝后内部干净机构名**永不重匹配**——
    r020 注释声称的「lazy 匹配另行命中」不成立（实测恒丰银行/悠果园
    公司明文泄漏）。本函数从左找第一个无硬噪声的切点：切点只取噪声
    匹配**终点**（含 0），保证不把噪声词切成悬尾；尾段仍含噪声或不足
    min_len 返回 None（调用方整段拒绝，与 r435 门牌噪声同策略）。
    """
    cuts = [0] + [m.end() for m in _ORG_NOISE_HARD_RE.finditer(name)]
    for p in sorted(set(cuts)):
        cand = name[p:]
        if len(cand) < min_len:
            break
        if _ORG_NOISE_HARD_RE.search(cand):
            continue
        return cand
    return None


def _org_strip_room_noise(name: str) -> Optional[str]:
    """r435：机构命中含门牌/楼层噪声时切到最后噪声片之后（仅收窄）。

    lazy 左端匹配把「购物艺术中心L6层L602-L604号的武汉星熠辉娱乐有限公司」
    整段卷成一条（左端在 购、后缀在 有限公司）；切到最后一个噪声片
    （L602-L604 号段）之后、剥掉边界「号的栋层室单元」得到干净机构名。
    切完仍含噪声或不足 4 字返回 None（调用方整段拒绝）。
    """
    last = None
    for rm in _ORG_ROOM_NOISE_RE.finditer(name):
        last = rm
    if last is None:
        return None
    cand = name[last.end():].lstrip("号的栋层室单元")
    if len(cand) >= 4 and not _ORG_ROOM_NOISE_RE.search(cand):
        return cand
    return None

# 地址：至少含一级行政区划 / 道路门牌，且以地址后缀结尾
RE_ADDRESS = re.compile(
    # 分支A：前缀滑行 + 一级行政区划（省/市/区/县/镇/村…）+ 地址后缀（既有行为）
    r"(?:"
    r"[一-龥A-Za-z0-9]{2,20}?"
    r"[一-龥]{2,10}(?:省|自治区|市|区|县|旗|镇|乡|街道|村|社区|屯|寨|组|队)"
    r"[一-龥A-Za-z0-9]{0,30}"
    # 终止部分二选一（r89）：
    #   ① 新增（**必须在前**）：村/庄 + **后置**方位（…二村村南、…庄北、…村里…）
    #      —— 实测漏脱点：旧规则以「村」收尾，其后的方位字落在匹配之外，
    #      脱敏稿里残留「南」等字（泽丰/康荀共 27 处）。
    #      为什么必须放前面：中段 `[一-龥A-Za-z0-9]{0,30}` 是贪婪的，会先把
    #      「村」吃进中段；若 alternation 的「村」分支在前，它会先匹配成功、
    #      整体匹配随即结束，「村南」分支永远轮不到 —— 故把长分支前置，
    #      由回溯把「村南」让给终止组。
    #   ② 既有：地址后缀 + 可选前置方位修饰（村东/号北/旁边…）
    r"(?:"
    r"(?:" + ADDR_VILLAGE_ORIENT_RE + r")"
    r"|"
    r"(?:" + ADDR_SUFFIX_RE + r")(?:[东西南北]侧?|旁|对面|附近|路口)?"
    r")"
    r")"
    # 分支B：道路门牌型（「钟楼北路1号」等无行政区划前缀的孤立地址）
    #  ├ 前缀（标签滑行）：仅 CJK/冒号/空白——绝不含字母数字，否则会
    #    把前置证号实体（鲁F12345警 / 统一社会信用代码…）的尾巴卷进来，
    #    生成重叠区间被仲裁挤掉，反而漏检。
    #  ├ 道路通名：路/道/街/巷/弄/大道/胡同
    #  └ 门牌尾（一式多节）：\d+号/号楼/栋/单元/室…——必须以数字起头，
    #    故「走在幸福路上」「前方道路受阻」等无门牌叙述不会误报；
    #    且尾巴不能跨越「在/与/及」等非数字字，避免把相邻地址连成一坨。
    r"|(?:"
    r"[一-龥：:\x00]{0,20}?"
    r"[一-龥]{1,10}(?:路|道|街|巷|弄|大道|胡同)"
    r"(?:\d{1,4}(?:号楼|号|栋|幢|单元|室|层|户|院|楼))+"
    r"(?:[东西南北]侧?|旁|对面|附近|路口)?"
    r")"
)

# 分支A 的独立形态（无门牌、纯行政区划型）。
# 性能门控用：分支B 的门牌尾必含 \d，故段落完全无数字字符时分支B 必然失配，
# 但其前缀 [一-龥：:\x00]{0,20}? 仍会从每个位置做 20 字回溯——实测在 88 字
# 无数字段落上 RE_ADDRESS 占 match_rules 总耗时 58%。无数字段改用本正则
# （只跑分支A），行为与整体正则在该段完全等价（B 失配的贡献为零），
# 有数字段仍用整体 RE_ADDRESS。
RE_ADDRESS_A = re.compile(
    r"(?:"
    r"[一-龥A-Za-z0-9]{2,20}?"
    r"[一-龥]{2,10}(?:省|自治区|市|区|县|旗|镇|乡|街道|村|社区|屯|寨|组|队)"
    r"[一-龥A-Za-z0-9]{0,30}"
    r"(?:" + ADDR_SUFFIX_RE + r")"
    r"(?:[东西南北]侧?|旁|对面|附近|路口)?"
    r")"
)



__all__ = [
    "RE_ID_CARD",
    "RE_ID_CARD_15",
    "_ID15_CTX",
    "is_valid_id_card_15",
    "RE_PHONE_MOBILE",
    "RE_PHONE_INTL",
    "RE_PHONE_LAND",
    "RE_PHONE_400",
    "RE_PHONE_INTL_GENERIC",
    "_GS_LOOSE",
    "RE_PHONE_MOBILE_LOOSE",
    "RE_USCC",
    "_GATE_DIGIT",
    "_GATE_ALNUM",
    "_GATE_CN_RUN",
    "RE_BANK_CARD",
    "RE_BANK_CARD_SP",
    "RE_IBAN",
    "RE_ACCT_LABELED",
    "RE_IM_HANDLE",
    "RE_IM_HANDLE_AFTER",
    "RE_AT_HANDLE",
    "AT_HANDLE_TLD_SUFFIXES",
    "RE_DB_URL",
    "RE_SECRET_TOKEN",
    "RE_SECRET_TOKEN_LABELED",
    "RE_SECRET_PW",
    "RE_SECRET_PW_GAP",
    "RE_SECRET_SMS",
    "RE_SECRET_REDIS",
    "RE_SECRET_KV",
    "RE_ACCT_USERPARAM",
    "RE_ACCT_LOGIN_IS",
    "RE_ACCT_FIND",
    "RE_ACCT_USER_QUOTED",
    "RE_OFFICER_ID_CTX",
    "RE_OFFICER_ID_BARE",
    "RE_EMAIL",
    "RE_URL",
    "RE_IP",
    "RE_PASSPORT",
    "_PASSPORT_CTX",
    "RE_DRIVER_LICENSE",
    "RE_TAX_ID",
    "RE_MEDICAL_ID",
    "RE_PROFESSIONAL_ID",
    "_DRIVER_LICENSE_CTX",
    "_TAX_ID_CTX",
    "_MEDICAL_ID_CTX",
    "_PROFESSIONAL_ID_CTX",
    "RE_MAC",
    "RE_VIN",
    "RE_IMEI",
    "RE_MILITARY_ID",
    "RE_ORG_CODE",
    "RE_BUSINESS_REG",
    "RE_HOME_PERMIT",
    "RE_CUSTOMS_NO",
    "RE_MED_INST",
    "_MAC_CTX",
    "_VIN_CTX",
    "_IMEI_CTX",
    "_MILITARY_ID_CTX",
    "_ORG_CODE_CTX",
    "_BUSINESS_REG_CTX",
    "_HOME_PERMIT_CTX",
    "_CUSTOMS_NO_CTX",
    "_MED_INST_CTX",
    "_IP_CTX",
    "_ID15_CTX_RE",
    "_PASSPORT_CTX_RE",
    "_IP_CTX_RE",
    "_DRIVER_LICENSE_CTX_RE",
    "_TAX_ID_CTX_RE",
    "_MEDICAL_ID_CTX_RE",
    "_PROFESSIONAL_ID_CTX_RE",
    "_MAC_CTX_RE",
    "_VIN_CTX_RE",
    "_IMEI_CTX_RE",
    "_MILITARY_ID_CTX_RE",
    "_ORG_CODE_CTX_RE",
    "_BUSINESS_REG_CTX_RE",
    "_HOME_PERMIT_CTX_RE",
    "_CUSTOMS_NO_CTX_RE",
    "_MED_INST_CTX_RE",
    "is_valid_ipv4",
    "RE_PLATE",
    "RE_PLATE_INTL",
    "RE_PROPERTY_CERT",
    "_PROPERTY_KEYWORDS",
    "RE_COORD_CN",
    "RE_COORD_PAIR",
    "RE_COORD_LABELED",
    "_LEAD_VERB",
    "_LEAD_VERB_SET",
    "RE_CASE_NO",
    "RE_DOC_NO",
    "RE_DOC_NO_BARE",
    "RE_SOCIAL",
    "RE_ID_NO_LABELED",
    "RE_HOST",
    "_PAREN_CLOSE",
    "_PAREN_OPEN",
    "_match_open_paren",
    "_extend_case_prefix",
    "_case_trim_head_bracket",
    "RE_DATE",
    "RE_DATE_EN",
    "RE_DATE_RANGE",
    "RE_DATE_COMPACT",
    "_is_valid_compact_date",
    "_QTY_EXPR_RE",
    "_HOTLINE_RE",
    "RE_DATE_YM",
    "RE_AMOUNT",
    "RE_AMOUNT_INTL",
    "RE_AMOUNT_CN",
    "_CN_NUMERAL_RE",
    "RE_SECURITY_CODE_SUFFIXED",
    "RE_SECURITY_CODE_BOND",
    "_BOND_CONTEXT_WORDS",
    "RE_SECURITY_CODE_BARE",
    "_SECURITY_SEGMENTS",
    "_ORG_SUFFIX_RE",
    "RE_ORG",
    "RE_ORG_CENTER",
    "RE_ORG_LTD_FULL",
    "RE_ORG_EN",
    "RE_ORG_ABBR",
    "RE_ORG_KV",
    "_ORG_EN_SUFFIX_RE",
    "_ORG_EN_STOP",
    "_ORG_SUFFIX_TAIL_RE",
    "_ORG_ROOM_NOISE_RE",
    "_ENTITY_PREFIX_NOISE_RE",
    "_ORG_NOISE_HARD_RE",
    "_org_strip_prefix_noise",
    "_org_strip_room_noise",
    "RE_ADDRESS",
    "RE_ADDRESS_A",
    "PRODUCT_CATEGORY_WORDS",
    "PRODUCT_DICT",
    "_RE_PRODUCT_QUOTED",
    "_RE_PRODUCT_DICT",
    "_RE_PRODUCT_FORMULATION",
    "PRODUCT_FORMULATION_WORDS",
    "_RE_PRODUCT_CHEM",
    "PRODUCT_CHEM_TAIL_WORDS",
    "_RE_REG_NO",
    "_RE_RECORD_NO",
    "_RE_LICENSE_NO",
    "_RE_DRUG_APPROVAL_NO",
]
