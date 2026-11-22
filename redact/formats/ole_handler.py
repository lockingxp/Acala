"""
doc / wps（OLE2 复合文档，Word 97-2003 二进制格式）脱敏。

不装 LibreOffice 的前提下，二进制 .doc 只有一条可靠路：
把 WordDocument 流按 **UTF-16LE** 解码成字符串，在字符串上做识别，
再用**等长**字符串替换后编码回去。

为什么必须等长：
    .doc 是带偏移表的二进制结构，UTF-16LE 下「1 个字符 = 2 字节」，
    等长替换 = 字节数不变 = 所有偏移、长度字段依然正确 = 文件不会坏。
    所以本处理器强制走等长假名（PseudonymGenerator 本来就保证等长）。

限制（会在报告里如实写出，不藏着）：
    * 若某个 .doc 用 8-bit 压缩存英文、或文本被"快速保存"打散到旧流里，
      可能有残留。输出文件须按实测清单第 4 项解压/搜索校验。
    * 想要 100% 干净，用 --use-com 让本机已装的 WPS/Word 把它转成 docx 再处理。
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Callable

from ..config import RedactConfig
from ._common import ensure_dest_dir
from ..engine import apply_spans_to_chars
from ..textnorm import FoldedText

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"

# 判断"这一片是不是像人话"：中文 + 常见可打印字符的占比
_TEXTY = re.compile(r"[一-龥　-〿＀-￯0-9A-Za-z，。、；：？！“”‘’（）【】《》\s\-—·．.,;:?!()\[\]/@]")

# r170：H1 性能修复——只把「像人话」的连续区段交给 NER。
# 整文件 UTF-16LE 解码后，OLE 结构/内嵌图片的二进制噪声会撑出上千万字符，
# 若整体跑 NER（thulac+BERT）会卡死（实测 8~29MB 的 .doc 跑满 1200s 仍完不成）。
# 真实 PII 一定落在这些文本区段里，逐段跑既等价覆盖又秒级完成。
_RUN_RE = re.compile(
    r"[一-龥　-〿＀-￯0-9A-Za-z，。、；：？！“”‘’（）【】《》\s\-—·．.,;:?!()\[\]/@]+"
)

# r400：字节级 ANSI(GBK) 文本区段切分。GBK 中文为双字节（高字节 0x81-0xFE、
# 低字节 0x40-0xFE 除 0x7F），ASCII 可打印字符为 0x20-0x7E。把两者的连续段
# 一起切出，即可把「中文 + 夹杂数字/字母的证件号/住址」作为完整区段单独
# GBK 解码，供 _scan_gbk_leaks 使用（OLE 二进制头因零字节/控制字节被切断）。
_GBK_SEG_RE = re.compile(
    rb"(?:[\x81-\xfe][\x40-\x7e\x80-\xfe]|[\x20-\x7e])+"
)


def is_ole(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(8) == OLE_MAGIC
    except Exception:
        return False


class OleLeakError(RuntimeError):
    """r392（P0）：二进制 .doc 产物仍含可识别敏感信息，拒绝写盘。

    等长替换路径下，文本区段识别遗漏、对齐失败、快速保存打散的旧流都
    可能让产物残留明文。旧实现「原样复制 + 请人工确认」等于把含明文的
    文件交给用户当脱敏稿用（实测定性为二次泄露）。现改为 fail-closed：
    产物文本层扫描命中任一启用实体即抛本异常，pipeline 记失败、不产出。
    """


def _fake_hit(snippet: str, fakes: set, digit_fakes: list) -> bool:
    """snippet 是否为映射表内假值（r409：数字子串口径）。

    精确匹配覆盖全部类型；纯数字 snippet 额外允许「某数字假值的子串」——
    规则/NER 对相邻数字的 span 边界可能偏移 1 位（18 位假证号被识别成
    17 位 OFFICER_ID），精确匹配会把正常产物误判为泄露、fail-closed
    误杀（r409 全量实测偶发）。只对纯数字 snippet 放开：真实数字明文
    恰为某假值子串的概率可忽略；汉字 snippet 保持精确匹配，防止
    「真实人名恰为假人名子串」被漏排（漏报比误报危害大）。
    """
    if snippet in fakes:
        return True
    if snippet.isdigit():
        return any(snippet in f for f in digit_fakes)
    return False


def _scan_leaks(data: bytes, engine, cfg: RedactConfig, mapping=None,
                limit: int = 3) -> list:
    """扫描二进制串的可读文本层，返回仍命中的**明文**敏感信息样例（至多 limit 条）。

    只读：用 ``engine.candidates``（带 LRU 缓存的纯识别），不改映射表。
    两种字节对齐各扫一遍，与替换阶段同一套区段枚举，覆盖一致。

    已替换的假值（映射表里的 pseudonym）不算泄露——等长假名必然仍匹配
    证件号正则，必须按映射簿白名单过滤，否则正常产物也会误判。
    """
    fakes = set()
    digit_fakes: list = []
    if mapping is not None:
        try:
            fakes = {mapping.entries[k] for k in mapping.order}
            # r409：数字假值单独缓存，子串排除只比对数字假值，
            # 避免每个数字候选遍历全部假值（人名/地址不含数字）。
            # r006：校验位为 X 的假证件号 isdigit() 为假，被排除在
            # 数字子串豁免之外——rescan 的 span 偏移把 18 位假证号
            # 认成 17 位 OFFICER_ID 时（假值前 17 位恰好等于 snippet）
            # 会误判泄露、fail-closed 误杀（实测约 1/10 偶发）。
            # 比对时剥掉尾部校验位 X/x 再比数字子串。
            for f in fakes:
                core = f[:-1] if f[-1:] in ("X", "x") else f
                if core.isdigit():
                    digit_fakes.append(core)
        except Exception:
            fakes = set()
    leaks: list = []
    seen = set()
    # r400：offset=1 视图必须截成偶数长度。padded 恒为偶数，旧代码取
    # padded[1:]（恒为奇数长度）→ UTF-16LE 解码恒抛 truncated data →
    # 奇偏移分支是**死代码**：文本恰好落在奇偏移的真实 .doc 完全漏扫，
    # 含明文产物被 shutil.copyfile 原样放行，r392 的 fail-closed 形同
    # 虚设。用 _utf16_views 统一生成两个可解码视图（主路径同改）。
    for text in _utf16_views(data):
        for m in _RUN_RE.finditer(text):
            run = m.group(0)
            has_cjk = any("一" <= ch <= "龥" for ch in run)
            if not has_cjk and len(run) < 8:
                continue
            if _texty_ratio(run, 0, len(run)) < 0.50:
                continue
            folded = FoldedText(run)
            for cand in engine.candidates(folded, cfg):
                # 与 find 同口径：疑似证件号（ID_CARD_SUSPECT）只报疑似不
                # 替换，不属泄露；白名单已在 candidates 层剔除。
                if cand.type == "ID_CARD_SUSPECT":
                    continue
                snippet = folded.folded[cand.start:cand.end]
                if _fake_hit(snippet, fakes, digit_fakes) or snippet in seen:
                    continue
                seen.add(snippet)
                leaks.append("%s「%s」" % (cand.type, snippet[:24]))
                if len(leaks) >= limit:
                    return leaks
    # r400：utf-16 两视图无命中时补扫 ANSI(GBK) 文本层。Word 97-2003 中文
    # 系统的 .doc 可能用 8-bit ANSI 存文本（OLE fComplex 位为 0），此时
    # utf-16-le 解码出全乱码、上方循环空转。整文档统一 GBK 解码不可行
    # （OLE 头二进制与文本交错导致解码错位、run 断裂），故按字节切区段
    # （GBK 双字节 + 可打印 ASCII 连续段），逐段解码后走同一套引擎扫描；
    # OLE 头等二进制噪声段因不含 CJK 或解码失败被自然过滤。
    if not leaks:
        leaks = _scan_gbk_leaks(data, engine, cfg, fakes, digit_fakes,
                                seen, limit)
    return leaks


def _utf16_views(data: bytes) -> list:
    """生成 UTF-16LE 的两种字节对齐视图（r400，均保证偶数长度可解码）。

    Word 文本段可能落在奇偏移，此时整体解码会高低位互换全乱码，需两个
    对齐各试一遍。**关键**：每个视图的长度必须是偶数，否则 UTF-16LE
    解码抛 truncated data、视图作废（r392 起旧代码 padded[1:] 恒为奇数
    长度，奇偏移视图从未真正执行——扫描与主替换路径均受此影响）。
    """
    views: list = []
    padded = data if len(data) % 2 == 0 else data + b"\x00"
    for offset in (0, 1):
        body = padded[offset:]
        # r400：offset=1 时长度为奇数，截断末字节使其可解码（末字节在
        # offset=0 视图已覆盖；原长奇数时它本就是补齐的 \x00）。
        if len(body) % 2:
            body = body[:-1]
        if body:
            try:
                views.append(body.decode("utf-16-le", errors="surrogatepass"))
            except Exception:
                continue
    return views


def _scan_gbk_leaks(data: bytes, engine, cfg: RedactConfig,
                    fakes: set, digit_fakes: list, seen: set,
                    limit: int) -> list:
    """字节级 ANSI(GBK) 文本层泄露扫描（r400，只读）。

    与 _scan_leaks 的 utf-16 视图同口径：字节级切出 GBK 双字节 / 可打印
    ASCII 连续段 → 逐段 GBK 解码 → CJK 判定 + 文本度过滤 → 引擎 candidates。
    """
    leaks: list = []
    for seg in _GBK_SEG_RE.findall(data):
        if len(seg) < 4:
            continue
        try:
            run = seg.decode("gbk")
        except Exception:
            continue
        if not any("一" <= ch <= "龥" for ch in run):
            continue
        if _texty_ratio(run, 0, len(run)) < 0.50:
            continue
        folded = FoldedText(run)
        for cand in engine.candidates(folded, cfg):
            if cand.type == "ID_CARD_SUSPECT":
                continue
            snippet = folded.folded[cand.start:cand.end]
            if _fake_hit(snippet, fakes, digit_fakes) or snippet in seen:
                continue
            seen.add(snippet)
            leaks.append("%s「%s」" % (cand.type, snippet[:24]))
            if len(leaks) >= limit:
                return leaks
    return leaks


def _texty_ratio(text: str, pos: int, end: int, window: int = 24) -> float:
    """命中位置前后的「文本度」，用于排除二进制噪声误命中。"""
    s = max(0, pos - window)
    e = min(len(text), end + window)
    sample = text[s:e]
    if not sample:
        return 0.0
    return len(_TEXTY.findall(sample)) / len(sample)


def redact_ole(src: str, dst: str, engine, mapping, cfg: RedactConfig,
               log: Callable[[str], None] | None = None) -> tuple:
    """
    二进制 .doc 脱敏。返回 (替换数, 备注列表)。
    """
    notes: list[str] = []
    ensure_dest_dir(dst)

    with open(src, "rb") as fh:
        raw = fh.read()

    # r170：.doc 内嵌图片（照片/扫描图）检测。等长替换路径无法安全改动 OLE
    # 二进制里的图片字节（会破坏复合文档偏移表），故图片脱敏走 --use-com
    # 转换路径（.doc->.docx->脱敏图片->转回 .doc）。这里只检测并诚实告知。
    _IMG_SIGS = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"BM")
    _img_hits = sum(raw.count(sig) for sig in _IMG_SIGS)

    # UTF-16LE 按 2 字节对齐。Word 的文本段有可能落在奇数偏移上，
    # 此时整体解码会让每个字高低位互换、全是乱码。两种对齐都试一遍，
    # 取第一个能真正命中实体的视图。
    padded = raw if len(raw) % 2 == 0 else raw + b"\x00"
    result = None

    for offset in (0, 1):
        body = padded[offset:]
        # r400：offset=1 时 body 长度恒为奇数，UTF-16LE 解码必失败
        # （truncated data）——旧代码此分支是死代码，奇偏移文本完全不
        # 被替换也不被扫描。截断末字节使其可解码；末字节在 offset=0
        # 视图已覆盖（原长为奇数时它本就是补齐的 \x00）。
        if len(body) % 2:
            body = body[:-1]
        if not body:
            continue
        try:
            text = body.decode("utf-16-le", errors="surrogatepass")
        except Exception as exc:
            notes.append(f"对齐 {offset} 解码失败：{exc}")
            continue

        # r170：H1——只对「像人话」的连续区段跑 NER，二进制噪声段整段跳过。
        # 这样 8~29MB 的 .doc 也是秒级完成，而不是把整段二进制当 1500 万字符
        # 文本丢给 thulac+BERT 卡死。
        chars = list(text)
        count = 0
        dropped = 0
        for m in _RUN_RE.finditer(text):
            s, e = m.start(), m.end()
            run = text[s:e]
            # 仅对「含中文」或「足够长的字母数字串」跑 NER：真实 PII（姓名/地址/
            # 单位/长证件号/手机号）必落在这两类；其余短拉丁串多为 OLE 结构噪声
            # （流名、控件字节），跳过既不漏脱敏又避免随机二进制撑大 NER 输入。
            has_cjk = any("一" <= ch <= "龥" for ch in run)
            if not has_cjk and len(run) < 8:
                continue
            folded = FoldedText(run)
            try:
                spans = engine.find(folded, mapping)
            except Exception:
                continue
            kept = []
            for sp in spans:
                rs, re_ = folded.to_raw_span(sp.f_start, sp.f_end)
                # 区段本身已是文本，阈值仍保留作双保险。
                # r362：loose_detection 开启时放宽阈值到 0.20，让低文本度
                # 段落也走引擎（默认 0.50 维持既有产物）。
                min_texty = (0.20 if getattr(cfg, "loose_detection", False)
                             else 0.50)
                if _texty_ratio(run, rs, re_) >= min_texty:
                    kept.append(sp)
                else:
                    dropped += 1
            if kept:
                run_chars = list(run)
                c = apply_spans_to_chars(folded, kept, run_chars)
                chars[s:e] = run_chars
                count += c

        if dropped:
            notes.append(f"对齐 {offset}：跳过 {dropped} 处疑似二进制噪声的命中")

        if count == 0:
            continue

        try:
            new_body = "".join(chars).encode("utf-16-le", errors="surrogatepass")
        except Exception as exc:
            notes.append(f"对齐 {offset} 编码失败：{exc}")
            continue

        if len(new_body) != len(body):
            notes.append(f"对齐 {offset} 长度校验未通过，已跳过")
            continue

        new_data = bytearray(padded)
        new_data[offset: offset + len(new_body)] = new_body
        result = (bytes(new_data)[: len(raw)], count)
        break

    if result is None:
        # r392（P0）：原样复制前先扫文本层——含明文就不再「复制+请人工确认」，
        # 直接判失败；无命中才放行（此时确实没有可识别信息）。
        leaks = _scan_leaks(raw, engine, cfg, mapping)
        if leaks:
            raise OleLeakError(
                "二进制 .doc 文本层仍含可识别敏感信息（%s），已拒绝产出。"
                "请改用 --use-com（本机 WPS/Word 转换）路径重跑" % "、".join(leaks))
        shutil.copyfile(src, dst)
        notes.append("未在二进制流中定位到可替换的敏感信息，且文本层扫描无命中，已原样复制")
        if _img_hits and not cfg.use_com:
            notes.append(
                f"含 {_img_hits} 处疑似内嵌图片（照片/扫描图）：.doc 二进制图片无法在等长"
                f"替换路径下安全脱敏，请对这些文件开启 --use-com（本机 WPS/Word 转换）重跑以脱敏图片")
        return 0, notes

    new_raw, count = result
    # r392（P0）：写盘前硬校验产物文本层——等长替换可能漏（识别遗漏、
    # 跨区段实体、快速保存旧流），残留明文即拒绝产出，杜绝二次泄露。
    leaks = _scan_leaks(new_raw, engine, cfg, mapping)
    if leaks:
        raise OleLeakError(
            "替换后产物文本层仍含可识别敏感信息（%s），已拒绝产出。"
            "请改用 --use-com（本机 WPS/Word 转换）路径重跑" % "、".join(leaks))
    with open(dst, "wb") as fh:
        fh.write(new_raw)

    notes.append("二进制等长替换完成，务必按实测清单做解压/全文检索校验")
    if _img_hits and not cfg.use_com:
        notes.append(
            f"含 {_img_hits} 处疑似内嵌图片（照片/扫描图）：.doc 二进制图片无法在等长"
            f"替换路径下安全脱敏，请对这些文件开启 --use-com（本机 WPS/Word 转换）重跑以脱敏图片")
    return count, notes


def try_com_convert(src: str, dst_docx: str, log=None) -> bool:
    """
    用本机已装的 WPS / Word（COM）把 .doc 转成 .docx。
    这不是"装额外软件"，只是调用现成的 Office。
    失败返回 False，由调用方回退到字节码替换。
    """
    if os.name != "nt":
        return False
    try:
        import win32com.client  # type: ignore
    except Exception:
        if log:
            log("未装 pywin32，跳过 COM 转换")
        return False

    src_abs = os.path.abspath(src)
    dst_abs = os.path.abspath(dst_docx)
    for prog_id in ("KWPS.Application", "Word.Application"):
        app = None
        try:
            app = win32com.client.Dispatch(prog_id)
            app.Visible = False
            app.DisplayAlerts = 0
            doc = app.Documents.Open(src_abs, ReadOnly=True)
            doc.SaveAs2(dst_abs, FileFormat=16)   # 16 = docx
            doc.Close(False)
            if log:
                log(f"COM 转换成功：{prog_id}")
            return True
        except Exception as exc:
            if log:
                log(f"COM 转换失败（{prog_id}）：{exc}")
            continue
        finally:
            try:
                if app is not None:
                    app.Quit()
            except Exception:
                pass
    return False


def try_com_convert_back(src_docx: str, dst_doc: str, log=None) -> bool:
    """把 docx 转回 .doc（仅在 --use-com 且需要保持原格式时调用）。"""
    if os.name != "nt":
        return False
    try:
        import win32com.client  # type: ignore
    except Exception:
        return False

    for prog_id in ("KWPS.Application", "Word.Application"):
        app = None
        try:
            app = win32com.client.Dispatch(prog_id)
            app.Visible = False
            app.DisplayAlerts = 0
            doc = app.Documents.Open(os.path.abspath(src_docx), ReadOnly=True)
            doc.SaveAs2(os.path.abspath(dst_doc), FileFormat=0)   # 0 = .doc
            doc.Close(False)
            return True
        except Exception as exc:
            if log:
                log(f"转回 .doc 失败（{prog_id}）：{exc}")
            continue
        finally:
            try:
                if app is not None:
                    app.Quit()
            except Exception:
                pass
    return False
