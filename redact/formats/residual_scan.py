"""r156：PDF 取证级结构残留自检（只读，零联网、零新增依赖）。

设计前提
--------
r155 搜索轮核实：本工具现有 ``verify_output`` 只做「写盘后抽文本层比对」，
未覆盖结构级残留——Document Info / XMP 元数据、隐藏注释文本层（/Annots）、
嵌入对象（/EmbeddedFile）、增量更新（xref 多段追加，旧对象里的原文仍可被
恢复）。国际最佳实践（Adobe Sanitize / pdfid / ExifTool）把这类取证级残留
验证当作脱敏有效性的硬门槛。

本模块只做只读扫描，不改产物、不改 spans、不改 MappingStore。它与
``output_audit`` 的文本层比对（两者互补，都用 pypdf 只读打开）并列挂在
pipeline 写盘后的自检环节：

  * 检查 Document Info 里可能泄漏原文人名的字段（/Title /Author /Subject
    /Keywords，工具自填的 /Producer /Creator 不计）；
  * 检查 XMP 元数据是否存在（原始字节扫描 ``<x:xmpmeta`` / ``adobe:ns:meta/``
    / ``<?xpacket``，连 pypdf 解析失败的损坏 XMP 也能抓到）；
  * 检查每一页 /Annots 是否带文本（/FreeText /Text 等，隐藏注释层可在视觉
    黑块之外留存原文）；
  * 检查根 /Names /EmbeddedFiles 是否嵌入对象（附带原始字节 ``/EmbeddedFile``
    令牌兜底）；
  * 读取原始字节，统计 ``%%EOF`` 段数判定增量更新痕迹（旧修订里的原文对象
    可能仍可恢复）。

只返回计数与布尔标志、以及不含任何原文的人读摘要；绝不把任何原文内容写进
返回值 / 报告 / 日志。所有检测项都不改动文件，故默认链路产物逐字节不变、
e2e digest（仅哈希非 .txt 产物）不受影响。

API 真相（已在 pypdf 6.21.4 实测，非凭记忆）：
  * ``reader.metadata`` → DocumentInformation；``.get("/Title")`` 可读；
  * ``reader.xmp_metadata`` 解析失败时返回 None，故改用原始字节扫描更稳；
  * ``page.annotations`` 无注释时为 ``None``（必须判空，不能 len）；
  * ``reader.attachments`` → LazyDict，无嵌入文件时为 None / 空；
  * 增量更新 = 原始字节中 ``%%EOF`` 出现次数 >= 2。
"""
from __future__ import annotations

from dataclasses import dataclass

# 可能泄漏「人工录入原文」的 Document Info 字段；/Producer /Creator 属工具自填，
# 不计入，避免对正常产物制造噪音。
_LEAK_PRONE_INFO_FIELDS = ("/Title", "/Author", "/Subject", "/Keywords")

# 携带文本的注释子类型（隐藏注释文本层）。
_TEXT_ANNOT_SUBTYPES = frozenset({"/FreeText", "/Text", "/Stamp", "/Comment"})


# 计数条形的展示项：(标签, 字段名, 最小触发阈值)。阈值过滤「常态值」——
# 如增量段 >=2 才代表增量更新（单段是正常写入），避免 clean 场景误列。
_BAR_ITEMS: tuple = (
    ("注释", "annotation_count", 1),
    ("超链接", "link_annotation_count", 1),
    ("附件注释", "file_attachment_count", 1),
    ("嵌入文件", "embedded_file_count", 1),
    ("增量段", "incremental_sections", 2),
    ("表单值", "acroform_fields", 1),
    ("脚本", "javascript_actions", 1),
    ("OCG图层", "ocg_layers", 1),
)


@dataclass(frozen=True)
class ResidualScanResult:
    """一次 PDF 结构残留扫描的结论（只读，零原文内容）。

    r161 新增 7 个深层取证计数。判定口径刻意分两层：
      * **风险项**（升级 warn）：AcroForm 带值字段 / JavaScript 动作 / OCG 图层
        ——这三类是 Adobe Sanitize、WPS 隐写排查明确要清掉的隐藏载体；
      * **背景项**（只记数、不判残留）：嵌套 Form XObject / ToUnicode /
        子集字体 / MissingWidth——它们是正常排版产物（几乎每份中文 PDF 都有），
        若一律判残留会制造全线误报；但记录下来才能证明「深层结构确已遍历」，
        并给人工复核提供字体频次泄漏面的线索。
    所有计数都只统计「存在与否 / 个数」，绝不读取或返回任何原始内容。
    """

    status: str = "clean"            # clean | warn | error | skipped
    info_fields: tuple = ()          # 非空的可能泄漏 Info 字段名（去斜杠）
    xmp_present: bool = False
    annotation_count: int = 0
    link_annotation_count: int = 0   # r209/J3：/Subtype /Link 超链接注释（URI 可能含 PII）
    file_attachment_count: int = 0  # r213：/Subtype /FileAttachment 内嵌文件（可能含 PII）
    embedded_file_count: int = 0
    incremental_sections: int = 0    # %%EOF 段数（>=2 表示增量更新）
    note: str = ""
    # ---- r161 深层取证券计数（零原文）----
    acroform_fields: int = 0         # AcroForm 中带 /V 或 /DV 的字段数（风险项）
    javascript_actions: int = 0      # /JavaScript 与 /OpenAction / 页面 /AA（风险项）
    ocg_layers: int = 0              # /OCProperties /OCGs 可选内容图层（风险项）
    nested_form_xobjects: int = 0    # 嵌套 Form XObject 数（背景项）
    tounicode_fonts: int = 0         # 带 /ToUnicode 的字体数（背景项）
    subset_fonts: int = 0            # 子集字体（BaseFont 含 + 前缀）数（背景项）
    missing_width_fonts: int = 0     # 带 /MissingWidth 的字体数（背景项）

    @property
    def has_residual(self) -> bool:
        """是否检出任何结构级残留（error 也视为需关注）。

        注意：字体子集 / ToUnicode / Form XObject 属正常排版产物，不在此判定，
        只进 deep_summary() 供人工复核参考。
        """
        return bool(self.info_fields) or self.xmp_present \
            or self.annotation_count > 0 or self.link_annotation_count > 0 \
            or self.file_attachment_count > 0 \
            or self.embedded_file_count > 0 \
            or self.incremental_sections >= 2 \
            or self.acroform_fields > 0 or self.javascript_actions > 0 \
            or self.ocg_layers > 0 or self.status == "error"

    def deep_summary(self) -> str:
        """r161 深层取证覆盖度（只计数与固定标识，零原文）。"""
        return (
            f"深层取证：AcroForm字段{self.acroform_fields} / 动作{self.javascript_actions}"
            f" / OCG图层{self.ocg_layers} / FormXObject{self.nested_form_xobjects}"
            f" / ToUnicode字体{self.tounicode_fonts} / 子集字体{self.subset_fonts}"
            f" / MissingWidth字体{self.missing_width_fonts}"
        )

    def count_bars(self, width: int = 12) -> str:
        """把各类**非零**残留计数渲染成零原文的文本条形图，供报告一览分布。

        只读取计数与固定标签，绝不涉及任何原文内容。条长按相对峰值等比缩放
        （每项至少 1 格），便于一眼看出哪一类残留最突出。全为 0（含常态值被
        阈值过滤后为空）时返回空串，不污染 clean 场景的报告。
        """
        items = []
        for label, attr, threshold in _BAR_ITEMS:
            val = int(getattr(self, attr, 0) or 0)
            if val >= threshold:
                items.append((label, val))
        if not items:
            return ""
        peak = max(v for _label, v in items)
        parts = []
        for label, val in items:
            n = max(1, round(val / peak * width))
            parts.append(f"{label} {'#' * n} {val}")
        return " / ".join(parts)

    def summary(self) -> str:
        """不含任何原文的人读摘要，用于报告 / 备注。"""
        if self.status == "skipped":
            return f"结构残留自检：skipped（{self.note or '关闭'}）"
        if self.status == "error":
            return f"结构残留自检：error（{self.note or '解析失败'}）"
        tail = "；" + self.deep_summary()
        if not self.has_residual:
            return "结构残留自检：clean（无元数据/注释/嵌入文件/增量更新/表单值/脚本/图层）" + tail
        parts: list[str] = []
        if self.info_fields:
            parts.append("元数据:" + ",".join(self.info_fields))
        if self.xmp_present:
            parts.append("XMP")
        if self.annotation_count:
            parts.append(f"注释{self.annotation_count}处")
        if self.link_annotation_count:
            parts.append(f"超链接注释{self.link_annotation_count}处")
        if self.file_attachment_count:
            parts.append(f"附件注释{self.file_attachment_count}处")
        if self.embedded_file_count:
            parts.append(f"嵌入文件{self.embedded_file_count}")
        if self.incremental_sections >= 2:
            parts.append(f"增量更新{self.incremental_sections}段")
        if self.acroform_fields:
            parts.append(f"表单值{self.acroform_fields}项")
        if self.javascript_actions:
            parts.append(f"脚本动作{self.javascript_actions}项")
        if self.ocg_layers:
            parts.append(f"OCG图层{self.ocg_layers}")
        return "结构残留自检：warn（" + "；".join(parts) + "）" + tail


def _leak_prone_info_fields(metadata) -> tuple:
    """取 Document Info 中非空的可能泄漏字段名（去斜杠，便于人读）。"""
    if metadata is None:
        return ()
    fields: list[str] = []
    for field in _LEAK_PRONE_INFO_FIELDS:
        try:
            value = metadata.get(field)
        except Exception:
            continue
        if value is None:
            continue
        if str(value).strip():
            fields.append(field[1:])  # 去前导斜杠
    return tuple(fields)


def _raw_has_xmp(raw: bytes) -> bool:
    """原始字节扫描 XMP 标记；比 reader.xmp_metadata 更稳（含解析失败场景）。"""
    return (b"<x:xmpmeta" in raw) or (b"adobe:ns:meta/" in raw) \
        or (b"<?xpacket" in raw)


def _count_text_annotations(reader) -> int:
    """统计带文本的注释（隐藏注释文本层）。page.annotations 为 None 时跳过。"""
    count = 0
    try:
        for page in reader.pages:
            annots = page.annotations
            if not annots:
                continue
            for annot in annots:
                try:
                    subtype = annot.get("/Subtype")
                    contents = annot.get("/Contents")
                except Exception:
                    continue
                if contents is not None and str(contents).strip():
                    count += 1
                elif subtype in _TEXT_ANNOT_SUBTYPES:
                    # 无显式文本但属文本型注释，仍记为潜在隐藏层（保守）。
                    count += 1
    except Exception:
        pass
    return count


def _count_link_annotations(reader) -> int:
    """r209/J3：统计 /Subtype /Link 的超链接注释（其 /A<<</URI>>> 可能含 PII）。

    与 _count_text_annotations 互补：文本型注释靠 /Contents 或子类型命中，
    Link 注释通常无 /Contents 文本，须按子类型单独计数；二者任一 >0 即视为
    结构残留（warn）。
    """
    count = 0
    try:
        for page in reader.pages:
            annots = _deref(page.get("/Annots"))
            if annots is None or not hasattr(annots, "__iter__"):
                continue
            for a in annots:
                o = _deref(a)
                if o is None or getattr(o, "get", None) is None:
                    continue
                if o.get("/Subtype") == "/Link":
                    count += 1
    except Exception:
        pass
    return count


def _count_file_attachments(reader) -> int:
    """r213：统计 /Subtype /FileAttachment 的附件注释（其内嵌文件可能含 PII）。

    与 _count_link_annotations 同口径：按子类型遍历页面 /Annots；
    内嵌文件经 r205 全量重写已剥离根级 EmbeddedFiles 名树，但随页 /Annots
    的附件注释仍会保留，须单独计数以告警（并由 redact_pdf 主动剥离）。
    """
    count = 0
    try:
        for page in reader.pages:
            annots = _deref(page.get("/Annots"))
            if annots is None or not hasattr(annots, "__iter__"):
                continue
            for a in annots:
                o = _deref(a)
                if o is None or getattr(o, "get", None) is None:
                    continue
                if o.get("/Subtype") == "/FileAttachment":
                    count += 1
    except Exception:
        pass
    return count


def _count_embedded_files(reader, raw: bytes) -> int:
    """统计嵌入文件：优先 reader.attachments，原始令牌兜底。"""
    try:
        att = reader.attachments
        if att:
            return max(len(att), 1)
    except Exception:
        pass
    # 兜底：原始字节确实存在嵌入文件令牌（name tree 之外的情况）。
    return 1 if b"/EmbeddedFile" in raw else 0


def _count_incremental_updates(raw: bytes) -> int:
    """统计 %%EOF 段数；>=2 表示文件经历过增量更新（旧对象可能仍可恢复）。"""
    return raw.count(b"%%EOF")


def _deref(obj):
    """pypdf 间接对象安全解引用；任何异常一律返回 None（fail-soft）。"""
    try:
        return obj.get_object()
    except Exception:
        return None


def _scan_deep_structures(reader, raw: bytes) -> dict:
    """r161：深层结构只读遍历，只返回计数（零原文、零新增依赖）。

    遍历 AcroForm 带值字段 / JavaScript 与动作 / OCG 图层 / 嵌套 Form XObject /
    ToUnicode / 子集字体 / MissingWidth。每个子检测独立 fail-soft，任何一处
    pypdf API 差异都不会影响 r156 既有五类结论；解析不到时用原始字节令牌兜底。
    """
    out = {
        "acroform_fields": 0, "javascript_actions": 0, "ocg_layers": 0,
        "nested_form_xobjects": 0, "tounicode_fonts": 0,
        "subset_fonts": 0, "missing_width_fonts": 0,
    }
    try:
        root = _deref(reader.trailer.get("/Root"))
    except Exception:
        root = None

    # 1) AcroForm：只数「带值」的字段，绝不读 /V /DV 的内容。
    try:
        acro = _deref(root.get("/AcroForm")) if root is not None else None
        fields = _deref(acro.get("/Fields")) if acro is not None else None
        if fields:
            for item in fields:
                fo = _deref(item)
                if fo is None:
                    continue
                if fo.get("/V") is not None or fo.get("/DV") is not None:
                    out["acroform_fields"] += 1
    except Exception:
        pass

    # 2) JavaScript / 动作：/Names /JavaScript、/OpenAction、页面 /AA。
    try:
        names = _deref(root.get("/Names")) if root is not None else None
        js = _deref(names.get("/JavaScript")) if names is not None else None
        if js is not None:
            arr = _deref(js.get("/Names")) if hasattr(js, "get") else None
            out["javascript_actions"] += max(1, len(arr) // 2) \
                if arr is not None and hasattr(arr, "__len__") else 1
        oa = _deref(root.get("/OpenAction")) if root is not None else None
        if oa is not None and hasattr(oa, "get") and oa.get("/JS") is not None:
            out["javascript_actions"] += 1
        for page in reader.pages:
            if _deref(page.get("/AA")):
                out["javascript_actions"] += 1
    except Exception:
        pass
    # 原始字节令牌兜底（比 /JS 更具体，避免正文误报）。
    if out["javascript_actions"] == 0 and b"/JavaScript" in raw:
        out["javascript_actions"] = 1

    # 3) OCG 可选内容图层。
    try:
        ocp = _deref(root.get("/OCProperties")) if root is not None else None
        ocgs = _deref(ocp.get("/OCGs")) if ocp is not None else None
        if ocgs is not None and hasattr(ocgs, "__len__"):
            out["ocg_layers"] = len(ocgs)
    except Exception:
        pass

    # 4) 嵌套 Form XObject + 5) 字体线索：按页递归，深度受限且去重防环。
    seen_fonts: set = set()
    seen_xobjs: set = set()

    def walk(res, depth: int) -> None:
        if res is None or depth > 3:
            return
        res = _deref(res)
        if res is None or not hasattr(res, "get"):
            return
        xobjs = _deref(res.get("/XObject"))
        if xobjs is not None and hasattr(xobjs, "items"):
            for _key, val in xobjs.items():
                obj = _deref(val)
                if obj is None or str(obj.get("/Subtype")) != "/Form":
                    continue
                ident = id(obj)
                if ident in seen_xobjs:
                    continue
                seen_xobjs.add(ident)
                out["nested_form_xobjects"] += 1
                walk(obj.get("/Resources"), depth + 1)
        fonts = _deref(res.get("/Font"))
        if fonts is not None and hasattr(fonts, "items"):
            for _key, val in fonts.items():
                obj = _deref(val)
                if obj is None:
                    continue
                ident = id(obj)
                if ident in seen_fonts:
                    continue
                seen_fonts.add(ident)
                if obj.get("/ToUnicode") is not None:
                    out["tounicode_fonts"] += 1
                base = obj.get("/BaseFont")
                if base is not None and "+" in str(base):
                    out["subset_fonts"] += 1
                if obj.get("/MissingWidth") is not None:
                    out["missing_width_fonts"] += 1

    try:
        for page in reader.pages:
            walk(page.get("/Resources"), 0)
    except Exception:
        pass
    return out


def scan_pdf_residual(path: str, cfg=None) -> ResidualScanResult:
    """对写盘后的 PDF 产物做结构级残留只读扫描。

    cfg 仅用于尊重 ``verify_output`` 总开关与 overlay 模式（与文本层自检
    同口径）——overlay 模式底层文本按设计保留，其元数据/注释保留同属已知
    行为，不在此判失败。
    """
    if cfg is not None:
        if not getattr(cfg, "verify_output", True):
            return ResidualScanResult("skipped", note="已按设置关闭产物自检")
        if getattr(cfg, "pdf_mode", "clean") == "overlay":
            return ResidualScanResult("skipped", note="覆盖层模式结构保留，自检不判定")

    from pypdf import PdfReader

    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except (OSError, ValueError) as exc:
        return ResidualScanResult("error", note=f"读取失败：{type(exc).__name__}")

    xmp_present = _raw_has_xmp(raw)
    incremental = _count_incremental_updates(raw)

    # r161 深层计数默认值：PDF 解析失败走 error 短路，不填深层计数。
    deep = {k: 0 for k in (
        "acroform_fields", "javascript_actions", "ocg_layers",
        "nested_form_xobjects", "tounicode_fonts", "subset_fonts",
        "missing_width_fonts")}
    try:
        with PdfReader(path) as reader:
            info_fields = _leak_prone_info_fields(reader.metadata)
            annotation_count = _count_text_annotations(reader)
            link_annotation_count = _count_link_annotations(reader)
            file_attachment_count = _count_file_attachments(reader)
            embedded_file_count = _count_embedded_files(reader, raw)
            deep = _scan_deep_structures(reader, raw)
    except Exception as exc:
        # 解析失败的 PDF 不假装干净：明确标 error，交给上游写进报告。
        return ResidualScanResult(
            "error", xmp_present=xmp_present,
            incremental_sections=incremental,
            note=f"PDF 结构解析失败：{type(exc).__name__}")

    common = dict(
        info_fields=info_fields,
        xmp_present=xmp_present,
        annotation_count=annotation_count,
        link_annotation_count=link_annotation_count,
        file_attachment_count=file_attachment_count,
        embedded_file_count=embedded_file_count,
        incremental_sections=incremental,
        **deep,
    )
    result = ResidualScanResult(status="clean", **common)
    # 检出任一结构残留即升级为 warn（error 已在上方短路）；不改动文件，
    # 仅是「取证层面存在可进一步核查的结构」的提示，不阻断交付。
    if result.has_residual:
        result = ResidualScanResult(status="warn", **common)
    return result


# ---------------------------------------------------------------- 图片元数据残留
# r277：PDF 侧的结构残留自检已有完整实现，图片侧此前完全没有自检口径——
# 产物是否真的没带 EXIF/ICC/XMP 只能靠「相信 PIL 的默认行为」。这不是可靠
# 保证：PIL 保存时不会主动写 exif，但 JPEG/PNG 会把 im.info 里的 icc_profile
# 写进 APP2 / iCCP 段，XMP、Photoshop 资源块、PNG 注释通道同理。故补一条
# 只读自检，把「偶然安全」变成「可断言」。

_IMAGE_META_KEYS = (
    "exif", "icc_profile", "xmp", "XML:com.adobe.xmp",
    "photoshop", "comment", "iptc", "adobe",
)


def scan_image_residual(path: str) -> dict:
    """图片产物的元数据自检（只读；只返回通道名与字节数，绝不含元数据内容）。

    :return: 通道名 -> 该通道的字节长度（无残留时为空字典）。
    """
    from PIL import Image

    found: dict = {}
    with Image.open(path) as im:
        info = getattr(im, "info", None) or {}
        for key in _IMAGE_META_KEYS:
            val = info.get(key)
            if not val:
                continue
            found[key] = len(val) if isinstance(val, (bytes, str)) else 1
        try:
            exif = im.getexif()
        except (OSError, ValueError):
            exif = None
        if exif:
            found.setdefault("exif_tags", len(exif))
    return found

