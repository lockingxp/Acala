"""r97：产物残留自检（只读，零联网、零新增模型）。

设计前提
--------
r95 修好了「OFD 原文原样写回却显示替换 0 处」的静默失败，但整条链路仍
缺最后一道防线：**产物写盘之后，没有任何环节重新抽取文本、证明原文确实
不在了**。r96 搜索轮核实的行业共识（NSA / Adobe / 法院电子归档指引的二手
转述）也指向同一件事：黑框覆盖不等于删除内容流，必须用复制粘贴 /
Ctrl+F / 文本抽取去验证成品文件本身。

本模块只做只读校验，不改产物、不改 spans、不改 MappingStore：

  * 从产物重新抽取文本（PDF 走 pypdf；docx/xlsx/OFD 走 zip + XML；txt 直读）；
  * 与本批 MappingStore 里已经登记并归一化过的「原文键」比对；
  * 命中只返回**数量**，绝不把原文片段写进报告、日志或任何文件。

刻意不做的三件事（都是设计决定，不是遗漏）：

  1. 不对图片 / 扫描页做文本自检 —— 它们本来就是像素级涂黑，没有文本层；
  2. 不在 ``overlay`` 模式判定残留 —— 该模式底层文本按设计保留，判失败
     等于把已知行为当 bug；
  3. 不因自检结果把文件标记为失败 —— 产物仍按既有流程交付；高置信残留
     以醒目告警呈现，短键 / 结构词造成的低置信疑似单列计数，既不制造
     默认噪音，也不静默吞掉，16/16 的既有基线不变。
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass, field

from lxml import etree

from ..textnorm import normalize_for_key

# 只有能无损抽到文本层的格式才做文本自检；word_ole(.doc)/image 无文本层。
SUPPORTED_KINDS = frozenset({"word_zip", "sheet", "pdf", "ofd", "text"})

# 单字键（如姓氏）在正文里合法出现的概率太高，比对只会制造误报。
_MIN_KEY_LEN = 2
# 短键（地址片段、结构词）在正文里可能合法复现；长键（证件号、完整
# 地址）一旦复现基本就是真残留。只有「长键」或「对应假名并未出现在同一
# 产物」才升级为醒目告警，其余记为低置信疑似，避免默认每批都弹告警。
_HIGH_CONFIDENCE_KEY_LEN = 8


class OutputAuditError(RuntimeError):
    """产物文本抽取失败——自检边界必须写进报告，绝不静默算「通过」。"""


@dataclass(frozen=True)
class AuditResult:
    """一次自检的结论。

    status ∈ pass / residual / suspect / skipped / error / no_text_layer；
    residual = 高置信（醒目告警），suspect = 低置信疑似（只计数）。
    """

    status: str
    hits: int = 0
    note: str = ""


@dataclass(frozen=True)
class AuditContext:
    """r98：一个输出根共享的自检索引（只构建一次）。

    keys   —— 已归一化、去单字、长键优先的原文键；
    pseudos—— 每个键对应的**全部**假名（同一归一化原文可能属于多个实体
              类型、对应多个不同假名）。

    旧实现每个产物都重新遍历 MappingStore.entries 构建这两者
    （O(产物数 × 映射条目)），且 pseudos 以 key 作单值字典，后写入的假名
    会覆盖先写入的：若同文件只出现了被覆盖掉的那个假名，短键会被误升级
    成高置信 residual。这里一次构建并用集合保留全部假名。
    """

    keys: tuple[str, ...]
    pseudos: dict[str, frozenset[str]]
    # r498：同构假名碰撞键。DATE/AMOUNT 的假名仍是合法日期/金额，
    # 可能恰好等于文档里另一处真实日期/金额键——此时产物中出现的该键
    # 是「别人的假名」而非「自己的原文残留」，不能升级为高置信 residual。
    collision_keys: frozenset[str] = frozenset()
    # r585：全量假名集（跨键去重）。短键（页面分流被切碎的机构片段等）
    # 可能是**另一个键假名的子串**——「物科技有限公司」是
    # 「安徽舒俊生物科技有限公司」的假名「江城半岛生物科技有限公司」
    # 的子串，裸子串比对把假名里的字当残留报（实测一卷 13 处假残留）。
    all_pseudos: frozenset[str] = frozenset()
    # r824（J-0286）：AMOUNT 类型键集合。跨文件共享映射表下，A 文件的
    # 金额键（如 190）会在 B 文件命中无隐私风险的百分比形态（190%、
    # 190‰）——比例不是金额、NER 不召正确，属共享键语义漂移误报
    # （J823 batch-05 实证：源文与产物该处均原样保留「190%」）。
    # find_residual_keys 对这类命中位置做后邻守卫（见该函数内注释）。
    amount_keys: frozenset[str] = frozenset()
    # r585：键→包含该键的假名列表，惰性构建、跨产物共享（frozen dataclass
    # 只锁字段绑定，dict 内容可原地更新）。
    cover_cache: dict = field(default_factory=dict, compare=False)


def k_anonymity_audit(mapping, k: int = 5) -> dict:
    """r144：批次级 k-匿名审计。

    批次内某实体类型的独立实体数少于 k 时，该类型的假名映射可被重识别
    （k-匿名风险）。返回 {"counts": {类型: 数}, "risky": {类型: 数}}。
    k<=0 时仅返回计数（关闭风险判定）。
    """
    counts: dict[str, set] = {}
    for (etype, key) in getattr(mapping, "entries", {}):
        if not isinstance(key, str):
            continue
        counts.setdefault(etype, set()).add(key)
    result = {t: len(s) for t, s in counts.items()}
    risky = {t: n for t, n in result.items() if k > 0 and n < k}
    return {"counts": result, "risky": risky}


def reidentification_risk(mapping, k: int = 5) -> dict:
    """r145：批次级重识别风险综合评估。

    在 k-匿名基础上扩展为多维度风险评估：
    - k-匿名风险（各类型独立实体数 < k）
    - 假名唯一性（假名与原文字符串重叠率——高重叠=低风险）
    - 批次规模风险（总实体数 < k×类型数 = 整体风险）
    - 映射表还原概率（假名→原文映射的可逆性——有映射表即 100% 可逆）

    返回 {"k_anonymity": {...}, "pseudo_uniqueness": {...},
          "batch_scale_risk": bool, "total_entities": int, "risk_level": str}
    """
    # k-匿名
    ka = k_anonymity_audit(mapping, k)
    # 假名唯一性——假名与原文字符串的字符重叠率
    pseudo_uniqueness: dict[str, float] = {}
    entries = getattr(mapping, "entries", {})
    for (etype, key), value in entries.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        # 假名与原文字符串的字符重叠率（0=完全不同=高安全，1=完全相同=低安全）
        common = len(set(key) & set(value))
        total = max(len(set(key) | set(value)), 1)
        pseudo_uniqueness[etype] = round(common / total, 3)
    # 批次规模风险
    total_entities = sum(ka["counts"].values())
    type_count = len(ka["counts"])
    batch_scale_risk = total_entities < k * type_count if type_count > 0 else False
    # 综合风险等级
    risky_types = len(ka["risky"])
    high_overlap = sum(1 for v in pseudo_uniqueness.values() if v > 0.5)
    if risky_types > 0 or batch_scale_risk:
        risk_level = "高"
    elif high_overlap > 0:
        risk_level = "中"
    else:
        risk_level = "低"
    return {
        "k_anonymity": ka,
        "pseudo_uniqueness": pseudo_uniqueness,
        "batch_scale_risk": batch_scale_risk,
        "total_entities": total_entities,
        "risk_level": risk_level,
    }


def build_audit_context(mapping) -> AuditContext:
    """从 MappingStore 一次性构建自检索引；entries 结构为 (类型, 键)→假名。"""
    entries = getattr(mapping, "entries", {})
    keys: set[str] = set()
    pseudos: dict[str, set[str]] = {}
    amount_keys: set[str] = set()
    # r498：只收「同构假名」类型产出的假名值——DATE/AMOUNT 的假名
    # 与原文同形态（合法日期/金额），才会碰撞到别的原文键。人名/机构/
    # 证件号假名与本类型原文不同构，不会造成此类误报。
    #
    # r755（多文件共享映射表假阳性根治）：上段的「人名/机构不同构、不会
    # 碰撞」假设在**单文件**成立，在多文件共享映射表下失效——假名池是
    # 全局的：文件 A 的原文键「李明」可能恰是文件 B 某人的假名，产物里
    # 出现「李明」是「别人的假名」而非「本文件原文残留」。若 collision
    # 只收 DATE/AMOUNT，这类跨文件假名碰撞会被 audit_output 升级成 residual
    # 高置信（实测 unit 复现：产物「李明到庭」误判残留）。
    # 根治：collision 覆盖**全部类型**的假名值（all_pseudos），凡假名值恰好
    # 等于某原文键者即视为碰撞键、降级 suspect；真残留（原文键从未作任何
    # 假名出现）不受影响，仍报 residual。护栏：只取 all_pseudos ∩ keys，
    # 不引入任何新键、不改 _fully_covered 子串口径。
    for (etype, key), value in entries.items():
        if not isinstance(key, str) or len(key) < _MIN_KEY_LEN:
            continue
        keys.add(key)
        if etype == "AMOUNT":
            amount_keys.add(key)
        if isinstance(value, str) and value:
            pseudo = normalize_for_key(value)
            pseudos.setdefault(key, set()).add(pseudo)
    all_pseudos: set[str] = set()
    for values in pseudos.values():
        all_pseudos.update(values)
    # r755：全类型假名碰撞（原 r498 仅 DATE/AMOUNT，此为超集，语义兼容）
    collision_keys = frozenset(k for k in keys if k in all_pseudos)
    return AuditContext(
        tuple(sorted(keys, key=len, reverse=True)),
        {key: frozenset(values) for key, values in pseudos.items()},
        collision_keys,
        frozenset(all_pseudos),
        frozenset(amount_keys),
    )


def _read_pdf(path: str) -> str:
    """抽取 PDF 文本层（pypdf 已是工程既有依赖，不新增依赖）。

    r98：用 PdfReader 的上下文管理器，退出时释放解析缓存与 BytesIO 流，
    避免大批量 PDF 产物自检时解析对象一直存活推高峰值内存。
    """
    from pypdf import PdfReader

    try:
        with PdfReader(path) as reader:
            return "\n".join(page.extract_text() or ""
                             for page in reader.pages)
    except Exception as exc:
        # 第三方解析器可能抛 PdfReadError / FileNotDecryptedError / ValueError
        # 等多种类型；统一转成**可见**的自检失败，不吞掉、不假装通过。
        raise OutputAuditError(f"PDF 解析失败：{type(exc).__name__}") from exc


def _read_zip_xml(path: str) -> str:
    """抽取 OOXML / OFD 容器内所有 XML 部件的文本节点（含 docProps 元数据）。

    元数据也一起查：作者、标题、修订记录里残留原文同样是泄漏。

    r523：块边界哨兵。此前逐部件 ``itertext`` 无分隔拼接——不同块
    （w:p 段落/表格单元格）的两段文本在抽取流里变成连续串，短数字键
    （3 字 AMOUNT 等）在块缝上拼出**原文里并不存在的伪残留**：替换层
    按块处理永远看不到它（实测 process_xml 零替换、键不在任何块），
    修复 pass 也无从补召，自检却反复报 residual。现对 WordprocessingML
    部件按 w:p 分块、块间插 ``\\x01`` 哨兵（穿过 normalize_for_key——
    其只剥空白/连字符/\\x00/不可见字符，实体键永不包含 \\x01）；段落外
    零散文本节点与替换层 orphan 桶同口径拼作一块。部件间同样以 \\x01
    连接（原 \\n 会被归一剥掉，跨部件缝隙同样拼伪键）。同块内跨 run
    的真实出现不受影响（同一块内无哨兵，与替换层的块内拼接一致）。
    """
    parts: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not name.lower().endswith((".xml", ".rels")):
                    continue
                data = zf.read(name)
                try:
                    root = etree.fromstring(data)
                except etree.XMLSyntaxError as exc:
                    raise OutputAuditError(
                        f"XML 部件解析失败：{type(exc).__name__}") from exc
                parts.append(_part_text(root))
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, OutputAuditError):
            raise
        raise OutputAuditError(f"容器解析失败：{type(exc).__name__}") from exc
    # r523：空部件不参与拼接——否则全空产物的文本会变成纯哨兵串
    # （\x01 非空白、strip 不掉），「产物文本层为空」判定失效。
    return "\x01".join(p for p in parts if p.strip())


_BLOCK_SENTINEL = "\x01"


def _part_text(root) -> str:
    """单部件文本抽取；WordprocessingML 部件按 w:p 块边界插哨兵。

    递归走树（不依赖元素身份比较——lxml 代理对象跨 iter 调用的 id()
    不可靠）：w:p 子树整体作为一个块（itertext 全量），其余元素的
    文本与尾巴按文档顺序归入 orphan，与替换层 orphan 桶同口径拼作
    一块（跨 orphan 节点的键替换层可见，审计也必须同样可见）。
    """
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    if not any(True for _ in root.iter(w + "p")):
        # 非 WordprocessingML（theme/styles/docProps/OFD 等）维持原样
        return "".join(root.itertext())
    blocks: list[str] = []
    orphan: list[str] = []

    def visit(e) -> None:
        if e.tag == w + "p":
            blocks.append("".join(e.itertext()))
            if e.tail:
                orphan.append(e.tail)
            return
        if e.text:
            orphan.append(e.text)
        for ch in e:
            visit(ch)
            if ch.tail:
                orphan.append(ch.tail)

    visit(root)
    if orphan:
        blocks.append("".join(orphan))
    return _BLOCK_SENTINEL.join(b for b in blocks if b)


def _read_text(path: str) -> str:
    """读取纯文本产物，兼容 UTF-8 / GB18030，最后兜底忽略非法字节。"""
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def extract_output_text(path: str, kind: str) -> str:
    """按格式抽取产物文本；不支持的格式直接抛 OutputAuditError。"""
    if kind == "pdf":
        return _read_pdf(path)
    if kind in ("word_zip", "sheet", "ofd"):
        return _read_zip_xml(path)
    if kind == "text":
        return _read_text(path)
    raise OutputAuditError(f"不支持自检的格式：{kind}")


def original_keys(mapping) -> tuple[str, ...]:
    """取出本批已登记并归一化过的原文键（长键优先，去重）。

    MappingStore.entries 的键是 (实体类型, 归一化原文)，归一化口径与
    ``normalize_for_key`` 完全一致，所以产物文本整体归一化后可直接子串比对。
    r92 的 ``surname`` 策略不写 MappingStore，此时返回空元组 → 自检明确
    记为「无可比对原文键」，绝不假装通过。

    r98：保留这个公共函数供既有调用方 / 测试使用，实现委托给
    :func:`build_audit_context`，避免两套口径漂移。
    """
    return build_audit_context(mapping).keys


def _valid_positions(folded: str, key: str) -> list:
    """key 在 folded 中以「独立片段」出现的全部起点（r498 边界守卫）。

    裸子串匹配会把「500元」在「1500元」里的出现算作残留——全类型
    开启后短金额/日期键大量进索引，此类误报占实测 218 次命中中的
    201 次。守卫与引擎 _add_known_org_spans 的 _edge_l/_edge_r 同款：
    键首/尾为 ASCII 字母数字时，外侧邻字符不得也是字母数字。
    中文键无词界，不做此约束（避免漏掉真实中文残留）。

    r523：数字延续守卫——键缘为数字时，外侧「.数字」（右）或
    「数字.」（左）视为同一长数字串的延续（WPS 构建属性
    「2052-12.1.0.1860829…」经归一剥连字符成「205212.1.0…」，与
    金额键 205212.1 前缀碰撞；点号非字母数字、旧守卫放行）。
    真实金额后不会紧跟「.数字」，无误伤面。

    r585：由「是否命中」改为「返回全部合法位置」——覆盖判定
    （_fully_covered）需要逐个出现位置判断是否落在假名内部。
    """
    found = []
    if not key:
        return found  # r646：空键防御——归一化异常/映射表损坏时不得让审计崩溃
    start = 0
    while True:
        pos = folded.find(key, start)
        if pos < 0:
            return found
        left = folded[pos - 1] if pos > 0 else ""
        right = folded[pos + len(key)] if pos + len(key) < len(folded) else ""
        edge_l = key[0].isascii() and key[0].isalnum()
        edge_r = key[-1].isascii() and key[-1].isalnum()
        if edge_l and left and left.isascii() and left.isalnum():
            start = pos + 1
            continue
        if edge_r and right and right.isascii() and right.isalnum():
            start = pos + 1
            continue
        if (edge_l and key[0].isdigit() and pos >= 2
                and folded[pos - 1] == "." and folded[pos - 2].isdigit()):
            start = pos + 1
            continue
        if (edge_r and key[-1].isdigit()
                and pos + len(key) + 1 < len(folded)
                and folded[pos + len(key)] == "."
                and folded[pos + len(key) + 1].isdigit()):
            start = pos + 1
            continue
        # r645（用户指正审计噪音）：CJK 收尾键的数字延续守卫——键尾为
        # CJK（日期键「2021年6月」）而右邻是数字时，键是更长数字令牌的
        # 片段（「2021年6月23」畸形日期原文，引擎按完整日期口径不识别
        # 属正确），非独立残留——实测此类子串误报占共享映射噪音主体。
        # ASCII 键的数字延续已由 r523 点号守卫覆盖，此处补 CJK 收尾面。
        if not key[-1].isascii() and right and right.isdigit():
            start = pos + 1
            continue
        # r667（standing 家族收口）：人名键嵌地名令牌——「王某」嵌
        # 「王某镇」（镇名，引擎正确保留的地名）被判残留。右邻为地名
        # 后缀字（镇/村/屯/巷/塘/号/弄/路/街道）→ 键是地名的一部分，
        # 不计命中；「送王某到庭」类右邻非地名后缀照计。
        if right and right in "镇村屯巷塘号弄路街道":
            start = pos + 1
            continue
        found.append(pos)
        start = pos + 1


def _pseudo_cover_map(folded: str, ctx: AuditContext) -> bytearray:
    """产物内全部假名出现区间的逐字符覆盖标记（r969/J-0344）。

    返回 bytearray：1 = 该字符落在某个假名出现区间内。联合覆盖
    供「键的出现横跨多个相邻假名接缝」的判定使用（单假名包含是
    其特例）。
    """
    cover = bytearray(len(folded))
    for p in ctx.all_pseudos:
        if not p:
            continue
        start = 0
        while True:
            i = folded.find(p, start)
            if i < 0:
                break
            cover[i:i + len(p)] = b"\x01" * len(p)
            start = i + 1
    return cover


def _covering_pseudos(ctx: AuditContext, key: str) -> tuple:
    """包含 key 的假名列表（r585，惰性构建、跨产物缓存）。

    只收**真包含**（len(pseudo) > len(key)）——键与假名全等的
    「同构碰撞」仍由 r498 collision_keys 口径处理，不在此处。
    """
    cached = ctx.cover_cache.get(key)
    if cached is None:
        cached = tuple(p for p in ctx.all_pseudos
                       if len(p) > len(key) and key in p)
        ctx.cover_cache[key] = cached
    return cached


def _covered_strict(folded: str, ctx: AuditContext, key: str,
                    positions: list) -> bool:
    """r585 严格口径：key 的全部合法出现都完整落在单个假名出现区间内。

    供 collision_keys 使用（键自身是某假名值）：该出现可能是
    「别人的假名」，不得用联合覆盖清零，须保留 collision 降级
    suspect 的路径（r755 语义）。
    """
    if not positions:
        return False
    covers = _covering_pseudos(ctx, key)
    if not covers:
        return False
    intervals = []
    for p in covers:
        start = 0
        while True:
            i = folded.find(p, start)
            if i < 0:
                break
            intervals.append((i, i + len(p)))
            start = i + 1
    if not intervals:
        return False
    for pos in positions:
        end = pos + len(key)
        if not any(s <= pos and end <= e for s, e in intervals):
            return False
    return True


def _fully_covered(folded: str, ctx: AuditContext, key: str,
                   positions: list, cover: bytearray | None = None) -> bool:
    """key 的全部合法出现的每个字符都落在假名出现区间内（r585/r969）。

    成立时该键在**本产物**里没有独立存在——命中的每个位置都是
    「别人假名」的字面，不是原文残留，不计命中。

    r969（J-0344）升级为逐字符联合覆盖：键的出现可横跨两个相邻
    假名的接缝（「淮河能源股份公司潘集发电公司」替换出的
    「云澜京州康州公司＋某某某某公司」中「司某」切片，两假名都不
    真包含该键）——只要每个字符都落在某假名区间内即视为伪名字面。
    真残留的明文字符不可能落在替换区间内（替换即覆盖该处原文），
    故无误降面。collision_keys（键自身是某假名值）退回 r585 严格
    单包含口径，保留 r755 降级 suspect 路径。
    任一出现存在未覆盖字符即维持命中（保守：真残留宁可误报不可放过）。
    """
    if not positions:
        return False
    if key in ctx.collision_keys:
        return _covered_strict(folded, ctx, key, positions)
    if cover is None:
        cover = _pseudo_cover_map(folded, ctx)
    for pos in positions:
        end = pos + len(key)
        if not all(cover[c] for c in range(pos, end)):
            return False
    return True


def _all_positions_covered(folded: str, ctx: AuditContext, key: str,
                          cover: bytearray | None = None) -> bool:
    """key 在 folded 中的全部出现都被伪名覆盖（r969/J-0350）。

    伪名「在场」不等于「覆盖」：同键多出现场景下部分明文泄漏
    （rj962 batch-04 标题行残留因别处假名在场被降级遮蔽）必须按
    出现位置逐一判定。供 ocr_sidecar 写盘前自检等未走
    find_residual_keys 的简易路径复用；cover 由调用方构建一次后
    复用（每键重建是 O(伪名数×文本长)，短键多时是热点）。
    """
    positions = []
    start = 0
    while True:
        i = folded.find(key, start)
        if i < 0:
            break
        positions.append(i)
        start = i + 1
    if not positions:
        return False
    return _fully_covered(folded, ctx, key, positions, cover)


def find_residual_keys(folded: str, ctx: AuditContext) -> list:
    """归一化产物文本里的「真残留」原文键列表（r585 共用核心）。

    三层判定，全部只依赖归一化文本与自检索引：
      1. 边界守卫（r498/r523）——独立片段才计；
      2. 假名覆盖（r585/r969）——全部出现的每个字符都落在假名
         区间内（单假名包含或跨假名接缝）的不计；
      3. 其余照计（真残留宁可误报不可放过）。
    audit_output（产物五态自检）与 audit_verify（CLI 审计报告第一重）
    都走本函数，两条路径的命中口径永不漂移。
    """
    hits = []
    # r674（standing「蔡某」嵌「蔡某庆」收口）：needle 是更长注册键的
    # 严格前缀时，右邻续接该长键的下一字 → 键是长键片段（长键未脱的
    # 残留误报到短键上），不计；真独立引用（右邻不在续接集）照计。
    # 例：needle「蔡某」右邻「庆」（「蔡某庆」∈键）→ 片段跳过；
    # 「蔡某到庭」右邻「到」∉续接集 → 照计（真残留）。
    _ext: dict[str, set] = {}
    for _k2 in ctx.keys:
        for _k1 in ctx.keys:
            if len(_k2) > len(_k1) and _k2.startswith(_k1):
                _ext.setdefault(_k1, set()).add(_k2[len(_k1)])
    cover = None  # r969：逐字符联合覆盖标记，首个非碰撞键时惰性构建
    for key in ctx.keys:
        positions = _valid_positions(folded, key)
        if not positions:
            continue
        if key in _ext:
            _ek = _ext[key]
            positions = [pos for pos in positions
                        if not (pos + len(key) < len(folded)
                                and folded[pos + len(key)] in _ek)]
            if not positions:
                continue
        if key in ctx.amount_keys:
            # r824（J-0286）：AMOUNT 键命中处后邻为比例符号（%/‰）时，
            # 该位置是百分比形态而非金额——比例无识别力、NER 不召正确，
            # 命中来自跨文件共享键的语义漂移（J823 batch-05 实证），
            # 剔除该位置。不收「折」：促销文案「满190折」的 190 是真金额。
            positions = [pos for pos in positions
                         if not (pos + len(key) < len(folded)
                                 and folded[pos + len(key)] in "%‰")]
            if not positions:
                continue
        if key not in ctx.collision_keys:
            if cover is None:
                # r969：首个非碰撞键触发构建，全循环共享
                cover = _pseudo_cover_map(folded, ctx)
            if _fully_covered(folded, ctx, key, positions, cover):
                continue
        elif _fully_covered(folded, ctx, key, positions):
            continue
        hits.append(key)
    return hits


@dataclass(frozen=True)
class SpanVerdict:
    """J-0312：单键残留定位回验三态结论（零明文——只有计数与数字偏移）。

    state ∈ confirmed / suspect / unresolved / absent：
      confirmed —— 产物 span 在源文本中找到实证（真残留，驱动改码）；
      suspect   —— 产物命中但源中零出现（假名碰撞/结构词/归一化伪影，
                   当轮定性，不驱动改码）；
      unresolved — 源文本不可得或匹配异常（人工判定，不驱动改码）；
      absent    —— 产物中无合法出现（上游判定不残留，无需回验）。
    """

    key: str
    state: str
    span_count: int = 0
    source_offsets: tuple = ()
    reason: str = ""


def verify_residual_span(folded: str, source_folded: str | None,
                         ctx: AuditContext, key: str) -> SpanVerdict:
    """J-0312（J923 借鉴 open-code-review 定位回验）：对 find_residual_keys
    报出的命中键做 span 级回验，输出三态，根治两类历史误伤：
      - J772：凭产物文本盲加守卫误伤真残留 → 只有 confirmed（源中实证）
        才驱动改码，suspect 一律不驱动；
      - J915：假名与注册键碰撞误报要等整轮专项抽样才定性 → 源中零出现
        即 suspect，当轮定性。

    完全离线红线：待办描述中的「LLM 重定位」在零联网产品里不可用，以
    确定性内容检索替代，语义等价——在源中定位到该串即确认残留，
    定位不到即该串非原文。判定全程只用归一化文本与数字偏移，
    零明文返回。

    三级判定：
      1. 同偏移匹配（产物 span 与源同位置逐字一致，最强证据；仅对
         首个替换点之前的区域成立，成立即短路）；
      2. 源全文检索（偏移漂移的真残留：替换导致长度变化后位置对不上，
         但串本身仍在源中）；
      3. 源中零出现 → suspect（假名碰撞 / 结构词 / 归一化伪影）。
    """
    positions = _valid_positions(folded, key)
    if not positions:
        return SpanVerdict(key, "absent", 0, (), "产物中无合法出现")
    if source_folded is None:
        return SpanVerdict(key, "unresolved", len(positions), (),
                           "源文本不可得，人工判定")
    # 1) 同偏移优先
    same = [p for p in positions if source_folded[p:p + len(key)] == key]
    if same:
        return SpanVerdict(key, "confirmed", len(positions), tuple(same),
                           "源同偏移实证")
    # 2) 源全文检索（偏移漂移的真残留）
    src_hits = []
    start = 0
    while True:
        i = source_folded.find(key, start)
        if i < 0:
            break
        src_hits.append(i)
        start = i + 1
    if src_hits:
        return SpanVerdict(key, "confirmed", len(positions),
                           tuple(src_hits), "源全文检索实证（偏移漂移）")
    # 3) 源中零出现 → 非原文
    return SpanVerdict(key, "suspect", len(positions), (),
                       "源中零出现，疑似假名碰撞或结构词")


def verify_residual_spans(folded: str, source_folded: str | None,
                          ctx: AuditContext, keys) -> dict:
    """批量回验：key → SpanVerdict，附汇总统计（J-0312 三态口径）。

    返回 {"verdicts": {...}, "summary": {"confirmed": n, "suspect": n,
    "unresolved": n, "absent": n}}。summary 只含计数，零明文。
    """
    verdicts = {k: verify_residual_span(folded, source_folded, ctx, k)
                for k in keys}
    summary = {"confirmed": 0, "suspect": 0, "unresolved": 0, "absent": 0}
    for v in verdicts.values():
        summary[v.state] = summary.get(v.state, 0) + 1
    return {"verdicts": verdicts, "summary": summary}


def extract_source_folded(path, kind: str) -> str | None:
    """读源文件并归一化，供 verify_residual_spans 的 source_folded 入参。

    抽取失败返回 None（对应 unresolved 态），不抛异常——审计回验失败
    必须可见但不阻断批次。空文本返回 ""（非 None）：源为空则产物任何
    命中都非原文，应走 suspect（源中零出现）而非 unresolved——J926
    审计轮修正两态混用。
    """
    try:
        text = extract_output_text(str(path), kind)
    except (OutputAuditError, OSError, ValueError, RuntimeError):
        return None
    return normalize_for_key(text) if text else ""


def audit_output(dst: str, kind: str, mapping, cfg,
                 context: AuditContext | None = None) -> AuditResult:
    """对一个已写盘的产物做残留自检；任何失败都返回可见的 error/skipped。

    ``context`` 由 pipeline 在一个输出根里构建一次后复用；不传时自行构建，
    保持单文件 / 测试调用方式的兼容（结论完全一致）。
    """
    if not getattr(cfg, "verify_output", True):
        return AuditResult("skipped", 0, "已按设置关闭产物自检")
    if kind not in SUPPORTED_KINDS:
        return AuditResult("skipped", 0, "该格式无文本层，自检不适用")
    mode = (getattr(cfg, "pdf_mode", "clean") or "clean").lower()
    if kind == "pdf" and mode == "overlay":
        return AuditResult("skipped", 0, "覆盖层模式底层文本按设计保留，自检不判定")

    ctx = context if context is not None else build_audit_context(mapping)
    keys = ctx.keys
    if not keys:
        return AuditResult(
            "skipped", 0,
            "本批无可比对的原文键（该策略不写映射表或尚无替换）")

    try:
        text = extract_output_text(dst, kind)
    except OutputAuditError as exc:
        return AuditResult("error", 0, f"产物文本抽取失败：{exc}")
    except (OSError, ValueError, RuntimeError) as exc:
        return AuditResult("error", 0, f"产物文本抽取失败：{type(exc).__name__}")

    if not text.strip():
        # r392（P2，IMA 噪声第六章）：OOXML / OFD 容器类产物的空文本层是异常
        # （实测整批 sfz_脱敏_docx 只剩文件名一行，静默当「无文本层」放过）。
        # 这类容器不存在「整页光栅化」的合法理由，改为审计错误暴露出来。
        # 纯 text 空文件可能来自空输入，仍维持 no_text_layer 不可判定口径；
        # PDF 光栅化 / 无文字层扫描件同样属设计行为。
        if kind in ("word_zip", "sheet", "ofd"):
            return AuditResult(
                "error", 0,
                "产物文本层为空：输出疑似空白文件，请人工检查源文件与产物")
        return AuditResult(
            "no_text_layer", 0,
            "产物未抽取到文本层（可能已光栅化），自检无法判定")

    folded = normalize_for_key(text)
    hits = find_residual_keys(folded, ctx)
    if not hits:
        return AuditResult("pass", 0, "未发现已替换原文残留")

    # r498：碰撞键降级——命中的原文键若同时是 DATE/AMOUNT 类型产出的
    # 假名，产物里的这串文本是「别人的假名」，不是「自己的原文残留」。
    # 长键守卫同样让位（日期/金额原文键可能很长，如「2023年8月15日10时」）。
    # r969（J-0350）：移除旧「短键且假名在场即降 suspect」——伪名在场
    # 不等于覆盖（同键多出现场景部分明文泄漏被遮蔽：rj962 batch-04
    # 标题行残留因别处假名在场逃过审计）。覆盖判定已由
    # find_residual_keys 的逐字符联合覆盖（r585/r969）完成，能走到
    # 这里的键必有未被伪名覆盖的明文出现，一律按残留处理
    # （真残留宁可误报不可放过）。
    high = [key for key in hits if key not in ctx.collision_keys]
    if high:
        # 只回数量与固定文案：原文片段绝不进入报告 / 日志 / 映射表。
        return AuditResult("residual", len(high),
                           f"疑似残留 {len(high)} 处（仅计数，不记录原文）")
    return AuditResult(
        "suspect", len(hits),
        f"低置信疑似 {len(hits)} 处（短键 / 结构词可能误报，仅计数）")
