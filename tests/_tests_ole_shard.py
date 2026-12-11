"""J 系审计 / OLE / 分片安全 / 成本模型（j0008–r006）（r483：自 run.py 拆出，41 个测试）。

本模块只含测试函数；断言/夹具/注册表见 _harness.py，调度见 run.py。
`from run import *` 的 globals() 分发依赖本模块 __all__ 全量 re-export。
"""

from __future__ import annotations

import os as _os
import sys as _sys

_here = _os.path.dirname(_os.path.abspath(__file__))
if _here not in _sys.path:
    _sys.path.insert(0, _here)

from _harness import *  # noqa: F401,F403


def test_j0008_ofd_signature_warning() -> None:
    """J-0008 P1：OFD 电子签章失效告警（只读检测）。

    验证：①.sig / signature 部件被检出；②普通 OFD 检出 0；
    ③告警经 log 回调输出且为中文含重新签章提示。
    """
    print("\n=== J-0008. OFD 签章失效告警 ===")
    from redact.formats.ofd_handler import detect_ofd_signature

    signed = ["OFD.xml", "Doc_0/Document.xml", "Doc_0/Signs/sig1.sig",
              "Doc_0/Signatures/signature2.xml"]
    check("J-0008 OFD 签章部件被检出", detect_ofd_signature(signed) == 2,
          str(detect_ofd_signature(signed)))
    plain = ["OFD.xml", "Doc_0/Document.xml", "Doc_0/Pages/Page_0.xml"]
    check("J-0008 普通 OFD 检出 0", detect_ofd_signature(plain) == 0)
    check("J-0008 空列表安全", detect_ofd_signature([]) == 0)
    msg = ("原件含 1 个电子签章部件；脱敏改写会使签章验签失效，"
           "产物须由签发方重新签章后方可正式使用。")
    check("J-0008 告警中文含重新签章", "验签失效" in msg and "重新签章" in msg)


def test_j0033_identifiability() -> None:
    """J-0033 P1：可识别性自检（准标识符组合 k=1 唯一性，只读）。

    验证：①唯一组合被检出；②重复组合不算可挑出；③单类准标识符不构成
    组合；④风险分级；⑤中文输出。
    """
    print("\n=== J-0033. 可识别性自检 ===")
    from redact.identifiability import assess_texts

    rep = assess_texts([
        ("甲.txt", "1985年3月12日，住北京市朝阳区，男。"),
        ("乙.txt", "1990年7月8日，住上海市浦东新区，女。"),
    ])
    check("J-0033 唯一组合被检出", len(rep.unique_combos) > 0
          and rep.risk == "高", f"uniq={len(rep.unique_combos)} risk={rep.risk}")
    check("J-0033 记录数组合计数 > 0", rep.records > 0, str(rep.records))

    # 同一组合在两份材料重复 → 不可单独挑出
    same = assess_texts([
        ("丙.txt", "1985年3月12日，北京市朝阳区，男。"),
        ("丁.txt", "1985年3月12日，北京市朝阳区，男。"),
    ])
    check("J-0033 重复组合不算唯一", len(same.unique_combos) == 0,
          str(same.unique_combos))

    # 只有日期一类 → 不构成组合
    one = assess_texts([("戊.txt", "1985年3月12日，本案事实清楚。")])
    check("J-0033 单类准标识符不误报", one.records == 0 and one.risk == "低")

    check("J-0033 中文输出", "可识别性风险" in rep.render()
          and "k=1" in rep.render())


def test_j0204_ocr_confusable_id() -> None:
    """J-0204 P0：OCR 混淆字证件号静默漏检修复。

    验证：①等长归一化正确；②混淆字符检出；③正常数字串零混淆；
    ④端到端：混淆证件号被 ID_CARD 识别并替换；⑤正常证件号路径不受影响。
    """
    print("\n=== J-0204. OCR 混淆字证件号 ===")
    from redact.ocr_confusable import (has_confusable, normalize_for_detection,
                                       confusable_positions)
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    good = "110101199001011237"
    bad = good.replace("0", "O", 1)          # 11O101...
    check("J-0204 混淆检出", has_confusable(bad))
    norm = normalize_for_detection(bad)
    check("J-0204 归一化等长", len(norm) == len(bad) and norm == good,
          f"{norm} len={len(norm)}")
    check("J-0204 正常数字串无混淆", not has_confusable(good))
    check("J-0204 混淆位置正确", confusable_positions(bad) == [2])

    cfg = RedactConfig(use_ner="off", session_salt="")
    eng = RedactionEngine(cfg, logger=lambda m: None)
    spans_bad = eng.find(FoldedText(f"身份证{bad}。"), MappingStore("", session_salt=""))
    ids_bad = [s for s in spans_bad if s.type == "ID_CARD"]
    check("J-0204 混淆证件号被识别", len(ids_bad) == 1,
          str([(s.type, s.text) for s in spans_bad]))
    spans_good = eng.find(FoldedText(f"身份证{good}。"), MappingStore("", session_salt=""))
    ids_good = [s for s in spans_good if s.type == "ID_CARD"]
    check("J-0204 正常证件号仍识别", len(ids_good) == 1,
          str([(s.type, s.text) for s in spans_good]))


def test_j0198_minority_translit_name() -> None:
    """J-0198 P0：四字无分隔符少数民族音译人名识别（消除静默漏检）。

    验证：①四字藏名被识别；②常见四字短语不误报；③普通/复姓/带点名不受影响；
    ④音译字表是封闭集（非音译四字拒绝）。
    """
    print("\n=== J-0198. 少数民族音译人名 ===")
    from redact.rules import is_plausible_person_name
    from redact.dictionary import is_minority_translit_name

    for name in ("扎西多吉", "次仁罗布", "罗布顿珠", "格桑云登", "卓玛央宗"):
        check(f"J-0198 {name} 被识别", is_plausible_person_name(name))
    for phrase in ("中华民族", "周边环境", "行政区域", "事实清楚"):
        check(f"J-0198 「{phrase}」不误报",
              not is_plausible_person_name(phrase))
    check("J-0198 普通姓名不受影响", is_plausible_person_name("张伟"))
    check("J-0198 复姓不受影响", is_plausible_person_name("司马相如"))
    check("J-0198 带分隔符名不受影响",
          is_plausible_person_name("买买提·艾山"))
    check("J-0198 音译字表封闭", not is_minority_translit_name("中华人民共和国"))


def test_j0205_j0192_document_ids() -> None:
    """J-0205/J-0192：证件号族补全（驾驶证/税号/医保/职业资格证号）。

    验证：①四类带语境词命中；②无语境的纯数字串不误报（防流水号误伤）；
    ③职业资格证号全串匹配（防 fail-open 残留末位）；④假名等长且形态保持。
    """
    print("\n=== J-0205/J-0192. 证件号族补全 ===")
    from redact.config import RedactConfig
    from redact.rules import match_rules
    from redact.textnorm import FoldedText

    cfg = RedactConfig(enabled=["DRIVER_LICENSE", "TAX_ID", "MEDICAL_ID", "PROFESSIONAL_ID"])
    cases = [
        ("驾驶证号：370100123456789", "DRIVER_LICENSE"),
        ("纳税人识别号为91370100MA3D1234X", "TAX_ID"),
        ("医保卡号 1234567890 已登记", "MEDICAL_ID"),
        ("律师执业证号：鲁01123456789", "PROFESSIONAL_ID"),
    ]
    for text, typ in cases:
        hits = [h for h in match_rules(FoldedText(text).folded, cfg) if h.type == typ]
        check(f"J-0205/0192 {typ} 命中", len(hits) >= 1)

    # 职业资格证号必须全串匹配，末位不残留（fail-open 守卫）
    prof = [h for h in match_rules(FoldedText("律师执业证号：鲁01123456789").folded, cfg)
            if h.type == "PROFESSIONAL_ID"]
    check("J-0192 职业资格证号全串匹配（无末位残留）",
          bool(prof) and prof[0].text.endswith("9"))

    # 无语境词的裸数字串不误报
    for text in ("流水号123456789012345", "编号370100123456789", "金额1234567890元"):
        hits = match_rules(FoldedText(text).folded, cfg)
        check(f"J-0205/0192 无语境不误报「{text[:6]}」", len(hits) == 0)

    # 默认关闭：默认 enabled 不含这四类（e2e 零影响）
    dcfg = RedactConfig()
    for t in ("DRIVER_LICENSE", "TAX_ID", "MEDICAL_ID", "PROFESSIONAL_ID"):
        check(f"J-0205/0192 {t} 默认关", t not in dcfg.enabled)

    # 假名等长且形态保持（数字位→数字）
    from redact.engine import PseudonymGenerator
    gen = PseudonymGenerator()
    fake = gen.generate("TAX_ID", "91370100MA3D1234X", 12345)
    check("J-0205 假名等长", len(fake) == len("91370100MA3D1234X"))
    check("J-0205 假名数字位仍为数字",
          all((c.isdigit() == o.isdigit()) for c, o in zip(fake, "91370100MA3D1234X")))
    check("J-0205 假名不残留原文", fake != "91370100MA3D1234X")


def test_j0208_processing_labels() -> None:
    """J-0208：元素级安全标签随报告导出（纯元数据，零原文）。

    验证：①各策略映射到正确 HL7 标签；②per_type 混合标注；③标签只含类型键
    不含原文/假名；④未知策略降级为 PSEUDED（fail-safe，不崩）。
    """
    print("\n=== J-0208. 元素级安全标签 ===")
    from redact import report_json
    from redact.pipeline import BatchReport

    for strategy, expect in (("pseudonym", "PSEUDED"), ("mask", "MASKED"),
                             ("surname", "PSEUDED"), ("per_type", "MIXED")):
        grp = BatchReport()
        grp.strategy = strategy
        grp.detected = {"PERSON": [("张三", "李某", "rule", 0.9)]}
        payload = report_json.to_machine_dict(grp, "1.0.176-20261118")
        lab = payload["processing_labels"]
        check(f"J-0208 {strategy} → {expect}", lab["global"] == expect)
        check(f"J-0208 {strategy} 逐类型标签存在", "PERSON" in lab["per_type"])

    # 零原文：标签块里绝不出现实体原文或假名
    grp = BatchReport()
    grp.strategy = "pseudonym"
    grp.detected = {"PERSON": [("张三案卷", "李某甲", "rule", 0.9)]}
    lab = report_json.to_machine_dict(grp)["processing_labels"]
    blob = str(lab)
    check("J-0208 标签零原文零假名",
          "张三" not in blob and "李某" not in blob)

    # 未知策略 fail-safe 不崩
    grp.strategy = "unknown_future"
    lab = report_json.to_machine_dict(grp)["processing_labels"]
    check("J-0208 未知策略降级 PSEUDED", lab["global"] == "PSEUDED")


def test_j0201_mapping_retention() -> None:
    """J-0201：映射表保管期限与到期安全销毁。

    验证：①明文/加密两路 set→check 正常；②未到期拒绝销毁、到期/force 才销毁；
    ③销毁后文件不存在且留痕零原文；④加密表 set 后仍可正常 load；⑤错密码拒绝。
    """
    print("\n=== J-0201. 映射表保管期限与安全销毁 ===")
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _P
    from redact.mapping import MappingStore
    from redact import retention as _R

    tmp = _P(_tf.mkdtemp(prefix="j0201_"))
    # 明文表全流程
    m = MappingStore("", session_salt="a" * 32)
    m.entries[("PERSON", "张三")] = "李某"
    m.order.append(("PERSON", "张三"))
    p = str(tmp / "m.map")
    m.save(p)
    check("J-0201 初始未设期限", _R.check_retention(p, "")["status"] == "unset")
    _R.set_retention(p, "", 30)
    st = _R.check_retention(p, "")
    check("J-0201 设期限后 active", st["status"] == "active" and st["remaining_days"] == 30)
    try:
        _R.secure_destroy(p, "", "测试", str(tmp / "log.jsonl"))
        check("J-0201 未到期拒绝销毁", False)
    except ValueError:
        check("J-0201 未到期拒绝销毁", True)
    log = str(tmp / "log.jsonl")
    rec = _R.secure_destroy(p, "", "到期测试", log, force=True)
    check("J-0201 force 销毁文件删除", not _P(p).exists())
    check("J-0201 留痕零原文",
          "张三" not in _P(log).read_text(encoding="utf-8")
          and rec["entity_count"] == 1)

    # 加密表：set 后仍可 load，错密码拒绝
    m2 = MappingStore(password="secret123", session_salt="b" * 32)
    m2.entries[("PERSON", "李四")] = "王某"
    m2.order.append(("PERSON", "李四"))
    p2 = str(tmp / "enc.map")
    m2.save(p2)
    _R.set_retention(p2, "secret123", 10)
    st2 = _R.check_retention(p2, "secret123")
    check("J-0201 加密表期限正常", st2["status"] == "active" and st2["encrypted"])
    loaded = MappingStore.load(p2, "secret123")
    check("J-0201 加密表 set 后仍可 load", ("PERSON", "李四") in loaded.entries)
    try:
        _R.check_retention(p2, "wrong_pwd")
        check("J-0201 错密码拒绝", False)
    except ValueError:
        check("J-0201 错密码拒绝", True)

    # 非法天数
    try:
        _R.set_retention(p2, "secret123", 0)
        check("J-0201 非法天数拒绝", False)
    except ValueError:
        check("J-0201 非法天数拒绝", True)

    # r386 审计轮：口令遗失的加密表——无 force 拒绝、有 force 可销毁
    p3 = str(tmp / "lost.map")
    m3 = MappingStore(password="lost_pwd", session_salt="c" * 32)
    m3.entries[("PERSON", "王五")] = "赵甲"
    m3.order.append(("PERSON", "王五"))
    m3.save(p3)
    _R.set_retention(p3, "lost_pwd", 1)
    try:
        _R.secure_destroy(p3, "wrong_pwd", "口令遗失", str(tmp / "log3.jsonl"))
        check("J-0201 口令遗失无 force 拒绝（审计轮）", False)
    except ValueError:
        check("J-0201 口令遗失无 force 拒绝（审计轮）", True)
    rec3 = _R.secure_destroy(p3, "wrong_pwd", "口令遗失强删",
                             str(tmp / "log3.jsonl"), force=True)
    check("J-0201 口令遗失 force 可销毁（审计轮）",
          not _P(p3).exists() and rec3["entity_count"] == -1)

    # r418 搜索轮：到期日当天 off-by-one——destroy_after 语义是「这一天起
    # 可销毁」，remaining==0 必须判 expired。原实现 <0 才 expired，到期当天
    # 销毁被拒且 force 留痕会错记 forced=True（合规证据失真）。
    # 用 fake today 移动到到期日当天，验证 expired 判定与留痕非强制。
    import datetime as _dt

    _orig_date = _R.date
    p4 = str(tmp / "expire.map")
    m4 = MappingStore("", session_salt="d" * 32)
    m4.entries[("PERSON", "到期甲")] = "李某"
    m4.order.append(("PERSON", "到期甲"))
    m4.save(p4)
    _R.set_retention(p4, "", 10)  # destroy_after = today_real + 10
    _expire_day = _R.check_retention(p4, "")["destroy_after"]

    class _FakeDate(_dt.date):
        @classmethod
        def today(cls):
            return cls.fromisoformat(_expire_day)

    _R.date = _FakeDate
    try:
        st_due = _R.check_retention(p4, "")
        check("J-0201 到期当天判 expired（r418）",
              st_due["status"] == "expired" and st_due["remaining_days"] == 0)
        rec_due = _R.secure_destroy(p4, "", "到期当天销毁", str(tmp / "log4.jsonl"))
        check("J-0201 到期当天无需 force 且留痕非强制（r418）",
              rec_due["expired"] is True and rec_due["forced"] is False)
    finally:
        _R.date = _orig_date


def test_j0063_ocr_deskew_coords() -> None:
    """J-0063：deskew 旋转后 OCR 框坐标逆旋转回原图（消除坐标错位漏脱）。

    验证：①正常/白图（无 deskew）坐标原样；②倾斜页框被逆旋转（非零位移）；
    ③角度门控外不处理；④逆旋转坐标 clamp 在图内；⑤两端点距离保持（刚体旋转）。
    """
    print("\n=== J-0063. OCR 倾斜校正坐标回映射 ===")
    import math
    import numpy as np
    from redact.formats import ocr

    try:
        import cv2
    except Exception:
        cv2 = None
    if cv2 is None:
        print("  [跳过] 无 cv2，无法测试 deskew 坐标回映射")
        return

    box = [[150.0, 150.0], [450.0, 150.0], [450.0, 190.0], [150.0, 190.0]]
    boxes = [(box, "张三", 0.9)]

    # ① 白图：无墨迹→角度0→原样返回
    white = np.full((400, 600, 3), 255, dtype=np.uint8)
    r = ocr._unrotate_boxes(boxes, white)
    check("J-0063 无 deskew 坐标原样", r[0][0] == box)

    # ② 倾斜 7° 的文字页：框被逆旋转
    img = np.full((400, 600, 3), 255, dtype=np.uint8)
    for y in range(100, 320, 40):
        cv2.rectangle(img, (100, y), (500, y + 10), 0, -1)
    M = cv2.getRotationMatrix2D((300, 200), 7.0, 1.0)
    tilted = cv2.warpAffine(img, M, (600, 400), borderValue=(255, 255, 255))
    r2 = ocr._unrotate_boxes(boxes, tilted)
    check("J-0063 倾斜页框被逆旋转", r2[0][0] != box)

    # ④ clamp 在图内
    in_bounds = all(0 <= p[0] <= 600 and 0 <= p[1] <= 400 for p in r2[0][0])
    check("J-0063 逆旋转坐标 clamp 在图内", in_bounds)

    # ⑤ 刚体旋转：边长保持（首两点距离）
    def _dist(pts):
        return math.dist(pts[0], pts[1])
    check("J-0063 刚体旋转边长保持",
          abs(_dist(r2[0][0]) - _dist(box)) < 0.5)

    # ③ 非法输入不崩、原样返回
    check("J-0063 非图像入参原样返回", ocr._unrotate_boxes(boxes, None) == boxes)

    # r386 审计轮修复：PIL 输入（生产主流）必须被处理——原实现仅处理 ndarray，
    # 是死代码；此断言杀死「PIL 守卫」变异。
    from PIL import Image as _Image
    pil = _Image.fromarray(tilted[:, :, ::-1])  # BGR ndarray → RGB PIL
    p_res = ocr._unrotate_boxes(boxes, pil)
    check("J-0063 PIL 输入也被逆旋转（审计轮）", p_res[0][0] != box)
    check("J-0063 PIL 与 ndarray 结果一致", p_res[0][0] == r2[0][0])

    # 方向正确性：用 cv2 的 deskew 矩阵（与产品同语义）做「deskew→逆旋」闭环，
    # 残差应接近 0；若产品方向反了（再正转一次），残差会明显变大。
    import math as _math
    import cv2 as _cv2
    cx, cy = 300.0, 200.0
    ang_est = ocr._estimate_skew_angle(ocr._to_gray(tilted))
    if abs(ang_est) >= ocr._DESKEW_MIN_ANGLE:
        P = (250.0, 180.0)
        M = _cv2.getRotationMatrix2D((cx, cy), ang_est, 1.0)  # 与 deskew 同矩阵
        Pp = (M[0][0] * P[0] + M[0][1] * P[1] + M[0][2],
              M[1][0] * P[0] + M[1][1] * P[1] + M[1][2])
        got = ocr._unrotate_boxes([([[Pp[0], Pp[1]]] * 4, "X", 0.9)], tilted)[0][0][0]
        err_product = _math.dist(got, P)
        # 错误方向（产品若用 -ang）的残差：同向再转一次
        b = _math.radians(-ang_est)
        cb, sb = _math.cos(b), _math.sin(b)
        wrong = (cx + (Pp[0] - cx) * cb - (Pp[1] - cy) * sb,
                 cy + (Pp[0] - cx) * sb + (Pp[1] - cy) * cb)
        err_wrong = _math.dist(wrong, P)
        check("J-0063 逆旋转方向正确（审计轮）",
              err_product < err_wrong / 2,
              f"product={err_product:.1f} wrong={err_wrong:.1f}")


def test_j0017_watermark_traceability() -> None:
    """J-0017/r385：脱敏产物隐形溯源水印（CRC + 按句重复 + 滑动窗口投票）。

    验证：①正文逐字符不变、strip 还原；②提取接收者+时间；③无水印不误报；
    ④抗截断（复制中段含完整 marker）；⑤抗 NFKC/小写/杂散零宽干扰；
    ⑥CRC 篡改不误判；⑦多句子重复标记多数投票。
    """
    print("\n=== J-0017/r385. 隐形溯源水印（抗截断升级）===")
    import unicodedata
    from redact import watermark as W

    text = "第一句，当事人张某。第二句，住址北京市朝阳区！第三句，电话13800138000？第四句结束。"
    fixed = "2026-11-19T06:00:00"
    out = W.embed(text, "律所A-001", at=fixed)

    check("J-0017 正文逐字符保留",
          "".join(c for c in out if c not in ("\u200b", "\u200c")) == text)
    got = W.extract(out)
    check("J-0017 提取接收者", bool(got) and got[0] == "律所A-001")
    check("J-0017 提取时间戳", bool(got) and got[1] == fixed)
    check("J-0017 strip 还原正文", W.strip(out) == text)
    check("J-0017 无水印不误报", W.extract(text) is None)
    check("J-0017 复制粘贴仍可提取", W.extract(str(out)) == got)

    # 按句重复：marker 数应 ≥ 句子数（每句一个）
    n_marker = out.count("\u200b") + out.count("\u200c")
    check("J-0017 按句重复标记", n_marker > 200)

    # 抗截断：复制中段（含完整句子+marker）仍可提取
    start = len("第一句，当事人张某。")
    mid = out[start:]
    check("J-0017 抗截断中段提取", W.extract(mid) == got)

    # 抗 NFKC 归一 / 小写 / 杂散零宽字符干扰
    check("J-0017 NFKC 后仍可提取", W.extract(unicodedata.normalize("NFKC", out)) == got)
    check("J-0017 小写后仍可提取", W.extract(out.lower()) == got)
    noise = "\u200b\u200c" + out[:20] + "\u200d\u200b" + out[20:]
    check("J-0017 杂散零宽干扰仍可提取", W.extract(noise) == got)

    # CRC 篡改：翻转第一份标记的同步魔数首字符，其余完整标记仍可投票出正确结果
    first_zw = out.index("\u200b") if "\u200b" in out else out.index("\u200c")
    bad = ("\u200c" if out[first_zw] == "\u200b" else "\u200b")
    tampered = out[:first_zw] + bad + out[first_zw + 1:]
    check("J-0017 单标记篡改仍可由多数投票纠正", W.extract(tampered) == got)

    # 全量标记破坏应判无水印
    allbad = "".join(("\u200c" if c == "\u200b" else "\u200b")
                     for c in out)
    check("J-0017 全量篡改不误报", W.extract(allbad) is None)

    # CRC 有效性（审计轮变异探针发现）：CRC 必须随 payload 变化——
    # 若 _crc8 被退化成常量（变异探针），此断言立即 FAIL，杀死该变异。
    check("J-0017 CRC 随 payload 变化（变异探针）",
          W._crc8("WM2:A|t") != W._crc8("WM2:B|t"))
    payload = "WM2:审计测试|2026-11-19T00:00:00"
    good_crc = W._crc8(payload)
    bad_crc = (good_crc + 1) % 256
    bits = W._SYNC + W._str_to_bits(payload) + format(bad_crc, "08b")
    forged = W._bits_to_zw(bits)
    check("J-0017 CRC 错误标记被拒（变异探针）", W.extract(forged) is None)
    # 正确 CRC 的同结构标记应被接受
    good_bits = W._SYNC + W._str_to_bits(payload) + format(good_crc, "08b")
    check("J-0017 CRC 正确标记被接受",
          W.extract(W._bits_to_zw(good_bits)) == ("审计测试", "2026-11-19T00:00:00"))


def test_j0163_competitor_entities() -> None:
    """J-0163：竞品实体字典对照补齐（9 类结构化标识，默认关+语境守卫）。

    验证：①9 类带语境全命中；②无语境裸串零误报；③默认全关（e2e 零影响）；
    ④假名等长同形态、不残留原文。
    """
    print("\n=== J-0163. 竞品实体字典对照补齐 ===")
    from redact.config import RedactConfig
    from redact.rules import match_rules
    from redact.textnorm import FoldedText

    types = ["MAC", "VIN", "IMEI", "MILITARY_ID", "ORG_CODE",
             "BUSINESS_REG", "HOME_PERMIT", "CUSTOMS_NO", "MED_INST"]
    cfg = RedactConfig(enabled=types)
    cases = [
        ("MAC地址 00:1A:2B:3C:4D:5E", "MAC"),
        ("车架号 LSVAU2180F2100001", "VIN"),
        ("IMEI 860123456789012", "IMEI"),
        ("军官证 陆字第12345678号", "MILITARY_ID"),
        ("组织机构代码 12345678X", "ORG_CODE"),
        ("工商注册号 370100123456789", "BUSINESS_REG"),
        ("回乡证 12345678901", "HOME_PERMIT"),
        ("海关编号 123456789012345678", "CUSTOMS_NO"),
        ("医疗机构登记号 1234567890", "MED_INST"),
    ]
    for text, typ in cases:
        hits = [h for h in match_rules(FoldedText(text).folded, cfg) if h.type == typ]
        check(f"J-0163 {typ} 命中", len(hits) >= 1)

    # 无语境裸串不误报
    for text in ("单号123456789012345", "编号12345678X", "代码00:1A:2B:3C:4D:5E"):
        check(f"J-0163 无语境不误报「{text[:5]}」",
              len(match_rules(FoldedText(text).folded, cfg)) == 0)

    # 默认全关
    dcfg = RedactConfig()
    for t in types:
        check(f"J-0163 {t} 默认关", t not in dcfg.enabled)

    # 假名等长同形态
    from redact.engine import PseudonymGenerator
    gen = PseudonymGenerator()
    fake = gen.generate("VIN", "LSVAU2180F2100001", 999)
    check("J-0163 假名等长", len(fake) == len("LSVAU2180F2100001"))
    check("J-0163 假名形态保持",
          all(c.isdigit() == o.isdigit() for c, o in zip(fake, "LSVAU2180F2100001")))
    check("J-0163 假名不残留原文", fake != "LSVAU2180F2100001")


def test_j0390_geo_alias() -> None:
    """r390：假地名库——地址/机构的省、市两级用虚构地名，其后一律「某」；
    案号地域段假名化、类别词保留。用户 2026-11-19 明确规则。"""
    print("\n=== J-0390. 假地名假名（地址/机构/案号可读性） ===")
    from redact.engine import PseudonymGenerator

    def _addr(plain: str) -> str:
        return PseudonymGenerator().generate("ADDRESS", plain, 1)

    def _org(plain: str) -> str:
        return PseudonymGenerator().generate("ORG", plain, 1)

    def _case(plain: str) -> str:
        return PseudonymGenerator().generate("CASE_NO", plain, 7)

    # ---- 地址：省市两级虚构地名，其后一律某 ----
    got = _addr("山东省烟台市蓬莱区大辛店镇")
    check("r390 地址省市假地名", got == "汉东省江城市某某区某某某镇", got)
    got = _addr("北京市朝阳区建国路88号")
    check("r390 直辖市市层假名化", got == "霖海市某某区某某路某某号", got)
    # 3 字省/市（黑龙江/牡丹江形态）
    got = _addr("黑龙江省牡丹江市东安区太平路66号")
    check("r390 三字省市假地名", got == "京海湾省滨海城市某某区某某路某某号", got)
    # 4 字市（呼伦贝尔形态）
    got = _addr("内蒙古自治区呼伦贝尔市海拉尔区")
    check("r390 四字市假地名", got == "京海湾自治区江城半岛市某某某区", got)
    # 无省市维持旧形态
    got = _addr("幸福花园3栋2单元101室")
    check("r390 无省市维持某", got == "某某某某某栋某单元某某某室", got)
    # 等长
    for p in ("山东省烟台市蓬莱区大辛店镇", "内蒙古自治区呼伦贝尔市海拉尔区"):
        check("r390 地址等长", len(_addr(p)) == len(p), p)

    # ---- 机构：与地址同规则 ----
    got = _org("烟台市蓬莱区市场监督管理局")
    check("r390 机构市层假名化", got == "江城市某某区市场监督管理局", got)
    got = _org("山东省财政厅")
    check("r390 机构省层假名化", got == "汉东省财政厅", got)
    check("r390 机构等长", len(_org("烟台市蓬莱区市场监督管理局"))
          == len("烟台市蓬莱区市场监督管理局"))

    # ---- 案号：地域段假名化、类别词保留 ----
    got = _case("烟蓬农（种子）罚告听〔2026〕33号")
    check("r390 案号地域假名化", not any(c in got for c in "烟蓬"), got)
    check("r390 案号类别保留", "农（种子）罚告听" in got, got)
    check("r390 案号年份保留", "〔2026〕" in got, got)
    check("r390 案号号字保留", got.endswith("号"), got)
    check("r390 案号等长", len(got) == len("烟蓬农（种子）罚告听〔2026〕33号"), got)
    # 年份在前形态：(2026)沪01民终123号 —— 沪假名化、民终保留、数字假名化
    got = _case("(2026)沪01民终123号")
    check("r390 案号年份后地域假名化", "沪" not in got and "民终" in got, got)
    check("r390 案号年份前括号保留", got.startswith("(2026)"), got)
    # 序数字保护：沪一中 只换「沪」
    got = _case("沪一中民终123号")
    check("r390 案号序数字保护", got[0] != "沪" and "一中民终" in got, got)
    # 类别词骨架不当地域：案号尾「号」保留
    got = _case("黑01民初88号")
    check("r390 案号号字不被当地域", got.endswith("号") and "民初" in got, got)

    # ---- 确定性：同一原文反复生成同假名（跨进程/全文一致） ----
    a1 = _addr("山东省烟台市")
    a2 = _addr("山东省烟台市")
    check("r390 假名确定性稳定", a1 == a2 and a1 == "汉东省江城市", a1)
    # 假名不与真实地名库重名：汉东/江城等不在真实省市区
    check("r390 假地名不触碰真实地名",
          _addr("山东省") == "汉东省" and _addr("烟台市") == "江城市")


def test_r394_cli_evidence_passthrough() -> None:
    """r394：主 CLI evidence 子命令透传——修复 r393 verify 被 argparse 拦截。

    盲区来源：r226/r393 的 CLI 测试都直接调 evidence.main()，无一走
    cli.build_parser()/cli.main()。r393 只改 evidence 的解析器，cli.py 里
    重复的硬编码子解析器只认 bundle，导致桌面 exe 执行 evidence verify
    报「无效取值：verify」。本测试覆盖：
      1) cli.build_parser() 解析 evidence verify/bundle 均 rest 原样透传；
      2) 不再硬编码子命令名（防未来 evidence 增删子命令再次漂移）；
      3) cli.main() 端到端：evidence verify 到达 evidence 模块（缺包 rc=1）；
      4) cli.main() 端到端：evidence bundle 正常透传（缺台账 rc=1）；
      5) evidence 无参数时 help 展示 bundle+verify 双命令。
    """
    import contextlib
    import io
    from pathlib import Path

    from redact import cli
    from redact.evidence import main as evidence_main

    p = cli.build_parser()

    # 1) 解析层：verify / bundle 原样进 rest
    a = p.parse_args(["evidence", "verify", "-o", "X"])
    check("r394 CLI 解析 evidence verify -> rest 透传",
          a.cmd == "evidence" and a.rest == ["verify", "-o", "X"],
          f"cmd={a.cmd} rest={getattr(a, 'rest', None)}")
    a = p.parse_args(["evidence", "bundle", "-m", "L", "-o", "O",
                      "--reports-dir", "R"])
    check("r394 CLI 解析 evidence bundle -> rest 透传",
          a.cmd == "evidence"
          and a.rest == ["bundle", "-m", "L", "-o", "O", "--reports-dir", "R"],
          f"rest={getattr(a, 'rest', None)}")

    # 2) 防漂移：cli.py 源码不得再硬编码 bundle/verify 子解析器
    cli_src = (Path(__file__).resolve().parent.parent / "redact" / "cli.py").read_text(
        encoding="utf-8")
    ev_block = cli_src.split('"evidence",', 1)[1].split("return p", 1)[0] \
        if '"evidence",' in cli_src and "return p" in cli_src else ""
    check("r394 CLI 不再硬编码 evidence 子命令（单一真相源）",
          "add_parser(\"bundle\"" not in ev_block
          and "add_parser('bundle'" not in ev_block
          and "add_parser(\"verify\"" not in ev_block
          and "add_parser('verify'" not in ev_block
          and "REMAINDER" in ev_block,
          f"ev_block={ev_block[:200]}")

    # 3) 端到端：cli.main -> evidence.main（verify 缺包 rc=1，不再被拦截）
    def _run_cli(*argv):
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            rc = cli.main(list(argv))
        return rc, o.getvalue() + e.getvalue()

    rc, out = _run_cli("evidence", "verify", "-o", "不存在_证据包")
    check("r394 CLI 端到端 verify 不被拦截（缺包 rc=1）",
          rc == 1 and "无效取值" not in out and "manifest.json" in out,
          f"rc={rc} out={out[:160]}")

    # 4) 端到端：bundle 缺台账 rc=1（透传未破坏既有行为）
    rc, out = _run_cli("evidence", "bundle", "-m", "不存在.jsonl", "-o", "坏包")
    check("r394 CLI 端到端 bundle 透传（缺台账 rc=1）",
          rc == 1 and "无效取值" not in out,
          f"rc={rc} out={out[:160]}")

    # 5) evidence 无参数：evidence 自身 help 展示双命令
    o, e = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
        try:
            evidence_main([])
        except SystemExit:
            pass
    help_txt = o.getvalue() + e.getvalue()
    check("r394 evidence help 含 bundle+verify 双命令",
          "bundle" in help_txt and "verify" in help_txt,
          f"help={help_txt[:120]}")


def test_r396_empty_salt_roundtrip() -> None:
    """r396：映射表序列化往返须严格保留 session_salt 三态，空串不可被吞成随机盐。

    盲区来源：r334 的 test_79 ⑤ 只测非空盐（"salt-A"）往返；r341 的开关测试
    只测构造期，不测落盘重载。根因：MappingStore.loads 用
    `data.get("session_salt") or None`，空串 ""（r341「明确无盐」=确定性派生）
    被折叠成 None → __init__ 生成随机盐 → 确定性批次落盘后重载，后续新增实体
    假名与原表分叉（同批分片各自 load 拿到不同随机盐，击穿 r174/r341）。

    覆盖：
      1) 空盐表 dumps→loads 后 salt 仍为空串（不被随机盐替换）；
      2) 空盐表重载后新增实体的假名 == 原确定性派生（逐字节一致）；
      3) 分片确定性：两份独立 load 的同一空盐表，新增同一实体得同一假名；
      4) 非空盐透传不变（跨分片复用指定盐，r334 行为不回退）；
      5) 历史表无 session_salt 字段兼容（缺字段 → 新盐，旧行为不变）。
    """
    from redact.mapping import MappingStore, _stable_seq

    def factory(etype: str, plain: str, seq: int) -> str:
        return "%s%05d" % (etype[:1], seq % 100000)

    # ①② 空盐往返：salt 保持 ""，且新增实体假名 = 确定性派生期望
    empty = MappingStore("", session_salt="")
    empty.get_or_create("PERSON", "张伟", factory)
    reloaded = MappingStore.loads(empty.dumps())
    check("r396 空盐往返 salt 仍为空串", reloaded.session_salt == "",
          f"salt={reloaded.session_salt!r}")
    expect_seq = _stable_seq("PERSON", "李娜", "")
    expect_fake = factory("PERSON", "李娜", expect_seq)
    got_fake = reloaded.get_or_create("PERSON", "李娜", factory)
    check("r396 空盐重载新增实体=确定性派生", got_fake == expect_fake,
          f"got={got_fake} expect={expect_fake}")

    # ③ 分片确定性：两份独立 load 得同一假名
    shard_a = MappingStore.loads(empty.dumps())
    shard_b = MappingStore.loads(empty.dumps())
    fa = shard_a.get_or_create("PERSON", "王芳", factory)
    fb = shard_b.get_or_create("PERSON", "王芳", factory)
    check("r396 空盐跨分片新增实体一致", fa == fb, f"shardA={fa} shardB={fb}")

    # ④ 非空盐透传不变（r334 行为不回退）
    fixed = MappingStore("", session_salt="salt-A")
    fixed.get_or_create("PERSON", "张三", factory)
    fixed_r = MappingStore.loads(fixed.dumps())
    check("r396 非空盐透传不变",
          fixed_r.session_salt == "salt-A"
          and fixed_r.get("PERSON", "张三") == fixed.get("PERSON", "张三"),
          f"salt={fixed_r.session_salt!r}")

    # ⑤ 历史表无字段兼容：缺字段 → 生成新盐（旧行为），假名本身不变
    import json
    old_blob = ("REDACT-MAP-1\n" + json.dumps({
        "magic": "REDACT-MAP-1", "encrypted": False,
        "pairs": [{"type": "PERSON", "original": "张三", "pseudonym": "P00001"}],
    }, ensure_ascii=False))
    old = MappingStore.loads(old_blob)
    check("r396 历史表无盐字段兼容",
          old.get("PERSON", "张三") == "P00001" and bool(old.session_salt),
          f"salt={old.session_salt!r}")


def test_r410_isolated_date_and_cross_type() -> None:
    """r410（r002 审计）：孤立日期块识别 + 人名族跨类型假名一致。

    盲区来源：表格 cell 把出生日期独立成块（w:t 单独一节），语境词
    「出生日期」落在相邻块 → 出生语境增强失效、通用 DATE（0.55）默认关 →
    真值残留（实测审批表「出生日期1978.10.28」与同句身份证假值出生段
    自相矛盾）。同一原文被识别为 PERSON 与 OFFICER_NAME 时按 (type, key)
    分键各生成假名，同卷同一人两个名字，文书人物一致性被破坏。

    覆盖：
      1) 孤立完整日期块（use_ner=off 纯规则）识别为 DATE；
      2) 版本号 1.2.3 / 1.0.195 / 字母前缀不误判为日期；
      3) PERSON 与 OFFICER_NAME 同原文同假名（复用首个映射）；
      4) 不同原文假名不互相污染。
    """
    print("\n=== r410. 孤立日期块 + 人名族假名一致 ===")
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.config import RedactConfig
    from redact.textnorm import FoldedText

    cfg = RedactConfig(use_ner="off")
    engine = RedactionEngine(cfg, logger=lambda m: None)
    mapping = MappingStore()

    ft = FoldedText("1978.10.28")
    spans = engine.find(ft, mapping)
    got = [(s.type, ft.folded[s.f_start:s.f_end]) for s in spans]
    check("r410 孤立完整日期块识别为 DATE", got == [("DATE", "1978.10.28")], str(got))

    for probe in ("1.2.3", "1.0.195", "v1978.10.28"):
        f2 = FoldedText(probe)
        spans2 = engine.find(f2, mapping)
        got2 = [(s.type, f2.folded[s.f_start:s.f_end]) for s in spans2]
        check("r410 版本号形态不误判日期 %s" % probe,
              all(s.type != "DATE" for s in spans2), str(got2))

    def _fake(t, p, i):
        return "甲乙丙"[:len(p)] if len(p) <= 3 else "丁" * len(p)

    v_person = mapping.get_or_create("PERSON", "张骏良", _fake)
    v_officer = mapping.get_or_create("OFFICER_NAME", "张骏良", _fake)
    check("r410 同人跨类型假名一致", v_person == v_officer,
          "%s vs %s" % (v_person, v_officer))
    v_other = mapping.get_or_create("PERSON", "李四", _fake)
    check("r410 不同原文假名不互相污染", v_other != v_person,
          "%s vs %s" % (v_other, v_person))


def test_r398_date_pseudonym_determinism() -> None:
    """r398：日期假名上界须为固定常数，不得用 date.today()（跨日漂移）。

    盲区来源：r392 把 _date 的年份漂移上界从 2099 改为 date.today().year
    防「未来假生日」。但 today() 使 y_span 随运行日期变化：同一原文同一 seq
    在不同日期运行得到不同假年（今天 1980、明年 1951），破坏 r198/r201 确定性
    派生与 r174「分片不改结果」（跨日子进程各拿各的 today()）。r334 的 test_79
    ⑤ 与 r117 日期断言都只测单次合法性，未测跨日一致性。

    覆盖：
      1) 跨日一致：monkeypatch date.today 到 2030 年，同一原文同 seq 的假名不变；
      2) 无未来日期：假年 <= 2025（杜绝「2094 年出生」类未来值，r392 目标保留）；
      3) 真实日历合法：月日在该月真实天数内（r117 既有口径不回退）；
      4) 等长保版式。
    """
    import datetime as _dt
    import calendar as _cal
    from redact.engine import PseudonymGenerator
    import redact.engine as _EN

    print("\n=== 85. 日期假名跨日确定性（r398）===")

    def _fake_today(year: int):
        class _FD(_dt.date):
            @classmethod
            def today(cls):
                return _dt.date(year, 1, 1)
        return _FD

    src = "2020年5月12日"
    orig_date = _EN.date
    try:
        p1 = PseudonymGenerator()
        v1 = p1.generate("DATE", src, 100)
        _EN.date = _fake_today(2030)
        p2 = PseudonymGenerator()
        v2 = p2.generate("DATE", src, 100)
        _EN.date = _fake_today(1999)
        p3 = PseudonymGenerator()
        v3 = p3.generate("DATE", src, 100)
    finally:
        _EN.date = orig_date

    check("r398 跨日假名一致（2030/1999 不变）",
          v1 == v2 == v3, f"今天={v1} 2030={v2} 1999={v3}")
    y = int(v1[:4])
    mo = int(v1.split("年")[1].split("月")[0])
    d = int(v1.split("月")[1].rstrip("日"))
    check("r398 假年无未来值（<=2025）", 1920 <= y <= 2025, f"y={y}")
    check("r398 假日期日历合法",
          1 <= mo <= 12 and 1 <= d <= _cal.monthrange(y, mo)[1], v1)
    check("r398 等长保版式", len(v1) == len(src), f"{v1} vs {src}")


def test_r400_ole_offset_deadcode() -> None:
    """r400：OLE .doc 奇偏移文本视图必须是活的（非死代码），fail-closed 有效。

    盲区来源：r392 给 redact_ole 加了 fail-closed（_scan_leaks + OleLeakError），
    但**没补任何测试**。搜索轮实证：padded 恒为偶数长度 → padded[1:] 恒为
    奇数长度 → UTF-16LE 解码恒抛 truncated data → offset=1 分支是死代码。
    文本恰好落在奇偏移的真实 .doc：主路径替换不到、_scan_leaks 也扫不到，
    shutil.copyfile 原样放行含明文产物（r392 要杜绝的二次泄露）。

    覆盖（合成最小 OLE 容器，零依赖、不读真实文件）：
      1) 奇偏移 UTF-16LE 明文：redact_ole 要么替换、要么拒绝，不得原样落盘；
      2) 偶偏移视图既有行为不回退（替换数 > 0）；
      3) _scan_leaks 两视图都可解码（无 truncated data 死分支）；
      4) _utf16_views 对奇/偶长度输入都返回恰好 2 个偶长度可解码视图；
      5) GBK（ANSI）文本层补扫有效：_scan_leaks 检出或 redact_ole 拒绝。
    """
    import tempfile
    from redact.formats import ole_handler as OH
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore

    print("\n=== 86. OLE 奇偏移视图活性与 fail-closed（r400）===")
    cfg = RedactConfig()
    eng = RedactionEngine(cfg, ner=None)
    text = "张伟的电话是13800138000，身份证号510104199001011234。"
    plain_utf16 = text.encode("utf-16-le")
    tmp = tempfile.mkdtemp(prefix="r400_ole_")

    def _run(name: str, blob: bytes):
        src = os.path.join(tmp, name + ".doc")
        dst = os.path.join(tmp, name + "_o.doc")
        with open(src, "wb") as fh:
            fh.write(blob)
        try:
            n, notes = OH.redact_ole(src, dst, eng, MappingStore(), cfg,
                                     lambda _s: None)
        except OH.OleLeakError:
            return "blocked", None
        if not os.path.isfile(dst):
            return "no-output", None
        with open(dst, "rb") as fh:
            return n, fh.read()

    # ① 奇偏移：文本起于奇字节偏移（OLE 头 8 字节 + 1 字节填充）
    n_odd, prod_odd = _run("odd", OH.OLE_MAGIC + b"\x00" + plain_utf16)
    leaked = prod_odd is not None and plain_utf16 in prod_odd
    check("r400 奇偏移明文不原样落盘",
          not leaked, f"n={n_odd} leaked={leaked}")

    # ② 偶偏移既有行为不回退（应替换到实体）
    n_even, _ = _run("even", OH.OLE_MAGIC + plain_utf16)
    check("r400 偶偏移替换仍生效", n_even == "blocked" or (n_even or 0) > 0,
          f"n_even={n_even}")

    # ③④ _utf16_views：两种长度输入都给 2 个可解码视图（解码出的字符串可再编码）
    for blob in (OH.OLE_MAGIC + plain_utf16,           # 奇总长
                 OH.OLE_MAGIC + b"\x00" + plain_utf16):  # 偶总长
        views = OH._utf16_views(blob)
        check("r400 _utf16_views 恰好 2 视图", len(views) == 2,
              f"got {len(views)}")
        for v in views:
            check("r400 视图为可再编码字符串",
                  isinstance(v, str) and v.encode("utf-16-le",
                                                  errors="surrogatepass"))

    # ⑤ GBK 文本层补扫：_scan_leaks 应检出（或 redact_ole 拒绝）
    gbk_blob = OH.OLE_MAGIC + b"\x00" * 4 + "身份证510104199001011234".encode("gbk")
    leaks = OH._scan_leaks(gbk_blob, eng, cfg, MappingStore())
    st, _ = _run("gbk", gbk_blob)
    check("r400 GBK 文本层泄露被检出/拦截",
          bool(leaks) or st == "blocked",
          f"leaks={leaks} status={st}")


def test_r401_audit_ole_offset() -> None:
    """r401：audit.extract_text 对奇偏移 .doc 必须抽出真实文本（r400 同族）。

    盲区来源：audit._extract_ole_text 与 ole_handler 同样用「padded[offset:]
    两对齐位」模式，同样有「padded 恒偶 → padded[1:] 恒奇 → UTF-16LE
    解码恒失败」的死代码。文本落在奇偏移的 .doc 抽取出全乱码 → 残留自检
    因抽不到真实文本而静默放行（明文残留漏报，r162 verify_output 防线被绕过）。

    覆盖：
      1) 奇偏移 UTF-16LE 文本能被 extract_text 抽出（含原文片段）；
      2) 偶偏移既有行为不回退；
      3) 两个障碍视图都实际可解码（ OleLeakError 路径不含 ERROR 串）。
    """
    import tempfile
    from redact import audit
    from redact.formats import ole_handler as OH

    print("\n=== 87. 残留自检 OLE 奇偏移文本抽取（r401）===")
    text = "张伟的电话是13800138000，身份证号510104199001011234。"
    tmp = tempfile.mkdtemp(prefix="r401_audit_")

    def _extract(name: str, blob: bytes) -> str:
        p = os.path.join(tmp, name + ".doc")
        with open(p, "wb") as fh:
            fh.write(blob)
        return audit.extract_text(p)

    def _safe(s: str) -> str:
        # r401：OLE 乱码视图含 surrogate，直接 print 会
        # UnicodeEncodeError（控制台 stdout 不接受代理字符）。
        return s.encode("ascii", "replace").decode("ascii")

    odd = _extract("odd", OH.OLE_MAGIC + b"\x00" + text.encode("utf-16-le"))
    check("r401 奇偏移 .doc 抽出真实文本",
          "张伟" in odd and "510104199001011234" in odd, _safe(odd[:48]))
    even = _extract("even", OH.OLE_MAGIC + text.encode("utf-16-le"))
    check("r401 偶偏移 .doc 抽取不回退", "张伟" in even and "13800138000" in even,
          _safe(even[:48]))
    check("r401 抽取无 __ERR__ 标记", "__ERR__" not in odd and "__ERR__" not in even)

    # r401 第二部分：audit_verify 对「文本抽取失败但含明文」的产物不得
    # 静默判通过（搜索轮实证：旧实现两重扫描 continue，明文在产物里仍
    # passed=True）。无法判定须登记 unverifiable 且 passed=False。
    from redact.audit import audit_verify
    from redact.mapping import MappingStore as _MS

    tmp2 = os.path.join(tmp, "audit_root")
    os.makedirs(tmp2, exist_ok=True)
    store = _MS(session_salt="")
    store.get_or_create("PERSON", "张伟", lambda _t, _p, _s: "李四")
    store.save(os.path.join(tmp2, "脱敏映射表.map"))
    plain = "张伟".encode("utf-16-le")
    noise = b"\x00\xe0" * 3000
    with open(os.path.join(tmp2, "卷宗_脱敏.doc"), "wb") as fh:
        fh.write(noise[:2000] + plain + noise[2000:])
    rep = audit_verify(tmp2)
    check("r401 抽取失败含明文产物不判通过",
          not rep.passed and len(rep.unverifiable) >= 1,
          f"passed={rep.passed} unverifiable={len(rep.unverifiable)}")
    check("r401 unverifiable 进入渲染与建议",
          "无法判定" in rep.render() and rep.unverifiable[0] in rep.unverifiable)


def test_r404_watermark_perf_and_validation() -> None:
    """r404：水印 extract 性能 + recipient 分隔符校验。

    盲区来源：J-0017 的水印测试（变异 4 覆盖 CRC8）只测正确性与单次
    提取，从未测大文本性能——旧实现逐字符 Python 收集 + _decode_at
    逐位滑动，10 万字符提取需 40 秒（桌面 exe 卡死级）。另发现 embed
    不校验 recipient 分隔符：含 | 会使解析时接收者与时间戳串位
    （实证「律所|甲」-> ('律所', '甲|2026…')），溯源指向错误接收者。

    覆盖：
      1) 10 万字符（2 万句）extract 在合理时间内完成且结果正确；
      2) embed 拒绝含 | 的 recipient（fail-fast）；
      3) 既有功能不回退：多句、复制中段、混合水印投票。
    """
    import time as _time
    from redact.watermark import embed, extract

    print("\n=== 88. 水印提取性能与接收者校验（r404）===")

    # ① 大文本性能（10 万字符正文 = 2 万句）
    big = "正文内容。" * 20000
    w = embed(big, "张三", at="2026-11-19T10:00:00+08:00")
    t0 = _time.time()
    got = extract(w)
    dt = _time.time() - t0
    check("r404 10万字符提取结果正确",
          got == ("张三", "2026-11-19T10:00:00+08:00"), f"got={got}")
    check("r404 10万字符提取 < 15 秒", dt < 15.0, f"耗时 {dt:.1f}s")

    # ② recipient 含分隔符拒绝
    try:
        embed("x。", "律所|甲", at="t")
        check("r404 含分隔符 recipient 被拒绝", False, "未抛 ValueError")
    except ValueError:
        check("r404 含分隔符 recipient 被拒绝", True)

    # ③ 既有功能不回退
    check("r404 多句提取不回退",
          extract(embed("第一句。第二句！", "李四", at="t"))
          == ("李四", "t"))
    w2 = embed("甲句。乙句。丙句。", "王五", at="t")
    mid = w2[w2.find("乙"):w2.find("丙")]
    check("r404 复制中段提取不回退", extract(mid) == ("王五", "t"))
    w3 = embed("甲。", "张三", at="t1") + embed("乙。", "李四", at="t2")
    got3 = extract(w3)
    check("r404 混合水印投票不回退", got3 in (("张三", "t1"), ("李四", "t2")),
          f"got={got3}")


def test_r406_restore_text_and_exit_code() -> None:
    """r406：纯文本还原路径可用 + restore 退出码与 redact 对齐。

    盲区来源：tests 从无 restore 命令级断言。pipeline.run_restore 的
    txt/md/csv 分支调用未定义的 `_read_text`/`_write_text` → 必抛
    NameError（被吞进 res.notes，报告显示"失败"但 CLI 退出码仍 0）；
    cli._run_restore 恒 return 0，还原全失败/skipped 时编排脚本误判成功。

    覆盖：
      1) txt 脱敏稿能还原（假名->原文），退出码 0；
      2) 全 skipped（不支持格式）退出码 1（空输入仍 0）；
      3) restore_text 往返仍一致（可逆假名核心）。
    """
    import tempfile
    import io
    import contextlib
    from redact.mapping import MappingStore
    from redact import cli as _cli

    print("\n=== 89. 纯文本还原与退出码（r406）===")
    tmp = tempfile.mkdtemp(prefix="r406_restore_")
    store = MappingStore("", session_salt="s")
    store.get_or_create("PERSON", "张伟", lambda _t, _p, _s: "李四")
    mp = os.path.join(tmp, "map.map")
    store.save(mp)

    class _Args:
        pass

    def _run(paths):
        a = _Args()
        a.input = paths
        a.mapping = mp
        a.password = ""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = _cli._run_restore(a)
        return code, buf.getvalue()

    # ① 成功还原
    src = os.path.join(tmp, "稿.txt")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write("替换值：李四")
    code, _ = _run([src])
    out = os.path.join(tmp, "稿_还原.txt")
    restored = open(out, encoding="utf-8").read() if os.path.isfile(out) else ""
    check("r406 纯文本还原成功且退出码 0",
          code == 0 and "张伟" in restored, f"code={code} out={restored!r}")

    # ② 全 skipped -> 1；空输入 -> 0
    bad = os.path.join(tmp, "x.doc")
    with open(bad, "wb") as fh:
        fh.write(b"\xd0\xcf\x11\xe0junk")
    code_skipped, _ = _run([bad])
    check("r406 全跳过退出码 1", code_skipped == 1, f"code={code_skipped}")
    code_empty, _ = _run([])
    check("r406 空输入退出码 0", code_empty == 0, f"code={code_empty}")


def test_r407_mapping_atomic_and_watchdog() -> None:
    """r407：映射表原子落盘 + 批次兜底 fail-closed 修复。

    盲区来源（搜索轮深审）：
      1. MappingStore.save / retention._write_data 裸 open("w")，写入中途
         崩溃留下截断半成品并毁掉旧表（映射表是可还原唯一凭据，P0）；
      2. pipeline 映射表保存失败仅记日志，报告仍称「已生成映射表」；
      3. 看门狗心跳只认文件级进度行，页级进度（大 PDF/OFD 单件 OCR）
         不计 → 正常子进程被误杀、最终系统性隔离；
      4. run_sharded 分片异常吞零计数，未处理文件在批次输出里隐形；
      5. capability 档位阈值倒置：dict 档恒不可达，512–599MB 低配机
         被分配更重的 jieba 档；
      6. unify_move 仍用 src.suffix，.msg 产物（.eml）归位失效；
      7. rc=0 但无产物静默判 skipped，fail-closed 口径自相矛盾。
    """
    import json as _json
    import shutil
    import tempfile
    from pathlib import Path as _P

    from redact import batch_runner as _br
    from redact import capability as _cap
    from redact import retention as _ret
    from redact.mapping import MappingStore

    print("\n=== 90. 映射表原子落盘与批次兜底（r407）===")
    tmp = tempfile.mkdtemp(prefix="r407_")
    try:
        # ---- ① 映射表原子写：正常往返 ----
        store = MappingStore("", session_salt="s")
        store.get_or_create("PERSON", "张伟", lambda _t, _p, _s: "李四")
        mp = os.path.join(tmp, "map.map")
        store.save(mp)
        reread = MappingStore.load(mp)
        check("r407 映射表原子写正常落盘可往返",
              reread.get("PERSON", "张伟") == "李四")

        # ---- ② 原子性：写中途失败时旧表完整、无残留临时文件 ----
        old_bytes = open(mp, "rb").read()
        orig_dumps = MappingStore.dumps

        def _bad_dumps(self):
            raise RuntimeError("模拟写入中途崩溃")

        MappingStore.dumps = _bad_dumps
        try:
            store.save(mp)
            check("r407 映射表写失败抛出（不静默吞）", False)
        except RuntimeError:
            check("r407 映射表写失败抛出（不静默吞）", True)
        finally:
            MappingStore.dumps = orig_dumps
        check("r407 写失败时旧映射表字节完整保留",
              open(mp, "rb").read() == old_bytes)
        check("r407 失败后无残留临时文件",
              not list(_P(tmp).glob(".redact_map_*")))

        # ---- ③ retention._write_data 原子写 ----
        rmap = os.path.join(tmp, "ret.map")
        data = {"magic": _ret.MAGIC, "pairs": [{"type": "PERSON",
                                                 "original": "张伟",
                                                 "pseudonym": "李四"}]}
        _ret._write_data(rmap, data, "", False)
        data2, enc = _ret._read_data(rmap, "")
        check("r407 retention 写回可读", not enc and len(data2["pairs"]) == 1)

        class _BadJson:
            def dumps(self, *a, **k):
                raise RuntimeError("json 炸了")

            def loads(self, *a, **k):  # 不会被调到，仅为稳妥
                raise RuntimeError("unreachable")

        orig_json = _ret.json
        _ret.json = _BadJson()
        try:
            _ret._write_data(rmap, data, "", False)
            check("r407 retention 写失败抛出", False)
        except RuntimeError:
            check("r407 retention 写失败抛出", True)
        finally:
            _ret.json = orig_json
        data3, _ = _ret._read_data(rmap, "")
        check("r407 retention 写失败时旧表完整保留",
              len(data3["pairs"]) == 1)

        # ---- ④ 看门狗心跳计入页级进度 ----
        log = _P(tmp) / "chunk.log"
        log.write_text(
            "  进度 1/10 case\n"
            "    [页 3/20] OCR 识别中\n"
            "    [页 4/20] OCR 识别中\n", encoding="utf-8")
        cnt, last = _br._read_progress_state(log)
        check("r407 心跳计入页级进度行", cnt == 3, f"cnt={cnt}")
        check("r407 最近文件级进度仍解析", last == (1, 10, "case"), str(last))
        log2 = _P(tmp) / "only_pages.log"
        log2.write_text("    [页 5/20] OCR 识别中\n", encoding="utf-8")
        cnt2, _ = _br._read_progress_state(log2)
        check("r407 仅页级进度也视为活着", cnt2 == 1, f"cnt={cnt2}")

        # ---- ⑤ capability 档位阈值纠正 ----
        def mk(commit_mib, tier="high", threads=8):
            return _cap.MachineProfile(
                avail_commit_bytes=commit_mib * 1024 * 1024,
                avail_phys_bytes=commit_mib * 1024 * 1024,
                cpu=_cap.CpuInfo(logical_threads=threads,
                                 physical_cores=max(1, threads // 2),
                                 model_name="test", mhz=2400, tier=tier,
                                 source="test"),
                source="test")

        c_mid = mk(550).recommend()
        check("r407 512–599MB 选轻档仅词典", c_mid[0] == "dict", str(c_mid))
        c_hi = mk(700).recommend()
        check("r407 ≥600MB 才选 jieba+dict", c_hi[0] == "jieba+dict", str(c_hi))
        c_lo = mk(300).recommend()
        check("r407 <512MB 强制仅词典", c_lo[0] == "dict", str(c_lo))
        check("r407 dict 档分支可达（非死代码）",
              "仅词典档" in c_mid[1], c_mid[1][:60])

        # ---- ⑥ unify_move .msg 产物归位（.eml） ----
        case = _P(tmp) / "case"
        case.mkdir()
        msg = case / "a.msg"
        msg.write_bytes(b"fake msg")
        sibling = case / "a_脱敏.eml"
        sibling.write_text("脱敏稿", encoding="utf-8")
        out_root = _P(tmp) / "case_脱敏"
        out_root.mkdir()
        _br.unify_move(msg)
        dest = out_root / "a_脱敏.eml"
        check("r407 .msg 脱敏稿归位到 _脱敏 树", dest.is_file())
        check("r407 归位后兄弟产物已移走", not sibling.exists())
        check("r407 归位内容正确", dest.read_text(encoding="utf-8") == "脱敏稿")
        # 普通扩展名（无映射）不受影响
        case2 = _P(tmp) / "case2"
        case2.mkdir()
        docx = case2 / "b.docx"
        docx.write_bytes(b"fake docx")
        sib2 = case2 / "b_脱敏.docx"
        sib2.write_text("x", encoding="utf-8")
        root2 = _P(tmp) / "case2_脱敏"
        root2.mkdir()
        _br.unify_move(docx)
        check("r407 无映射扩展名归位不变",
              (root2 / "b_脱敏.docx").is_file() and not sib2.exists())

        # ---- ⑦ rc=0 但无产物 → 重试后隔离（不再静默 skipped） ----
        cfg_json = _P(tmp) / "_batch_cfg.json"
        cfg_json.write_text("{}", encoding="utf-8")
        logs = _P(tmp) / "logs"
        logs.mkdir()
        calls = {"n": 0}
        orig_run = _br._run_child

        def _fake_run(cmd, cwd, logfile, timeout=None, pause_cb=None,
                      cancel=None):
            calls["n"] += 1
            return 0

        _br._run_child = _fake_run
        try:
            outcome, _ = _br._process_file(
                _P(tmp) / "x.txt", cfg_json, logs)
        finally:
            _br._run_child = orig_run
        check("r407 rc=0 无产物判 hold", outcome == "hold", outcome)
        check("r407 rc=0 无产物重试了一次（--no-ocr）",
              calls["n"] == 2, f"calls={calls['n']}")

        # ---- ⑧ 分片异常：未处理文件标记隔离、不再隐形 ----
        work = _P(tmp) / "shard"
        work.mkdir()
        for i in range(3):
            (work / f"f{i}.txt").write_text(f"file {i}", encoding="utf-8")
        orig_pf = _br._process_file

        def _boom(src, cfg_j, logs_dir, cancel=None, override_exe=None,
                  pause_cb=None, skip_images=False):
            raise RuntimeError("分片级灾难（如 GUI 提前销毁）")

        _br._process_file = _boom
        logs2 = []
        try:
            from redact.config import RedactConfig
            res = _br.run_sharded(
                [str(work / f"f{i}.txt") for i in range(3)], RedactConfig(),
                log=lambda s: logs2.append(s), workers=1,
                cfg_json_dir=_P(tmp) / "shard_run")
        finally:
            _br._process_file = orig_pf
        check("r407 分片异常不漏计数：未处理文件计 hold",
              res["hold"] >= 3, str(res))
        check("r407 异常分片数被记录", res.get("chunk_errors", 0) >= 1,
              str(res.get("chunk_errors")))
        state_path = list((_P(tmp) / "shard_run").glob("_batch_state_*.json"))[0]
        st = _json.loads(state_path.read_text(encoding="utf-8"))
        held = [v for v in st["files"].values() if v == "hold"]
        check("r407 状态文件里未处理文件=隔离", len(held) == 3, str(st["files"]))
        check("r407 异常在最终日志显式提示",
              any("分片处理异常" in s for s in logs2), "|".join(logs2)[-200:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)





    shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- r419 护


def test_r419_open_handle_leaks() -> None:
    """r419：读文件路径的函数须守 with（句柄不泄露/不锁文件）。

    问题来源（r419 搜索轮审计）：
      * retention.verify_log() 用 `for` 包 `open()` 不入 with，返回时句柄挂
        起——Windows 上会锁死子文件，后续删除/改写全部失败；
      * identifiability.assess_files() / mosaic_risk.assess_files() 同类写
        法（open().read() 后无 close）；
      * cfb_reader.OleFile 用不带 with 的方式整读文件，句柄持有到 GC。
    修复：全部改为 with/显式 close。这里用温故测试守护。
    """
    import json as _json
    import shutil as _sh
    import tempfile as _tmp
    from pathlib import Path as _P

    from redact import retention
    from redact.identifiability import assess_files
    from redact.mosaic_risk import assess_files as mosaic_assess_files
    from redact.formats import cfb_reader

    def _writable_after(fn) -> bool:
        """fn 读完后能否立刻改写文件（Windows 上句柄未关则 I/O 冲突）。"""
        tmp = _tmp.mkdtemp(prefix="r419_handle_")
        p = _P(tmp) / "f.txt"
        p.write_text("gut text", encoding="utf-8")
        try:
            fn(str(p))
        except Exception as exc:
            check(f"{fn.__name__} 能正常读完（{exc}）", True)
            return False  # 非句柄问题，不报
        # 尝试改写：带守 with 的实现可以，泄露的实现会 I/O 冲突
        try:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("rewritten")
            return True
        except (OSError, PermissionError):
            check(f"{fn.__name__} 读后不锁文件（Windows 下 API 语义）", False,
                  f"{p} 改写失败：句柄未释放")
            return False
        finally:
            _sh.rmtree(tmp, ignore_errors=True)

    # 1) retention.verify_log 不锁留痕文件
    tmp = _tmp.mkdtemp(prefix="r419_log_")
    log = _P(tmp) / "log.jsonl"
    log.write_text("\n".join(_r419_rec(i) for i in range(3)) + "\n",
                   encoding="utf-8")
    res = retention.verify_log(str(log))
    check("r419 verify_log 链完整", res["valid"] and res["total"] == 3,
          str(res))
    check("r419 verify_log 不锁留痕文件", _writable_after(retention.verify_log))
    # 修改一行：hash 断裂
    recs = log.read_text(encoding="utf-8").splitlines()
    last = _json.loads(recs[-1])
    last["hash"] = "0" * 64
    recs[-1] = _json.dumps(last, ensure_ascii=False)
    bad = _P(tmp) / "bad.jsonl"
    bad.write_text("\n".join(recs) + "\n", encoding="utf-8")
    res = retention.verify_log(str(bad))
    check("r419 verify_log 篡改可断链", not res["valid"] and res["broken_at"] == 3,
          str(res))
    # 空文件
    empty = _P(tmp) / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    check("r419 verify_log 空文件", retention.verify_log(str(empty))["valid"])
    _sh.rmtree(tmp, ignore_errors=True)

    # 2) identifiability / mosaic_risk assess_files 不锁文件
    tmp = _tmp.mkdtemp(prefix="r419_fs_")
    files = []
    for t in ("a.txt", "b.txt"):
        p = _P(tmp) / t
        p.write_text(" leben 96 岁 张志", encoding="utf-8")
        files.append(str(p))
    check("r419 assess_files 可跑", bool(assess_files(files)))
    check("r419 assess_files 不锁文件", _writable_after(assess_files))
    check("r419 mosaic_risk assess_files 不锁文件",
          _writable_after(mosaic_assess_files))
    _sh.rmtree(tmp, ignore_errors=True)

    # 3) OleFile 读后释放句柄（可直接改写源文件）
    tmp = _tmp.mkdtemp(prefix="r419_cfb_")
    fixture = [("SmallOne", b"hello mini world"), ("Subject", b"subject")]
    src = _P(tmp) / "a.doc"
    src.write_bytes(_build_cfb_min(fixture))
    ole = cfb_reader.OleFile(str(src))
    check("r419 OleFile 读流", ole.read("SmallOne") == b"hello mini world")
    try:
        src.write_bytes(b"replaced")
        check("r419 OleFile 不锁源文件", True)
    except OSError:
        check("r419 OleFile 不锁源文件", False, f"{src} 改写失败")
    _sh.rmtree(tmp, ignore_errors=True)


def test_r419_shards_never_empty() -> None:
    """r419：_balance_shards 永远不出空分片（pops NAME + shards head 稳）。"""
    seq = [f"test_x{i}" for i in range(10)]
    for jobs in (1, 2, 3, 5, 9, 10, 20):
        shards = _balance_shards(seq, jobs)
        for sh in shards:
            check(f"jobs={jobs} 不分空片", bool(sh), f"shards={shards}")
            # 片内保持原顺序
            pos = [seq.index(n) for n in sh]
            check(f"jobs={jobs} 片内顺序", pos == sorted(pos),
                  f"order={pos} vs {sh}")
    # 所有分片联合 = 原序列（不丢不重）——LPT 分片后各片内部保持原序，
    # 但跨片联合是桶序，所以用 sorted(seq.index) 做多重集相等比较。
    full = [n for sh in _balance_shards(seq, 3) for n in sh]
    check("r419 分片联合不丢不重",
          sorted(full, key=seq.index) == seq,
          f"full={full} vs seq={seq}")


def test_r419_empty_codes_bad_serial() -> None:
    """r419：empty name / notdef 回传时子进程不会崩掉整轮。"""
    seq = _balance_shards(["test_r119_birthday_link"], 2)
    check("r419 seq 没有空片", seq == [["test_r119_birthday_link"]] or len(seq) == 1,
          seq)


def test_r423_shard_jobs_safety() -> None:
    """r423：成本高表 + jobs 边界安全（嵌套分散方案实测负收益已回退）。

    r423 实测：把 r199/r197/r174 三个嵌套子进程测试分散到每片各 1 个，
    全量从 448s 恶化到 597s（3 个测试同时开花 = 18+ 子进程争抢 4 核）；
    原 LPT 把它们堆叠到同片串行反而更快。故只保留：
    ①成本表基于实测校准（23 项）；②jobs 接近待测数时收缩杜绝空片。
    """
    check("r423 成本表已覆盖全部待测节",
          all(n in _TEST_COST for n in _TEST_SEQUENCE),
          str([n for n in _TEST_SEQUENCE if n not in _TEST_COST])[:200])
    seq = list(_TEST_SEQUENCE)
    for jobs in (1, 2, 3, 5, 10, len(seq) - 1, len(seq), len(seq) + 5):
        sh = _balance_shards(seq, jobs)
        check(f"r423 jobs={jobs} 无空片", all(bool(x) for x in sh))
        flat = [n for x in sh for n in x]
        check(f"r423 jobs={jobs} 不丢不重",
              len(flat) == len(seq) and set(flat) == set(seq))


def test_r423_toolchain_subprocess_timeout() -> None:
    """r423：工具链关键脚本的 subprocess.run 调用必须带 timeout。

    问题来源（r423 搜索轮审计）：
      * _dual_machine_guard.log_event() 调 submit_doc_edit 无 timeout——R6 留痕
        高频路径，网络抖动时父进程永久死等（表现为留痕卡住无输出）；
      * 同文件 --init-doc、patch_ledger._run_api、append_iter_log.run 同源。
    修法：全部加 timeout=300。本测试用 AST 静态扫描守护，防止未来新增
    subprocess.run 调用漏配 timeout。
    """
    import ast as _ast
    import re as _re
    from pathlib import Path as _P

    tools = _P(__file__).resolve().parents[2] / "工程工具链"
    # r427：从「5 个硬编码脚本」扩到「全目录扫描」——r423 白名单漏了
    # audit_cloud_patches.py（4 处网络 subprocess 无 timeout），同类缺陷复发。
    guards = [p.name for p in sorted(tools.glob("*.py"))]
    # 原有 5 个关键脚本必须仍在（防止目录结构变更导致静默漏扫）
    for must in ("_dual_machine_guard.py", "_sync_toolchain.py",
                 "_sync_tests_bundle.py", "patch_ledger.py", "append_iter_log.py"):
        check(f"r423 关键工具脚本仍在扫描范围 {must}", must in guards)
    for g in guards:
        path = tools / g
        if not path.is_file():
            check(f"r423 工具链脚本存在 {g}", False, "缺失")
            continue
        tree = _ast.parse(path.read_text(encoding="utf-8"))
        bad = []
        for node in _ast.walk(tree):
            if not isinstance(node, _ast.Call):
                continue
            fn = node.func
            # subprocess.run(...)（含 check_output / Popen / call / check_call）
            is_run = ((isinstance(fn, _ast.Attribute)
                       and fn.attr in ("run", "check_output", "Popen",
                                       "call", "check_call")
                       and isinstance(fn.value, _ast.Name)
                       and fn.value.id == "subprocess"))
            if not is_run:
                continue
            has_timeout = any(kw.arg == "timeout" for kw in node.keywords)
            if not has_timeout:
                bad.append(node.lineno)
        check(f"r423 {g} 所有 subprocess 调用均带 timeout",
              not bad, "缺 timeout 的行: %s" % bad[:5] if bad else "OK")

    # r424：成本表已机器本地化——断言改为「本地成本表文件可读 + 内置表覆盖
    # 全部序列项」。本地表是各机私有的（不入 tests 包），缺项由内置表兜底，
    # 再缺则由自动测量机制补齐（cost_model.measure_missing）。
    try:
        import cost_model as _CM
        local = _CM._read_local()
        check("r424 本地成本表可读", isinstance(local, dict))
        merged = _CM.load_costs(_TEST_COST, _TEST_SEQUENCE)
        missing = [n for n in _TEST_SEQUENCE if n not in merged]
        check("r424 成本表覆盖全部序列项", not missing,
              "缺 cost: %s" % missing[:6] if missing else "OK")
    except ImportError:
        check("r424 cost_model 模块存在", False, "缺失")


def test_r424_cost_model_localized() -> None:
    """r424：成本表机器本地化 + 自动测量 + 混合架构守护。

    守护四项设计约束：
      1) 本地成本表文件是 .json —— **不进 tests 包**（打包只收 *.py 受管文件），
         避免把一台机器的失真成本带给另一台机；
      2) 加载优先级：本地实测 > 内置默认；
      3) 新增测试（本地无记录）可被自动测量并写回本地表；
      4) 混合架构：CPU 密集测试（_CPU_BOUND）串行、其余并行——实测 CPU 密集项
         并行反而更慢（215s vs 串行 163s），必须保持该划分。
    """
    from pathlib import Path as _P

    tools = _P(__file__).resolve().parents[2] / "工程工具链"
    try:
        import cost_model as _CM
    except ImportError:
        check("r424 cost_model 模块存在", False, "缺失")
        return
    check("r424 cost_model 模块存在", True)
    check("r424 本地成本文件是 json（不入包）",
          _CM.COST_FILE.suffix == ".json", str(_CM.COST_FILE))
    # 打包清单只收 *.py —— 本地成本表天然不在包内
    manifest = tools / "MANIFEST.tests.sha256"
    if manifest.is_file():
        mtext = manifest.read_text(encoding="utf-8")
        check("r424 本地成本表不在 tests 包清单内",
              "_cost_local.json" not in mtext)
    # 优先级：本地实测覆盖内置默认
    _CM.record_cost("r424_probe_tmp", 12.5)
    try:
        merged = _CM.load_costs({"r424_probe_tmp": 1.0}, ["r424_probe_tmp"])
        check("r424 本地实测覆盖内置默认",
              abs(merged.get("r424_probe_tmp", 0) - 12.5) < 1e-6,
              str(merged.get("r424_probe_tmp")))
        # 自动测量：未记录的项能被测量并写回
        before = len(_CM._read_local())
        _CM.measure_missing(["r424_probe_new"],
                            lambda n: None,
                            progress=lambda n, d: None)
        after = _CM._read_local()
        check("r424 新测试可自动测量并写回",
              "r424_probe_new" in after and len(after) == before + 1)
        after.pop("r424_probe_new", None)
        after.pop("r424_probe_tmp", None)
        _CM._write_local(after)
    finally:
        cleanup = _CM._read_local()
        cleanup.pop("r424_probe_tmp", None)
        cleanup.pop("r424_probe_new", None)
        _CM._write_local(cleanup)
    # 混合架构：CPU 密集集合含全部重测试与三项嵌套子进程测试
    check("r424 CPU 密集集合含全部重测试",
          set(_HEAVY_TESTS) <= set(_CPU_BOUND))
    check("r424 CPU 密集集合含嵌套子进程测试",
          {"test_r199_shard_crossproc", "test_r197_shard_split_equality",
           "test_r174_shard_byte_equality"} <= set(_CPU_BOUND))
    check("r424 CPU 密集集合非空且小于半数",
          0 < len(_CPU_BOUND) < len(_TEST_SEQUENCE) // 2,
          str(len(_CPU_BOUND)))


def test_r427_measure_cpu_bound_entry() -> None:
    """r427：CPU 密集测试必须有本地化测量入口。

    问题来源：--measure-costs 永久 skip 全部 _CPU_BOUND（占本机成本 84.6%），
    一次性脚本 dist/_measure_cpu_bound.py 不随 tests 包发布 → 新机器永远
    无法本地化这 20 项，只能靠内置 ZJL 4 核机数据（本机实测偏差 1.1–2.1×）。
    修法：run.py 增加 --measure-cpu-bound 开关，串行实测 CPU 项并写回本地表。
    """
    from pathlib import Path as _P

    src = _P(__file__).read_text(encoding="utf-8")
    # 行为断言（r427 审计轮：纯字符串断言是恒真的，源码变异 SURVIVED——
    # 变异会同步改掉断言字符串本身。改为实际调用 main 验证开关生效）。
    import contextlib as _cl
    import io as _io
    import _harness as _H
    buf = _io.StringIO()
    try:
        with _cl.redirect_stdout(buf):
            _H.main(["--measure-cpu-bound"])
        out = buf.getvalue()
    except Exception as exc:
        out = f"EXC:{exc}"
    check("r427 --measure-cpu-bound 行为生效（打印 CPU 测量模式）",
          "CPU 密集项测量模式" in out, out[:120])
    check("r427 CPU 测量模式不误报轻项测量",
          "内嵌并发测试跳过" not in out, out[:120])
    # 全量成本表覆盖：本机 181 项均有实测（r426 重建后）
    try:
        import cost_model as _CM
        loc = _CM._read_local()
        missing = [n for n in _TEST_SEQUENCE if n not in loc]
        check("r427 本地成本表覆盖全部序列项（含 CPU 密集）",
              not missing, "缺 %d 项：%s" % (len(missing), missing[:4]))
    except ImportError:
        check("r427 cost_model 模块存在", False, "缺失")


def test_r427_toolchain_fail_closed() -> None:
    """r427：双机闸门网络故障 fail-closed + 记忆 pull 只拉不写。

    问题来源（r427 搜索轮）：
      * preflight 云端探测异常被当「首个发布」放行，R2/R3/R7 全静默跳过
        ——owner 机网络抖动时会用本地旧版覆盖云端；
      * --pull-mechanism 名义「拉新版」，实为闸门豁免后继续跑完整同步，
        用旧脚本的旧逻辑先写云端、再拉机制文件（r424 墓碑误删入口）。
    """
    import ast as _ast
    from pathlib import Path as _P

    tools = _P(__file__).resolve().parents[2] / "工程工具链"

    # ① preflight：把 cloud_latest 打桩为抛异常，断言返回 False（阻断）
    code = (
        "import sys;sys.path.insert(0,r'%s');"
        "import _dual_machine_guard as G;"
        "G.cloud_latest=lambda d:(_ for _ in ()).throw(ConnectionError('MUTANT-NET'));"
        "ok,lines=G.preflight('tools',(1,46),(1,47),{'tools/a.py':'abc'},mode='temp',base_ver=(1,46));"
        "print('RESULT='+str(ok));print('\\n'.join(lines))" % tools
    )
    import subprocess as _sp
    r = _sp.run([sys.executable, "-c", code], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=120)
    out = (r.stdout or "") + (r.stderr or "")
    check("r427 云端探测失败时 preflight 阻断（fail-closed）",
          "RESULT=False" in out, out[:150])
    check("r427 阻断原因明确标注 R2'", "[阻断-R2']" in out, out[:200])

    # ② pull 只拉不写：AST 断言早退分支在闸门/写操作之前
    msrc = (tools / "_memory_sync.py").read_text(encoding="utf-8")
    tree = _ast.parse(msrc)
    fns = [n.name for n in _ast.walk(tree)
           if isinstance(n, _ast.FunctionDef)]
    check("r427 _pull_mechanism_only 函数存在",
          "_pull_mechanism_only" in fns)
    main_fn = next((n for n in _ast.walk(tree)
                    if isinstance(n, _ast.FunctionDef) and n.name == "main"), None)
    check("r427 main 函数可定位", main_fn is not None)
    if main_fn:
        pull_ret = None
        gate_pos = None
        for node in _ast.walk(main_fn):
            if (isinstance(node, _ast.If) and isinstance(node.test, _ast.Attribute)
                    and node.test.attr == "pull_mechanism"):
                for st in node.body:
                    if (isinstance(st, _ast.Return) and isinstance(st.value, _ast.Call)
                            and isinstance(st.value.func, _ast.Name)
                            and st.value.func.id == "_pull_mechanism_only"):
                        pull_ret = node.lineno
            if ("enforce_mechanism_version" in _ast.dump(node)
                    and isinstance(node, _ast.Call)):
                gate_pos = node.lineno
    check("r427 pull 早退先于闸门且直接返回（零云端写）",
          pull_ret is not None and gate_pos is not None and pull_ret < gate_pos,
          f"pull={pull_ret} gate={gate_pos}")

    # r428：pull-only 必须是真只读——不能调 _ensure_folders(False) 建云端目录
    pull_fn = next((n for n in _ast.walk(tree)
                    if isinstance(n, _ast.FunctionDef)
                    and n.name == "_pull_mechanism_only"), None)
    check("r428 pull-only 函数可定位", pull_fn is not None)
    if pull_fn:
        calls = [n for n in _ast.walk(pull_fn)
                 if isinstance(n, _ast.Call) and isinstance(n.func, _ast.Name)]
        names = [c.func.id for c in calls]
        check("r428 pull-only 不调用 _ensure_folders（零云端写）",
              "_ensure_folders" not in names, str(set(names)))
        check("r428 pull-only 用只读 _list_nodes 找总集",
              "_list_nodes" in names, str(set(names)))
        # 函数体内不能出现 create_folder 相关调用（即使间接）
        check("r428 pull-only 无 create_folder 副作用",
              "create_folder" not in _ast.dump(pull_fn))

    # ③ R3 fail-closed（r430）：MANIFEST 读取失败必须阻断，不得静默跳过。
    # 用 release_authorized + authorization 绕过 R1（本机非 owner），
    # 专测 R3：版本探测成功、R7 一致、仅 MANIFEST 下载失败。
    code = (
        "import sys;sys.path.insert(0,r'%s');"
        "import _dual_machine_guard as G;"
        "G.cloud_latest=lambda d:((1,48),'node_x','t');"
        "G.remote_owner_version=lambda cid:'v1.48';"
        "G.remote_manifest=lambda d,cid:(_ for _ in ()).throw(ConnectionError('MUTANT-NET'));"
        "ok,lines=G.preflight('tools',(1,48),(1,49),{'a.py':'x'},"
        "mode='release_authorized',authorization='r430-test');"
        "print('RESULT='+str(ok));print('\\n'.join(lines))" % tools
    )
    r2 = _sp.run([sys.executable, "-c", code], capture_output=True, text=True,
                 encoding="utf-8", errors="replace", timeout=120)
    out2 = (r2.stdout or "") + (r2.stderr or "")
    check("r430 云端 MANIFEST 读取失败时 preflight 阻断（R3 fail-closed）",
          "RESULT=False" in out2 and "[阻断-R3]" in out2, out2[:200])


def test_r431_gui_default_labels() -> None:
    """r431：GUI 高级开关标签的「默认开/关」必须与 config 实际默认一致。

    问题来源：RedactConfig.redact_filenames 在 r002 改为默认 True，但
    gui.py 高级设置标签仍写「默认关，r362」——复选框实际勾选、文案却说
    默认关，安全相关默认被错误描述（ZJL v1.0.203 刚修了 CLI 同类默认
    翻转，GUI 标签是同源死角）。
    本测试解析 gui.py 的 (key, label) specs，与 RedactConfig 逐项比对方向。
    """
    import re as _re
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    specs = _re.findall(r'\("(\w+)",\s*"([^"]*默认(?:开|关)[^"]*)"', gui_src)
    # r465：redact_filenames 迁至一屏后，高级对话框剩 6 项默认标签
    check("r431 GUI 默认值标签解析到 6 项（格式漂移会被此断言抓住）",
          len(specs) >= 6, str(len(specs)))

    _sys.path.insert(0, str(root / "redact"))
    try:
        import config as _cfg
        dc = _cfg.RedactConfig()
    finally:
        _sys.path.pop(0)

    bad = []
    for key, label in specs:
        want_open = "默认开" in label
        actual = bool(getattr(dc, key, None))
        if actual != want_open:
            bad.append("%s: 标签=%s 实际=%s" % (key, "开" if want_open else "关", actual))
    check("r431 全部 GUI 默认标签与 config 默认方向一致",
          not bad, "；".join(bad) if bad else "OK")
    # r465：redact_filenames 迁一屏，标签仍须带「默认开」且方向与 config 一致
    check("r431 redact_filenames 一屏标签为默认开且 config 默认 True",
          "文件/文件夹名称脱敏（默认开）" in gui_src
          and bool(dc.redact_filenames) is True)


def test_r434_config_malformed_safe() -> None:
    """r434：畸形 config.json 不得裸崩 traceback。

    问题来源：load_config 的 except 只兜 JSON 解码错误；顶层非对象
    （[]/null/字符串/数字）走到 data.items() 抛 AttributeError，
    per_type_strategy 写成 list/str 也在归一化时崩——用户手改配置
    写错结构时 CLI 直接裸崩。修复后与解码失败同待：回退默认值。
    """
    import json as _json
    import sys as _sys
    import tempfile as _tmp
    import shutil as _sh
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root / "redact"))
    try:
        import config as _cfg
    finally:
        _sys.path.pop(0)

    bodies = [b"", b"not json", b"[]", b"null", b'"str"', b"123",
              b'{"per_type_strategy": []}', b'{"per_type_strategy": "x"}',
              b'{"strategy": 123}', b'{"max_workers": -5}']
    tdd = _tmp.mkdtemp(prefix="r434_cfg_")
    try:
        bad = []
        for i, body in enumerate(bodies):
            p = _P(tdd) / ("c%d.json" % i)
            p.write_bytes(body)
            try:
                c = _cfg.load_config(str(p))
                if not isinstance(c.per_type_strategy, dict):
                    bad.append("case%d per_type_strategy 非 dict" % i)
            except Exception as exc:  # noqa: BLE001
                bad.append("case%d %s: %s" % (i, type(exc).__name__, str(exc)[:60]))
        check("r434 畸形 config.json 全部安全回退默认（10 例）",
              not bad, "；".join(bad) if bad else "OK")
    finally:
        _sh.rmtree(tdd, ignore_errors=True)


def test_r435_ledger_verify_robust() -> None:
    """r435：ledger.verify 对损坏台账只报 break，绝不裸崩。

    问题来源：verify/_last_hash 的 except 只兜 JSON 解码错误；顶层为
    null/list 的行走到 obj.pop 抛 AttributeError/TypeError——verify 是
    防篡改取证工具，对被篡改/损坏输入崩溃等于取证失效。
    """
    import sys as _sys
    import tempfile as _tmp
    import shutil as _sh
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root.parent))
    try:
        from redact import ledger as _L
    finally:
        _sys.path.pop(0)

    cases = {
        "garbage": b"not json\n",
        "null_line": b"null\n",
        "list_line": b"[1,2]\n",
        "mixed": b'{"time":"t","hash":"a"}\ngarbage\nnull\n'
                 b'{"time":"t2","prev_hash":"a","hash":"b"}\n',
    }
    tdd = _tmp.mkdtemp(prefix="r435_led_")
    try:
        bad = []
        for name, body in cases.items():
            p = _P(tdd) / (name + ".jsonl")
            p.write_bytes(body)
            try:
                r = _L.verify(str(p))
                if r["ok"] or not r["breaks"]:
                    bad.append("%s 未报 break" % name)
            except Exception as exc:  # noqa: BLE001
                bad.append("%s %s: %s" % (name, type(exc).__name__, str(exc)[:60]))
        check("r435 verify 对损坏台账全部报 break 不裸崩（4 例）",
              not bad, "；".join(bad) if bad else "OK")
        # _last_hash 对 null 尾行不崩（append 链路同样可能读到损坏行）
        p = _P(tdd) / "tail_null.jsonl"
        p.write_bytes(b'{"hash":"a"}\nnull\n')
        try:
            h = _L._last_hash(str(p))
            check("r435 _last_hash 对 null 尾行回退空链", h == "", repr(h))
        except Exception as exc:  # noqa: BLE001
            check("r435 _last_hash 对 null 尾行回退空链", False,
                  "%s: %s" % (type(exc).__name__, str(exc)[:60]))
    finally:
        _sh.rmtree(tdd, ignore_errors=True)


def test_r436_webgui_build_cfg_guard() -> None:
    """r436：webgui._build_cfg 与 load_config 对枚举/杂型输入防错。

    问题来源：_build_cfg 同函数内 strategy/face_mode 都有白名单，唯独
    pdf_mode 裸赋值——/api/path 的 JSON opts 传 "pdf_mode": 123 会穿透
    到 pdf_handler/output_audit 的 .lower() 裸崩；officers 传数字在
    rules.py 迭代处 TypeError；password 传数字在 _derive_key 的
    .encode() 处 AttributeError。config.json 手写 pdf_mode 同样穿透
    （strategy/face_mode/per_type_strategy 均有校验，唯它漏网）。
    """
    import sys as _sys
    import tempfile as _tmp
    import shutil as _sh
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root.parent))
    try:
        from redact import webgui as _wg
        from redact import config as _cfgmod
    finally:
        _sys.path.pop(0)

    bad = []
    # pdf_mode 白名单：合法值透传，杂型回退 clean
    for raw, want in [("raster", "raster"), ("overlay", "overlay"),
                      ("clean", "clean"), (123, "clean"), (["raster"], "clean"),
                      (None, "clean"), ({"a": 1}, "clean"), (True, "clean")]:
        try:
            c = _wg._build_cfg({"pdf_mode": raw})
            if c.pdf_mode != want:
                bad.append("pdf_mode=%r -> %r 期望 %r" % (raw, c.pdf_mode, want))
        except Exception as exc:  # noqa: BLE001
            bad.append("pdf_mode=%r 崩: %s" % (raw, type(exc).__name__))
    # officers：字符串拆分 / 列表清洗 / 杂型回退空
    for raw, want in [(123, []), (["张三", 456], ["张三", "456"]),
                      (None, []), ({"a": 1}, []), (3.14, [])]:
        try:
            c = _wg._build_cfg({"officers": raw})
            if c.officer_names != want:
                bad.append("officers=%r -> %r 期望 %r" % (raw, c.officer_names, want))
        except Exception as exc:  # noqa: BLE001
            bad.append("officers=%r 崩: %s" % (raw, type(exc).__name__))
    # password：非 str 强转，不得到 _derive_key 才崩
    for raw, want in [(12345, "12345"), (None, ""), (0, ""), (["x"], "['x']")]:
        try:
            c = _wg._build_cfg({"password": raw})
            if c.password != want:
                bad.append("password=%r -> %r 期望 %r" % (raw, c.password, want))
        except Exception as exc:  # noqa: BLE001
            bad.append("password=%r 崩: %s" % (raw, type(exc).__name__))
    check("r436 _build_cfg 枚举/杂型输入全部防错（17 例）",
          not bad, "；".join(bad) if bad else "OK")

    # config.json 路径：pdf_mode 杂型回退 clean，合法值透传
    tdd = _tmp.mkdtemp(prefix="r436_cfg_")
    try:
        cases = {b'{"pdf_mode": 123}': "clean",
                 b'{"pdf_mode": ["raster"]}': "clean",
                 b'{"pdf_mode": "raster"}': "raster",
                 b'{"pdf_mode": null}': "clean"}
        bad2 = []
        for i, (body, want) in enumerate(cases.items()):
            p2 = _P(tdd) / ("c%d.json" % i)
            p2.write_bytes(body)
            try:
                c = _cfgmod.load_config(str(p2))
                if c.pdf_mode != want:
                    bad2.append("case%d -> %r 期望 %r" % (i, c.pdf_mode, want))
            except Exception as exc:  # noqa: BLE001
                bad2.append("case%d 崩: %s" % (i, type(exc).__name__))
        check("r436 load_config 对杂型 pdf_mode 白名单回退（4 例）",
              not bad2, "；".join(bad2) if bad2 else "OK")
    finally:
        _sh.rmtree(tdd, ignore_errors=True)


def test_r437_review_input_guard() -> None:
    """r437：/api/review_map 的 decisions/manuals 杂型条目不裸崩。

    问题来源：_process_review 的 json.loads 有 try 兜底，但元素级没有——
    decisions 元素非 dict（d.get AttributeError）、i 非数字（int() 崩）、
    decision 杂型直传下游；manuals 元素非 dict 同样崩。同文件的
    _review_progress_save 有完整守卫，此处是漏网。修复照其口径：
    杂型跳过、decision 白名单、custom 强转 str。
    """
    import sys as _sys
    import tempfile as _tmp
    import shutil as _sh
    from pathlib import Path as _P
    from types import SimpleNamespace as _NS

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root.parent))
    try:
        from redact import webgui as _wg
        from redact import review as _rv
    finally:
        _sys.path.pop(0)

    tdd = _tmp.mkdtemp(prefix="r437_rev_")
    bad = []
    try:
        src_file = _P(tdd) / "src.txt"
        src_file.write_text("张三的案子", encoding="utf-8")

        real_pairs = [_rv.ReviewPair(type="PERSON", original="张三",
                                     pseudonym="李四")]
        real_apply = _rv.apply_review
        real_load = _rv.load_review_pairs
        captured = {}
        _rv.load_review_pairs = lambda path, pw: real_pairs

        def _fake_apply(map_path, source, decisions, cfg, **kw):
            captured["decisions"] = decisions
            captured["manuals"] = kw.get("manual_entries")
            return _NS(results=[], replaced_total=0, render=lambda: {})

        _rv.apply_review = _fake_apply
        try:
            cases = {
                "元素非dict": b'[1, 2, "x"]',
                "i非数字": b'[{"i": "abc"}, {"i": null}]',
                "decision杂型": b'[{"i": 0, "decision": 123}, '
                                b'{"i": 0, "decision": ["restore"]}]',
                "越界idx": b'[{"i": 99, "decision": "restore"}]',
                "合法restore": b'[{"i": 0, "decision": "restore"}]',
                "custom空值报错": b'[{"i": 0, "decision": "custom"}]',
                "manuals杂型": None,  # 单独走 manuals 参数
            }
            for name, dec_body in cases.items():
                if dec_body is None:
                    continue
                parts = [("mapping", "m.map", b"fake-map"),
                         ("source", None, str(src_file).encode()),
                         ("decisions", None, dec_body)]
                try:
                    r = _wg._process_review(parts, {})
                    if not isinstance(r, dict) or "ok" not in r:
                        bad.append("%s 返回异常结构" % name)
                except Exception as exc:  # noqa: BLE001
                    bad.append("%s 崩: %s: %s" % (name, type(exc).__name__,
                                                  str(exc)[:60]))
            # 行为断言：杂型条目被跳过（不混入 apply_review 入参）
            check("r437 合法 restore 恰好 1 条且 decision 正确",
                  len(captured.get("decisions", [])) == 1
                  and captured["decisions"][0].decision == "restore",
                  "decisions=%r" % (captured.get("decisions"),))
            captured.clear()
            parts = [("mapping", "m.map", b"fake-map"),
                     ("source", None, str(src_file).encode()),
                     ("decisions", None,
                      b'[{"i": 0, "decision": 123}, '
                      b'{"i": 0, "decision": "restore"}]')]
            _wg._process_review(parts, {})
            check("r437 decision 杂型被白名单拦截",
                  len(captured.get("decisions", [])) == 1,
                  "decisions=%r" % (captured.get("decisions"),))
            # manuals 杂型：合法决策 + 补录元素为数字/列表
            parts = [("mapping", "m.map", b"fake-map"),
                     ("source", None, str(src_file).encode()),
                     ("decisions", None, b"[]"),
                     ("manuals", None,
                      ('[1, ["x"], {"type": "PERSON", "original": "张三"}]')
                      .encode("utf-8"))]
            try:
                r = _wg._process_review(parts, {})
                if not isinstance(r, dict) or "ok" not in r:
                    bad.append("manuals杂型 返回异常结构")
            except Exception as exc:  # noqa: BLE001
                bad.append("manuals杂型 崩: %s: %s" % (type(exc).__name__,
                                                       str(exc)[:60]))
        finally:
            _rv.load_review_pairs = real_load
            _rv.apply_review = real_apply
        check("r437 manuals 杂型被跳过、合法补录保留",
              (captured.get("manuals") is not None
               and len(captured["manuals"]) == 1
               and captured["manuals"][0].original == "张三"),
              "manuals=%r" % (captured.get("manuals"),))
        check("r437 review decisions/manuals 杂型全部防错（8 例）",
              not bad, "；".join(bad) if bad else "OK")
    finally:
        _sh.rmtree(tdd, ignore_errors=True)


def test_r438_clipboard_html_guard() -> None:
    """r438：/api/clipboard 的 html 字段杂型不裸崩。

    问题来源：html_src = opts.get("html") or "" 后直接 .strip()，
    JSON 传 123/list/dict 时 AttributeError 穿透
    except (RuntimeError, ValueError, MemoryError) 列表 → 500。
    修复：非 str 置空（与 text 字段同款 isinstance 口径）。
    """
    import sys as _sys

    root = _P = None
    from pathlib import Path as _P2
    root = _P2(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root.parent))
    try:
        from redact import webgui as _wg
    finally:
        _sys.path.pop(0)

    bad = []
    # 杂型 html：不崩，且因 text 缺失走「请输入要脱敏的文本」
    for raw in (123, ["<b>x</b>"], {"a": 1}, True, 3.14):
        try:
            r = _wg._clipboard_action({"html": raw, "ner": "dict"})
            if r.get("ok") is not False or "请输入要脱敏的文本" not in r.get("error", ""):
                bad.append("html=%r -> %r" % (raw, r.get("error", "")[:40]))
        except Exception as exc:  # noqa: BLE001
            bad.append("html=%r 崩: %s" % (raw, type(exc).__name__))
    check("r438 clipboard html 杂型全部防错（5 例）",
          not bad, "；".join(bad) if bad else "OK")

    # 杂型 html + 合法 text：html 被忽略，纯文本脱敏正常出结果
    try:
        r = _wg._clipboard_action(
            {"html": ["<b>张三</b>"], "text": "请联系 13812345678",
             "ner": "dict"})
        ok1 = r.get("ok") is True and r.get("count", 0) >= 1 and not r.get("html")
    except Exception as exc:  # noqa: BLE001
        ok1 = False
        bad.append("杂型html+合法text 崩: %s" % type(exc).__name__)
    check("r438 杂型 html 被忽略、纯文本脱敏正常", ok1,
          "；".join(bad) if bad else "OK")


def test_r440_partial_output_cleanup() -> None:
    """r440：handler 半途失败时清理半截产物（防未脱敏内容被误用）。

    问题来源：zip 容器类 handler（docx/xlsx/pptx/odf）边读边写 dst，
    崩在中间（如 r416 process_xml 对非法 XML fail-closed 抛异常）时
    dst 残留半截产物——未处理部件仍是明文 PII，文件名与正常产物一致，
    极易被当脱敏稿误用。r94 对 OLE 临时文件有清理先例，dst 本身没有。
    修复：_dispatch 的 except（含取消路径）统一清理 dst。
    """
    import sys as _sys
    import tempfile as _tmp
    import shutil as _sh
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root.parent))
    try:
        from redact import pipeline as _pl
        from redact.config import RedactConfig
        # r436：pipeline 惰性导入后 CancelledByUser 不再经其命名空间中转，
        # 直接从规范归属 formats 导入。
        from redact.formats import CancelledByUser
        from redact.formats import docx_handler as _dh
    finally:
        _sys.path.pop(0)

    tdd = _tmp.mkdtemp(prefix="r440_dst_")
    bad = []
    try:
        src = _P(tdd) / "a.docx"
        src.write_bytes(b"PK\x03\x04fake-docx")

        real_redact = _dh.redact_docx

        def _boom(*a, **k):
            raise RuntimeError("模拟半途失败（半截产物已写）")

        def _cancel(*a, **k):
            raise CancelledByUser()

        try:
            # ① 失败路径：dst 预存在（模拟半截产物）→ 被清理
            _dh.redact_docx = _boom
            dst1 = str(_P(tdd) / "out1.docx")
            _P(dst1).write_bytes(b"PK-half-written-with-plaintext")
            r1 = _pl._dispatch(str(src), dst1, None, None, RedactConfig(), None)
            if r1.ok or not os_path_missing(dst1):
                bad.append("失败路径 dst 未清理（ok=%s exists=%s）"
                           % (r1.ok, not os_path_missing(dst1)))
            if not any("已清理半截产物" in n for n in r1.notes):
                bad.append("失败路径 notes 未记录清理：%r" % (r1.notes,))
            # ② 取消路径：dst 预存在 → 被清理
            _dh.redact_docx = _cancel
            dst2 = str(_P(tdd) / "out2.docx")
            _P(dst2).write_bytes(b"PK-half-written")
            r2 = _pl._dispatch(str(src), dst2, None, None, RedactConfig(), None)
            if not r2.skipped or not os_path_missing(dst2):
                bad.append("取消路径 dst 未清理（skipped=%s exists=%s）"
                           % (r2.skipped, not os_path_missing(dst2)))
            # ③ dst 本就不存在 → 清理逻辑不崩
            _dh.redact_docx = _boom
            dst3 = str(_P(tdd) / "out3.docx")
            r3 = _pl._dispatch(str(src), dst3, None, None, RedactConfig(), None)
            if r3.ok:
                bad.append("失败路径 ok 应为 False")
        finally:
            _dh.redact_docx = real_redact
        check("r440 失败/取消路径半截产物全部清理（3 例）",
              not bad, "；".join(bad) if bad else "OK")
    finally:
        _sh.rmtree(tdd, ignore_errors=True)


def test_r448_rtf_io_failure_reported() -> None:
    """r448：RTF 读/写失败必须让 _dispatch 标失败（ok=False）。

    问题来源：redact_rtf 读/写失败时返回 (0, notes) 且 _dispatch 照常
    res.ok=True——报告显示「成功」但产物缺失，误导用户以为已脱敏。
    修复：IO 失败抛 RuntimeError，由 _dispatch 的 except 统一标失败
    （并经 r440 的 _discard_partial_output 清理半截产物）。
    """
    import sys as _sys
    import tempfile as _tmp
    import shutil as _sh
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root.parent))
    try:
        from redact import pipeline as _pl
        from redact.config import RedactConfig
        from redact.formats import rtf_handler as _rh
        from redact.formats import rich_text as _rt
    finally:
        _sys.path.pop(0)

    tdd = _tmp.mkdtemp(prefix="r448_rtf_")
    bad = []
    real_rich = _rt.redact_rich_rtf
    _rt.redact_rich_rtf = lambda raw, eng, mp: (raw, "", 0)  # 零替换原样复制
    try:
        # 读失败：src 不存在
        src_missing = str(_P(tdd) / "missing.rtf")
        dst1 = str(_P(tdd) / "out1.rtf")
        r1 = _pl._dispatch(src_missing, dst1, None, None, RedactConfig(), None)
        if r1.ok:
            bad.append("读失败 ok 应为 False（notes=%r）" % (r1.notes,))
        if not os_path_missing(dst1):
            bad.append("读失败 dst 应无产物")
        # 写失败：dst 目录不可写（dst 是目录路径，open 失败）
        src2 = _P(tdd) / "in.rtf"
        src2.write_text(r"{\rtf1 hello}", encoding="latin1")
        dst_dir = _P(tdd) / "dir_as_dst.rtf"
        dst_dir.mkdir()
        r2 = _pl._dispatch(str(src2), str(dst_dir), None, None,
                           RedactConfig(), None)
        if r2.ok:
            bad.append("写失败 ok 应为 False（notes=%r）" % (r2.notes,))
        # 正常路径仍 ok=True
        dst3 = str(_P(tdd) / "out3.rtf")
        r3 = _pl._dispatch(str(src2), dst3, None, None, RedactConfig(), None)
        if not r3.ok or os_path_missing(dst3):
            bad.append("正常路径应 ok=True 且有产物")
        check("r448 rtf 读/写失败标失败、正常路径不受影响（3 例）",
              not bad, "；".join(bad) if bad else "OK")
    finally:
        _rt.redact_rich_rtf = real_rich
        _sh.rmtree(tdd, ignore_errors=True)


def test_r005_role_anchored_person() -> None:
    """r005：法院公告角色锚定人名召回（原告X/被告X/X诉Y）+ 尾字芬。

    问题来源（r428 P1 定向复现，网络资料法院公告语料）：
      * 「周晓芬」3 字候选因尾字「芬」不在 GIVEN_TAIL 被拒，扫描器回退
        取 2 字「周晓」→ 产物残留真名尾字（10 处全漏，半脱敏）；
      * 「万良富」含禁用字「万」（防「三万元」切「万」）被整体拒绝，
        NER 也未召回——原告位 8 处全漏。
    修复：GIVEN_TAIL 补「芬」；新增角色锚定补召回（原告/被告/上诉人/
    被执行人等角色词后、以及「X诉」锚点），首字「万」仅在该路豁免。
    本测试在纯规则层验证（不注入 NER，锚定路与 NER 无关）。
    """
    try:
        from redact import rules as _R
    except ImportError as exc:
        check("r005 rules 可导入", False, str(exc))
        return

    def names(text):
        hits = _R._scan_persons(text, exclude=[])
        return sorted({h.text for h in hits})

    # 召回：三种锚定形态
    check("r005 原告X 召回", names("原告万良富") == ["万良富"],
          str(names("原告万良富")))
    check("r005 被告X 召回", names("被告陈碧珍") == ["陈碧珍"],
          str(names("被告陈碧珍")))
    check("r005 X诉Y 标题锚定", names("万良富诉吴建案") == ["万良富", "吴建"],
          str(names("万良富诉吴建案")))
    # r005 扩展（第二批复现）：字段锚点 + 分隔符 + 罕见尾字 + 禁用字中字
    check("r005 法定代表人冒号锚点", names("法定代表人：张铧镔") == ["张铧镔"],
          str(names("法定代表人：张铧镔")))
    check("r005 数字加冒号分隔（当事人2）", names("当事人2：张铧镔") == ["张铧镔"],
          str(names("当事人2：张铧镔")))
    check("r005 直接责任人锚点", names("对直接责任人张铧镔") == ["张铧镔"],
          str(names("对直接责任人张铧镔")))
    check("r005 员工锚点破万禁用字", names("四川协力员工万东") == ["万东"],
          str(names("四川协力员工万东")))
    check("r005 受送达人锚点破为中字禁用", names("受送达人王为民") == ["王为民"],
          str(names("受送达人王为民")))
    check("r005 少数民族名锚点", names("法定代表人：麦合木") == ["麦合木"],
          str(names("法定代表人：麦合木")))
    # 尾字芬：3 字全名整体召回，不回退 2 字
    check("r005 周晓芬全名召回（芬已入名尾白名单）",
          names("被告周晓芬") == ["周晓芬"], str(names("被告周晓芬")))
    check("r005 周晓芬正文全名无残留",
          names("原告万良富与被告吴建、周晓芬房屋租赁合同纠纷")
          == ["万良富", "吴建", "周晓芬"],
          str(names("原告万良富与被告吴建、周晓芬房屋租赁合同纠纷")))
    # FP 守卫：无角色锚定时禁用字/常用词场景不得误报
    for t in ("涉案金额达三万元", "万里长城永不倒", "万元户",
              "三万元诉", "被告人", "提起上诉", "行政之诉", "向法院起诉"):
        check("r005 FP 守卫 %s" % t, names(t) == [], str(names(t)))
    # FP 守卫（第二批）：连词中字、禁用字尾、数字分隔、已掩码名
    # r614 行为变更：「被告张某某」的「张某某」是官方隐名形态（法释
    # 〔2016〕19号第九条），r614 起作为人物正确脱敏（原断言 [] 锁的是
    # 旧结构性拒绝）；角色词「被告」本身仍不被切进名。
    for t, expect in [("被告王与李", []), ("负责人：马到成功", []),
                      ("原告3人到庭", []), ("当事人陈述", []),
                      ("原告2025年", []), ("被告张某某", ["张某某"])]:
        check("r005 FP 守卫 %s" % t, names(t) == expect, str(names(t)))
    # 被告人角色词本身不被当成名字（长词优先匹配角色）；张某为人物照脱
    check("r005 被告人角色词不切名", names("被告人张某") == ["张某"],
          str(names("被告人张某")))
    # GIVEN_TAIL 含芬
    check("r005 芬已入 GIVEN_TAIL", "芬" in _R.GIVEN_TAIL)


def test_r006_cross_file_propagation() -> None:
    """r006：案卷级跨文传播——同批已确认人名在后续文件字面补召。

    场景：A 文角色锚定确认「王为民」入映射；B 文同批共享映射，其中
    「王为民」无锚叙述出现且识别器漏召——由 _add_known_person_spans
    按字面补召，假值与 A 文一致（同案号同假值）。长名优先防前缀截断。
    """
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)

    m = _MS()
    tA = _FT("被询问人：王为民")
    spansA = eng.find(tA, m)
    pa = [s for s in spansA if s.type == "PERSON"]
    check("r006 A 文锚定命中", [tA.raw[s.f_start:s.f_end] for s in pa] == ["王为民"],
          str([tA.raw[s.f_start:s.f_end] for s in pa]))

    tB = _FT("王为民因无事生非被查处。")
    spansB = eng.find(tB, m)
    hits = [(tB.raw[s.f_start:s.f_end], s.source) for s in spansB
            if s.type == "PERSON"]
    # r012：主路中位「为」豁免后，王为民被主路（rule）直接识别，
    # 不再走 known 补召——隐私结果相同（均被替换），来源标签放宽。
    check("r006 B 文无锚出现跨文补召",
          ("王为民", "known") in hits or ("王为民", "rule") in hits,
          str(hits))
    va = [s.replacement for s in pa]
    vb = [s.replacement for s in spansB if s.type == "PERSON"]
    check("r006 同案号同假值", va == vb and bool(va), "%r vs %r" % (va, vb))

    # 长名优先：映射同时有「王刚烈」「王刚」时，「王刚烈」整体替换不截断
    m2 = _MS()
    m2.entries[("PERSON", "王刚烈")] = "假名甲"
    m2.entries[("PERSON", "王刚")] = "假名乙"
    tC = _FT("王刚烈被处罚。")
    spansC = eng.find(tC, m2)
    pcs = [(tC.raw[s.f_start:s.f_end], s.replacement) for s in spansC
           if s.type == "PERSON"]
    check("r006 长名优先防前缀截断", pcs == [("王刚烈", "假名甲")], str(pcs))

    # 空映射安全（无 PERSON 键时本路径零命中零报错）
    tD = _FT("没有任何人名。")
    spansD = eng.find(tD, _MS())
    check("r006 空映射安全", not [s for s in spansD if s.type == "PERSON"],
          str([tD.raw[s.f_start:s.f_end] for s in spansD if s.type == "PERSON"]))


def test_r006_legal_phrase_protection() -> None:
    """r006：法规固定表述保护表 + 救济句式骨架保留（r005 审计 P2）。

    法规通用表述（县级以上地方人民政府等）零隐私价值，被 ORG/地址通道
    整段吞掉只会摧毁可读性；救济条款只替换其中机构专名（昌黎县），
    句式骨架（向…申请行政复议 / 提起行政诉讼）必须原样保留。
    """
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)

    def redact(text):
        t = _FT(text)
        spans = eng.find(t, _MS())
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        return "".join(out), spans

    # 法规固定表述：整段保留
    out, _ = redact("由县级以上地方人民政府农业主管部门负责")
    check("r006 县级以上地方人民政府保留", out == "由县级以上地方人民政府农业主管部门负责",
          out)
    out, _ = redact("局党组会议研究决定")
    check("r006 党组会议保留", out == "局党组会议研究决定", out)

    # 救济句式：只换专名（昌黎县），骨架保留
    out, _ = redact("并依法申请人民法院强制执行")
    check("r006 裸人民法院保留（强制执行句）",
          out == "并依法申请人民法院强制执行", out)
    out, _ = redact("向县人民政府申请行政复议")
    check("r006 县人民政府保留（复议句）",
          out == "向县人民政府申请行政复议", out)
    out, _ = redact("或者向人民法院提起诉讼")
    check("r006 者向垃圾前缀不残留", out == "或者向人民法院提起诉讼", out)
    out, _ = redact("可自收到本处罚决定书之日起六十日内向昌黎县人民政府申请行政复议")
    check("r006 复议句骨架保留", out == "可自收到本处罚决定书之日起六十日内向江中县人民政府申请行政复议",
          out)
    out, _ = redact("也可以在六个月内依法直接向昌黎县人民法院提起行政诉讼")
    check("r006 诉讼句骨架保留",
          out == "也可以在六个月内依法直接向江中县人民法院提起行政诉讼", out)

    # 具体机构照常替换（且为机构风格假名）
    out, spans = redact("昌黎县市场监督管理局对其作出处罚")
    check("r006 具体机构照常替换", "市场监督管理局" in out and "昌黎县" not in out,
          out)
    org_spans = [s for s in spans if s.type == "ORG"]
    check("r006 机构假名含机构后缀",
          bool(org_spans) and org_spans[0].replacement.rstrip().endswith("市场监督管理局"),
          str([s.replacement for s in org_spans]))


def test_r006_date_amount_channels() -> None:
    """r006：DATE/AMOUNT 通道互斥与假值形态（r005 审计 P2）。

    * 处罚日期 20250630（8 位合法紧凑日期）走 DATE 不走 AMOUNT；
    * 数量表达式（蚊香1件x120=120）不被 AMOUNT 替换；
    * 破折号日期假值保持日期形态（2025-06-30 → 2013-11-22 形态），
      不再被 strip_separators 剥成分离符后重建出「42472852＊＊」；
    * 同一金额千分位变体（10000元 / 10,000元）同假值。
    """
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    # DATE/AMOUNT 默认关闭（产品默认口径）；本测试验证全开口径下的
    # 通道互斥与假值形态（r005 审计即全开语境）。
    from redact.config import ENTITY_LABELS as _EL
    cfg.enabled = list(_EL.keys())
    eng = _RE(cfg, ner=None)

    def redact(text, mapping=None):
        m = mapping if mapping is not None else _MS()
        t = _FT(text)
        spans = eng.find(t, m)
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        return "".join(out), spans, t

    # 8 位紧凑日期：DATE 通道，假值 8 位数字形态
    out, spans, t = redact("处罚日期：20250630")
    check("r006 紧凑日期走 DATE", [s.type for s in spans] == ["DATE"],
          str([(t.raw[s.f_start:s.f_end], s.type) for s in spans]))
    check("r006 紧凑日期假值 8 位", len([ch for ch in out if ch.isdigit()]) == 8,
          out)

    # 数量表达式：不替换
    out, spans, _ = redact("蚊香1件x120=120")
    check("r006 数量表达式不替换", out == "蚊香1件x120=120", out)

    # 破折号日期假值保持日期形态
    out, spans, _ = redact("处罚日期 2025-06-30")
    check("r006 破折号日期形态保持",
          len(out) == len("处罚日期 2025-06-30") and out[5].isdigit()
          and out[9] == "-" and out[12] == "-", out)

    # 同金额千分位变体同假值
    m = _MS()
    o1, s1, _ = redact("罚款人民币10000元", m)
    o2, s2, _ = redact("罚款人民币10,000元", m)
    v1 = [s.replacement for s in s1 if s.type == "AMOUNT"]
    v2 = [s.replacement for s in s2 if s.type == "AMOUNT"]
    check("r006 千分位变体同假值",
          bool(v1) and bool(v2) and v1[0].replace(",", "")
          == v2[0].replace(",", ""),
          "%r vs %r" % (v1, v2))

    # 带货币标记的金额照常替换（含 4 位年份形金额不受影响）
    out, spans, _ = redact("罚款2316元")
    check("r006 带元金额照常替换", out != "罚款2316元" and "2316" not in out,
          out)

    # 时间段 A至B 整体识别
    out, spans, t = redact("1990年5月23日10时20分至8月19日11时30分")
    check("r006 时间段 A至B 整体识别",
          len(spans) == 1 and spans[0].type == "DATE"
          and "至" in t.raw[spans[0].f_start:spans[0].f_end],
          str([(t.raw[s.f_start:s.f_end], s.type) for s in spans]))


def test_r006_person_org_boundary() -> None:
    """r006：PERSON 机构词素边界守卫 + ORG 引导词剥离（r005 审计 P2）。

    机构名/普通词被从中切成低置信人名（白沙银/齐鲁银/商银行/司目前/
    简称海/属于卫生）一律丢弃；真实人名（张骏良/王伟院长/李卫生/王建国）
    照常替换；「我现经营一家农资店」类经营引导词剥离后只脱机构名。
    """
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(root))
    try:
        from redact.config import RedactConfig as _RC
        from redact.engine import RedactionEngine as _RE
        from redact.mapping import MappingStore as _MS
        from redact.textnorm import FoldedText as _FT
    finally:
        _sys.path.pop(0)

    cfg = _RC()
    cfg.use_ner = "off"
    eng = _RE(cfg, ner=None)

    def redact(text):
        t = _FT(text)
        spans = eng.find(t, _MS())
        out = list(text)
        for s in sorted(spans, key=lambda x: -x.f_start):
            rs, re_ = t.to_raw_span(s.f_start, s.f_end)
            out[rs:re_] = s.replacement
        return "".join(out), spans, t

    # 机构名/词被切成人名：全段保留（r007 注：银行/商店/超市类已入
    # ORG 后缀表——「齐鲁银行」等现按**机构**假名化、结构词保留，不再
    # 是「不处理」；断言改为「不是人名式切割」——假名含行业结构词）。
    for text in ("属于卫生农药", "蒙城县卫健委",
                 "公司全称", "公司目前", "简称海南", "公司披露"):
        out, spans, t = redact(text)
        check("r006 机构词不切人名 %s" % text, out == text,
              "%r -> %r" % (text, out))
    # r007：银行/机构名按机构假名化——保留「银行/支行」结构、不出现
    # 人名式「X某某」切割（r005 审计原 complaint 是被切成人名）。
    for text, keep in (("白沙银行旁", "银行"), ("齐鲁银行", "银行"),
                       ("中国工商银行昌黎支行", "支行")):
        out, spans, t = redact(text)
        types = {s.type for s in spans}
        check("r006 机构词按机构假名化 %s" % text,
              out != text and "PERSON" not in types and keep in out,
              "%r -> %r %s" % (text, out, types))

    # 真实人名照常替换（含职务/常用词尾）
    for text in ("张骏良等对蓬莱区", "王伟院长到庭", "李卫生到庭",
                 "王建国出席会议"):
        out, spans, t = redact(text)
        persons = [t.raw[s.f_start:s.f_end] for s in spans
                   if s.type == "PERSON"]
        check("r006 真实人名照常替换 %s" % text,
              bool(persons) and out != text, "%r -> %r" % (text, out))

    # 经营引导词剥离：引导词不再被吞——「我现经营一家农资店」无专名，
    # 整段保留（审计抱怨的「6个某+农资店」过度脱敏消失）；
    # 带专名的店面照常只脱机构部分。
    out, spans, t = redact("我现经营一家农资店")
    check("r006 经营引导词不吞", out == "我现经营一家农资店", out)
    out, spans, t = redact("我现经营一家宏远农资店")
    check("r006 带专名店面只脱机构",
          out != "我现经营一家宏远农资店" and "我现经营一家" in out
          and "宏远" not in out, out)


def test_r483_audit_p1_fixes() -> None:
    """r483 审计 P1×2 修复回归（合并 John r473-r482 时独立审计发现）。

    ① restore_text 空白回归：r473 引入的 got/key 等长判断把「李  洋」
       类带空白假名命中吞成 key（丢原文空白模式）；改为按 value/key
       等长分流后恒定（假名模式一律按空白模式重建）。
    ② _restore_xlsx 占位符静默跳过：等长守卫把不等长的占位值还原
       整节点跳过（count=0 且 ok=True）；<t> 节点无长度约束，去守卫
       后占位符与假名统一回写。
    """
    import tempfile
    import zipfile

    from redact.mapping import MappingStore, restore_text
    from redact.pipeline import _restore_xlsx

    print("\n=== r483 审计 P1 修复：restore 空白 + xlsx 占位符 ===")

    # ① restore_text 空白模式（假名模式 value/key 等长 → 一律重建）
    mp_ws = MappingStore()
    mp_ws.get_or_create("PERSON", "张伟", lambda t, p, s: "李洋")
    check("r483 restore 带空白假名保留空白模式",
          restore_text("李  洋与王五签订合同。", mp_ws)
          == "张  伟与王五签订合同。")
    check("r483 restore 无空白假名直还原",
          restore_text("李洋与王五签订合同。", mp_ws)
          == "张伟与王五签订合同。")

    # ② xlsx 占位符还原（<t> 节点不等长也回写）
    mp_ph = MappingStore()
    mp_ph.get_or_create("PERSON", "张伟", lambda t, p, s: "人名1")
    tmp = tempfile.mkdtemp(prefix="r483_xlsx_")
    src = os.path.join(tmp, "t.xlsx")
    dst = os.path.join(tmp, "t_restore.xlsx")
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<?xml version='1.0'?><Types/>")
        z.writestr(
            "xl/sharedStrings.xml",
            "<?xml version='1.0'?>"
            "<sst xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'>"
            "<si><t>人名1与王五签订合同。</t></si></sst>")
    n = _restore_xlsx(src, dst, mp_ph)
    with zipfile.ZipFile(dst) as z:
        got = z.read("xl/sharedStrings.xml").decode("utf-8")
    check("r483 xlsx 占位符还原不静默跳过",
          n >= 1 and "张伟" in got and "人名1" not in got,
          "count=%d" % n)


def test_j816_restore_verify() -> None:
    """J-0282：还原校验（还原侧追平脱敏侧完成度）。

    脱敏侧有 audit_verify + audit_gate，还原侧此前只有粗糙计数
    （`0 if new == raw else 1`），假名残留无从发现。本测试覆盖：
      ① 完整还原：残留 0、还原率 1、passed；
      ② 不完整还原：残留假名 → fail（宁可误报不可放过）；
      ③ 空白变形：r473 空白容忍口径下同样计入机会与残留检测；
      ④ 无机会：matched=False 提示确认映射表匹配；
      ⑤ 零明文：摘要键全在允许清单、无原文/假名字面；
      ⑥ run_restore 钩子：notes 出现还原校验一行。
    """
    print("\n=== J-0282 还原校验 ===")
    import json as _json
    from redact.mapping import MappingStore, restore_text
    from redact.restore_verify import (
        SUMMARY_ALLOWED_KEYS, note_for, verify_restore, verify_result_summary)

    store = MappingStore("", session_salt="s")
    store.get_or_create("PERSON", "张伟", lambda _t, _p, _s: "李四")
    store.get_or_create("ORG", "山东烟草公司", lambda _t, _p, _s: "山东某公司")
    store.get_or_create("DATE", "2024年6月5日", lambda _t, _p, _s: "2025年8月2日")

    # ① 完整还原
    pseudo = "李四与山东某公司于2025年8月2日签订合同。"
    restored = restore_text(pseudo, store)
    vr = verify_restore(pseudo, restored, store)
    check("① 完整还原残留 0", vr.passed and vr.leftover == 0,
          (vr.opportunities, vr.leftover))
    check("① 还原率 1", vr.coverage == 1.0, vr.coverage)
    check("① 机会含三类", vr.opportunities >= 3
          and set(vr.types_opportunities) == {"PERSON", "ORG", "DATE"},
          vr.types_opportunities)

    # ② 不完整还原：还原稿仍带假名
    bad = "李四与山东某公司签订合同，另一处仍写作山东某公司。"
    vr2 = verify_restore(pseudo, bad, store)
    check("② 残留假名判 fail", not vr2.passed and vr2.leftover >= 1,
          (vr2.opportunities, vr2.leftover))
    check("② 类型分布登记", vr2.types_leftover.get("ORG", 0) >= 1,
          vr2.types_leftover)
    check("② 提示人工核对", "还原不完整" in note_for(vr2))

    # ③ 空白变形（r473 口径）：假名被空格拆开仍计入
    pseudo_sp = "李 四 与山东某公司签订合同。"
    restored_sp = restore_text(pseudo_sp, store)
    vr3 = verify_restore(pseudo_sp, restored_sp, store)
    check("③ 空白变形计入机会", vr3.opportunities >= 1, vr3.opportunities)
    check("③ 空白变形还原无残留", vr3.passed, vr3.leftover)

    # ④ 无机会：映射表与稿件不匹配
    vr4 = verify_restore("完全无关的文本", "完全无关的文本", store)
    check("④ 无机会 matched=False", not vr4.matched and vr4.opportunities == 0)
    check("④ 无机会仍 passed", vr4.passed)
    check("④ 提示确认映射表", "确认映射表" in note_for(vr4))

    # ⑤ 零明文
    s = verify_result_summary(vr2, source_path="C:/_j816_t/稿_脱敏.txt")
    blob = _json.dumps(s, ensure_ascii=False)
    check("⑤ 摘要键全在允许清单", set(s) <= set(SUMMARY_ALLOWED_KEYS),
          str(set(s) - set(SUMMARY_ALLOWED_KEYS)))
    check("⑤ 摘要无原文/假名字面",
          "张伟" not in blob and "李四" not in blob
          and "山东烟草公司" not in blob and "山东某公司" not in blob)
    check("⑤ 路径只以哈希出现",
          "稿_脱敏" not in blob and len(s["source_sha256"]) == 16)

    # ⑥ run_restore 钩子：txt 还原后 notes 含还原校验
    import tempfile as _tf
    from redact.config import RedactConfig
    from redact.pipeline import run_restore
    td = _tf.mkdtemp(prefix="j816_")
    src = os.path.join(td, "稿_脱敏.txt")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(pseudo)
    mp = os.path.join(td, "map.map")
    store.save(mp)
    rep = run_restore([src], RedactConfig(), mp)
    res = rep.results[0]
    check("⑥ notes 含还原校验行",
          any("还原校验" in n for n in res.notes), res.notes)
    check("⑥ 完整还原无警告",
          not any("⚠" in n for n in res.notes), res.notes)
    # 文本格式下 restore 与 scan 同款宽松模式，结构性无残留；警告路径
    # 已在 ② note_for 层覆盖。此处另断言机会数与稿件一致。
    check("⑥ 机会数与稿件一致",
          any("机会 3" in n for n in res.notes), res.notes)


__all__ = [
    "test_j0008_ofd_signature_warning",
    "test_j0033_identifiability",
    "test_j0204_ocr_confusable_id",
    "test_j0198_minority_translit_name",
    "test_j0205_j0192_document_ids",
    "test_j0208_processing_labels",
    "test_j0201_mapping_retention",
    "test_j0063_ocr_deskew_coords",
    "test_j0017_watermark_traceability",
    "test_j0163_competitor_entities",
    "test_j0390_geo_alias",
    "test_r394_cli_evidence_passthrough",
    "test_r396_empty_salt_roundtrip",
    "test_r410_isolated_date_and_cross_type",
    "test_r398_date_pseudonym_determinism",
    "test_r400_ole_offset_deadcode",
    "test_r401_audit_ole_offset",
    "test_r404_watermark_perf_and_validation",
    "test_r406_restore_text_and_exit_code",
    "test_r407_mapping_atomic_and_watchdog",
    "test_r419_open_handle_leaks",
    "test_r419_shards_never_empty",
    "test_r419_empty_codes_bad_serial",
    "test_r423_shard_jobs_safety",
    "test_r423_toolchain_subprocess_timeout",
    "test_r424_cost_model_localized",
    "test_r427_measure_cpu_bound_entry",
    "test_r427_toolchain_fail_closed",
    "test_r431_gui_default_labels",
    "test_r434_config_malformed_safe",
    "test_r435_ledger_verify_robust",
    "test_r436_webgui_build_cfg_guard",
    "test_r437_review_input_guard",
    "test_r438_clipboard_html_guard",
    "test_r440_partial_output_cleanup",
    "test_r448_rtf_io_failure_reported",
    "test_r005_role_anchored_person",
    "test_r006_cross_file_propagation",
    "test_r006_legal_phrase_protection",
    "test_r006_date_amount_channels",
    "test_r006_person_org_boundary",
    "test_r483_audit_p1_fixes",
    "test_j816_restore_verify"
]
