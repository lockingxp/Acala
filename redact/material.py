# -*- coding: utf-8 -*-
"""r121 建立、r139 扩展：材料类型自动路由（纯本地、零新依赖、默认关闭）。

竞品（裁判文书 / 诉讼 / 合同 / 信披）按文书类型各配识别策略；本工具此前
只有一套全局实体开关。本模块提供「按文件名判定材料类型 → 额外启用该类
高频的可选实体」的文件级路由。

r139：把覆盖面从「农业行政执法案卷」扩展到跨行业材料。调研依据见
资料库对齐/r139跨行业脱敏需求调研.md；本模块只落地「判定 + 策略 + 人工
复核提示」三件事，不新增实体类型、不改识别规则、不碰 GUI 布局。每类模板
携带行业分组 sector、需人工复核的字段 focus、依据 basis（均为静态中文
文本，不含原文、不含网络地址）。

设计约束（隐私优先、可与并行架构共存）：
  1. **只增不减**：profile 只能额外启用可选实体，绝不抑制任何默认启用类型——
     抑制会降低脱敏覆盖、造成漏脱，属隐私风险。故开启路由只会更严格。
  2. **默认零行为**：cfg.material_routing 默认 False，engine/pipeline 各加一次
     布尔短路，默认链路产物逐字节不变。
  3. **文件级隔离用 contextvars**：文件级并行共享同一个 engine 实例，不能用
     实例属性存「当前文件类型」（会串味）。ContextVar 在线程池的每个任务
     线程内独立，_process_one 中 set/reset 成对，天然隔离。
  4. **候选缓存键带 profile**：engine.candidates 的 LRU 以文本为键，若不同
     profile 下同一段文本命中不同候选，必须分桶，否则串味。
  5. 判定是确定性纯函数（有序关键词表，具体词优先于泛词），不读文件正文、
     不联网、不加载模型；正文标题兜底仅作为可选参数保留给调用方。
  6. **既有 7 类不回退**：r121 的 7 个 key / label / extra_enabled / reason
     逐字保留，只是补齐 sector / focus / basis 三个说明字段。第 50 节测试
     对这些值有硬编码基线断言，防止扩展时手滑改写。
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Dict, Optional, Sequence, Tuple

from .config import ENTITY_LABELS, OPTIONAL_ENTITIES

# 当前文件正在处理的材料类型 key；None = 未开启路由或通用类型。
MATERIAL_CTX: ContextVar[Optional[str]] = ContextVar("material_profile", default=None)


@dataclass(frozen=True)
class MaterialProfile:
    """一类材料的识别策略与人工复核提示。

    extra_enabled 是唯一的**行为**维度（只额外启用可选实体）；
    sector / focus / basis 只用于报告备注与命令行列出，不影响识别结果。
    """

    key: str
    label: str
    extra_enabled: Tuple[str, ...]
    reason: str
    sector: str = "通用"
    focus: Tuple[str, ...] = ()
    basis: str = ""


# 有序表：越具体的词越靠前；跨行业的具体词整体排在执法通用词之前，
# 避免「医保结算单」被泛词「报告」抢走、「常住人口登记表」被「报告」误判。
# 同一条规则内也按具体→一般排列。r139 新增条目全部使用行业专属词，
# 不含 r121 的 17 个测试文件名，保证既有判定零回归。
_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    # ---- r139：司法 / 裁判（与既有 judgment 区分：卷宗类而非裁判文书本身）
    ("judicial_case", ("起诉意见书", "起诉书", "公诉书", "抗诉书", "侦查卷宗",
                       "检察卷", "证人证言", "刑事卷宗", "被害人材料")),
    ("arbitration", ("仲裁裁决书", "仲裁申请书", "公证书", "公证卷",
                     "授权委托书", "委托书", "律师函", "辩护词", "代理词")),
    # ---- r139：政务公开 / 信访 / 公共资源交易
    ("government", ("信访答复", "信访事项", "信访材料", "举报材料", "检举信",
                    "投诉举报", "行政复议", "政务公开", "信息公示", "公示栏")),
    ("procurement", ("中标通知书", "招标文件", "投标文件", "招标公告", "中标公告",
                     "评标报告", "采购公告", "成交公告", "中标公示", "合同公示",
                     "公共资源交易")),
    # ---- r139：医疗健康
    ("medical", ("电子病历", "住院病案", "门诊病历", "出院记录", "入院记录",
                 "病程记录", "手术记录", "诊断证明", "检验报告单", "检查报告单",
                 "影像诊断报告", "医学影像报告", "处方笺", "知情同意书", "处方",
                 "病历")),
    ("medical_billing", ("医保结算单", "医保结算", "住院费用", "费用清单",
                         "结算清单", "医疗费用")),
    # ---- r139：金融
    ("finance_account", ("银行流水", "账户明细", "交易流水", "资金流水",
                         "对账单", "开户申请书", "银行卡复印件")),
    ("credit_report", ("征信报告", "信用报告", "贷前调查", "授信审批",
                       "贷款申请", "还款记录")),
    ("insurance", ("理赔申请书", "保险理赔", "被保险人清单", "投保单",
                   "理赔报告", "保险单", "保单")),
    ("securities", ("招股说明书", "证券账户", "交割单", "持仓明细", "交易委托",
                    "信息披露", "开户协议")),
    # ---- r139：教育 / 人力资源
    ("education", ("毕业生登记表", "录取通知书", "学籍档案", "学籍信息",
                   "学生档案", "综合素质评价", "学籍卡", "学生名册", "成绩单")),
    ("thesis", ("原创性声明", "学位论文", "毕业论文", "论文送审", "论文封面",
                "盲审")),
    ("hr", ("入职登记表", "背景调查", "背调报告", "个人简历", "劳动合同",
            "员工档案", "人事档案", "薪酬明细", "离职证明", "绩效考核",
            "工资表", "简历")),
    # ---- r139：不动产 / 物流交通 / 财税
    ("property", ("不动产权证", "房屋租赁合同", "不动产登记", "权属证书",
                  "产权登记", "租赁合同", "抵押合同", "共有权人", "房产证")),
    ("logistics", ("快递电子运单", "快递面单", "寄递地址", "物流面单",
                   "快递运单", "电子运单", "运单", "面单")),
    ("traffic", ("交通事故认定书", "事故认定书", "车辆登记", "行车记录",
                 "车辆轨迹", "轨迹数据", "行驶证", "驾驶证")),
    ("tax_invoice", ("增值税发票", "纳税申报", "记账凭证", "财务凭证",
                     "税务稽查", "财务报表", "发票")),
    # ---- r139：科研 / 互联网 / 传媒
    ("research", ("病例报告表", "临床试验", "访谈转写", "伦理批件", "研究方案",
                  "问卷调查", "受试者", "科研数据", "CRF", "问卷")),
    ("customer_service", ("客服工单", "聊天记录", "会话记录", "通话录音",
                          "服务日志", "系统日志", "训练语料", "语料集", "工单")),
    ("media", ("采访记录", "报道素材", "采访稿", "新闻稿", "稿件")),
    # ---- r121：执法案卷通用词（顺序逐字保留，r139 未改动）
    ("judgment", ("判决书", "裁定书", "调解书", "裁判文书", "判决", "裁定")),
    ("lab", ("检验报告", "检测报告", "鉴定报告", "监测报告",
             "检验", "检测", "鉴定", "监测")),
    ("contract", ("合同", "协议", "契约")),
    ("report", ("调查终结报告", "结案报告", "调查报告",
                "调查终结", "结案", "报告")),
    ("decision", ("行政处罚决定书", "处罚决定书", "决定书",
                  "处罚决定", "决定")),
    ("record", ("询问笔录", "调查笔录", "讯问笔录", "陈述笔录",
                "现场笔录", "检查笔录", "笔录", "询问", "陈述")),
)

PROFILES: Dict[str, MaterialProfile] = {
    # ================= r121 既有 7 类：行为字段逐字保留 =================
    "general": MaterialProfile(
        "general", "通用材料", (), "未识别出具体类型，沿用全局实体开关",
        sector="通用",
        focus=("人员身份与联系方式", "证件与账号编号", "机构名称与文书编号"),
        basis="《个人信息保护法》第 4 条、GB/T 35273-2020 附录 B"),
    "record": MaterialProfile(
        "record", "询问/调查笔录", ("DATE",),
        "出生日期与询问时间在笔录中高频，且与身份证生日段关联（r119 生日链）",
        sector="行政执法",
        focus=("被询问人身份与住址", "证人联系方式", "询问地点", "同步录音录像中的口述身份"),
        basis="《行政处罚法》询问笔录要求、行政执法公示办法第 14 条"),
    "decision": MaterialProfile(
        "decision", "处罚决定书", ("DATE", "AMOUNT"),
        "决定日期与罚款金额是决定书的核心案情要素",
        sector="行政执法",
        focus=("当事人姓名与名称", "出生日期与身份证号", "银行账号", "权属证书编号", "财产状况"),
        basis="广东省行政执法公示办法第 14 条（全文公开时隐去项）"),
    "report": MaterialProfile(
        "report", "调查/结案报告", ("DATE", "AMOUNT"),
        "报告含调查起止日期与涉案金额",
        sector="行政执法",
        focus=("涉案人员与举报人", "调查时间线", "涉案数量与货值", "证据编号"),
        basis="《政府信息公开条例》第 16 条（案卷信息可不予公开）"),
    "contract": MaterialProfile(
        "contract", "合同/协议", ("AMOUNT", "ACCOUNT", "PROPERTY_CERT"),
        "合同价款、收款账号与权属证书编号属高频敏感项",
        sector="行政执法",
        focus=("签约主体与代理人", "价款与支付方式", "收款账号", "权属证书编号", "商业秘密条款"),
        basis="黑龙江省《信息化系统敏感信息脱敏规范》表 B.1（36 类字段）"),
    "lab": MaterialProfile(
        "lab", "检验/检测/鉴定报告", ("DATE", "COORD"),
        "采样日期与采样点经纬度是检测报告的 identifiable 要素",
        sector="行政执法",
        focus=("送检单位与联系人", "采样点位经纬度", "样品编号", "检验人签名"),
        basis="GB/T 45574-2025 精准定位信息口径、检测报告要素惯例"),
    "judgment": MaterialProfile(
        "judgment", "裁判文书", ("DATE", "AMOUNT"),
        "裁判日期与涉案金额在判决/裁定书中高频",
        sector="司法裁判",
        focus=("当事人隐名（保留姓氏+某）", "家庭住址与通讯方式", "身份证号与银行账号",
               "健康状况与车牌号", "权属证书编号", "商业秘密", "案号与审判人员姓名按用途保留"),
        basis="最高法《关于人民法院在互联网公布裁判文书的规定》第 8~11 条"),
    # ================= r139 新增 20 类：跨行业 =================
    "judicial_case": MaterialProfile(
        "judicial_case", "检察/侦查/诉讼卷宗", ("DATE", "AMOUNT"),
        "卷宗含案发时间、涉案金额与诉讼时间线",
        sector="司法裁判",
        focus=("被害人/证人/鉴定人姓名", "未成年人及其法定代理人", "技术侦查措施信息",
               "家事与人格权益隐私", "附带民事诉讼原告人"),
        basis="最高法裁判文书规定第 8~10 条；2026-01-08 最高法审管办答复"),
    "arbitration": MaterialProfile(
        "arbitration", "仲裁/公证/律师卷宗", ("DATE", "AMOUNT"),
        "仲裁与公证文书含标的金额、受理与出具日期",
        sector="司法裁判",
        focus=("当事人授权信息", "仲裁员/公证员/代理人姓名", "律所执业证号", "卷宗与公证编号"),
        basis="《政府信息公开条例》第 15/16 条；政务公开负面清单「行政复议、法律诉讼资料」"),
    "government": MaterialProfile(
        "government", "政务公开/信访/举报", ("DATE",),
        "信访与公示材料含受理日期、办理期限与举报时间线",
        sector="政务公开",
        focus=("举报人姓名/身份/单位/地址/联系方式", "检举信原件与复印件",
               "未成年人姓名", "肖像与健康状况", "财产状况", "举报奖励审批"),
        basis="《政府信息公开条例》第 15/16 条；县级政务公开负面清单与信息发布审查制度"),
    "procurement": MaterialProfile(
        "procurement", "招投标/政府采购/公共资源交易", ("AMOUNT", "ACCOUNT"),
        "标书与公示含报价、保证金账号与评标金额",
        sector="政务公开",
        focus=("评委与联系人姓名", "联系电话与通讯地址", "投标报价明细",
               "保证金账号", "统一社会信用代码", "身份证号"),
        basis="《招标公告和公示信息发布管理办法》（发改委令第 10 号）；公共资源交易平台敏感信息保护提示"),
    "medical": MaterialProfile(
        "medical", "病历/诊疗文书", ("DATE",),
        "就诊、采样、手术与出院日期在病历中高频",
        sector="医疗健康",
        focus=("病历号/住院号/就诊卡号", "检查号与影像号", "医师与护士姓名",
               "诊断、用药与既往病史", "DICOM 元数据与影像内置文字", "面部图像与生物识别"),
        basis="GB/T 39725-2020《健康医疗数据安全指南》；GB/T 35273-2020 附录 B；PIPL 第 28 条"),
    "medical_billing": MaterialProfile(
        "medical_billing", "医保结算/费用清单", ("DATE", "AMOUNT", "ACCOUNT"),
        "结算单含费用金额、结算日期与收款账号",
        sector="医疗健康",
        focus=("医保卡号与参保人身份", "结算单号", "费用明细与药品", "收款账号", "就诊机构"),
        basis="GB/T 39725-2020；医保影像云共享规范相关口径（二手，需核实）"),
    "finance_account": MaterialProfile(
        "finance_account", "银行流水/账户明细", ("DATE", "AMOUNT", "ACCOUNT"),
        "流水与对账单以日期、金额、账号为三大主轴",
        sector="金融",
        focus=("交易流水号与客户号", "余额与借贷信息", "短信验证码/动态口令（C3 不得留存）",
               "账户用户名", "开户机构"),
        basis="JR/T 0171-2020《个人金融信息保护技术规范》C3/C2/C1 分级与附录 A 隐藏规则"),
    "credit_report": MaterialProfile(
        "credit_report", "征信报告/贷款材料", ("DATE", "AMOUNT", "ACCOUNT"),
        "征信与授信材料含查询日期、收入与负债金额",
        sector="金融",
        focus=("征信查询记录", "共同借款人", "个人收入明细", "抵押物与担保人", "审批意见"),
        basis="JR/T 0171-2020；GB/T 45574-2025 附录 A（个人收入明细属敏感）"),
    "insurance": MaterialProfile(
        "insurance", "保险保单/理赔", ("DATE", "AMOUNT", "ACCOUNT", "PROPERTY_CERT"),
        "保单与理赔含保额、赔付金额、账号与标的权属编号",
        sector="金融",
        focus=("保单号与被保险人/受益人", "健康告知与诊断", "理赔金额", "收款账号", "标的权属证书编号"),
        basis="JR/T 0171-2020 C2（保险理赔）；PIPL 医疗健康敏感个人信息"),
    "securities": MaterialProfile(
        "securities", "证券开户/交易/信披", ("DATE", "AMOUNT", "ACCOUNT"),
        "交割单与信披材料含交易日期、金额与资金账号",
        sector="金融",
        focus=("证券账户与资金账号", "委托流水与持仓明细", "实际控制人", "关联方与一致行动人"),
        basis="JR/T 0171-2020；信息披露格式准则（二手，需核实）"),
    "education": MaterialProfile(
        "education", "学籍/成绩/学生档案", ("DATE",),
        "学籍与成绩材料含出生日期、入学与毕业日期",
        sector="教育",
        focus=("学籍号/学号", "未成年人姓名", "监护人及家庭成员信息", "成绩与评语", "家庭住址"),
        basis="教育部《中小学生学籍管理办法》（2025 修订）第 24 条；各省实施细则 2026 年施行"),
    "thesis": MaterialProfile(
        "thesis", "学位论文/盲审材料", (),
        "盲审版只需移除作者身份信息，不额外启用可选实体以免破坏学术数据",
        sector="教育",
        focus=("作者与导师姓名", "封面学号", "致谢中的个人信息", "原创性声明签名", "课题组成员"),
        basis="学位授予信息管理要求（二手，需核实）；PIPL 最小必要原则"),
    "hr": MaterialProfile(
        "hr", "简历/劳动合同/员工档案", ("DATE", "AMOUNT", "ACCOUNT"),
        "人事材料含入职日期、薪酬金额与工资卡账号",
        sector="人力资源",
        focus=("工号", "薪酬与个税明细", "紧急联系人", "体检与病史材料",
               "家庭成员信息", "背调结论", "生物识别信息"),
        basis="PIPL 第 28/29 条；GB/T 45574-2025 附录 A（收入明细敏感）；HR 字段分级实务"),
    "property": MaterialProfile(
        "property", "不动产/权属/租赁", ("DATE", "AMOUNT", "ACCOUNT", "PROPERTY_CERT"),
        "权属与租赁材料含登记日期、价款、账号与证书编号",
        sector="不动产",
        focus=("不动产权属证书编号", "产权人与共有权人", "单元户室号", "抵押信息", "收款账号"),
        basis="最高法裁判文书规定第 10 条（权属证书编号应删除）；地方信息公示规范"),
    "logistics": MaterialProfile(
        "logistics", "快递运单/物流面单", ("DATE",),
        "运单含寄递日期与签收时间",
        sector="物流交通",
        focus=("收寄件人姓名", "联系电话", "单元户室号", "运单号", "内件信息", "虚拟安全号"),
        basis="《快递电子运单》国家标准（姓名隐藏 1 字以上、电话隐藏 6 位以上、地址隐藏单元户室号）"),
    "traffic": MaterialProfile(
        "traffic", "车辆/事故/车险/轨迹", ("DATE", "AMOUNT", "COORD"),
        "事故与轨迹材料含时间、赔付金额与位置坐标",
        sector="物流交通",
        focus=("车牌号与 VIN 车架号", "行驶轨迹与精准定位", "驾驶人证号", "事故地点坐标", "保险赔付"),
        basis="GB 48319-2026（2027-10-01 实施，适用范围需核实）；GB/T 45574-2025 精准定位口径"),
    "tax_invoice": MaterialProfile(
        "tax_invoice", "税务/发票/财务凭证", ("DATE", "AMOUNT", "ACCOUNT"),
        "发票与凭证含开票日期、金额与开户行账号",
        sector="财税",
        focus=("纳税人识别号", "发票代码与号码", "开户行账号", "财务经办人", "工资表与账簿"),
        basis="政务公开负面清单「财务凭证、账簿」；地方《信息化系统敏感信息脱敏规范》表 B.1"),
    "research": MaterialProfile(
        "research", "临床试验/问卷/科研数据", ("DATE",),
        "CRF 与随访记录含入组日期与访视时间",
        sector="科研",
        focus=("受试者编码与鉴认代码表", "CRF 直接标识符", "访谈录音转写",
               "年龄/性别/民族等准标识符组合", "基因与罕见病表型高维数据", "知情同意书签名"),
        basis="GCP 与中国临床试验注册中心匿名化流程；2026 年跨机构脱敏试行标准（二手，需核实）"),
    "customer_service": MaterialProfile(
        "customer_service", "客服工单/聊天记录/日志/AI 语料", ("DATE", "ACCOUNT"),
        "工单与会话含时间戳、订单账号与支付账号",
        sector="互联网",
        focus=("用户 ID 与会话 ID", "设备标识与 IP 地址", "订单号", "语音转写中的验证码",
               "用户输入 prompt 与上传附件", "交互数据用于模型训练的授权边界"),
        basis="PIPL 第 14 条（目的变更需重新同意）；《人工智能拟人化互动服务管理暂行办法》（施行日期需核实）"),
    "media": MaterialProfile(
        "media", "采访/新闻稿件/出版", (),
        "稿件以隐名约定为主，不额外启用金额/日期以免破坏事实叙述",
        sector="传媒",
        focus=("受访者身份与化名约定", "未成年人影像", "未公开信源", "采访地点与时间"),
        basis="PIPL 第 27 条（已公开个人信息的合理范围，二手，需核实）"),
}

# 模块级自检：防止策略表手滑写出未定义实体、误启用默认已开类型、
# 或新增模板漏填行业说明。这些检查在 import 时执行，不进热路径。
_OPTIONAL = frozenset(OPTIONAL_ENTITIES)
for _p in PROFILES.values():
    for _e in _p.extra_enabled:
        if _e not in ENTITY_LABELS:
            raise ValueError(f"材料策略含未定义实体类型：{_e}")
        if _e not in _OPTIONAL:
            raise ValueError(f"材料策略只能额外启用可选实体：{_e}")
    if _p.key not in PROFILES:
        raise ValueError(f"材料策略 key 不一致：{_p.key}")
    if not (_p.sector and _p.focus and _p.basis and _p.reason):
        raise ValueError(f"材料策略说明字段不完整：{_p.key}")
for _key, _words in _RULES:
    if _key not in PROFILES:
        raise ValueError(f"关键词规则指向未定义策略：{_key}")
    if not _words:
        raise ValueError(f"关键词规则为空：{_key}")
del _p, _e, _key, _words, _OPTIONAL


def detect_material(filename: str, text_sample: str = "") -> str:
    """按文件名（去扩展名）判定材料类型；文件名无命中时可用正文标题兜底。

    返回 PROFILES 的 key，未命中一律 "general"。判定为纯子串匹配、有序优先，
    不含正则回溯、不读磁盘、不依赖语言模型。
    """
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    stem = "".join(stem.split())  # 去掉空格/全角空格/换行，兼容 "询问 笔录5"
    head = "".join(text_sample[:240].split())
    # 两轮扫描：文件名整体优先于正文。若把 stem 与 head 混在同一次
    # 关键词循环里，正文里的泛词（如「合同」）会越过文件名里的具体词
    # （如「询问笔录」）抢先命中——实测踩过，故显式分轮。
    for source in (stem, head):
        if not source:
            continue
        for key, words in _RULES:
            for w in words:
                if w in source:
                    return key
    return "general"


def resolve_material(filename: str, text_sample: str = "",
                     override: str = "") -> str:
    """r139：文件名自动判定 + 可选手动指定模板（--material-profile）。

    override 必须是 PROFILES 的合法 key；非法值不抛异常、回退 "general"，
    由 CLI 的 argparse choices 在入口处拦截，避免用户拼错造成整批失败。
    override 只在 material_routing 开启时由 pipeline 传入。
    """
    if override:
        return override if override in PROFILES else "general"
    return detect_material(filename, text_sample)


def effective_enabled(base: Sequence[str], profile_key: Optional[str]) -> Tuple[str, ...]:
    """在全局开关基础上叠加该材料类型的额外实体（只增不减，保持原顺序）。"""
    if not profile_key or profile_key not in PROFILES:
        return tuple(base)
    extra = PROFILES[profile_key].extra_enabled
    if not extra:
        return tuple(base)
    known = set(base)
    merged = list(base)
    for etype in extra:
        if etype not in known:
            merged.append(etype)
            known.add(etype)
    return tuple(merged)


def profile_label(profile_key: Optional[str]) -> str:
    """返回中文标签（未知 key 回退通用），用于报告备注。"""
    if profile_key not in PROFILES:
        return PROFILES["general"].label
    return PROFILES[profile_key].label


def sectors() -> Tuple[str, ...]:
    """按策略表插入顺序返回去重后的行业分组，供命令行列出。"""
    seen = []
    for p in PROFILES.values():
        if p.sector not in seen:
            seen.append(p.sector)
    return tuple(seen)


def list_profiles() -> Tuple[MaterialProfile, ...]:
    """确定性顺序的全部模板（dict 在 3.7+ 保序，显式 tuple 化防外部改写）。"""
    return tuple(PROFILES.values())


def profile_lines() -> Tuple[str, ...]:
    """命令行 `materials` 子命令用的一行摘要；不含原文、不含网络地址。"""
    lines = []
    for p in PROFILES.values():
        extra = "、".join(ENTITY_LABELS.get(e, e) for e in p.extra_enabled) or "沿用全局"
        lines.append(f"{p.sector} | {p.key} | {p.label} | 额外启用：{extra} | 复核：{'、'.join(p.focus[:3])}")
    return tuple(lines)


def note_for(profile_key: Optional[str]) -> str:
    """生成写进 FileResult.notes 的一行说明（不含原文、不含敏感信息）。

    r139：附带行业分组与「建议人工复核」的前三项字段，把跨行业调研里
    工具**不能保证自动覆盖**的边界显式写进报告，避免用户误以为万能。
    """
    p = PROFILES.get(profile_key or "general", PROFILES["general"])
    if not p.extra_enabled:
        head = f"材料类型路由：{p.sector} / {p.label}，沿用全局实体开关（{p.reason}）"
    else:
        names = "、".join(ENTITY_LABELS.get(e, e) for e in p.extra_enabled)
        head = f"材料类型路由：{p.sector} / {p.label}，额外启用 {names}（{p.reason}）"
    return f"{head}；建议人工复核：{'、'.join(p.focus[:3])}。依据：{p.basis}"
