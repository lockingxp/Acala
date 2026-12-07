# -*- coding: utf-8 -*-
"""CSV 列级脱敏（r148 结构化数据扩展）。

按列头语义识别实体类型，逐单元格脱敏——比整段纯文本脱敏更精准：
列头「身份证号」的列只跑 ID_CARD 类型，不会把正文里的金额误脱。

支持分隔符：逗号 / 分号 / 制表符。编码探测复用 txt_handler._read。
"""
from __future__ import annotations

import csv
import io
from typing import Callable

from ..config import RedactConfig
from ..engine import RedactionEngine, apply_spans_to_chars
from ..mapping import MappingStore
from ..textnorm import FoldedText
from ._common import ensure_dest_dir
from .txt_handler import _read

# 列头 → 实体类型映射（按列头语义精准脱敏）
_HEADER_ENTITY_MAP: dict[str, str] = {
    "姓名": "PERSON", "名字": "PERSON", "人员姓名": "PERSON",
    "当事人姓名": "PERSON", "嫌疑人姓名": "PERSON", "被询问人": "PERSON",
    "身份证号": "ID_CARD", "身份证": "ID_CARD", "证件号码": "ID_CARD",
    "护照号": "PASSPORT", "护照": "PASSPORT",
    "手机号": "PHONE", "电话": "PHONE", "联系电话": "PHONE",
    "住址": "ADDRESS", "地址": "ADDRESS", "户籍地址": "ADDRESS",
    "银行卡号": "BANK_CARD", "卡号": "BANK_CARD",
    "统一社会信用代码": "USCC", "信用代码": "USCC",
    "案号": "CASE_NO", "案件编号": "CASE_NO",
    "车牌号": "PLATE", "车牌": "PLATE",
    "邮箱": "EMAIL", "电子邮件": "EMAIL",
    "账号": "ACCOUNT", "银行账号": "ACCOUNT",
    "社保号": "SOCIAL", "社会保障号": "SOCIAL",
    "车牌号码": "PLATE",
    "军官证号": "OFFICER_ID", "警官证号": "OFFICER_ID",
    "驾驶证号": "DRIVER_LICENSE", "驾驶证": "DRIVER_LICENSE",
    # r792 审计 F01/F02：行政处罚公示表列头——语义明确但原映射表缺失，
    # 致「行政相对人名称」（公司名 ORG）与「法定代表人姓名」（PERSON）整列漏脱。
    "行政相对人名称": "ORG", "当事人名称": "ORG", "相对人名称": "ORG",
    # r802 审计 F02：「当事人」列（案卷地址 CSV）藏公司名——当事人/被处罚人
    # 在行政执法语境下通常是机构（行政相对人），映射 ORG。
    "当事人": "ORG", "被处罚人": "ORG", "被处罚单位": "ORG",
    # r812 审计：单位名称/机构名称/身份关联机构——常见 ORG 列头不在映射表
    # 致机构名整列跳过（单位名称是最常见的机构名列头）。
    "单位名称": "ORG", "机构名称": "ORG", "身份/关联机构": "ORG",
    "身份/关联机构名称": "ORG", "关联机构": "ORG",
    # r813 审计：政府采购 CSV 的供应商/采购人列头不在映射表
    # 致机构名整列跳过（供应商名称是最常见的采购语境机构名列头）。
    "供应商名称": "ORG", "供应商": "ORG", "采购人名称": "ORG",
    "采购机构": "ORG", "中标供应商": "ORG", "中标人名称": "ORG",
    "采购单位": "ORG", "采购人": "ORG",
    # r817 审计：自由文本列藏机构/人名——案件名称/处罚名称/违法事实
    # 等列此前不在映射表，单元格走未映射列强结构兜底（只扫强结构
    # 类型，不扫 ORG/PERSON）致机构名/人名残留。映射后单元格按
    # ORG/PERSON 语义处理——engine.find 只脱格内机构/人名 span，
    # 不整格替换（保留违法描述等正文）。
    "案件名称": "ORG", "处罚名称": "ORG", "违法事实": "PERSON",
    "违法行为": "ORG", "案件事实": "PERSON", "案情": "PERSON",
    "法定代表人姓名": "PERSON", "法定代表人": "PERSON",
    "行政相对人代码": "USCC", "相对人代码": "USCC",
    "房产证号": "PROPERTY_CERT", "不动产权证号": "PROPERTY_CERT",
    "病历号": "MEDICAL_ID", "医疗号": "MEDICAL_ID",
    "纳税人识别号": "TAX_ID", "税号": "TAX_ID",
    "MAC地址": "MAC", "MAC": "MAC",
    "车架号": "VIN", "车辆识别号": "VIN",
    "IMEI": "IMEI", "imei": "IMEI",
    # r822 审计 F01/F02：企业名录/处罚公示 CSV 的列头不在映射表
    # 致「企业（集团）名称」（央企全称）与「处罚机关」（文旅局等
    # 机构名）整列漏脱敏（未映射列只走强结构兜底，ORG 语义无强格式
    # 即零替换）。企业名称是最常见的机构名列头，补全。
    "企业名称": "ORG", "企业(集团)名称": "ORG", "企业（集团）名称": "ORG",
    "处罚机关": "ORG", "处罚机构": "ORG", "发文机关": "ORG",
    "时间": "DATE", "日期": "DATE",
}

# r818 自由文本列：这类列是叙述句而非单一实体格——列头映射只决定
# 「兜底类型」，但 span 收集必须收全部实体（ORG/PERSON/ADDRESS/CASE_NO…），
# 否则叙述句中的机构名/地址/案号会残留（PERSON 列只收 PERSON span 致
# 「武汉市文化和旅游局」等机构名整段漏脱）。
_FREE_TEXT_HEADERS = frozenset({
    "案件名称", "处罚名称", "违法事实", "违法行为", "案件事实", "案情",
    # r822 审计 F02：处罚结果/违法情形是叙述句列（「罚没200000元、
    # 吊销许可证」混合 AMOUNT/ORG/PERSON），单类型过滤会漏——收全部 span。
    "处罚结果", "违法情形",
})

def _detect_column_entity(header: str) -> str | None:
    """从列头推断实体类型。列头精确匹配或包含匹配。"""
    h = header.strip().strip('"').strip()
    if not h:
        return None
    # 精确匹配
    if h in _HEADER_ENTITY_MAP:
        return _HEADER_ENTITY_MAP[h]
    # 包含匹配（列头可能带前缀如「当事人-姓名」）
    for key, entity in _HEADER_ENTITY_MAP.items():
        if key in h:
            return entity
    return None


def _detect_delimiter(raw: str) -> str:
    """探测 CSV 分隔符：逗号 / 分号 / 制表符。"""
    first_line = raw.splitlines()[0] if raw.splitlines() else ""
    for sep in (",", ";", "\t"):
        if sep in first_line:
            return sep
    return ","


def _redact_cell(
    cell_text: str,
    engine: RedactionEngine,
    mapping: MappingStore,
    entity_type: str,
    cfg: RedactConfig,
    free_text: bool = False,
) -> tuple[str, int]:
    """脱敏单个单元格——默认只跑指定实体类型；自由文本列收全部实体 span。"""
    if not cell_text or not cell_text.strip():
        return cell_text, 0
    if not cfg.is_enabled(entity_type):
        return cell_text, 0
    folded = FoldedText(cell_text)
    spans = engine.find(folded, mapping)
    # 只保留指定实体类型的 span；自由文本列收全部实体 span
    #（叙述句中机构/人名/地址/案号并存，单类型过滤会致残留）
    if not free_text:
        spans = [s for s in spans if s.type == entity_type]
    if entity_type == "ORG" and not free_text:
        # r798 审计 F01：ORG 列里「武汉市硚口区畅享乐迪娱乐店」被引擎判为
        # ADDRESS（省市区前缀像地址）——ORG 列只收 ORG span 致整格跳过。
        # ORG 语义已由列头声明，含地址标记（省市县区镇街道路号）的 ORG span
        # 一并兜底（r790 地址列 ORG 兜底的逆向）。
        import re as _re
        _addr_marker = _re.compile(r"[省市县区镇街道路号村坊]")
        spans += [s for s in engine.find(folded, mapping)
                  if s.type == "ADDRESS"
                  and _addr_marker.search(s.text)
                  and len(s.text) >= 8]
        # r798：引擎只提取地址前缀（「武汉市硚口区」）而整格是机构名——
        # ADDRESS span 不覆盖全格时，整格按 ORG 脱（列头已声明 ORG 语义）。
        if not any(s.f_end - s.f_start >= len(folded.folded) - 2
                   for s in spans):
            from ..pseudonym import PseudonymGenerator
            _gen = PseudonymGenerator()
            _new = _gen.generate("ORG", cell_text.strip(), seq=1)
            if _new != cell_text:
                return _new, 1
    if entity_type == "PERSON" and not free_text:
        # r799 审计 F03：PERSON 列单元格「张铧镔」被引擎人名合理性过滤
        # 误杀（is_plausible_person_name=False）——列头已声明 PERSON 语义，
        # 引擎不识别时整格按 PERSON 假名脱（同 CASE_NO/ORG 兜底模式）。
        # r818 修复：兜底仅限「短人名格」——长文本自由叙述列（违法事实/
        # 案情，r817 映射 PERSON）无 PERSON span 时整格替换会把 140 字
        # 叙述句压成无语义假名串（正文可读性损毁）。判据：整格去空白后
        # ≤ 20 字、无句读标点、无空白分词 → 视为人名格；否则不兜底。
        if not spans:
            import re as _re
            _v = cell_text.strip()
            _PUNCT = _re.compile(r"[，。、；：？！（）《》「」\s\d]")
            if 2 <= len(_v) <= 20 and not _PUNCT.search(_v):
                from ..pseudonym import PseudonymGenerator
                _gen = PseudonymGenerator()
                _new = _gen.generate("PERSON", _v, seq=1)
                if _new != cell_text:
                    return _new, 1
    if entity_type == "ADDRESS":
        # r790/r791 审计：地址语义列（列头已声明）——引擎判 ORG 的
        # 地址（省前缀+机构后缀像机构名）与单元格内嵌固话都不在 ADDRESS
        # span 范围内，一并兜底（格式驱动零误伤）：
        # ① ORG span 含地址标记（省市区县镇街道路号村）
        # ② PHONE span（「办公室联系电话：0771-5309012」内嵌固话）
        import re as _re
        _addr_marker = _re.compile(r"[省市县区镇街道路号村坊]")
        spans += [s for s in engine.find(folded, mapping)
                 if s.type == "ORG"
                 and _addr_marker.search(s.text)
                 and len(s.text) >= 8]
        spans += [s for s in engine.find(folded, mapping)
                 if s.type == "PHONE"]
        # r814 审计 F02：地址列单元格藏案号（「（津津南）文综罚字
        # 〔2025〕010号」）——案号 span 在地址列被过滤掉。地址列兜底
        # 扩展 CASE_NO（同 ORG/PHONE 兜底模式——列语义已由列头声明）。
        spans += [s for s in engine.find(folded, mapping)
                  if s.type == "CASE_NO"]
    if not spans:
        return cell_text, 0
    chars = list(cell_text)
    count = apply_spans_to_chars(
        folded, spans, chars,
        pad_equal_length=(cfg.strategy != "placeholder"),
    )
    return "".join(chars), count


# r789 审计 F01：未映射列的兜底扫描类型——强结构类型（格式驱动、
# 内容确定，零误伤风险），与 engine._STRONG_STRUCTURED_TYPES 同口径。
_STRONG_STRUCTURED = frozenset({
    "ID_CARD", "PHONE", "EMAIL", "USCC", "BANK_CARD", "ACCOUNT",
    "PLATE", "CASE_NO", "PASSPORT", "OFFICER_ID", "DRIVER_LICENSE",
    "SOCIAL", "TAX_ID", "PROPERTY_CERT", "MEDICAL_ID", "MAC", "VIN",
    "IMEI",
})


def _redact_cell_strong(
    cell_text: str,
    engine: RedactionEngine,
    mapping: MappingStore,
    cfg: RedactConfig,
) -> tuple[str, int]:
    """r789：未映射列的兜底脱敏——只跑强结构类型（格式驱动零误伤）。

    手机号嵌在「生态环境局联系人(13739368801)」这类非映射列（角色/备注）
    里时，整列跳过会泄漏。强结构类型凭格式识别（11 位手机号/18 位
    身份证…），不依赖列语义，不会误伤普通文本。
    """
    if not cell_text or not cell_text.strip():
        return cell_text, 0
    folded = FoldedText(cell_text)
    spans = [s for s in engine.find(folded, mapping)
            if s.type in _STRONG_STRUCTURED]
    if not spans:
        return cell_text, 0
    chars = list(cell_text)
    count = apply_spans_to_chars(
        folded, spans, chars,
        pad_equal_length=(cfg.strategy != "placeholder"),
    )
    return "".join(chars), count


def _reclassify_strong_cell(
    cell_text: str,
    engine: RedactionEngine,
    mapping: MappingStore,
    cfg: RedactConfig,
    entity_type: str,
) -> tuple[str, int]:
    """r789 审计 F02/F03：强类型列被 ACCOUNT 规则误抢时的重分类兜底。

    账号规则 13-23 位宽匹配会抢走 18 位纯数字 USCC（「91410100
    7407005718」）与 18 位身份证——USCC/身份证校验位通过是强证据，
    按目标强类型重脱。USCC=18 位字母数字+校验；ID_CARD=15/18 位数字+校验。
    """
    from ..rules import is_valid_uscc, is_valid_id_card
    import re as _re
    s = cell_text.strip()
    if entity_type == "USCC":
        if not _re.fullmatch(r"\d{18}", s) and not _re.fullmatch(
                r"[0-9A-HJ-NPQRTUWXY]{18}", s):
            return cell_text, 0
        if not is_valid_uscc(s):
            return cell_text, 0
    elif entity_type == "ID_CARD":
        if not _re.fullmatch(r"\d{15}|\d{17}[\dXx]", s):
            return cell_text, 0
        if not is_valid_id_card(s):
            return cell_text, 0
    elif entity_type == "CASE_NO":
        # r798/r801 审计：案号列单元格——引擎可能不识别长格式案号
        # （「(2026)场监督管理局行政处罚决定书_8220601」被判 ORG+AMOUNT），
        # 列头已声明案号语义，整格按 CASE_NO 假名脱（不依赖引擎再识别）。
        from ..pseudonym import PseudonymGenerator
        _gen = PseudonymGenerator()
        _new = _gen.generate("CASE_NO", cell_text.strip(), seq=1)
        if _new != cell_text:
            return _new, 1
        return cell_text, 0
    else:
        return cell_text, 0
    folded = FoldedText(cell_text)
    spans = [s for s in engine.find(folded, mapping)
             if s.type in ("USCC", "ID_CARD", "ACCOUNT", "CASE_NO")]
    if not spans:
        return cell_text, 0
    chars = list(cell_text)
    count = apply_spans_to_chars(
        folded, spans, chars,
        pad_equal_length=(cfg.strategy != "placeholder"),
    )
    return "".join(chars), count


def redact_csv(
    src: str,
    dst: str,
    engine: RedactionEngine,
    mapping: MappingStore,
    cfg: RedactConfig,
    log: Callable[[str], None] | None = None,
) -> tuple[int, list[str]]:
    """CSV 列级脱敏。返回 (替换处数, 备注列表)。"""
    notes: list[str] = []
    ensure_dest_dir(dst)

    raw = _read(src)
    if not raw.strip():
        return 0, notes

    delimiter = _detect_delimiter(raw)
    reader = csv.reader(io.StringIO(raw), delimiter=delimiter)
    rows = list(reader)
    if len(rows) < 2:
        # 单行 CSV 无列头语义，退回纯文本脱敏
        from .txt_handler import redact_text_in_memory
        result, count = redact_text_in_memory(raw, engine, mapping)
        with open(dst, "w", encoding="utf-8", newline="") as fh:
            fh.write(result)
        return count, notes

    # r793 审计 F01：行政处罚公示 CSV 首行是标题行（「株洲市税务局第二稽查局
    # 税务行政处罚公示信息表,,,」），真实列头在第 2 行——rows[0] 当列头会全 None，
    # 致 ORG/PERSON 语义列整列跳过（仅强结构兜底跑，USCC 脱而公司名/法人漏）。
    # 自动选列头行：前 3 行里映射命中数最多者（标题行命中 0，列头行命中多）。
    header = rows[0]
    col_entities: list[str | None] = []
    best_hits = sum(1 for h in header if _detect_column_entity(h))
    best_idx = 0
    for ridx in range(1, min(3, len(rows))):
        hits = sum(1 for h in rows[ridx] if _detect_column_entity(h))
        if hits > best_hits:
            best_hits, best_idx = hits, ridx
    if best_idx > 0:
        header = rows[best_idx]
    for h in header:
        col_entities.append(_detect_column_entity(h))

    total = 0
    for row in rows[best_idx + 1:]:  # r794：数据行从列头行之后开始——
    # 固定 rows[1:] 会在列头行=rows[1] 时把列头当数据脱敏（「法定代表人姓名」→
    # 「法定代表人陶晓」）
        for i, cell in enumerate(row):
            if i >= len(col_entities):
                break
            entity = col_entities[i]
            if entity is None:
                # r789 审计 F01：未映射列（角色/备注等）也可能藏强 PII——
                # 手机号嵌在「生态环境局联系人(13739368801)」整列被跳过。
                # 强结构类型兜底扫描（格式驱动、零误伤），不跑全类型。
                new_cell, count = _redact_cell_strong(cell, engine, mapping, cfg)
                if count:
                    row[i] = new_cell
                    total += count
                continue
            _is_free = header[i].strip() in _FREE_TEXT_HEADERS
            new_cell, count = _redact_cell(cell, engine, mapping, entity, cfg,
                                           free_text=_is_free)
            if not count and entity == "USCC":
                # r798 审计 F01：USCC 列单元格校验位失败（如 92420104MA49L07T92）
                # 被 _redact_cell 跳过——但列头已声明 USCC 语义，即使校验位
                # 失败也按 USCC 假名脱（可能是真实代码但校验位算法不覆盖该格式）。
                from ..pseudonym import PseudonymGenerator
                _gen = PseudonymGenerator()
                _new = _gen.generate("USCC", cell.strip(), seq=1)
                if _new != cell:
                    new_cell, count = _new, 1
            if not count and entity in ("ID_CARD", "CASE_NO"):
                # r789 审计 F02/F03：强类型列被 ACCOUNT 误抢——校验位通过
                # 是强证据，按目标强类型重分类重脱。
                new_cell, count = _reclassify_strong_cell(
                    cell, engine, mapping, cfg, entity)
            if count:
                row[i] = new_cell
                total += count

    # 写回（保留分隔符与编码）
    output = io.StringIO()
    writer = csv.writer(output, delimiter=delimiter, lineterminator="\n")
    writer.writerows(rows)
    with open(dst, "w", encoding="utf-8", newline="") as fh:
        fh.write(output.getvalue())

    if log:
        detected = [h for h, e in zip(header, col_entities) if e]
        log("CSV 列级脱敏：%d 列识别实体类型 %s" % (
            len(detected), ", ".join(detected) if detected else "无"))
    return total, notes
