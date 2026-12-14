"""
formats 包内共享小工具（r176 抽公共，消除各 handler 间重复的样板）。

集中两件被多个 handler 反复手写的「小事」：
  * ensure_dest_dir：目标文件落盘前确保父目录存在（幂等）；
  * local_name：取带命名空间标签的本地名（去掉 "ns}" 前缀）。

不放 LengthMismatchError：该异常定义在 ooxml_text（已被 ooxml_text / ofd_handler /
xml_text 与测试引用），为免动已发布核心、控制爆破半径，暂时原地保留，仅作后续
清理候选。
"""

from __future__ import annotations

import os
import re


def ensure_dest_dir(dst: str) -> None:
    """确保 dst 的父目录存在（dst 为目录时即自身）。幂等，已存在不报错。"""
    parent = os.path.dirname(os.path.abspath(dst))
    if parent:
        os.makedirs(parent, exist_ok=True)


_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class UnsafePartNameError(ValueError):
    """容器部件名含路径穿越序列（R881 / R-0305）。

    OOXML/ODF/OFD 的 ZIP 部件名按规范只允许正斜杠相对路径；`../` 段、
    反斜杠、盘符前缀在真实文档中零出现（探针 _r881_probe.py 实证：
    恶意部件名会被 docx/xlsx/pptx handler 原样复制进脱敏产物，把穿越
    风险转移给下游解压者）。宁可明确失败，也不产出带穿越名的文件。
    """


def ensure_safe_part_name(name: str) -> None:
    """校验容器部件名；含穿越序列即抛 UnsafePartNameError（fail-closed）。

    判定（段精确匹配，非子串——`..data.xml` 这类合法名不受影响）：
      * 任意路径段等于 `..`（按 / 切；反斜杠已在上一步整体拦截）；
      * 名字中出现反斜杠（OOXML/ODF/OFD 部件名规范只用正斜杠）；
      * 盘符前缀（如 `C:/`）；
      * NUL 字节。
    以 `/` 开头不算穿越（OPC 规范部件名形式即带前导斜杠，解压时也只落到
    解压根目录内），不拦截。
    """
    if not name:
        return
    if "\x00" in name or "\\" in name or _DRIVE_RE.match(name):
        raise UnsafePartNameError(f"容器部件名含非法序列：{name!r}")
    if any(seg == ".." for seg in name.split("/")):
        raise UnsafePartNameError(f"容器部件名含路径穿越段：{name!r}")


def find_spans_in_text(text: str, engine, mapping) -> list:
    """对一段纯文本跑识别，返回 folded 坐标的 spans（r479 抽取自
    image_handler._find_spans 与 pdf_handler._find_spans_in_text —— 两处
    函数体逐字相同）。engine 与 mapping 由调用方持有，此处不新建任何状态。
    """
    from ..textnorm import FoldedText

    return engine.find(FoldedText(text), mapping)


def local_name(tag) -> str:
    """取元素本地名；注释 / 处理指令（tag 为函数对象）返回空串。"""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def strip_identity_attrs(data: bytes, local_names) -> bytes:
    """按 local 名剥离身份属性（J895 通用化；docx J879 同范式抽公共）。

    对 data 里所有元素的属性做 local 名匹配，命中即整属性删除。目标属性
    均为可选（删除不影响包结构与 Office 打开）；数值键（w:id/authorId 等
    不在名单）保留。尽力而为：非 XML / 解析失败原样返回；无命中字节级
    原样返回（子串门零开销）。调用方须把作用域限定在专属部件
    （commentAuthors.xml 等）——name/dt 等通用 local 名出部件可能误伤。
    """
    lns = list(local_names)
    if not any(ln.encode("utf-8") in data for ln in lns):
        return data
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:
        return data
    n = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in list(el.attrib.keys()):
            if local_name(attr) in lns:
                del el.attrib[attr]
                n += 1
    if not n:
        return data
    return _etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


def clear_element_text(data: bytes, local_names) -> bytes:
    """清空指定 local 名元素的文本（保留元素与结构，J895）。

    用于 legacy 批注作者块（xlsx <authors><author>真名</author></authors>）：
    作者名是元素文本而非属性，process_xml 的文本标签面不覆盖。尽力而为
    口径同 strip_identity_attrs。
    """
    lns = list(local_names)
    if not any(ln.encode("utf-8") in data for ln in lns):
        return data
    from lxml import etree as _etree

    try:
        parser = _etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = _etree.fromstring(data, parser)
    except Exception:
        return data
    n = 0
    for el in root.iter():
        if isinstance(el.tag, str) and local_name(el.tag) in lns and el.text:
            el.text = ""
            n += 1
    if not n:
        return data
    return _etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


def clean_docprops(data: bytes, meta_local) -> bytes:
    """清空 docProps 里与 meta_local 匹配元素的文本（作者 / 公司等隐私属性）。

    r248：从 docx / pptx / xlsx 三个处理器提取的共用逻辑（原三份函数体完全
    相同，仅各自 _META_LOCAL 集合不同，故把集合参数化）。lxml 解析失败时
    原样返回，保证批处理不中断（沿用原行为）。全程只清空匹配元素文本，
    不读取也不返回任何原文。
    """
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001 - 解析失败按契约原样返回，不中断批处理
        return data

    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if local_name(el.tag) in meta_local and el.text:
            el.text = ""
            changed = True

    if not changed:
        return data
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def clean_custom_props(data: bytes) -> bytes:
    """清空 docProps/custom.xml 自定义属性的值文本（R882）。

    custom.xml 的结构是 <Properties><property name="X"><vt:lpwstr>值
    </vt:lpwstr></property></Properties>——值在 vt:* 子元素的文本上，
    clean_docprops 的 local-name 匹配（creator/author 等）不覆盖 property，
    探针 _r882_probe.py 实证：员工号 / 案号 / 内网 UNC 路径等身份值三格式
    全数残留。自定义属性不参与文档渲染，清空值零副作用；name（字段名）
    与结构保留。尽力而为：解析失败原样返回；无命中字节级原样返回。
    """
    if b"property" not in data:
        return data
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001 - 解析失败原样返回，不中断批处理
        return data
    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if local_name(el.tag) == "property":
            # R885：name="AIGC" 的 property 是 GB 45438-2025 规定的 AI 生成
            # 合成内容隐式标识（文件元数据溯源要素），《标识办法》第十一条
            # 禁止隐匿——保留值，不清空（AIGC 标识不是 PII，无脱敏收益）。
            if el.get("name") == "AIGC":
                continue
            for child in el:
                if isinstance(child.tag, str) and child.text:
                    child.text = ""
                    changed = True
    if not changed:
        return data
    return etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


def strip_attached_template(data: bytes) -> bytes:
    """移除 .rels 里 attachedTemplate 关系（R882）。

    settings.xml 用 r:id 引用外部模板，真实路径在 settings.xml.rels 的
    Relationship@Target（file:///C:/Users/某人/.../模板.dotm）——含本机
    用户名与模板名，探针实证残留。外链模板对脱敏产物无意义（Word 找不到
    即回退默认模板，不影响内容版式），整条 Relationship 移除最干净；
    其余关系（超链接等 TargetMode=External 的内容性外链）原样保留。
    尽力而为：解析失败原样返回；无命中字节级原样返回。
    """
    if b"attachedTemplate" not in data:
        return data
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001 - 解析失败原样返回，不中断批处理
        return data
    removed = 0
    for el in list(root):
        if (isinstance(el.tag, str) and local_name(el.tag) == "Relationship"
                and "attachedTemplate" in el.get("Type", "")):
            root.remove(el)
            removed += 1
    if not removed:
        return data
    return etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


# 本机路径形态：file:///、盘符（C:\）、UNC（\\server\...）。
# 与 ODF/OFD 的 _LOCAL_LINK_RE 同口径（R883/R884）。
_LOCAL_TARGET_RE = re.compile(r"^(?:file:|[A-Za-z]:|\\\\)")
# definedName 公式文本里路径可出现在中部（'C:\Users\...'[书]!$A$1），
# 用 search 而非 match；要求盘符后跟反斜杠，避开 "http://"、"12:30" 误伤。
_LOCAL_PATH_ANYWHERE_RE = re.compile(r"(?:file:|[A-Za-z]:\\|\\\\)")


def strip_local_relationships(data: bytes) -> bytes:
    """清空 .rels 里本机路径外链的 Target 属性（R887）。

    超链接 / externalLinkPath 等 Relationship@Target 指向本机路径
    （file:///、盘符、UNC）时含本机用户名与目录结构（探针实证残留）；
    与 ODF/OFD 的本机链接口径对齐——删 Target 属性（链接退化为纯文本/
    断链），Relationship 元素保留（避免 document.xml 的 r:id 悬空触发
    修复提示）。http(s)/mailto 等内容性外链与包内相对 Target 原样保留。
    尽力而为：解析失败原样返回；无命中字节级原样返回。
    """
    if b"Target" not in data:
        return data
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001 - 解析失败原样返回，不中断批处理
        return data
    changed = False
    for el in root:
        if not isinstance(el.tag, str) or local_name(el.tag) != "Relationship":
            continue
        target = el.get("Target")
        if target and _LOCAL_TARGET_RE.match(target):
            del el.attrib["Target"]
            el.attrib.pop("TargetMode", None)
            changed = True
    if not changed:
        return data
    return etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


def clear_local_defined_names(data: bytes) -> bytes:
    """清空 workbook.xml 里含本机路径的 definedName 文本（R887）。

    definedName 的公式文本可含本机路径（'C:\\Users\\某人\\[源数据.xlsx]
    Sheet1'!$A$1），暴露用户名与目录结构（探针实证残留）。名称属性保留
    （下游公式引用名不悬空），含本机路径的公式文本清空——脱敏产物里指向
    本机的外部引用本就无意义。非路径公式（税率、常量等）原样保留。
    尽力而为：解析失败原样返回；无命中字节级原样返回。
    """
    if b"definedName" not in data:
        return data
    from lxml import etree

    try:
        parser = etree.XMLParser(remove_blank_text=False, remove_comments=False)
        root = etree.fromstring(data, parser)
    except Exception:  # noqa: BLE001 - 解析失败原样返回，不中断批处理
        return data
    changed = False
    for el in root.iter():
        if not isinstance(el.tag, str) or local_name(el.tag) != "definedName":
            continue
        if el.text and _LOCAL_PATH_ANYWHERE_RE.search(el.text):
            el.text = ""
            changed = True
    if not changed:
        return data
    return etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True)


class LengthMismatchError(ValueError):
    """替换串与原文不等长。

    版式依赖「字符数不变」：OOXML 的 run 切分、OFD 的 TextCode 逐字定位、
    DeltaX 字间距数组、混合内容 XML 的节点切回都不会重算。旧实现把变长替换
    直接写进 chars，随后按原长度切回各节点 —— 不报错，但字符会落进错误节点或
    尾部丢失，静默产出坏文件。宁可明确失败，也不能把这种文件当成脱敏成功。

    原定义于 ooxml_text，为统一到中性模块、切断「混合内容核心」对「OOXML 核心」
    的单向依赖，迁入此处；ooxml_text 仍 re-export 以兼容既有引用与测试。
    """
