"""
doc / wps（OLE2 复合文档，Word 97-2003 二进制格式）脱敏。

不装 LibreOffice 的前提下，二进制 .doc 只有一条可靠路：
把 WordDocument 流按 **UTF-16LE** 解码成字符串，在字符串上做识别，
再用**等长**字符串替换后编码回去。

为什么必须等长：
    .doc 是带偏移表的二进制结构，UTF-16LE 下「1 个字符 = 2 字节」，
    等长替换 = 字节数不变 = 所有偏移、长度字段依然正确 = 文件不会坏。
    所以本处理器强制走等长假名（PseudonymGenerator 本来就保证等长）。

限制（会在报告里如实写出，不藏着）：
    * 若某个 .doc 用 8-bit 压缩存英文、或文本被"快速保存"打散到旧流里，
      可能有残留。输出文件须按实测清单第 4 项解压/搜索校验。
    * 想要 100% 干净，用 --use-com 让本机已装的 WPS/Word 把它转成 docx 再处理。
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Callable

from ..config import RedactConfig
from ._common import ensure_dest_dir
from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText, cn_digits_to_arabic, strip_separators

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"

# 判断"这一片是不是像人话"：中文 + 常见可打印字符的占比
# r013：加人民币符号 ¥￥——「¥120.00」的「¥」原不在字符类，run 从「1」
# 起、识别 span 含「¥」越界到 run 外，apply 错位替换失败、源值残留
# （11友谊百货 调查终结报告实测）。
_TEXTY = re.compile(r"[一-龥　-〿＀-￯0-9A-Za-z¥￥，。、；：？！“”‘’（）【】《》\s\-—·．.,;:?!()\[\]/@]")

# r170：H1 性能修复——只把「像人话」的连续区段交给 NER。
# 整文件 UTF-16LE 解码后，OLE 结构/内嵌图片的二进制噪声会撑出上千万字符，
# 若整体跑 NER（thulac+BERT）会卡死（实测 8~29MB 的 .doc 跑满 1200s 仍完不成）。
# 真实 PII 一定落在这些文本区段里，逐段跑既等价覆盖又秒级完成。
_RUN_RE = re.compile(
    r"[一-龥　-〿＀-￯0-9A-Za-z¥￥，。、；：？！“”‘’（）【】《》\s\-—·．.,;:?!()\[\]/@]+"
)

# r400：字节级 ANSI(GBK) 文本区段切分。GBK 中文为双字节（高字节 0x81-0xFE、
# 低字节 0x40-0xFE 除 0x7F），ASCII 可打印字符为 0x20-0x7E。把两者的连续段
# 一起切出，即可把「中文 + 夹杂数字/字母的证件号/住址」作为完整区段单独
# GBK 解码，供 _scan_gbk_leaks 使用（OLE 二进制头因零字节/控制字节被切断）。
_GBK_SEG_RE = re.compile(
    rb"(?:[\x81-\xfe][\x40-\x7e\x80-\xfe]|[\x20-\x7e])+"
)

# r013：utf-16 可读性判定——≥10 连续汉字视为「本文档是 utf-16 文本层」，
# 此时 GBK 补扫只会产出误读鬼影（见 _utf16_readable / _scan_leaks 注释）。
_CJK_RUN_RE = re.compile(r"[一-龥]{10}")

# r013：短数字 run 放行条件（见 redact_ole 注释）——小数金额「2.65」
# 与 4 位以上数字「14741」，2 位数量「28瓶」仍跳过。
_SHORT_DECIMAL_RE = re.compile(r"\d\.\d|\d{4,}")

# r013：高频字判定——乱码视图（字节错位重读）的「汉字」多为生僻字/扩展
# 区字符，几乎不含真中文的高频字；真文本视图必然高频出现。用于区分
# 真文本视图与鬼影视图（_CJK_RUN_RE 会被乱码里的连续生僻字误命中）。
_COMMON_CJK = ("的", "，", "。", "是", "在", "和", "了", "（", "）")


def _view_readable(text: str) -> bool:
    """视图是否为真文本层：有连续汉字段且高频字达量。"""
    if not _CJK_RUN_RE.search(text):
        return False
    hits = sum(text.count(c) for c in _COMMON_CJK)
    return hits >= 5


def is_ole(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(8) == OLE_MAGIC
    except Exception:
        return False


class OleLeakError(RuntimeError):
    """r392（P0）：二进制 .doc 产物仍含可识别敏感信息，拒绝写盘。

    等长替换路径下，文本区段识别遗漏、对齐失败、快速保存打散的旧流都
    可能让产物残留明文。旧实现「原样复制 + 请人工确认」等于把含明文的
    文件交给用户当脱敏稿用（实测定性为二次泄露）。现改为 fail-closed：
    产物文本层扫描命中任一启用实体即抛本异常，pipeline 记失败、不产出。
    """


# r013：映射键口径归一——find 主循环建键时先 strip_separators（去空白/
# 连字符，"2-1号"→"21号"），数字类再 cn_digits_to_arabic。rescan 的豁免
# 比对必须同口径：等长替换按分隔符骨架重建（rebuild_with_separator_pattern），
# 产物保留连字符（"2-1号"→"7-5号"），而映射假值是归一形态（"75号"）——
# 字面不等的假值被再识别为泄漏、fail-closed 误杀正常产物（r012 乔文、
# r013 邢金臣 9 个 .doc 全拒产实测）。归一仅用于比对，报错展示仍用原
# snippet 便于定位；真实残留归一后不在假值集合内，照报不误（不漏排）。
_NUMERIC_KEY_TYPES = frozenset({"PHONE", "BANK_CARD", "ACCOUNT",
                                "OFFICER_ID", "ID_CARD", "USCC"})


def _norm_like_key(snippet: str, ctype: str) -> str:
    """按映射键同口径归一 snippet（仅比对用，不改展示）。"""
    norm = strip_separators(snippet)
    if ctype in _NUMERIC_KEY_TYPES:
        norm = cn_digits_to_arabic(norm)
    return norm


def _source_only_fragments(entries) -> list:
    """每对映射 (key, value) 中 key 独有（不被 value 包含）的 ≥2 字连续段。

    r013：假值边界变体豁免的守卫——rescan 在产物上再识别的 snippet 可能
    是假值的子串/变体（边界偏移），也可能是**源值残留**（如 ORG 短形态
    「玉君化肥店」漏替换后产物剩「玉君化」）。前者该豁免，后者是真泄漏
    必须报。判据：snippet 含「源独有片段」（key 里有、value 里没有的
    连续段）→ 不豁免；纯假值变体（不含源独有片段）→ 豁免。
    字符级近似：key 中逐字查是否为 value 子串，独有字符连续 ≥2 记一段——
    会把跨公共字符的独有段切碎（宁可保守少豁免，不漏报）。2 字通用词
    （「农业」类）的误伤由 _fake_hit 的**假值变体优先**挡住（纯假值
    snippet 先走双向包含豁免、到不了片段检查），片段保持 ≥2 以保住
    2 字源人名残留必报。
    """
    frags: list = []
    for k, v in entries.items():
        kt = k[1] if isinstance(k, tuple) else k
        if not isinstance(kt, str) or not isinstance(v, str) or len(kt) < 2:
            continue
        n = len(kt)
        i = 0
        while i < n:
            # r013：「某」是脱敏占位通用字——源 key 本身可能含「某某」
            # （源语料未脱敏部分），假值也全是「某」形态；「某」计入
            # 独有片段会把纯假值 snippet 误判为泄漏（r013 实测
            # 「某区某某某镇」被「某某某某」片段误杀）。与 in v 同等处理。
            if kt[i] in v or kt[i] == "某":
                i += 1
                continue
            j = i
            while j < n and (kt[j] not in v and kt[j] != "某"):
                j += 1
            if j - i >= 2:
                frags.append(kt[i:j])
            i = j if j > i else i + 1
    return frags


def _fake_hit(snippet: str, fakes: set, digit_fakes: list,
              source_frags: list | None = None) -> bool:
    """snippet 是否为映射表内假值（r409：数字子串口径）。

    r013 原则化判据（源独有片段守卫，取代逐形态豁免的打地鼠）：
    **snippet 含「源独有片段」（key 有、value 无的连续段）才可能是真
    泄漏 → 不豁免；不含 → 是假值或噪声 → 一律豁免**。逻辑上完备：
    泄漏 = 源值出现 = 必含源独有片段（value 是假值、不含源敏感字符；
    「化肥店」类公共后缀两端都有、不算独有）。rescan 识别边界与替换
    span 的偏差形态无穷（子串/超串/跨实体组合/千分位），逐形态精确
    匹配修不完（r013 悠果园 8 文件、13/20 案卷随机拒产实测）。

    快路径保留：精确命中/纯数字子串直接豁免（免扫 source_frags）。
    source_frags 为 None（无映射）或空列表时退回 r409 原逻辑（无守卫
    信息时宁误报不漏报）。
    """
    if snippet in fakes:
        return True
    if source_frags:
        if snippet.isdigit():
            # 数字类保留 r409 原逻辑（数字子串豁免已验证）：数字 key 的
            # 字符级独有片段会失效（0-9 在 18 位假值里全出现过），原则化
            # 判据对纯数字源值残留漏报。
            return any(snippet in f for f in digit_fakes)
        # r013：假值变体**优先**于源片段——snippet 与某假值双向包含时，
        # 其字符全部来自假值（无真值信息），即使同时命中别的 key 的独有
        # 片段（「农业农」类计算伪影：key「农业农村执法中队」被「村」
        # in value 切出的片段，恰好是另一假值「某某区农业农村局」的
        # 开头）也必须豁免（r013 悠果园 3 文件实测）。混合串（假值+源
        # 字符）不会双向包含，仍走源片段判据。
        for f in fakes:
            if snippet in f or f in snippet:
                return True
        # 汉字/混合类：原则化判据——含源独有片段 → 真泄漏候选；
        # 不含 → 假值/噪声豁免。
        return not any(fr in snippet for fr in source_frags)
    if snippet.isdigit():
        return any(snippet in f for f in digit_fakes)
    for f in fakes:
        if snippet in f or f in snippet:
            return True
    return False


def _scan_leaks(data: bytes, engine, cfg: RedactConfig, mapping=None,
                limit: int = 3, only_offset: int | None = None) -> list:
    """扫描二进制串的可读文本层，返回仍命中的**明文**敏感信息样例（至多 limit 条）。

    只读：用 ``engine.candidates``（带 LRU 缓存的纯识别），不改映射表。
    两种字节对齐各扫一遍，与替换阶段同一套区段枚举，覆盖一致。

    已替换的假值（映射表里的 pseudonym）不算泄露——等长假名必然仍匹配
    证件号正则，必须按映射簿白名单过滤，否则正常产物也会误判。
    """
    fakes = set()
    digit_fakes: list = []
    if mapping is not None:
        try:
            fakes = {mapping.entries[k] for k in mapping.order}
            # r409：数字假值单独缓存，子串排除只比对数字假值，
            # 避免每个数字候选遍历全部假值（人名/地址不含数字）。
            # r006：校验位为 X 的假证件号 isdigit() 为假，被排除在
            # 数字子串豁免之外——rescan 的 span 偏移把 18 位假证号
            # 认成 17 位 OFFICER_ID 时（假值前 17 位恰好等于 snippet）
            # 会误判泄露、fail-closed 误杀（实测约 1/10 偶发）。
            # 比对时剥掉尾部校验位 X/x 再比数字子串。
            for f in fakes:
                core = f[:-1] if f[-1:] in ("X", "x") else f
                if core.isdigit():
                    digit_fakes.append(core)
                    continue
                # r013：非纯数字假值（USCC「93949494AEJNTYDHMQ」）的连续
                # 数字段（≥4 位）也入数字豁免——rescan 的 AMOUNT 识别器
                # 会把假 USCC 的前 8 位数字认成金额（跨类型边界切割），
                # snippet「93949494」不在纯数字假值集合内、fail-closed
                # 误杀（邢金臣 2 文件实测）。真实数字明文恰为随机假值
                # 数字段子串的概率可忽略。
                for _m in re.finditer(r"\d{4,}", core):
                    digit_fakes.append(_m.group(0))
        except Exception:
            fakes = set()
    # r013：源独有片段（key 有、value 无的连续段）——假值边界变体豁免的
    # 泄漏守卫（见 _source_only_fragments / _fake_hit 注释）。
    source_frags: list = []
    if mapping is not None:
        try:
            source_frags = _source_only_fragments(mapping.entries)
        except Exception:
            source_frags = []
    leaks: list = []
    seen = set()
    # r400：offset=1 视图必须截成偶数长度。padded 恒为偶数，旧代码取
    # padded[1:]（恒为奇数长度）→ UTF-16LE 解码恒抛 truncated data →
    # 奇偏移分支是**死代码**：文本恰好落在奇偏移的真实 .doc 完全漏扫，
    # 含明文产物被 shutil.copyfile 原样放行，r392 的 fail-closed 形同
    # 虚设。用 _utf16_views 统一生成两个可解码视图（主路径同改）。
    # r013：只扫**可读视图**（高频字判定 _view_readable）。两视图互为
    # 字节错位重读——真文本在视图0 时视图1 是鬼影（「辛璃九」类噪声
    # 人名）；替换主路径在第一个有命中的视图上做且 break，rescan 若
    # 两视图都扫，鬼影视图的「实体」不在映射假值集合内，必然误报。
    # 两视图均不可读时维持原状全扫（真 ANSI 文档由 GBK 补扫兜底）。
    _views = _utf16_views(data)
    if only_offset is not None:
        # r013：主替换只处理了 used_offset 视图（break）——其余视图是
        # 同一字节的错位重读（未被替换），扫它们只会把错位区的「实体」
        # 当泄漏（「Administrator.Pc-202104231041」offset=0 已替换、
        # offset=1 错位解读仍含源串，r013 实测）。只扫主替换视图。
        _readable = [_views[only_offset]] if only_offset < len(_views) else []
    else:
        _readable = [t for t in _views if _view_readable(t)]
    for text in (_readable if _readable else _views):
        # r013：**源值字面检索**——泄漏的本质判据是「产物含源值」。
        # engine.candidates 只认词典/规则实体，带引导词的超长 key
        # （「都是从青岛富硕农业科技有限公司」）替换后残留的**裸形态**
        # （「青岛富硕公司」）不在词典里 → 识别器漏 → rescan 漏 → 明文
        # 放行（r013 悠果园实测 38+ 处）。按映射 key 字面搜索不依赖
        # 识别器，替换漏了必报。≥4 字防短键误伤。
        if mapping is not None:
            try:
                for k in mapping.order:
                    kt = k[1] if isinstance(k, tuple) else k
                    if not isinstance(kt, str) or len(kt) < 4:
                        continue
                    if kt in text and kt not in seen:
                        # r013：假值撞车排除——源语料本身可能含虚构地名/
                        # 假案号（部分脱敏语料），其 key 与别的 key 的
                        # 假值同形（「南州市」「汉江综执」假地名池有限）。
                        # 产物里的该串是**假值**而非源值残留，跳过。
                        if kt in fakes:
                            continue
                        # r013：假值子串排除——kt 是某假值的子串（AMOUNT
                        # 「1474」误建于 PHONE 假值「14741528800」的前 4
                        # 位：识别建键先于仲裁、span 被丢键已留），产物里
                        # 的「1474」是假值字符而非源值，跳过。
                        if any(kt in f for f in fakes):
                            continue
                        # r013：嵌入式排除——key 的**全部出现**都在字母
                        # 数字连续串内部（左右邻是 hex/数字字符）时是
                        # GUID/哈希/长编号的片段，不是独立源值（OLE
                        # GUID「…E8F1474FB0…」里的「1474」实测）。
                        # r014：升级为「独立出现」判据（与召回层边界守卫
                        # 同口径）——只有左右邻都非 ASCII 字母数字的出现
                        # 才算独立源值。执行标准号「NY20287-2012」、Word
                        # 目录书签「_Toc5594」里的数字片段左侧贴字母，
                        # 替换层边界守卫正确跳过、旧判据却照报（r014
                        # 果状元/王秉凯开埠 7 文件误杀实测）。
                        _ALNUM = ("0123456789"
                                  "abcdefghijklmnopqrstuvwxyz"
                                  "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
                        _independent = False
                        _i = text.find(kt)
                        while _i >= 0:
                            _l = text[_i - 1] if _i > 0 else ""
                            _r = (text[_i + len(kt)]
                                  if _i + len(kt) < len(text) else "")
                            if ((_l == "" or _l not in _ALNUM)
                                    and (_r == "" or _r not in _ALNUM)):
                                _independent = True
                                break
                            _i = text.find(kt, _i + 1)
                        if not _independent:
                            continue
                        seen.add(kt)
                        leaks.append("源值残留「%s」" % kt[:24])
                        if len(leaks) >= limit:
                            return leaks
            except Exception:
                pass
        for m in _RUN_RE.finditer(text):
            run = m.group(0)
            has_cjk = any("一" <= ch <= "龥" for ch in run)
            if not has_cjk and len(run) < 8:
                continue
            if _texty_ratio(run, 0, len(run)) < 0.50:
                continue
            folded = FoldedText(run)
            for cand in engine.candidates(folded, cfg):
                # 与 find 同口径：疑似证件号（ID_CARD_SUSPECT）只报疑似不
                # 替换，不属泄露；白名单已在 candidates 层剔除。
                if cand.type == "ID_CARD_SUSPECT":
                    continue
                snippet = folded.folded[cand.start:cand.end]
                # r513：独立出现判据（与字面检索路径 r014 同款）——纯数字
                # 候选若嵌在更长的字母数字串里，不是独立实体：时间戳
                # 「24-09-24 11：56：24」折叠数字串含 2411（日+时拼接）、
                # GUID「FC02BA1872F44002」含 1872，替换路径的仲裁/门卫
                # 正确丢弃它们，复扫却照报 → fail-closed 误杀干净产物
                # （2024021农药禾家调查终结报告实测）。只看 ASCII 字母
                # 数字邻字（与字面路径 _ALNUM 同口径），CJK 邻字不算嵌入。
                if snippet.isdigit():
                    _rs, _re = folded.to_raw_span(cand.start, cand.end)
                    _l = folded.raw[_rs - 1] if _rs > 0 else ""
                    _r = folded.raw[_re] if _re < len(folded.raw) else ""
                    if ((_l and _l.isascii() and _l.isalnum())
                            or (_r and _r.isascii() and _r.isalnum())):
                        continue
                # r013：豁免比对用映射键同口径归一形态（_norm_like_key），
                # 否则分隔符骨架重建的产物假值（"7-5号"）与映射假值
                # （"75号"）字面不等被误判泄漏；假值边界变体（子串/超串）
                # 由 _fake_hit 的双向包含+源独有片段守卫兜住；原 snippet
                # 仍参与 seen 去重与展示。
                norm = _norm_like_key(snippet, cand.type)
                # r523：长数字核优先——snippet 含 ≥15 位连续数字（证件号
                # /USCC 量级）时，豁免只由数字子串路径（r409 口径）决定。
                # r013 源片段判据对「与映射无关的新明文号码」必然不含
                # 源独有片段 → 会被当噪声豁免（漏报，且是否漏报取决于
                # 随机假名吸收了哪些共享片段——J-0391 本征 flaky 实测）。
                # 真实假值变体仍经数字子串豁免（r409 语义不变）。
                _digit_core = max(re.findall(r"\d+", snippet), key=len,
                                  default="")
                if len(_digit_core) >= 15:
                    _exempt = (_fake_hit(_digit_core, fakes, digit_fakes,
                                         source_frags)
                               or _digit_core in seen)
                else:
                    _exempt = (_fake_hit(snippet, fakes, digit_fakes,
                                         source_frags)
                               or _fake_hit(norm, fakes, digit_fakes,
                                            source_frags)
                               or snippet in seen)
                if _exempt:
                    continue
                seen.add(snippet)
                # r013：附带命中的源独有片段（诊断用，便于定位误判根源）
                _hit_frags = [fr for fr in source_frags
                              if fr in snippet or fr in norm][:3]
                _frag_hint = "+片段%s" % _hit_frags if _hit_frags else ""
                leaks.append("%s「%s」%s"
                             % (cand.type, snippet[:24], _frag_hint))
                if len(leaks) >= limit:
                    return leaks
    # r400：utf-16 两视图无命中时补扫 ANSI(GBK) 文本层。Word 97-2003 中文
    # 系统的 .doc 可能用 8-bit ANSI 存文本（OLE fComplex 位为 0），此时
    # utf-16-le 解码出全乱码、上方循环空转。整文档统一 GBK 解码不可行
    # （OLE 头二进制与文本交错导致解码错位、run 断裂），故按字节切区段
    # （GBK 双字节 + 可打印 ASCII 连续段），逐段解码后走同一套引擎扫描；
    # OLE 头等二进制噪声段因不含 CJK 或解码失败被自然过滤。
    # r013：补扫仅限「utf-16 视图无可读中文」的文档——utf-16 本就可读时，
    # GBK 按字节切出的段是 utf-16 内容的误读鬼影（2 字节汉字被重新配对
    # 成别的汉字），会凭空识别出「辛璃九」「0000000000」类噪声实体、
    # fail-closed 误杀干净产物（r013 邢金臣实测）。
    if not leaks and not _utf16_readable(data):
        leaks = _scan_gbk_leaks(data, engine, cfg, fakes, digit_fakes,
                                seen, limit, source_frags)
    return leaks


def _utf16_readable(data: bytes) -> bool:
    """utf-16 视图是否含真文本层（高频字判定，见 _view_readable）。"""
    for text in _utf16_views(data):
        if _view_readable(text):
            return True
    return False


def _utf16_views(data: bytes) -> list:
    """生成 UTF-16LE 的两种字节对齐视图（r400，均保证偶数长度可解码）。

    Word 文本段可能落在奇偏移，此时整体解码会高低位互换全乱码，需两个
    对齐各试一遍。**关键**：每个视图的长度必须是偶数，否则 UTF-16LE
    解码抛 truncated data、视图作废（r392 起旧代码 padded[1:] 恒为奇数
    长度，奇偏移视图从未真正执行——扫描与主替换路径均受此影响）。
    """
    views: list = []
    padded = data if len(data) % 2 == 0 else data + b"\x00"
    for offset in (0, 1):
        body = padded[offset:]
        # r400：offset=1 时长度为奇数，截断末字节使其可解码（末字节在
        # offset=0 视图已覆盖；原长奇数时它本就是补齐的 \x00）。
        if len(body) % 2:
            body = body[:-1]
        if body:
            try:
                views.append(body.decode("utf-16-le", errors="surrogatepass"))
            except Exception:
                continue
    return views


def _scan_gbk_leaks(data: bytes, engine, cfg: RedactConfig,
                    fakes: set, digit_fakes: list, seen: set,
                    limit: int, source_frags: list | None = None) -> list:
    """字节级 ANSI(GBK) 文本层泄露扫描（r400，只读）。

    与 _scan_leaks 的 utf-16 视图同口径：字节级切出 GBK 双字节 / 可打印
    ASCII 连续段 → 逐段 GBK 解码 → CJK 判定 + 文本度过滤 → 引擎 candidates。
    r013：豁免比对同用映射键归一形态 + 源独有片段守卫。
    """
    leaks: list = []
    for seg in _GBK_SEG_RE.findall(data):
        if len(seg) < 4:
            continue
        try:
            run = seg.decode("gbk")
        except Exception:
            continue
        if not any("一" <= ch <= "龥" for ch in run):
            continue
        if _texty_ratio(run, 0, len(run)) < 0.50:
            continue
        folded = FoldedText(run)
        for cand in engine.candidates(folded, cfg):
            if cand.type == "ID_CARD_SUSPECT":
                continue
            snippet = folded.folded[cand.start:cand.end]
            # r013：与 utf-16 视图同口径——映射键归一形态 + 假值边界
            # 变体豁免 + 源独有片段守卫。
            norm = _norm_like_key(snippet, cand.type)
            if (_fake_hit(snippet, fakes, digit_fakes, source_frags)
                    or _fake_hit(norm, fakes, digit_fakes, source_frags)
                    or snippet in seen):
                continue
            seen.add(snippet)
            _hit_frags = [fr for fr in source_frags
                          if fr in snippet or fr in norm][:3]
            _frag_hint = "+片段%s" % _hit_frags if _hit_frags else ""
            leaks.append("%s「%s」%s" % (cand.type, snippet[:24], _frag_hint))
            if len(leaks) >= limit:
                return leaks
    return leaks


def _texty_ratio(text: str, pos: int, end: int, window: int = 24) -> float:
    """命中位置前后的「文本度」，用于排除二进制噪声误命中。"""
    s = max(0, pos - window)
    e = min(len(text), end + window)
    sample = text[s:e]
    if not sample:
        return 0.0
    return len(_TEXTY.findall(sample)) / len(sample)


def redact_ole(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Callable[[str], None] | None = None) -> tuple:
    """
    二进制 .doc 脱敏。返回 (替换数, 备注列表)。
    """
    notes: list[str] = []
    ensure_dest_dir(dst)

    with open(src, "rb") as fh:
        raw = fh.read()

    # r170：.doc 内嵌图片（照片/扫描图）检测。等长替换路径无法安全改动 OLE
    # 二进制里的图片字节（会破坏复合文档偏移表），故图片脱敏走 --use-com
    # 转换路径（.doc->.docx->脱敏图片->转回 .doc）。这里只检测并诚实告知。
    _IMG_SIGS = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"BM")
    _img_hits = sum(raw.count(sig) for sig in _IMG_SIGS)

    # UTF-16LE 按 2 字节对齐。Word 的文本段有可能落在奇数偏移上，
    # 此时整体解码会让每个字高低位互换、全是乱码。两种对齐都试一遍，
    # 取第一个能真正命中实体的视图。
    padded = raw if len(raw) % 2 == 0 else raw + b"\x00"
    result = None

    for offset in (0, 1):
        body = padded[offset:]
        # r400：offset=1 时 body 长度恒为奇数，UTF-16LE 解码必失败
        # （truncated data）——旧代码此分支是死代码，奇偏移文本完全不
        # 被替换也不被扫描。截断末字节使其可解码；末字节在 offset=0
        # 视图已覆盖（原长为奇数时它本就是补齐的 \x00）。
        if len(body) % 2:
            body = body[:-1]
        if not body:
            continue
        try:
            text = body.decode("utf-16-le", errors="surrogatepass")
        except Exception as exc:
            notes.append(f"对齐 {offset} 解码失败：{exc}")
            continue

        # r170：H1——只对「像人话」的连续区段跑 NER，二进制噪声段整段跳过。
        # 这样 8~29MB 的 .doc 也是秒级完成，而不是把整段二进制当 1500 万字符
        # 文本丢给 thulac+BERT 卡死。
        chars = list(text)
        count = 0
        dropped = 0
        for m in _RUN_RE.finditer(text):
            s, e = m.start(), m.end()
            run = text[s:e]
            # 仅对「含中文」或「足够长的字母数字串」跑 NER：真实 PII（姓名/地址/
            # 单位/长证件号/手机号）必落在这两类；其余短拉丁串多为 OLE 结构噪声
            # （流名、控件字节），跳过既不漏脱敏又避免随机二进制撑大 NER 输入。
            # r013：含小数形态（\d\.\d）的短 run 不跳——表格单元格里的金额
            # 「2.65」「77.5」被 \x07 包围成 4 字符 run，原条件整段跳过、
            # 源值残留（2024016农药盛超化肥 价格认定协助书实测）；rescan
            # 的源值字面检索会报、替换层必须能补。\d\.\d 精准避开「28瓶」
            # 类数量（无小数点）误替换。
            has_cjk = any("一" <= ch <= "龥" for ch in run)
            if (not has_cjk and len(run) < 8
                    and not _SHORT_DECIMAL_RE.search(run)):
                continue
            folded = FoldedText(run)
            try:
                spans = engine.find(folded, mapping)
            except Exception:
                continue
            kept = []
            for sp in spans:
                rs, re_ = folded.to_raw_span(sp.f_start, sp.f_end)
                # 区段本身已是文本，阈值仍保留作双保险。
                # r362：loose_detection 开启时放宽阈值到 0.20，让低文本度
                # 段落也走引擎（默认 0.50 维持既有产物）。
                min_texty = (0.20 if getattr(cfg, "loose_detection", False)
                             else 0.50)
                # r013：texty 口径与 rescan 对齐——rescan 按 **run 整体**
                # 判（_texty_ratio(run, 0, len(run))），主替换原按 span
                # 局部窗口判：元数据区「Administrator.Pc-202104231041」
                # 周围是 OLE 乱码，span 局部窗口被拉低到 0.5 以下 → 替换
                # 被丢弃；rescan 看 run 整体（纯 Latin 全 texty）→ 判泄漏
                # → fail-closed 拒产（r013 202527肥料先丰 6 文件实测）。
                # run 整体是文本（≥0.50）就替换其中全部命中，span 局部
                # 仍作兜底（run 整体不合格但 span 局部合格时保留）。
                if (_texty_ratio(run, 0, len(run)) >= min_texty
                        or _texty_ratio(run, rs, re_) >= min_texty):
                    kept.append(sp)
                else:
                    dropped += 1
            if kept:
                run_chars = list(run)
                c = apply_spans_to_chars(folded, kept, run_chars)
                chars[s:e] = run_chars
                count += c

        if dropped:
            notes.append(f"对齐 {offset}：跳过 {dropped} 处疑似二进制噪声的命中")

        if count == 0:
            continue

        try:
            new_body = "".join(chars).encode("utf-16-le", errors="surrogatepass")
        except Exception as exc:
            notes.append(f"对齐 {offset} 编码失败：{exc}")
            continue

        if len(new_body) != len(body):
            notes.append(f"对齐 {offset} 长度校验未通过，已跳过")
            continue

        new_data = bytearray(padded)
        new_data[offset: offset + len(new_body)] = new_body
        result = (bytes(new_data)[: len(raw)], count)
        # r013：记录主替换实际使用的视图偏移——rescan 只扫该视图（见
        # _scan_leaks only_offset 注释）。
        used_offset = offset
        break

    if result is None:
        # r392（P0）：原样复制前先扫文本层——含明文就不再「复制+请人工确认」，
        # 直接判失败；无命中才放行（此时确实没有可识别信息）。
        leaks = _scan_leaks(raw, engine, cfg, mapping)
        if leaks:
            raise OleLeakError(
                "二进制 .doc 文本层仍含可识别敏感信息（%s），已拒绝产出。"
                "请改用 --use-com（本机 WPS/Word 转换）路径重跑" % "、".join(leaks))
        shutil.copyfile(src, dst)
        notes.append("未在二进制流中定位到可替换的敏感信息，且文本层扫描无命中，已原样复制")
        if _img_hits and not cfg.use_com:
            notes.append(
                f"含 {_img_hits} 处疑似内嵌图片（照片/扫描图）：.doc 二进制图片无法在等长"
                f"替换路径下安全脱敏，请对这些文件开启 --use-com（本机 WPS/Word 转换）重跑以脱敏图片")
        return 0, notes

    new_raw, count = result
    # r392（P0）：写盘前硬校验产物文本层——等长替换可能漏（识别遗漏、
    # 跨区段实体、快速保存旧流），残留明文即拒绝产出，杜绝二次泄露。
    # r013：只扫主替换用过的视图（used_offset）——主替换在第一个有命中
    # 的视图上做并 break，其余视图是同一字节的错位重读（未替换区），
    # rescan 全扫会把错位区的「实体」当泄漏、fail-closed 误杀（r013
    # 元数据「Administrator.Pc-202104231041」实测：offset=0 已替换、
    # offset=1 错位解读仍含源串）。
    leaks = _scan_leaks(new_raw, engine, cfg, mapping,
                        only_offset=used_offset)
    if leaks:
        raise OleLeakError(
            "替换后产物文本层仍含可识别敏感信息（%s），已拒绝产出。"
            "请改用 --use-com（本机 WPS/Word 转换）路径重跑" % "、".join(leaks))
    with open(dst, "wb") as fh:
        fh.write(new_raw)

    notes.append("二进制等长替换完成，务必按实测清单做解压/全文检索校验")
    if _img_hits and not cfg.use_com:
        notes.append(
            f"含 {_img_hits} 处疑似内嵌图片（照片/扫描图）：.doc 二进制图片无法在等长"
            f"替换路径下安全脱敏，请对这些文件开启 --use-com（本机 WPS/Word 转换）重跑以脱敏图片")
    return count, notes


def try_com_convert(src: str, dst_docx: str, log=None) -> bool:
    """
    用本机已装的 WPS / Word（COM）把 .doc 转成 .docx。

    r441：默认走**工具链 convert.py 互补合并的健壮路径**——worker 子进程 +
    超时 kill + 瞬态重试 + DispatchEx 独立实例（见 com_convert.py），
    杜绝损坏文件把主流程永久挂死。失败回退到本函数原「进程内 Dispatch」
    实现（兼容无子进程环境），再失败由调用方回退字节码替换。
    """
    if os.name != "nt":
        return False
    try:
        from . import com_convert

        ok, timed_out = com_convert.convert_one(
            src, dst_docx, kind="word", log=log)
        if ok:
            return True
        if timed_out:
            # r446 P1：超时说明 COM 打开该文件挂死——绝不能在主进程再开一次
            # 无超时的 Dispatch（同一挂死点会把 GUI 永久冻住）。直接回退到
            # 字节码等长替换路径，由调用方继续处理（可能不含图片，但保命）。
            if log:
                log("格式转换超时，跳过进程内重试，回退原格式处理")
            return False
        if log:
            log("健壮转换路径未成功，尝试进程内 COM 转换")
    except Exception as exc:
        if log:
            log(f"健壮转换路径不可用（{type(exc).__name__}: {exc}），回退进程内转换")

    # r537：pywin32 可用性由 convert_one_inprocess 内部自检（未装返回 False）
    # r537：进程内回退统一走 convert_one_inprocess（DispatchEx 独立实例）——
    # 原 Dispatch 裸循环用 KWPS 全局单例，大文件转换期间其他文件的回退
    # Dispatch 会互掐失败（王玉勇卷实测两个小 .doc 因此回退字节码路径）。
    try:
        from . import com_convert
        if com_convert.convert_one_inprocess(src, dst_docx, "word"):
            if log:
                log("COM 转换成功（进程内 DispatchEx）")
            return True
        return False
    except Exception as exc:
        if log:
            log(f"进程内 COM 转换失败：{type(exc).__name__}: {str(exc)[:120]}")
        return False


def try_com_convert_back(src_docx: str, dst_doc: str, log=None) -> bool:
    """把 docx 转回 .doc（仅在 --use-com 且需要保持原格式时调用）。

    r441：与 try_com_convert 同口径，优先 worker 子进程+超时+重试路径。
    """
    if os.name != "nt":
        return False
    try:
        from . import com_convert

        ok, timed_out = com_convert.convert_one(
            src_docx, dst_doc, kind="word-back", log=log)
        if ok or timed_out:  # r446：转回 .doc 超时同样不回退无超时进程内 COM
            return ok
    except Exception as exc:
        if log:
            log(f"转回 .doc 健壮路径不可用（{type(exc).__name__}），回退进程内转换")

    try:
        import win32com.client  # type: ignore
    except Exception:
        return False

    for prog_id in ("KWPS.Application", "Word.Application"):
        app = None
        try:
            app = win32com.client.Dispatch(prog_id)
            app.Visible = False
            app.DisplayAlerts = 0
            doc = app.Documents.Open(os.path.abspath(src_docx), ReadOnly=True)
            doc.SaveAs2(os.path.abspath(dst_doc), FileFormat=0)   # 0 = .doc
            doc.Close(False)
            return True
        except Exception as exc:
            if log:
                log(f"转回 .doc 失败（{prog_id}）：{exc}")
            continue
        finally:
            try:
                if app is not None:
                    app.Quit()
            except Exception:
                pass
    return False
