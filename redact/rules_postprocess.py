"""
机构/地址命中后处理族（r943 / J-0321 第 2 批自 rules.py 迁出）。

职责：RE_ORG/RE_ADDR 贪婪命中的前置清洗——去日期残留、剥前导功能词/
人名、切机构前置地址、地址越界截断、键卫生复核。纯文本进/文本出，
行为由 r005/r007/r008 系列测试锁定；本迁移零行为变化，唯一例外：

  * r943 快照修复：_trim_leading_org 改为动态读 rules_person._STRICT_ADDR_TRIM
    （原 rules.py 经 import * 快照绑定，configure_noise_fixes 重绑定后
    rules.py 视图不跟随——r364「测试显式关闭对照」从未真正生效）。
    测试只断言词表维度，无 strict 维度断言，修复无破坏面。

⚠️ 受控循环约束（同 rules_patterns，见 rules.py 头部 r483 注释）：
本模块反向依赖 rules_person/rules_patterns（二者又反向 import 门面），
必须先加载 redact.rules（或经 engine/pipeline 间接加载）；
禁止直接 `import redact.rules_postprocess`。
"""

from __future__ import annotations

import re
from typing import Optional

from .dictionary import ORG_SUFFIXES
from . import rules_person as _rp
from .rules_person import _DIV_TAILS, is_plausible_person_name
from .rules_patterns import _ORG_SUFFIX_TAIL_RE

# ---------------------------------------------------------------- 机构/地址：命中后前置清洗（去过度贪婪）
#
# 后缀正则容易把前文动词、甚至日期一并卷进实体区间，生成大段「某某某」且可能误伤
# 非敏感信息（如把「未发现2025年10月22日」「当事人」「可自收到本决定书之日起
# 六十日内依法向」整段脱敏）。这里在命中后做两件事：
#   1) 去掉开头的日期/数字残留与前导功能词/动词；
#   2) 若机构把前置地址也吞了（村/镇/乡 + 公司），切出真正的机构部分。
# 仅「收窄」区间，绝不扩大，不会引入漏报。

_ORG_LEAD_BLOCK = [
    # 长句型（行政复议/送达等法定表述）
    "可自收到本决定书之日起六十日内依法向",
    "人民政府申请行政复议或自收到本决定书之日起六个月内依法向",
    "自收到本决定书之日起六十日内依法向",
    # 介词 / 动词 / 公文词
    "当事人", "根据", "依据", "按照", "关于", "对于", "由于", "未发现", "经查",
    "现查明", "执法人员", "调查", "申请人", "被申请人", "被处罚人", "处罚人",
    # r585：现场叙述动词引导——lazy RE_ORG 从「执法检查现场发现安徽舒俊
    # 生物科技有限公司」的「执」起跳，整段前导被卷进机构键（实测兽药卷
    # 「执法检查现场发现XX公司」整体假名化，叙述语境全毁）。只收多字
    # 短语不收裸「发现/查获」——「发现者科技有限公司」类名字面不误伤。
    "执法检查现场发现", "现场检查发现", "执法检查发现", "现场发现",
    "现场查获",
    "本机关", "本局", "该局", "我局", "相对人", "结合", "鉴于", "通过",
    "对", "向", "由", "经", "因", "在", "将", "把", "为", "其", "此",
    "该", "这", "那",
    # r441：「受XX委托」「受XX指派」的「受」是介词前导——不剥会生成脏键
    # 「受烟台XX有限公司」，与干净键并存造成文件名裸字号召回双键歧义跳过
    # （金案卷「环众_脱敏」文件名漏脱实测）。与「对/向/由」同族，仅前导
    # 剥离，不影响真名以「受」起头的机构（机构名极少以此起首）。
    "受委托", "受指派", "受送达", "受",
    # r006：救济条款/送达句式前导（法规固定搭配）。RE_ORG 左滑前缀会把
    # 「本处罚决定书之日起六十日内向昌黎县人民政府」整段吞成一个机构命中，
    # 救济路径完全不可辨（r005 审计 P2）。前导剥离后只剩具体机构名
    # （昌黎县人民政府）；裸泛称（人民法院/人民政府）另由 _post_org 丢弃。
    # 长分支必须排在短分支前（Python 字面交替取首个命中分支）。
    "本处罚决定书之日起六十日内向",
    "处罚决定书之日起六十日内向",
    "决定书之日起六十日内向",
    "本处罚决定书之日起",
    "处罚决定书之日起",
    "决定书之日起",
    "之日起六十日内向", "之日起六日内向", "之日起十五日内向", "之日起三十日内向",
    "六十日内向", "六日内向", "十五日内向", "三十日内向",
    "六个月内依法直接向", "个月内依法直接向", "日内依法直接向", "内依法直接向",
    "六个月内依法向", "个月内依法向", "日内依法向", "内依法向",
    "个月内依法直接",     "依法直接向", "可以依法向", "并依法申请", "依法申请",
    "依法向", "直接向", "日内向",
    # r006：经营/店铺引导词——「我现经营一家农资店」整串被 ORG 左滑
    # 前缀吞成命中（r005 审计 P2 越界吞字）。
    "我现经营", "现经营", "经营一家", "经营着一家", "开了一家",
    "开设一家", "店名是", "暂存于", "暂存", "一家",
    # r007：指示词前导——后缀表扩个体户行业词后，「这家超市/每家药房」
    # 类指示短语会整串成 ORG 命中，剥掉指示词只留真店名。
    "这家", "每家", "各家", "哪家", "那家",
    # 款项/账户类前导（"将罚款缴至XX公司""汇入XX账户"）
    "罚款缴至", "缴至", "汇入", "转入", "转入至", "划拨至", "支付至", "转入账户",
    "账号", "账户", "开户行", "汇入", "退还至", "退还",
    # r008（r007 审计 P2）：合同/诉讼语境前导——「向甲方所在地人民法院提起
    # 诉讼」的机构命中吞入「甲方所在地」（管辖条款不可读）；「知悉当事人
    # 名称变更为XX公司」吞入「名称变更为」；「考核目标为市对区」「考核依据
    # 为市生态环境局…」地址通道吞入考核前导。
    "甲方", "乙方", "所在地", "名称变更为", "考核目标为", "考核依据为",
    # r435（r009 审计 P2）：机关切割后的动词链——「农业农村局移送东营市…」
    # 切掉机关名后头部剩「移送」，真地址不起于「移送」。
    "移送",
    # r435（r008 遗留 P2 经开区简称修复的连带）：「考核对象为长沙经开区」
    # —经开区入机构后缀表后左端吞入「考核对象为」，与考核目标为/考核依据为同族。
    "考核对象为",
]
# r84 速度轮：前导块匹配由「逐条 startswith 线性扫描」改为单条锚定正则。
# Python re 的字面量交替按书写顺序取首个成功分支，与本列表原 break-on-first
# 语义逐位等价（含「经查」优先于单字「经」这类长前缀优先顺序）；命中路径上
# _trim_leading_org 每段会被迭代调用数十次，改后每次少一轮 O(len) 的
# Python 级循环，实测每段节省可观的解释器开销。
_ORG_LEAD_BLOCK_RE = re.compile(
    r"^(?:" + "|".join(re.escape(b) for b in _ORG_LEAD_BLOCK)
    # r470 审计 P1：单字「被」从块表移到这里——「被告济宁市宏图化工中心」
    # 原被剥成「告济宁市宏图化工中心」（「被告」完整角色词被拆一半，
    # 「告」悬尾进键）。负向 lookahead：被告/被诉/被申/被执行 不剥单字，
    # 完整词由 _ENTITY_PREFIX_NOISE_RE（r020 表）与 r470 salvage 处理。
    + r"|被(?![告诉申执]))"
)
_ORG_SPLIT_ADDR = set("村屯寨组队镇乡")

# 地址起点锚点：中文地址必以行政区划/道路门牌起首。
# 用「首个行政令牌」定位真实地址起点，把其前的前导动词/介词/日期全部丢弃。
# 注意：前瞻式锚点（^.*?(?=[一-龥]*?省)）在位置 0 必成功（前导字也是一-龥），
# 故这里改为「搜索首个行政令牌并切到其前」，才能稳定收窄。
_ADDR_TOKEN = re.compile(
    r"[一-龥]{1,6}(?:省|自治区|市|区|县|旗|镇|乡|民族乡|街道|村|社区|行政村|"
    r"屯|寨|组|队|路|道|街|巷|弄|号|栋|幢|单元|室|大厦|广场|园区|苑|庄|桥)"
)
# 地址前导短语（农业执法文书常见「送达地址为 / 住址为 / 位于 …」）。
# 这些固定公文短语直接作为边界截掉，仅收窄不扩大，不会引入漏报。
_ADDR_LEAD_BLOCK = [
    "处罚决定送达地址为", "送达地址为", "现住址为", "住址为", "地址为",
    "居住地址为", "通讯地址为", "家庭住址为", "户籍地址为", "注册地址为",
    "位于", "住在", "居住于", "其住址", "其地址", "其住所", "住所为",
    "其现住址", "其家庭住址",
    # 场所类前导（公文常用「经营场所位于…」「经营场所：…」）
    "经营场所位于", "经营场所为", "经营场所：", "经营场所",
    # 道路门牌型地址（分支B）常带的无「为」字标签前导
    "住址", "住所", "地址", "现场位于", "登记地址", "联系地址", "单位地址",
    "通讯地址", "居住地", "经营地点", "场所地", "案发地", "违法地点",
]
# r84 速度轮：同 _ORG_LEAD_BLOCK_RE，地址前导短语也改为锚定正则
# （_post_addr 每次命中都调用两遍 _trim_addr_lead，原为 O(50) 线性扫描）。
_ADDR_LEAD_BLOCK_RE = re.compile(
    r"^(?:" + "|".join(re.escape(b) for b in _ADDR_LEAD_BLOCK) + r")"
)
# 「标签：地址」剥离：形如「登记地址：登州路67号」的命中，冒号及其前
# 的短标签（≤6 汉字）一律剥掉——冒号本身绝不属于地址。仅收窄不扩大。
_ADDR_LABEL_RE = re.compile(r"^[一-龥]{0,6}[：:]")
# 前置介词剥离：「于/在/到/至…北大街1号在…」里 midB 海绵会吸收句首介词
# 造出「于北大街1号」。真实地址从不起于介词，剥掉它（仅收窄）。
# 可选前缀「号」：分支B 前缀类含 CJK，匹配可能从前置案号尾字「…〔2026〕5号于」
# 起步（「号于北大街1号」）——号属案号不属于地址，一并剥掉。
_ADDR_PREP_RE = re.compile(r"^号?[于在到至向自从由经]")
# 功能字集合：地址前缀若含这些字，说明是被动词/介词前导「卷」进来的，可安全截断；
# 地名（如「新疆」的「新」）不含这些字，故不会误伤真实长地名。
_FUNC_CHARS = set("为对向经因为在将把被由据依按关于与及其本该此这那现查未已至从自拟请结合鉴于通过调查收到之日日内的着过等和或之而于则若如")
_ORG_COMMERCIAL = (
    "有限公司", "有限责任公司", "股份有限公司", "公司", "合作社", "联合社",
    "集团", "企业", "商行", "经营部", "门市部", "经销处", "批发部", "农资店", "服务站",
)
_SEP_CHARS = set("\x00 \t\n\r\v\f")

# 前导功能词/动词（借鉴 Presidio 上下文增强：去掉实体前的介词/动词，收窄边界）。
_LEAD_FUNCS = re.compile(
    r"^(?:可|依法|向|根据|依据|按照|关于|对于|由于|未发现|经查|现查明|"
    # r008（r007 审计 P2）：证据/核查/变更类动词引导——「证明当事人经营
    # 青岛某生物科技有限公司」「购进XX公司」「执法人员核查烟台XX公司」
    # 「知悉当事人名称变更为XX公司」整段卷进机构名（证据链描述不可读）。
    # 必须排在单字分支（经/到/来…）之前——Python 字面交替取首个命中，
    # 「经营」若排在单字「经」之后会被拆成「经」+「营」。
    r"证明|经营|购进|核查|知悉|须提供|变更为|"
    # r435（r009 审计 P2）：动词+机构后缀 FP——「同意公司使用募集资金」
    # 205 处、「优化公司」——动词在机构后缀前被 lazy 前缀卷进命中，
    # 剥离后剩 2 字拒。排单字分支前（同「经营」教训）。
    r"同意|优化|"
    r"对|由|经|因|在|将|把|被(?![告诉申执])|为|其|此|该|这|那|自|至|从|让|使|请|拟|"
    # r007：人称代词与趋向动词——「我开了一家店」「他去药店买药」整串
    # 成 ORG 命中后代词/动词跟着店名一起被假名化（r007 实测）。
    # r435（r009 审计 P2）：复数代词必须排单字前——「我们是烟台市农业
    # 农村局」被单字「我」抢先剥成「们是烟台市…」（r433「经营」同类教训）。
    r"我们|你们|他们|她们|我|你|他|她|它|去|到|来|开设|开了|开办|"
    # r435：「是烟台市农业农村局」——判断句式的「是」卡住剥离链。
    r"是|"
    r"申请人|被申请人|被处罚人|当事人|本机关|本局|该局|我局|相对人|"
    # r412（r002 审计 #4）：叙述角色词——「询问举报人鲍长林和烟台佳果缘…」
    # 的「举报人」卡住前导剥离链，机构名候选整段过度延伸后输给 NER 人名
    # 碎片，公司名裸奔。角色词随功能词一并剥离。
    r"举报人|询问人|投诉人|反映人|报告人|经办人|联系人|"
    r"委托代理人|代理人|代表人|法定代表人|被询问人|被委托人|"
    r"结合|鉴于|通过|调查|执法人员|收到|本决定书之日起|六十日内|"
    r"之日起|之日|内|的|了|着|过|等|和|与|及|或|之|而|于|则|若|如|"
    # 第44轮补：缴款指引类动词引导（「电脑登录山东省财政厅官方网站」
    # 中 ORG 前缀吸收了「电脑登录」二字，属过脱敏方向的边界不精确）。
    r"电脑登录|登陆|登录|"
    # r412（r002 审计 #4）：叙述动词引导——惰性 RE_ORG 会把「戚余波陈述
    # 烟台佳果缘…有限公司」「询问举报人鲍长林和…」整段卷进机构名；人名
    # 剥离步（步骤5）只认功能字后继，「陈述」卡住剥离链致公司名裸奔泄漏。
    r"陈述|询问|举报|委托|代理|申请|投诉|反映|检查|来电|来访|接到)+"
)


# 预编译（原为函数体内 re.sub/re.match 每次走 re 缓存查找，
# _trim_leading_org 对每个机构/地址命中都会迭代调用多次）
# r006：机构命中开头的日期/数字残留（「2024年5月XX公司」「（2024）XX公司」）。
# r470 审计 P1：字符类原本允许纯汉字残留（「日/月/年」单字即可剥），
# 实测「日照市康荀环保集团有限公司」首字「日」被当天数残留剥掉，
# 产出「照市康荀…」断头键（r006 注释记过「一家农资店」的「一」同型坑，
# 当时不救了「一」未救「日」）。日期残留必含数字/字母/左括号锚——
# 纯汉字头（日照/一人/三立）是机构名字面，不剥。
_LEAD_DATE_RESIDUE_RE = re.compile(
    r"^(?=[\dA-Za-z（(])[\dA-Za-z年月日时分秒（）()\-一二三四五六七八九十百千万零〇]+")
_LEAD_PUNCT_RE = re.compile(r"^[、，,。；;：: \t]+")
_CJK_HEAD_2_4_RE = re.compile(r"^[一-龥]{2,4}")

# r412（r002 审计 #4）：人名后接叙述动词 → 前缀人名可安全剥离。
# 只收「人名+动词+机构名」叙述结构的动词，不含机构名内用字
# （销售/贸易等是公司名字面，不入表，防误剥「XX销售有限公司」）。
_ORG_STRIP_VERBS = frozenset({
    "陈述", "询问", "举报", "委托", "代理", "申请", "投诉", "反映",
    "检查", "来电", "来访", "接到", "委派", "安排", "汇报",
})

# r362：strict_addr_trim 开启时用的扩展前导正则——补「以」字与阿拉伯数字
# 期限（60日内/6个月内），修「可以自收到本决定书之日起60日内向烟台…」在
# 「以」处卡死、"日内向"被吞成"某某某"的问题。默认关闭，既有产物不变。
_LEAD_FUNCS_STRICT = re.compile(
    r"^(?:可|以|依法|向|根据|依据|按照|关于|对于|由于|未发现|经查|现查明|"
    # r008：证据/核查/变更类动词引导（顺序在单字分支前，同 _LEAD_FUNCS）。
    r"证明|经营|购进|核查|知悉|须提供|变更为|"
    # r435：动词+机构后缀 FP（同 _LEAD_FUNCS：同意公司/优化公司）。
    r"同意|优化|"
    r"对|由|经|因|在|将|把|被(?![告诉申执])|为|其|此|该|这|那|自|至|从|让|使|请|拟|"
    # r007：人称代词与趋向动词（与 _LEAD_FUNCS 同步）——复数排单字前
    # （r435：「我们是烟台市」被单字「我」抢先拆分）。
    r"我们|你们|他们|她们|我|你|他|她|它|去|到|来|开设|开了|开办|"
    r"是|"
    r"申请人|被申请人|被处罚人|当事人|本机关|本局|该局|我局|相对人|"
    r"举报人|询问人|投诉人|反映人|报告人|经办人|联系人|"
    r"委托代理人|代理人|代表人|法定代表人|被询问人|被委托人|"
    r"陈述|询问|举报|委托|代理|申请|投诉|反映|检查|来电|来访|接到|"
    r"结合|鉴于|通过|调查|执法人员|收到|本决定书之日起|六十日内|六十日|六个月内|"
    r"\d+日内|\d+个月内|日内向|之日起|之日|内|的|了|着|过|等|和|与|及|或|之|"
    r"而|于|则|若|如|电脑登录|登陆|登录)+"
)
# r362：严格模式的机构前导块（阿拉伯数字法定表述 + 中文章节句）
_STRICT_ORG_LEAD_RE = re.compile(
    r"^(?:可自收到本决定书之日起\d+日内依法向|"
    r"自收到本决定书之日起\d+日内依法向|"
    r"自收到本决定书之日起\d+个月内依法向|"
    r"\d+日内依法向|\d+个月内依法向|日内向依法向|日内向)"
)


def _trim_leading_org(name: str) -> str:
    """去掉开头的日期/数字残留、前导功能词/动词，以及被误卷进来的前置人名。

    例如「执法人员迟荣海、宋先鹏对烟台环众农业服务有限公司」会被收窄为
    「烟台环众农业服务有限公司」。仅收窄、绝不扩大，不会引入漏报。

    迭代直到稳定：每次剥一层前缀（数字/功能词/机构前导块/标点/人名），
    直到头部不再有可剥离的非机构内容。
    """
    prev = None
    while prev != name:
        prev = name
        # 1) 机构前导块（当事人 / 根据 / 罚款缴至 / 救济句式 / 经营引导…）
        #    r006：提到日期残留**之前**——残留正则含「一」等数字字，会把
        # 「一家农资店」的「一」当天数残留吃掉只剩「家农资店」；块词表
        # 更精确（一家/我现经营），先剥块再剥残留。
        m = _ORG_LEAD_BLOCK_RE.match(name)
        if m:
            name = name[m.end():]
            continue
        # 2) 开头日期/数字残留
        name = _LEAD_DATE_RESIDUE_RE.sub("", name)
        # 3) 前导功能词/动词（可依法向 / 对 / 经 / 因 …）
        #    r362：strict_addr_trim 开启时用扩展表（含「以」/阿拉伯数字期限），
        #    避免清洗在「可以自…60日内向」的「以」处卡死吞掉法定期间。
        lead_re = _LEAD_FUNCS_STRICT if _rp._STRICT_ADDR_TRIM else _LEAD_FUNCS
        m = lead_re.match(name)
        if m:
            name = name[m.end():]
            continue
        if _rp._STRICT_ADDR_TRIM:
            sm = _STRICT_ORG_LEAD_RE.match(name)
            if sm:
                name = name[sm.end():]
                continue
        # 4) 前导标点（、，,。；;：: 等）
        name = _LEAD_PUNCT_RE.sub("", name)
        # 5) 前导人名（如「迟荣海」「宋先鹏」）—— 仅当其后紧跟标点/动词/「的」时才切，
        #    避免误切「苏宁电器」「海尔集团」这类以姓氏起头的真机构名。
        #    注意：[一-龥]{2,4} 贪婪可能把「宋先鹏对」整段吃掉，故从右收缩到最长的人名前缀。
        hm = _CJK_HEAD_2_4_RE.match(name)
        if hm:
            head = hm.group(0)
            for L in range(len(head), 1, -1):
                cand = head[:L]
                if is_plausible_person_name(cand):
                    head = cand
                    break
            else:
                head = ""
            if head:
                after = name[len(head):]
                if after and (
                    after[0] in "、，,。；;：:（(（"
                    # r007：补「等/是」系连接词——「张骏良等对烟台市蓬莱区」
                    # 的人名头因「等」不在边界表而剥不掉，整段被当地址吞掉
                    # （r007 实测：执法人员名被换成人名+区划假串）。
                    or after[0] in "对向与和及或与把被为至从自经因在将等是其"
                    or after[:2] in ("等对", "等向", "等和", "等与", "等及",
                                     "以及", "或是", "但是", "而是", "却是")
                    or after.startswith("的")
                    # r412（r002 审计 #4）：人名后接叙述动词（「戚余波陈述
                    # 烟台佳果缘…」）同样证明前缀是被卷进来的，剥人名留机构。
                    or after[:2] in _ORG_STRIP_VERBS
                ):
                    name = after.lstrip("、，,。；;：: \t等是")
                    continue
    return name


def _split_org_address(name: str) -> str:
    """机构名把前置地址也卷进来（村/镇/乡 + 公司）时，切出真正的机构部分。"""
    idx = -1
    for ch in _ORG_SPLIT_ADDR:
        p = name.rfind(ch)
        if p > idx:
            idx = p
    if idx < 0:
        return name
    tail = name[idx + 1:].lstrip("东南西北中")
    # 仅当尾部是商业后缀时才切分，避免误切「XX镇人民政府」之类
    if any(s in tail for s in _ORG_COMMERCIAL):
        return tail
    return name


# r006：裸泛称——前导剥离后不带任何专名前缀的机构泛称。救济条款
# 「并依法申请人民法院强制执行」剥离「并依法申请」后只剩「人民法院」，
# 无任何可识别性，保留只会把救济句式打成星串（r005 审计 P2）。
_ORG_BARE_GENERIC = (
    "人民法院", "人民政府", "行政机关", "有关机关", "司法机关",
    "权力机关", "监察机关", "检察机关", "审判机关",
)
# r006：单字泛称前缀（县/市/省/区/乡/镇/旗）+法院/政府——「县人民政府」
# 「县人民法院」在文内不指名具体县，替换后救济句式成「向某某某某某申请」
# 不可辨；专名前缀（昌黎县人民政府）不受影响照常替换。
_ORG_GENERIC_PREFIX_RE = re.compile(r"[县市区省乡镇旗](?:人民政府|人民法院)")
# r006：≤2 字功能字/助词前缀 + 裸法院/政府（「者向人民法院」）
_ORG_BARE_JUNK_RE = re.compile(
    r"[为对向经因为在将把被由据依按关与及本该此这那现查未已至从自拟请合鉴通调查收到的着过等和或之而则若如者其各每]{0,2}"
    r"(?:人民法院|人民政府)")
# r008：机构后缀集合（裸结构词判定用）与泛称银行词。
_ORG_SUFFIX_SET = frozenset(ORG_SUFFIXES)
_ORG_BANK_GENERIC_RE = re.compile(r"(?:开户|代收|收款|非税收入代收|指定)银行$")

# r469 审计 P2：r021 中心类后缀扩容（管理中心/信息中心/商贸中心…）引入
# prose 脏键——lazy 左滑把叙述成分卷进命中：「车辆归他的管理中心」「栋楼是
# 社区管理中心」「消息由信息中心」整段命中进映射表（句式被掩毁 + r015
# 子串召回扩散）。dictionary.py 注释声称 _ORG_KEY_BAD_RE 兜底，实际它只拦
# 子串召回的 chunk（engine._org_fragment_chunk），不拦命中本身。
# 判据用**中段虚词单字**：剥机构后缀、再剥内嵌「XX有限公司」段后，
# 残余 core 含句法虚词即拒绝。表内只收与真实机构名无冲突的虚词——
# 有/个（国有/个体）、未/之/向（未来/之光/向阳）等兼属内容字的已剔除，
# 2 字叙述动词（组织/登记/工作/行政等）也剔除（「组织部/登记处/
# 工作委员会/行政执法局」类真机构实测会被全量表误杀）。
_ORG_CORE_TAIL_JUNK = "的了是在该其已并与及或等被把从对于以则即将这那由"
_ORG_INNER_LTD_RE = re.compile(r"[一-龥]{2,12}有限公司")


def _org_key_hygiene_bad(name: str) -> bool:
    """r469：机构命中键卫生复核（详见 _ORG_CORE_TAIL_JUNK 注）。"""
    core = name
    _m = _ORG_SUFFIX_TAIL_RE.search(core)
    if _m and _m.start() > 0:
        core = core[:_m.start()]
    core = _ORG_INNER_LTD_RE.sub("", core)
    return bool(_ORG_CORE_TAIL_JUNK) and any(
        ch in _ORG_CORE_TAIL_JUNK for ch in core)


# r470 审计 P1：hygiene 纯拒绝引入 FN 回归——「与济宁市恒丰物流经营部」
# 「系被告潍坊市悠果服装专业合作社」类含连接词/角色词前缀的 ORG 命中
# 被整段拒绝（v1.0.230 无 hygiene 虽产脏键但至少脱敏；拒绝＝明文泄漏）。
# 与 r468 prefix-noise salvage 同构：枚举噪声词匹配终点，取能产出干净
# 尾段的最右切点（多字角色词优先于单字连接词，防「被告」被单字「被」
# 切出「告」悬尾）。尾段须以机构后缀结尾、剥后缀 core≥4 字——
# 「栋楼是社区管理中心」的「社区」类纯设施词头不过验，保持 r469 拒绝。
_ORG_HYGIENE_NOISE_MULTI_RE = re.compile(
    r"被执行人?|申请执行人?|被申请人?|申请人?|被上诉人|上诉人|申诉人"
    r"|第三人|被告|原告|民事判决确定的|已经于|称为在|称在|标注了进口商"
    r"|车辆归他的|栋楼是|消息由"
)
_ORG_HYGIENE_NOISE_SINGLE_RE = re.compile(
    r"[与由系和及或把被将为到从向于以则即这那在]"
)


def _hygiene_clean_tail(tail: str) -> bool:
    """salvage 尾段验证：有后缀、非裸后缀、core≥4 字、core 无虚词。"""
    if len(tail) < 4:
        return False
    _m = _ORG_SUFFIX_TAIL_RE.search(tail)
    if not _m or _m.start() == 0:
        return False
    core = tail[:_m.start()]
    core = _ORG_INNER_LTD_RE.sub("", core)
    if len(core) < 4:
        return False
    return not any(ch in _ORG_CORE_TAIL_JUNK for ch in core)


def _org_strip_hygiene_noise(name: str) -> Optional[str]:
    """r470：hygiene 拒绝前的 salvage，返回干净尾段或 None（详见上方注）。"""
    for m in _ORG_HYGIENE_NOISE_MULTI_RE.finditer(name):
        tail = name[m.end():]
        if _hygiene_clean_tail(tail):
            return tail
    for m in _ORG_HYGIENE_NOISE_SINGLE_RE.finditer(name):
        tail = name[m.end():]
        if _hygiene_clean_tail(tail):
            return tail
    return None


# r006：救济条款结构化前导剥离。RE_ORG 的左滑前缀（≤24 字）会把
# 「也可以在六个月内依法直接向昌黎县人民法院」整句吞成一个机构命中；
# 前导块是枚举式（r84 起），而句式前缀可以任意长（可自收到…/或者…/
# 你也可以在…），枚举必漏。这里对**法院/政府结尾**的命中改为结构化
# 剥离：找到前缀里最后一个救济标记词，整段砍到标记词之后——只留
# 具体机构名（昌黎县人民法院），句式骨架（也可以在六个月内依法直接向）
# 原样保留。仅收窄不扩大；非法院/政府结尾的命中不走此路。
_ORG_RELIEF_MARKERS = (
    "决定书之日起", "日内向", "月内依法直接向", "月内依法向",
    "日内依法直接向", "日内依法向", "依法直接向", "依法向", "直接向",
)


def _trim_relief_lead(name: str) -> str:
    if not (name.endswith("人民法院") or name.endswith("人民政府")):
        return name
    best = 0
    for mk in _ORG_RELIEF_MARKERS:
        p = name.rfind(mk)
        if p >= 0:
            end = p + len(mk)
            if end > best:
                best = end
    return name[best:] if best else name


def _post_org(name: str) -> Optional[str]:
    t = _trim_relief_lead(name)
    t = _split_org_address(_trim_leading_org(t))
    if t in _ORG_BARE_GENERIC:
        return None
    # r636（网络语料大样本）：计数短语误召——「上述18家公司」「前述16家
    # 公司」类（数字+量词+公司，无字号）不是机构名；RE_ORG lazy 左端还会
    # 吞「销售业务应收金额及回款」等长叙述前缀成脏键，产物原文保留、
    # 审计按键报残留。判定：整名以「数字+量词?+公司?」收尾（字号不可能
    # 是纯数字——「3M公司」中间有字母、「12345部队」尾非公司，均不误伤）。
    if re.search(r"\d+[家户名]?公司?$", t):
        return None
    if _ORG_GENERIC_PREFIX_RE.fullmatch(t):
        return None
    # r006：≤2 字垃圾前缀 + 裸法院/政府（「者向人民法院」——「或者向」
    # 被前导剥到只剩功能字）同样按裸泛称丢弃。
    m = _ORG_BARE_JUNK_RE.fullmatch(t)
    if m:
        return None
    # r008（r007 审计 P2）：裸结构词命中——lazy RE_ORG 从「股份有限公司」
    # 起跳时整个命中就是后缀本身（无字号部分），假名化会产出孤立
    # 「某某某某某某」。真实机构必有字号，整串==后缀的一律丢弃。
    if t in _ORG_SUFFIX_SET:
        return None
    # r008（r007 审计 P2）：泛称银行词——「开户银行」「（非税收入）代收
    # 银行」是业务字段不是银行名（r433 银行入后缀表后的新 FP 面），
    # 「持20位缴款码自行到非税收入代收银行」类整段吞入同样在此拦截。
    if _ORG_BANK_GENERIC_RE.search(t):
        return None
    return t or None


# r006：法规/公文固定搭配保护表——这些短语是法律条文的**通用表述**，
# 出现在任何案卷里都不指向具体对象，零隐私价值；被 ORG/地址通道整段
# 吃掉只会摧毁可读性（「县级以上地方人民政府农业主管部门」→
# 「由县某某某某某人民政府农业主管部门」，r005 审计 P2）。命中区间
# 在 match_rules 里对 ORG/ADDRESS 直接跳过。
_LEGAL_PROTECT_RE = re.compile(
    r"县级以上地方各级人民政府"
    r"|县级以上地方人民政府"
    r"|县级以上各级人民政府"
    r"|县级以上人民政府"
    r"|地方各级人民政府"
    r"|各级人民代表大会"
    r"|人民代表大会常务委员会"
    r"|人民代表大会"
    r"|中央人民政府"
    r"|党(?:组|委|支部|总支)(?:会议|成员|书记)?"
)


def _trim_addr_lead(name: str) -> str:
    """截掉地址前导的固定公文短语（送达地址为 / 住址为 / 位于 …）。仅收窄不扩大。"""
    m = _ADDR_LEAD_BLOCK_RE.match(name)
    return name[m.end():] if m else name


def _trim_addr_head(name: str) -> str:
    """地址命中常把前文动词/介词一并卷进来（如「可依法向烟台市蓬莱区」「处罚决定送达地址为山东省…」）。

    借鉴 Presidio 的上下文边界修正：以「第一个行政区划/道路门牌令牌」重定起点，
    丢弃其前的所有前导词（动词/介词/日期），只保留真实地址部分。

    关键约束：仅当被截掉的前缀里含有功能字（为/对/向/经/因…）时才截断——
    这能证明前缀是动词/介词「卷」进来的；真实长地名（如「新疆维吾尔自治区」
    的「新」）不含功能字，故不会被误伤。
    """
    m = _ADDR_TOKEN.search(name)
    if m and m.start() > 0:
        prefix = name[: m.start()]
        if any(ch in _FUNC_CHARS for ch in prefix):
            start = m.start()
            # r470 合并后修复：日期尾字被 _ADDR_TOKEN 的 [一-龥]{1,6}
            # 吞进令牌起点（「...22日烟台市」→ 令牌「日烟台市」），
            # 重定起点后留下「日烟台市农业农村」脏串。日期「日」前
            # 若紧邻数字（月日链），把起点右移到真正的区划字。
            while (start < len(name) and name[start] in "年月日"
                   and start > 0 and name[start - 1].isdigit()):
                start += 1
            return name[start:]
    return name


# 门牌「终端后缀」：真实地址若含门牌，通常终止于它；其后出现的
# 市/区等行政字多半是后续叙述（「1号张伟到市里开会」）被贪婪中段卷入。
_ADDR_TERMINAL_RE = re.compile(r"\d{0,4}(?:号|室|层|户|幢|栋|单元|楼)")
# 叙述特征：尾巴里出现动词（到/来/去/见/说/开/找/带/办/住/在）
_ADDR_TAIL_VERB_RE = re.compile(r"(?:到|来|去|见|说|开|找|带|办|住|在)")


def _trim_addr_tail(name: str) -> str:
    """贪婪中段可能把后续叙述卷进地址（「…1号张伟到市」）。

    若地址含门牌终端后缀且其后尾巴带有动词痕迹，截到最后一个终端后缀；
    无动词痕迹则保留（防误截「1号楼下超市」类真地址描述）。
    """
    last = None
    for m in _ADDR_TERMINAL_RE.finditer(name):
        last = m
    if last and last.end() < len(name) and _ADDR_TAIL_VERB_RE.search(name[last.end():]):
        return name[: last.end()]
    return name


# r007：地址越界截断——贪婪中段把后续机构前缀/连接词/第二地址卷进来
# （r007 实测：「…村西对烟台市蓬莱区」把「对+区划」吞进地址后与机构
# 命中相撞，两败俱伤；「…村南蓬莱市大辛店镇」把下一节地址也吞进来）。
# 叶子终端（村/庄+方位、号/栋/室等门牌尾）之后地址已完整；其后若跟
# 「连接词? + 新区划头」，截到该头之前。Python lookbehind 不允许变宽
# 分支，按前置叶子宽度拆两条（村/庄+方位宽 2、门牌尾宽 1）。
# r470 审计 P1：叶子类原含「区/社/庄」——「兰山区北沟镇」的「区北」被
# 误当「叶子+方位」（村北/庄南），「沟镇」被当越界新区划截断，
# 真地址右端整段丢失。与下方 _ADDR_OVERMATCH_LEAF2_RE 对齐：
# 只收真终端级（村/屯/寨/组/队），「区」是链中级、「庄」是城市名尾
# （石家庄市），均不可作切断锚点。
_ADDR_OVERMATCH_LEAF_RE = re.compile(
    r"(?<=[村屯寨组队][东西南北中侧])"
    r"[对在于是和与及或把被将为到从向于]?"
    r"[一-龥]{1,3}(?:省|市|区|县)"
)
# r008（r007 审计 P1）：叶子终端**直接**接新区划头（无方位字）——
# 「大柳行村烟台市蓬莱区」的地址贪心匹配吞过村级叶子、把后续机构名的
# 行政前缀一并卷进地址（产物「村」后真地址整段残留或机构名整段泄漏）。
# 村/组是最低行政级，其后紧跟省/市/区/县必是新实体起点。
# 注意叶子集合只收**真终端级**（村/屯/寨/组/队）——「区」是链中级
# （「蓬莱区大辛店镇」是合法连续地址，实测审计用例 c.docx）、「庄」
# 是城市名尾（「石家庄市」），均不可作切断锚点。
# r470 审计 P1：新区划头原含镇/乡/街道——「蓬莱区村里集镇解放路137号」
# 的「村里集镇」是真镇名（烟台市蓬莱区村里集镇实际存在），「村」是
# 镇名首字不是叶子，「里集镇」被当「村叶子+新区划头」截断，镇以下
# 地址整段残留。村后跟镇/乡/街道是合法连续地址（镇辖村）或镇名首字，
# 头表只收高级区划（省/市/区/县）——「大柳行村烟台市」类真越界仍截。
_ADDR_OVERMATCH_LEAF2_RE = re.compile(
    r"(?<=[村屯寨组队])"
    r"[一-龥]{1,3}(?:省|市|区|县)"
)
# r018 审计 F002：POI 叶子（店/厂/场/超市/公司）后接谓语动词链——
# 「…李四光商店经营外包装未写农药登记证号」被地址贪心中段整段吞入。
# 真地址不含谓语动词，遇到即截断（仅收窄，真实叶子保留）。
# r466 修复（John 审计）：lookbehind 原写「店厂场馆店超」——「店」重复、
# 「超」是「市」的笔误（超市的尾字是市不是超），实测「XX超市经营/销售」
# 完全不截断（None），地址贪心把谓语链整段吞入——正是本守卫要防的 FP 形态。
_ADDR_POI_PRED_RE = re.compile(
    r"(?<=[店厂场馆市])"
    r"(?:经营|销售|生产|从事|未写|未标注|登记|使用|销售|违法)"
)
_ADDR_OVERMATCH_DOOR_RE = re.compile(
    r"(?<=[号栋幢单元室楼层户院])"
    r"[对在于是和与及或把被将为到从向于]?"
    r"[一-龥]{1,3}(?:省|市|区|县)"
)
# r008：行政级/对比表述守卫（「省级」「市级」「市对区」「以上市」——
# 省/市/区前是功能字而非专名，是级别词不是地名）。
_ADDR_LEVEL_WORD_RE = re.compile(
    r"省[级]|市[级]|区[级]|县[级]"
    r"|[省市县区镇乡][对至与和及或][省市县区镇乡]"
    r"|[以上下面]级|[省市县区]级以上|[省市县区]级以下"
)
# r435（r008 遗留 P2）：地址命中尾部落到谓语动词上——贪心中段把
# 「农业农村局提供的编」卷进地址（号 后缀收尾），的截断后残留「提供」。
# 真实地址不含尾动词；只收文书高频双字谓语，单字动词不收（误伤面大）。
_ADDR_TAIL_PRED_RE = re.compile(r"(?:提供|公布|出具|出示|提交|印发|颁发|报送)$")
# r435：地址命中经全部后处理后以机关尾字收尾（「烟台市农业农村局」）——
# 本质是机构名而非地址，转 ORG 类型走机构假名（同跨度 ORG 候选合并），
# 避免机构名被当地址假名化。只收单字机关尾（局/厅/委/办/署）；
# 队/所/中心等兼作地址尾（生产队/招待所/xx中心），不收。
_ADDR_ORG_TAIL_RE = re.compile(r"(?:局|厅|委|办|署)$")
# r435（r009 审计 P1）：地址命中内部的机关名尾——用于 [机关][动词链]
# [真地址] 结构的切割（见 _post_addr 注释）。多字机关尾全收；「法院街」
# 类街名其后无区划令牌，切割条件不触发，安全。
_ADDR_ORG_PREFIX_TAIL_RE = re.compile(
    r"(?:管委会|办事处|派出所|检察院|法院|中心|集团|公司|银行|医院|学校|"
    r"大学|大队|中队|支队|局|厅|委|署)"
)
# r435：强地址令牌——道路/门牌/村级（机关切割的触发条件，见 _post_addr）。
# 故意不含 市/区（「全市/全区」是范围词不是地址）。
_ADDR_STRONG_TOKEN_RE = re.compile(
    r"[一-龥]{0,6}(?:路|道|街|巷|弄|号|栋|幢|单元|室|大厦|广场|园区|苑|庄|"
    r"桥|村|镇|乡|县|省|社区|屯|寨|组|队)"
)


def _addr_tail_of_prefix(prefix: str) -> str:
    """r007：机构命中被 _split_org_address 剥掉的前缀里取地址式尾部。

    前缀形态：「蓬莱市大辛店镇」（纯区划）、「张骏良等对烟台市蓬莱区」
    （人名+连接词+区划）、「当事人：XX市XX镇」（标签+区划）。取最后一个
    区划词向左扩展到连接词/标点/非 CJK 边界——保证地址前缀不再两头落空。
    """
    last = None
    for mm in re.finditer(r"(?:省|市|区|县|镇|乡|街道|村|社区|屯|寨|组|队|旗)", prefix):
        last = mm
    if last is None or last.end() != len(prefix):
        return ""
    start = 0
    for j in range(last.start() - 1, -1, -1):
        ch = prefix[j]
        if ch in "对向与和及或把被为至从自经因在将等是其，。、；：：（()）【】〔〕【】！？\t\x00" \
                or not ("一" <= ch <= "鿿"):
            start = j + 1
            break
    tail = prefix[start:]
    return tail if len(tail) >= 3 else ""


def _post_addr(name: str) -> Optional[str]:
    # r006：法院/政府结尾的「地址」命中先做救济前导剥离——救济句式
    # 「依法直接向昌黎县人民法院」会被地址通道左滑吞成
    # 「法直接向昌黎县人民法院」，剥离后与 ORG 命中同 span，仲裁时
    # ORG（0.64）胜出，句式骨架「依法直接向」原样保留。
    name = _trim_relief_lead(name)
    # 注意顺序：先剥 _ADDR_LEAD_BLOCK 的精确公文短语（「经营场所位于」等），
    # 再走 _trim_leading_org 的通用功能词——否则「经」字会先被 _LEAD_FUNCS
    # 吃掉（经∈功能字），导致「经营场所」块词表匹配不上。
    t = _trim_addr_lead(name)
    t = _trim_leading_org(t)
    # r435（r009 审计 P1）：地址命中吞入「机关名+动词链」前缀——
    # 「武汉市文化和旅游局执法人员依法对位于武汉市硚口区…」「农业农村局
    # 移送东营市…」整段卷进地址；_trim_addr_head 的功能字重定起点被机关
    # 名内部的区划令牌（武汉市）卡住（前缀含「对」但首个令牌落在机关名
    # 里）。机关名之后若仍出现区划头，必是 [机关][动词链][真地址] 结构，
    # 切到最后一个机关尾之后（仅收窄；真地址不含机关尾字）。
    _org_cut = None
    for _om in _ADDR_ORG_PREFIX_TAIL_RE.finditer(t):
        _rest = t[_om.end():]
        # 切割触发（任一）：
        #   ① 强地址令牌（路/号/村/镇级）——「…旅游局执法人员依法对位于
        #      武汉市硚口区解放大道628号」；
        #   ② 后继以引导词链开头（执法人员/核查/移送…）——「农业农村局
        #      执法人员核查烟台市」的「烟台市」是裸市名、无道路令牌。
        # 「市生态环境局公布的全市」类机关谓语两条都不满足，不切割。
        if (_ADDR_STRONG_TOKEN_RE.search(_rest)
                or _ORG_LEAD_BLOCK_RE.match(_rest)
                or _LEAD_FUNCS.match(_rest)):
            _org_cut = _om
    if _org_cut is not None:
        t = t[_org_cut.end():]
        t = _trim_addr_lead(t)
        t = _trim_leading_org(t)
    # 二次剥块：前一轮剥掉「当事人」等功能词后，可能暴露出「住在 / 住址」
    # 这类当初因不处在串首而没被剥掉的短语（如「当事人住在钟楼北路1号」）。
    t = _trim_addr_lead(t)
    t = _trim_addr_head(t)
    t = _trim_addr_tail(t)
    # r007：叶子终端之后的越界截断（详见 _ADDR_OVERMATCH_*_RE 注释）
    _cands_om = [m for m in (_ADDR_OVERMATCH_LEAF_RE.search(t),
                             _ADDR_OVERMATCH_LEAF2_RE.search(t),
                             _ADDR_OVERMATCH_DOOR_RE.search(t),
                             _ADDR_POI_PRED_RE.search(t)) if m]
    if _cands_om:
        _om = min(_cands_om, key=lambda mm: mm.start())
        t = t[:_om.start()]
    # r008（r007 审计 P2）：地址命中中部的「的」截断——「考核依据为市生态
    # 环境局公布的全市」类贪心匹配把动宾/偏正结构卷进地址；真实地址几乎
    # 不含「的」，在其前截断保留真实地址段。
    _de = t.find("的")
    if _de > 0:
        t = t[:_de]
    # r435（r008 遗留 P2）：的截断后残留的尾动词——「烟台市农业农村局提供」
    # 的贪心中段吃到「编号」的「号」（地址后缀收尾），的截断把尾部停在
    # 「提供」上；真实地址不含尾动词，截掉后由机构尾守卫转 ORG 接管。
    t = _ADDR_TAIL_PRED_RE.sub("", t)
    # r008（r007 审计 P2）：行政级词守卫——「省级或省级以上市」「市对区」
    # 是**级别/对比**表述而非地名（省/市/区前是「级/对/以上」等功能字），
    # 整段拒绝，避免「须提供省级…市」被当成五级地址假名化。
    if _ADDR_LEVEL_WORD_RE.search(t):
        return None
    # 「标签：地址」收尾（「登记地址：登州路67号」→「登州路67号」）
    t = _ADDR_LABEL_RE.sub("", t, count=1)
    # 前置介词收尾（「于北大街1号」→「北大街1号」）
    t = _ADDR_PREP_RE.sub("", t, count=1)
    # 地址尾部冗余行政级（"区市" -> "区"，"市区" -> "市"，"区县" -> "区"）
    if t.endswith("区市") or t.endswith("市区"):
        t = t[:-2] + t[-2:-1]
    elif t.endswith("区县"):
        t = t[:-2] + "区"
    # r022 审计 P2：尾部泛称收窄——「山东省农村信用社联合社」的分支A
    # 地址命中贪心吃到「农村」（「农」落中段、「村」作后缀），产出
    # 「某村」脏串且吞掉后续机构名头。真实地址不以泛称「农村」收尾
    # （具体村名是「农村」前的专名，如「大辛店镇康荀村」）；泛称尾巴
    # 截掉后由 ORG 路收治机构全称。同族「城乡/乡镇」泛称一并处理。
    if t.endswith(("农村", "城乡", "乡镇")):
        _short = t[:-2]
        if _short and any(c in _DIV_TAILS for c in _short):
            t = _short
    return t or None


def _apply_post(raw: str, m: "re.Match", proc, min_len: int):
    """对正则命中做前置清洗并重算区间；返回 (new_start, new_end, trimmed) 或 None。

    raw 可能含折叠哨兵 \\x00 与空白，清洗时一并跳过，并把清洗后的区间映射回原文坐标。
    """
    mapping = [ri for ri, ch in enumerate(raw) if ch not in _SEP_CHARS]
    clean = "".join(raw[ri] for ri in mapping)
    trimmed = proc(clean)
    if not trimmed or len(trimmed) < min_len:
        return None
    ci = clean.find(trimmed)
    if ci < 0:
        return None
    new_start = m.start() + mapping[ci]
    new_end = m.start() + mapping[ci + len(trimmed) - 1] + 1
    return new_start, new_end, trimmed


# r943：门面 re-export 清单（含下划线内部符号——测试直接引用，
# rules.py 转发 import * 依赖本 __all__ 全量导出）。
__all__ = [
    # 常量
    "_ORG_LEAD_BLOCK", "_ORG_LEAD_BLOCK_RE", "_ORG_SPLIT_ADDR",
    "_ADDR_TOKEN", "_ADDR_LEAD_BLOCK", "_ADDR_LEAD_BLOCK_RE",
    "_ADDR_LABEL_RE", "_ADDR_PREP_RE", "_FUNC_CHARS", "_ORG_COMMERCIAL",
    "_SEP_CHARS", "_LEAD_FUNCS", "_LEAD_DATE_RESIDUE_RE", "_LEAD_PUNCT_RE",
    "_CJK_HEAD_2_4_RE", "_ORG_STRIP_VERBS", "_LEAD_FUNCS_STRICT",
    "_STRICT_ORG_LEAD_RE", "_ORG_BARE_GENERIC", "_ORG_GENERIC_PREFIX_RE",
    "_ORG_BARE_JUNK_RE", "_ORG_SUFFIX_SET", "_ORG_BANK_GENERIC_RE",
    "_ORG_CORE_TAIL_JUNK", "_ORG_INNER_LTD_RE",
    "_ORG_HYGIENE_NOISE_MULTI_RE", "_ORG_HYGIENE_NOISE_SINGLE_RE",
    "_ORG_RELIEF_MARKERS", "_LEGAL_PROTECT_RE", "_ADDR_TERMINAL_RE",
    "_ADDR_TAIL_VERB_RE", "_ADDR_OVERMATCH_LEAF_RE",
    "_ADDR_OVERMATCH_LEAF2_RE", "_ADDR_POI_PRED_RE",
    "_ADDR_OVERMATCH_DOOR_RE", "_ADDR_LEVEL_WORD_RE", "_ADDR_TAIL_PRED_RE",
    "_ADDR_ORG_TAIL_RE", "_ADDR_ORG_PREFIX_TAIL_RE", "_ADDR_STRONG_TOKEN_RE",
    # 函数
    "_trim_leading_org", "_split_org_address", "_org_key_hygiene_bad",
    "_hygiene_clean_tail", "_org_strip_hygiene_noise", "_trim_relief_lead",
    "_post_org", "_trim_addr_lead", "_trim_addr_head", "_trim_addr_tail",
    "_addr_tail_of_prefix", "_post_addr", "_apply_post",
]
