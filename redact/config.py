"""全局配置：实体类型、策略、遮罩保留位、组件下载地址。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

# ---------------------------------------------------------------- 实体类型

ENTITY_LABELS: Dict[str, str] = {
    "PERSON": "人名",
    # r612：两系分治——行政执法系（默认开、脱敏）沿用 OFFICER_NAME；
    # 司法监察系（默认关、不脱敏）新增 JUDICIAL_NAME，显式勾选才脱敏。
    "OFFICER_NAME": "执法人员姓名",
    "JUDICIAL_NAME": "司法监察人员姓名",
    "OFFICER_ID": "执法证号",
    "ID_CARD": "身份证号",
    "PHONE": "电话/手机号",
    "ADDRESS": "地址",
    "ORG": "单位/机构/合作社",
    "USCC": "统一社会信用代码",
    "BANK_CARD": "银行卡号",
    "CASE_NO": "案号",
    "PLATE": "车牌号",
    "EMAIL": "电子邮箱",
    "URL": "网址/链接",
    "IP_ADDR": "IP 地址",
    "PASSPORT": "护照/通行证号",
    "ACCOUNT": "银行账号",
    "DATE": "日期",
    "AMOUNT": "金额",
    "DOC_NO": "文书/证据编号",
    "SOCIAL": "微信/QQ/社交账号",
    # r946（J-0332 借鉴项 4/5）：编号族与内网主机名
    "ID_NO": "编号（病历号/工号/合同编号等）",
    "HOST": "内网主机名",
    # r949（J-0332 借鉴项 10/11）：账号与密码族
    "SECRET": "密码/密钥/验证码",
    "PROPERTY_CERT": "权属证书编号",
    "COORD": "经纬度坐标",
    # J-0205/J-0192：证件号族补全（默认关，需证件语境词守卫）
    "DRIVER_LICENSE": "驾驶证号",
    "TAX_ID": "纳税人识别号",
    "MEDICAL_ID": "医保/社保卡号",
    "PROFESSIONAL_ID": "职业资格证号",
    # J-0163：竞品实体字典对照补齐（默认关，需语境词守卫）
    "MAC": "MAC 地址",
    "VIN": "车架号",
    "IMEI": "设备识别码",
    "MILITARY_ID": "军官证号",
    "ORG_CODE": "组织机构代码",
    "BUSINESS_REG": "工商注册号",
    "HOME_PERMIT": "回乡证号",
    "CUSTOMS_NO": "海关编号",
    "MED_INST": "医疗机构登记号",
    # r432：证券代码（联动脱敏）。默认关=联动模式：同卷映射表已有
    # 公司名（ORG）被脱敏时，该卷证券代码一并替换同假值（防公开行情
    # 反查）；显式勾选=全量识别。纯行情文本（无公司名脱敏）保留。
    "SECURITY_CODE": "证券代码",
    # r488（2026-11-27 用户令）：农资/涉案物品四类，默认全关。
    # PRODUCT 假名**类别保真**：农药假名仍是农药名、鱼的假名仍是鱼名
    # （品类内等长替换，见 PseudonymGenerator._product）；证号三类走
    # 同形态假名（数字位换数字、结构字保留，与 SOCIAL 同口径）。
    "PRODUCT": "产品名",
    "REG_NO": "登记证号",
    "RECORD_NO": "备案号",
    "LICENSE_NO": "许可证号",
    # r107：强制脱敏词库命中的词。不进 NER 识别链（无候选来源），
    # 只由词库匹配产生；不进类型开关区（见 GUI/WebGUI 的排除），
    # 替换走通用等长遮罩（PseudonymGenerator._generic）。
    "CUSTOM": "强制脱敏词",
}

# 默认启用（日期/金额默认关闭——把案情要素一起脱掉会让脱敏稿失去可用性）
DEFAULT_ENABLED: List[str] = [
    "PERSON",
    "OFFICER_NAME",
    "OFFICER_ID",
    "ID_CARD",
    "PHONE",
    "ADDRESS",
    "ORG",
    "USCC",
    "BANK_CARD",
    "CASE_NO",
    "PLATE",
    "EMAIL",
    "URL",
    "IP_ADDR",
    "PASSPORT",
    # r949（J-0332 借鉴项 10）：银行/对公账号——标签+IM handle+连接串 user
    # 三路（blind3 漏 40/46）；顺序须与 ENTITY_LABELS 声明序一致（webgui
    # 默认勾选测试按序比对）。
    "ACCOUNT",
    "DOC_NO",
    "SOCIAL",
    # r946（J-0332 借鉴项 4/5）：编号族（病历号/工号/合同编号等）与内网
    # 主机名——blind3 实测 ID_NO 漏 67/68、HOST 漏 54/55 的主力解药。
    "ID_NO",
    "HOST",
    # r949（J-0332 借鉴项 11）：密码/密钥/验证码族（blind3 漏 32/41）
    "SECRET",
]

OPTIONAL_ENTITIES: List[str] = ["DATE", "AMOUNT", "PROPERTY_CERT", "COORD",
                                # r612：司法监察系默认关（不脱敏），显式勾选才脱敏；
                                # 自定义正则 CUSTOM 不在此列（非识别器）。
                                "JUDICIAL_NAME",
                                "DRIVER_LICENSE", "TAX_ID", "MEDICAL_ID", "PROFESSIONAL_ID",
                                "MAC", "VIN", "IMEI", "MILITARY_ID", "ORG_CODE",
                                "BUSINESS_REG", "HOME_PERMIT", "CUSTOMS_NO", "MED_INST",
                                "SECURITY_CODE"]

# r107/r384：不进 GUI/WebGUI 类型复选框的项。CUSTOM 由词库驱动非识别器；
# 其余为默认关的边缘证件类型——塞进主面板会把 6 列网格撑到 6 行，展开态
# 超视口（r138 布局测试硬失败）。这些类型仍可通过 config.json 的 enabled
# 数组启用，只是不占用普通用户的主面板空间。
GUI_HIDDEN_TYPES = frozenset({
    "CUSTOM", "DRIVER_LICENSE", "TAX_ID", "MEDICAL_ID", "PROFESSIONAL_ID",
    "MAC", "VIN", "IMEI", "MILITARY_ID", "ORG_CODE",
    "BUSINESS_REG", "HOME_PERMIT", "CUSTOMS_NO", "MED_INST",
})

# r92：四种脱敏策略。surname 为公示隐名（保留姓氏 + 某，不可还原）。
# r473：第五种 placeholder——类型占位符（人名1/地址1/电话1/机构1），
# 可读性优先、不等长（版式会跳）；OLE .doc 二进制与 OFD 等长硬要求
# 格式在 pipeline 分发处 fail-closed 拒绝。
VALID_STRATEGIES = ("pseudonym", "mask", "per_type", "surname", "placeholder")

# r473：占位符模式的类型短标签。与 ENTITY_LABELS（报告展示用长标签）
# 分开：占位符要短（「电话1」不是「电话/手机号1」），且人名族
# （PERSON/OFFICER_NAME）必须同标签——否则两类型各自计数会产出两个
# 「人名1」，两个不同人被合并（同 r410 同人同假名的语义）。
# 序号按**标签**共享计数，见 engine._placeholder_factory。
PLACEHOLDER_LABELS: Dict[str, str] = {
    "PERSON": "人名",
    "OFFICER_NAME": "人名",
    # r612：司法监察姓名是人名族，显式脱敏时占位同样标「人名」——
    # 避免同一人在当事人/司法职务两处被编成两个不同序号。
    "JUDICIAL_NAME": "人名",
    "ADDRESS": "地址",
    "PHONE": "电话",
    "ORG": "机构",
    "ID_CARD": "证件号",
    "OFFICER_ID": "执法证号",
    "USCC": "信用代码",
    "BANK_CARD": "银行卡号",
    "ACCOUNT": "银行账号",
    "CASE_NO": "案号",
    "DOC_NO": "文书编号",
    "PROPERTY_CERT": "权证编号",
    "PLATE": "车牌号",
    "EMAIL": "邮箱",
    "URL": "网址",
    "IP_ADDR": "IP地址",
    "PASSPORT": "护照号",
    "SOCIAL": "社交账号",
    "SECRET": "密码",
    "DATE": "日期",
    "AMOUNT": "金额",
    "COORD": "坐标",
    "SECURITY_CODE": "证券代码",
    "DRIVER_LICENSE": "驾驶证号",
    "TAX_ID": "税号",
    "MEDICAL_ID": "医保号",
    "PROFESSIONAL_ID": "资格证号",
    "MAC": "MAC地址",
    "VIN": "车架号",
    "IMEI": "IMEI",
    "MILITARY_ID": "军官证号",
    "ORG_CODE": "机构代码",
    "BUSINESS_REG": "注册号",
    "HOME_PERMIT": "回乡证号",
    "CUSTOMS_NO": "海关编号",
    "MED_INST": "医疗机构登记号",
    # 强制脱敏词（r107）：无类型语义，用通用标签
    "CUSTOM": "敏感信息",
}


def placeholder_label(entity_type: str) -> str:
    """占位符模式的类型短标签（r473）。

    未知类型回退英文类型名——宁可占位符难看一点，也不静默把未知实体
    并进「敏感信息」造成不同语义实体同标签撞号。
    """
    return PLACEHOLDER_LABELS.get(entity_type, entity_type)

# r95：人脸处理三态。off=不检测（默认）；report=只报告疑似框；
# mask=在输出副本上像素级涂黑（不可逆，可能盖住正文）。
# 肖像属《生态环境行政处罚办法》第 64 条要求公示时隐去的内容。
VALID_FACE_MODES = ("off", "report", "mask")

# r436：PDF 处理三态（与 cli --pdf-mode choices、GUI 下拉同源）。
# clean=真清洗；raster=整页光栅化；overlay=仅覆盖层。
VALID_PDF_MODES = ("clean", "raster", "overlay")

# 哪些实体属于「姓名类」——surname 策略只对这两类生效，其余类型仍走假名。
NAME_ENTITY_TYPES = ("PERSON", "OFFICER_NAME", "JUDICIAL_NAME")

# 遮罩策略下，各类型「保留头部/尾部」的原字符数。
# 执法证号按要求设为 (0, 0)：尾部 2 位一律不保留，整串全遮。
MASK_KEEP: Dict[str, tuple] = {
    "OFFICER_ID": (0, 0),
    "ID_CARD": (0, 0),
    "PHONE": (3, 0),
    "BANK_CARD": (0, 4),
    "USCC": (0, 0),
    "CASE_NO": (0, 0),
    "PLATE": (0, 0),
    "ADDRESS": (0, 0),
    "ORG": (0, 0),
    "PERSON": (0, 0),
    "OFFICER_NAME": (0, 0),
    "JUDICIAL_NAME": (0, 0),
    "EMAIL": (0, 0),
    "DATE": (0, 0),
    "AMOUNT": (0, 0),
    "ACCOUNT": (0, 0),
    "DOC_NO": (0, 0),
    "SOCIAL": (0, 0),
    # r107：强制脱敏词一律整串遮罩（本就无假名可生成）
    "CUSTOM": (0, 0),
}

DEFAULT_MASK_CHAR = "＊"   # 全角星号：视觉宽度接近汉字，遮罩后版式更稳
DEFAULT_PAD_CHAR = "＊"

# ---------------------------------------------------------------- 扩展名

SUPPORTED_EXT = {
    ".doc", ".docx", ".wps", ".pdf", ".xlsx", ".xlsm",
    ".txt", ".md", ".csv",
    ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp",
    # r89：OFD（GB/T 33190-2016 版式文档）——党政机关电子公文/档案标准格式，
    # 信创场景刚需（此前 .ofd 会被直接跳过，等于整份文件零脱敏）。
    ".ofd",
    # r175 #359：RTF 富文本（老版 Office / 法律模板常见），复用 rich_text 已有
    # 的完整 RTF 脱敏器（控制字/分组结构保留，仅脱文本跑），接入成本极低、ROI 高。
    ".rtf",
    # r176 格式扩展：PPTX（OOXML 演示文稿，与 docx/xlsx 同构），文本层 a:t 复用
    # ooxml_text、图片层 ppt/media/* 复用 image_handler。最高价值新增格式。
    ".pptx",
    # r176 格式扩展：动画 GIF（多帧）——image_handler._redact_multipage 已支持
    # 逐帧脱敏后按原顺序合成多帧输出（loop/duration/disposal 保留）；此处仅补
    # 扩展名注册，否则 classify 会落到 unknown 被整份跳过（测试捕获）。
    ".gif",
    # r176 格式扩展：OpenDocument（ODT 文本 / ODS 表格 / ODP 演示）—— 信创/开源
    # 办公套件（LibreOffice/OpenOffice）刚需，与 docx 同构（ZIP+XML），文本层复用
    # xml_text 混合内容核心，零新增依赖。
    ".odt", ".ods", ".odp",
    # r176 格式扩展：HTML / HTM —— 网页/导出文档/报表常见，可见文本跨元素且用
    # .tail 衔接，复用 xml_text 混合内容核心；script/style 子树排除。
    ".html", ".htm",
    # r176 格式扩展：EML 邮件（RFC822 + MIME）—— 执法/政务邮件归档刚需；标准库
    # email 解析，正文 text/plain + text/html 跑引擎，附件原样保留，零新增依赖。
    ".eml",
    # r355（Z-0048）格式扩展：MSG（Outlook 邮件，OLE/CFB 容器）—— 纯 Python
    # 只读 CFB 解析 + 重建标准 MIME 复用 eml 管道；产物扩展名映射
    # .msg -> .eml（见 OUTPUT_EXT_MAP），零新增依赖。
    ".msg",
    # r176 格式扩展：SVG 矢量图文本（<text>/<tspan>），复用 xml_text，script 排除。
    ".svg",
    # r176 格式扩展：通用 XML 数据/配置文件（整树作为一块），零新增依赖。
    ".xml",
}

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
OOXML_WORD_EXT = {".docx"}
OOXML_SHEET_EXT = {".xlsx", ".xlsm"}
OOXML_PRES_EXT = {".pptx"}
OLE_EXT = {".doc", ".wps"}
PDF_EXT = {".pdf"}
TEXT_EXT = {".txt", ".md"}
# r148：CSV 独立格式（列级脱敏，非纯文本整段脱敏）
CSV_EXT = {".csv"}
# r148：SQLite 数据库
SQLITE_EXT = {".db", ".sqlite", ".sqlite3"}
# r175 #359：RTF 富文本（独立格式，非纯文本，需经 rich_text 专用脱敏器）。
RTF_EXT = {".rtf"}
# r89：OFD 版式文档（ZIP 容器 + XML）
OFD_EXT = {".ofd"}
# r176 格式扩展：OpenDocument（ODT/ODS/ODP）
OPENDOCUMENT_EXT = {".odt", ".ods", ".odp"}
# r176 格式扩展：HTML / HTM
HTML_EXT = {".html", ".htm"}
# r176 格式扩展：EML 邮件
EML_EXT = {".eml"}
# r355（Z-0048）：MSG（Outlook OLE 邮件）
MSG_EXT = {".msg"}
# r355：产物扩展名映射——MSG 重建为标准 RFC822，产物用 .eml（互操作性与
# 可审计性更好；find_output / out_name_for 按此映射解析）。
# r535：.doc/.wps（OLE 旧式文档）经 WPS/Word 转换脱敏后默认输出 .docx
# 现代格式（doc_keep_legacy=True 可转回原格式，原路径保留）；
# .msg -> .eml（重建为标准 RFC822）。命名链路（out_name_for /
# batch_runner / find_output / unify_move）全部走本映射。
OUTPUT_EXT_MAP = {".msg": ".eml", ".doc": ".docx", ".wps": ".docx"}
# r176 格式扩展：SVG 矢量图
SVG_EXT = {".svg"}
# r176 格式扩展：通用 XML
XML_EXT = {".xml"}

# ---------------------------------------------------------------- 组件下载

# 国内镜像优先，可在 config.json 里改成官方源或内网地址
HF_ENDPOINT = os.environ.get("REDACT_HF_ENDPOINT", "https://hf-mirror.com")

NER_MODEL_REPO = "uer/roberta-base-finetuned-cluener2020-chinese"
NER_FILES = {
    "model": "onnx/model.onnx",
    "vocab": "vocab.txt",
    "config": "config.json",
}

# CLUENER2020 的标签集合
CLUENER_LABELS = [
    "O",
    "B-address", "I-address",
    "B-book", "I-book",
    "B-company", "I-company",
    "B-game", "I-game",
    "B-government", "I-government",
    "B-movie", "I-movie",
    "B-name", "I-name",
    "B-organization", "I-organization",
    "B-position", "I-position",
    "B-scene", "I-scene",
]

# ---------------------------------------------------------------- 输出命名

OUT_DIR_SUFFIX = "_脱敏"
OUT_FILE_SUFFIX = "_脱敏"
MAPPING_FILENAME = "脱敏映射表.map"
REPORT_FILENAME = "脱敏报告.txt"
# r412：报告旁路目录名（report_path_for 的落点，collect_files 同名跳过）。
REPORT_DIRNAME = "脱敏报告"


def report_path_for(root: str) -> str:
    """r412（r002 审计 #12）：报告的落盘路径——输出根**旁路**的「脱敏报告」目录。

    开映射表时报告含「原文→替换值」明文节选，原实现与脱敏稿同目录，
    整目录外发时报告即全量泄漏。物理隔离后产物目录只含脱敏稿，可直接
    整体外发；报告实际位置由日志明示（「报告已写入：<路径>」）。
    """
    parent = os.path.dirname(root) or "."
    base = os.path.basename(root.rstrip(os.sep)) or REPORT_DIRNAME
    return os.path.join(parent, REPORT_DIRNAME, base + ".txt")

# ---------------------------------------------------------------- 配置对象


@dataclass
class RedactConfig:
    """一次脱敏任务的配置。"""

    # pseudonym=等长假名(可还原) | mask=等长遮罩(不可逆) | per_type=按类型配置
    # surname=公示隐名(保留姓氏+某，多对一，不可还原)
    strategy: str = "pseudonym"
    per_type_strategy: Dict[str, str] = field(default_factory=dict)
    enabled: List[str] = field(default_factory=lambda: list(DEFAULT_ENABLED))
    mask_char: str = DEFAULT_MASK_CHAR
    mask_keep_head: int = None            # type: ignore[assignment]
    mask_keep_tail: int = None            # type: ignore[assignment]

    recursive: bool = True
    use_ner: str = "auto"                 # auto | dict | jieba | max_recall | off
    use_ocr: bool = True
    # 跳过开关（r80 / r363）：默认跳过图片、PDF、OFD——案卷库主体是文书类
    # （docx/xlsx/txt），扫描件/照片 OCR 与光栅化成本高、噪声多；需要纳入时
    # 用 GUI 勾选「处理图片/PDF/OFD」或 CLI --process-images/--process-pdf/
    # --process-ofd 显式开启。三个开关语义统一（True=跳过）。
    skip_images: bool = True
    # r448：PDF 扫描页独立跳过开关。与 skip_images（独立图片文件）分开，
    # 避免 CLI --process-pdf 连带把独立图片也纳入。GUI「处理扫描件」开关
    # 同时映射本字段与 skip_images；CLI --process-pdf 只取消本字段与 skip_pdf。
    skip_scan_pages: bool = False
    skip_pdf: bool = True
    # r89/r90/r363：OFD 版式文档（党政机关电子公文/档案标准格式，GB/T 33190）。
    # r363 起与前两者一致：默认跳过（skip=True），显式开启才处理。
    skip_ofd: bool = True
    # r146：脱敏产物溯源水印（默认关——零产物变化，显式开启才注入）。
    # text/csv: 零宽字符水印；docx/xlsx/pptx: docProps/core.xml 元数据；pdf: /Info 元数据。
    watermark: bool = False
    # r144：批次级 k-匿名审计（默认 0=关）。批次内某实体类型独立实体数
    # 少于 k 时该类型假名映射可被重识别——审计报告标注风险。
    k_anonymity_k: int = 0
    # r147：合规报告生成（默认关）。批量完成后生成 PIPL/等保/GDPR 合规矩阵。
    compliance_report: bool = False
    context_enhance: bool = True          # 上下文置信度增强（r58：仅按类型匹配标签词提分）
    clean_metadata: bool = True
    # r176：SVG / HTML 安全硬化（默认关，需显式开启）。
    # 剥离 on* 事件属性与 javascript:/vbscript:/data:text/html 伪协议、
    # 以及资源型标签（img/image/iframe/link/script 等）的 HTTP(S)/FTP/相对
    # 协议外链资源属性，降低「脱敏后文件被打开时触发脚本或向第三方泄露 URL」
    # 的风险。默认关：零产物变化。
    strip_active_content: bool = False
    # r92 P1：只**检测并计数**疑似红色印章区域，不改动图像。
    # 默认关：4GB 机器上避免为每张图额外跑一次色彩分割。
    detect_seals: bool = False
    # r95：人脸处理三态，默认 off。模型（YuNet ONNX 232KB，MIT）随补丁
    # 分发，运行时绝不联网下载；仅做检测定位，不做身份识别。
    # mask 会不可逆涂黑，框可能压在正文上，故默认关闭、须用户显式选择。
    face_mode: str = "off"
    # r93：默认不写出任何「可还原凭据」。一个开关同时控制两件事：
    #   ① 不落盘 脱敏映射表.map；② 报告不写「原文 -> 替换值」节选、
    #      低置信度命中的原文、疑似证件号本体。
    # 内存里的 MappingStore 不受影响——它负责跨文件「同原文 -> 同假名」
    # 一致性，关掉会改变识别结果。开启后「还原」与原文残留审计才有凭据。
    write_mapping: bool = False
    # r392（P1，IMA 噪声）：沿用历史映射表（跨批次/跨进程复用同一张表）。
    # 案卷分批脱敏时，同一当事人的证件号/姓名在第二批里仍用第一批的假值，
    # 不再出现「同案多版本假证」。须与 --password（该表原密码）同用；
    # 载入后新条目会写回同一文件。
    reuse_mapping: str = ""
    # r97：产物写盘后重新抽取文本、比对本批已替换原文是否残留（只读）。
    # 默认开；命中只记数量不记原文；图片/扫描页与 overlay 模式按设计跳过。
    # 关掉它不会改变脱敏结果，只少一层「看似成功但含原文」的防线。
    verify_output: bool = True
    # P0 可读性（2026-11-27 用户令）：脱敏产物中假名的视觉样式。
    # 键：bold / underline / italic（bool）、color（"#RRGGBB" 或 ""）。
    # r534（2026-11-29 用户令）：默认红色加粗——「哪些内容被脱敏过」
    # 一眼可辨是默认体验；显式空 dict = 全关（产物与历史版本逐字节一致）。
    # 当前作用于 docx（run 级 rPr 注入）；txt 无样式概念、xlsx 后续版本跟进。
    pseudonym_style: Dict[str, Any] = field(
        default_factory=lambda: {"bold": True, "color": "#FF0000"})
    # r119：扫描型 PDF 附带 OCR 文字版——脱敏稿（位图，不可检索）旁再输出
    # 一个 <名>_脱敏_OCR.txt，内容为 OCR 识别文本**应用同一批 spans 后的
    # 脱敏文本**（不是原始 OCR 文本，否则等于把敏感信息另存一份明文）。
    # 复用涂黑已算好的 spans，不重复 engine.find，零额外 OCR 成本。
    # 无扫描页（或 OCR 未启用）时不产出文件。默认关。
    # r124：实现统一到 redact/formats/ocr_sidecar.py，写盘前加原文残留闸门
    #（高置信残留则不产出）与原子写。
    # r125：**本开关只管扫描型 PDF**，独立图片由 ocr_sidecar_images 单独控制，
    # 两者不联动。字段名沿用 r119 以保持历史 config.json / CLI 兼容。
    ocr_sidecar: bool = False
    # r125：独立图片（jpg/png 等）附带 OCR 文字版，与 PDF 开关完全独立。
    # 案卷里的图片多为证据材料，逐张生成可检索文本既无必要，又多出一份
    # 纯文本副本的暴露面，故单独设开关且默认关；只有确实需要检索图片
    # 文字时才开。实现复用 ocr_sidecar.py；默认关时图片侧连模块都不导入。
    ocr_sidecar_images: bool = False
    # r121：材料类型自动路由——按文件名判定文书类型（笔录/决定书/报告/
    # 合同/检测/裁判文书），文件级额外启用该类高频的**可选**实体。
    # 只增不减（绝不抑制默认启用类型，避免漏脱）；默认关 → 产物逐字节不变。
    # 实现在 redact/material.py，用 contextvars 保证文件级并行隔离。
    material_routing: bool = False
    # r139 建立、r140 补齐三端：可选手动指定材料模板（CLI --material-profile；
    # GUI / 网页端的「材料模板」三态下拉）。为空则按文件名自动判定；非空且
    # 为合法 key 时覆盖自动判定，方便文件名不含关键词的跨行业材料套用对应
    # 策略。仍须 material_routing=True 才生效，默认空 + 默认关，产物逐字节
    # 不变。GUI / 网页端选自动或具体模板会隐含把 material_routing 置 True。
    material_profile: str = ""
    # r136：金额 / 日期公式变形脱敏（用户拍板「全文同公式保比例」）。
    # 同一案卷内所有金额共用同一系数、所有普通日期共用同一整年平移量，
    # 保留比例与间隔关系，便于脱敏后继续核对案情逻辑。
    # 开启时自动把可选的 AMOUNT / DATE 加入本次运行的识别集合（不改
    # DEFAULT_ENABLED）；替换串严格等长，系数只存内存、不落盘。
    # 默认关：连 formula 模块都不导入，默认产物逐字节不变。
    # 边界：与身份证联动的出生日期仍走 r119 生日链，不参与统一平移。
    formula_transform: bool = False

    # J862（J-0276）：司法公开模式——按最高法 2026-01 口径（上网裁判文书
    # 不得隐去法官姓名和案号），为目标场景提供可配置保留白名单。
    # 开启后引擎侧跳过：①CASE_NO 全部；②ORG 中以「人民法院」结尾的；
    # ③PERSON 中带「审判员/审判长/书记员」前缀锚的。
    # 防误用四道闸：默认关（默认产物逐字节不变）；GUI 开关带二次确认
    # 弹窗；日志显式记档每类保留数量；CLI --judicial-public 显式传参。
    # 仅在用户显式选择司法公开用途时启用——under-mask 风险由启用动作
    # 自担，文档与弹窗均须警示。
    judicial_public_mode: bool = False

    # r107：强制脱敏词库（黑名单）。用户事前指定「必须脱敏」的词：
    #   * 识别器漏掉的出现在 find() 末尾按填缝隙语义强制遮罩；
    #   * 命中优先于白名单豁免（_allowed 中黑名单胜出）；
    #   * 完全离线：词表来自本地纯文本文件或界面表单，无任何联网。
    # 默认空 → 引擎行为零变化（默认产物逐字节不变）。GUI 从
    # 强制脱敏词库.txt（exe/当前目录）读取，CLI 用 --blacklist-file。
    blacklist: List[str] = field(default_factory=list)

    # r543：用户自定义正则（补漏模式，J-0248）。每项：
    #   {"name": 规则名, "pattern": 正则串, "enabled": bool(默认 True)}
    # 语义与 blacklist 同构（填缝隙）：识别器与全部补召层都没覆盖的
    # 出现，由自定义正则补召，命中记 CUSTOM 走假名替换；与已有 span
    # 重叠一律让位（主路/补召优先，自定义只补漏）。默认空列表 →
    # 引擎行为零变化。pattern 非法（compile 失败）该条整条丢弃；
    # GUI 管理对话框入库前做 compile 校验+样例计时预检（防 ReDoS）。
    custom_patterns: List[Dict[str, Any]] = field(default_factory=list)

    # PDF 处理模式：
    #   clean   —— 真清洗（默认）。删除原文本绘制指令 + 重绘脱敏文本，
    #               底层不留原文，矢量图形与版式保留。
    #   raster  —— 整页光栅化后像素级涂黑。最彻底、不可逆，体积大。
    #   overlay —— 仅叠加覆盖层（兼容保留），底层文本仍在。
    pdf_mode: str = "clean"
    pdf_dpi: Optional[int] = None           # None 表示自动（r73：按物理内存在 redact_pdf 选 180/200/240）
    pdf_rasterize_scan: bool = True       # 扫描页自动转图 + OCR + 涂黑
    # r441：老式文档默认「先转换格式再脱敏」——转换路径带超时/重试/独立 COM
    # 实例（见 com_convert.py），能脱敏.doc 内嵌照片且产物更干净；本机无
    # WPS/Word 时自动回退字节码等长替换，不影响可用性。
    use_com: bool = True                  # .doc 走本机 WPS/Word COM 转换
    # r535：转换脱敏后产物格式——False（默认）输出 .docx 现代格式；
    # True 转回 .doc 原格式输出（r441 之前的原路径保留，按需开）。
    doc_keep_legacy: bool = False

    officer_names: List[str] = field(default_factory=list)
    whitelist: List[str] = field(default_factory=list)
    password: str = ""

    # 置信度低于该值的命中，在报告里单独列出「⚠ 低置信度命中（建议人工复核）」
    # （借鉴基石 jishi 的仲裁器分桶思路：把不确定的命中与规则强命中断开）。
    # 规则类命中通常 1.0（身份证/证号/电话都过校验位，确定性高）；
    # 词典 NER 命中 0.65~0.75、ONNX/thulac 等模型 NER 在 0.8~0.9。
    # 默认值 0.8 意味着：纯词典 NER 这类「软识别」会被标出，供人工重点核对；
    # 模型 NER 与规则命中则按高置信度处理。可在 config.json 调整。
    low_conf_threshold: float = 0.8

    # 丢弃线（借鉴 pii.engineer threshold 阶段的双阈值语义）：
    # 低于它的候选**直接丢弃**，连 review 桶都不进——噪声不值得人工核对。
    # 必须低于 low_conf_threshold；两线之间 = 「保留但标记复核」。
    drop_line: float = 0.5

    # r273：重叠候选「裁剪后保留」开关。
    # 旧仲裁遇重叠整条丢弃落败候选；r89 只对「地址完全包含机构名」打了补丁，
    # 跨类型部分重叠仍会整段漏脱敏（under-mask）。开启后落败候选先从胜者
    # 区间并集里减去相交部分，剩余子段通过资格门控的保留——对齐 presidio 的
    # REMOVE_INTERSECTIONS 语义。只对 CJK 长文本实体（地址/机构/人名）生效，
    # 号码类含校验位一律不裁（截断后语义碎裂）。
    # r013 起默认开启：实测 under-mask 真泄漏——「…直接向烟台市蓬莱区人民
    # 法院提起行政诉讼」中 38 字长串被 ADDRESS 认走、与 ORG「烟台市蓬莱区
    # 人民法院」部分重叠（重叠「烟台市」3 字）→ ORG 整条丢弃 → 「蓬莱区
    # 人民法院」明文残留（fail-closed 拒产、4 文件实测）。裁剪后落败 ORG
    # 的未重叠段「蓬莱区人民法院」正常替换。号码类不裁，校验位语义安全。
    # 可用 config.json 的 overlap_trim 覆盖（GUI 同名开关同步暴露）。
    overlap_trim: bool = True

    # r293 / Z-0026：同类型相交或相邻的候选先并集合并，再做跨类型仲裁。
    # 关闭时保持历史逐字节行为；开启会改变产物，须重跑 e2e 与压测。
    # 对齐 presidio _merge_same_entity_type_intersections 与 scrubadub _merge_filths。
    merge_same_type: bool = False

    # r334：任务级随机盐（假名批次间随机化）。空字符串 = 由 pipeline.run /
    # 各入口在任务开始时生成一个随机盐并写回本字段，同一任务内所有文件、
    # 所有子进程分片共用该盐 → 批内「同原文同假名」一致性不变；不同任务
    # 盐不同 → 同原文假名不同，防攻击者用一次拿到的映射长期反推。
    # 反序列化历史映射表时从表内读回盐，保证续处理/还原一致。
    # 该字段经 --config-json 透传到子进程；不进 GUI 开关（内部机制）。
    session_salt: str = ""

    # r341：假名批次间随机化总开关。True（默认）= 每批随机盐，同原文跨批次
    # 假名不同（防映射表被反推，r334）；False = 关闭随机化，退回 r201 确定性
    # 派生（同原文任何批次同假名，历史产物可复现/跨批对照）。关闭仅影响假名
    # 取值，不改变识别/版式/一致性；须重跑 e2e 基线（恢复为无盐基线）。
    pseudonym_randomize: bool = True

    # J-0331（r940）：日期统一偏移模式（OpenMed shift_dates 借鉴）。
    # False（默认）= 现行为：每个日期独立确定性漂移（抗链接性更强）。
    # True = 同批所有日期平移同一 N 天（N 由 session_salt 确定性派生，
    # 范围 [-3650, 3650]）——绝对日期隐藏，但批内时间线间隔保留（立案→
    # 调查→处罚的执法时限合理性可核，临床/案件时间线有证据意义）。
    # 权衡：统一偏移牺牲部分抗链接性（攻击者可用批内多个已知日期差分
    # 估计偏移量），换时间线保真；月日字段进位时自然变宽（5月→12月），
    # 版式或轻微移动。默认关，零行为变化；开启改变产物须重跑 e2e。
    date_unified_shift: bool = False

    # r196：大批量（自动子进程分片）阈值——文件总数 ≥ 此值即自动启用
    # 短生命周期子进程分片（直击 r171 长驻进程 native 内存累积根因）。
    # 原硬常量 CHUNK_DIR_AUTO=200 改为可配置：调低更早切子进程（低内存机
    # 更安全，代价是子进程模型重载开销），调高则更大批量才分片。默认 100
    #（较原 200 更保守，常见案卷目录几十~上百文件即享子进程内存安全）；
    # 可用 config.json 的 batch_shard_threshold 或 CLI --batch-shard-threshold
    # 覆盖，进程内产物仍逐字节不变（分片路径本身字节级一致，见 r174）。
    batch_shard_threshold: int = 100
    # r197：大批量分片「尺寸维度」——任一输入目录/文件集合的总字节 ≥ 此值（MB）
    # 也自动启用短生命周期子进程分片（与 batch_shard_threshold 取「或」）。
    # 直击 r196 暴露的真问题：少数巨型扫描件（如 3 个 500MB PDF = 1.5GB OCR
    # 负载）按文件数只有 3 < 100，会留在父进程内处理 → 父进程 native 内存
    # 累积（r171 退化重演）。加尺寸维度后，巨文件强制进分片，每个文件走独立
    # 短命子进程，内存有界。默认 1024MB（1GB）；可用 config.json 或
    # CLI --batch-shard-size-mb 覆盖。per-chunk 切分预算亦复用此值（单片超
    # 此字节即切下一片，修「单巨型目录 = 1 个长驻子进程」问题；见 batch_runner）。
    batch_shard_size_mb: float = 1024.0

    # r362：是否生成并落盘「脱敏报告.txt」。默认 True（维持既有行为）；
    # 关闭后控制台/界面报告展示不受影响，只是不在输出根写报告文件。
    write_report: bool = True
    # J-0309（r922）：密级标识检测——含「绝密/机密/秘密/内部资料/工作秘密」
    # 的文件默认只告警（报告列出类别计数，零明文）；开启本开关则在预扫描
    # 阶段阻断该文件（不写产物、不建映射），防密件静默脱敏后随稿外流。
    # 默认 False 保证零行为变化。密级标识本身是合规标记，不参与替换。
    block_secret: bool = False
    # r362：是否对文件名/文件夹名里的敏感实体做脱敏。r410 起默认 True
    # （r001/r002 连续两轮真实案卷审计确认：产物文件名沿用源 basename 时，
    # 当事人字号/姓名随文件名明文外泄，正文已假名化而文件名可反推主体——
    # 交付即泄漏。开启后文件名主体走与正文同一映射表替换，跨文件一致）。
    redact_filenames: bool = True
    # r362：单进程内文件级并发线程数。0 = 自动（沿用 _default_workers 按
    # CPU/内存分档）；>0 显式指定，CLI --max-workers / GUI 高级选项可设。
    max_workers: int = 0
    # r362：分片模式下并发子进程数。默认 1（保守；r444 实测 2c4t 档 1/2/3
    # 无显著差异）；0=自动按机器分档（见 batch_runner.default_batch_workers）。
    # 调大提升大批量吞吐，代价是内存与模型实例数增加。CLI --batch-workers /
    # GUI 高级选项可设。
    batch_workers: int = 1

    # r364：噪声修复固化与开关拆分。
    # 业务词保护 / 地址前导清洗 / 证件生日确定性三项是**纯 bug 修复**：
    # 没有场景会想要错误产物（法条被误替、法定期间被吞、同人互斥证件号），
    # 故直接固化、不设开关（代码里始终生效）。
    # 宽松识别含策略变更（r86 原本「校验位不过的号进疑似清单不替换」被改为
    # 语境命中时强制替换），保留开关供用户选择；magic-byte 守卫零副作用已
    # 固化、不受本开关影响。默认开，--no-loose-detection 可关。
    loose_detection: bool = True

    def strategy_for(self, entity_type: str) -> str:
        if self.strategy == "per_type":
            st = self.per_type_strategy.get(entity_type, "pseudonym")
            if st == "placeholder":
                # r484：占位符仅支持全局策略。per_type 混配下某类型选
                # placeholder 时，替换串不等长而各 handler 的 pad 标志按
                # 全局 strategy 计算（per_type→pad=True），占位值会经
                # rebuild_with_blank_pattern 截断/补＊、序号丢失（审计
                # r483 findings[6]，仅程序构造可达——GUI per_type 面板
                # 不暴露 placeholder）。回退 pseudonym（等长假名）与
                # per_type 默认一致，pad 兜底对等长值无操作。
                return "pseudonym"
            return st
        return self.strategy

    def is_enabled(self, entity_type: str) -> bool:
        return entity_type in self.enabled

    def keep(self, entity_type: str) -> tuple:
        """该类型遮罩时保留的首尾字符数（配置覆盖优先）。"""
        if self.mask_keep_head is not None and self.mask_keep_tail is not None:
            return (self.mask_keep_head, self.mask_keep_tail)
        return MASK_KEEP.get(entity_type, (0, 0))


def default_per_type_strategy() -> dict:
    """per_type 混合策略的权威映射（r409 自 GUI 下沉至配置层）。

    姓名类用假名（可还原叙事）、号码类用等长遮罩（保版式）。
    此前这 12 项字典内联在 gui._config_from_ui 里——View 层承载业务映射，
    违反分层红线且 CLI/复用方拿不到同一权威。现收敛到此，View 只调用。
    """
    return {
        "PERSON": "pseudonym",
        "OFFICER_NAME": "pseudonym",
        "JUDICIAL_NAME": "pseudonym",
        "ORG": "pseudonym",
        "ADDRESS": "pseudonym",
        "ID_CARD": "mask",
        "OFFICER_ID": "mask",
        "PHONE": "mask",
        "BANK_CARD": "mask",
        "USCC": "mask",
        "CASE_NO": "mask",
        "PLATE": "mask",
        "EMAIL": "mask",
    }


def load_config(path: str | None = None) -> RedactConfig:
    """从 config.json 载入（缺失则用默认值）。"""
    if not path:
        path = os.path.join(os.getcwd(), "config.json")
    if not os.path.isfile(path):
        return RedactConfig()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return RedactConfig()
    if not isinstance(data, dict):
        # r434：顶层非对象（[]/null/字符串等合法 JSON）与解码失败同待——
        # 回退默认值，不让 .items() 的 AttributeError 裸奔成 traceback。
        return RedactConfig()
    known = set(RedactConfig().__dict__.keys())
    cfg = RedactConfig(**{k: v for k, v in data.items() if k in known})
    if not isinstance(cfg.per_type_strategy, dict):
        # r434：config.json 把 per_type_strategy 写成 list/str 时同样会崩，
        # 回退默认空映射（后续 _parse_entities 会按默认策略处理）。
        cfg.per_type_strategy = {}
    # 外部 config.json 可能写错策略名：回退到默认而不是静默走错分支。
    if cfg.strategy not in VALID_STRATEGIES:
        cfg.strategy = "pseudonym"
    # r95：非法人脸模式一律回退「关闭」，绝不静默走到不可逆打码分支。
    if getattr(cfg, "face_mode", "off") not in VALID_FACE_MODES:
        cfg.face_mode = "off"
    # r436：pdf_mode 手写成非枚举值（如数字/列表）时，下游
    # pdf_handler/output_audit 的 .lower() 会 AttributeError 裸崩——
    # 与 strategy/face_mode 同款白名单回退，不让 config.json 拼写错误
    # 变成 traceback。
    if getattr(cfg, "pdf_mode", "clean") not in VALID_PDF_MODES:
        cfg.pdf_mode = "clean"
    cfg.per_type_strategy = {
        k: v for k, v in cfg.per_type_strategy.items() if v in VALID_STRATEGIES
    }
    # P0 可读性：pseudonym_style 结构校验——非 dict/键值非法一律丢弃该键，
    # 全非法回退默认（r534：红色加粗）。显式空 dict 保留 = 用户主动全关。
    # color 只认 #RRGGBB 六位十六进制。
    if not isinstance(cfg.pseudonym_style, dict):
        cfg.pseudonym_style = {"bold": True, "color": "#FF0000"}
    _style = cfg.pseudonym_style
    cfg.pseudonym_style = {}
    for _k, _v in _style.items():
        if _k in ("bold", "underline", "italic"):
            if isinstance(_v, bool):
                cfg.pseudonym_style[_k] = _v
        elif _k == "color":
            if (isinstance(_v, str) and re.fullmatch(
                    r"#[0-9A-Fa-f]{6}", _v or "")):
                cfg.pseudonym_style[_k] = _v.upper()
    # r543：custom_patterns 结构校验——非 list 清空；每项须为含非空
    # name/pattern 的 dict，pattern compile 失败整条丢弃（引擎侧不再
    # 二次兜底，GUI 入库前已做 compile 校验+样例计时预检）。enabled
    # 非 bool 按True 处理（缺省开）。
    # r613（J-0241）：嵌套量词（灾难性回溯必要结构）同样整条丢弃——
    # 标准 re 无 timeout、离线 wheel 无 regex 模块，预防式拒收是零依赖
    # 唯一稳妥解；GUI 录入时同步提示，避免运行期挂死。
    if not isinstance(cfg.custom_patterns, list):
        cfg.custom_patterns = []
    _valid_pats = []
    for _item in cfg.custom_patterns:
        if not isinstance(_item, dict):
            continue
        _name = _item.get("name")
        _pattern = _item.get("pattern")
        if not isinstance(_name, str) or not _name.strip():
            continue
        if not isinstance(_pattern, str) or not _pattern:
            continue
        try:
            re.compile(_pattern)
        except re.error:
            continue
        from .regex_guard import has_nested_repeat
        if has_nested_repeat(_pattern):
            continue
        _valid_pats.append({
            "name": _name.strip(),
            "pattern": _pattern,
            "enabled": _item.get("enabled", True)
            if isinstance(_item.get("enabled", True), bool) else True,
        })
    cfg.custom_patterns = _valid_pats
    return cfg


def save_config_template(path: str) -> None:
    """写出一份配置模板，方便用户改。"""
    data = {
        "strategy": "pseudonym",
        "per_type_strategy": {"OFFICER_ID": "mask", "PERSON": "pseudonym"},
        "enabled": DEFAULT_ENABLED,
        "mask_char": DEFAULT_MASK_CHAR,
        "recursive": True,
        "use_ner": "auto",
        "use_ocr": True,
        "clean_metadata": True,
        "detect_seals": False,
        "face_mode": "off",
        "write_mapping": False,
        "reuse_mapping": "",
        "verify_output": True,
        "ocr_sidecar": False,          # 扫描型 PDF 专用
        "ocr_sidecar_images": False,   # 独立图片专用（r125）
        "material_routing": False,
        "material_profile": "",         # r140 GUI/网页端材料模板手动选择（默认空=自动或关闭）
        "formula_transform": False,     # r136 金额/日期公式变形（默认关）
        "judicial_public_mode": False,  # J862/J-0276 司法公开保留白名单（默认关）
        "pdf_mode": "clean",
        "pdf_dpi": 180,
        "pdf_rasterize_scan": True,
        "use_com": True,                # r441：老式文档默认先转换再脱敏
        "doc_keep_legacy": False,      # r535：产物默认 .docx 现代格式
        "officer_names": [],
        "whitelist": [],
        # r107：强制脱敏词库（默认空；GUI/ CLI 用词库文件维护）
        "blacklist": [],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def ensure_list(value: Sequence[str] | str | None) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return list(value)
