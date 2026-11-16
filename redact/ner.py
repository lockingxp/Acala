"""
轻量中文 NER。两级实现：

1) DictionaryNER  —— 零依赖、零下载、永远可用。
   姓氏/复姓 + 名字用字 + 司法停用词 + 上下文职务词 + 地名/机构后缀，
   配合左右边界判定，识别中文人名、机构、地址。

2) OnnxBertNER    —— 可选增强。首次使用时按需下载 ONNX 模型
   （默认走国内镜像），用 onnxruntime 推理，BIO 解码。
   模型不内置在 exe 里，避免体积膨胀；下载失败自动回退到 DictionaryNER。

设计取舍：执法案卷的场景里，规则的性价比极高（身份证/证号/电话有强结构），
NER 主要用于兜住「无结构的中文人名、合作社名、村镇地址」。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import urllib.request
from typing import Dict, List, Optional, Tuple

from .dictionary import (
    ADDR_SUFFIX_RE,
    COMPOUND_SURNAMES,
    GIVEN_CHARS_1,
    JUDICIAL_STOPWORDS,
    NAME_DOT,
    ORG_SUFFIXES,
    POSITION_WORDS,
    SURNAMES,
)
from .textnorm import SEP, is_blank

# ---------------------------------------------------------------- 模型路径

HF_ENDPOINT = os.environ.get("REDACT_HF_ENDPOINT", "https://hf-mirror.com")
NER_REPO = "uer/roberta-base-finetuned-cluener2020-chinese"
NER_FILES = {
    "model": "onnx/model.onnx",
    "vocab": "vocab.txt",
    "config": "config.json",
}
CLUENER_MAP = {
    "name": "PERSON",
    "address": "ADDRESS",
    "company": "ORG",
    "organization": "ORG",
    "government": "ORG",
    "position": "OFFICER_NAME",
}

# ---------------------------------------------------------------- 标签映射可观测性
# r284 / Z-0028：标签映射此前是**完全静默**的——
#   · 建标签集时若 config.json 存在，用其 id2label 整体覆盖默认标签集，
#     读取失败走 except Exception: pass 静默吞掉；
#   · 解码时 CLUENER_MAP.get(ent) 映射不到就丢弃该 span，无任何告警。
# 于是「模型标签体系一变」（例如上游换成 CoNLL 的 PER/LOC/ORG）会导致
# **NER 层零产出而报告看不出任何异常**，用户只会以为「这台机器没识别出
# 任何人名」——属静默质量退化（fail-open），与 r239 的推理异常降级同类。
#
# 此处只记**数量与固定文案**，绝不记录原文、假名、异常详情或模型标签原文。
# 正常路径下两个计数恒为 0，报告与产物字节不变。
_LABEL_MAP_DEGRADED = 0      # 标签体系不可用（建表时校验失败）的次数
_LABEL_UNMAPPED_SPANS = 0    # 模型识别出但 CLUENER_MAP 无对应键、被丢弃的 span 数


def label_map_degraded() -> int:
    """NER 标签映射失效的降级次数（r284）。

    >0 意味着模型标签体系与本工程的映射表对不上，NER 识别结果不可信，
    报告须显式提示用户复核。
    """
    return _LABEL_MAP_DEGRADED


def label_unmapped_spans() -> int:
    """模型识别出但无对应实体类型、被丢弃的 span 总数（r284）。

    >0 说明模型确实在输出实体，但标签名不在 CLUENER_MAP 里——
    与「模型没识别出」是两回事，报告里分开呈现以便定位。
    """
    return _LABEL_UNMAPPED_SPANS


def reset_label_map_stats() -> None:
    """清零标签映射计数（每次批处理开始时调用）。"""
    global _LABEL_MAP_DEGRADED, _LABEL_UNMAPPED_SPANS
    _LABEL_MAP_DEGRADED = 0
    _LABEL_UNMAPPED_SPANS = 0


def default_model_dir() -> str:
    """模型落盘目录：优先 exe 同级 models/，其次 _internal/models，否则 %LOCALAPPDATA%。

    打包后 models/ 下按子目录组织（如 models/cluener_onnx/），
    这里会自动向下找到真正含有 model.onnx 的那一层。

    r87：源码运行（未打包）时补上**工程根 models/** 候选。此前源码模式
    只认 %LOCALAPPDATA%\\RedactionTool\\models，导致工程里明明带着
    models/cluener_onnx/（含 model.onnx + model_quant.onnx + vocab.txt），
    ONNX 后端却报「本地未找到 ONNX 模型」并**静默降级到词典**——用户以为
    在用最高召回档（--ner full / onnx），实际根本没加载 ONNX。候选顺序：
    REDACT_MODEL_DIR > 打包态 exe 同级 > 源码态工程根 > %LOCALAPPDATA%。
    """
    base = os.environ.get("REDACT_MODEL_DIR")
    if base:
        return _resolve_model_dir(base)
    if getattr(__import__("sys"), "frozen", False):  # PyInstaller 打包后
        _sys = __import__("sys")
        exe_dir = os.path.dirname(_sys.executable)
        for cand in (os.path.join(exe_dir, "models"),
                     os.path.join(exe_dir, "_internal", "models")):
            if os.path.isdir(cand):
                return _resolve_model_dir(cand)
        return os.path.join(exe_dir, "models")
    # 源码态：先看工程根的 models/（随仓库自带模型），再看用户安装目录
    proj_models = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")
    if os.path.isdir(proj_models):
        resolved = _resolve_model_dir(proj_models)
        if os.path.isfile(os.path.join(resolved, "model.onnx")):
            return resolved
    return _resolve_model_dir(os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
        "RedactionTool",
        "models",
    ))


def _resolve_model_dir(base: str) -> str:
    """在 base 下找到含 model.onnx 的目录；base 本身含模型则直接返回。"""
    if os.path.isfile(os.path.join(base, "model.onnx")):
        return base
    # 向下最多找两层（models/cluener_onnx/model.onnx）
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return base
    for name in entries:
        sub = os.path.join(base, name)
        if os.path.isdir(sub) and os.path.isfile(os.path.join(sub, "model.onnx")):
            return sub
    for name in entries:
        sub = os.path.join(base, name)
        if not os.path.isdir(sub):
            continue
        try:
            for sub2_name in sorted(os.listdir(sub)):
                sub2 = os.path.join(sub, sub2_name)
                if os.path.isdir(sub2) and os.path.isfile(os.path.join(sub2, "model.onnx")):
                    return sub2
        except OSError:
            continue
    return base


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
    def _orgs(self, folded: str) -> List[Tuple[str, int, int, float]]:
        from .rules import _apply_post, _post_org
        res = []
        for m in self._org_re.finditer(folded):
            r = _apply_post(m.group(0), m, _post_org, 4)
            if r is None:
                continue
            s, e, name = r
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


# ---------------------------------------------------------------- ONNX BERT NER


def _chunk_fully_covered(start: int, end: int,
                         exclude: Sequence[Tuple[int, int]]) -> bool:
    """判断 [start, end) 是否整体落在某个排除区间内。"""
    for s, e in exclude:
        if s <= start and end <= e:
            return True
    return False


class _WordPiece:
    """极简 WordPiece 分词器，只需要 vocab.txt，不依赖 transformers。

    必须与 BERT 中文分词保持一致，否则模型输入全错：
      1) 基础切分：汉字/假名/韩文逐字成词，标点独立成词，连续的字母数字成词，
         空白作分隔；
      2) WordPiece：每个词内部做「贪心最长匹配」，匹配不到的前缀用 ## 标记，
         整词都不匹配则退化为 [UNK]。
    """

    # 需要逐字成词的字符区间（码点判断，避免源码里的区间字面量被误解析）
    _CJK_RANGES = (
        (0x3400, 0x4DBF),   # 扩展 A
        (0x4E00, 0x9FFF),   # 基本汉字
        (0xF900, 0xFAFF),   # 兼容汉字
        (0x3040, 0x309F),   # 假名
        (0x30A0, 0x30FF),   # 假名补充
        (0x3130, 0x318F),   # 谚文兼容字母
        (0xAC00, 0xD7AF),   # 谚文音节
        (0xFF00, 0xFFEF),   # 全角字符
        (0x3000, 0x303F),   # CJK 标点
    )
    _PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")

    def __init__(self, vocab_path: str):
        self.vocab: Dict[str, int] = {}
        with open(vocab_path, "r", encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                tok = line.rstrip("\n")
                if tok:
                    self.vocab[tok] = i

    def _is_cjk(self, ch: str) -> bool:
        cp = ord(ch)
        for lo, hi in self._CJK_RANGES:
            if lo <= cp <= hi:
                return True
        return False

    def _basic_split(self, text: str) -> List[str]:
        """把文本切成「词」列表：汉字逐字、标点独立、字母数字连成一个词。"""
        words: List[str] = []
        buf = ""
        for ch in text:
            if ch.isspace():
                if buf:
                    words.append(buf)
                    buf = ""
            elif self._is_cjk(ch):
                if buf:
                    words.append(buf)
                    buf = ""
                words.append(ch)
            elif ch in self._PUNCT:
                if buf:
                    words.append(buf)
                    buf = ""
                words.append(ch)
            else:
                buf += ch
        if buf:
            words.append(buf)
        return words

    def _wordpiece(self, word: str) -> List[str]:
        """单个词的 WordPiece 切分（贪心最长匹配，原地切片避免反复 join）。"""
        n = len(word)
        out: List[str] = []
        start = 0
        while start < n:
            end = n
            cur = None
            while start < end:
                substr = word[start:end] if start == 0 else "##" + word[start:end]
                if substr in self.vocab:
                    cur = substr
                    break
                end -= 1
            if cur is None:
                out.append("[UNK]")
                start += 1
            else:
                out.append(cur)
                start = end
        return out

    def tokenize(self, text: str) -> List[str]:
        out: List[str] = []
        for word in self._basic_split(text):
            if not word:
                continue
            out.extend(self._wordpiece(word))
        return out

    def convert(self, tokens: List[str]) -> List[int]:
        unk = self.vocab.get("[UNK]", 100)
        return [self.vocab.get(t, unk) for t in tokens]


class OnnxBertNER:
    """基于 ONNX 的中文 NER（CLUENER2020 标签体系）。"""

    name = "onnx"
    MAX_LEN = 256

    def __init__(self, model_dir: Optional[str] = None, logger=None):
        import onnxruntime as ort  # 延迟导入，缺失则由上层捕获

        self.logger = logger
        self.model_dir = model_dir or default_model_dir()
        # 优先用 INT8 量化模型（CPU 上 3~4 倍提速、体积 4 倍缩小），
        # 没有量化模型时回退到原始 FP32 模型。
        _quant = os.path.join(self.model_dir, "model_quant.onnx")
        _fp32 = os.path.join(self.model_dir, "model.onnx")
        if os.path.isfile(_quant):
            self.model_path = _quant
        else:
            self.model_path = _fp32
        self.vocab_path = os.path.join(self.model_dir, "vocab.txt")
        if not os.path.isfile(self.model_path):
            # 本地没有才考虑下载；默认**不联网**（避免 404 与无谓等待），
            # 只有显式设置 REDACT_NER_ONNX_URL 时才尝试拉取。
            if not os.environ.get("REDACT_NER_ONNX_URL"):
                raise RuntimeError(
                    f"本地未找到 ONNX 模型（{self.model_path}）。"
                    f"请确认安装目录的 models/ 下是否包含模型文件"
                )
            self._download()
        if not os.path.isfile(self.vocab_path):
            raise RuntimeError(f"本地未找到词表（{self.vocab_path}）")
        self.tokenizer = _WordPiece(self.vocab_path)
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        self.session = ort.InferenceSession(
            self.model_path, so, providers=["CPUExecutionProvider"]
        )
        self.input_names = [i.name for i in self.session.get_inputs()]
        # 建立 id -> label
        labels = ["O"]
        for ent in ["address", "book", "company", "game", "government",
                    "movie", "name", "organization", "position", "scene"]:
            labels += [f"B-{ent}", f"I-{ent}"]
        config_path = os.path.join(self.model_dir, "config.json")
        if os.path.isfile(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as fh:
                    cfg = json.load(fh)
                id2label = cfg.get("id2label")
                if id2label:
                    labels = [id2label[str(i)] for i in range(len(id2label))]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # r284 / Z-0028：此前是 except Exception: pass 静默吞掉——
                # config.json 损坏时悄悄退回默认标签集，用户与报告都无从察觉。
                # 现记录原因并计入降级（只记类型，不记内容）。
                global _LABEL_MAP_DEGRADED
                _LABEL_MAP_DEGRADED += 1
                self._log("NER config.json 读取失败，已退回默认标签集：%s"
                          % type(exc).__name__)
        self.id2label = labels
        # r284 / Z-0028：校验标签体系是否与 CLUENER_MAP 对得上。
        # 模型标签体系一变（如上游换 CoNLL 的 PER/LOC/ORG），此前所有 span
        # 会被 CLUENER_MAP.get 静默丢弃 → NER 层零产出而报告无任何异常。
        # 此处提前发现并显式降级，绝不静默。
        self._check_label_scheme(labels)

    def _log(self, msg: str) -> None:
        if self.logger:
            self.logger(msg)

    @staticmethod
    def _labels_are_mappable(labels: List[str]) -> bool:
        """标签体系是否与 CLUENER_MAP 对得上（r284 / Z-0028）。

        判定口径：**至少存在一个 CLUENER_MAP 可映射的标签**。
        注意不是「全部可映射」——默认标签集里的 book / game / movie / scene
        本就有意不映射（游戏影视不是案卷实体），它们被丢弃是设计而非故障。

        若一个可映射标签都没有，说明模型标签体系与本工程完全不同
        （例如上游换成 CoNLL 的 PER / LOC / ORG），此时所有 span 都会被
        CLUENER_MAP.get 静默丢弃 → NER 层零产出而报告看不出异常。
        做成静态方法以便脱离模型文件独立测试。
        """
        mapped = set()
        for label in labels:
            if label.startswith("B-"):
                mapped.add(label[2:])
        return bool(mapped & set(CLUENER_MAP))

    def _check_label_scheme(self, labels: List[str]) -> None:
        """校验标签体系；不匹配则显式降级并告警（r284 / Z-0028）。"""
        global _LABEL_MAP_DEGRADED
        if self._labels_are_mappable(labels):
            return
        _LABEL_MAP_DEGRADED += 1
        self._log("NER 模型标签体系与本工程映射表不匹配（可映射标签为 0），"
                  "本次识别结果将不可用，请检查模型来源或更新 CLUENER_MAP")

    def _download(self) -> None:
        os.makedirs(self.model_dir, exist_ok=True)
        # 允许用环境变量指定自备的 ONNX 模型直链（上游仓库没有现成 onnx 文件）。
        override = os.environ.get("REDACT_NER_ONNX_URL")
        for key, rel in NER_FILES.items():
            dst = os.path.join(self.model_dir, os.path.basename(rel))
            if os.path.isfile(dst):
                continue
            if override and key == "model":
                url = override
            else:
                url = f"{HF_ENDPOINT}/{NER_REPO}/resolve/main/{rel}"
            self._log(f"下载 NER 组件 {key}：{url}")
            tmp = dst + ".part"
            try:
                with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as fh:
                    shutil.copyfileobj(resp, fh)
                os.replace(tmp, dst)
            except Exception as exc:
                if os.path.isfile(tmp):
                    os.remove(tmp)
                raise RuntimeError(
                    f"NER 组件下载失败（{url}）：{exc}。"
                    f"请自行准备 model.onnx/vocab.txt/config.json 放入 {self.model_dir}"
                ) from exc
        self._log("NER 组件就绪")

    # ------------------------------------------------------------ 批量推理
    # 性能关键：doc-anonymizer 之类的成熟实现把整篇文本切成若干段后**批量**喂给
    # ONNX（约 34ms/例），而不是对每个 200 字小段单独 session.run。389MB 的 BERT
    # 每跑一次都有可观的固定开销，逐段跑会把开销放大上百倍，这正是之前「脱敏极慢」的根因。
    BATCH = 32  # 一次推理并行处理的段数，批量摊薄固定开销

    def _split(self, text: str, max_chars: int = 240):
        """按句号优先切段，但尽量把多句合并到接近模型最大长度（256 token），
        以**大幅减少段数**——每段单独 session.run 都有可观固定开销，段数少了整体才快。
        仅在遇到句末标点（。；！？\\n）处断开，不会把人名/机构名从中间切断。
        """
        pieces: List[Tuple[str, int]] = []
        buf = ""
        offset = 0
        for ch in text:
            buf += ch
            if ch in "。；！？\n" and len(buf) >= 20:
                pieces.append((buf, offset)); offset += len(buf); buf = ""
            elif len(buf) >= max_chars:
                pieces.append((buf, offset)); offset += len(buf); buf = ""
        if buf:
            pieces.append((buf, offset))
        return [(p, o) for p, o in pieces if p.strip()]

    def predict(self, folded: str, exclude: Optional[Sequence[Tuple[int, int]]] = None
                ) -> List[Tuple[str, int, int, float]]:
        """
        长文本分批推理：先把整篇切成段并一次性分词，再按 BATCH 段一批喂给 ONNX，
        最后把各段的 token 坐标还原回 folded 下标。

        exclude: 已被规则/其它后端覆盖的 (start, end) 区间（folded 坐标）。
        整段落在排除区内则跳过——不再把算力浪费在已被识别的文本上（典型可省 30~50%）。
        """
        import numpy as np

        text = folded.replace(SEP, " ")
        chunks = self._split(text)
        if exclude:
            chunks = [(c, o) for (c, o) in chunks
                      if not _chunk_fully_covered(o, o + len(c), exclude)]
        if not chunks:
            return []
        # 1) 一次性分词（仅此一次 Python 级循环）
        per_chunk: List[List[str]] = []
        for ch, _ in chunks:
            toks = self.tokenizer.tokenize(ch)
            if toks:
                toks = toks[: self.MAX_LEN - 2]
                per_chunk.append(["[CLS]"] + toks + ["[SEP]"])
            else:
                per_chunk.append([])
        # 2) 分批推理，极大减少 session.run 调用次数
        out: List[Tuple[str, int, int, float]] = []
        n = len(per_chunk)
        for i in range(0, n, self.BATCH):
            group = [g for g in per_chunk[i:i + self.BATCH] if g]
            if not group:
                continue
            ids, masks, ttypes, seqs = self._pad_batch(group)
            feed = self._build_feed(ids, masks, ttypes)
            logits = self.session.run(None, feed)[0]  # (B, S, n_label)
            for b in range(len(group)):
                seq_len = seqs[b]
                if seq_len <= 2:
                    continue
                preds = logits[b, 1:1 + (seq_len - 2)].argmax(axis=-1)
                toks = group[b][1:1 + (seq_len - 2)]
                spans = self._align(toks, chunks[i + b][0])
                self._decode(preds, spans, chunks[i + b][1], out)
        return out

    def _pad_batch(self, group: List[List[str]]):
        import numpy as np

        max_len = max(len(g) for g in group)
        ids = []; masks = []; ttypes = []; seqs = []
        for g in group:
            seq_len = len(g)
            seqs.append(seq_len)
            pad = max_len - seq_len
            ids.append(self.tokenizer.convert(g) + [0] * pad)
            masks.append([1] * seq_len + [0] * pad)
            ttypes.append([0] * max_len)
        return (np.array(ids, dtype=np.int64),
                np.array(masks, dtype=np.int64),
                np.array(ttypes, dtype=np.int64), seqs)

    def _build_feed(self, ids, masks, ttypes):
        feed = {}
        for name in self.input_names:
            low = name.lower()
            if "token_type" in low or "type_ids" in low or "segment" in low:
                feed[name] = ttypes
            elif "attention" in low or "mask" in low:
                feed[name] = masks
            else:
                feed[name] = ids
        return feed

    def _decode(self, preds, spans, offset: int, out: list) -> None:
        """把一段的 BIO 预测解码成实体区间，下标加 offset 还原到全文坐标。"""
        i = 0
        n = len(preds)
        while i < n:
            label = self.id2label[int(preds[i])] if int(preds[i]) < len(self.id2label) else "O"
            if label.startswith("B-"):
                ent = label[2:]
                j = i + 1
                while j < n:
                    nxt = self.id2label[int(preds[j])] if int(preds[j]) < len(self.id2label) else "O"
                    if nxt == f"I-{ent}":
                        j += 1
                    else:
                        break
                s = spans[i][0]
                e = spans[j - 1][1]
                mapped = CLUENER_MAP.get(ent)
                if mapped and e > s:
                    out.append((mapped, offset + s, offset + e, 0.88))
                elif not mapped:
                    # r284 / Z-0028：模型识别出了实体，但标签名不在映射表里，
                    # 此前直接丢弃且无任何痕迹。现计数上报，让用户能区分
                    # 「模型没识别出」与「识别了但映射表对不上」。
                    global _LABEL_UNMAPPED_SPANS
                    _LABEL_UNMAPPED_SPANS += 1
                i = j
            else:
                i += 1

    @staticmethod
    def _align(tokens: List[str], text: str) -> List[Tuple[int, int]]:
        """把 wordpiece token 序列对齐回原始字符下标（单段版本）。"""
        spans: List[Tuple[int, int]] = []
        pos = 0
        for tok in tokens:
            core = tok[2:] if tok.startswith("##") else tok
            if core == "[UNK]":
                while pos < len(text) and is_blank(text[pos]):
                    pos += 1
                spans.append((pos, min(pos + 1, len(text))))
                pos = min(pos + 1, len(text))
                continue
            found = text.find(core, pos)
            if found < 0:
                spans.append((pos, min(pos + len(core), len(text))))
                pos = min(pos + len(core), len(text))
            else:
                spans.append((found, found + len(core)))
                pos = found + len(core)
        return spans


# ---------------------------------------------------------------- 工厂


# ---------------------------------------------------------------- thulac 模型 NER
#
# 借鉴 ima.copilot 版「一把梭」的模型 NER 思路，但做成可选增强而非默认依赖：
# thulac 首次使用会联网下载约 60MB 模型，之后离线可用；它把人名标注为 'np'，
# 我们仅把 np 作为「人名」补充信号（机构/地址仍以规则为主，更准）。
# 默认仍是零下载的 DictionaryNER，thulac 只在用户显式选择时启用。


class ThulacNER:
    """基于 thulac 的中文 NER（可选增强）。

    性能关键：本机实测 thulac 的「带词性标注」路径极慢（约 640 字/秒），而
    「只分词不标词性」(seg_only=True) 快约 25 倍（约 23K 字/秒）。因此我们默认走
    seg_only=True，再用自有的「姓氏 + 名字尾字」启发式在分词结果上判定人名——
    既保留 thulac 优良的分词边界，又避开其慢速 POS 路径。机构/地址仍以规则为主，更准。
    """

    name = "thulac"

    @staticmethod
    def _resolve_thulac_path(model_dir: Optional[str]) -> Optional[str]:
        """解析 thulac 本地模型包目录（含 coreDict.txt / model_c_*.bin 等）。

        候选顺序：
          1. ``model_dir`` 自身下的 ``thulac_models/``（旧约定）
          2. ``model_dir`` 的父级（即 ``models`` 根）下的 ``thulac_models/``

        两者皆不存在返回 ``None``，调用方据此让 thulac 退回自带 bundled 模型。

        ISSUE-2026-11-14-01：此前只查 ``model_dir/thulac_models``，而 ``model_dir``
        已被 ``default_model_dir`` 解析到 ONNX 子目录（``models/cluener_onnx``），
        导致工程自带的 ``models/thulac_models`` 永远不被命中——本地副本成死路径。
        向父级回退一层即可命中。
        """
        if not model_dir:
            return None
        for base in (model_dir, os.path.dirname(model_dir)):
            cand = os.path.join(base, "thulac_models")
            if os.path.isdir(cand):
                return cand
        return None

    def __init__(self, logger=None, model_dir: Optional[str] = None):
        try:
            import thulac  # 延迟导入：未安装时由上层捕获并提示
        except Exception as exc:  # pragma: no cover - 依赖缺失
            raise RuntimeError(
                "未安装 thulac，请先 `pip install thulac`；或改用 --ner dict"
            ) from exc
        self._logger = logger
        kwargs = {}
        # thulac 本地模型包候选（见 _resolve_thulac_path 文档）：兼容旧约定并
        # 修复 ISSUE-2026-11-14-01 死路径——向上回退到 models 根命中工程自带副本。
        thu_path = self._resolve_thulac_path(model_dir)
        if thu_path:
            kwargs["model_path"] = thu_path
        # 优先快速分词模式（seg_only=True）；极少数版本不支持时退回带词性路径。
        self._seg_only = True
        try:
            self._thu = thulac.thulac(seg_only=True, **kwargs)
        except TypeError:
            try:
                self._thu = thulac.thulac(seg_only=True)
            except Exception:
                self._seg_only = False
                self._thu = thulac.thulac(**kwargs)
        except Exception:
            self._seg_only = False
            self._thu = thulac.thulac(**kwargs)
        if logger:
            logger("中文 NER：thulac 模型已加载"
                   + ("（快速分词模式）" if self._seg_only else "（词性标注模式）"))

    def predict(self, folded: str,
                exclude: Optional[Sequence[Tuple[int, int]]] = None
                ) -> List[Tuple[str, int, int, float]]:
        from .rules import is_plausible_person_name

        # 1) 构造「连续文本 + 位置映射」。
        #    分词器需要连续文本（SEP 占位符会打断「张 伟」这类跨空白姓名），
        #    但返回坐标必须是 folded 坐标，故保留「清洗位置 -> folded 位置」映射。
        #    旧实现直接 replace(SEP, "") 且不做映射，导致含「汉字 空格 汉字」时
        #    后续所有偏移整体错位（实测「张 伟」只替换了「张 」，「伟」漏脱敏）。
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
        # 2) 分层：规则层已命中的区间（身份证/电话/邮箱/地址/案号…）里不会再有人名，
        #    不必再让昂贵的分词器过一遍——借鉴论文与工程实践的「轻量正则先筛 →
        #    疑似区域才跑 NER」双引擎分层。区间两端各留缓冲字，避免人名被规则
        #    命中边界切断（lookback buffer）。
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
            for item in segs:
                if self._seg_only:
                    w = item if isinstance(item, str) else (item[0] if item else "")
                else:
                    if not isinstance(item, (list, tuple)) or len(item) < 2:
                        continue
                    w, tag = item[0], item[1]
                if not w:
                    continue
                # 用 find 从当前位置定位，避免重复扫描；分词连续覆盖全文，O(n) 总量。
                start = seg_text.find(w, pos)
                if start < 0:
                    start = pos
                end = start + len(w)
                pos = end
                if self._seg_only:
                    # 快速模式：自有人名启发式（仅 2~4 字纯中文、姓氏+名字尾字）
                    ok = (2 <= len(w) <= 4
                          and all("\u4e00" <= c <= "\u9fff" for c in w)
                          and is_plausible_person_name(w))
                else:
                    ok = tag == "np" and len(w) >= 2
                if not ok:
                    continue
                # 清洗坐标 -> folded 坐标
                if idx_map is None:
                    res.append(("PERSON", seg_start + start, seg_start + end, 0.80))
                else:
                    res.append(("PERSON", idx_map[seg_start + start],
                                idx_map[seg_start + end - 1] + 1, 0.80))
        return res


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
            tempfile.gettempdir(), "acala_jieba_prefix.cache")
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
    """把 jieba.cut 包装成 thulac.cut 的形态，复用 ThulacNER.predict 的映射逻辑。

    r331 / 方案 A：THULAC 官方「研究免费、商用需洽谈、禁止扩散第三方」与本项目
    随包分发冲突；jieba 为 MIT、可商用可分发，本机已装，且 r330 真实案卷实测
    15/15 产物逐字节一致、分词快 7 倍。jieba.cut 返回词字符串，正好对应
    ThulacNER 的 seg_only=True 分支，故只需一个 cut 适配器，坐标映射零重复。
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
        self._jieba = jieba
        if logger:
            logger("中文 NER：jieba 分词后端已加载（MIT，纯本地词典）")

    def cut(self, text: str):
        return list(self._jieba.cut(text))


class JiebaNER(ThulacNER):
    """jieba 分词 + 自有姓氏启发式的人名识别（r331 替代 THULAC 的默认档）。

    继承 ThulacNER 只为复用 predict() 的「连续文本 + 坐标映射 + 分层跳过规则区」
    逻辑——那段代码与分词器无关，且经过 r88/r307 多轮验证。差异只在构造：
    用 _JiebaCutAdapter 提供 cut()，并固定 _seg_only=True（jieba 不返回词性）。
    """

    name = "jieba"

    def __init__(self, logger=None, model_dir: Optional[str] = None):
        self._logger = logger
        self._thu = _JiebaCutAdapter(logger)
        self._seg_only = True


class CompositeNER:
    """组合多个 NER 后端，合并它们的候选实体。

    各后端的分数天然分层：ONNX(0.88) > thulac(0.80) > 词典(0.65~0.75)，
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
                if name == "onnx" and exclude is not None:
                    # 重模型：排除全部规则命中区间（省算力）
                    out.extend(backend.predict(folded, exclude=exclude))
                elif name in ("thulac", "jieba") and exclude_strong is not None:
                    # 中文分词后端（thulac 与 r331 起的 jieba 同语义）：只排除
                    # 「强结构类型」区间——身份证/电话/邮箱里不可能藏人名，跳过
                    # 可省大部分算力；地址/机构/日期跨度长、可能把人名裹进去，
                    # 排除它们会漏识，故不排除。两者必须走同一分支，否则新后端
                    # 落到 else 不传 exclude，会在号码区误识别、改变产物（r331 踩过）。
                    out.extend(backend.predict(folded, exclude=exclude_strong))
                else:
                    out.extend(backend.predict(folded))
            except Exception as exc:  # 单个后端异常不影响其它
                if self._logger:
                    self._logger(f"中文 NER：{getattr(backend, 'name', '?')} 异常（{exc}），已跳过")
        return out


_ner_cache: Dict[str, object] = {}
_ner_lock = threading.Lock()


def _local_onnx_model_exists(model_dir: Optional[str] = None) -> bool:
    """本地模型目录是否已存在 model.onnx（用户自备或已内置到安装目录）。"""
    d = model_dir or default_model_dir()
    return os.path.isfile(os.path.join(d, "model.onnx"))


def _split_modes(mode: str) -> List[str]:
    """把 'dict+onnx+thulac' 这类组合写法拆成单个后端名列表。"""
    parts = [p.strip().lower() for p in re.split(r"[+,|/]", mode or "")]
    return [p for p in parts if p]


def _build_single(mode: str, logger, model_dir: Optional[str]):
    """构造单个 NER 后端；不可用时按需回退到词典。"""
    if mode == "dict":
        return DictionaryNER()
    if mode == "onnx":
        try:
            ner = OnnxBertNER(model_dir=model_dir, logger=logger)
            if logger:
                logger("中文 NER：ONNX 模型已加载")
            return ner
        except Exception as exc:
            if logger:
                logger(f"中文 NER：ONNX 模型不可用（{exc}）")
            raise
    if mode == "thulac":
        try:
            ner = ThulacNER(logger=logger, model_dir=model_dir)
            return ner
        except Exception as exc:
            if logger:
                logger(f"中文 NER：thulac 不可用（{exc}）")
            raise
    if mode == "jieba":
        try:
            return JiebaNER(logger=logger)
        except Exception as exc:
            if logger:
                logger(f"中文 NER：jieba 不可用（{exc}）")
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
    """
    mode 支持：
      auto / fast       快速档：词典 + jieba 分词。**默认**（r331 起）。
                        原用 thulac，因其商用许可冲突改为 MIT 的 jieba（r330 实测
                        真实案卷 15/15 产物逐字节一致、分词快 7 倍、体积减约 460MB）。
                        不加载 389MB 的 ONNX 大模型，单文档通常几秒内完成，
                        已能覆盖绝大多数姓名/机构/地址（姓氏启发式 + 分词边界）。
                        显式 --ner thulac 仍可用（用户自备模型、自担许可）。
      full              最高召回档：在快速档基础上再叠加 ONNX BERT 模型，
                        专门补捉「非姓氏开头」的人名与更难的结构。耗时明显更长
                        （ONNX 在 CPU 上约 6ms/token，整篇文档可能数十秒到数分钟，
                        且已对规则已覆盖的文本做作用域限定以省算力）。
      dict / onnx / thulac / off   单一后端或关闭
      dict+onnx+thulac  显式组合（缺失的后端自动跳过）

    返回 NER 实例或 None（off）。
    重要：模型一律**随安装包内置**，不依赖客户下载；缺失的后端只跳过并记录日志，
    不会去撞上游不存在的远程模型（历史上 404 的根源）。
    """
    global _ner_cache
    with _ner_lock:
        key = f"{mode}|{model_dir or ''}"
        if key in _ner_cache:
            return _ner_cache[key]

        # 分层归一化：
        #   auto  → **按机器能力自动选**（r88）：探测可用提交额度与 CPU 档次，
        #           装得下 thulac 就用 thulac+词典，否则退到仅词典档；
        #   fast  → 固定 thulac+词典（保留旧语义，等价于「强制增强」）；
        #   full  → 显式实验档：+ONNX（实测人名零增益、有碎片误报与边界残留，
        #           且慢 4.6 倍，故**不纳入自动选择**）。
        if mode == "auto":
            from .capability import probe_machine
            profile = probe_machine()
            combo, reason = profile.recommend()
            # r331：档位名（capability 的 "thulac+dict"）保持不变以兼容报告与
            # 外部解析，但该档的实际分词后端改为 jieba（MIT 可商用、r330 实测
            # 与 thulac 逐字节等价且快 7 倍）。thulac 仅保留显式 --ner thulac。
            parts = ["dict"] if combo == "dict" else ["jieba", "dict"]
            global _LAST_AUTO_INFO
            _LAST_AUTO_INFO = {
                "combo": combo,
                "reason": reason,
                "commit_mib": profile.avail_commit_mib,
                "phys_mib": profile.avail_phys_mib,
                "cpu": profile.cpu.label,
                "workers": profile.recommend_workers(),
                "onnx_feasible": profile.onnx_feasible()[0],
            }
            if logger:
                logger("自适应档：%s" % reason)
                ok, why = profile.onnx_feasible()
                if ok:
                    logger("  （本机够格跑 ONNX 最高召回档，但实测其人名零增益"
                           "且慢 4.6 倍，默认不启用）")
                else:
                    logger("  （ONNX 最高召回档不适用：%s）" % why)
        elif mode == "fast":
            parts = ["jieba", "dict"]
        elif mode == "full":
            parts = ["onnx", "jieba", "dict"]
        else:
            parts = _split_modes(mode)

        ner = None
        if "off" in parts:
            ner = None
        else:
            backends = []
            for p in parts:
                if p == "dict":
                    backends.append(_build_single("dict", logger, model_dir))
                    continue
                try:
                    b = _build_single(p, logger, model_dir)
                except Exception:
                    if logger:
                        logger(f"中文 NER：{p} 后端不可用，已跳过")
                    continue
                if b is not None:
                    backends.append(b)
            if not backends:
                backends.append(DictionaryNER())
            # 始终用 CompositeNER 包装：engine 统一以 predict(exclude=…, exclude_strong=…)
            # 调用，裸单后端（DictionaryNER/ThulacNER/OnnxNER）的签名不接受
            # exclude_strong，会抛 TypeError 被 engine 吞掉——单后端模式（--ner dict
            # 等）曾因此静默失去全部 NER 贡献。CompositeNER 按后端名分派 kwargs，
            # 单后端包装后行为与组合一致。
            ner = CompositeNER(backends, logger=logger)
            if logger:
                logger(f"中文 NER：已启用 {getattr(ner, 'name', '?')}")

        _ner_cache[key] = ner
        return ner
