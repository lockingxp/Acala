# -*- coding: utf-8 -*-
"""
差分/模糊探针：用一批「易误报 / 易漏报」的真实写法探测当前识别器的边界。
每个用例标注期望：gold（应命中）/ neg（不应命中）。运行期用 text.index 定位。

用途（借鉴差分测试 / Presidio 小标注集思路）：
  * 把「凭感觉调阈值」变成「可量化、可回归」的护栏；
  * 每次优化后跑一遍，确认没有把某类写法搞坏。
"""
from __future__ import annotations

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.config import RedactConfig
from redact.engine import RedactionEngine
from redact.mapping import MappingStore
from redact.textnorm import FoldedText
from redact.ner import get_ner


CASES = [
    # ---- 易误报（应为 neg）----
    {"text": "软件版本号2.3.1.4，请勿误报为IP。",
     "gold": [], "neg": ["2.3.1.4"]},
    {"text": "《中华人民共和国行政处罚法》第二十条之规定。",
     "gold": [], "neg": ["中华人民共和国"]},
    {"text": "该批肥料执行GB/T 15063-2020标准。",
     "gold": [], "neg": ["15063-2020"]},
    {"text": "中国共产党山东省委员会召开全体会议。",
     "gold": [("ORG", "中国共产党山东省委员会")], "neg": []},
    {"text": "订单号20261102001已发货，物流单号SF1234567890。",
     "gold": [], "neg": ["20261102001", "SF1234567890"]},
    {"text": "本案案由为生产不合格肥料，涉案金额约三万元。",
     "gold": [], "neg": ["三万元", "生产不合格肥料"]},
    {"text": "经度119.5纬度37.5的交点位于监测区。",
     "gold": [], "neg": ["119.5", "37.5"]},
    {"text": "根据鲁农肥罚〔2026〕12号文件要求整改。",
     "gold": [("CASE_NO", "鲁农肥罚〔2026〕12号")], "neg": []},
    {"text": "详见附件3第2.1节，表5-2所示数据。",
     "gold": [], "neg": ["2.1", "5-2"]},
    {"text": "农户反映2025年小麦亩产约1200斤。",
     "gold": [], "neg": ["2025年"]},
    # ---- 易漏报（应为 gold）----
    {"text": "当事人库尔班·买买提，男，维吾尔族。",
     "gold": [("PERSON", "库尔班·买买提")], "neg": []},
    {"text": "被询问人阿卜杜拉·热合曼到场接受调查。",
     "gold": [("PERSON", "阿卜杜拉·热合曼")], "neg": []},
    # 1.0.28 修复锁定：代词辖区守卫——"我辖区"为泛称谓语，ADDRESS 不得挤掉 PERSON
    {"text": "阿卜杜拉·热合曼系我辖区村民。",
     "gold": [("PERSON", "阿卜杜拉·热合曼")], "neg": ["我辖区"],
     "exact": [("PERSON", "阿卜杜拉·热合曼")]},
    # 1.0.28 修复锁定：含·姓名右延展遇介词"于"必须终止，不得吞字超长整段弃
    {"text": "经查，库尔班·买买提于日前到案。",
     "gold": [("PERSON", "库尔班·买买提")], "neg": [],
     "exact": [("PERSON", "库尔班·买买提")]},
    {"text": "银行卡号 6222 0212 3456 7890 128 已冻结。",
     "gold": [("BANK_CARD", "6222 0212 3456 7890 128")], "neg": []},
    {"text": "身份证 3706 0219 9003 0712 35 系张伟所有。",
     "gold": [("ID_CARD", "3706 0219 9003 0712 35"), ("PERSON", "张伟")], "neg": []},
    {"text": "开户行账号 37001665601050123450 已注销。",
     "gold": [("BANK_CARD", "37001665601050123450")], "neg": []},
    {"text": "联系电话 138 0013 8000，请于工作日回拨。",
     "gold": [("PHONE", "138 0013 8000")], "neg": []},
    {"text": "其出生日期为1990年3月7日，现住址山东省烟台市蓬莱区。",
     "gold": [("DATE", "1990年3月7日"), ("ADDRESS", "山东省烟台市蓬莱区")], "neg": []},
    {"text": "赔偿权利人王芳与义务人李娜达成和解。",
     "gold": [("PERSON", "王芳"), ("PERSON", "李娜")], "neg": [],
     "exact": [("PERSON", "王芳"), ("PERSON", "李娜")]},
    {"text": "烟台市蓬莱区农业农村局依法作出处罚决定。",
     "gold": [("ORG", "烟台市蓬莱区农业农村局")], "neg": []},
    {"text": "车牌鲁F·12345警执行公务。",
     "gold": [("PLATE", "鲁F·12345警")], "neg": []},
    # ---- 1.0.19 实测报告漏脱项（回归锁定）----
    {"text": "对受委托人迟旖帆进行询问并制作了《询问笔录》1份。",
     "gold": [("PERSON", "迟旖帆")], "neg": []},
    {"text": "迟旖帆陈述当事人于2025年6月10日购进涉案肥料产品。",
     "gold": [("PERSON", "迟旖帆")], "neg": []},
    {"text": "案件交办通知书（烟农肥料交〔2026〕2号）。",
     "gold": [("CASE_NO", "烟农肥料交〔2026〕2号")], "neg": [],
     "exact": [("CASE_NO", "烟农肥料交〔2026〕2号")]},
    {"text": "供的编号为YT2025076的《某某某农业农村局行政执法肥料产品抽样单》",
     "gold": [("DOC_NO", "YT2025076"), ("ORG", "某某某农业农村局")], "neg": [],
     "exact": [("DOC_NO", "YT2025076")]},
    {"text": "和编号为No.F-WT-2025-141的《检验报告》。",
     "gold": [("DOC_NO", "F-WT-2025-141")], "neg": [],
     "exact": [("DOC_NO", "F-WT-2025-141")]},
    {"text": "本机关依法向当事人送达了烟蓬农（肥料）罚告〔2026〕5号《行政处罚事先告知书》",
     "gold": [("CASE_NO", "烟蓬农（肥料）罚告〔2026〕5号")], "neg": [],
     "exact": [("CASE_NO", "烟蓬农（肥料）罚告〔2026〕5号")]},
    {"text": "抽样单编号：YT2025076 与单号：F-WT-2025-141 已归档。",
     "gold": [("DOC_NO", "YT2025076"), ("DOC_NO", "F-WT-2025-141")], "neg": []},
    # 无引导词的文书编号：紧跟文书标题时也要识别（实测第二处出现无「编号为」）
    {"text": "每瓶300克。YT2025076的《某某某农业农村局行政执法肥料产品抽样单》记录进货数量。",
     "gold": [("DOC_NO", "YT2025076"), ("ORG", "某某某农业农村局")], "neg": [],
     "exact": [("DOC_NO", "YT2025076")]},
    # 反例：形态相似但不是文书编号，不得误报
    {"text": "物料编码XY2025999仅用于内部库存，非文书编号。",
     "gold": [], "neg": ["XY2025999"]},
    {"text": "物流单号SF1234567890与订单号20261102001已发货。",
     "gold": [], "neg": ["SF1234567890", "20261102001"]},
    {"text": "护照号E12345678由出入境管理局签发。",
     "gold": [("PASSPORT", "E12345678")], "neg": []},
    {"text": "微信号 zhang_wei_88 与邮箱 zhangwei@example.com 同人。",
     "gold": [("SOCIAL", "zhang_wei_88"), ("EMAIL", "zhangwei@example.com")], "neg": [],
     "exact": [("SOCIAL", "zhang_wei_88")]},
    {"text": "统一社会信用代码 9137 0614 MA7D HLNE 2J 已登记。",
     "gold": [("USCC", "9137 0614 MA7D HLNE 2J")], "neg": []},
    {"text": "山东省烟台市蓬莱区钟楼北路12号3号楼501室。",
     "gold": [("ADDRESS", "山东省烟台市蓬莱区钟楼北路12号3号楼501室")], "neg": []},
    # 人名尾字白名单扩充（刘鸿烈 漏识修复）：联系人上下文 + 传统名雅字
    {"text": "联系人：刘鸿烈，电话13800138000。",
     "gold": [("PERSON", "刘鸿烈"), ("PHONE", "13800138000")], "neg": [],
     "exact": [("PERSON", "刘鸿烈")]},
    {"text": "本次培训地点设在许昌市，由王鸿负责签到。",
     "gold": [("PERSON", "王鸿")], "neg": ["许昌"],
     "exact": [("PERSON", "王鸿")]},
    {"text": "剧烈运动有害健康，请谨慎锻炼身体。",
     "gold": [], "neg": ["剧烈"]},
    # 社交通信账号（微信号/QQ/支付宝）：平台词+分隔符+账号形态 三重守卫
    {"text": "微信号：wang_shu88，QQ：123456789。",
     "gold": [("SOCIAL", "wang_shu88"), ("SOCIAL", "123456789")], "neg": [],
     "exact": [("SOCIAL", "wang_shu88"), ("SOCIAL", "123456789")]},
    {"text": "支付宝账号 zfb_user_2026 已实名，微信支付功能正常。",
     "gold": [("SOCIAL", "zfb_user_2026")], "neg": ["微信支付功能"]},
    {"text": "当事人常用微信联系，未留QQ号，支付宝绑定银行卡。",
     "gold": [], "neg": ["微信联系", "QQ号"]},
    {"text": "（2026）鲁06执字第1234号案已执行完毕。",
     "gold": [("CASE_NO", "（2026）鲁06执字第1234号")], "neg": []},
    # 1.0.29 道路门牌分支（RE_ADDRESS 分支B）：孤立「路+门牌」不再漏检、不被 PERSON 切走
    {"text": "住址钟楼北路1号。",
     "gold": [("ADDRESS", "钟楼北路1号")], "neg": [],
     "exact": [("ADDRESS", "钟楼北路1号")]},
    {"text": "登记地址：登州路67号，联系电话13800138000。",
     "gold": [("ADDRESS", "登州路67号"), ("PHONE", "13800138000")], "neg": [],
     "exact": [("ADDRESS", "登州路67号"), ("PHONE", "13800138000")]},
    {"text": "当事人住在钟楼北路1号3号楼501室。",
     "gold": [("ADDRESS", "钟楼北路1号3号楼501室")], "neg": [],
     "exact": [("ADDRESS", "钟楼北路1号3号楼501室")]},
    # 反例：叙述性「路」字无门牌号，不得误报为地址
    {"text": "前方道路受阻，请绕行。",
     "gold": [], "neg": ["道路", "受阻"]},
    {"text": "该批肥料经建设路运往仓库。",
     "gold": [], "neg": ["建设路"]},
    # 1.0.1 方位短语守卫：处所/量纲字+方位字组合是趋向短语，不得切人名
    {"text": "走在幸福路上，心情很好。",
     "gold": [], "neg": ["路上", "幸福"]},
    {"text": "沿建设路前行一百米后右转。",
     "gold": [], "neg": ["路前行", "米后右"]},
    # 1.0.4 傅姓缺漏修复：SURNAMES 有「付」无「傅」致傅姓人名漏识，
    # 且「傅文华」被从次字起跳截断为「文华」（under-mask 半脱敏，姓氏外露）
    {"text": "傅国庆到案接受询问。",
     "gold": [("PERSON", "傅国庆")], "neg": [],
     "exact": [("PERSON", "傅国庆")]},
    {"text": "询问傅文华关于肥料经营情况。",
     "gold": [("PERSON", "傅文华")], "neg": [],
     "exact": [("PERSON", "傅文华")]},
    # 反例：「师傅」词界守卫——不得从「傅」起跳把「张师傅」切出人名
    {"text": "王师傅到场对车辆进行了检测。",
     "gold": [], "neg": ["师傅", "王师傅"]},
    # 第46轮「姓+名尾」高频常用词 FP 家族（联网搜索难负例范式 + 系统排查所得，
    # 修复前「白天开庭」「马上整改」「约周五碰头」「安排周全」「去江南」
    # 「白银市」「工厂位于上海」「仓库处于城北」等全部误报 PERSON）：
    {"text": "执法人员白天勘查了现场。",
     "gold": [], "neg": ["白天"]},
    {"text": "责令当事人马上整改到位。",
     "gold": [], "neg": ["马上"]},
    {"text": "约周五碰头研究案情。",
     "gold": [], "neg": ["周五", "周五碰"]},
    {"text": "本周六上午抽样送检。",
     "gold": [], "neg": ["周六", "周六上"]},
    {"text": "处置方案考虑周全。",
     "gold": [], "neg": ["周全"]},
    {"text": "该厂地处江南水乡。",
     "gold": [], "neg": ["江南"]},
    {"text": "白银市通报了一批典型案例。",
     "gold": [], "neg": ["白银"]},
    {"text": "秸秆直接堆放在田里。",
     "gold": [], "neg": ["田里"]},
    {"text": "仓库位于城北结合部。",
     "gold": [], "neg": ["于城", "于城北"]},
    {"text": "库房处于闲置状态。",
     "gold": [], "neg": ["于闲"]},
    # 同批放行的歧义词（真名方向锁定：高峰/高明 是常见真实人名，不得误杀）
    {"text": "嫌疑人高峰到案接受询问。",
     "gold": [("PERSON", "高峰")], "neg": []},
    {"text": "办案人员高明负责此案。",
     "gold": [("PERSON", "高明")], "neg": []},
    # r47 锁定：「由于」不得加入 COMMON_WORDS 左守卫——"由于伟"里于伟是真名，
    # "位于/处于" 是处所动词必接地点才挡，"由于/对于/至于" 可接人名不挡。
    {"text": "该案由于伟同志负责办理。",
     "gold": [("PERSON", "于伟")], "neg": []},
    # r51：jieba 词典扫掠收割的「姓+名尾」高频 FP（neg 抽样锁定 12 词）
    {"text": "案值五千元左右，尚未最终核定。",
     "gold": [], "neg": ["左右"]},
    {"text": "今年的夏天特别炎热，肥料易结块。",
     "gold": [], "neg": ["夏天"]},
    {"text": "该批肥料符合欧洲进口标准。",
     "gold": [], "neg": ["欧洲"]},
    {"text": "当事人情绪高兴，配合调查。",
     "gold": [], "neg": ["高兴"]},
    {"text": "样品送检，途经黄河大桥，全程冷链。",
     "gold": [], "neg": ["黄河"]},
    {"text": "涉案产品折价黄金十六克抵扣。",
     "gold": [], "neg": ["黄金"]},
    {"text": "现场照片经卫星定位固定。",
     "gold": [], "neg": ["卫星"]},
    {"text": "陆军派员协助现场勘查。",
     "gold": [], "neg": ["陆军"]},
    {"text": "涉案企业有韩国进口渠道。",
     "gold": [], "neg": ["韩国"]},
    {"text": "经营户性格单纯，容易轻信他人。",
     "gold": [], "neg": ["单纯"]},
    {"text": "卷宗保存在库房里，环境安静。",
     "gold": [], "neg": ["安静"]},
    {"text": "库房明亮，肥料堆放整齐。",
     "gold": [], "neg": ["明亮"]},
    # r51 补漏：3 字 FP 源头（高原土/白云天）挡 2 字词后的场景锁定
    {"text": "黄土高原土壤改良项目验收通过。",
     "gold": [], "neg": ["高原", "高原土", "黄土"]},
    {"text": "蓝天白云天气良好，适合田间作业。",
     "gold": [], "neg": ["白云", "白云天", "蓝天"]},
    # r51 放行人名 TP 锁定（词与人名双义，under-mask 优先）
    {"text": "当事人白雪，女，汉族。",
     "gold": [("PERSON", "白雪")], "neg": []},
    {"text": "证人武松陈述了案发经过。",
     "gold": [("PERSON", "武松")], "neg": []},
    {"text": "嫌疑人安娜到案接受询问。",
     "gold": [("PERSON", "安娜")], "neg": []},
    # r52：jieba 第二批收割 232 词的 neg 抽样锁定（按语义类覆盖）
    # 地名/区划
    {"text": "货物途经宁波港中转，目的地黄山景区。",
     "gold": [], "neg": ["宁波", "黄山"]},
    {"text": "养殖场位于龙泉村北侧，靠近石林景区。",
     "gold": [], "neg": ["龙泉", "石林"]},
    {"text": "黄海海域伏季休渔，苏北苏南同步巡查。",
     "gold": [], "neg": ["黄海", "苏北", "苏南"]},
    {"text": "金华商户反映，安康与吉安两地货源紧张。",
     "gold": [], "neg": ["金华", "安康", "吉安"]},
    {"text": "案件涉及欧美贸易与沙特进口化肥。",
     "gold": [], "neg": ["欧美", "沙特"]},
    {"text": "卫国、齐国、吴国等诸侯国史书均有记载。",
     "gold": [], "neg": ["卫国", "齐国", "吴国", "史书"]},
    {"text": "高丽与马里两国均进口该批化肥。",
     "gold": [], "neg": ["高丽", "马里"]},
    # 机构/企业
    {"text": "货款经农行转账，苏宁平台同步销售。",
     "gold": [], "neg": ["农行", "苏宁"]},
    {"text": "芯片由高通供应，终端由康佳组装。",
     "gold": [], "neg": ["高通", "康佳"]},
    # 植物/动物/自然
    {"text": "现场周围乔木与杨柳环绕，毛竹林密集。",
     "gold": [], "neg": ["乔木", "杨柳", "毛竹"]},
    {"text": "桂花与兰花盆栽摆放在门口，白鹤从上空飞过。",
     "gold": [], "neg": ["桂花", "兰花", "白鹤"]},
    {"text": "塔里木胡杨林与白玉兰保护区相邻。",
     "gold": [], "neg": ["胡杨林", "白玉兰"]},
    {"text": "麦田旁白杨成行，柳枝随风摆动。",
     "gold": [], "neg": ["麦田", "白杨", "柳枝"]},
    # 器物/物质/颜色
    {"text": "涉案白玉摆件与蓝宝石戒指一并暂扣。",
     "gold": [], "neg": ["白玉", "蓝宝石"]},
    {"text": "检测蓝光与白光两种光源，白石取样未见异常。",
     "gold": [], "neg": ["蓝光", "白光", "白石"]},
    {"text": "蓝田产的玉石白花花一片，白净透亮。",
     "gold": [], "neg": ["蓝田", "白花花", "白净"]},
    # 抽象词/形容词/军事
    {"text": "处罚决定表述简明严谨，程序严正合法。",
     "gold": [], "neg": ["简明", "严正"]},
    {"text": "案情记载古朴真实，手法高超隐蔽。",
     "gold": [], "neg": ["古朴", "高超"]},
    {"text": "文书文雅方正，查清事实成文上报。",
     "gold": [], "neg": ["文雅", "方正", "查清", "成文"]},
    {"text": "苏军与卫兵在关东一带巡逻，金兵史料记载详实。",
     "gold": [], "neg": ["苏军", "卫兵", "关东", "金兵"]},
    {"text": "八路军常胜军参加常德会战，全真教史料存疑。",
     "gold": [], "neg": ["常胜军", "全真"]},
    # 时令/文史/位置
    {"text": "金秋时节，夏秋换季，梅雨连绵，盛夏已过。",
     "gold": [], "neg": ["金秋", "夏秋", "梅雨", "盛夏"]},
    {"text": "唐诗与成语对照阅读，古文古诗周礼成书年代清晰。",
     "gold": [], "neg": ["唐诗", "成语", "古文", "古诗", "周礼", "成书"]},
    {"text": "宫里与边上两处点位取样，关上及陆上同步排查。",
     "gold": [], "neg": ["宫里", "边上", "关上", "陆上"]},
    # 3 字非人物词
    {"text": "货物从马德里起运，关东军另有其常胜军番号存疑。",
     "gold": [], "neg": ["马德里", "关东军", "常胜军"]},
    {"text": "傅里叶变换分析光谱，贺兰山一带取样完毕。",
     "gold": [], "neg": ["傅里叶", "贺兰山"]},
    {"text": "明永乐年间焦山河村已有人居住。",
     "gold": [], "neg": ["明永乐", "焦山河"]},
    # r52 放行人名 TP 锁定（挡这些词会误伤真名）
    {"text": "陈毅元帅的批示被反复引用。",
     "gold": [("PERSON", "陈毅")], "neg": []},
    {"text": "贺龙元帅早年事迹载入史料。",
     "gold": [("PERSON", "贺龙")], "neg": []},
    {"text": "黄兴的革命事迹陈列于纪念馆。",
     "gold": [("PERSON", "黄兴")], "neg": []},
    {"text": "乔石同志曾出席相关座谈。",
     "gold": [("PERSON", "乔石")], "neg": []},
    {"text": "证人张宁讲述了事发经过。",
     "gold": [("PERSON", "张宁")], "neg": []},
    {"text": "经营户胡佳、乔红到案说明情况。",
     "gold": [("PERSON", "胡佳"), ("PERSON", "乔红")], "neg": []},
    {"text": "嫌疑人王平、王明拒不交代。",
     "gold": [("PERSON", "王平"), ("PERSON", "王明")], "neg": []},
    # r53：新姓（丘鹿慕杭权凤贝双）配套挡词 neg 锁定
    {"text": "杭白菊是常用中药材，杭州余杭区大量种植。",
     "gold": [], "neg": ["杭白菊", "杭白", "杭州"]},
    {"text": "双方代表双管齐下推进整改，双重检查确认无误。",
     "gold": [], "neg": ["双方", "双管", "齐下", "双重"]},
    {"text": "权力清单已公示，权利义务对等，权责划分明确。",
     "gold": [], "neg": ["权力", "权利", "权责"]},
    {"text": "贝尔实验室提供检测，贝类养殖与贝壳粉加工一并核查。",
     "gold": [], "neg": ["贝尔实", "贝尔", "贝类", "贝壳"]},
    {"text": "丘吉尔发表演说，丘陵地形适合耕作。",
     "gold": [], "neg": ["丘吉尔", "丘吉", "丘陵"]},
    {"text": "当事人慕名前来参观，凤凰古城游客众多。",
     "gold": [], "neg": ["慕名", "凤凰"]},
    {"text": "车道建成通车，风景优美地段设置警示牌。",
     "gold": [], "neg": ["车道", "成通", "风景"]},
    {"text": "权贵阶层问题整治，凤山揭牌成立。",
     "gold": [], "neg": ["权贵", "凤山"]},
    {"text": "贝宁共和国建交，双湖县迁址，双星集团中标。",
     "gold": [], "neg": ["贝宁", "双湖", "双星"]},
    {"text": "双休日双向八车道通车，双职工家庭情况摸底。",
     "gold": [], "neg": ["双休", "双向", "双职"]},
    # r53：新姓真名 TP 锁定（加姓前漏检/截断，加姓后整名收治）
    {"text": "嫌疑人丘成桐到案接受询问。",
     "gold": [("PERSON", "丘成桐")], "neg": []},
    {"text": "证人鹿晗出席发布会。",
     "gold": [("PERSON", "鹿晗")], "neg": []},
    {"text": "鹿钟麟旧居对外开放参观。",
     "gold": [("PERSON", "鹿钟麟")], "neg": []},
    {"text": "权志龙演唱会审批通过。",
     "gold": [("PERSON", "权志龙")], "neg": []},
    {"text": "嫌疑人凤天南、贝海石到案接受询问。",
     "gold": [("PERSON", "凤天南"), ("PERSON", "贝海石")], "neg": []},
    # r53：复姓名 TP 锁定（公孙修复 + 4 字右边界修复）
    {"text": "嫌疑人公孙胜到案接受询问。",
     "gold": [("PERSON", "公孙胜")], "neg": []},
    {"text": "当事人诸葛亮到案接受询问。",
     "gold": [("PERSON", "诸葛亮")], "neg": ["到"]},
    {"text": "当事人司马懿到案接受询问。",
     "gold": [("PERSON", "司马懿")], "neg": []},
    {"text": "当事人司马相如到案接受询问。",
     "gold": [("PERSON", "司马相如")], "neg": []},
    {"text": "嫌疑人慕容复到案接受询问。",
     "gold": [("PERSON", "慕容复")], "neg": []},
    {"text": "欧阳锋到案接受询问。",
     "gold": [("PERSON", "欧阳锋")], "neg": []},
]


def _clean_overlap(p1, p2, g1, g2):
    return p1 < g2 and p2 > g1


def run(ner_mode="dict"):
    cfg = RedactConfig()
    cfg.use_ner = ner_mode
    ner = get_ner(ner_mode) if ner_mode != "off" else None
    eng = RedactionEngine(cfg, ner=ner)

    total_tp = total_fp = total_fn = 0
    problems = []
    for idx, case in enumerate(CASES):
        text = case["text"]
        ft = FoldedText(text)
        spans = eng.find(ft, MappingStore())
        preds = []
        for s in spans:
            rs, re_ = ft.to_raw_span(s.f_start, s.f_end)
            preds.append((s.type, rs, re_, text[rs:re_]))
        # 去重
        seen = set()
        uniq = []
        for p in preds:
            k = (p[0], p[1], p[2])
            if k not in seen:
                seen.add(k)
                uniq.append(p)
        preds = uniq

        golds = []
        for gt, gsub in case["gold"]:
            gs = text.index(gsub)
            golds.append((gt, gs, gs + len(gsub)))

        gold_hit = [False] * len(golds)
        fp_hit = []
        for p in preds:
            matched_g = -1
            for gi, g in enumerate(golds):
                if g[0] == p[0] and _clean_overlap(p[1], p[2], g[1], g[2]):
                    matched_g = gi
                    break
            if matched_g >= 0:
                gold_hit[matched_g] = True
            else:
                fp_hit.append((p[0], p[3]))
        for gi, g in enumerate(golds):
            if not gold_hit[gi]:
                problems.append((idx, "FN", case["text"], g[0], text[g[1]:g[2]]))
                total_fn += 1
        for t, x in fp_hit:
            problems.append((idx, "FP", case["text"], t, x))
            total_fp += 1

        # neg 违例
        for neg in case.get("neg", []):
            ns = text.index(neg)
            ne = ns + len(neg)
            for p in preds:
                if _clean_overlap(p[1], p[2], ns, ne):
                    problems.append((idx, "NEG-VIOLATION", case["text"], p[0], neg))
                    total_fp += 1
                    break

        # exact 断言：必须存在一个「完全等于」的命中（防前缀被截断/过度吞入）
        for et, esub in case.get("exact", []):
            if not any(p[0] == et and p[3] == esub for p in preds):
                actual = [p[3] for p in preds if p[0] == et]
                problems.append((idx, "EXACT-MISS", case["text"], et, repr(actual)))
                total_fp += 1

        total_tp += sum(1 for h in gold_hit if h)

    print(f"\n===== 模糊探针（ner={ner_mode}）=====")
    print(f"TP={total_tp}  FP={total_fp}  FN={total_fn}")
    if problems:
        print(f"\n--- 问题（{len(problems)}）---")
        for idx, kind, text, t, x in problems:
            print(f"  [{kind}] case#{idx} [{t}] {x!r}")
            print(f"       文本: {text}")
    else:
        print("全部通过 ✓")
    return total_fp == 0 and total_fn == 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "dict"
    ok = run(mode)
    raise SystemExit(0 if ok else 1)
