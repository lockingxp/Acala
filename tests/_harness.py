"""测试共享基座（r483：自 run.py 抽出）。

内容：断言计数器（check/skip/_PASS/_FAIL/_SKIP）、17 个共享夹具、
测试注册表（_TEST_SEQUENCE/_TEST_COST/_HEAVY_TESTS/_CPU_BOUND/
_KERNEL_EXCLUSIVE/_LEGACY_SCHED）与 LPT 分片（_balance_shards）。
run.py 与各 _tests_*.py 都从本模块导入——计数器只有一份（_harness
模块全局），父进程与分片子进程各自实例化一份，互不串号。

`import *` 由 __all__ 精确控制（含下划线内部符号，测试直接引用）。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from typing import List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from redact.config import (DEFAULT_ENABLED, ENTITY_LABELS, GUI_HIDDEN_TYPES,
                           RedactConfig, report_path_for)
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText
from redact import pipeline, ner as ner_mod
from tests import _mkdocx


# ---------------------------------------------------------------- 极简断言

_PASS = 0
_FAIL = 0
_SKIP = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  [PASS] {name}")
    else:
        _FAIL += 1
        print(f"  [FAIL] {name}  {extra}")


def counters() -> tuple:
    """当前断言计数快照（r483）。

    `import *` 是**值拷贝**——_tests 模块里裸读 _PASS 拿到的是导入时刻
    的旧值；需要在用例内读活值（如 r100 的前后差分断言）时调用本函数。
    """
    return (_PASS, _FAIL, _SKIP)


def skip(name: str, reason: str) -> None:
    """显式跳过（r86）：环境资源不足时不该让整套回归崩掉。

    8GB 机器上「提交内存」（RAM + 页文件）常被占满，OCR 模型可能加载
    失败（onnxruntime bad allocation）。这属于环境限制而非代码缺陷，
    故跳过并**明确标注**——不静默吞掉，也不让整轮回归挂掉。
    """
    global _SKIP
    _SKIP += 1
    print(f"  [SKIP] {name} —— {reason}")


def _cfg_all_formats(**kwargs):
    """r364：测试专用 cfg——显式纳入图片/PDF/OFD（产品默认已改为跳过）。

    这些测试验证的是各格式处理链路本身，不是默认值；产品默认值由
    test_format_switch_defaults 单独守护。kwargs 透传 RedactConfig 参数
    （如 use_ner="off" 保持原测试语义）。
    """
    from redact.config import RedactConfig
    c = RedactConfig(**kwargs)
    c.skip_images = False
    c.skip_pdf = False
    c.skip_ofd = False
    return c


def _valid_id_18(first17: str) -> str:
    """根据前 17 位算出第 18 位校验码（GB 11643-1999）。"""
    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    s = sum(int(d) * w for d, w in zip(first17, weights))
    code = (12 - (s % 11)) % 11
    return first17 + ("X" if code == 10 else str(code))


def strip_blanks(s: str) -> str:
    return "".join(c for c in s if c != "\x00")


# ---------------------------------------------------------------- 测试 2b：PDF 真清洗 + 可逆还原

def _make_pdf(path: str, text: str) -> None:
    """用 reportlab 生成一张含中文的 PDF（r100：跨平台字体夹具）。

    旧实现只找 Windows 字体并 ``cn or "Helvetica"``，Linux 上源 PDF 的
    中文从一开始就是 ■ —— 这是「还原后姓名复活」假失败的第一因。现在
    统一走 tests/font_fixture.py + redact.formats.cnfont。
    """
    import sys as _sys

    _tests_dir = os.path.dirname(os.path.abspath(__file__))
    if _tests_dir not in _sys.path:
        _sys.path.insert(0, _tests_dir)
    from font_fixture import make_pdf

    make_pdf(path, text)


def _pdf_text(path: str) -> str:
    import pypdfium2 as pdfium

    with pdfium.PdfDocument(path) as pdf:
        return pdf[0].get_textpage().get_text_range()


# ---------------------------------------------------------------- 测试 6：reclassify + 仲裁同分 tie-break

class _MockNer:
    """固定输出的假 NER：predict 返回构造时给定的 (etype, s, e, score) 序列。"""

    def __init__(self, hits):
        self._hits = hits

    def predict(self, text, exclude=None):
        return list(self._hits)


def _write_test_docx(path: str, text: str) -> None:
    """最小可用 .docx（标准 OOXML，所有元素带 w: 前缀），供测试使用。"""
    import zipfile
    import xml.etree.ElementTree as ET
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    ET.register_namespace("w", W)
    doc = ET.Element(f"{{{W}}}document")
    body = ET.SubElement(doc, f"{{{W}}}body")
    p = ET.SubElement(body, f"{{{W}}}p")
    r = ET.SubElement(p, f"{{{W}}}r")
    t = ET.SubElement(r, f"{{{W}}}t")
    t.text = text
    buf = ET.tostring(doc, encoding="UTF-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '</Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   '</Relationships>')
        z.writestr("word/document.xml", buf.decode("utf-8"))


def _r115_tilted_box(x, y, w, h, ang=0.0):
    """构造 4 点框（左上起顺时针）；ang>0 上沿绕左上点倾斜。"""
    import math as _m
    a = _m.radians(ang)
    dx, dy = w * _m.cos(a), w * _m.sin(a)
    return [[x, y], [x + dx, y + dy], [x + dx, y + dy + h], [x, y + h]]


def _pairwise_matrix(params: dict) -> list:
    """贪心成对覆盖（pairwise / all-pairs）：返回组合列表，使任意两个参数的
    任意取值组合至少被一个用例覆盖。

    背景（r119 开关组合测试）：全部排列组合随参数指数增长——本文 12 个开关
    全排列即 4 × 2^11 = 8192 种，单跑数小时；业界（IEEE 24765 / ACTS /
    pairwise.org）对配置空间验证的通行降维是成对覆盖：绝大多数缺陷由
    **两个参数的交互**触发，两两覆盖后剩余风险主要靠 targeted 全排列
    （见本节 B 组 strategy × write_mapping × verify_output 全笛卡尔）。
    结果确定（同参数表必得同矩阵），可复现。
    """
    names = list(params)
    uncovered = set()
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            for va in params[a]:
                for vb in params[b]:
                    uncovered.add((a, va, b, vb))

    def _covered(combo, pairs):
        return {p for p in pairs
                if p[0] in combo and p[2] in combo
                and combo[p[0]] == p[1] and combo[p[2]] == p[3]}

    combos = []
    while uncovered:
        combo = {}
        for n in names:
            best, best_n = params[n][0], -1
            for v in params[n]:
                trial = dict(combo)
                trial[n] = v
                k = len(_covered(trial, uncovered))
                if k > best_n:
                    best, best_n = v, k
            combo[n] = best
        if not _covered(combo, uncovered):
            # 回退（多值参数下贪心可能 0 新覆盖）：直接钉住一对未覆盖取值。
            # 必须 sorted()：集合迭代顺序受 PYTHONHASHSEED 影响，跨进程
            # 不确定会让同一参数表产出不同矩阵（实测 18↔19 组），破坏可复现性。
            a, va, b, vb = sorted(uncovered)[0]
            combo = {n: params[n][0] for n in names}
            combo[a], combo[b] = va, vb
        combos.append(combo)
        uncovered -= _covered(combo, uncovered)
    return combos


def _raises(fn, exc_type) -> bool:
    """测试辅助：调用 fn 是否抛出指定异常类型（只捕获目标类型，不吞异常）。"""
    try:
        fn()
    except exc_type:
        return True
    except Exception:
        return False
    return False


def _build_cfb_min(streams, mini_cutoff=4096):
    """r355 测试助手：构造最小合法 CFB（MS-CFB）内存文件。

    streams: list[(path, bytes)]，路径 "A/B" 中 A 为 storage（仅一层嵌套）。
    覆盖：常规流（>= cutoff）、迷你流（< cutoff）、嵌套 storage。
    仅用于测试 fixtures（手工构造 .msg），不是产品代码。
    """
    import struct as _struct

    SECT, MSECT = 512, 64
    ENDOFCHAIN, FREE = 0xFFFFFFFE, 0xFFFFFFFF
    sectors: list = []
    fat: list = []

    def alloc(data):
        data = bytes(data)
        data += b"\x00" * (SECT - len(data) % SECT) if len(data) % SECT else b""
        sectors.append(data)
        fat.append(ENDOFCHAIN)
        return len(sectors) - 1

    def chain(ids):
        for a, b in zip(ids, ids[1:]):
            fat[a] = b

    def dir_item(name, typ, left, right, child, start, size):
        enc = name.encode("utf-16-le") + b"\x00\x00"
        it = bytearray(128)
        it[0:64] = enc.ljust(64, b"\x00")[:64]
        _struct.pack_into("<H", it, 64, len(enc))
        it[66] = typ
        it[67] = 1
        _struct.pack_into("<III", it, 68, left, right, child)
        _struct.pack_into("<I", it, 116, start)
        _struct.pack_into("<Q", it, 120, size)
        return bytes(it)

    mini_buf = bytearray()
    place = {}
    for path, data in streams:
        if len(data) >= mini_cutoff:
            ids = [alloc(data[o:o + SECT]) for o in range(0, len(data), SECT)]
            chain(ids)
            place[path] = ("reg", ids[0], len(data))
        else:
            while len(mini_buf) % MSECT:
                mini_buf.append(0)
            start = len(mini_buf) // MSECT
            mini_buf.extend(data)
            while len(mini_buf) % MSECT:
                mini_buf.append(0)
            n = (len(data) + MSECT - 1) // MSECT
            place[path] = ("mini", start, len(data))
    if mini_buf:
        ids = [alloc(bytes(mini_buf[o:o + SECT]))
               for o in range(0, len(mini_buf), SECT)]
        chain(ids)
        root_start, root_size = ids[0], len(mini_buf)
    else:
        root_start, root_size = ENDOFCHAIN, 0
    mf_size = max((v[1] + (v[2] + MSECT - 1) // MSECT)
                  for v in place.values() if v[0] == "mini") \
        if any(v[0] == "mini" for v in place.values()) else 0
    mf = [ENDOFCHAIN] * max(mf_size, 1)
    for path, v in sorted(place.items()):
        if v[0] == "mini":
            first, n = v[1], (v[2] + MSECT - 1) // MSECT
            for i in range(n - 1):
                mf[first + i] = first + i + 1
    mf_raw = b"".join(_struct.pack("<I", x) for x in mf)
    mf_raw += b"\xff" * ((SECT - len(mf_raw) % SECT) % SECT)
    mf_ids = [alloc(mf_raw[o:o + SECT]) for o in range(0, len(mf_raw), SECT)]
    chain(mf_ids)
    tops: list = []
    subs: dict = {}
    for path, _data in streams:
        segs = path.split("/")
        start, size = place[path][1], place[path][2]
        if len(segs) == 1:
            tops.append((segs[0], 2, start, size))
        else:
            subs.setdefault(segs[0], []).append((segs[-1], start, size))
    for st, kids in subs.items():
        tops.append((st, 1, 0, 0))
    items = [(dir_item("Root Entry", 5, FREE, FREE,
                       1 if tops else FREE, root_start, root_size), 5)]
    dir_index_of = {}
    n_top = len(tops)
    for i, (name, typ, start, size) in enumerate(tops):
        right = i + 2 if i + 1 < n_top else FREE
        dir_index_of[name] = len(items)
        items.append((dir_item(name, typ, FREE, right, FREE, start, size), typ))
    sub_items = []
    for st, kids in subs.items():
        first_idx = len(items) + len(sub_items)
        for j, (name, start, size) in enumerate(kids):
            right = first_idx + j + 1 if j + 1 < len(kids) else FREE
            sub_items.append(dir_item(name, 2, FREE, right, FREE, start, size))
        it = bytearray(items[dir_index_of[st]][0])
        _struct.pack_into("<I", it, 76, first_idx)
        items[dir_index_of[st]] = (bytes(it), 1)
    final_items = [it[0] for it in items] + sub_items
    dir_raw = b"".join(final_items)
    dir_raw += b"\x00" * ((-len(dir_raw)) % SECT)
    dir_ids = [alloc(dir_raw[o:o + SECT])
               for o in range(0, len(dir_raw), SECT)]
    chain(dir_ids)
    n_pre = len(sectors)
    nfat = max(1, (4 * (n_pre + 2) + SECT - 1) // SECT)
    fat_ids = []
    fat_arr = fat + [ENDOFCHAIN] * nfat
    for _ in range(nfat):
        fat_ids.append(alloc(b""))
    raw = b"".join(_struct.pack("<I", x) for x in fat_arr)
    raw += b"\xfe" * (SECT * nfat - len(raw))
    for i, sid in enumerate(fat_ids):
        sectors[sid] = raw[i * SECT:(i + 1) * SECT]
    hdr = bytearray(SECT)
    hdr[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    _struct.pack_into("<H", hdr, 0x1E, 9)
    _struct.pack_into("<H", hdr, 0x20, 6)
    _struct.pack_into("<I", hdr, 0x2C, nfat)
    _struct.pack_into("<I", hdr, 0x30, dir_ids[0])
    _struct.pack_into("<I", hdr, 0x38, mini_cutoff)
    _struct.pack_into("<I", hdr, 0x3C, mf_ids[0])
    _struct.pack_into("<I", hdr, 0x40, len(mf_ids))
    _struct.pack_into("<I", hdr, 0x44, ENDOFCHAIN)
    _struct.pack_into("<I", hdr, 0x48, 0)
    for i in range(109):
        _struct.pack_into("<I", hdr, 0x4C + 4 * i,
                          fat_ids[i] if i < len(fat_ids) else FREE)
    return bytes(hdr) + b"".join(sectors)


def _struct_pack_filetime():
    """2026-01-01T00:00:00Z 的 FILETIME（1601 纪元 100ns）。"""
    import struct as _struct
    from datetime import datetime, timezone as _tz
    epoch = datetime(1601, 1, 1, tzinfo=_tz.utc)
    secs = (datetime(2026, 1, 1, tzinfo=_tz.utc) - epoch).total_seconds()
    return _struct.pack("<Q", int(secs * 10_000_000))


def _struct_pack_int(v):
    import struct as _struct
    return _struct.pack("<i", v)


_r419_prev = None  # 链式留痕：上一行的 hash


def _r419_rec(i: int) -> str:
    """r419：链式留痕记录（prev_hash 取上一行 hash，首行取 Genesis）"""
    import json as _json
    from redact.retention import _GENESIS, _record_hash

    global _r419_prev
    if _r419_prev is None:
        _r419_prev = _GENESIS
    rec = {"tool": "不动脱敏", "version": "1.0.201", "action": "test",
           "file": "m.map"}
    rec["prev_hash"] = _r419_prev
    rec["hash"] = _record_hash(rec)
    _r419_prev = rec["hash"]
    return _json.dumps(rec, ensure_ascii=False)


def os_path_missing(p: str) -> bool:
    import os as _os
    return not _os.path.isfile(p)


_TEST_SEQUENCE: List[str] = [
    "test_core_engine", "test_docx_e2e", "test_docx_formula", "test_pdf_restore",
    "test_low_confidence_review", "test_low_confidence_review_e2e", "test_ner_layering_and_offsets", "test_reclassify_and_tiebreak",
    "test_webgui_pure", "test_neg_fuzz", "test_neg_fuzz_ner", "test_fake_audit",
    "test_perf_budget", "test_ocr_enhance", "test_ocr_advanced_preprocess", "test_ocr_repair",
    "test_ocr_normalize", "test_ocr_low_quality_gate", "test_context_enhance", "test_optional_cert_coord",
    "test_gui_types_box", "test_scan_pollution_skip", "test_audit_e2e", "test_id_card_suspect",
    "test_ocr_degraded_notice", "test_adaptive_ner_tier", "test_ofd_support", "test_ofd_image",
    "test_xlsx_image", "test_tiff_multipage", "test_rtf", "test_ner_tier_labels_unique",
    "test_format_switch_defaults", "test_gui_layout_structure", "test_surname_strategy", "test_report_disclosure_notice",
    "test_seal_detection", "test_no_mapping_by_default", "test_r94_speed_round_fixes", "test_r95_ofd_and_faces",
    "test_r97_output_audit", "test_r98_audit_index", "test_r99_sync_desktop", "test_r100_cnfont",
    "test_review_workbench", "test_webgui_review", "test_review_edge_cases", "test_manual_fill",
    "test_manual_suspect_no_contradiction", "test_blacklist_wordlist", "test_r109_gui_wordlist_ui", "test_about_and_strategy",
    "test_j0258_review_risk",
    "test_j0258_gui_wiring",
    "test_r110_adaptive_workers", "test_r111_pdf_threadsafe_cancel", "test_r113_unicode_hardening", "test_r115_watermark_filter",
    "test_r117_amount_and_dates", "test_r119_birthday_link", "test_r119_ocr_sidecar", "test_r119_switch_matrix",
    "test_r121_material_routing", "test_r124_image_ocr_sidecar", "test_r125_split_ocr_sidecar", "test_r128_pdfium_status",
    "test_r235_onnx_status", "test_r180_origin_provenance", "test_r131_review_enhance", "test_r133_atomic_and_progress_limits",
    "test_r136_formula_transform", "test_r137_formula_hardening", "test_r328_gui_advanced_switches", "test_r329_gui_theme",
    "test_r330_overlaps_optimized_equivalence", "test_r331_jieba_backend", "test_r138_no_scrollbars_and_readme", "test_r139_cross_industry_materials",
    "test_r140_material_profile_ui", "test_r151_offline_integrity", "test_r152_integrity_ui_and_dep_review", "test_structural_residual",
    "test_r161_deep_residual", "test_r163_report_json", "test_r164_presets", "test_r171_reliability",
    "test_r173_sharded_batch", "test_r353_selection_mark", "test_r354_batch_report_aggregate", "test_r174_shard_byte_equality",
    "test_r197_shard_split_equality", "test_r199_shard_crossproc", "test_r201_seq_collision_resistance", "test_r176_folder_naming",
    "test_pptx", "test_gif_multipage", "test_odf", "test_html",
    "test_eml", "test_r355_msg", "test_r356_qthread_and_pdfium_lock", "test_r357_embedded_image_fail_closed",
    "test_r358_diag_and_button_timing", "test_svg", "test_xml", "test_svg_harden",
    "test_html_harden", "test_r204_prune_stale", "test_r547_upload_node_id",
    "test_r559_xlsx_formula_cache",
    "test_r205_pdf_full_rewrite", "test_r205_ocr_models_pinned",
    "test_r205_nfkc_pre_detection", "test_r209_strip_link_annotations", "test_r213_strip_dangerous_annotations", "test_r218_map_stats",
    "test_r222_audit_ledger", "test_r226_evidence_bundle", "test_r239_ner_degraded_notice", "test_r244_residual_count_bars",
    "test_r259_pypdf_floor", "test_j783_pth_exec_audit", "test_r261_tmp_cleanup", "test_r265_batch_dir_cleanup", "test_r269_state_write_concurrency",
    "test_r273_overlap_trim", "test_r277_image_metadata_strip", "test_r279_cpu_tier_arm", "test_r284_ner_label_guard_removed",
    "test_r289_six_entity_assertions", "test_r293_merge_same_type", "test_r297_birth_date_validation", "test_r301_whitelist_separator_normalization",
    "test_r305_invisible_chars", "test_r307_address_person_false_positive", "test_r334_pseudonym_randomization", "test_r335_mapping_requires_password",
    "test_r336_ai_restoration", "test_r337_seal_grading_and_trad_dict", "test_r339_password_strength", "test_r341_pseudonym_randomize_switch",
    "test_r359_zh_and_state_guards", "test_zh_output", "test_r362_noise_fixes_and_controls", "test_r364_dual_machine_owner",
    "test_r365_todo_input_handwritten_zone", "test_j0177_pseudonym_irreversibility", "test_j0175_pseudonym_conflict", "test_j0176_mosaic_risk",
    "test_j0004_pdf_signature_warning", "test_j0043_xlsx_pivot_cache", "test_j0008_ofd_signature_warning", "test_j0033_identifiability",
    "test_j0204_ocr_confusable_id", "test_j0198_minority_translit_name", "test_j0205_j0192_document_ids", "test_j0208_processing_labels",
    "test_j0201_mapping_retention", "test_j0063_ocr_deskew_coords", "test_j0017_watermark_traceability", "test_j0163_competitor_entities",
    "test_j0390_geo_alias", "test_r395_geo_collision_retry", "test_j0391_ole_leak_gate", "test_j0392_mapping_reuse_and_dates",
    "test_j0392_docx_field_and_empty_audit", "test_j0393_evidence_verify", "test_r394_cli_evidence_passthrough", "test_r396_empty_salt_roundtrip",
    "test_r410_isolated_date_and_cross_type", "test_r398_date_pseudonym_determinism", "test_r400_ole_offset_deadcode", "test_r401_audit_ole_offset", "test_r406_restore_text_and_exit_code", "test_j816_restore_verify",
    "test_r407_mapping_atomic_and_watchdog", "test_r404_watermark_perf_and_validation",
    "test_r411_gui_worker_offload",
    "test_r411_webgui_jobs_eviction",
    "test_r412_noise_iteration_r003",
    "test_r419_open_handle_leaks",
    "test_r419_shards_never_empty",
    "test_r419_empty_codes_bad_serial",
    "test_r423_shard_jobs_safety",
    "test_r423_toolchain_subprocess_timeout",
    "test_r424_cost_model_localized",
    "test_r005_role_anchored_person",
    "test_r006_cross_file_propagation",
    "test_r006_legal_phrase_protection",
    "test_r006_date_amount_channels",
    "test_r006_person_org_boundary",
    "test_r006_hotline_protection",
    "test_r432_security_code_linkage",
    "test_r007_case_subject_recall",
    "test_r007_case_no_and_filename",
    "test_r008_audit_fixes",
    "test_r435_leftover_fixes",
    "test_r462_mapping_recall_multispan",
    "test_r009_audit_fixes",
    "test_r424_memory_sync_toolchain",
    "test_r427_measure_cpu_bound_entry",
    "test_r427_toolchain_fail_closed",
    "test_r431_gui_default_labels",
    "test_r434_config_malformed_safe",
    "test_r435_ledger_verify_robust",
    "test_r436_webgui_build_cfg_guard",
    "test_r437_review_input_guard",
    "test_r438_clipboard_html_guard",
    "test_r440_partial_output_cleanup",
    "test_r448_rtf_io_failure_reported",
    "test_r015_org_fragment_recall",
    "test_r015_audit_fixes",
    "test_r441_embedded_image_and_quit",
    "test_r443_renamed_output_found",
    "test_r444_batch_workers_auto_tier",
    "test_r446_audit_fixes",
    "test_r447_gui_switch_layout",
    "test_r448_scan_switch_covers_pdf",
    "test_r450_scan_unredacted_alert",
    "test_r450_regression_arch_and_mapping",
    "test_r451_prescan_full_coverage",
    "test_r016_audit_fixes",
    "test_r452_address_privacy",
    "test_r452_audit_fixes",
    "test_r017_audit_fixes",
    "test_r453_cross_block_stitch",
    "test_r018_audit_fixes",
    "test_r019_audit_fixes",
    "test_r456_org_alias_merge",
    "test_r020_audit_fixes",
    "test_r457_audit_fixes",
    "test_r468_noise_salvage",
    "test_r469_org_key_hygiene",
    "test_r470_fuzz_fn_fixes",
    "test_r022_audit_fixes",
    "test_r473_placeholder",
    "test_r475_audit_fixes",
    "test_r466_john_audit_fixes",
    "test_r021_audit_fixes",
    "test_r483_audit_p1_fixes",
    "test_r487_pseudonym_style",
    "test_r486_audit_fixes",
    "test_r488_product_entities",
    "test_r489_pseudonym_pools",
    "test_r490_category_selfcheck_coverage",
    "test_r491_modules_independent_import",
    "test_r779_audit_gap_fixes",
    "test_pii_bench_noise",
    "test_latin_pseudonym",
    "test_en_person_names",
    "test_public_figures_whitelist",
    "test_r672_case_no_crossline",
    "test_r673_alias_crossline",
    "test_r674_fragment_of_longer_key",
    "test_r675_yu_sentence_initial_verb",
    "test_r530_skipchar_recall",
    "test_r534_firewall_and_style",
    "test_r535_legacy_doc_output",
    "test_r537_known_cov_ordered",
    "test_r543_custom_patterns",
    "test_r563_product_formulation",
    "test_r585_audit_pseudo_cover",
    "test_r755_shared_map_pseudo_collision",
    "test_r585_org_lead_trim",
    "test_r612_judicial_name_split",
    "test_r820_name_tail_xu_bing",
    "test_r821_responsible_business_word",
    "test_r822_csv_header_org_mapping",
    "test_en_title_names_r732", "test_email_glue_r825", "test_adjacent_pii_glue_r826", "test_rare_tail_names_r828", "test_r829_person_recall_fixes", "test_r830_rare_tail_names",
    "test_r613_regex_guard",
    "test_r614_surname_anon",
    "test_r623_crossline_case_no",
    "test_j762_crossline_person",
    "test_j761_judicial_prefix_org",
    "test_j761c_crossline_known_key",
    "test_j770_deterministic_mapping_under_shuffle",
    "test_j0273_audit_gate",
    "test_r632_crossline_org",
    "test_r636_count_pct_guards",
    "test_r645_cjk_key_digit_continuation",
    "test_r666_yu_prep_trim",
    "test_r669_digit_tail_compound",
    "test_r670_zero_qty_cell",
    "test_r625_adjacent_case_no",
    "test_r626_crossline_case_guard",
    "test_r627_amount_id_context",
]
# 各测试耗时表（秒，来自 r408 cProfile；新测试缺省 1.0，用于并行均衡分割）
_TEST_COST: dict = {
    "test_core_engine": 0.02, "test_docx_e2e": 2.86, "test_docx_formula": 0.18, "test_pdf_restore": 0.6,
    "test_low_confidence_review": 0.00, "test_low_confidence_review_e2e": 0.15, "test_ner_layering_and_offsets": 1.32, "test_reclassify_and_tiebreak": 0.00,
    "test_webgui_pure": 0.21, "test_neg_fuzz": 0.17, "test_neg_fuzz_ner": 5.0, "test_fake_audit": 0.02,
    "test_perf_budget": 0.17, "test_ocr_enhance": 0.23, "test_ocr_advanced_preprocess": 45.7, "test_ocr_repair": 0.00,
    "test_ocr_normalize": 0.08, "test_ocr_low_quality_gate": 44.4, "test_context_enhance": 0.00, "test_optional_cert_coord": 0.01,
    "test_gui_types_box": 0.93, "test_scan_pollution_skip": 0.67, "test_audit_e2e": 0.42, "test_id_card_suspect": 0.20,
    "test_ocr_degraded_notice": 0.00, "test_adaptive_ner_tier": 0.00, "test_ofd_support": 0.25, "test_ofd_image": 7.6,
    "test_xlsx_image": 7.4, "test_tiff_multipage": 17.2, "test_rtf": 0.16, "test_ner_tier_labels_unique": 0.01,
    "test_format_switch_defaults": 0.01, "test_gui_layout_structure": 0.00, "test_surname_strategy": 0.05, "test_report_disclosure_notice": 0.00,
    "test_seal_detection": 0.13, "test_no_mapping_by_default": 0.22, "test_r94_speed_round_fixes": 3.13, "test_r95_ofd_and_faces": 0.67,
    "test_r97_output_audit": 0.22, "test_r98_audit_index": 0.07, "test_r99_sync_desktop": 2.90, "test_r100_cnfont": 0.77,
    "test_review_workbench": 0.41, "test_webgui_review": 0.46, "test_review_edge_cases": 1.87, "test_manual_fill": 1.13,
    "test_manual_suspect_no_contradiction": 0.29, "test_blacklist_wordlist": 0.22, "test_r109_gui_wordlist_ui": 0.26, "test_about_and_strategy": 0.26,
    "test_j0258_review_risk": 0.02,
    "test_j0258_gui_wiring": 0.50,
    "test_r110_adaptive_workers": 0.22, "test_r111_pdf_threadsafe_cancel": 0.32, "test_r113_unicode_hardening": 0.01, "test_r115_watermark_filter": 3.3,
    "test_r117_amount_and_dates": 2.43, "test_r119_birthday_link": 0.01, "test_r119_ocr_sidecar": 7.8, "test_r119_switch_matrix": 48.0,
    "test_r121_material_routing": 0.99, "test_r124_image_ocr_sidecar": 5.2, "test_r125_split_ocr_sidecar": 12.6, "test_r128_pdfium_status": 0.27,
    "test_r235_onnx_status": 0.03, "test_r180_origin_provenance": 0.07, "test_r131_review_enhance": 0.56, "test_r133_atomic_and_progress_limits": 0.57,
    "test_r136_formula_transform": 0.09, "test_r137_formula_hardening": 0.01, "test_r328_gui_advanced_switches": 0.36, "test_r329_gui_theme": 0.34,
    "test_r330_overlaps_optimized_equivalence": 0.16, "test_r331_jieba_backend": 0.03, "test_r138_no_scrollbars_and_readme": 0.35, "test_r139_cross_industry_materials": 0.34,
    "test_r140_material_profile_ui": 0.32, "test_r151_offline_integrity": 0.27, "test_r152_integrity_ui_and_dep_review": 0.55, "test_structural_residual": 0.13,
    "test_r161_deep_residual": 0.18, "test_r163_report_json": 0.10, "test_r164_presets": 0.03, "test_r171_reliability": 3.5,
    "test_r173_sharded_batch": 0.06, "test_r353_selection_mark": 0.07, "test_r354_batch_report_aggregate": 0.09, "test_r174_shard_byte_equality": 16.4,
    "test_r197_shard_split_equality": 27.0, "test_r199_shard_crossproc": 41.4, "test_r201_seq_collision_resistance": 0.67, "test_r176_folder_naming": 0.27,
    "test_pptx": 0.13, "test_gif_multipage": 37.6, "test_odf": 0.16, "test_html": 0.18,
    "test_eml": 0.26, "test_r355_msg": 0.28, "test_r356_qthread_and_pdfium_lock": 0.09, "test_r357_embedded_image_fail_closed": 0.13,
    "test_r358_diag_and_button_timing": 0.08, "test_svg": 0.16, "test_xml": 0.18, "test_svg_harden": 0.34,
    "test_html_harden": 0.34, "test_r204_prune_stale": 0.02,
    "test_r547_upload_node_id": 0.02, "test_r559_xlsx_formula_cache": 0.05, "test_r205_pdf_full_rewrite": 0.18,
    "test_r205_ocr_models_pinned": 0.01,
    "test_r205_nfkc_pre_detection": 0.00, "test_r209_strip_link_annotations": 0.18, "test_r213_strip_dangerous_annotations": 0.17, "test_r218_map_stats": 0.95,
    "test_r222_audit_ledger": 0.26, "test_r226_evidence_bundle": 0.36, "test_r239_ner_degraded_notice": 0.00, "test_r244_residual_count_bars": 0.00,
    "test_r259_pypdf_floor": 0.00, "test_j783_pth_exec_audit": 0.10, "test_r261_tmp_cleanup": 0.13, "test_r265_batch_dir_cleanup": 0.13, "test_r269_state_write_concurrency": 3.4,
    "test_r273_overlap_trim": 0.00, "test_r277_image_metadata_strip": 0.29, "test_r279_cpu_tier_arm": 0.00, "test_r284_ner_label_guard_removed": 0.00,
    "test_r289_six_entity_assertions": 0.00, "test_r293_merge_same_type": 0.00, "test_r297_birth_date_validation": 0.00, "test_r301_whitelist_separator_normalization": 0.00,
    "test_r305_invisible_chars": 0.00, "test_r307_address_person_false_positive": 0.00, "test_r334_pseudonym_randomization": 0.00, "test_r335_mapping_requires_password": 0.78,
    "test_r336_ai_restoration": 0.00, "test_r337_seal_grading_and_trad_dict": 0.01, "test_r339_password_strength": 0.05, "test_r341_pseudonym_randomize_switch": 0.54,
    "test_r359_zh_and_state_guards": 1.33, "test_zh_output": 0.96, "test_r362_noise_fixes_and_controls": 0.01, "test_r364_dual_machine_owner": 9.7,
    "test_r365_todo_input_handwritten_zone": 1.93, "test_j0177_pseudonym_irreversibility": 0.01, "test_j0175_pseudonym_conflict": 0.01, "test_j0176_mosaic_risk": 0.01,
    "test_j0004_pdf_signature_warning": 0.04, "test_j0043_xlsx_pivot_cache": 0.12, "test_j0008_ofd_signature_warning": 0.00, "test_j0033_identifiability": 0.01,
    "test_j0204_ocr_confusable_id": 0.00, "test_j0198_minority_translit_name": 0.00, "test_j0205_j0192_document_ids": 0.00, "test_j0208_processing_labels": 0.00,
    "test_j0201_mapping_retention": 2.12, "test_j0063_ocr_deskew_coords": 0.19, "test_j0017_watermark_traceability": 0.04, "test_j0163_competitor_entities": 0.00,
    "test_j0390_geo_alias": 0.00, "test_r395_geo_collision_retry": 0.00, "test_j0391_ole_leak_gate": 0.14, "test_j0392_mapping_reuse_and_dates": 0.04,
    "test_j0392_docx_field_and_empty_audit": 0.11, "test_j0393_evidence_verify": 0.57, "test_r394_cli_evidence_passthrough": 0.14, "test_r396_empty_salt_roundtrip": 0.00,
    "test_r410_isolated_date_and_cross_type": 0.00, "test_r398_date_pseudonym_determinism": 0.00, "test_r400_ole_offset_deadcode": 0.10, "test_r401_audit_ole_offset": 0.08,
    "test_r406_restore_text_and_exit_code": 0.05, "test_j816_restore_verify": 0.05, "test_r407_mapping_atomic_and_watchdog": 0.32, "test_r404_watermark_perf_and_validation": 4.1, "test_r411_gui_worker_offload": 0.03,
    "test_r411_webgui_jobs_eviction": 0.01,
    "test_r412_noise_iteration_r003": 0.5,
    "test_r419_open_handle_leaks": 0.2,
    "test_r419_shards_never_empty": 0.0, "test_r419_empty_codes_bad_serial": 0.0,
    "test_r423_shard_jobs_safety": 0.0,
    "test_r423_toolchain_subprocess_timeout": 0.0,
    "test_r424_cost_model_localized": 0.0,
    "test_r424_memory_sync_toolchain": 0.3,
    "test_r005_role_anchored_person": 0.0,
    "test_r006_cross_file_propagation": 0.0,
    "test_r006_legal_phrase_protection": 0.0,
    "test_r006_date_amount_channels": 0.0,
    "test_r006_person_org_boundary": 0.0,
    "test_r006_hotline_protection": 0.0,
    "test_r432_security_code_linkage": 0.0,
    "test_r007_case_subject_recall": 0.0,
    "test_r007_case_no_and_filename": 0.0,
    "test_r008_audit_fixes": 0.0,
    "test_r435_leftover_fixes": 0.0,
    "test_r462_mapping_recall_multispan": 0.05,
    "test_r009_audit_fixes": 0.0,
    "test_r427_measure_cpu_bound_entry": 0.0,
    "test_r427_toolchain_fail_closed": 0.3,
    "test_r431_gui_default_labels": 0.0,
    "test_r434_config_malformed_safe": 0.05,
    "test_r435_ledger_verify_robust": 0.05,
    "test_r436_webgui_build_cfg_guard": 0.05,
    "test_r437_review_input_guard": 0.05,
    "test_r438_clipboard_html_guard": 0.05,
    "test_r440_partial_output_cleanup": 0.05,
    "test_r448_rtf_io_failure_reported": 0.05,
    "test_r015_org_fragment_recall": 0.05,
    "test_r015_audit_fixes": 1.0,
    "test_r441_embedded_image_and_quit": 1.0,
    "test_r443_renamed_output_found": 1.0,
    "test_r444_batch_workers_auto_tier": 1.0,
    "test_r446_audit_fixes": 11.0,
    "test_r447_gui_switch_layout": 4.7,
    "test_r448_scan_switch_covers_pdf": 8.7,
    "test_r450_scan_unredacted_alert": 3.9,
    "test_r450_regression_arch_and_mapping": 1.0,
    "test_r451_prescan_full_coverage": 1.0,
    "test_r016_audit_fixes": 1.0,
    "test_r452_address_privacy": 1.0,
    "test_r452_audit_fixes": 1.0,
    "test_r017_audit_fixes": 1.0,
    "test_r453_cross_block_stitch": 1.0,
    "test_r018_audit_fixes": 1.0,
    "test_r019_audit_fixes": 1.0,
    "test_r456_org_alias_merge": 1.0,
    "test_r020_audit_fixes": 1.0,
    "test_r457_audit_fixes": 1.0,
    "test_r466_john_audit_fixes": 1.0,
    "test_r468_noise_salvage": 1.0,
    "test_r469_org_key_hygiene": 1.0,
    "test_r470_fuzz_fn_fixes": 1.0,
    "test_r022_audit_fixes": 1.0,
    "test_r473_placeholder": 1.0,
    "test_r475_audit_fixes": 1.0,
    "test_r021_audit_fixes": 1.0,
    "test_r483_audit_p1_fixes": 1.0,
    "test_r487_pseudonym_style": 3.0,
    "test_r486_audit_fixes": 2.0,
    "test_r488_product_entities": 1.0,
    "test_r489_pseudonym_pools": 1.0,
    "test_r490_category_selfcheck_coverage": 1.0,
    "test_r491_modules_independent_import": 22.0,
    "test_r779_audit_gap_fixes": 0.05,
    "test_pii_bench_noise": 0.05,
    "test_latin_pseudonym": 0.05,
    "test_en_person_names": 0.05,
    "test_public_figures_whitelist": 0.05,
    "test_r530_skipchar_recall": 1.0,
    "test_r534_firewall_and_style": 1.0,
    "test_r535_legacy_doc_output": 1.0,
    "test_r537_known_cov_ordered": 1.0,
    "test_r543_custom_patterns": 1.0,
    "test_r563_product_formulation": 1.0,
    "test_r585_audit_pseudo_cover": 1.0,
    "test_r755_shared_map_pseudo_collision": 1.0,
    "test_r585_org_lead_trim": 1.0,
    "test_r612_judicial_name_split": 1.0,
    "test_r820_name_tail_xu_bing": 1.0,
    "test_r821_responsible_business_word": 1.0,
    "test_r822_csv_header_org_mapping": 1.0,
    "test_en_title_names_r732": 1.0, "test_email_glue_r825": 0.5, "test_adjacent_pii_glue_r826": 0.5, "test_rare_tail_names_r828": 0.5, "test_r829_person_recall_fixes": 0.8, "test_r830_rare_tail_names": 0.4,
    "test_r613_regex_guard": 1.0,
    "test_r614_surname_anon": 1.0,
    "test_r623_crossline_case_no": 1.0,
    "test_j762_crossline_person": 1.0,
    "test_j761_judicial_prefix_org": 1.0,
    "test_j761c_crossline_known_key": 1.0,
    "test_j770_deterministic_mapping_under_shuffle": 1.0,
    "test_j0273_audit_gate": 0.02,
    "test_r632_crossline_org": 1.0,
    "test_r636_count_pct_guards": 1.0,
    "test_r645_cjk_key_digit_continuation": 1.0,
    "test_r666_yu_prep_trim": 1.0,
    "test_r669_digit_tail_compound": 1.0,
    "test_r670_zero_qty_cell": 1.0,
    "test_r625_adjacent_case_no": 1.0,
    "test_r626_crossline_case_guard": 1.0,
    "test_r672_case_no_crossline": 1.0,
    "test_r673_alias_crossline": 1.0,
    "test_r674_fragment_of_longer_key": 1.0,
    "test_r675_yu_sentence_initial_verb": 1.0,
    "test_r627_amount_id_context": 1.0,
}


# r410：重测试名单（分层门禁，数据来自逐测试实测 profile：dist/_test_ner_profile.py）。
# 实测串行全量 283.8s 中这 20 个占 255s（90%）——分片跨进程（r199/r197/r174
# 子进程反复启停）、OCR 真实推理（ocr_advanced/ocr_low_quality/r119_switch_matrix
# 的 rapidocr 全链路）、多页位图（tiff/gif 逐帧 OCR）、OCR 边车与水印性能。
# 这些测试守护的是格式/OCR/分片链路，与规则识别层正交；低配机器（协作机
# 8GB+2012 双核）日常验证用 --tier fast 只跑其余 151 个（实测 28.7s），
# 发版/合并前再跑完整层。
_HEAVY_TESTS: frozenset = frozenset({
    "test_gif_multipage", "test_neg_fuzz_ner", "test_ocr_advanced_preprocess", "test_ocr_low_quality_gate",
    "test_ofd_image", "test_pdf_restore", "test_r115_watermark_filter", "test_r119_ocr_sidecar",
    "test_r119_switch_matrix", "test_r124_image_ocr_sidecar", "test_r125_split_ocr_sidecar", "test_r171_reliability",
    "test_r174_shard_byte_equality", "test_r197_shard_split_equality", "test_r199_shard_crossproc", "test_r269_state_write_concurrency",
    "test_r364_dual_machine_owner", "test_r404_watermark_perf_and_validation", "test_tiff_multipage", "test_xlsx_image",
})


# r424：CPU 密集测试——必须**先串行跑完**再上并行分片。
# 依据（r424 实测，4 核机）：这 20 项含 OCR 真实推理 / native 多页位图 /
# 跨进程分片，单测即可吃满 4 核；3 片并行时互相争抢，实测并行 215s
# **比串行 163s 还慢**。把它们集中串行、让轻测试独享并行，才是正收益。
# 内嵌子进程的三项（r199/r197/r174）也在此列——集中串行可避免嵌套进程风暴
# （实测分散到三片各 1 个：全量 448s → 597s）。
_CPU_BOUND: frozenset = frozenset(_HEAVY_TESTS) | frozenset({
    "test_r199_shard_crossproc",
    "test_r197_shard_split_equality",
    "test_r174_shard_byte_equality",
})


# r450：真·核独占项（并发加速比 ≥ 1.0，即与其它任务同跑不吃亏也不占优）。
# 依据（本机 4 逻辑核实测，各项「单跑 vs 与一路并发」之比）：
#   r199_shard_crossproc 1.01、r197_shard_split_equality 1.03、
#   tiff_multipage 1.07、ofd_image 1.22、r269_state_write 1.00、
#   xlsx_image 0.98、r171_reliability 0.97、r404_watermark 0.94、
#   r125_split_ocr_sidecar 0.94、r364_dual_machine_owner 0.89、
#   r119_switch_matrix 0.89 —— 这些与其它任务同跑不吃亏，放进并行池。
#   真正独占的只有跨进程/嵌套子进程三项（并发比 ≈1.0 且内部起子进程，
#   与并行分片同开会形成嵌套进程风暴）。
# r424 旧定案把 20 项全部串行，是基于「它们单测即可吃满 4 核」的粗粒度
# 判断；r450 逐项并发比实测显示其中 8 项并行反而快 26%~34%（如
# ocr_advanced_preprocess 26.6s→19.7s、gif_multipage 28.7s→20.1s、
# r174 16.4s→10.7s、ocr_low_quality_gate 18.5s→13.0s）。
# 故改为：核独占组串行（不与并行池同时开工），其余全部进并行池按实测成本分片。
_KERNEL_EXCLUSIVE: frozenset = frozenset({
    "test_r199_shard_crossproc",
    "test_r197_shard_split_equality",
    "test_r174_shard_byte_equality",
    # J-0264：吞吐守卫是 min-of-N 计时测试，并行分片 CPU 争抢会把 14-17 KB/s
    # 压到 7-11 KB/s 触发阈值 12 的假失败（独占 AB 实测 14.6-17.1 PASS；
    # 并发 1 路负载 10.9 FAIL）。放入 Phase 1 串行独占，保留阈值语义不重校。
    "test_perf_budget",
})


# r451：AB/BA 终验开关。REDACT_REGRESSION_LEGACY=1 时退回 r449 旧调度
# （_CPU_BOUND 全部 20 项串行、其余并行），同一成本表下隔离「调度划分」
# 这一个变量做新旧中位数对比；默认关闭，产品与日常回归零影响。
_LEGACY_SCHED = os.environ.get("REDACT_REGRESSION_LEGACY") == "1"


def _balance_shards(seq: List[str], jobs: int) -> List[List[str]]:
    """LPT 贪心分片：按实测成本降序放入当前最轻的分片，片内保持原顺序。

    r412：实测重标 _TEST_COST（173 项全量 cProfile 计时，总 382s）后，
    旧「前缀和切连续两段」改为多片 LPT——2 核 4 线程实测 3 片最优
    （337s vs 2 片 353s vs 串行 415s）。

    r419：jobs > 待测数量时，多出的分片只能拿到空序列——子进程的
    ``names[0]`` 与父进程的 ``by_tag[sh[0]]`` 各抽一次 ``IndexError``，
    整轮直接挂死。修法：把 jobs 收缩到实际待测数，空分片绝不可能出现。
    """
    # r423：jobs 接近待测数时，多数分片只能拿到 1 节或空片——起进程的开销
    # 远大于收益，且空片触发子/父两侧 names[0] IndexError。收缩到有效范围。
    jobs = max(1, min(jobs, (len(seq) + 1) // 2))
    if jobs == 1:
        return [list(seq)]
    # r423 实测结论：嵌套测试「分散到每片各 1 个」反而更慢——597s vs 原 LPT
    # 448s（+33%）。原因：3 个嵌套测试同时开花 = 同时 18+ 子进程争抢 4 核；
    # 原 LPT 恰好把 2 个嵌套测试堆到同一片串行执行，反而降低了峰值并发。
    # 故保留原 LPT（不聚集、不分散），只修 jobs 边界。此注释留作反向教训，
    # 防止后续再踩「分散嵌套测试」的想当然优化。
    costs = {n: _TEST_COST.get(n, 1.0) for n in seq}
    order = sorted(range(len(seq)), key=lambda i: -costs[seq[i]])
    loads = [0.0] * jobs
    assign: List[List[str]] = [[] for _ in range(jobs)]
    for i in order:
        k = loads.index(min(loads))
        assign[k].append(seq[i])
        loads[k] += costs[seq[i]]
    pos = {n: i for i, n in enumerate(seq)}
    return [sorted(a, key=lambda x: pos[x]) for a in assign]


def _w(name: str, text: str) -> None:
    with open(name, "w", encoding="utf-8") as fh:
        fh.write(text)


def _wb(name: str, data: bytes) -> None:
    with open(name, "wb") as fh:
        fh.write(data)


__all__ = [
    "ROOT", "check", "skip", "counters", "_w", "_wb",
    "_cfg_all_formats", "_valid_id_18", "strip_blanks", "_make_pdf",
    "_pdf_text", "_MockNer", "_write_test_docx", "_r115_tilted_box",
    "_pairwise_matrix", "_raises", "_build_cfb_min", "_struct_pack_filetime",
    "_struct_pack_int", "_r419_prev", "_r419_rec", "os_path_missing",
    "_TEST_SEQUENCE", "_TEST_COST", "_HEAVY_TESTS", "_CPU_BOUND",
    "_KERNEL_EXCLUSIVE", "_LEGACY_SCHED", "_balance_shards",
    "DEFAULT_ENABLED", "ENTITY_LABELS", "GUI_HIDDEN_TYPES", "RedactConfig",
    "report_path_for", "RedactionEngine", "MappingStore", "FoldedText",
    "pipeline", "ner_mod", "_mkdocx",
    "json", "os", "sys", "tempfile",
]
