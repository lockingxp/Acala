"""r150：ONNX 中文 NER 后端（zh-pii-tagger-35m）。

35.6MB INT8 ONNX 模型，18 类实体 BIO 标注，CPU 推理 ~130ms/段。
与 DictionaryNER/JiebaNER 同接口，CompositeNER 可组合。

模型标签 → 项目实体类型映射：
  person→PERSON  email→EMAIL  phone→PHONE  address→ADDRESS
  date→DATE  url→URL  account_number→BANK_CARD  national_id→ID_CARD
  passport→PASSPORT  license_plate→PLATE  company_id→USCC
  driver_license→DRIVER_LICENSE  medical_license→MEDICAL_ID
  username→USERNAME  nhi_card→NHI_CARD  military_id→MILITARY_ID
  household_no→HOUSEHOLD_NO  secret→SECRET
"""
from __future__ import annotations

import json
import os
import threading
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import onnxruntime as ort
    from tokenizers import Tokenizer
    _HAS_DEPS = True
except ImportError:
    _HAS_DEPS = False

# 模型标签 → 项目实体类型
_LABEL_MAP: Dict[str, str] = {
    "person": "PERSON",
    "email": "EMAIL",
    "phone": "PHONE",
    "address": "ADDRESS",
    "date": "DATE",
    "url": "URL",
    "account_number": "BANK_CARD",
    "national_id": "ID_CARD",
    "passport": "PASSPORT",
    "license_plate": "PLATE",
    "company_id": "USCC",
    "driver_license": "DRIVER_LICENSE",
    "medical_license": "MEDICAL_ID",
    "username": "USERNAME",
    "nhi_card": "NHI_CARD",
    "military_id": "MILITARY_ID",
    "household_no": "HOUSEHOLD_NO",
    "secret": "SECRET",
}

# NER 置信度（低于规则层 0.80，高于词典层 0.65）
_SCORE = 0.70

# 强结构类型——这些区间不可能藏人名，NER 可跳过省算力
_STRONG_TYPES = frozenset({
    "ID_CARD", "PHONE", "EMAIL", "BANK_CARD", "PASSPORT",
    "USCC", "PLATE", "DATE", "URL",
})

_MODEL_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "assets", "ner_zh_pii"
)

_lock = threading.Lock()
_session: Optional["ort.InferenceSession"] = None
_tokenizer: Optional["Tokenizer"] = None
_id2label: Dict[int, str] = {}


class OnnxNER:
    """ONNX 中文 NER 后端（zh-pii-tagger-35m，35.6MB INT8）。"""

    name = "onnx"

    def __init__(self, model_dir: Optional[str] = None):
        self._model_dir = model_dir or _MODEL_DIR
        self._loaded = False

    def _ensure_loaded(self) -> None:
        """懒加载模型（首次 predict 时加载）。"""
        global _session, _tokenizer, _id2label
        if self._loaded:
            return
        if not _HAS_DEPS:
            raise RuntimeError("onnxruntime/tokenizers 未安装")
        with _lock:
            if _session is not None:
                self._loaded = True
                return
            model_path = os.path.join(self._model_dir, "model.int8.onnx")
            tok_path = os.path.join(self._model_dir, "tokenizer.json")
            cfg_path = os.path.join(self._model_dir, "config.json")
            if not all(os.path.isfile(p) for p in (model_path, tok_path, cfg_path)):
                raise FileNotFoundError(f"ONNX NER 模型文件缺失: {self._model_dir}")

            _session = ort.InferenceSession(
                model_path, providers=["CPUExecutionProvider"]
            )
            _tokenizer = Tokenizer.from_file(tok_path)
            _tokenizer.enable_padding(length=512)
            _tokenizer.enable_truncation(max_length=512)
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
            _id2label = {int(k): v for k, v in cfg["id2label"].items()}
            self._loaded = True

    @staticmethod
    def _bio_to_spans(
        labels: List[str], offsets: list
    ) -> List[Tuple[str, int, int]]:
        """BIO 标签 → [(entity_type, start_char, end_char)]。"""
        spans: List[Tuple[str, int, int]] = []
        cur_type: Optional[str] = None
        start_off: int = 0
        for i, lab in enumerate(labels):
            if lab == "O":
                if cur_type:
                    spans.append((cur_type, start_off, offsets[i][0]))
                    cur_type = None
            elif lab.startswith("B-"):
                if cur_type:
                    spans.append((cur_type, start_off, offsets[i][0]))
                cur_type = lab[2:]
                start_off = offsets[i][0]
            elif lab.startswith(("I-", "E-", "S-")):
                tag_type = lab[2:]
                if cur_type and tag_type != cur_type:
                    spans.append((cur_type, start_off, offsets[i][0]))
                    cur_type = tag_type
                    start_off = offsets[i][0]
                if lab.startswith("S-"):
                    spans.append((cur_type or tag_type, start_off, offsets[i][1]))
                    cur_type = None
        if cur_type and offsets:
            spans.append((cur_type, start_off, offsets[-1][1]))
        return spans

    def predict(
        self,
        folded: str,
        exclude: Optional[Sequence[Tuple[int, int]]] = None,
        exclude_strong: Optional[Sequence[Tuple[int, int]]] = None,
    ) -> List[Tuple[str, int, int, float]]:
        """返回 [(entity_type, start, end, score)]，坐标为 folded 下标。"""
        self._ensure_loaded()
        assert _session is not None and _tokenizer is not None

        # 排除强结构类型区间（身份证/电话/邮箱等不可能藏人名）
        skip = exclude_strong if exclude_strong is not None else exclude

        enc = _tokenizer.encode(folded)
        input_ids = np.array([enc.ids], dtype=np.int64)
        attention_mask = np.array([enc.attention_mask], dtype=np.int64)
        input_name = _session.get_inputs()[0].name

        outputs = _session.run(None, {input_name: input_ids, "attention_mask": attention_mask})
        logits = outputs[0][0]
        preds = logits.argmax(axis=-1)
        labels = [_id2label.get(int(p), "O") for p in preds]

        spans = self._bio_to_spans(labels, enc.offsets)

        out: List[Tuple[str, int, int, float]] = []
        for etype, start, end in spans:
            proj_type = _LABEL_MAP.get(etype)
            if proj_type is None:
                continue
            # 跳过与排除区间重叠的实体
            if skip and any(start < se and end > ss for ss, se in skip):
                continue
            out.append((proj_type, start, end, _SCORE))
        return out
