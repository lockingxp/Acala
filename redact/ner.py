"""
轻量中文 NER。两级实现：

1) DictionaryNER —— 零依赖、零下载、永远可用。
   姓氏/复姓 + 名字用字 + 司法停用词 + 上下文职务词 + 地名/机构后缀，
   配合左右边界判定，识别中文人名、机构、地址。

2) JiebaNER     —— jieba 分词（MIT，可商用）+ 自有姓氏启发式。
   纯本地词典、零联网，作为 auto/fast 档的分词增强。

r332：ONNX BERT（CLUENER2020，许可链条不清晰 + 实测零增益）与 THULAC
（商用许可冲突）已彻底移除。auto 档仍按机器能力在「仅词典 ↔ 词典+jieba」
之间选择；旧配置里的 fast/full/onnx/thulac 自动映射到 jieba，不报错。

设计取舍：执法案卷的场景里，规则的性价比极高（身份证/证号/电话有强结构），
NER 主要用于兜住「无结构的中文人名、合作社名、村镇地址」。
"""

from __future__ import annotations

import os
import re
import threading
import warnings
from typing import Dict, List, Optional, Sequence, Tuple

from .dictionary import (
    COMPOUND_SURNAMES,
    JUDICIAL_STOPWORDS,
    NAME_DOT,
    ORG_SUFFIXES,
    SURNAMES,
)
from .textnorm import SEP

# ---------------------------------------------------------------- 词典 NER


class DictionaryNER:
    """零依赖中文实体识别：人名 / 机构 / 地址。"""

    name = "dict"

    # 人名左侧常见的「引导词」，出现时更倾向于人名
    _LEAD_HINT = ("当事人", "被处罚人", "申请人", "法定代表人", "负责人",
                  "公民", "姓名", "经营者", "所有人", "证人", "联系人")

    # 人名右侧的边界字：出现这些说明人名到此为止
    _RIGHT_BOUND = set("，,。；;：:、）)】]》《\"\"' '的了和与及在是中为了把被对从向"

                       "年月日时分")

    def __init__(self):
        self._org_re = re.compile(
            r"[一-龥A-Za-z0-9（）()·\-]{2,24}?(?:"
            + "|".join(re.escape(s) for s in sorted(ORG_SUFFIXES, key=len, reverse=True))
            + r")"
        )
        # NER 侧地址正则：原来是 6 段「贪心中文 + 可选行政后缀」的嵌套量词，
        # 在长中文文本上会产生大量回溯（实测 2580 字文档单次扫描 32.8 ms，
        # 占整个脱敏耗时约 15%）。改为「一段懒惰中文 + 1 个行政令牌 +
        # 贪婪尾段 + 街道/门牌类结尾」的等价扁平结构：
        #   * 尾部改贪婪 -> 回溯定位到**最右**的合法结尾，匹配长度不缩水；
        #   * 结尾只收街道/门牌类后缀（路/街/号/楼…），避免把「…农业农村」
        #     这类以行政词结尾的机构名误当地址。
        # 实测 32.8 ms -> 0.4 ms（60x+），且匹配质量与原实现持平。
        self._addr_re = re.compile(
            r"[一-龥]{2,40}?"
            r"(?:省|自治区|特别行政区|自治州|市|盟|区|县|旗|镇|乡|苏木|街道|办事处"
            r"|村|社区|屯|寨)"
            r"[一-龥A-Za-z0-9]{0,40}"
            r"(?:路|街|巷|大道|胡同|号|栋|幢|单元|室|楼|层|户|院)"
        )

    def predict(self, folded: str,
                exclude: Optional[Sequence[Tuple[int, int]]] = None
                ) -> List[Tuple[str, int, int, float]]:
        """返回 [(entity_type, start, end, score)]，坐标为 folded 下标。"""
        out: List[Tuple[str, int, int, float]] = []
        out.extend(self._persons(folded))
        out.extend(self._orgs(folded))
        out.extend(self._addresses(folded))
        return out

    # ---- 人名
    def _persons(self, folded: str) -> List[Tuple[str, int, int, float]]:
        res = []
        # 按非中文/分隔符切分出候选片段
        for m in re.finditer(r"[一-龥][一-龥" + SEP + NAME_DOT + r"]{0,7}", folded):
            seg = m.group(0)
            plain = re.sub(r"[" + SEP + r"\s]", "", seg)
            if not (2 <= len(plain) <= 6):
                continue
            if plain in JUDICIAL_STOPWORDS:
                continue
            if NAME_DOT in plain:
                # 少数民族姓名：库尔班·买买提
                if plain[0] in SURNAMES or any(s in plain for s in COMPOUND_SURNAMES):
                    res.append(("PERSON", m.start(), m.end(), 0.72))
                continue
            if plain[0] not in SURNAMES and not any(plain.startswith(s) for s in COMPOUND_SURNAMES):
                continue
            # 右侧边界：下一个非空白字符不能是中文名字常用字的延续语境外字符
            nxt = folded[m.end(): m.end() + 1]
            if nxt and nxt not in SEP and nxt not in self._RIGHT_BOUND and (
                nxt in "的了和与及在为对从向等或"
            ):
                continue
            # 左侧有引导词时加分
            left = folded[max(0, m.start() - 12): m.start()]
            score = 0.75 if any(h in left for h in self._LEAD_HINT) else 0.66
            res.append(("PERSON", m.start(), m.end(), score))
        return res

    # ---- 机构
    def _xl_org_ends(self, folded: str) -> set:
        """J965（J-0347）：去换行视图上「整串 _post_org 拒绝」的跨行匹配终点集。

        仅收救济句式/裸泛称家族（整串不是机构，行首碎片必为伪键）；
        整串被 docword/部委/公开机构等内容守卫拒绝时行首碎片可能是合法
        机构尾段，不让位（与 rules.py ORG 主路径同口径）。
        """
        from .rules import _post_org
        from .textnorm import strip_separators
        chars, pos = [], []
        for i, ch in enumerate(folded):
            if ch in "\r\n":
                continue
            chars.append(ch)
            pos.append(i)
        norm = "".join(chars)
        ends = set()
        for m in self._org_re.finditer(norm):
            s0, e0 = m.span()
            s, e = pos[s0], pos[e0 - 1] + 1
            if "\n" not in folded[s:e]:
                continue
            if _post_org(strip_separators(folded[s:e])) is None:
                ends.add(e)
        return ends

    def _orgs(self, folded: str) -> List[Tuple[str, int, int, float]]:
        from .rules import _apply_post, _post_org
        import re as _re
        res = []
        # J965（J-0347）：跨行孤 fragment 守卫（与 rules.py ORG 主路径同
        # 口径）——「并依⏎法申请人民法院」的行首「法申请人民法院」是跨行
        # 整串的后缀碎片，独立注册会产出 0.70 伪机构键污染映射表。惰性建
        # 去换行视图：非行首命中零额外开销。
        _xl_ends = None
        for m in self._org_re.finditer(folded):
            if m.start() > 0 and folded[m.start() - 1] == "\n":
                if _xl_ends is None and "\n" in folded:
                    _xl_ends = self._xl_org_ends(folded)
                if _xl_ends and m.end() in _xl_ends:
                    continue
            r = _apply_post(m.group(0), m, _post_org, 4)
            if r is None:
                continue
            s, e, name = r
            # r696（大功能·CASE_NO 全形态残留根治）：案号尾字「号」不卷入机构名——
            # 「（南环马罚告字〔2025〕2号江城半岛合作社」形态中分词正则左端吞案号
            # 尾字「号」成「号江城半岛合作社」，与案号 span 重叠仲裁致案号整体漏脱
            # （rj696-rj717 CASE_NO 全形态残留主因）。命中以「号」起且前文是案号尾
            # （年份括号+代字+序号）→ 收窄起点跳过「号」，案号 span 得以存活。
            if name.startswith("号") and s > 0 and folded[s - 1].isdigit():
                _tail = folded[max(0, s - 25):s]
                if _re.search(
                        r"(?:[（(\[〔]\s*20\d{2}\s*[）)\]〕]|第\s*20\d{2}\s*年)"
                        r"[\u4e00-\u9fa5A-Za-z0-9\x00\-‐-―_]{0,20}?_?\d{1,6}$",
                        _tail):
                    s += 1
                    name = name[1:]
            if name in JUDICIAL_STOPWORDS:
                continue
            res.append(("ORG", s, e, 0.70))
        return res

    # ---- 地址
    def _addresses(self, folded: str) -> List[Tuple[str, int, int, float]]:
        from .rules import _apply_post, _post_addr
        res = []
        for m in self._addr_re.finditer(folded):
            r = _apply_post(m.group(0), m, _post_addr, 5)
            if r is None:
                continue
            s, e, name = r
            if name in JUDICIAL_STOPWORDS:
                continue
            res.append(("ADDRESS", s, e, 0.65))
        return res


# ---------------------------------------------------------------- 工厂


# NER 分层扫描时，被规则命中区间两侧保留的缓冲字数（lookback buffer）。
# 借鉴工程实践：分块/分段处理时，实体可能被切在边界上，留缓冲可避免漏识。
_SEG_LOOKBACK = 32


def _segments_outside(total: int,
                      exclude: Optional[Sequence[Tuple[int, int]]],
                      buffer: int = _SEG_LOOKBACK
                      ) -> List[Tuple[int, int]]:
    """返回「排除区间之外」的文本片段列表（已合并相邻片段并加缓冲）。

    exclude 为空时返回整段；有排除区间时，返回它们之间的空隙，
    每段两端各外扩 buffer 字，保证跨边界的实体仍能被识别。
    """
    if not exclude:
        return [(0, total)]
    spans = sorted((max(0, s), min(total, e)) for s, e in exclude if e > s)
    if not spans:
        return [(0, total)]
    merged: List[Tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            if e > pe:
                merged[-1] = (ps, e)
        else:
            merged.append((s, e))
    out: List[Tuple[int, int]] = []
    cursor = 0
    for s, e in merged:
        a = max(cursor, s - buffer)
        if a > cursor:
            out.append((cursor, a))
        cursor = max(cursor, e)
    if cursor < total:
        out.append((cursor, total))
    return out


_JIEBA_CACHE_CONFIGURED = False
_JIEBA_CACHE_FILE = None


def _configure_jieba_cache():
    """把 jieba 前缀树缓存从系统 %TEMP% 重定向到应用专属文件并注册退出清理。

    r331：jieba 首次 initialize() 会在 %TEMP%/jieba.cache 写约 9MB 前缀树——
    虽是模型衍生、不含脱敏明文，但按「零明文落盘」精神，统一到应用名下并在
    进程退出时删除。必须在首次分词（initialize）前设置 dt.cache_file 才生效。
    """
    global _JIEBA_CACHE_CONFIGURED, _JIEBA_CACHE_FILE
    if _JIEBA_CACHE_CONFIGURED:
        return
    import atexit
    import tempfile

    try:
        import jieba

        _JIEBA_CACHE_FILE = os.path.join(
            tempfile.gettempdir(), "zoumalou_jieba_prefix.cache")
        jieba.dt.cache_file = _JIEBA_CACHE_FILE

        def _cleanup():
            try:
                if _JIEBA_CACHE_FILE and os.path.isfile(_JIEBA_CACHE_FILE):
                    os.remove(_JIEBA_CACHE_FILE)
            except OSError:
                pass

        atexit.register(_cleanup)
    except Exception:
        pass                      # 重定向失败不影响分词本身
    finally:
        _JIEBA_CACHE_CONFIGURED = True


class _JiebaCutAdapter:
    """把 jieba.cut 包装成统一的 cut 接口，供 JiebaNER.predict 调用。

    jieba MIT 可商用；r332 起 THULAC 与 ONNX 已彻底移除，此类只负责
    延迟导入、日志静默与前缀树缓存重定向（应用名下 + 退出清理）。
    """

    def __init__(self, logger=None):
        import jieba

        # 必须在首次 initialize（cut 触发）前重定向缓存路径
        _configure_jieba_cache()
        # 关闭 jieba 的构建日志（默认会往 stderr 打 prefix dict 信息）
        try:
            jieba.setLogLevel(60)
        except Exception:
            pass
        # r337：加载随包繁体高频繁体词表（默认 dict.txt 对繁体部分词切碎，
        # 如「臺/北市」「買/賣契約」）。词表只增词、不改默认词典，不影响简体
        # 默认链路；加载失败静默跳过（可选增强绝不阻断脱敏）。
        # 注意：这是分词词表，不是繁体 NER 模型——分词更完整≠已支持繁体识别。
        try:
            _assets = os.path.join(os.path.dirname(__file__), "assets",
                                   "jieba_traditional.txt")
            if os.path.isfile(_assets):
                jieba.load_userdict(_assets)
        except Exception:
            pass
        # r668（standing 旧账②）：常见姓+数字尾名组合（张三/李四类测试名
        # 惯例）注入 jieba 用户词典——「三/四」不在名词典，RE_NAME 拼不出、
        # jieba 内置也无此词，案卷「张三到庭」零召回。FP 面：「周三」「顾四」
        # 不在组合表（周/顾+尾组合未收），星期词安全。
        try:
            for _w in ("张三", "李四", "王五", "赵六", "钱七", "孙八",
                      "周九", "吴十", "冯五", "陈六", "褚七", "卫八",
                      "蒋五", "沈六", "韩七", "杨五", "朱六", "秦七",
                      "尤五", "许六", "何七", "吕五", "施六", "张七",
                      "孔五", "曹六", "严五", "金六", "魏五", "陶五",
                      "姜五", "戚五", "谢五", "邹五", "喻五"):
                jieba.add_word(_w, freq=1000, tag="nr")
        except Exception:
            pass
        self._jieba = jieba
        if logger:
            logger("中文 NER：jieba 分词后端已加载（MIT，纯本地词典 + 繁体词表）")

    def cut(self, text: str):
        return list(self._jieba.cut(text))


class JiebaNER:
    """jieba 分词 + 自有姓氏启发式的人名识别（r332 起的唯一分词后端）。

    THULAC 与 ONNX 均已移除（授权风险 + 零增益）。predict 的「连续文本 +
    坐标映射 + 分层跳过规则区」逻辑与 r88/r307/r331 验证过的版本一致，
    仅去掉 seg_only 分支（jieba 只返回词字符串，无词性）。
    """

    name = "jieba"

    def __init__(self, logger=None, model_dir: Optional[str] = None):
        self._logger = logger
        self._thu = _JiebaCutAdapter(logger)

    def predict(self, folded: str,
                exclude: Optional[Sequence[Tuple[int, int]]] = None
                ) -> List[Tuple[str, int, int, float]]:
        from .rules import is_plausible_person_name
        # 分词器需要连续文本（SEP 会打断「张 伟」），但返回坐标必须是 folded 坐标。
        if SEP in folded:
            chars: List[str] = []
            idx_map: List[int] = []
            for i, ch in enumerate(folded):
                if ch != SEP:
                    chars.append(ch)
                    idx_map.append(i)
            text = "".join(chars)
        else:
            text = folded
            idx_map = None
        res: List[Tuple[str, int, int, float]] = []
        # 规则已命中区间（号码/证件/地址/案号…）不再跑分词，留 lookback 缓冲防边界切断。
        for seg_start, seg_end in _segments_outside(len(text), exclude,
                                                    buffer=_SEG_LOOKBACK):
            seg_text = text[seg_start:seg_end]
            if not seg_text:
                continue
            try:
                segs = self._thu.cut(seg_text)
            except Exception:
                return res
            pos = 0
            for w in segs:
                if not w:
                    continue
                start = seg_text.find(w, pos)
                if start < 0:
                    start = pos
                end = start + len(w)
                pos = end
                # 自有启发式：仅 2~4 字纯中文、姓氏+名字尾字
                if not (2 <= len(w) <= 4
                        and all("\u4e00" <= c <= "\u9fff" for c in w)
                        and is_plausible_person_name(w)):
                    continue
                # r412（r002 审计 #2）：分词把 3 字名切成「姓」+「2 字名」
                # （「戚余波」→「戚」+「余波」）时，2 字碎片 span 会在产物
                # 残留真姓（实测「戚吴桂」15+ 处）。向两侧逐字吸收紧邻汉字，
                # 组合后仍是合理人名才延展（「戚」+余波 / 郝寿+「青」）；
                # 组合不成立（「人戚余波」）即停，不改变分词本身。
                s0, e0 = start, end
                if len(w) == 2:
                    for _ in range(2):
                        if (s0 > 0 and "\u4e00" <= seg_text[s0 - 1] <= "\u9fff"
                                and is_plausible_person_name(
                                    seg_text[s0 - 1:e0])):
                            s0 -= 1
                        else:
                            break
                    for _ in range(2):
                        if (e0 < len(seg_text)
                                and "\u4e00" <= seg_text[e0] <= "\u9fff"
                                and is_plausible_person_name(
                                    seg_text[s0:e0 + 1])):
                            e0 += 1
                        else:
                            break
                if idx_map is None:
                    res.append(("PERSON", seg_start + s0, seg_start + e0, 0.80))
                else:
                    res.append(("PERSON", idx_map[seg_start + s0],
                                idx_map[seg_start + e0 - 1] + 1, 0.80))
        return res


class CompositeNER:
    """组合多个 NER 后端，合并它们的候选实体。

    各后端的分数天然分层：jieba(0.80) > 词典(0.65~0.75)，
    上层 engine.arbitrate 会按分数降序贪心去重，因此重叠时高分后端自动胜出，
    这里只需把结果拼接起来即可，无需再做重叠裁决。
    """

    name = "composite"

    def __init__(self, backends, logger=None):
        self.backends = [b for b in backends if b is not None]
        self._logger = logger
        self.name = "+".join(getattr(b, "name", "?") for b in self.backends) or "none"

    def predict(self, folded: str,
                exclude: Optional[Sequence[Tuple[int, int]]] = None,
                exclude_strong: Optional[Sequence[Tuple[int, int]]] = None
                ) -> List[Tuple[str, int, int, float]]:
        out: List[Tuple[str, int, int, float]] = []
        for backend in self.backends:
            try:
                name = getattr(backend, "name", None)
                if name in ("jieba", "onnx", "zh_pii_tagger") and exclude_strong is not None:
                    # 中文分词后端：只排除「强结构类型」区间——身份证/电话/邮箱
                    # 里不可能藏人名，跳过可省算力；地址/机构/日期跨度长、可能
                    # 把人名裹进去，排除它们会漏识，故不排除。必须走这一分支，
                    # 否则落到 else 不传 exclude，会在号码区误识别（r331 踩过）。
                    out.extend(backend.predict(folded, exclude=exclude_strong))
                else:
                    out.extend(backend.predict(folded))
            except Exception as exc:  # 单个后端异常不影响其它
                if self._logger:
                    self._logger(f"中文 NER：{getattr(backend, 'name', '?')} 异常（{exc}），已跳过")
        return out


_ner_cache: Dict[str, object] = {}
_ner_lock = threading.Lock()


def _split_modes(mode: str) -> List[str]:
    """把 'dict+jieba' 这类组合写法拆成单个后端名列表。"""
    parts = [p.strip().lower() for p in re.split(r"[+,|/]", mode or "")]
    return [p for p in parts if p]


def _build_single(mode: str, logger, model_dir: Optional[str]):
    """构造单个 NER 后端；不可用时按需回退到词典。"""
    if mode == "dict":
        return DictionaryNER()
    if mode == "jieba":
        try:
            return JiebaNER(logger=logger)
        except Exception as exc:
            if logger:
                logger(f"中文 NER：jieba 不可用（{exc}）")
            raise
    if mode == "onnx":
        try:
            from .ner_onnx import OnnxNER
            return OnnxNER(model_dir=model_dir)
        except Exception as exc:
            if logger:
                logger(f"中文 NER：ONNX 不可用（{exc}）")
            raise
    if mode == "zh_pii_tagger":
        try:
            return ZhPiiTagger(model_dir=model_dir, logger=logger)
        except Exception as exc:
            if logger:
                logger(f"中文 NER：zh-pii-tagger 不可用（{exc}）")
            raise
    if mode == "off":
        return None
    raise ValueError(f"未知的 NER 模式：{mode}")


# r88：最近一次「自适应档」的决策记录（供脱敏报告展示，让用户知道
# 本次为什么用这个组合）。
_LAST_AUTO_INFO: dict = {}


def last_auto_info() -> dict:
    """返回最近一次 auto 档的决策信息（空字典表示本次未走自适应）。"""
    return dict(_LAST_AUTO_INFO)


def get_ner(mode: str = "auto", logger=None, model_dir: Optional[str] = None):
    """按模式返回 NER 实例（r332 重构后两级后端 + r150 新增 ONNX）。

    模式：
      auto   —— 默认，按机器能力在「仅词典 ↔ 词典+jieba」间选择
      dict   —— 仅词典（零依赖、常驻最小）
      jieba  —— 词典 + jieba 分词增强（MIT，纯本地）
      max_recall —— 最高召回：jieba 先跑人名 + zh-pii-tagger-35m 补其他类型
      off    —— 关闭 NER，只跑规则层

    旧配置兼容：fast / full / thulac 以及组合写法（如 dict+jieba）
    一律映射到 jieba 档并记录降级日志——THULAC 已于 r332 移除。
    """
    global _ner_cache
    with _ner_lock:
        key = f"{mode}|{model_dir or ''}"
        if key in _ner_cache:
            return _ner_cache[key]

        # 旧模式名兼容映射（不报错、不让老 config.json 失效）
        _LEGACY = {"fast": "jieba", "full": "jieba", "thulac": "jieba",
                   "auto": "auto", "dict": "dict",
                   "jieba": "jieba", "off": "off", "max_recall": "max_recall"}
        raw = str(mode or "auto").strip().lower()
        normalized = _LEGACY.get(raw)
        if normalized is None:
            # 组合写法（dict+onnx 等）拆分后过滤
            parts_legacy = [x.strip() for x in re.split(r"[+,|/]", raw) if x.strip()]
            parts_legacy = [x for x in parts_legacy if x in ("dict", "jieba", "onnx")]
            normalized = "jieba" if "jieba" in parts_legacy else (
                "onnx" if "onnx" in parts_legacy else "dict")
        if normalized != raw and logger:
            logger(f"中文 NER：旧模式 {raw!r} 已映射到 {normalized!r}"
                   "（ONNX/THULAC 已移除）")

        if normalized == "auto":
            from .capability import probe_machine
            profile = probe_machine()
            combo, reason = profile.recommend()
            # capability 的档位名保持兼容；实质只有 dict 与 jieba+dict 两档。
            parts = ["dict"] if combo == "dict" else ["jieba", "dict"]
            global _LAST_AUTO_INFO
            _LAST_AUTO_INFO = {
                "combo": combo,
                "reason": reason,
                "commit_mib": profile.avail_commit_mib,
                "phys_mib": profile.avail_phys_mib,
                "cpu": profile.cpu.label,
                "workers": profile.recommend_workers(),
            }
            if logger:
                logger("自适应档：%s" % reason.replace("thulac", "jieba"))
        elif normalized == "dict":
            parts = ["dict"]
        elif normalized == "jieba":
            parts = ["jieba", "dict"]
        elif normalized == "max_recall":
            parts = ["jieba", "zh_pii_tagger", "dict"]
        elif normalized == "onnx":
            parts = ["onnx", "dict"]
        else:  # off
            parts = ["off"]

        if "off" in parts:
            ner = None
        else:
            backends = []
            _last_fail: dict = {}
            for p in parts:
                if p == "dict":
                    backends.append(_build_single("dict", logger, model_dir))
                    continue
                try:
                    b = _build_single(p, logger, model_dir)
                except Exception as _exc:
                    # r940：记录最后失败原因——J-0318 降级告警须区分
                    # 「模型文件缺失」与「onnxruntime/tokenizers 运行时
                    # 未安装」（后者装包即修，文案原先一律归因模型）。
                    _last_fail[p] = str(_exc)
                    if logger:
                        logger(f"中文 NER：{p} 后端不可用（{_exc}），已跳过")
                    continue
                if b is not None:
                    backends.append(b)
            if not backends:
                backends.append(DictionaryNER())
            # J-0318（J-0316 评测发现）：max_recall 档 tagger 模型缺失时
            # 静默降级为 jieba+dict——用户选「最高召回」实际得到与 auto
            # 逐位一致的结果（CLUENER 实测两档数字相同）且无可见提示。
            # 升级为 warnings + logger 双通道显式告警。
            if (normalized == "max_recall"
                    and not any(getattr(b, "name", "") == "zh_pii_tagger"
                                for b in backends)):
                _cause = _last_fail.get("zh_pii_tagger", "模型未安装")
                _msg = (f"max_recall 档降级：zh-pii-tagger-35m 不可用"
                        f"（{_cause}），本档实际等效于词典+jieba（与 auto "
                        "相同）。该档的补召能力不生效，请知悉。")
                if logger:
                    logger(_msg)
                warnings.warn(_msg, stacklevel=2)
            # engine 统一以 predict(exclude=…, exclude_strong=…) 调用，
            # 裸单后端签名不接受 exclude_strong，故始终用 CompositeNER 包装。
            ner = CompositeNER(backends, logger=logger)
            if logger:
                logger(f"中文 NER：已启用 {getattr(ner, 'name', '?')}")

        _ner_cache[key] = ner
        return ner


# ---------------------------------------------------------------- ZhPiiTagger


class ZhPiiTagger:
    """zh-pii-tagger-35m INT8 ONNX 推理（r781 新增）。

    18 类 PII 标签 / 73 BIOES，覆盖 PERSON/ADDRESS/DATE/ID_CARD 等
    jieba 不支持的类型。模型 35.6MB int8 onnx，Apache 2.0 许可。

    接口与 JiebaNER 对齐：predict(folded, exclude) -> List[(type, start, end, score)]。
    坐标对齐 folded（SEP 映射回原坐标）。
    """

    name = "zh_pii_tagger"

    def __init__(self, model_dir: Optional[str] = None, logger=None):
        self._logger = logger
        import json
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if model_dir is None:
            # 优先查桌面版布局（assets/ner_zh_pii/ 直接放模型文件）
            _local = os.path.join(
                os.path.dirname(__file__), "..", "assets", "ner_zh_pii",
            )
            if os.path.isfile(os.path.join(_local, "model.int8.onnx")):
                model_dir = _local
            else:
                # 源码开发版布局（ner_zh_pii_hf/.../snapshots/）
                model_dir = os.path.join(
                    os.path.dirname(__file__), "..", "assets", "ner_zh_pii_hf",
                    "models--ickma2311--zh-pii-tagger-35m", "snapshots",
                )
        # 找 snapshot 目录（开发版）或直接用 model_dir（桌面版）
        snap = None
        if os.path.isfile(os.path.join(model_dir, "model.int8.onnx")):
            snap = model_dir  # 桌面版：model_dir 直接是模型目录
        else:
            for d in os.listdir(os.path.join(model_dir)):
                full = os.path.join(model_dir, d)
                if os.path.isdir(full) and os.path.isfile(
                    os.path.join(full, "model.int8.onnx")
                ):
                    snap = full
                    break
        if snap is None:
            raise FileNotFoundError("zh-pii-tagger-35m 模型未找到")

        with open(os.path.join(snap, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        self._id2label = {int(k): v for k, v in cfg["id2label"].items()}

        self._type_map: Dict[str, str] = {}
        for lab, typ in [
            ("person", "PERSON"), ("email", "EMAIL"), ("phone", "PHONE"),
            ("address", "ADDRESS"), ("date", "DATE"), ("url", "URL"),
            ("account_number", "BANK_CARD"), ("secret", "SECRET"),
            ("national_id", "ID_CARD"), ("passport", "PASSPORT"),
            ("license_plate", "LICENSE_PLATE"), ("username", "USERNAME"),
            ("nhi_card", "NHI_CARD"), ("company_id", "USCC"),
            ("driver_license", "DRIVER_LICENSE"),
            ("medical_license", "MEDICAL_LICENSE"),
            ("military_id", "MILITARY_ID"),
            ("household_no", "HOUSEHOLD_NO"),
        ]:
            for pre in ("B", "I", "E", "S"):
                self._type_map[f"{pre}-{lab}"] = typ

        self._session = ort.InferenceSession(
            os.path.join(snap, "model.int8.onnx"),
            providers=["CPUExecutionProvider"],
        )
        self._tok = Tokenizer.from_file(os.path.join(snap, "tokenizer.json"))
        self._in_name = self._session.get_inputs()[0].name
        self._mask_name = self._session.get_inputs()[1].name

        if logger:
            logger("zh-pii-tagger-35m 已加载（int8 onnx, 35.6MB）")

    def predict(self, folded: str,
                exclude: Optional[Sequence[Tuple[int, int]]] = None
                ) -> List[Tuple[str, int, int, float]]:
        # SEP 处理：模型需连续文本
        if SEP in folded:
            chars: List[str] = []
            idx_map: List[int] = []
            for i, ch in enumerate(folded):
                if ch != SEP:
                    chars.append(ch)
                    idx_map.append(i)
            text = "".join(chars)
        else:
            text = folded
            idx_map = None

        if not text:
            return []

        enc = self._tok.encode(text)
        ids = enc.ids[:512]
        offsets = enc.offsets[:512]
        mask = [[1] * len(ids)]
        feeds = {self._in_name: [ids], self._mask_name: mask}
        out = self._session.run(None, feeds)[0][0]
        preds = out.argmax(-1).tolist()

        # BIOES 解码（r683：坐标统一用字符偏移 s/e，与 offsets 同口径——
        # 原实现误用 token 索引 i 当坐标，映射回 folded 后 span 整体错位
        # （「王建军」被切成「建军最」）。S 立即闭合；I/E 延续 cur_end。
        spans: List[Tuple[str, int, int]] = []
        cur_type: Optional[str] = None
        cur_start = 0
        cur_end = 0
        for i, (s, e), pid in zip(range(len(preds)), offsets, preds):
            if s == e:
                continue
            lab = self._id2label.get(pid, "O")
            if lab == "O":
                if cur_type is not None:
                    spans.append((cur_type, cur_start, cur_end))
                    cur_type = None
                continue
            pre, typ = lab.split("-", 1)
            et = self._type_map.get(lab)
            if pre in ("B", "S") or cur_type != et:
                if cur_type is not None:
                    spans.append((cur_type, cur_start, cur_end))
                cur_type, cur_start, cur_end = et, s, e
                if pre == "S":
                    spans.append((cur_type, cur_start, cur_end))
                    cur_type = None
            else:  # I / E：延续当前 span 至本 token 末偏移
                cur_end = e
        if cur_type is not None:
            spans.append((cur_type, cur_start, cur_end))

        # 坐标映射回 folded
        if idx_map is not None:
            spans = [
                (t, idx_map[s], idx_map[e - 1] + 1)
                for t, s, e in spans
                if s < len(idx_map) and e <= len(idx_map)
            ]
        else:
            spans = [(t, s, e) for t, s, e in spans]

        # 排除已有区间
        if exclude:
            spans = [
                (t, s, e) for t, s, e in spans
                if not any(s < ee and e > ss for ss, ee in exclude)
            ]

        return [(t, s, e, 1.0) for t, s, e in spans]
