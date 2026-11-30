#!/usr/bin/env python3
"""假名生成器审计（r51）：全实体类型 × 真实形态原文。

审计维度：
 1. 等长 —— len(fake) == len(plain)（docx/.doc 版式与 OLE 结构的硬要求）
 2. 不漏原文 —— fake != plain
 3. 唯一性 —— 序列依赖类型：同批不同原文各自假名互不重复
    （ORG/ADDRESS 的「某」掩码与 seq 无关——同长度同后缀共享同一展示假名，
    这是某-掩码的固有权衡：零泄露牺牲可区分性，映射表仍按原文一一记录，
    判为设计行为而非缺陷；故不参与唯一性断言。）
 4. 结构保真 —— 各类型保持「像该类型」的形态（见各子项）
 5. _address fallback —— 门牌型地址保留门牌尾字、不伪造「镇村」；
    混排层级地址 tail 按原文位置序（「街道…村」→「街道村」非「村街」）

运行：python tests/fake_audit.py   （exit 1 = 有 FAIL）
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redact.engine import PseudonymGenerator, _ID_WEIGHTS, _ID_CHECK, _USCC_CHARSET, _USCC_WEIGHTS
from redact.dictionary import ORG_SUFFIXES, ADMIN_LEVELS

SAMPLES = {
    "PERSON": [
        "刘鸿烈", "宋先鹏", "张骏良", "迟荣海", "迟旖帆",
        "库尔班·买买提", "欧阳建国", "司马文华", "王先生", "傅国庆",
    ],
    "OFFICER_NAME": ["张骏良", "宋先鹏"],
    "ID_CARD": ["370686198503127815", "11010119900307771X"],
    "OFFICER_ID": ["15060519088", "15060519082"],
    "PHONE": ["13805351234", "0535-5612345", "18612345678"],
    "USCC": ["91370600MA3C4X9X7X", "91110108MA00ABCD23"],
    "BANK_CARD": ["6222021602001234567", "6217001234567890123"],
    "CASE_NO": ["烟蓬农（农药）罚〔2025〕5号", "鲁农（肥料）罚改字〔2024〕12号"],
    "DOC_NO": ["蓬农许决字〔2025〕第3号"],
    "SOCIAL": ["wx_zhang_123", "QQ123456789"],
    "PLATE": ["鲁F12345", "京A·8F8F8"],
    "EMAIL": ["zhang.san@163.com", "li_si_2024@example.org"],
    "ADDRESS": [
        "山东省烟台市蓬莱区大辛店镇辛店一村西",
        "山东省曲阜市书院街道秧田村",
        "烟台市蓬莱区市场监督管理局西侧50米",
    ],
    "ORG": [
        "烟台市蓬莱区市场监督管理局",
        "山东省曲阜市尔福农药厂",
        "山东省财政厅",
        "蓬莱市农乐化肥经营中心",
    ],
    "DATE": ["2025年5月12日", "2024-11-03"],
    "AMOUNT": ["¥12,345.67", "50000元"],
}

# 唯一性断言的序列依赖类型（ORG/ADDRESS 某-掩码除外）
SEQ_DEPENDENT = {"PERSON", "OFFICER_NAME", "ID_CARD", "OFFICER_ID", "PHONE", "USCC",
                 "BANK_CARD", "CASE_NO", "DOC_NO", "SOCIAL", "PLATE", "EMAIL"}

# 真实形态人名批次（唯一性用）
SURNAMES = "王李张刘陈杨赵黄周吴徐孙马朱胡郭何林罗郑梁谢宋唐许韩冯邓曹彭"
GIVEN2 = ["伟", "芳", "娜", "敏", "静", "磊", "洋", "勇", "艳", "杰",
          "涛", "明", "超", "兰", "霞", "平", "刚", "桂英", "建国", "国庆"]


def _realistic_persons(n: int):
    out = []
    for i in range(n):
        s = SURNAMES[i % len(SURNAMES)]
        out.append(s + GIVEN2[i % len(GIVEN2)] + ("辉" if i % 3 == 0 else "斌")
                   if i % 2 == 0 else s + GIVEN2[i % len(GIVEN2)])
    return out


def _id_check_valid(fake: str) -> bool:
    if len(fake) != 18 or not fake[:17].isdigit():
        return False
    total = sum(int(fake[i]) * _ID_WEIGHTS[i] for i in range(17))
    return fake[17] == _ID_CHECK[total % 11]


def _uscc_check_valid(fake: str) -> bool:
    if len(fake) != 18 or fake[0] != "9":
        return False
    total = sum(_USCC_CHARSET.find(fake[i]) * _USCC_WEIGHTS[i] for i in range(17))
    return fake[17] == _USCC_CHARSET[(31 - total % 31) % 31]


def main() -> int:
    fails = []
    gen = PseudonymGenerator()

    # ---- 维度 1+2：等长 & 不漏原文 ----
    for etype, plains in SAMPLES.items():
        for plain in plains:
            for seq in (1, 7, 42, 2025):
                fake = gen.generate(etype, plain, seq)
                if len(fake) != len(plain):
                    fails.append(f"[等长] {etype} {plain!r} seq={seq} -> {fake!r} "
                                 f"len {len(fake)} != {len(plain)}")
                if fake == plain:
                    fails.append(f"[漏原文] {etype} {plain!r} seq={seq} -> 原样返回")

    # ---- 维度 3：唯一性（序列依赖类型 + 真实形态人名批次）----
    persons = _realistic_persons(84) + ["欧阳锋", "司马相如", "上官婉儿", "诸葛孔明"]
    fakes = [gen.generate("PERSON", p, i + 1) for i, p in enumerate(persons)]
    if len(set(fakes)) != len(fakes):
        fails.append(f"[唯一性] PERSON 真实批次 {len(fakes)} 个假名重复 "
                     f"({len(set(fakes))} unique)")
    # 各类型多原文批次的等长+不重复（序列依赖类）
    for etype in ("CASE_NO", "ID_CARD", "USCC", "PHONE", "EMAIL"):
        plains = SAMPLES[etype] * 4  # 同原文不同 seq 也会因 _used 去重而换值
        vals = [gen.generate(etype, p, i + 1) for i, p in enumerate(plains)]
        if len(set(vals)) != len(vals):
            fails.append(f"[唯一性] {etype} 批次 {len(vals)} 个假名重复 "
                         f"({len(set(vals))} unique)")

    # ---- 维度 4：结构保真（独立 generator，避免前序维度 _used 耗尽后的兜底伪影）----
    gen4 = PseudonymGenerator()
    for plain in SAMPLES["PERSON"]:
        fake = gen4.generate("PERSON", plain, 3)
        if "·" in plain and "·" not in fake:
            fails.append(f"[结构] PERSON 点姓名 {plain!r} -> {fake!r} 丢 ·")
        for ch in fake:
            if not ("一" <= ch <= "龥" or ch == "·"):
                fails.append(f"[结构] PERSON {plain!r} -> {fake!r} 含非 CJK 字 {ch!r}")
    for plain in SAMPLES["OFFICER_ID"]:
        fake = gen4.generate("OFFICER_ID", plain, 5)
        if fake[-2:] == plain[-2:]:
            fails.append(f"[结构] OFFICER_ID {plain!r} -> {fake!r} 尾 2 位撞原文")
    for plain in SAMPLES["PHONE"]:
        fake = gen4.generate("PHONE", plain, 2)
        if len(plain) == 11 and plain.startswith("1") and (len(fake) != 11 or fake[0] != "1"):
            fails.append(f"[结构] PHONE 手机号 {plain!r} -> {fake!r} 非 1 开头/非 11 位")
    for plain in SAMPLES["ID_CARD"]:
        if len(plain) == 18:
            fake = gen4.generate("ID_CARD", plain, 4)
            if not _id_check_valid(fake):
                fails.append(f"[结构] ID_CARD {plain!r} -> {fake!r} 校验位非法")
    for plain in SAMPLES["USCC"]:
        if len(plain) == 18:
            fake = gen4.generate("USCC", plain, 4)
            if not _uscc_check_valid(fake):
                fails.append(f"[结构] USCC {plain!r} -> {fake!r} 校验位非法")
    for plain in SAMPLES["CASE_NO"] + SAMPLES["DOC_NO"]:
        etype = "CASE_NO" if plain in SAMPLES["CASE_NO"] else "DOC_NO"
        fake = gen4.generate(etype, plain, 6)
        for y in ("2025", "2024"):
            if y in plain and y not in fake:
                fails.append(f"[结构] {etype} {plain!r} -> {fake!r} 丢年份 {y}")
        for ch in "（）〔〕":
            if ch in plain and ch not in fake:
                fails.append(f"[结构] {etype} {plain!r} -> {fake!r} 丢括号 {ch}")
    for plain in SAMPLES["EMAIL"]:
        fake = gen4.generate("EMAIL", plain, 8)
        if "@" not in fake or fake.count(".") != plain.count("."):
            fails.append(f"[结构] EMAIL {plain!r} -> {fake!r} @/. 结构破坏")
    for plain in SAMPLES["ORG"]:
        fake = gen4.generate("ORG", plain, 9)
        suffix = next((s for s in sorted(ORG_SUFFIXES, key=len, reverse=True)
                       if plain.endswith(s)), "")
        if suffix and not fake.endswith(suffix):
            fails.append(f"[结构] ORG {plain!r} -> {fake!r} 丢后缀 {suffix!r}")

    # ---- 维度 5：_address/_org 结构保真（r62/r390） ----
    # 地址/机构假名保留原文所有结构词（行政区划层级/门牌字/机构后缀），
    # r390：省、市两级内容字用虚构地名等长替换（汉东省/江城市），其后内容字
    # 逐字『某』化，长度严格对齐，版式不跳。
    addr_cases = [
        # (原文, 期望输出, 说明)
        ("山东省烟台市蓬莱区大辛店镇辛店一村西",
         "汉东省江城市某某区某某某镇某某某村某",
         "r390：省市两级虚构地名，其后一律某"),
        ("山东省曲阜市书院街道秧田村",
         "汉东省京州市某院街道某某村",
         "r390：曲阜→虚构市；「街道」结构词保留"),
        ("幸福花园3栋2单元101室",
         "某某某某某栋某单元某某某室",
         "r62：门牌字栋/单元/室保留"),
        ("5号", "某号", "r62：门牌号保留"),
        ("晨光路18号", "某某路某某号", "r62：路+号保留"),
        ("文化东街56号院", "某某某街某某号院", "r62：街+院保留"),
        ("工业园区2栋", "工业园区某栋", "r62：工业园区+栋保留"),
        ("烟台市集宁区钟楼北路1号",
         "江城市某某区某楼某路某号",
         "r390：烟台→虚构市；路/号保留，楼坐某化"),
        ("朝阳路", "某某路", "r62：单位长度地址，路保留"),
        ("山东省", "汉东省", "r390：纯省级用虚构省名"),
        ("杭州市滨江区", "西红市某某区", "r390：杭州→虚构市；市/区双层"),
        ("某村一组", "某村某组", "r62：村/组双层"),
        ("日照中路", "某某某路", "r62：单路，路保留"),
    ]
    print("== _address 结构保真行为 ==")
    for plain, want, note in addr_cases:
        gen2 = PseudonymGenerator()  # 隔离 _used 污染
        fake = gen2.generate("ADDRESS", plain, 1)
        ok = fake == want and len(fake) == len(plain) and fake != plain
        print(f"  {'OK ' if ok else 'FAIL'} {plain!r} -> {fake!r}  ({note})")
        if fake != want:
            fails.append(f"[address结构] {plain!r} -> {fake!r} 期望 {want!r}")
        if len(fake) != len(plain):
            fails.append(f"[address等长] {plain!r} -> {fake!r}")
        if fake == plain:
            fails.append(f"[address漏原文] {plain!r} -> {fake!r}")
    # 门牌型不应出现伪造的行政区划
    for plain in ("幸福花园3栋2单元101室", "5号"):
        gen2 = PseudonymGenerator()
        fake = gen2.generate("ADDRESS", plain, 1)
        if "镇" in fake or "村" in fake:
            fails.append(f"[address伪造] {plain!r} -> {fake!r} 含伪造行政区划")
    # 地址中结构词（如居委会）仍在，只坐某内容部分
    for plain in ("光明居委会",):
        gen2 = PseudonymGenerator()
        fake = gen2.generate("ADDRESS", plain, 1)
        ok = fake != plain and len(fake) == len(plain) and fake == "某某居委会"
        print(f"  {'OK ' if ok else 'FAIL'} {plain!r} -> {fake!r}  （居委会为结构词原样保留）")
        if not ok:
            fails.append(f"[address结构词] {plain!r} -> {fake!r}")

    org_cases = [
        # (原文, 期望输出, 说明)
        ("烟台市蓬莱区市场监督管理局", "江城市某某区市场监督管理局",
         "r390：烟台→虚构市；区/局保留"),
        ("山东省曲阜市尔福农药厂", "汉东省京州市某某农药厂",
         "r390：山东→虚构省、曲阜→虚构市；厂保留，「尔福」坐某化"),
        ("山东省财政厅", "汉东省财政厅", "r390：山东→虚构省，厅保留"),
        ("蓬莱市农乐化肥经营中心", "南州市某某化肥经营中心",
         "r390+r015：蓬莱→虚构市，化肥/经营/中心保留，农乐→某"),
        ("北京海淀区农业综合行政执法大队", "京州新城区农业综合行政执法大队",
         "r015：无省/市字 → 内容字地名别名风格（区/大队保留）", ),
        # r474：拼合池扩容（_GEO_POOLS_EXT，2 字 24→40）后整体 10 字
        # 拼合取值改变，按新产物更新期望（结构不变：大学/站/农业保留）。
        ("山东农业大学水果试验站", "津港农业大学福川鹅城站",
         "r015：大学/站/农业保留，山东/水果/试验→虚构地名"),
        ("XX农业科技有限公司", "松江农业科技有限公司",
         "r015：农业/科技/有限公司保留，XX→虚构地名"),
        ("农民专业合作社", "某某某某某某某",
         "r62：原文全为结构词 → 整串某化（防原文泄露）"),
        ("张伟建筑公司", "星海建筑公司",
         "r015：建筑/公司保留，张伟→虚构地名"),
        ("甲单位", "某单位", "r62：单位保留，甲坐某化"),
    ]
    print("== _org 结构保真行为 ==")
    for plain, want, note in org_cases:
        gen2 = PseudonymGenerator()  # 隔离 _used 污染
        fake = gen2.generate("ORG", plain, 1)
        ok = fake == want and len(fake) == len(plain) and fake != plain
        print(f"  {'OK ' if ok else 'FAIL'} {plain!r} -> {fake!r}  ({note})")
        if fake != want:
            fails.append(f"[org结构] {plain!r} -> {fake!r} 期望 {want!r}")
        if len(fake) != len(plain):
            fails.append(f"[org等长] {plain!r} -> {fake!r}")
        if fake == plain:
            fails.append(f"[org漏原文] {plain!r} -> {fake!r}")
    # 结构词若不完整命中（如「股份合作公司」），原则：只保留完整命中的 token
    gen2 = PseudonymGenerator()
    fake = gen2.generate("ORG", "元盛分公司", 1)
    print(f"  结构词+内容字混合: '元盛分公司' -> {fake!r}")
    # r015：无省/市字 → 「元盛」内容字走地名别名（分公司保留）
    check_ok = (fake.endswith("公司") and len(fake) == 5
                and fake != "元盛分公司" and "某" not in fake)
    if not check_ok:
        fails.append(f"[org混合] '元盛分公司' -> {fake!r}")

    # ---- 汇总 ----
    if fails:
        print(f"\nFAIL ({len(fails)}):")
        for f in fails:
            print("  " + f)
        return 1
    print("\nALL PASS: 全类型等长 / 不漏原文 / 唯一 / 结构保真 / address 尾正确")
    return 0


if __name__ == "__main__":
    sys.exit(main())
