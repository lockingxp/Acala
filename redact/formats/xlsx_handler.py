"""
xlsx / xlsm 脱敏。

不用 openpyxl 读写整表（那样会丢图表、条件格式、透视缓存），
而是**直接改写包内 XML**：
  * xl/sharedStrings.xml —— 共享字符串（绝大多数单元格文本在这里）
  * xl/worksheets/sheet*.xml —— 内联字符串 <is><t> 与公式 <f>
其余部件（样式、图表、图片、透视表）原样搬运，格式零损失。
"""

from __future__ import annotations

import io
import zipfile
from ._common import (clean_custom_props, clean_docprops, clear_element_text,
                      clear_local_defined_names, ensure_dest_dir,
                      ensure_safe_part_name, strip_attached_template,
                      strip_identity_attrs, strip_local_relationships)
from typing import Callable

from ..config import RedactConfig
from .ooxml_text import process_xml
from .xml_text import redact_mixed_bytes

S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_T = "{%s}t" % S
_CV = "{http://schemas.openxmlformats.org/drawingml/2006/chart}v"
_SI = "{%s}si" % S
_IS = "{%s}is" % S
_F = "{%s}f" % S
# J895：现代线程批注文本标签（pT:text，命名空间非 spreadsheetml 主）
_PT = "http://schemas.microsoft.com/office/spreadsheetml/2017/threadedcomments"
_PT_TEXT = "{%s}text" % _PT

# J899：Template=模板路径（可含内网服务器名/用户目录/人员组名，J-0302）；
# Company 首字母大写修正——app.xml 实际元素名是 Company（OOXML 扩展属性
# 规范），此前小写 "company" 永不匹配致单位名从未清空（J899 探针实证）。
# 保留小写 "company" 向后兼容历史样例。
_META_LOCAL = {"creator", "lastModifiedBy", "title", "subject", "description",
               "Template", "Company", "company"}


def _process_pivot_cache(data: bytes, engine, mapping) -> tuple:
    """J-0043：脱敏透视表缓存里的 PII（cacheField/@name 与 sharedItems/@v）。

    透视缓存是独立于单元格文本的 PII 副本：单元格里的姓名被替换后，缓存里
    的 sharedItems 仍保留原文，用户点开透视表即可从下拉项反查——这是
    「公式脱敏不等于数据脱敏」同型的隐蔽泄漏面。

    实现复用 ooxml_text 的等长替换口径：把每个属性值包装成临时文本节点，
    交给 redact_blocks 识别替换，再写回属性。解析失败保留原字节，不阻断。
    """
    from lxml import etree
    from .ooxml_text import redact_blocks

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001
        return data, 0

    # 只处理含 PII 风险的属性：cacheField 的 name、sharedItems 下 s/n/d 的 v
    holders: list[tuple[object, str, object]] = []
    for el in root.iter():
        tag = etree.QName(el).localname if isinstance(el.tag, str) else ""
        if tag == "cacheField" and el.get("name"):
            holders.append((el, "name", etree.Element("v")))
        elif tag in ("s", "n", "d") and el.get("v"):
            holders.append((el, "v", etree.Element("v")))
    if not holders:
        return data, 0

    # 把属性值塞进临时节点，拼接成一块交给统一引擎（保持等长与折叠口径）
    tmp = etree.Element("root")
    nodes = []
    for el, attr, node in holders:
        node.text = el.get(attr)
        tmp.append(node)
        nodes.append(node)
    count = redact_blocks([nodes], engine, mapping)
    if not count:
        return data, 0
    for (el, attr, node), _ in zip(holders, nodes):
        if node.text is not None:
            el.set(attr, node.text)
    return etree.tostring(root, encoding="utf-8", xml_declaration=True), count


def redact_xlsx(src: str, dst: str, engine, mapping, cfg: RedactConfig,
                log: Callable[[str], None] | None = None) -> int:
    """返回替换总数。"""
    ensure_dest_dir(dst)
    total = 0

    with zipfile.ZipFile(src, "r") as zin:
        names = zin.namelist()
        # r117：解析样式表供数值单元格判定日期/金额格式（失败返回 {} 不影响主流程）
        try:
            engine._xlsx_styles = _parse_styles(zin)
        except Exception:
            engine._xlsx_styles = {}
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for name in names:
                # R881（R-0305）：部件名穿越校验——恶意 `../` 名不得进产物。
                ensure_safe_part_name(name)
                info = zin.getinfo(name)
                data = zin.read(name)
                low = name.lower()

                # J-0284：首页缩略图（docProps/thumbnail.*）是原文档首页的
                # 渲染视觉信息，脱敏正文不改变它——产物不保留该部件
                # （Office 对缺失缩略图容忍，不影响打开）。
                if low.startswith("docprops/thumbnail"):
                    continue

                if low.endswith(".xml"):
                    if low.startswith("xl/sharedstrings"):
                        # r416：解析失败抛 XMLSyntaxError 冒泡（fail-closed），
                        # 同 docx_handler 口径。
                        data, count = process_xml(data, (_T,), (_SI,), engine, mapping)
                        total += count
                    elif low.startswith("xl/comments"):
                        # J-0284：批注文本与单元格同口径脱敏——批注的
                        # <t> 在 <text><r><t> 结构，_T 文本标签直接覆盖。
                        # 实证（J844）：xl/comments1.xml 原样复制致批注
                        # 敏感信息残留，属旁路面。
                        data, count = process_xml(data, (_T,), (), engine, mapping)
                        total += count
                        # J895：legacy 作者块 <authors><author>真名</author>
                        # </authors> 的作者名是元素文本而非 <t>，按
                        # clean_metadata 清空（元素结构保留）。
                        if cfg.clean_metadata:
                            data = clear_element_text(data, ("author",))
                    elif low.startswith("xl/threadedcomments"):
                        # J895：现代线程批注文本在 <pT:text>（非 <t>），
                        # 原样复制致 PII 明文残留（探针实证真漏脱）；
                        # dateTime 时间属性按 clean_metadata 剥离。
                        data, count = process_xml(
                            data, (_PT_TEXT,), (), engine, mapping)
                        total += count
                        if cfg.clean_metadata:
                            data = strip_identity_attrs(data, ("dateTime",))
                    elif low.startswith("xl/revisions"):
                        # J895：共享工作簿修订日志 author/dateTime/userId
                        # 等身份属性（revision 的 rId 数值键保留）。
                        if cfg.clean_metadata:
                            data = strip_identity_attrs(
                                data, ("author", "dateTime", "userId",
                                       "date", "localTime", "providerId"))
                    elif low.startswith("xl/persons"):
                        # J895：协同作者表 author/userId/providerId
                        # （authorId 数值键保留）。
                        if cfg.clean_metadata:
                            data = strip_identity_attrs(
                                data, ("author", "userId", "providerId"))
                    elif low.startswith("xl/worksheets/") or low.startswith("xl/chartsheets/"):
                        data, count = _process_sheet(data, engine, mapping)
                        total += count
                    elif low.startswith("xl/pivotcache/"):
                        # J-0043：透视缓存是独立 PII 副本，需与单元格同口径脱敏
                        data, count = _process_pivot_cache(data, engine, mapping)
                        total += count
                    elif "docprops" in low and cfg.clean_metadata:
                        data = _clean_docprops(data)
                        # R882：custom.xml 的 <property name=..><vt:lpwstr>值
                        # </vt:lpwstr> 结构，clean_docprops 不覆盖——员工号/
                        # 案号等身份值残留（探针实证），清空值文本。
                        data = clean_custom_props(data)
                    elif low.startswith("xl/charts/"):
                        # R889：图表缓存独立 PII 副本（J-0043 同型），
                        # c:v 缓存值与单元格同口径脱敏（探针实证）。
                        new_data, count = process_xml(data, (_CV,), (),
                                                      engine, mapping)
                        data = new_data
                        total += count
                    elif low.startswith("xl/customxml/"):
                        # R888：customXml 数据岛任意 XML 两面不沾（探针实证
                        # PII 穿透），全文本节点扫描脱敏（结构保留）。
                        new_data, count = redact_mixed_bytes(data, engine, mapping)
                        data = new_data
                        total += count
                    elif low.startswith("xl/workbook") and cfg.clean_metadata:
                        # R887：definedName 公式文本可含本机路径
                        # （'C:\Users\某人\[源数据.xlsx]Sheet1'!$A$1），
                        # 暴露用户名与目录结构（探针实证残留）。
                        data = clear_local_defined_names(data)
                # R882：.rels 的 attachedTemplate 外链含本机用户名与模板
                # 路径（docx 专属类型，此处统一防线），整条关系移除。
                elif low.endswith(".rels") and cfg.clean_metadata:
                    data = strip_attached_template(data)
                    # R887：超链接 / externalLinkPath 等 Target 指向本机
                    # 路径含用户名与目录结构（探针实证残留），删 Target。
                    data = strip_local_relationships(data)
                # r441 用户口径：skip_images 只管独立图片文件，文档内嵌图片
                # 一律脱敏（见 docx_handler 注）。
                elif (low.startswith("xl/media/")
                      and not low.endswith(".xml")):
                    # r175：xlsx 内嵌图片（证件照 / 截图 / 扫描件）像素级脱敏，
                    # 与 docx 的 word/media/*、OFD 的 Res/ 图片同口径，复用同一
                    # OCR 涂黑核心；不改动时保留原始字节。
                    fmt_hint = "PNG"
                    try:
                        from PIL import Image

                        from . import image_handler

                        im = Image.open(io.BytesIO(data))
                        fmt_hint = (im.format or "PNG").upper()
                        if im.mode not in ("RGB", "L"):
                            im = im.convert("RGB")
                        obj, hits, im_notes, _ = image_handler._redact_image_obj(
                            im, engine, mapping, cfg, log, embedded=True,
                            fail_closed_on_no_ocr=True)
                        if obj is not None:
                            fmt = (im.format or "PNG").upper()
                            buf = io.BytesIO()
                            if fmt in ("JPEG", "JPG"):
                                obj.save(buf, format="JPEG", quality=95)
                            else:
                                obj.save(buf, format=fmt)
                            data = buf.getvalue()
                            total += hits
                            if hits and log:
                                log(f"XLSX 内嵌图片脱敏：{name} 命中 {hits} 处已像素级涂黑")
                        elif im_notes and log:
                            log(f"XLSX 内嵌图片脱敏：{name} {im_notes[0]}")
                    except Exception as exc:
                        if log:
                            log(f"XLSX 内嵌图片脱敏跳过 {name}："
                                f"{type(exc).__name__}: {exc}")
                        # r357 fail-closed：原始图片字节绝不进产物。
                        from . import image_handler as _ih
                        data = _ih.fail_closed_image_bytes(
                            data, fmt_hint, log, name=name)

                zout.writestr(info, data)
    return total


def _process_sheet(data: bytes, engine, mapping) -> tuple:
    """处理工作表：内联字符串块 + 公式文本 + 字符串型缓存值。"""
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:
        return data, 0

    count = 0

    # 1) 内联字符串 <is>...</is> 里的所有 <t>
    from .ooxml_text import collect_blocks, redact_blocks

    blocks = collect_blocks(root, (_T,), (_IS,))
    count += redact_blocks(blocks, engine, mapping)

    # 2) 公式 <f> 与字符串型缓存值 <v t="str">
    for tag in (_F, "{%s}v" % S):
        for el in root.iter(tag):
            text = el.text
            if not text or not text.strip():
                continue
            if tag.endswith("}v"):
                # r559：t="str" 属性在**父 <c>（单元格）**上，不在 <v> 自身——
                # 原代码 el.get("t") 恒 None，公式缓存值全部被跳过（佳果缘
                # 金额计算.xlsx 22 处高置信残留实证：B2&C2 拼接公式的缓存值
                # 含公司名+证号+批号整串明文）。改查父 <c> 的 t 属性。
                parent = el.getparent()
                if parent is None or parent.get("t") != "str":
                    continue
            new_text, n = redact_plain_text(text, engine, mapping)
            if n:
                el.text = new_text
                count += n

    # 3) r117：数值型单元格的日期/金额识别（样式判定，受开关控制）
    count += _redact_numeric_cells(root, engine, mapping)

    if not count:
        return data, 0
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), count


def redact_plain_text(text: str, engine, mapping) -> tuple:
    """对一段纯文本跑识别并替换，返回 (新文本, 替换数)。"""
    from ..textnorm import FoldedText

    folded = FoldedText(text)
    spans = engine.find(folded, mapping)
    if not spans:
        return text, 0
    chars = list(text)
    from ..engine import apply_spans_to_chars

    n = apply_spans_to_chars(
        folded, spans, chars,
        pad_equal_length=(getattr(engine.cfg, "strategy", "") != "placeholder"))
    return "".join(chars), n


def _clean_docprops(data: bytes) -> bytes:
    """清空 docProps 里的作者/公司等隐私属性（r248 转调 _common 共用实现）。"""
    return clean_docprops(data, _META_LOCAL)


# ---------------------------------------------------------------- r117
# 数值型单元格的日期/金额识别。
#
# 背景：案卷 Excel 里日期常以 DATE() 公式或日期序列号（46154=2026-05-12）
# 存储、金额常以数字单元格存储；二者在 <v> 里都是纯数字，现有规则只跑
# 字符串文本，数值全部漏过。此处按单元格样式（numFmt 日期/货币格式）
# 判定语义，渲染成文本走识别；命中后把假名解析回数值写回 <v>，保持单元
# 格数值类型与原显示格式不变（Excel 打开仍是日期/金额，只是值变了）。
# 仅在用户启用 DATE/AMOUNT 时生效，默认零行为变化。

_BUILTIN_DATE_FMT_IDS = frozenset(range(14, 23))   # ECMA-376 内置日期格式


def _fmt_is_date(code: str) -> bool:
    """formatCode 是否为日期格式（含 y/m/d 且不含货币符号）。"""
    import re

    if not code:
        return False
    if any(c in code for c in "¥￥$"):
        return False
    # [DBNum1] 等条件段内的 y/m/d 不算显示位，先剥离
    low = re.sub(r"\[[^\]]*\]", "", code).lower()
    return any(t in low for t in ("yyyy", "yy", "mm", "dd", "m/d", "d/m"))


def _fmt_is_amount(code: str) -> bool:
    """formatCode 是否为金额格式（含货币符号，或 #,##0.0 千分位带小数）。"""
    import re

    if not code:
        return False
    stripped = re.sub(r"\[[^\]]*\]", "", code)
    if any(c in stripped for c in "¥￥$"):
        return True
    # 纯计数也可能用千分位，要求带小数位才算金额
    return bool(re.search(r"#,##0\.0", stripped))


def _parse_styles(zip_in) -> dict:
    """解析 styles.xml：cellXfs 下标 -> (is_date, is_amount)。

    单元格的 s 属性是 cellXfs 下标，其 numFmtId 决定显示格式：14-22
    为日期；>=164 自定义格式按 formatCode 判。解析失败返回 {}（退化为
    不识别数值单元格，主流程不受影响）。
    """
    from lxml import etree

    try:
        data = zip_in.read("xl/styles.xml")
    except KeyError:
        return {}
    try:
        root = etree.fromstring(data, etree.XMLParser(remove_blank_text=False))
    except Exception:
        return {}
    custom: dict = {}
    for fmt in root.iter("{%s}numFmt" % S):
        try:
            custom[int(fmt.get("numFmtId"))] = fmt.get("formatCode") or ""
        except (TypeError, ValueError):
            continue
    out: dict = {}
    xfs = root.find("{%s}cellXfs" % S)
    if xfs is None:
        return out
    for idx, xf in enumerate(xfs):
        if xf.tag != "{%s}xf" % S:
            continue
        try:
            fid = int(xf.get("numFmtId") or 0)
        except ValueError:
            fid = 0
        code = custom.get(fid, "")
        if fid in _BUILTIN_DATE_FMT_IDS or _fmt_is_date(code):
            out[idx] = (True, False)
        elif _fmt_is_amount(code):
            out[idx] = (False, True)
    return out


def _redact_numeric_cells(root, engine, mapping) -> int:
    """数值型单元格：样式为日期/金额时渲染文本识别，命中写回数值。

    保守原则：① 样式不是日期/金额格式的一律不碰（普通计数数值误伤风险
    极高）；② 受 DATE/AMOUNT 实体开关控制，默认关；③ 假名解析回数值
    （日期反解序列号、金额提数字），单元格类型与显示格式不变；④ 解析
    失败不写（宁可漏不破坏文件）。
    """
    enabled = list(getattr(getattr(engine, "cfg", None), "enabled", None) or [])
    want_date = "DATE" in enabled
    want_amount = "AMOUNT" in enabled
    if not (want_date or want_amount):
        return 0
    styles = getattr(engine, "_xlsx_styles", None)
    if not styles:
        return 0
    import datetime as _dt
    import re

    total = 0
    for cell in root.iter("{%s}c" % S):
        style_idx = cell.get("s")
        if style_idx is None:
            continue
        try:
            spec = styles.get(int(style_idx))
        except ValueError:
            continue
        if not spec:
            continue
        is_date, is_amount = spec
        if is_date and not want_date:
            continue
        if is_amount and not want_amount:
            continue
        v = cell.find("{%s}v" % S)
        if v is None or not (v.text or "").strip():
            continue
        if cell.get("t") not in (None, "n"):
            continue   # 字符串/布尔/错误型不在此处理
        try:
            num = float((v.text or "").strip())
        except ValueError:
            continue
        if is_date:
            # 1900 纪元：46154 = 2026-05-12；序列号 -> 日期文本走识别
            try:
                d = _dt.date(1899, 12, 30) + _dt.timedelta(days=num)
            except OverflowError:
                continue
            text = "%d年%d月%d日" % (d.year, d.month, d.day)
        else:
            # 金额渲染成带千分位数字文本（识别器认 1,234.56 形态）
            if abs(num - round(num)) < 1e-9:
                text = "{:,}".format(int(num))
            else:
                text = "{:,.2f}".format(num)
        new_text, n = redact_plain_text(text, engine, mapping)
        if not n:
            continue
        try:
            if is_date:
                mm = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日", new_text)
                if not mm:
                    continue
                y2, mo2, d2 = int(mm.group(1)), int(mm.group(2)), int(mm.group(3))
                v.text = str(
                    (_dt.date(y2, mo2, d2) - _dt.date(1899, 12, 30)).days)
            else:
                digits = re.sub(r"[^\d.]", "", new_text)
                if not digits or digits.count(".") > 1:
                    continue
                v.text = str(int(float(digits))) if "." not in digits \
                    else str(float(digits))
            total += n
        except (ValueError, OverflowError):
            continue
    return total
