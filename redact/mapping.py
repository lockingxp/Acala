"""
「原文 <-> 假名」映射表 —— 跨文件一致性与可还原性的基础。

设计：
  * 一次批处理共用一个 MappingStore，因此同一案件文件夹内所有文件天然一致；
    不同案件各跑一次 -> 各自独立，不会串号。
  * key 是 (实体类型, 归一化原文)。归一化会吃掉空格、全角转半角、统一大写，
    所以 "张  伟" 和 "张伟" 会映射到同一个假名。
  * 落盘 AES-256-GCM 加密（scrypt 派生密钥）；没有 cryptography 或未设密码时
    退化为明文并明确警告，绝不静默。
  * 支持 --mapping 载入历史映射，实现「沿用历史编号」。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Tuple

from .atomic import atomic_write
from .dictionary import ORG_SUFFIXES
from .rules import build_loose_pattern
from .textnorm import normalize_for_key, rebuild_with_blank_pattern

MAGIC = "REDACT-MAP-1"
SALT = b"redaction-tool-mapping-v1"
# r486：机构后缀精确集合（前缀/子串简称归并的守卫用）
_ORG_SUFFIX_SET = frozenset(ORG_SUFFIXES)

# r410：人名族类型——同一原文在这些类型间共享假名（同人同卷同假名）。
# OFFICER_NAME（执法人员）与 PERSON（当事人）是同一自然人的两种识别口径，
# 语义上必然指向同一人，假名必须一致。
_SAME_PSEUDO_TYPES = frozenset({"PERSON", "OFFICER_NAME", "JUDICIAL_NAME"})

# r456：ORG 尾部简称归并的最短简称长度。简称须 ≥2 字才考虑归并——
# 1 字串（如「店」「厂」）是通用后缀字，归并必然误伤。
_ORG_ALIAS_MIN_LEN = 2

# r339：映射表密码强度规则。映射表是可重识别的核心敏感资产，落盘 AES 加密
# 的密钥由密码 scrypt 派生，弱密码可离线爆破。规则刻意克制：
#   - 至少 8 位（短密码扛不住离线爆破）；
#   - 必须同时含字母与数字（挡住纯数字生日/手机号、纯字母单词）；
#   - 不强制大写、不强制特殊符号：中文用户全小写很常见，特殊符号受输入法/
#     键盘布局影响大，徒增「密码设了却解不开」的风险（还原凭据只有这一份）。
MIN_PASSWORD_LEN = 8


def validate_password(password: str) -> Optional[str]:
    """校验映射表密码强度，返回错误说明；None 表示合格（r339）。

    空密码由调用方 r335 的「落盘必须设密码」规则处理，本函数只管强度。
    纯函数、零依赖，GUI/CLI/webgui/复核台共用，避免各端口径漂移。

    Args:
        password: 待校验密码原文。

    Returns:
        None 合格；否则返回人可读的中文错误原因。
    """
    pwd = password or ""
    if len(pwd) < MIN_PASSWORD_LEN:
        return "密码至少 %d 位（当前 %d 位）" % (MIN_PASSWORD_LEN, len(pwd))
    has_alpha = any(ch.isalpha() for ch in pwd)
    has_digit = any(ch.isdigit() for ch in pwd)
    if not (has_alpha and has_digit):
        return "密码须同时包含字母和数字"
    return None


def _stable_seq(entity_type: str, plain: str, session_salt: str = "") -> int:
    """r198→r201：把假名派生用的 seq 从「进程本地发现顺序计数器」改为「按实体确定性派生」。

    原 seq = len(self.order)+1 是进程本地的实体发现顺序计数器：同一实体在
    不同子进程 / 分片 / 批处理顺序下被不同时间登记 → 拿到的 seq 不同 → 生成的
    假名不同。后果：① 大批量跨分片时同一真实人会脱成两个不同假名（批内匿名化
    一致性被破坏）；② 同批重跑顺序不同结果不可复现；③ 违反 r174「分片不改
    脱敏结果」的字节级承诺。

    r198 初版用 sha256 头 4 字节模 (2^31-2)（≈2^31 输出空间）。r200 搜索轮实证
    发现：该空间在单案件文件夹累积 ≥5.5 万同类型不同实体时约 50% 概率出现 ≥1 次
    碰撞；而分片文件模式下每个子进程各自独立 MappingStore+生成器，seq 撞车的
    `self._used` 重试兜底不跨进程 → 两个不同真实实体若在不同子进程拿到同一 seq，
    会脱成同一个假名（错误合并），破坏脱敏后文档事实保真度。

    r201 把派生扩为 sha256 头 **8 字节** 模 (**2^63-1)（≈2^63 输出空间）：200k+
    同类型不同实体实测 0 碰撞，对现实单文件夹批量绰绰有余；纯算术派生、无随机源，
    不破坏 r198 的跨进程确定性（同一实体仍必得同一 seq → 同一假名）。落盘只存
    (实体, 假名) 不存 seq，重载历史映射不受影响。
    """
    material = f"{entity_type}\x00{plain}" + ("\x00" + session_salt if session_salt else "")
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return (int.from_bytes(digest[:8], "big") % (2 ** 63 - 1)) + 1


@lru_cache(maxsize=4096)
def _loose_pattern_cached(value: str) -> "re.Pattern[str]":
    """``build_loose_pattern`` 的纯函数缓存（r153 速度轮）。

    ``build_loose_pattern`` 是确定性纯函数（逐字 ``re.escape`` 再拼接），
    同一假名串编译出的模式恒相同，故按值缓存安全。还原路径（尤其
    ``_restore_docx`` 按文本块逐块调用 ``restore_text``）此前每块都把
    全部映射条目重编译一遍；缓存后仅首次编译。缓存的对象仅用于匹配
    （``.sub``），无任何可变状态，线程安全。
    """
    return build_loose_pattern(value)

# r94：密钥派生算法必须显式、可追溯。旧版 _derive_key 在 scrypt 抛异常时
# 静默切到 PBKDF2，两个算法派生出的密钥完全不同 —— 加密方降级、解密方
# 未降级（或反之）时映射表永久解不开，报错还会被误判成「密码错误」。
KDF_SCRYPT = "scrypt"
KDF_PBKDF2_LEGACY = "pbkdf2-legacy"


def restore_text(text: str, mapping: "MappingStore") -> str:
    """
    把脱敏稿还原回原文。

    难点：脱敏时替换串是按「原文空白模式」重建过的
    （"张  伟" -> "李  洋"，两个空格被保留），所以直接用假名去匹配会失配。
    这里同样用「允许字符间有空白」的宽松模式去匹配，
    再按匹配到的实际文本重建原文 —— 于是 "李  洋" 会还原成 "张  伟"。

    r473：占位符模式「人名1」vs「张伟」不等长，等长重建会把「人名1」
    截成「李四在」类的残串——因此按 **value 与 key 是否等长** 分流：
    假名模式（value 与 key 等长）一律按空白模式重建（got 可能携带
    原文空白「李  洋」，重建还原「张  伟」——r473 曾误用 got 与 key
    比长度，把带空白的合法假名命中也吞成 key，丢失原文空白，r483
    审计 P1 实证修正）；占位符模式（不等长）直接用 key 整体替换。
    """
    pairs = mapping.sorted_pairs()  # r416：缓存排序（写路径失效）
    for (_etype, key), value in pairs:
        if not value:
            continue
        pattern = _loose_pattern_cached(value)
        equal_len = len(value) == len(key)

        def _sub(m: "re.Match", _key: str = key,
                 _equal: bool = equal_len) -> str:
            got = m.group(0)
            if _equal:
                return rebuild_with_blank_pattern(got, _key)
            return _key

        text = pattern.sub(_sub, text)
    return text


def restore_ai_text(text: str, mapping: "MappingStore",
                    budget_chars: int = 2_000_000) -> "tuple[str, int]":
    """AI 回稿回填（r336）：把 AI 返回文本里的假名换回原文（纯本地、零联网）。

    与文件还原 `restore_text` 的区别：这是**用户在文本框里粘贴 AI 回稿**，
    不是处理文件；因此只返回字符串，不写盘，映射表由调用方载入并传入。

    Args:
        text: 含假名的 AI 回稿文本。
        mapping: 产生该批假名的同一张 MappingStore（r334 后批次间随机，
            必须用对的映射表，否则换不回或换错）。
        budget_chars: 文本长度上限，防误粘贴整本案卷触发超大正则扫描（默认 200 万字符）。

    Returns:
        (回填后文本, 回填处数)。回填处数按每条映射的宽松匹配命中数累计，
        仅作用户提示，不保证与替换顺序完全等价（长串优先避免子串误伤）。

    Raises:
        ValueError: 文本超过 budget_chars。
    """
    if len(text) > budget_chars:
        raise ValueError("文本过长（%d 字符，上限 %d）；请分段回填或改用文件还原。"
                         % (len(text), budget_chars))
    # 与文件还原 restore_text 的差异：这里**直接用原文 key 替换**假名，
    # 不按假名的空白模式重建。理由：AI 回稿是给人看的纯文本，要的是「张三」，
    # 不是把假名里的空格/等长填充符（＊）一起带出来的「张 三」「机构001＊」。
    # 长串优先替换，避免短假名是长假名子串时先被换掉。
    result = text
    count = 0
    seen = set()
    for (_etype, key), value in mapping.sorted_pairs():
        if not value or value in seen:
            continue
        seen.add(value)
        pat = _loose_pattern_cached(value)
        result = pat.sub(lambda _m, k=key: k, result)
        count += len(pat.findall(text))
    return result, count


@lru_cache(maxsize=8)
def _derive_key(password: str, salt: bytes,
                kdf: str = KDF_SCRYPT) -> bytes:
    """按**指定** KDF 派生 32 字节密钥（r94：写路径禁止隐式降级）。

    scrypt 与 PBKDF2 派生结果不同。r93 起映射表是唯一还原凭据，宁可明确
    失败，也不能静默产出一个跨机器解不开的文件。写路径只用 scrypt 且失败
    即抛；读路径按 scrypt -> legacy 依次尝试，以兼容历史降级文件。

    r409：进程级缓存（maxsize=8）。scrypt(n=2^14) 单次约 50ms，而同一进程
    内 (password, salt, kdf) 几乎恒定——分片批处理每个子进程 loads+dumps 各
    派生一次，历史映射复核回填再派生，实测占全量测试墙钟 11%（43s/379s）。
    缓存键含 password，不同密码自然隔离；派生结果是 bytes 不可变，调用方
    无法污染缓存。安全边界：派生密钥驻留进程内存至退出——与 AESGCM 对象
    持有 key 的既有行为一致，不新增泄露面。maxsize 上限防大量不同密码撑爆
    内存。注意：抛异常的派生不进缓存，patch hashlib.scrypt 的故障注入测试
    不受影响。
    """
    pwd = password.encode("utf-8")
    if kdf == KDF_PBKDF2_LEGACY:
        return hashlib.pbkdf2_hmac("sha256", pwd, salt, 200000, 32)
    if kdf != KDF_SCRYPT:
        raise ValueError(f"未知 KDF：{kdf}")
    try:
        # maxmem 显式放宽到 64MiB：OpenSSL 默认上限 32MiB 在部分环境会
        # 抛 "memory limit exceeded"，正是旧版静默降级的触发源。
        return hashlib.scrypt(
            pwd, salt=salt, n=2 ** 14, r=8, p=1, dklen=32,
            maxmem=64 * 1024 * 1024,
        )
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "本机 scrypt 不可用，拒绝静默降级生成可能无法解密的映射表；"
            "请更换运行环境，或留空密码以明文保存（仅限本机保管）"
        ) from exc


class MappingStore:
    """原文 <-> 假名 的一致映射。"""

    def __init__(self, password: str = "", session_salt: Optional[str] = None):
        self.password = password
        # r334：任务级随机盐。None → 生成新盐（新任务）；非空字符串 →
        # 复用指定盐（跨子进程分片、历史映射、复核回填保一致）。
        # r341：空字符串 "" 是「明确无盐」——关闭批次随机化时传它，退回
        # r201 确定性派生（同原文任何批次同假名）。与 None（生成新盐）区分开。
        self.session_salt: str = (
            secrets.token_hex(16) if session_salt is None else session_salt)
        self.entries: Dict[Tuple[str, str], str] = {}     # (type, key) -> 假名
        self.order: List[Tuple[str, str]] = []
        # r104：人工补录漏项——entries 中由复核人显式补入的键集合。
        # 引擎重跑时对 manual_keys 里的键在文本中主动检索：识别器漏掉的出现
        # 会被补上替换（填缝隙语义，与自动 span 重叠则跳过）。
        # 序列化时以 "manual": 1 标记随 pair 落盘，往返无损。
        self.manual_keys: set = set()
        self._meta: Dict[str, str] = {}
        # r416 提速：restore_text 每次调用全表 sorted（数百条×逐文本块），
        # 写入点（get_or_create / load）置 None 失效，读侧惰性重建。
        self._sorted_pairs_cache: Optional[list] = None
        # r450 提速：原文 -> 人名族类型的反查索引。原实现每次新建人名假名
        # 都全表扫描 entries.items() 找同原文的跨类型条目（r410 语义）——
        # 案卷级（数百条）无所谓，但 3 万条级映射表上是 O(n²)（实测每次新建
        # 0.19ms@2000 条 → 3 万条约 2.9ms，累计分钟级）。改为索引直查。
        # 结构：normalized_original -> {entity_type: pseudonym}
        self._by_original: Dict[str, Dict[str, str]] = {}

    # ------------------------------------------------------------ 查询/创建

    def distinct_counts_by_type(self) -> Dict[str, int]:
        """r144：各实体类型的独立实体数（k-匿名审计用）。

        返回 {entity_type: 批次内该类型的独立实体数}。批次内某类型实体数
        少于 k 时，该类型的假名映射可被重识别（k-匿名风险）。
        """
        counts: Dict[str, set] = {}
        for (etype, _key) in self.entries:
            counts.setdefault(etype, set()).add(_key)
        return {t: len(s) for t, s in counts.items()}

    def sorted_pairs(self) -> list:
        """按假名长度降序的条目表（restore 宽松匹配要求长假名优先）。

        r416 提速：restore_text/restore_ai_text 逐文本块调用，原实现每次
        全表 sorted；缓存后大映射还原 O(n) 一次排序。
        """
        if self._sorted_pairs_cache is None:
            self._sorted_pairs_cache = sorted(
                self.entries.items(), key=lambda kv: -len(kv[1]))
        return self._sorted_pairs_cache

    def get(self, entity_type: str, original: str) -> Optional[str]:
        return self.entries.get((entity_type, normalize_for_key(original)))

    def get_or_create(
        self,
        entity_type: str,
        original: str,
        factory: Callable[[str, str, int], str],
    ) -> str:
        """
        取已有假名，没有则生成并登记。
        factory(entity_type, original_without_blanks, seq) -> 假名
        """
        key = (entity_type, normalize_for_key(original))
        if key in self.entries:
            return self.entries[key]
        # r410（P1，r002 审计）：同人跨类型假名一致。同一原文会被识别为
        # PERSON（当事人）与 OFFICER_NAME（执法人员）两种类型（如「张骏良」
        # 在「执法人员张骏良」与普通语境下分别命中两类），映射表按
        # (type, key) 分键 → 同卷同一人两个假名，文书人物一致性被破坏。
        # 生成前先查人名族其他类型的同原文映射，有则直接复用：类型保留
        # 供报告区分，假名统一。仅限人名族——地址/机构同串异型有不同语义，
        # 不做跨类型合并。遍历 O(n) 仅发生在新实体生成时，案卷级映射表
        # （数百条）实测微秒级，不在热路径。
        if entity_type in _SAME_PSEUDO_TYPES:
            # r450：索引直查（O(1)）替代全表扫描（O(n)）——见 _by_original 注。
            _hit = self._by_original.get(key[1], {}).get(entity_type)
            if _hit is None:
                for t, _v in self._by_original.get(key[1], {}).items():
                    if t != entity_type and t in _SAME_PSEUDO_TYPES:
                        _hit = _v
                        break
            if _hit is not None:
                self.entries[key] = _hit
                self.order.append(key)
                self._sorted_pairs_cache = None  # r416：写路径失效
                self._by_original.setdefault(key[1], {})[entity_type] = _hit
                return _hit
        plain = "".join(ch for ch in original if not ch.isspace())
        # r456：ORG 尾部简称归并（详见 _ORG_ALIAS_MIN_LEN 与 _org_alias_slice 注）。
        # 仅在键纯中文（归一化后等于去空白原文）时启用——保证「归一化键上的
        # 偏移」与「假名上的偏移」逐字对齐，切片不会错位。归并命中时不调
        # factory、不占新假名，直接复用全称假名的尾段（同源同假值）。
        if (entity_type == "ORG" and len(plain) >= _ORG_ALIAS_MIN_LEN
                and key[1] == plain):
            alias = self._org_alias_slice(key[1])
            if alias is not None:
                self.entries[key] = alias
                self.order.append(key)
                self._sorted_pairs_cache = None  # r416：写路径失效
                self._by_original.setdefault(key[1], {})[entity_type] = alias
                return alias
        # r198：seq 改为「按实体确定性派生」（见 _stable_seq），取代原
        # len(self.order)+1 的进程本地发现顺序计数器。同一实体（含归一化等价
        # 的 "张  伟"=="张伟"）在任何进程 / 分片 / 批处理顺序下必得同一 seq →
        # 同一假名，修复「大批量跨分片同一真实人被打成两个不同假名」的批内
        # 匿名化一致性缺陷，并恢复 r174「分片不改脱敏结果」的字节级承诺。
        # J799（确定性硬断言实证）：人名族跨类型同原文必须以规范类型派生，
        # 否则「先遇 PERSON 得甲假名 / 先遇 OFFICER_NAME 得乙假名」——同批
        # 同人跨分片因实体出现顺序不同产出不同假名，击穿 r198 的顺序无关
        # 承诺。PERSON 为规范类型，r410 同组复用语义不变。
        seq_type = "PERSON" if entity_type in _SAME_PSEUDO_TYPES else entity_type
        _base_seq = _stable_seq(seq_type, plain, self.session_salt)
        value = factory(seq_type, plain, _base_seq)
        # J-0306（J915 实证）：假名值不得含任何**已注册键**的字面——否则
        # ①产物里出现原文键字面本身就是暴露；②audit find_residual_keys
        # 把假名内部字面当残留（「华社」落在假名「华社西公布」内被报
        # residual，J915 连续误报同族）。碰撞时 seq 递增重试（确定性保持：
        # 同输入同批同结果，仅当批内已注册键集合不同时分叉——键集合由
        # 文件内容决定，同文件重跑顺序一致）。r585 假名覆盖判定仍保留
        # 兜底后注册键（生成时该键尚未登记的场景）。
        if self._contains_registered_key(value, key[1]):
            for _off in range(1, 13):
                value = factory(seq_type, plain, _base_seq + _off * 17)
                if not self._contains_registered_key(value, key[1]):
                    break
        self.entries[key] = value
        self.order.append(key)
        self._sorted_pairs_cache = None  # r416：写路径失效
        self._by_original.setdefault(key[1], {})[entity_type] = value  # r450：索引
        return value

    def _contains_registered_key(self, value: str, own_key: str) -> bool:
        """value 是否包含本表任一已注册键（除自身）的归一化字面。

        O(n) 子串扫描（n=已注册键数，案卷级数百条、str.find C 实现，
        实测微秒级，与 r410 同段位，不在热路径——仅新实体生成时一次）。
        """
        for k in self._by_original:
            if k != own_key and k in value:
                return True
        return False

    def _org_alias_slice(self, short_key: str) -> Optional[str]:
        """r456：ORG 尾部简称归并——在已有 ORG 键里找以 short_key 结尾的
        最长「全称」，返回其假名的对应**尾段切片**；无合适候选返回 None。

        背景（r017/r018 审计 F007 连续点名）：同一机构的全称与尾部简称
        （「烟台百大化肥店」/「百大化肥店」）各自生成独立假名，文书读者
        会误以为是两家机构——同卷人物/机构一致性噪声。归并后简称复用
        全称假名的尾段，读者从假名即可看出「同一家」。

        守卫（r455 搜索轮 entity-resolve 设计 + 本轮保守收紧）：
          * 仅 ORG→ORG：类型不兼容的实体永不合并（entity-resolve 核心守卫）；
          * 简称必须是全称的**后缀**（endswith）：「全称→去区划简称」是
            真实别名形态；「华源公司 vs 华源盛」这类**前缀重叠型不同
            机构**被天然挡住（不是后缀）；
          * r486 审计扩展·**前缀简称**（startswith）：「北部资产经营
            股份有限公司(以下简称北部资产)」的简称是全称**开头**字号，
            endswith 覆盖不到（r486 地址数据实测数十处漏归并）。前缀
            形态守卫加严：简称 ≥3 字（2 字前缀误并率高）、简称不含
            机构后缀（纯字号才前缀归并）、且不在碎片黑名单；
          * 全称严格更长、且其假名与原文等长（防御历史表不规则条目——
            等长是假名生成硬要求，违反者切片偏移不可信，宁可不归并）；
          * 人工补录键（manual_keys）不作为全称源：人工指定的假名是
            明确意图，被切片改写会破坏复核结论；
          * 多个候选取**最长**全称（canonical 最长键，r455 笔记）；
          * 切片不得等于简称原文（假名=原文=没脱，防御性兜底）。

        级联一致性无需特殊处理：后缀的后缀仍是后缀，k3∈k2∈k1 时 k3
        直接切最长全称 k1 的尾段，与 k2 的切片天然构成尾段关系。
        复杂度：仅新 ORG 键生成时遍历一次 entries（案卷级数百键微秒级），
        精确 endswith/startswith 无需 blocking 索引。
        """
        best_key: Optional[str] = None
        best_fake: Optional[str] = None
        best_pos = -1
        for (etype, k1), fake in self.entries.items():
            if etype != "ORG" or not fake:
                continue
            if (etype, k1) in self.manual_keys:
                continue
            if len(k1) <= len(short_key) or len(fake) != len(k1):
                continue
            # r486：子串包含匹配——「时任北部资产经营股份有限公司」含
            # 「北部资产」（修饰前缀形态）、「北部资产经营股份有限公司」
            # 含「北部资产」（前缀形态）、「烟台百大化肥店」含
            # 「百大化肥店」（后缀形态）一律覆盖。假名与原文逐字等长，
            # 位置切片在 chunk 边界内可靠。守卫只排除**本身就是机构
            # 后缀**的串（「有限公司」单独出现不当前简称）。
            if len(short_key) < 3 or short_key in _ORG_SUFFIX_SET:
                continue
            pos = k1.find(short_key)
            if pos < 0:
                continue
            if best_key is None or len(k1) > len(best_key):
                best_key, best_fake, best_pos = k1, fake, pos
        if best_key is None:
            return None
        sliced = best_fake[best_pos: best_pos + len(short_key)]
        if not sliced or sliced == short_key:
            return None
        return sliced

    # ------------------------------------------------------------ 序列化

    def to_plain_dict(self) -> dict:
        pairs = []
        for (t, o) in self.order:
            item = {"type": t, "original": o, "pseudonym": self.entries[(t, o)]}
            # r104：人工补录标记随条目落盘（复核稿映射表保留补录来源）
            if (t, o) in self.manual_keys:
                item["manual"] = 1
            pairs.append(item)
        return {
            "magic": MAGIC,
            "encrypted": False,
            "session_salt": self.session_salt,
            "pairs": pairs,
        }

    def dumps(self) -> str:
        data = self.to_plain_dict()
        if self.password:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
            blob = _encrypt(payload, self.password)
            return MAGIC + "\n" + base64.b64encode(blob).decode("ascii")
        return MAGIC + "\n" + json.dumps(data, ensure_ascii=False, indent=2)

    def save(self, path: str) -> str:
        # r407：映射表是可还原的唯一凭据，裸 open("w") 写入中途崩溃/
        # 磁盘满/杀软占用会留下截断半成品并毁掉旧表——改走原子写
        # （临时文件 + fsync + 原子替换），失败时旧表完整保留。
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        atomic_write(path, self.dumps(), prefix=".redact_map_", fsync=True)
        return path

    # ------------------------------------------------------------ 反序列化

    @classmethod
    def loads(cls, content: str, password: str = "") -> "MappingStore":
        lines = content.split("\n", 1)
        magic = lines[0].strip()
        body = lines[1] if len(lines) > 1 else ""
        if magic != MAGIC:
            raise ValueError("映射表格式不正确")
        if body.lstrip().startswith("{"):
            data = json.loads(body)
        else:
            if not password:
                raise ValueError("该映射表已加密，请用 --password 提供密码")
            payload = _decrypt(base64.b64decode(body.strip()), password)
            data = json.loads(payload.decode("utf-8"))
        # r396：session_salt 必须严格区分三态，不可用 `or None` 折叠——
        #   * 字段缺失（历史表，r201 前无此字段）→ None → 生成新盐（兼容旧行为）；
        #   * 字段存在但为空串 ""（r341「明确无盐」= 确定性派生模式）→ 必须原样
        #     保留 ""，否则 `or None` 会把它吞成 None 并在 __init__ 里生成随机盐；
        #     后果：确定性批次落盘后重载，盐从 "" 变成随机值，后续 get_or_create
        #     用带盐 seq 派生，假名与原确定性表分叉——同一批分片各自 load 拿到不同
        #     随机盐，击穿 r174「分片不改结果」与 r341「确定性假名」承诺。
        #   * 非空串 → 原样透传（跨分片/历史映射复用指定盐）。
        raw_salt = data.get("session_salt", None)
        store = cls(password=password, session_salt=raw_salt)
        for item in data.get("pairs", []):
            key = (item["type"], normalize_for_key(item["original"]))
            store.entries[key] = item["pseudonym"]
            store.order.append(key)
            # r450：重建原文反查索引（load 后新增人名假名要走 O(1) 直查）
            store._by_original.setdefault(key[1], {})[key[0]] = item["pseudonym"]
            # r104：重建人工补录标记（旧版文件无此字段 -> 空集合，兼容）
            if item.get("manual"):
                store.manual_keys.add(key)
        return store

    @classmethod
    def load(cls, path: str, password: str = "") -> "MappingStore":
        with open(path, "r", encoding="utf-8") as fh:
            return cls.loads(fh.read(), password)

    # ------------------------------------------------------------ 统计

    def __len__(self) -> int:
        return len(self.entries)

    def summary_by_type(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for t, _ in self.order:
            out[t] = out.get(t, 0) + 1
        return out


# ---------------------------------------------------------------- 加解密


def _encrypt(payload: bytes, password: str) -> bytes:
    """AES-256-GCM 加密。

    r938（J-0319）：每文件随机盐——输出 b"SALT1" + salt(16) + nonce(12)
    + ciphertext。旧格式全部用户共用固定公开盐 SALT，是跨文件的多目标
    预计算攻击面；随机盐后同密码不同文件密钥不同，盐随文件头明文存放
    （盐非密钥，公开无妨）。读路径按头自动分流，旧文件完全兼容。
    """
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        salt = os.urandom(16)
        key = _derive_key(password, salt)
        nonce = os.urandom(12)
        return (b"SALT1" + salt + nonce
                + AESGCM(key).encrypt(nonce, payload, None))
    except ImportError:
        # 未装 cryptography：退化为密钥流混淆（弱保护，仅防误读）。
        # r416：映射表是可还原的唯一凭据，弱混淆必须显式告警——
        # 不能让用户误以为得到了与 AESGCM 同级的保护。
        import warnings
        warnings.warn(
            "cryptography 未安装：映射表以弱混淆（XOR）保存，仅防误读、"
            "不抗蓄意还原。请安装 cryptography 后重新脱敏以获得 AESGCM 加密。",
            stacklevel=2)
        salt = os.urandom(16)
        key = _derive_key(password, salt)
        stream = _keystream(key, len(payload))
        return b"XOR2" + salt + bytes(a ^ b for a, b in zip(payload, stream))


def _decrypt(blob: bytes, password: str) -> bytes:
    if blob[:5] == b"SALT1":
        # r938（J-0319）：每文件随机盐格式——salt(16)+nonce(12)+ct。
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        salt, nonce, ct = blob[5:21], blob[21:33], blob[33:]
        last_exc = None
        for kdf in (KDF_SCRYPT, KDF_PBKDF2_LEGACY):
            try:
                key = _derive_key(password, salt, kdf)
                return AESGCM(key).decrypt(nonce, ct, None)
            except (InvalidTag, ValueError, TypeError, RuntimeError) as exc:
                last_exc = exc
        raise ValueError("密码错误，或映射表已损坏") from last_exc

    if blob[:4] == b"XOR2":
        # 随机盐弱混淆分支（r938）：与 SALT1 同盐布局，无认证标签。
        salt = blob[4:20]
        try:
            key = _derive_key(password, salt)
        except RuntimeError:
            key = _derive_key(password, salt, KDF_PBKDF2_LEGACY)
        stream = _keystream(key, len(blob) - 20)
        return bytes(a ^ b for a, b in zip(blob[20:], stream))

    if blob[:4] == b"XOR1":
        # 旧固定盐弱混淆格式（读兼容）。
        try:
            key = _derive_key(password, SALT)
        except RuntimeError:
            key = _derive_key(password, SALT, KDF_PBKDF2_LEGACY)
        stream = _keystream(key, len(blob) - 4)
        return bytes(a ^ b for a, b in zip(blob[4:], stream))

    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce, ct = blob[:12], blob[12:]
    last_exc = None
    # 兼容旧版静默降级产出的 PBKDF2 文件；新文件一律 scrypt，格式未变。
    for kdf in (KDF_SCRYPT, KDF_PBKDF2_LEGACY):
        try:
            key = _derive_key(password, SALT, kdf)
            return AESGCM(key).decrypt(nonce, ct, None)
        except (InvalidTag, ValueError, TypeError, RuntimeError) as exc:
            last_exc = exc
    raise ValueError("密码错误，或映射表已损坏") from last_exc


def _keystream(key: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hashlib.sha256(key + counter.to_bytes(4, "big")).digest()
        counter += 1
    return bytes(out[:length])
