"""OCR 侧车 / 材料路由 / GUI 开关 / jieba（r119–r139）（r483：自 run.py 拆出，19 个测试）。

本模块只含测试函数；断言/夹具/注册表见 _harness.py，调度见 run.py。
`from run import *` 的 globals() 分发依赖本模块 __all__ 全量 re-export。
"""

from __future__ import annotations

import ast as _ast
import os as _os
import sys as _sys

_here = _os.path.dirname(_os.path.abspath(__file__))
if _here not in _sys.path:
    _sys.path.insert(0, _here)

from _harness import *  # noqa: F401,F403


def _dep_audit_net_calls(src: str) -> list:
    """J799：只抓源码中真实的联网调用，避免审计特征串（登记在字符串
    常量/注释里）误触发离线断言。"""
    def _dotted(node: _ast.AST) -> str:
        parts = []
        while isinstance(node, _ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, _ast.Name):
            parts.append(node.id)
        return ".".join(reversed(parts))

    calls = []
    for node in _ast.walk(_ast.parse(src)):
        if not isinstance(node, _ast.Call):
            continue
        name = _dotted(node.func)
        if name == "urlopen" or name.startswith((
                "urllib.request", "requests.", "httpx.",
                "socket.", "http.client")):
            calls.append(name)
    return calls


def test_r119_birthday_link() -> None:
    """r119：身份证号 <-> 出生日期假名一致性（birthday link）。

    案卷标准句式「出生日期1943.08.16，身份证号码370622194308163117」：
    假身份证的第 7-14 位生日段必须与同一人的假出生日期（去分隔后逐位）
    一致，否则校对者一眼就能看出「这两处不是同一个人」。
    六件事：
      ① 同段「日期在前 / 证在前」两种顺序都一致（find 预链接兜底）；
      ② 同一真生日的三种写法（点 / 年月日 / 斜线）联动同一假生日；
      ③ 15 位一代证 YYMMDD 与联动日期世纪一致（漂移钳到 19xx）；
      ④ 假身份证校验位合法、等长不变、与原文不同；
      ⑤ 历史映射表已存假证 -> 新段落日期对齐（_seed_birth_link_once）；
      ⑥ 无身份证的日期 / 非法生日段证号 -> legacy 路径，零行为变化。
    """
    import calendar

    print("\n=== 47. 身份证号与出生日期假名一致性（r119）===")
    from redact.engine import PseudonymGenerator
    from redact.rules import is_valid_id_card
    from redact.textnorm import strip_separators

    def _run(text, cfg=None, ms=None):
        c = cfg or RedactConfig(use_ner="off")
        e = RedactionEngine(c, logger=lambda m: None)
        m = ms if ms is not None else MappingStore()
        spans = e.find(FoldedText(text), m)
        return [(s.type, s.replacement) for s in spans], m

    def _digits(s):
        return "".join(c for c in s if c.isdigit())

    def _checksum_ok(s):
        """GB11643 校验位直接校验（不含 is_valid_id_card 的省份码形态检查
        —— _fake_id 的随机头从未保证过省份前缀，这是旧版既有行为）。"""
        total = sum(int(s[i]) * [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9,
                                 10, 5, 8, 4, 2][i] for i in range(17))
        return "10X98765432"[total % 11] == s[17]

    # ① 两种顺序
    good_a = _valid_id_18("37062219430816311")   # 校验位合法
    for text in (f"出生日期1943.08.16，身份证号码{good_a}。",
                 f"身份证号码{good_a}，出生于1943.08.16。"):
        res, _ = _run(text)
        ids = [v for t, v in res if t == "ID_CARD"]
        das = [v for t, v in res if t == "DATE"]
        check(f"同段日期/证双向一致（{'日期在前' if text.startswith('出生') else '证在前'}）",
              len(ids) == 1 and len(das) == 1 and ids[0][6:14] == _digits(das[0]),
              f"got={res}")
        check("假证等长且校验位合法",
              len(ids[0]) == 18 and _checksum_ok(ids[0]), ids[0])
        check("假证与真证不同", ids[0] != good_a, ids[0])
        check("假日期等长", len(das[0]) == len("1943.08.16"), das[0])

    # ② 同一真生日的三种写法（年月日 / 斜线）联动同一假生日
    #     DATE 默认关闭，这里显式开启让三种写法都被识别
    text = (f"出生日期1943年08月16日；另一处1943/08/16；"
            f"身份证号码{good_a}。")
    cfg_d = RedactConfig(use_ner="off")
    cfg_d.enabled = list(cfg_d.enabled) + ["DATE"]
    res, _ = _run(text, cfg=cfg_d)
    idv = [v for t, v in res if t == "ID_CARD"]
    dates = [v for t, v in res if t == "DATE"]
    canon = idv[0][6:14] if idv else ""
    check("三种写法联动同一假生日",
          len(dates) == 2 and len(idv) == 1
          and all(_digits(d) == canon for d in dates),
          f"dates={dates} canon={canon}")

    # ③ 15 位一代证：YYMMDD 世纪一致
    res15, _ = _run("身份证110101700101123，出生1970年01月01日。")
    ids = [v for t, v in res15 if t == "ID_CARD"]
    das = [v for t, v in res15 if t == "DATE"]
    check("15 位证联动", len(ids) == 1 and len(das) == 1 and len(ids[0]) == 15,
          f"got={res15}")
    if ids and das:
        check("15 位证 YYMMDD 与联动日期同世纪",
              "19" + ids[0][6:12] == _digits(das[0]),
              f"id={ids[0]} date={das[0]}")
        y, mo, d = int(das[0][:4]), int(_digits(das[0])[4:6]), int(_digits(das[0])[6:8])
        check("联动日期日历合法",
              1920 <= y <= 1999 and 1 <= mo <= 12
              and 1 <= d <= calendar.monthrange(y, mo)[1], das[0])

    # ④ 假生日段日历合法（真值是漂移公式产物）
    res, _ = _run(f"出生1943.08.16，身份证{good_a}。")
    idv = [v for t, v in res if t == "ID_CARD"][0]
    by, bm, bd = int(idv[6:10]), int(idv[10:12]), int(idv[12:14])
    check("假证生日段日历合法",
          1920 <= by <= 2099 and 1 <= bm <= 12
          and 1 <= bd <= calendar.monthrange(by, bm)[1], idv)

    # ⑤ 历史映射表已存假证 -> 新日期对齐
    from redact.textnorm import normalize_for_key

    ms_h = MappingStore()
    ms_h.entries[("ID_CARD", normalize_for_key(good_a))] = "999888197001015566"
    ms_h.order.append(("ID_CARD", normalize_for_key(good_a)))
    res, _ = _run("新段落：出生日期1943.08.16。", ms=ms_h)
    das = [v for t, v in res if t == "DATE"]
    check("历史假证回灌对齐新日期",
          das and _digits(das[0]) == "19700101", f"got={res}")

    # ⑥a 无身份证的日期走 legacy 公式（与旧版逐字节一致）
    cfg = RedactConfig(use_ner="off")
    # r364：本测试验证非法证号不进假证注册表，须关宽松识别的强制替换
    cfg.loose_detection = False
    cfg.enabled = list(cfg.enabled) + ["DATE"]
    e2 = RedactionEngine(cfg, logger=lambda m: None)
    # r359：假名 seq 派生纳入 session_salt（r334），引擎与期望值必须用同一
    # 固定盐才能逐位比对（默认随机盐每次不同）。
    _date_salt = "test-date-fixed-salt"
    sp = e2.find(FoldedText("会议于2026年05月12日召开。"),
                 MappingStore("", session_salt=_date_salt))
    val = [s.replacement for s in sp if s.type == "DATE"]
    gen = PseudonymGenerator.__new__(PseudonymGenerator)
    # r198：seq 改为「按实体确定性派生」(_stable_seq)，不再是进程本地计数 1；
    # 期望值须用引擎实际派生的 seq 计算，才能与引擎输出逐位一致（测试不变式：
    # 无证日期的产物恒等于 _date(text, 引擎派生 seq)，与分片/顺序无关）。
    from redact.mapping import _stable_seq
    seq = _stable_seq("DATE", normalize_for_key("2026年05月12日"), _date_salt)
    expect = gen._date("2026年05月12日", seq)
    check("无证日期与 _date 公式逐位一致", val == [expect], f"got={val} expect={expect}")
    check("无证日期不联动日历合法",
          len(val) == 1 and val[0] == expect, val)

    # ⑥b 生日段非法的证号（日历超界：19430231）。r359：162 的
    # is_valid_id_card 已把日历非法纳入整体合法性判定，这类号被判无效、
    # 引擎不再为其生成假证；断言随产品演进（fail-closed 方向）。
    bad = _valid_id_18("37062219430231111")
    check("日历非法证号被判无效（不生成假证）",
          is_valid_id_card(bad) is False, bad)
    # r364：loose_detection 开启时，若号码左邻是明确证件语境词（"身份证"），
    # rules 会**强制按 ID_CARD 替换**（置信度 0.80）——这是 r362 起的有意行为，
    # 用于防「证件语境 + 校验位错」时完整号码残留。
    # 但本节验证的是 r359 的 fail-closed 口径「日历非法证号不生成假证」，
    # 须显式关闭宽松识别，否则测的是另一条语义。
    cfg_bad = RedactConfig(use_ner="off")
    cfg_bad.loose_detection = False
    res, _ = _run(f"身份证{bad}。", cfg_bad)
    ids = [v for t, v in res if t == "ID_CARD"]
    # r368（产品修复后收紧）：_fake_id 的地区码已由 rules.make_id_region_code
    # 产出真实省级+市级码（r365 修复，交接包 PjABsz5Q...），假证现在能通过
    # 产品自身的整串合法性判定。此前因地区码是纯算术派生、62% 假证非法，
    # 测试才不得不绕过整串校验只验校验位+生日段——那个绕过口径已过时。
    check("日历非法证号不进入假证注册表",
          all(is_valid_id_card(v) for v in ids), f"got={ids}")

    # ⑦ 两个人各自联动、互不串号
    p1 = _valid_id_18("37062219700101312")
    p2 = _valid_id_18("11010119850620305")
    res, _ = _run(f"甲出生1970.01.01，证{p1}；乙出生1985.06.20，证{p2}。")
    ids = [v for t, v in res if t == "ID_CARD"]
    das = [v for t, v in res if t == "DATE"]
    pairs = list(zip(das, ids))
    ok = (len(pairs) == 2
          and _digits(pairs[0][0]) == pairs[0][1][6:14]
          and _digits(pairs[1][0]) == pairs[1][1][6:14]
          and pairs[0][1][6:14] != pairs[1][1][6:14])
    check("两人各自联动不串号", ok, f"got={res}")


def test_r119_ocr_sidecar() -> None:
    """r119：扫描型 PDF 附带 OCR 文字版（ocr_sidecar 开关）。

    用户的真实痛点：扫描件脱敏稿是位图，不可检索、不可摘录。
    开关开启后，扫描页 OCR 文本**应用同一批 spans 脱敏后**写入
    <名>_脱敏_OCR.txt（绝不能写原始 OCR 文本——那等于把敏感信息
    另存一份明文）。四件事：
      ① 开关开：sidecar 文件产出、含页码标记、文本可读；
      ② sidecar 不含任何原文敏感串（人名/证号/电话脱敏后才出现）；
      ③ 开关关（默认）：不产出 sidecar（默认链路零变化红线）；
      ④ 开关不影响主链路：同一输入 sidecar 开/关，脱敏稿逐字节一致。
    """
    print("\n=== 48. 扫描型 PDF OCR 文字版（r119）===")
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        skip("OCR 文字版", "Pillow 不可用")
        return
    try:
        from redact.formats import ocr as _ocr_mod
        if not _ocr_mod.available():
            skip("OCR 文字版", "OCR 引擎不可用")
            return
    except Exception as exc:
        skip("OCR 文字版", "OCR 模块不可用：%s" % str(exc)[:120])
        return

    import shutil
    from pathlib import Path

    from redact.config import RedactConfig
    from redact.pipeline import plan, run

    # 造一张「扫描页」：人名 + 身份证 + 电话渲染成像素
    img = Image.new("RGB", (1200, 800), "white")
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("C:/Windows/Fonts/simhei.ttf", 28)
    except Exception:
        f = ImageFont.load_default()
    d.text((60, 60), "询问笔录", fill="black", font=f)
    d.text((60, 140), "被询问人：张三丰，身份证号110101199001011237", fill="black", font=f)
    d.text((60, 220), "联系电话：13800138000", fill="black", font=f)

    tmp = Path(tempfile.mkdtemp(prefix="sidecar_t_"))
    try:
        src = tmp / "scan.pdf"
        img.save(str(src), "PDF", resolution=150)

        # ③ 默认（关）：不产出 sidecar
        cfg0 = _cfg_all_formats(use_ner="off")
        root0 = Path(plan([str(tmp)], True)[0][2])
        run([str(tmp)], cfg0, log=lambda m: None)
        have_sc0 = any(p.name.endswith("_OCR.txt") for p in root0.rglob("*.txt"))
        check("默认不产出 OCR 文字版", not have_sc0)

        # ①②④ 开：产出、无原文、主链路逐字节一致
        cfg1 = _cfg_all_formats(use_ner="off")
        cfg1.ocr_sidecar = True
        out1 = tmp / "run_sidecar"
        run([str(tmp)], cfg1, log=lambda m: None, out_root_override=str(out1))
        sc = out1 / "scan_脱敏_OCR.txt"
        check("开关开产出 OCR 文字版", sc.is_file())
        if sc.is_file():
            body = sc.read_text(encoding="utf-8")
            check("含页码标记", "第 1 页" in body, body[:80])
            check("sidecar 不含原文敏感串",
                  not any(s in body for s in
                          ("张三丰", "110101199001011237", "13800138000")),
                  body[:200])
            check("sidecar 含脱敏后可读文本",
                  "询问笔录" in body and "身份证号" in body, body[:200])
        p0 = root0 / "scan_脱敏.pdf"
        p1 = out1 / "scan_脱敏.pdf"
        check("开关不影响主链路（脱敏稿逐字节一致）",
              p0.is_file() and p1.is_file() and p0.read_bytes() == p1.read_bytes())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            shutil.rmtree(pipeline.out_root_for(str(tmp)), ignore_errors=True)
        except Exception:
            pass


def test_r119_switch_matrix() -> None:
    """r119：配置开关排列组合矩阵。

    工具的可配置开关已增至 12+ 个，两两组合的乘积空间巨大。本节：
      A. 快矩阵（pairwise）：strategy/use_ner/context_enhance/clean_metadata/
         write_mapping/verify_output/detect_seals/face_mode/可选类型/
         黑名单/白名单/recursive —— docx+txt 语料，断言「不崩溃 + 默认强类型
         必脱 + 开关门控正确（日期/金额/词库）+ 映射表随开关产出/不产出」；
      B. 全笛卡尔（4×2×2=16）：strategy × write_mapping × verify_output
         —— 这三者的交互是最容易出 bug 的地方（遮罩下无假名、无映射表时
         审计键不同、复核改写与开关交叉），直接跑满；
      C. OCR 矩阵（pairwise）：use_ocr/ocr_sidecar/ocr_sidecar_images/
         skip_pdf/skip_images/pdf_mode/face_mode —— 扫描 PDF + 文本 PDF +
         图片 + txt，断言 sidecar 产出条件、主链路稳定、无原文泄漏。
         r125：PDF 与图片两个开关各自独立，任一开启且对应文件类型未被
         跳过时才应有文字版。
    """
    import shutil
    from pathlib import Path

    print("\n=== 49. 配置开关排列组合矩阵（r119）===")
    from redact.config import MAPPING_FILENAME, report_path_for
    from redact.pipeline import out_root_for, run
    from tests._mkdocx import make_docx

    # 语料（固定已知敏感串，供「必脱」断言）
    LINES = [
        "当事人张三丰，身份证号110101199001011237，电话13800138000。",
        "住址：北京市朝阳区青年路12号，单位烟台环众农业服务有限公司。",
        "统一社会信用代码91370614MA7DHLNE2J，邮箱zhang@163.com。",
        "出生日期1970年01月01日，本案于2026年3月15日作出。",
        "罚款12345.67元，另有绝密代号X事项。",
    ]
    STRONG = ["110101199001011237", "13800138000", "91370614MA7DHLNE2J",
              "zhang@163.com", "1970年01月01日"]

    def _texts_of(root: Path):
        """收集产出里全部可读文本（txt + docx 正文）。"""
        out = []
        for p in root.rglob("*"):
            if not p.is_file() or "_脱敏" not in p.name:
                continue
            if p.suffix == ".txt":
                out.append(p.read_text(encoding="utf-8", errors="ignore"))
            elif p.suffix == ".docx":
                import zipfile
                from lxml import etree
                try:
                    with zipfile.ZipFile(p) as z:
                        d = z.read("word/document.xml")
                    if b"<w:t" in d:
                        out.append("".join(etree.fromstring(d).itertext()))
                except Exception:
                    pass
        return out

    def _run_one(label, cfg, corpus_dir, expect_sidecar=False,
                 gated_absent=(), gated_present=()):
        """跑一个组合：不崩溃 + 强类型必脱 + 门控串 + 映射表开关。"""
        td = Path(tempfile.mkdtemp(prefix="mtx_"))
        try:
            case = td / "案"
            shutil.copytree(corpus_dir, case)
            try:
                rep = run([str(case)], cfg, log=lambda m: None)
            except Exception as exc:                                     # noqa: BLE001
                check(f"[{label}] 运行不崩溃", False, f"{type(exc).__name__}: {exc}")
                return
            root = Path(out_root_for(str(case)))
            check(f"[{label}] 运行不崩溃", rep is not None)
            bad = [r.source for r in rep.results if not r.ok and not r.skipped]
            check(f"[{label}] 无失败文件", not bad, str(bad))
            texts = _texts_of(root)
            joined = "\n".join(texts)
            leaks = [s for s in STRONG if s in joined]
            check(f"[{label}] 默认强类型全部脱净", not leaks, str(leaks))
            for s in gated_absent:
                check(f"[{label}] 门控串已处理：{s}", s not in joined)
            for s in gated_present:
                check(f"[{label}] 白名单保护生效：{s}", s in joined)
            map_path = root / MAPPING_FILENAME
            check(f"[{label}] 映射表随开关产出/不产出",
                  map_path.is_file() == cfg.write_mapping)
            # r412：报告移出产物目录，落旁路「脱敏报告」目录。
            check(f"[{label}] 脱敏报告产出",
                  Path(report_path_for(str(root))).is_file())
            if expect_sidecar:
                sc = [p for p in root.rglob("*_OCR.txt")]
                ok_sc = bool(sc) and not any(
                    s in p.read_text(encoding="utf-8", errors="ignore")
                    for p in sc for s in STRONG)
                check(f"[{label}] sidecar 产出且无原文泄漏", ok_sc)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    # ---- A. 快矩阵（pairwise）----
    params_a = {
        "strategy": ["pseudonym", "mask", "surname", "per_type"],
        "use_ner": ["off", "dict"],
        "context_enhance": [True, False],
        "clean_metadata": [True, False],
        "write_mapping": [True, False],
        "verify_output": [True, False],
        "detect_seals": [True, False],
        "face_mode": ["off", "report"],
        "opt_types": ["off", "on"],
        "blacklist": ["off", "on"],
        "whitelist": ["off", "on"],
        "recursive": [True, False],
    }
    matrix_a = _pairwise_matrix(params_a)

    td_a = Path(tempfile.mkdtemp(prefix="mtx_corpus_"))
    try:
        case = td_a / "案"
        case.mkdir()
        make_docx(str(case / "笔录.docx"), LINES)
        (case / "正文.txt").write_text("\n".join(LINES), encoding="utf-8")

        for i, combo in enumerate(matrix_a):
            cfg = _cfg_all_formats(use_ner="off")
            cfg.strategy = combo["strategy"]
            if combo["strategy"] == "per_type":
                cfg.per_type_strategy = {"ID_CARD": "mask", "PERSON": "pseudonym"}
            cfg.use_ner = combo["use_ner"]
            cfg.context_enhance = combo["context_enhance"]
            cfg.clean_metadata = combo["clean_metadata"]
            cfg.write_mapping = combo["write_mapping"]
            # r335：写映射表的组合必须给密码，否则 pipeline 拒绝。
            if combo["write_mapping"]:
                cfg.password = "test-pw123"
            cfg.verify_output = combo["verify_output"]
            cfg.detect_seals = combo["detect_seals"]
            cfg.face_mode = combo["face_mode"]
            cfg.enabled = list(cfg.enabled) + (
                ["DATE", "AMOUNT"] if combo["opt_types"] == "on" else [])
            if combo["blacklist"] == "on":
                cfg.blacklist = ["绝密代号X"]
            if combo["whitelist"] == "on":
                cfg.whitelist = ["青年路"]
            cfg.recursive = combo["recursive"]
            label = "A%02d" % (i + 1)
            gated_absent, gated_present = [], []
            if combo["opt_types"] == "on":
                gated_absent += ["2026年3月15日", "12345.67"]
            if combo["blacklist"] == "on":
                gated_absent.append("绝密代号X")
            if combo["whitelist"] == "on":
                gated_present.append("青年路12号")
            _run_one(label, cfg, case,
                     gated_absent=tuple(gated_absent),
                     gated_present=tuple(gated_present))
        print("  A 组 pairwise 用例数：%d（全排列为 %d 种）"
              % (len(matrix_a),
                 4 * 2 ** (len(params_a) - 1)))
    finally:
        shutil.rmtree(td_a, ignore_errors=True)

    # ---- B. 全笛卡尔：strategy × write_mapping × verify_output ----
    td_b = Path(tempfile.mkdtemp(prefix="mtx_corpus_b_"))
    try:
        case = td_b / "案"
        case.mkdir()
        (case / "正文.txt").write_text("\n".join(LINES), encoding="utf-8")
        n_b = 0
        for strategy in ("pseudonym", "mask", "surname", "per_type"):
            for wm in (False, True):
                for vo in (False, True):
                    cfg = RedactConfig(use_ner="off", strategy=strategy,
                                       write_mapping=wm, verify_output=vo)
                    # r335：写映射表的组合必须给密码。
                    if wm:
                        cfg.password = "test-pw123"
                    if strategy == "per_type":
                        cfg.per_type_strategy = {"ID_CARD": "mask"}
                    _run_one("B%d" % (n_b + 1), cfg, case)
                    n_b += 1
        print("  B 组全笛卡尔用例数：%d" % n_b)
    finally:
        shutil.rmtree(td_b, ignore_errors=True)

    # ---- C. OCR 矩阵（pairwise）----
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        skip("C 组 OCR 矩阵", "Pillow 不可用")
        return
    try:
        from redact.formats import ocr as _ocr_mod
        if not _ocr_mod.available():
            skip("C 组 OCR 矩阵", "OCR 引擎不可用")
            return
    except Exception as exc:
        skip("C 组 OCR 矩阵", "OCR 模块不可用：%s" % str(exc)[:120])
        return

    # 扫描页 + 图片夹具（同 48 节生成方式）
    def _piii_image():
        img = Image.new("RGB", (1200, 600), "white")
        d = ImageDraw.Draw(img)
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/simhei.ttf", 28)
        except Exception:
            f = ImageFont.load_default()
        d.text((60, 60), "被询问人：张三丰", fill="black", font=f)
        d.text((60, 140), "身份证号110101199001011237", fill="black", font=f)
        d.text((60, 220), "联系电话13800138000", fill="black", font=f)
        return img

    td_c = Path(tempfile.mkdtemp(prefix="mtx_corpus_c_"))
    try:
        case = td_c / "案"
        case.mkdir()
        _piii_image().save(str(case / "scan.pdf"), "PDF", resolution=150)
        _piii_image().save(str(case / "photo.jpg"), quality=90)
        (case / "正文.txt").write_text("\n".join(LINES), encoding="utf-8")
        # 文本型 PDF（需要中文字体；不可用时跳过它的断言）
        from redact.formats import cnfont
        has_cn_font = cnfont.register_cn_font("CN_FIXTURE")[0] is not None
        if has_cn_font:
            _make_pdf(str(case / "doc.pdf"),
                      "执法人员 张  伟 执法证号15060519088 电话13800138000")

        params_c = {
            "use_ocr": [True, False],
            "ocr_sidecar": [True, False],
            "ocr_sidecar_images": [True, False],
            "skip_pdf": [False, True],
            "skip_images": [False, True],
            "pdf_mode": ["clean", "overlay"],
            "face_mode": ["off", "report", "mask"],
        }
        matrix_c = _pairwise_matrix(params_c)
        for i, combo in enumerate(matrix_c):
            cfg = _cfg_all_formats(use_ner="off")
            cfg.use_ocr = combo["use_ocr"]
            cfg.ocr_sidecar = combo["ocr_sidecar"]          # 只管扫描型 PDF
            cfg.ocr_sidecar_images = combo["ocr_sidecar_images"]  # 只管独立图片
            cfg.skip_pdf = combo["skip_pdf"]
            cfg.skip_images = combo["skip_images"]
            # r448：PDF 扫描页独立字段，与 --process-pdf 同口径
            cfg.skip_scan_pages = combo["skip_pdf"]
            cfg.pdf_mode = combo["pdf_mode"]
            cfg.face_mode = combo["face_mode"]
            # r448：PDF 扫描页 sidecar 要求「PDF 处理且扫描页开启」；
            # 独立图片 sidecar 要求「独立图片开启」。
            expect_sc = combo["use_ocr"] and (
                (combo["ocr_sidecar"] and not combo["skip_pdf"])
                or (combo["ocr_sidecar_images"] and not combo["skip_images"]))
            _run_one("C%02d" % (i + 1), cfg, case, expect_sidecar=expect_sc)
        print("  C 组 pairwise 用例数：%d（全排列为 %d 种）"
              % (len(matrix_c), 2 ** 5 * 3 * 2))
    finally:
        shutil.rmtree(td_c, ignore_errors=True)


def test_r121_material_routing() -> None:
    """r121：材料类型自动路由（文件级、默认关、只增不减、并行隔离）。"""
    import shutil
    import zipfile
    from pathlib import Path

    from lxml import etree

    from redact import material
    from redact.config import OPTIONAL_ENTITIES, RedactConfig
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore
    from redact.pipeline import run
    from redact.textnorm import FoldedText

    print("\n=== 50. 材料类型自动路由（r121）===")

    # ① 默认关闭（产物逐字节不变红线）
    check("material_routing 默认关", RedactConfig().material_routing is False,
          f"got={RedactConfig().material_routing}")

    # ② 文件名判定：有序关键词表、具体词优先、泛词兜底
    cases = {
        "询问笔录5环众.docx": "record",
        "现场检查笔录.docx": "record",
        "调查笔录.docx": "record",
        "决定05.docx": "decision",
        "行政处罚决定书.docx": "decision",
        "调查终结报告05.doc": "report",
        "结案报告.docx": "report",
        "采购合同2026.pdf": "contract",
        "保密协议.txt": "contract",
        "检验报告.docx": "lab",
        "监测报告2026.docx": "lab",
        "民事判决书.docx": "judgment",
        "裁定书.docx": "judgment",
        "询问 笔录 5.docx": "record",   # 空格归一化
        "随便一个文件.txt": "general",
        "": "general",
        "扫 描件001.pdf": "general",
    }
    bad = {name: material.detect_material(name) for name, want in cases.items()
           if material.detect_material(name) != want}
    check("17 个文件名判定全部正确", not bad, f"got={bad}")
    check("正文标题兜底生效",
          material.detect_material("扫描件001.pdf", "行政处罚决定书\n当事人张三丰…")
          == "decision")
    check("文件名优先于正文（不误判）",
          material.detect_material("询问笔录.docx", "采购合同金额若干")
          == "record")

    # ③ 策略表：只增不减、只启用可选实体、去重、确定性
    base = tuple(RedactConfig().enabled)
    optional = frozenset(OPTIONAL_ENTITIES)
    illegal = [(p.key, e) for p in material.PROFILES.values()
               for e in p.extra_enabled if e not in optional or e in base]
    check("策略表只额外启用可选实体（绝不抑制默认类型）", not illegal,
          f"got={illegal}")
    # r139：策略表由 7 类扩到 27 类；此处只验通用不变量，
    # 既有 7 类的逐项基线由第 59 节硬编码守护。
    check("策略表无重复 key / label 与行业说明非空",
          len(material.PROFILES) >= 7
          and len(material.list_profiles()) == len(material.PROFILES)
          and all(p.label and p.reason and p.sector and p.focus and p.basis
                  for p in material.PROFILES.values()))
    check("effective_enabled 只增不减且保持原顺序",
          material.effective_enabled(base, "contract")[:len(base)] == base
          and all(e in material.effective_enabled(base, "contract") for e in base))
    check("effective_enabled 去重",
          len(material.effective_enabled(("DATE", "AMOUNT"), "decision")) == 2)
    check("effective_enabled 确定性",
          material.effective_enabled(base, "report")
          == material.effective_enabled(base, "report"))
    check("general / 未知 key 回退全局开关",
          material.effective_enabled(base, "general") == base
          and material.effective_enabled(base, None) == base
          and material.effective_enabled(base, "no_such_key") == base)
    check("note_for 不含原文路径且含中文标签",
          "材料类型路由" in material.note_for("record")
          and "日期" in material.note_for("record")
          and "材料类型路由" in material.note_for(None))

    # ④ 引擎层：默认零开销 + contextvar 切换 + 缓存分桶
    cfg_off = RedactConfig(use_ner="off")
    eng_off = RedactionEngine(cfg_off, logger=lambda m: None)
    c0, t0 = eng_off._find_cfg()
    check("默认关 _find_cfg 返回原 cfg 与 None 标记",
          c0 is cfg_off and t0 is None and not eng_off._material_cfgs)
    eng_off.find(FoldedText("张三丰，电话13800138000。"), MappingStore())
    default_keys = list(eng_off._cand_cache.keys())
    check("默认关缓存键保持纯字符串（热路径不变）",
          bool(default_keys) and all(isinstance(k, str) for k in default_keys),
          f"got={[type(k).__name__ for k in default_keys]}")

    cfg_on = RedactConfig(use_ner="off")
    cfg_on.material_routing = True
    eng_on = RedactionEngine(cfg_on, logger=lambda m: None)
    check("开启后预建全部模板的 cfg 视图",
          set(eng_on._material_cfgs) == set(material.PROFILES))
    text = "询问时间2026年3月15日，罚款12345.67元。"
    folded = FoldedText(text)
    tok = material.MATERIAL_CTX.set("general")
    try:
        c1, t1 = eng_on._find_cfg()
        general_hits = [c.type for c in eng_on.candidates(folded, c1, t1)]
    finally:
        material.MATERIAL_CTX.reset(tok)
    tok = material.MATERIAL_CTX.set("decision")
    try:
        c2, t2 = eng_on._find_cfg()
        decision_hits = [c.type for c in eng_on.candidates(folded, c2, t2)]
    finally:
        material.MATERIAL_CTX.reset(tok)
    check("profile 切换改变启用实体集合",
          "DATE" in c2.enabled and "AMOUNT" in c2.enabled
          and "DATE" not in c1.enabled and "AMOUNT" not in c1.enabled)
    check("同一段文本在不同 profile 下候选不同（缓存未串味）",
          "DATE" in decision_hits and "DATE" not in general_hits,
          f"general={general_hits} decision={decision_hits}")
    check("缓存按 profile 分桶（键为二元组）",
          any(isinstance(k, tuple) and k[0] == "decision"
              for k in eng_on._cand_cache))

    # ⑤ 端到端：默认关零变化 / 开启按文件类型生效 / 并行隔离
    rec_lines = [
        "被询问人张三丰，出生日期1970年01月01日，身份证号110101199001011237。",
        "联系电话13800138000，询问时间2026年3月15日。",
    ]
    contract_text = (
        "合同金额12345.67元，收款账号6222020200001234567，"
        "签订日期2026年05月12日。\n")

    def _read_docx(path: Path) -> str:
        with zipfile.ZipFile(path) as z:
            return "".join(etree.fromstring(
                z.read("word/document.xml")).itertext())

    def _one(enabled: bool, workers: int):
        td = Path(tempfile.mkdtemp(prefix="r121_test_"))
        try:
            case = td / "案"
            case.mkdir()
            _mkdocx.make_docx(str(case / "询问笔录测试.docx"), rec_lines)
            (case / "采购合同测试.txt").write_text(
                contract_text, encoding="utf-8")
            # 与合同内容完全相同，用于证明缓存分桶与文件级隔离
            (case / "普通文件.txt").write_text(contract_text, encoding="utf-8")
            cfg = RedactConfig(use_ner="off")
            cfg.material_routing = enabled
            out = td / "out"
            report = run([str(case)], cfg, log=lambda m: None,
                         out_root_override=str(out), max_workers=workers)
            res = {
                "record": _read_docx(out / "询问笔录测试_脱敏.docx"),
                "contract": (out / "采购合同测试_脱敏.txt").read_text(
                    encoding="utf-8"),
                "general": (out / "普通文件_脱敏.txt").read_text(
                    encoding="utf-8"),
                "notes": sorted(n for r in report.results for n in r.notes
                                if "材料类型路由" in n),
            }
            return res
        finally:
            shutil.rmtree(td, ignore_errors=True)

    off = _one(False, 1)
    on1 = _one(True, 1)
    on3 = _one(True, 3)

    check("默认关：笔录询问时间原文保留",
          "2026年3月15日" in off["record"])
    check("默认关：合同金额与账号原文保留",
          "12345.67" in off["contract"]
          and "6222020200001234567" in off["contract"])
    check("默认关不写路由备注", not off["notes"])
    check("开启：笔录启用日期脱敏",
          "2026年3月15日" not in on1["record"])
    check("开启：合同启用金额/账号脱敏",
          "12345.67" not in on1["contract"]
          and "6222020200001234567" not in on1["contract"])
    check("开启：通用材料沿用全局开关（金额/账号不脱）",
          "12345.67" in on1["general"]
          and "6222020200001234567" in on1["general"])
    check("通用材料产物与默认关逐字节一致",
          on1["general"] == off["general"])
    check("替换等长（日期/金额不破坏版式）",
          len(on1["record"]) == len(off["record"])
          and len(on1["contract"]) == len(off["contract"]))
    check("每个文件恰一条路由备注", len(on1["notes"]) == 3,
          f"got={on1['notes']}")
    check("备注含三类标签",
          any("询问/调查笔录" in n for n in on1["notes"])
          and any("合同/协议" in n for n in on1["notes"])
          and any("通用材料" in n for n in on1["notes"]))
    # 注意：假名值依赖共享映射表的分配顺序（文件级并行下哪个文件先抢到
    # seq 不确定），这是 r85 以来的既有设计，不能拿字节比较。这里比的是
    # 「哪些实体被脱敏 + 长度 + 备注」结构指纹；若 contextvar 串味，
    # 通用文件会被误脱敏、或合同文件漏脱，指纹必然不同。
    def _fingerprint(res):
        return (
            "2026年3月15日" in res["record"],
            "12345.67" in res["contract"],
            "6222020200001234567" in res["contract"],
            "12345.67" in res["general"],
            "6222020200001234567" in res["general"],
            len(res["record"]), len(res["contract"]), len(res["general"]),
            tuple(res["notes"]),
        )

    check("并行 workers=3 与串行脱敏结构一致（contextvar 不串味）",
          _fingerprint(on3) == _fingerprint(on1),
          f"serial={_fingerprint(on1)} parallel={_fingerprint(on3)}")
    check("并行下通用材料仍逐字节等于默认关",
          on3["general"] == off["general"])


def test_r124_image_ocr_sidecar() -> None:
    """r124：OCR 文字版覆盖独立图片 + 写盘前残留闸门 + 原子写。

    r119 只做了扫描型 PDF；r124 把独立图片接进同一实现并加写盘前闸门。
    r125 把图片侧开关改为独立的 ocr_sidecar_images（本节断言同步换字段，
    行为不变）；两开关互斥独立性见第 52 节。本轮验证：
      ① 默认关不产出；开启后 PNG/JPEG 都产出且命名一致；
      ② 文字版不含原文敏感串、含脱敏后可读文本、单图不带页码标记；
      ③ 开关不影响主链路：同一 PNG 脱敏稿逐字节一致；
      ④ 未启用 OCR 时不产出（不能凭空造文本）；
      ⑤ 闸门 fail-closed：高置信原文残留拒绝落盘，空文本不产空文件；
      ⑥ 原子写失败不留半成品 / 临时文件；PDF 分页格式与 r119 逐字一致。
    """
    print("\n=== 51. 独立图片 OCR 文字版与残留闸门（r124）===")
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        skip("图片 OCR 文字版", "Pillow 不可用")
        return
    try:
        from redact.formats import ocr as _ocr_mod
        if not _ocr_mod.available():
            skip("图片 OCR 文字版", "OCR 引擎不可用")
            return
    except Exception as exc:
        skip("图片 OCR 文字版", "OCR 模块不可用：%s" % str(exc)[:120])
        return

    import shutil
    from pathlib import Path
    from types import SimpleNamespace
    from unittest import mock

    from redact.config import RedactConfig
    from redact.formats import ocr_sidecar as sc
    from redact.pipeline import run

    img = Image.new("RGB", (1200, 800), "white")
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("C:/Windows/Fonts/simhei.ttf", 28)
    except Exception:
        f = ImageFont.load_default()
    d.text((60, 60), "询问笔录", fill="black", font=f)
    d.text((60, 140), "被询问人：张三丰，身份证号110101199001011237",
           fill="black", font=f)
    d.text((60, 220), "联系电话：13800138000", fill="black", font=f)

    tmp = Path(tempfile.mkdtemp(prefix="img_sidecar_"))
    try:
        case_on = tmp / "case_on"
        case_off = tmp / "case_off"
        case_noocr = tmp / "case_noocr"
        for case in (case_on, case_off, case_noocr):
            case.mkdir()
        img.save(str(case_on / "scan.png"))
        img.save(str(case_on / "photo.jpg"), quality=90)
        img.save(str(case_off / "scan.png"))
        img.save(str(case_noocr / "scan.png"))

        # ① 默认关
        cfg_off = _cfg_all_formats(use_ner="off")
        run([str(case_off)], cfg_off, log=lambda m: None,
            out_root_override=str(tmp / "out_off"))
        out_off = tmp / "out_off"
        check("默认关：图片不产出 OCR 文字版",
              not list(out_off.rglob("*_OCR.txt")))
        png_off = out_off / "scan_脱敏.png"

        # ②③ 开关开：两种保存分支都产出，且主链路字节不变
        cfg_on = _cfg_all_formats(use_ner="off")
        cfg_on.ocr_sidecar_images = True
        rep_on = run([str(case_on)], cfg_on, log=lambda m: None,
                     out_root_override=str(tmp / "out_on"))
        out_on = tmp / "out_on"
        sc_png = out_on / "scan_脱敏_OCR.txt"
        sc_jpg = out_on / "photo_脱敏_OCR.txt"
        check("开关开：PNG 图片产出 OCR 文字版", sc_png.is_file())
        check("开关开：JPEG 图片产出 OCR 文字版", sc_jpg.is_file())
        for label, p in (("PNG", sc_png), ("JPEG", sc_jpg)):
            if p.is_file():
                body = p.read_text(encoding="utf-8")
                check("[%s] 文字版不含原文敏感串" % label,
                      not any(s in body for s in
                              ("张三丰", "110101199001011237", "13800138000")),
                      body[:200])
                check("[%s] 文字版含脱敏后可读文本" % label,
                      "询问笔录" in body and "身份证号" in body, body[:200])
        check("开关不影响主链路（PNG 逐字节一致）",
              png_off.is_file() and (out_on / "scan_脱敏.png").is_file()
              and png_off.read_bytes() == (out_on / "scan_脱敏.png").read_bytes())
        check("单图无页码标记",
              sc_png.is_file()
              and "— 第 1 页 —" not in sc_png.read_text(encoding="utf-8"))
        check("报告备注写明文字版已输出",
              any("已输出 OCR 文字版" in n
                  for r in rep_on.results for n in r.notes))

        # ④ 未启用 OCR
        cfg_noocr = RedactConfig(use_ner="off", use_ocr=False)
        cfg_noocr.ocr_sidecar_images = True
        run([str(case_noocr)], cfg_noocr, log=lambda m: None,
            out_root_override=str(tmp / "out_noocr"))
        check("未启用 OCR 时不产出文字版",
              not list((tmp / "out_noocr").rglob("*_OCR.txt")))

        # ---- 共享模块单元级契约 ----
        safe = SimpleNamespace(entries={})
        path_paged, chk = sc.write_sidecar(
            str(tmp / "unit_脱敏.pdf"),
            [(1, ["甲", "乙"]), (2, ["丙"])], safe, paged=True)
        check("PDF 分页格式与 r119 逐字一致",
              Path(path_paged).read_text(encoding="utf-8")
              == "— 第 1 页 —\n甲\n乙\n\n— 第 2 页 —\n丙\n\n")
        check("无可比对键时闸门不误拦", not chk.blocked)

        path_flat, _ = sc.write_sidecar(
            str(tmp / "unit_脱敏.jpg"), [(None, ["甲", "乙"])], safe,
            paged=False)
        check("图片扁平格式",
              Path(path_flat).read_text(encoding="utf-8") == "甲\n乙\n")

        leak_map = SimpleNamespace(entries={
            ("ID_CARD", "110101199001011237"): "110101199001011238",
            ("PERSON", "张三丰"): "李四光",
        })
        blocked = sc.check_leak(
            ["被询问人：张三丰，身份证号110101199001011237"], leak_map)
        check("⑤ 闸门识别原文残留",
              blocked.blocked and blocked.high_hits >= 1)
        p_leak = tmp / "leak_脱敏.jpg"
        try:
            sc.write_sidecar(
                str(p_leak),
                [(None, ["身份证号110101199001011237"])], leak_map,
                paged=False)
            check("⑤ 高置信残留时拒绝产出", False, "未抛 SidecarLeakError")
        except sc.SidecarLeakError:
            check("⑤ 高置信残留时拒绝产出且不落盘",
                  not Path(sc.sidecar_path(str(p_leak))).exists())

        ok_map = SimpleNamespace(entries={
            ("ID_CARD", "110101199001011237"): "110101199001011238",
        })
        clean = sc.check_leak(["身份证号110101199001011238"], ok_map)
        check("替换后文本通过闸门", not clean.blocked and clean.high_hits == 0)

        try:
            sc.write_sidecar(str(tmp / "empty_脱敏.jpg"),
                             [(None, [])], safe, paged=False)
            check("空 OCR 文本不产出空文件", False, "未抛 SidecarEmptyError")
        except sc.SidecarEmptyError:
            check("空 OCR 文本不产出空文件", True)

        # ⑥ 原子写：替换阶段失败必须可见且不留半成品
        p_atomic = tmp / "atomic_脱敏_OCR.txt"
        with mock.patch.object(sc.os, "replace",
                               side_effect=OSError("disk full")):
            try:
                sc._atomic_write(str(p_atomic), "x")
                check("原子写失败可见", False, "未抛 OSError")
            except OSError:
                check("原子写失败可见", True)
        check("原子写失败不留临时文件",
              not list(tmp.glob(".ocr_sidecar_*.tmp")))
        check("原子写失败不留半成品", not p_atomic.exists())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r125_split_ocr_sidecar() -> None:
    """r125：PDF 与图片 OCR 文字版拆成两个互不联动的开关。

    用户口径：案卷里的图片都是证据材料，不需要逐张转成可检索文字；功能
    可以保留，但必须能从 PDF 开关里独立出来。验证四件事：
      ① 四种组合精确验证产出文字版的文件名集合（不是「至少有一个」）；
      ② 两个开关都不改变主链路产物（PDF / 图片脱敏稿逐字节一致）；
      ③ 历史配置只写 ocr_sidecar 时，图片侧默认关，绝不隐式联动；
      ④ 配置模板/加载、CLI、GUI、网页、图片处理器五处接线齐全。
    """
    print("\n=== 52. PDF / 图片 OCR 文字版双开关（r125）===")
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        skip("双开关", "Pillow 不可用")
        return
    try:
        from redact.formats import ocr as _ocr_mod
        if not _ocr_mod.available():
            skip("双开关", "OCR 引擎不可用")
            return
    except Exception as exc:
        skip("双开关", "OCR 模块不可用：%s" % str(exc)[:120])
        return

    import json
    import shutil
    from pathlib import Path

    from redact.cli import build_parser
    from redact.config import RedactConfig, load_config, save_config_template
    from redact.pipeline import run
    from redact.webgui import _build_cfg

    # ---- ④ 配置层：两个字段独立、默认都关 ----
    cfg_default = RedactConfig(use_ner="off")
    check("默认：PDF 开关关", cfg_default.ocr_sidecar is False)
    check("默认：图片开关关", cfg_default.ocr_sidecar_images is False)
    check("两个开关是独立字段",
          "ocr_sidecar_images" in cfg_default.__dict__
          and "ocr_sidecar" in cfg_default.__dict__)

    tmp = Path(tempfile.mkdtemp(prefix="split_sc_"))
    try:
        tpl = tmp / "config_tpl.json"
        save_config_template(str(tpl))
        tpl_data = json.loads(tpl.read_text(encoding="utf-8"))
        check("配置模板含图片开关且默认关",
              tpl_data.get("ocr_sidecar_images") is False)

        legacy = tmp / "config_legacy.json"
        legacy.write_text(json.dumps({"ocr_sidecar": True}, ensure_ascii=False),
                          encoding="utf-8")
        cfg_legacy = load_config(str(legacy))
        check("③ 历史配置：PDF 开 / 图片默认关",
              cfg_legacy.ocr_sidecar is True
              and cfg_legacy.ocr_sidecar_images is False)
        new_cfg = tmp / "config_new.json"
        new_cfg.write_text(json.dumps({"ocr_sidecar_images": True},
                                      ensure_ascii=False), encoding="utf-8")
        cfg_new = load_config(str(new_cfg))
        check("新配置：只开图片不动 PDF",
              cfg_new.ocr_sidecar_images is True
              and cfg_new.ocr_sidecar is False)

        # ---- CLI / 网页接线 ----
        # CLI 是子命令结构，redact 子命令要求 -i；仅验证参数解析，不执行。
        base_argv = ["redact", "-i", "dummy"]
        a_img = build_parser().parse_args(base_argv + ["--ocr-sidecar-images"])
        a_pdf = build_parser().parse_args(base_argv + ["--ocr-sidecar"])
        a_none = build_parser().parse_args(base_argv)
        check("CLI：图片开关独立",
              a_img.ocr_sidecar_images is True and a_img.ocr_sidecar is False)
        check("CLI：PDF 开关独立",
              a_pdf.ocr_sidecar is True and a_pdf.ocr_sidecar_images is False)
        check("CLI：默认两个都关",
              a_none.ocr_sidecar is False and a_none.ocr_sidecar_images is False)

        w_img = _build_cfg({"ocr_sidecar_images": True})
        w_pdf = _build_cfg({"ocr_sidecar": True})
        w_false = _build_cfg({"ocr_sidecar_images": "false"})
        check("网页：只开图片不动 PDF",
              w_img.ocr_sidecar_images is True and w_img.ocr_sidecar is False)
        check("网页：只开 PDF 不动图片",
              w_pdf.ocr_sidecar is True and w_pdf.ocr_sidecar_images is False)
        check("网页：字符串 false 不当成开启",
              w_false.ocr_sidecar_images is False)

        web_src = (Path(ROOT) / "redact/webgui.py").read_text(encoding="utf-8")
        check("网页：表单/收集/白名单三处接线",
              'id="ocrSidecarImages"' in web_src
              and "ocr_sidecar_images:" in web_src
              and '"ocr_sidecar_images",' in web_src)
        gui_src = (Path(ROOT) / "redact/gui.py").read_text(encoding="utf-8")
        check("GUI：独立复选框与赋值接线",
              "ck_ocr_sidecar_images" in gui_src
              and "cfg.ocr_sidecar_images" in gui_src)
        img_src = (Path(ROOT) / "redact/formats/image_handler.py").read_text(
            encoding="utf-8")
        check("图片处理器只认图片开关",
              'getattr(cfg, "ocr_sidecar_images", False)' in img_src
              and 'getattr(cfg, "ocr_sidecar", False)' not in img_src)

        # ---- ①② 四种组合，语料同时含扫描 PDF 与独立图片 ----
        img = Image.new("RGB", (1200, 800), "white")
        d = ImageDraw.Draw(img)
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/simhei.ttf", 28)
        except Exception:
            f = ImageFont.load_default()
        d.text((60, 60), "询问笔录", fill="black", font=f)
        d.text((60, 140), "被询问人：张三丰，身份证号110101199001011237",
               fill="black", font=f)
        d.text((60, 220), "联系电话：13800138000", fill="black", font=f)

        seed = tmp / "seed"
        seed.mkdir()
        img.save(str(seed / "scan.pdf"), "PDF", resolution=150)
        img.save(str(seed / "photo.jpg"), quality=90)

        combos = (
            ("both_off", False, False, set()),
            ("pdf_only", True, False, {"scan_脱敏_OCR.txt"}),
            ("img_only", False, True, {"photo_脱敏_OCR.txt"}),
            ("both_on", True, True,
             {"scan_脱敏_OCR.txt", "photo_脱敏_OCR.txt"}),
        )
        products = {}
        for name, pdf_on, img_on, expect in combos:
            case = tmp / ("case_" + name)
            shutil.copytree(seed, case)
            out = tmp / ("out_" + name)
            cfg = _cfg_all_formats(use_ner="off")  # r364：验证 OCR 文字版须开图片/PDF
            cfg.ocr_sidecar = pdf_on
            cfg.ocr_sidecar_images = img_on
            rep = run([str(case)], cfg, log=lambda m: None,
                      out_root_override=str(out))
            names = ({p.name for p in out.rglob("*_OCR.txt")}
                     if out.is_dir() else set())
            check("[%s] 文字版产出精确匹配" % name, names == expect,
                  str(sorted(names)))
            check("[%s] 无失败文件" % name, rep is not None and not [
                r.source for r in rep.results if not r.ok and not r.skipped])
            pdf_p = list(out.rglob("scan_脱敏.pdf")) if out.is_dir() else []
            jpg_p = ([p for p in out.rglob("*") if p.is_file()
                      and p.name.startswith("photo_脱敏")
                      and p.suffix.lower() in (".jpg", ".jpeg", ".png")]
                     if out.is_dir() else [])
            products[name] = (
                pdf_p[0].read_bytes() if pdf_p else b"",
                jpg_p[0].read_bytes() if jpg_p else b"",
            )
        base = products["both_off"]
        check("② 四种组合主产物齐全",
              bool(base[0]) and bool(base[1])
              and all(b[0] and b[1] for b in products.values()))
        check("② 两个开关都不改变 PDF 脱敏稿",
              bool(base[0]) and all(b[0] == base[0] for b in products.values()))
        check("② 两个开关都不改变图片脱敏稿",
              bool(base[1]) and all(b[1] == base[1] for b in products.values()))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r131_review_enhance() -> None:
    """第 54 节（r131）：复核台批量同代号 / 撤销栈 / 零原文复核进度。

    硬口径：① 进度文件绝不含原文与默认假名，只存摘要+决策+自定义值；
    ② 绑定 .map 指纹防跨案卷串味；③ 显式开关默认关，默认关时读写都拒绝；
    ④ 不进 RedactConfig、不进 pipeline 热路径（默认链路零字节变化）；
    ⑤ 桌面 GUI 与网页端双端接线齐备，且进度按钮默认禁用。
    """
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _Path

    from redact import review_enhance as re_mod
    from redact import webgui
    from redact.review import ReviewDecision, ReviewPair

    print("\n=== 54. 复核台批量 / 撤销 / 零原文进度（r131）===")

    p = [
        ReviewPair("PERSON", "张伟", "张某"),
        ReviewPair("PHONE", "13800138000", "139****0000"),
        ReviewPair("CASE_NO", "（2026）川01行初12号", "（2026）川01行初**号"),
    ]
    originals = [x.original for x in p]
    pseudonyms = [x.pseudonym for x in p]

    # ---- 1) C 批量同代号 ----
    out = re_mod.apply_batch_pseudonym(p, [2, 0, 0, 99, -1], "某某甲")
    check("① 批量只改选中行且去重/越界忽略",
          [x.decision for x in out] == [
              ReviewDecision.CUSTOM, ReviewDecision.KEEP, ReviewDecision.CUSTOM])
    check("① 批量值一致且入参未被改动",
          out[0].custom_pseudonym == out[2].custom_pseudonym == "某某甲"
          and p[0].decision == ReviewDecision.KEEP and p[2].decision == ReviewDecision.KEEP)
    check("① 批量后条目仍合法", all(x.is_valid() for x in out))
    for bad, label in (("", "空代号"), ("a\nb", "含换行")):
        try:
            re_mod.apply_batch_pseudonym(p, [0], bad)
            check("① %s 被拒绝" % label, False)
        except ValueError:
            check("① %s 被拒绝" % label, True)
    try:
        re_mod.apply_batch_pseudonym(p, [], "某某甲")
        check("① 空选中被拒绝", False)
    except ValueError:
        check("① 空选中被拒绝", True)

    # ---- 2) 撤销栈 ----
    h = re_mod.ReviewHistory(limit=3)
    s0 = h.snapshot(p)
    h.push(s0)
    h.push(h.snapshot(out))
    check("② undo 回到初始状态", h.undo() == s0)
    check("② redo 回到批量后状态", h.redo() == h.snapshot(out))
    check("② 栈尾不可 redo", h.redo() is None and not h.can_redo)
    check("② undo 后再 push 截断 redo 分支",
          (h.undo() is not None and h.push(s0) is None and not h.can_redo))
    h2 = re_mod.ReviewHistory(limit=3)
    for i in range(6):
        h2.push((re_mod.DecisionSnapshot(str(i), ""),))
    check("② 栈容量有上限（防无界增长）", len(h2._states) == 3)
    check("② apply 长度不足时安全截断不崩",
          len(h2.apply(p, (re_mod.DecisionSnapshot("custom", "某乙"),))) == len(p))

    # ---- 3) 零原文进度文件 ----
    map_bytes = b"FAKE-MAP-BYTES-FOR-FINGERPRINT"
    custom_pairs = re_mod.apply_batch_pseudonym(p, [0, 2], "统一代号甲")
    data = re_mod.build_progress_bytes(map_bytes, custom_pairs, 2, enabled=True)
    text = data.decode("utf-8")
    payload = _json.loads(text)
    check("③ 进度文件不含任何原文", all(s not in text for s in originals))
    check("③ 进度文件不含任何默认假名", all(s not in text for s in pseudonyms))
    check("③ 进度文件不含补录明细，只存数量",
          "manual_entries" not in payload and payload["manual_count"] == 2)
    check("③ 条目只含摘要/决策/自定义值三个字段",
          all(set(e) == {"h", "d", "v"} and len(e["h"]) == 64
              for e in payload["entries"]))
    check("③ 声明与版本齐备",
          payload["format"] == re_mod.FORMAT
          and payload["schema_version"] == re_mod.SCHEMA_VERSION
          and "不含任何原文" in payload["notice"])
    check("③ 默认关时构造被拒绝", _raises(
        lambda: re_mod.build_progress_bytes(map_bytes, custom_pairs, enabled=False),
        re_mod.ReviewProgressDisabled))
    check("③ 默认关时解析被拒绝", _raises(
        lambda: re_mod.parse_progress_bytes(data, map_bytes, p, enabled=False),
        re_mod.ReviewProgressDisabled))

    back, miss = re_mod.parse_progress_bytes(data, map_bytes, p, enabled=True)
    check("③ 恢复往返一致（决策与自定义值）",
          miss == 0 and [x.decision for x in back] ==
          [x.decision for x in custom_pairs]
          and [x.custom_pseudonym for x in back] ==
          [x.custom_pseudonym for x in custom_pairs])
    check("③ 恢复后原文/默认假名仍来自当前映射表",
          [x.original for x in back] == originals
          and [x.pseudonym for x in back] == pseudonyms)

    # ---- 4) fail-closed 边界 ----
    bad_cases = [
        ("非 JSON", b"not json"),
        ("顶层非对象", b"[1,2]"),
        ("格式标识不符", _json.dumps({**payload, "format": "other"}).encode()),
        ("版本不符", _json.dumps({**payload, "schema_version": 99}).encode()),
        ("含原文禁止字段", _json.dumps({**payload, "original": "张伟"}).encode()),
        ("条目含禁止字段", _json.dumps({**payload, "entries": [
            {"h": "x" * 64, "d": "keep", "v": "", "original": "张伟"}]}).encode()),
        ("摘要长度非法", _json.dumps({**payload, "entries": [
            {"h": "abc", "d": "keep", "v": ""}] + payload["entries"][1:]}).encode()),
        ("决策值非法", _json.dumps({**payload, "entries": [
            {"h": payload["entries"][0]["h"], "d": "delete", "v": ""}]
            + payload["entries"][1:]}).encode()),
        ("CUSTOM 无值", _json.dumps({**payload, "entries": [
            {"h": payload["entries"][0]["h"], "d": "custom", "v": ""}]
            + payload["entries"][1:]}).encode()),
        ("条目数不符", _json.dumps({**payload, "pair_count": 99}).encode()),
    ]
    for label, raw in bad_cases:
        check("④ %s 拒绝恢复" % label, _raises(
            lambda r=raw: re_mod.parse_progress_bytes(r, map_bytes, p, enabled=True),
            re_mod.ReviewProgressError))
    check("④ 换映射表指纹不符被拒绝", _raises(
        lambda: re_mod.parse_progress_bytes(data, b"ANOTHER-MAP", p, enabled=True),
        re_mod.ReviewProgressError))
    tampered = _json.dumps({**payload, "entries": [
        {"h": "0" * 64, "d": "keep", "v": ""}] + payload["entries"][1:]}).encode()
    _back, unmatched = re_mod.parse_progress_bytes(
        tampered, map_bytes, p, enabled=True)
    check("④ 摘要未匹配条目保持默认并计数", unmatched == 1 and _back[0].decision == "keep")

    # ---- 5) 桌面端原子写盘 ----
    tmp = _tf.mkdtemp(prefix="redact_r131_")
    path = os.path.join(tmp, "进度.review.json")
    saved = re_mod.save_review_progress(path, map_bytes, custom_pairs, 1, enabled=True)
    disk = _Path(saved).read_text(encoding="utf-8")
    check("⑤ 写盘内容零原文且可往返",
          all(s not in disk for s in originals + pseudonyms)
          and re_mod.parse_progress_bytes(
              _Path(saved).read_bytes(), map_bytes, p, enabled=True)[1] == 0)
    check("⑤ 原子写后临时文件已清理",
          not [x for x in _Path(tmp).iterdir() if x.name.startswith(".review_progress_")])
    check("⑤ 默认关时不产生任何文件", _raises(
        lambda: re_mod.save_review_progress(
            os.path.join(tmp, "nope.json"), map_bytes, custom_pairs, enabled=False),
        re_mod.ReviewProgressDisabled)
        and not os.path.exists(os.path.join(tmp, "nope.json")))
    restored, _m = re_mod.restore_review_progress(
        saved, map_bytes, p, enabled=True)
    check("⑤ 读盘恢复一致",
          [x.custom_pseudonym for x in restored] ==
          [x.custom_pseudonym for x in custom_pairs])
    check("⑤ 默认路径与映射表同目录",
          os.path.dirname(re_mod.progress_path_for("/tmp/x.map"))
          == os.path.dirname(os.path.abspath("/tmp/x.map")))

    # ---- 6) 网页端接口（不起服务，直接调纯函数） ----
    id_card = _valid_id_18("510104198801011234")
    src = os.path.join(tmp, "笔录.txt")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(f"当事人：张  伟，身份证号{id_card}，联系电话 13800138000。")
    cfg = RedactConfig()
    cfg.use_ner = "off"
    cfg.write_mapping = True
    cfg.password = cfg.password or "test-pw123"  # r335：落盘须密码
    rep = pipeline.run([src], cfg, log=lambda m: None)
    real_map = open(rep.mapping_files[0], "rb").read()
    loaded = webgui._review_load_pairs([("mapping", "m.map", real_map),
                                        ("password", None, b"test-pw123")])
    check("⑥ 网页端载入映射表成功", loaded.get("ok") is True, str(loaded)[:120])
    n = len(loaded.get("pairs", []))
    decs = [{"i": i, "decision": "custom", "custom": "网页统一代号"}
            for i in range(n)]
    save_parts = [
        ("mapping", "m.map", real_map), ("password", None, b"test-pw123"),
        ("enabled", None, b"true"), ("manual_count", None, b"1"),
        ("decisions", None, _json.dumps(decs).encode("utf-8")),
    ]
    saved_web = webgui._review_progress_save(save_parts)
    check("⑥ 网页端保存返回可下载进度文件",
          saved_web.get("ok") is True and saved_web.get("content"), str(saved_web)[:120])
    web_text = saved_web.get("content", "")
    check("⑥ 网页端进度文件零原文",
          all(s not in web_text for s in
              [x["original"] for x in loaded.get("pairs", [])]))
    restore_parts = [
        ("mapping", "m.map", real_map), ("password", None, b"test-pw123"),
        ("enabled", None, b"true"),
        ("progress", "进度.review.json", web_text.encode("utf-8")),
    ]
    got_web = webgui._review_progress_restore(restore_parts)
    check("⑥ 网页端恢复返回全量决策",
          got_web.get("ok") is True and len(got_web.get("decisions", [])) == n
          and got_web["decisions"][0]["custom"] == "网页统一代号",
          str(got_web)[:160])
    off_parts = [x if x[0] != "enabled" else ("enabled", None, b"false")
                 for x in save_parts]
    check("⑥ 未勾选时网页端保存被拒绝",
          webgui._review_progress_save(off_parts).get("ok") is False)
    check("⑥ 未勾选时网页端恢复被拒绝",
          webgui._review_progress_restore([
              x if x[0] != "enabled" else ("enabled", None, b"false")
              for x in restore_parts]).get("ok") is False)
    check("⑥ 网页端换映射表拒绝恢复",
          webgui._review_progress_restore([
              x if x[0] != "mapping" else ("mapping", "m.map", b"OTHER")
              for x in restore_parts]).get("ok") is False)

    # ---- 7) 默认链路零影响 + 双端接线静态守护 ----
    cfg_fields = set(RedactConfig.__dataclass_fields__)
    check("⑦ RedactConfig 未新增开关（矩阵零影响）",
          not any("review" in k or "progress" in k for k in cfg_fields))
    pipeline_src = _Path(ROOT, "redact", "pipeline.py").read_text(encoding="utf-8")
    check("⑦ pipeline 未引用 review_enhance（不进热路径）",
          "review_enhance" not in pipeline_src)
    gui_src = _Path(ROOT, "redact", "gui.py").read_text(encoding="utf-8")
    web_src = _Path(ROOT, "redact", "webgui.py").read_text(encoding="utf-8")
    check("⑦ 桌面端四处接线齐备",
          all(k in gui_src for k in (
              "QAbstractItemView.ExtendedSelection", "_review_batch_apply",
              "_review_undo", "_review_redo", "_review_progress_save",
              "_review_progress_restore", "cb_review_progress")))
    check("⑦ 桌面端进度开关默认关且按钮默认禁用",
          "self.cb_review_progress.setChecked(False)" in gui_src
          and "self.btn_review_progress_save.setEnabled(False)" in gui_src)
    check("⑦ 网页端两接口与前端开关齐备",
          all(k in web_src for k in (
              "/api/review_progress_save", "/api/review_progress_restore",
              "rvBatchApply", "rvUndo", "rvRedo", "rvProgressEnabled",
              "rvProgressSave", "rvProgressRestore")))
    check("⑦ 网页端进度按钮默认禁用",
          'id="rvProgressSave" type="button" disabled' in web_src
          and 'id="rvProgressRestore" type="button" disabled' in web_src)
    check("⑦ 核心模块零联网、零原文写盘调用",
          not any(k in _Path(ROOT, "redact", "review_enhance.py").read_text(
              encoding="utf-8") for k in (
                  "urlopen", "requests.", "httpx", "socket.", "urllib.request")))


def test_r128_pdfium_status() -> None:
    """r128：随包 PDFium 安全基线运行时自检（只读、异常回退、关于页可见、零联网）。

    覆盖四条硬口径（r143 双 CVE 基线 + r144 更正）：① CVE-2026-110155 首现
    8100（r143 误写 8059 致对 8076 误报「已含」，r144 修正）、CVE-2026-118345
    首现 8078.73（r146 校正：PDFium UAF/CWE-416，非 OpenJPEG/8125），build 不低于各自基线即判已含修复；② 非法
    JSON / 非对象 / 缺文件 / 字段类型错误一律回退 unknown 而不抛异常；
    ③ 关于页展示状态行且不含任何案卷原文；④ dep_audit 模块本身无联网、
    无写文件调用。
    """
    print("\n=== 53. 随包 PDFium 版本自检（r128/r143）===")
    import json
    import shutil
    import tempfile
    from pathlib import Path

    from redact import about, dep_audit

    check("① 双 CVE 基线常量正确",
          dep_audit.CVE_BASELINES[0].cve_id == "CVE-2026-110155"
          and dep_audit.CVE_BASELINES[0].fix_first_build == 8100
          and dep_audit.CVE_BASELINES[1].cve_id == "CVE-2026-118345"
          and dep_audit.CVE_BASELINES[1].fix_first_build == 8078.73)
    tmp = Path(tempfile.mkdtemp(prefix="r128_dep_"))
    try:
        def _write(name: str, text: str) -> Path:
            p = tmp / name
            p.write_text(text, encoding="utf-8")
            return p

        fixed = _write("v8138.json", json.dumps({
            "major": 157, "minor": 0, "build": 8138, "patch": 0,
            "origin": "pdfium-binaries"}))
        s = dep_audit.status_from_version_json(fixed)
        check("① build 8138(5.15.0/5.15.1) 双 CVE 均已修复",
              s.available and s.has_cve_fix and s.build == 8138
              and all(f for _, f, _ in s.cve_status)
              and "已含" in s.note)
        check("① 版本号含 8138 且说明构建来源",
              "8138" in s.version and "pdfium-binaries" in s.note)

        bundled = _write("v8076.json", json.dumps({
            "major": 156, "minor": 0, "build": 8076, "patch": 0,
            "origin": "pdfium-binaries"}))
        s2 = dep_audit.status_from_version_json(bundled)
        # 随包真实状态（r144 更正）：8076 早于 110155(8100) 且早于 118345(8078.73)
        # → 两个 CVE 均未含修复（r143 曾误报 110155 已含，已修正）。
        check("① build 8076 两 CVE 均未含修复（如实暴露缺口）",
              s2.available and not s2.has_cve_fix
              and "⚠" in s2.note
              and "CVE-2026-110155" in s2.note and "CVE-2026-118345" in s2.note
              and "8100" in s2.note and "8078.73" in s2.note
              and "已含" not in s2.note)
        check("① 逐 CVE 状态元组正确（四基线全列）",
              s2.cve_status == (
                  ("CVE-2026-110155", False, 8100),
                  ("CVE-2026-118345", False, 8078.73),
                  ("CVE-2026-113022", False, 8078.47),
                  ("CVE-2026-121113", False, 8103.38)))

        edge_8059 = _write("v8059.json", json.dumps({"build": 8059}))
        check("① 边界 build 8059 早于全部修复（四 CVE 均未含；113022/121113 亦未含）",
              dep_audit.status_from_version_json(edge_8059).cve_status
              == (("CVE-2026-110155", False, 8100),
                  ("CVE-2026-118345", False, 8078.73),
                  ("CVE-2026-113022", False, 8078.47),
                  ("CVE-2026-121113", False, 8103.38)))
        edge_8079 = _write("v8079.json", json.dumps({"build": 8079}))
        check("① 边界 build 8079：118345/113022 已修复但 110155/121113 未修复",
              dep_audit.status_from_version_json(edge_8079).cve_status
              == (("CVE-2026-110155", False, 8100),
                  ("CVE-2026-118345", True, 8078.73),
                  ("CVE-2026-113022", True, 8078.47),
                  ("CVE-2026-121113", False, 8103.38))
              and not dep_audit.status_from_version_json(edge_8079).has_cve_fix)
        edge_8100 = _write("v8100.json", json.dumps({"build": 8100}))
        check("① 边界 build 8100：110155/118345/113022 已修复，121113 未修复",
              (not dep_audit.status_from_version_json(edge_8100).has_cve_fix)
              and dep_audit.status_from_version_json(edge_8100).cve_status
              == (("CVE-2026-110155", True, 8100),
                  ("CVE-2026-118345", True, 8078.73),
                  ("CVE-2026-113022", True, 8078.47),
                  ("CVE-2026-121113", False, 8103.38)))

        cases = [
            ("非法 JSON", _write("bad.json", "{not json"), "JSONDecodeError"),
            ("顶层非对象", _write("list.json", "[1, 2]"), "ValueError"),
            ("缺 build 字段", _write("nobuild.json", json.dumps({"major": 159})), "KeyError"),
            ("build 类型错误", _write("badtype.json", json.dumps({"build": "abc"})), "ValueError"),
            ("文件不存在", tmp / "missing.json", "FileNotFoundError"),
            ("空文件", _write("empty.json", ""), "JSONDecodeError"),
        ]
        for label, path, _kind in cases:
            r = dep_audit.status_from_version_json(path)
            check("② %s 回退 unknown 且不抛异常" % label,
                  not r.available and r.build is None
                  and "无法判断" in r.note)

        check("② read_pdfium_status 支持注入路径",
              dep_audit.read_pdfium_status(fixed).has_cve_fix)
        real = dep_audit.read_pdfium_status()
        check("② 真实安装可读到版本（或明确 unknown）",
              (real.available and real.build is not None)
              or (not real.available and "无法判断" in real.note))

        txt = about.summary_text("1.0.72-20261108")
        check("③ 关于页含版本号与完全离线声明",
              "1.0.72-20261108" in txt and "完全离线" in txt)
        check("③ 关于页含 PDFium 状态行", "PDFium" in txt)
        check("③ 状态行不携带任何案卷原文",
              all(w not in txt for w in (
                  "迟荣海", "370102196301024517", "13805311234")))

        src = Path(dep_audit.__file__).read_text(encoding="utf-8")

        # J799：J783 在源码里登记 urllib.request 等审计特征串，旧「源码含
        # 关键词即失败」断言会误报；改为 AST 只抓真实调用，离线口径不放松。
        net_calls = _dep_audit_net_calls(src)
        check("④ dep_audit 无联网关键词", not net_calls, repr(net_calls[:5]))
        check("④ dep_audit 无写文件调用",
              ".write_text(" not in src and ".write_bytes(" not in src
              and "os.replace" not in src)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r235_onnx_status() -> None:
    """r235：ONNX / onnxruntime 生态 CVE 判定基线（只读、异常回退、关于页可见）。

    覆盖：① ONNX_CVE_NOTES 注册表六条 CVE 结构正确；② 本机已装 onnxruntime
    时状态可用且逐条判定不受影响；③ 未装时优雅回退不抛异常；④ 聚合接口
    含 onnx 键；⑤ 关于页新增 onnxruntime 状态行；⑥ 判定措辞含威胁模型
    关键词（离线 / 受信模型）且无联网、无写文件调用。
    """
    print("\n=== 79. ONNX 生态 CVE 判定基线（r235）===")
    from pathlib import Path

    from redact import about, dep_audit

    ids = [n.cve_id for n in dep_audit.ONNX_CVE_NOTES]
    check("① 注册表含六条已知 CVE",
          len(dep_audit.ONNX_CVE_NOTES) == 6
          and "CVE-2026-0994" in ids and "CVE-2026-44512" in ids
          and "CVE-2026-14647" in ids and "CVE-2026-115922" in ids
          and "CVE-2026-93753" in ids and "CVE-2026-102276" in ids
          and all(n.trigger and n.product_verdict and n.severity
                  for n in dep_audit.ONNX_CVE_NOTES))

    s = dep_audit.read_onnx_status()
    if s.available:
        check("② 本机 onnxruntime 状态可用且逐条判定不受影响",
              s.available and s.version and s.not_affected
              and len(s.cve_status) == 6
              and all(v for _, v in s.cve_status))
    else:
        # r347 措辞同步：note 不再说「未安装」（打包环境元数据不可读是常态）
        check("② onnxruntime 元数据不可读时按威胁模型判定（无 ONNX 攻面）",
              "元数据不可读" in s.note and "不存在 ONNX 攻击面" in s.note,
              s.note[:80])
    if s.available:
        check("② 判定措辞含威胁模型关键词",
              "离线" in s.note and "受信模型" in s.note
              and "CVE-2026-115922" in s.note)

    # 未装 onnxruntime 的回退路径：让 importlib.metadata.version 抛异常
    import builtins
    _real_meta = builtins.__import__
    import importlib.metadata as _meta

    def _fake_version(name):
        if name == "onnxruntime":
            raise ModuleNotFoundError("No module named 'onnxruntime'")
        return _meta.version(name)

    _orig_version = _meta.version
    _meta.version = _fake_version
    try:
        s2 = dep_audit.read_onnx_status()
    finally:
        _meta.version = _orig_version
    # r359：r347 关于页不再误报组件缺失；元数据不可读时优雅回退的守护
    # 意图不变，仅文案从「未安装」改为「版本元数据不可读」。
    check("③ onnxruntime 元数据不可读时优雅回退不抛异常",
          not s2.available and not s2.not_affected
          and "版本元数据不可读" in s2.note
          and "不存在 ONNX 攻击面" in s2.note)

    agg = dep_audit.read_dependency_status()
    check("④ 聚合接口含 onnx 键",
          "onnx" in agg and "pdfium" in agg and "pypdf" in agg)

    txt = about.summary_text("1.0.119-20261115")
    check("⑤ 关于页含 onnxruntime 状态行",
          "onnxruntime" in txt and "1.0.119-20261115" in txt)
    check("⑤ 状态行不携带任何案卷原文",
          all(w not in txt for w in (
              "迟荣海", "370102196301024517", "13805311234")))

    src = Path(dep_audit.__file__).read_text(encoding="utf-8")
    # J799：同 ④，改 AST 调用检测，避免登记在源码文本里的特征串误报。
    net_calls = _dep_audit_net_calls(src)
    check("⑥ dep_audit 仍无联网关键词", not net_calls, repr(net_calls[:5]))
    check("⑥ dep_audit 仍无写文件调用",
          ".write_text(" not in src and ".write_bytes(" not in src
          and "os.replace" not in src)


def test_r180_origin_provenance() -> None:
    """r180：version.json origin 来源校验（启发式 provenance 信号，不阻断主链路）。

    覆盖：① 真实随包 origin=sourcebuild-toolchained 命中已知标记 → provenance_ok；
    ② 伪造/未知 origin、缺失 origin 均判来源存疑 → provenance_ok=False；
    ③ PdfiumStatus 含 provenance / provenance_ok 字段；④ note 反映来源校验结论。
    """
    print("\n=== 54. version.json 来源校验（r180）===")
    import json
    import tempfile
    from pathlib import Path

    from redact import dep_audit

    tmp = Path(tempfile.mkdtemp(prefix="r180_dep_"))
    try:
        def _write(name: str, data: dict) -> Path:
            p = tmp / name
            p.write_text(json.dumps(data), encoding="utf-8")
            return p

        real = _write("real.json", {
            "major": 159, "minor": 0, "build": 8149, "patch": 0,
            "origin": "sourcebuild-toolchained"})
        s_real = dep_audit.status_from_version_json(real)
        check("① 真实 origin 命中已知标记 → provenance_ok",
              s_real.provenance == "sourcebuild-toolchained"
              and s_real.provenance_ok is True
              and "来源校验通过" in s_real.note)

        fake = _write("fake.json", {
            "major": 159, "minor": 0, "build": 8149, "patch": 0,
            "origin": "some-unknown-mirror"})
        s_fake = dep_audit.status_from_version_json(fake)
        check("② 伪造/未知 origin → 来源存疑",
              s_fake.provenance == "some-unknown-mirror"
              and s_fake.provenance_ok is False
              and "来源存疑" in s_fake.note)

        miss = _write("miss.json", {
            "major": 159, "minor": 0, "build": 8149, "patch": 0})
        s_miss = dep_audit.status_from_version_json(miss)
        check("② 缺失 origin → 来源存疑（不为空串掩盖）",
              s_miss.provenance_ok is False)

        # 来源校验只做诊断提示，不改变 CVE 判定（8149 仍全部已含修复）。
        check("③ 来源校验不干扰 CVE 判定",
              s_fake.has_all_cve_fixes is True
              and s_miss.has_all_cve_fixes is True)
        check("③ PdfiumStatus 含 provenance / provenance_ok 字段",
              hasattr(s_real, "provenance")
              and hasattr(s_real, "provenance_ok"))
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_r133_atomic_and_progress_limits() -> None:
    """第 55 节（r133）：统一原子写信源 + 复核进度 fail-closed 加固。

    硬口径：① 临时文件名由 mkstemp 唯一生成，消除 r132 记录的 pid 固定名
    并发竞态；② 文本写入保留平台换行语义，OCR 文字版产物逐字节不变；
    ③ 进度文件增加大小/条目上限、重复摘要冲突拒绝，零原文口径不回退；
    ④ atomic 与 review_enhance 都不进 pipeline 默认链路，配置字段不增加。
    """
    import json as _json
    import os as _os
    import tempfile as _tf
    import threading as _threading
    from pathlib import Path as _Path
    from unittest import mock as _mock

    from redact import atomic
    from redact import review_enhance as re_mod
    from redact.formats import ocr_sidecar as sc
    from redact.review import ReviewDecision, ReviewPair

    def _raises(fn, exc_type):
        try:
            fn()
        except exc_type:
            return True
        except Exception:
            return False
        return False

    print("\n=== 55. 原子写统一信源 / 进度上限与冲突拒绝（r133）===")
    tmp = _Path(_tf.mkdtemp(prefix="redact_r133_"))
    try:
        # ---- 1) 统一信源基础行为 ----
        p_text = tmp / "t.txt"
        atomic.atomic_write(str(p_text), "a\nb\n",
                            prefix=".review_progress_", fsync=False)
        check("① 文本写入内容正确",
              "a\nb\n" in p_text.read_text(encoding="utf-8"))
        p_bytes = tmp / "b.bin"
        atomic.atomic_write(str(p_bytes), b"\x00\x01\x02")
        check("① 字节写入逐字节一致", p_bytes.read_bytes() == b"\x00\x01\x02")
        check("① 文本模式保留平台换行语义",
              p_text.read_bytes() == "a\nb\n".encode("utf-8").replace(
                  b"\n", _os.linesep.encode()))
        check("① 写后无临时文件残留",
              not list(tmp.glob(".review_progress_*.tmp")))

        # ---- 2) 唯一临时名：同目录并发写不同目标，互不覆盖 ----
        errors = []
        results = {}

        def _concurrent_write(i):
            target = tmp / ("con_%d.txt" % i)
            try:
                atomic.atomic_write(str(target), "payload-%d" % i,
                                    prefix=".review_progress_", fsync=False)
                results[i] = target.read_text(encoding="utf-8")
            except Exception as exc:  # 并发断言只收集，不吞掉断言本身
                errors.append(exc)

        threads = [_threading.Thread(target=_concurrent_write, args=(i,))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        check("② 并发写无异常", not errors)
        check("② 并发写各自内容正确（pid 固定名会互踩）",
              all(results.get(i) == "payload-%d" % i for i in range(8)))
        check("② 并发写无临时文件残留",
              not list(tmp.glob(".review_progress_*.tmp")))

        # ---- 3) 失败路径：replace 抛错时不留半成品 ----
        p_fail = tmp / "fail.txt"
        with _mock.patch.object(atomic.os, "replace",
                                side_effect=OSError("disk full")):
            check("③ 原子写失败可见",
                  _raises(lambda: atomic.atomic_write(
                      str(p_fail), "x", prefix=".review_progress_",
                      fsync=False), OSError))
        check("③ 失败后无临时文件",
              not list(tmp.glob(".review_progress_*.tmp")))
        check("③ 失败后无半成品", not p_fail.exists())

        # ---- 4) 参数校验 ----
        check("④ 非法 payload 类型拒绝",
              _raises(lambda: atomic.atomic_write(str(tmp / "x"), 123),
                      TypeError))
        check("④ 含路径分隔符的前缀拒绝",
              _raises(lambda: atomic.atomic_write(
                  str(tmp / "x"), "x", prefix="../bad"), ValueError))

        # ---- 5) sidecar 复用统一信源且产物字节不变 ----
        p_sc = tmp / "sc.txt"
        sc._atomic_write(str(p_sc), "第一行\n第二行\n")
        expected = ("第一行\n第二行\n".encode("utf-8")
                    .replace(b"\n", _os.linesep.encode()))
        check("⑤ sidecar 换行与编码逐字节不变",
              p_sc.read_bytes() == expected)
        check("⑤ sidecar 临时文件已清理",
              not list(tmp.glob(".ocr_sidecar_*.tmp")))
        check("⑤ sidecar 已复用统一信源",
              "atomic_write" in _Path(sc.__file__).read_text(encoding="utf-8"))

        # ---- 6) 进度文件上限与冲突 ----
        mb = b"r133-map-bytes"
        pairs = [ReviewPair("PERSON", "张伟", "张某"),
                 ReviewPair("PHONE", "13800138000", "139****0000")]
        raw = re_mod.build_progress_bytes(mb, pairs, enabled=True)
        check("⑥ 进度文件仍零原文", "张伟" not in raw.decode("utf-8"))
        check("⑥ 上限常量取值合理",
              re_mod.MAX_PROGRESS_BYTES >= 1024 * 1024
              and re_mod.MAX_PROGRESS_ENTRIES >= 1000)
        too_big = b"x" * (re_mod.MAX_PROGRESS_BYTES + 1)
        check("⑥ 解析超大字节拒绝",
              _raises(lambda: re_mod.parse_progress_bytes(
                  too_big, mb, pairs, enabled=True),
                  re_mod.ReviewProgressError))
        with _mock.patch.object(re_mod, "MAX_PROGRESS_BYTES", 16):
            check("⑥ 生成字节超上限拒绝",
                  _raises(lambda: re_mod.build_progress_bytes(
                      mb, pairs, enabled=True), re_mod.ReviewProgressError))
            check("⑥ 解析字节超上限拒绝",
                  _raises(lambda: re_mod.parse_progress_bytes(
                      raw, mb, pairs, enabled=True),
                      re_mod.ReviewProgressError))
        with _mock.patch.object(re_mod, "MAX_PROGRESS_ENTRIES", 1):
            check("⑥ 生成条目数超上限拒绝",
                  _raises(lambda: re_mod.build_progress_bytes(
                      mb, pairs, enabled=True), re_mod.ReviewProgressError))
            check("⑥ 恢复条目数超上限拒绝",
                  _raises(lambda: re_mod.parse_progress_bytes(
                      raw, mb, pairs, enabled=True),
                      re_mod.ReviewProgressError))

        payload = _json.loads(raw.decode("utf-8"))
        conflict = dict(payload["entries"][0])
        conflict["d"] = ReviewDecision.CUSTOM
        conflict["v"] = "冲突值"
        payload["entries"][1] = conflict
        conflicted = _json.dumps(payload, ensure_ascii=False).encode("utf-8")
        check("⑥ 重复摘要冲突拒绝恢复",
              _raises(lambda: re_mod.parse_progress_bytes(
                  conflicted, mb, pairs, enabled=True),
                  re_mod.ReviewProgressError))
        dup_bad = [
            ReviewPair("PERSON", "张伟", "张某",
                       decision=ReviewDecision.CUSTOM, custom_pseudonym="甲"),
            ReviewPair("PERSON", "张伟", "张某",
                       decision=ReviewDecision.CUSTOM, custom_pseudonym="乙"),
        ]
        check("⑥ 保存时冲突决策拒绝",
              _raises(lambda: re_mod.build_progress_bytes(
                  mb, dup_bad, enabled=True), re_mod.ReviewProgressError))
        dup_ok = [dup_bad[0], dup_bad[0]]
        check("⑥ 重复摘要但决策一致不误伤",
              bool(re_mod.build_progress_bytes(mb, dup_ok, enabled=True)))
        big_path = tmp / "big.review.json"
        big_path.write_bytes(b"x" * (re_mod.MAX_PROGRESS_BYTES + 1))
        check("⑥ 桌面读盘前拦截超大文件",
              _raises(lambda: re_mod.restore_review_progress(
                  str(big_path), mb, pairs, enabled=True),
                  re_mod.ReviewProgressError))

        # ---- 7) 并发保存进度不互踩（r132 已知边界 ② 已修）----
        save_errors = []
        save_paths = {}

        def _concurrent_save(i):
            target = tmp / ("progress_%d.json" % i)
            try:
                re_mod.save_review_progress(
                    str(target), mb, pairs, 0, enabled=True)
                save_paths[i] = target.read_bytes()
            except Exception as exc:
                save_errors.append(exc)

        threads = [_threading.Thread(target=_concurrent_save, args=(i,))
                   for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        check("⑦ 并发保存无异常", not save_errors)
        check("⑦ 并发保存每份都可解析",
              all(i in save_paths and re_mod.parse_progress_bytes(
                  save_paths[i], mb, pairs, enabled=True)[1] == 0
                  for i in range(6)))
        check("⑦ 并发保存无临时文件残留",
              not list(tmp.glob(".review_progress_*.tmp")))

        # ---- 8) 静态守护 ----
        root = _Path(re_mod.__file__).resolve().parents[1]
        pipeline_src = (root / "redact" / "pipeline.py").read_text(
            encoding="utf-8")
        check("⑧ pipeline 不引用 atomic / review_enhance",
              "atomic" not in pipeline_src
              and "review_enhance" not in pipeline_src)
        atomic_src = (root / "redact" / "atomic.py").read_text(
            encoding="utf-8")
        check("⑧ atomic 零联网关键词",
              not any(k in atomic_src for k in (
                  "requests", "urllib", "httpx", "socket",
                  "http://", "https://", "urlopen", "aiohttp")))
        from dataclasses import fields as _fields
        from redact.config import RedactConfig as _Cfg
        names = {f.name for f in _fields(_Cfg)}
        check("⑧ RedactConfig 未新增 r133 开关",
              not any(k in names for k in (
                  "atomic_write", "review_progress", "r133_enabled")))
        saved = re_mod.save_review_progress(
            str(tmp / "final.json"), mb, pairs, 0, enabled=True)
        disk = _Path(saved).read_text(encoding="utf-8")
        check("⑧ 写盘后仍零原文与默认假名",
              all(s not in disk for s in (
                  "张伟", "张某", "13800138000", "139****0000")))
    finally:
        import shutil as _shutil
        _shutil.rmtree(tmp, ignore_errors=True)


def test_r136_formula_transform() -> None:
    """第 56 节（r136）：金额/日期公式变形（全文同公式保比例）。

    硬口径：① 同一案卷共享同一系数与整年平移量，同种子可复现；
    ② 替换串严格等长（redact_blocks 三层硬断言），金额按原文精度
       四舍五入、日期只平移年份；③ 无法等长表达时显式回退既有假名；
    ④ 与身份证联动的出生日期仍走 r119 生日链，不被公式覆盖；
    ⑤ 默认关时连 formula 模块都不导入、默认链路候选集合零变化；
    ⑥ 完全离线、配置字段默认 False、双端与 CLI 接线齐备。
    """
    import json as _json
    import re as _re
    import tempfile as _tf
    from fractions import Fraction as _Fraction
    from pathlib import Path as _Path

    from redact import formula
    from redact import engine as _engine_mod
    from redact import rules as _rules_mod
    from redact.config import RedactConfig, save_config_template
    from redact.engine import RedactionEngine, apply_spans_to_chars
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    print("\n=== 56. 金额/日期公式变形 · 全文同公式保比例（r136）===")

    # ---- 1) 计划派生：确定性、种子敏感、参数范围 ----
    p1 = formula.derive_plan("案卷A|笔录.txt|决定书.txt")
    p2 = formula.derive_plan("案卷A|笔录.txt|决定书.txt")
    p3 = formula.derive_plan("案卷B|笔录.txt|决定书.txt")
    check("① 同种子派生完全相同的公式", p1 == p2)
    check("① 不同案卷公式不同", p1 != p3)
    check("① 系数落在 1.2~1.8",
          _Fraction(12, 10) <= p1.ratio <= _Fraction(18, 10))
    check("① 平移落在 1~5 整年", 1 <= p1.year_shift <= 5)
    check("① 种子摘要不含原文", len(p1.seed_digest) == 16
          and "笔录" not in p1.seed_digest)
    check("① 系数用有理数精确表达",
          isinstance(p1.ratio, _Fraction))

    # ---- 2) 金额：同公式、等长、精度内保比例、格式保留 ----
    plan = formula.FormulaPlan(_Fraction(3, 2), 3, "testplan")
    cases = ("100", "40", "0.5", "12,345.67", "¥1,200.00元", "8.50万元")
    for src in cases:
        out = formula.transform_amount(src, plan)
        check(f"② 金额等长 {src}", out is None or len(out) == len(src))
        check(f"② 金额不等于原文 {src}", out is None or out != src)
    check("② 千分位与货币/单位按原格式写回",
          formula.transform_amount("¥1,200.00元", plan) == "¥1,800.00元")
    check("② 显式回退：整数位数溢出",
          formula.transform_amount("9999", plan) is None)
    check("② 显式回退：零值无法脱敏",
          formula.transform_amount("0", plan) is None)
    check("② 显式回退：非金额串",
          formula.transform_amount("abc", plan) is None)
    check("② 显式回退：纯数字无小数但缩放溢出",
          formula.transform_amount("9999", plan) is None)

    def _num(text):
        m = _re.search(r"\d[\d,]*(?:\.\d+)?", text)
        return _Fraction(m.group(0).replace(",", "")) if m else None

    for src, quantum in (("100", _Fraction(1)), ("40", _Fraction(1)),
                         ("0.5", _Fraction(1, 10)),
                         ("12,345.67", _Fraction(1, 100))):
        out = formula.transform_amount(src, plan)
        x, y = _num(src), _num(out)
        check(f"② 同系数且误差不超原文最小单位 {src}",
              x is not None and y is not None
              and abs(y - x * plan.ratio) <= quantum)

    # ---- 3) 日期：整年平移、月日原样保位数、非法日历回退 ----
    d_out = formula.transform_date("2026年5月12日", plan)
    check("③ 日期整体平移且严格等长",
          d_out == "2023年5月12日" and len(d_out) == len("2026年5月12日"))
    d2 = formula.transform_date("2026年6月12日", plan)
    dp_src = _engine_mod._parse_date_parts("2026年6月12日")
    dp_out = _engine_mod._parse_date_parts(d2 or "")
    check("③ 两个日期平移量相同（间隔保持）",
          dp_out is not None and dp_src is not None
          and dp_out.y == dp_src.y - plan.year_shift
          and dp_out.mo == dp_src.mo and dp_out.d == dp_src.d)
    check("③ 1 位月/日原位数不变",
          formula.transform_date("1999年1月1日", plan) == "1996年1月1日")
    check("③ 闰日落到平年显式回退",
          formula.transform_date("2024-02-29", plan) is None)
    check("③ 出生年月（无日）显式回退",
          formula.transform_date("2026年1月", plan) is None)
    check("③ 非日期串显式回退",
          formula.transform_date("not-a-date", plan) is None)
    check("③ 连字符写法等长",
          formula.transform_date("2025-11-01", plan) == "2022-11-01")

    # ---- 4) 默认关：零加载、零候选变化 ----
    cfg_off = RedactConfig()
    check("④ 新开关默认 False", cfg_off.formula_transform is False)
    eng_off = RedactionEngine(cfg_off)
    check("④ 默认关不加载公式模块与计划",
          eng_off._formula_mod is None and eng_off._formula_plan is None)
    eng_src = _Path(ROOT, "redact", "engine.py").read_text(encoding="utf-8")
    check("④ formula 为开关内局部导入",
          'if getattr(cfg, "formula_transform", False):' in eng_src
          and "from . import formula as _formula_mod" in eng_src)
    short_text = "货值 40 元，单价 0.5 元。"
    cfg_amt = RedactConfig()
    cfg_amt.enabled = list(cfg_amt.enabled) + ["AMOUNT"]
    hits_off = _rules_mod.match_rules(FoldedText(short_text).folded, cfg_amt)
    check("④ 默认关不产生短金额候选（既有门控不变）",
          not any(h.type == "AMOUNT" for h in hits_off))
    cfg_amt.formula_transform = True
    hits_on = _rules_mod.match_rules(FoldedText(short_text).folded, cfg_amt)
    check("④ 开启后短金额参与识别",
          sum(1 for h in hits_on if h.type == "AMOUNT") >= 2)
    bare = _rules_mod.match_rules(FoldedText("第 12 页").folded, cfg_amt)
    check("④ 裸短数字仍不被误判为金额",
          not any(h.type == "AMOUNT" for h in bare))

    # ---- 5) 开启态端到端：同原文同假名、全案卷同公式、等长 ----
    cfg_on = RedactConfig()
    cfg_on.formula_transform = True
    cfg_on.enabled = list(cfg_on.enabled) + ["AMOUNT", "DATE"]
    eng_on = RedactionEngine(cfg_on, formula_seed="case-136|a.txt")
    active = eng_on._formula_plan
    check("⑤ 开启后计划已建立", active is not None)
    mapping = MappingStore()
    text = ("罚款 100 元，货值 40 元，单价 0.5 元，合计 12,345.67 元；"
            "大额 9999 元。立案 2026年5月12日，结案 2026年6月12日。")
    folded = FoldedText(text)
    spans = eng_on.find(folded, mapping)
    chars = list(text)
    apply_spans_to_chars(folded, spans, chars)
    produced = "".join(chars)
    check("⑤ 端到端产物严格等长", len(produced) == len(text))
    check("⑤ 端到端确实替换了金额与日期",
          any(s.type == "AMOUNT" for s in spans)
          and any(s.type == "DATE" for s in spans))
    amounts = [(k[1], v) for k, v in mapping.entries.items()
               if k[0] == "AMOUNT"]
    dates = [(k[1], v) for k, v in mapping.entries.items()
             if k[0] == "DATE"]
    check("⑤ 多个金额进入同一映射表", len(amounts) >= 4)
    check("⑤ 多个日期进入同一映射表", len(dates) >= 2)
    ok_ratio = True
    for original, fake in amounts:
        x, y = _num(original), _num(fake)
        if x is None or y is None:
            ok_ratio = False
            break
        # 只从数字主体取小数位数，不能把「元/万元」等单位算进去
        num_text = _re.search(r"\d[\d,]*(?:\.\d+)?", original)
        frac_len = (len(num_text.group(0).split(".")[-1])
                    if num_text and "." in num_text.group(0) else 0)
        quantum = _Fraction(1, 10 ** frac_len) if frac_len else _Fraction(1)
        if abs(y - x * active.ratio) > quantum and y != x:
            # 允许一条「无法等长表达」的显式回退，其余必须同公式
            if formula.transform_amount(original, active) is not None:
                ok_ratio = False
                break
    check("⑤ 所有金额共用同一系数（回退项除外）", ok_ratio)
    shifts = set()
    for original, fake in dates:
        if len(original) >= 4 and len(fake) >= 4:
            shifts.add(int(original[:4]) - int(fake[:4]))
    check("⑤ 所有日期共用同一整年平移量",
          len(shifts) == 1 and shifts.pop() == active.year_shift)
    check("⑤ 同原文同假名（映射幂等）",
          mapping.get("AMOUNT", amounts[0][0]) == amounts[0][1])
    # 9999 无法等长表达 → 回退逐位假名，但仍是合法等长数字
    legacy = dict(amounts).get("9999元")
    check("⑤ 溢出金额回退后仍等长且不等于原文",
          legacy is not None and len(legacy) == len("9999元")
          and legacy != "9999元")

    # ---- 6) 生日链优先（r119 不回退） ----
    eng_birth = RedactionEngine(cfg_on, formula_seed="case-136|birth.txt")
    eng_birth._birth_link["19900101"] = "19850203"
    birth_fake = eng_birth._birth_aware_generate(
        "DATE", "1990年1月1日", 1)
    check("⑥ 出生日期仍用身份证假生日（身份等同优先）",
          birth_fake == "1985年2月3日")
    check("⑥ 出生日期未被统一平移覆盖",
          formula.transform_date("1990年1月1日",
                                eng_birth._formula_plan) != birth_fake)

    # ---- 7) 静态守护：离线、接线、配置模板 ----
    formula_src = _Path(ROOT, "redact", "formula.py").read_text(
        encoding="utf-8")
    check("⑦ 公式模块零联网关键词",
          not any(k in formula_src for k in (
              "requests", "urllib", "httpx", "socket",
              "http://", "https://", "urlopen", "aiohttp")))
    check("⑦ 系数与平移量不落盘",
          "open(" not in formula_src and "write" not in formula_src)
    cfg_tpl = _Path(_tf.mkdtemp(prefix="redact_r136_")) / "config.json"
    save_config_template(str(cfg_tpl))
    check("⑦ 配置模板含新开关且默认关",
          _json.loads(cfg_tpl.read_text(encoding="utf-8")).get(
              "formula_transform") is False)
    cli_src = _Path(ROOT, "redact", "cli.py").read_text(encoding="utf-8")
    gui_src = _Path(ROOT, "redact", "gui.py").read_text(encoding="utf-8")
    web_src = _Path(ROOT, "redact", "webgui.py").read_text(encoding="utf-8")
    check("⑦ CLI 参数与赋值齐备",
          "--formula-transform" in cli_src
          and "cfg.formula_transform = args.formula_transform" in cli_src)
    check("⑦ 桌面端复选框与取值齐备",
          "ck_formula_transform" in gui_src
          and "cfg.formula_transform = self.ck_formula_transform.isChecked()"
          in gui_src)
    check("⑦ 网页端表单/JS/构建/白名单四处齐备",
          all(k in web_src for k in (
              'id="formulaTransform"', "formula_transform:",
              'cfg.formula_transform = _as_bool', '"formula_transform"')))
    check("⑦ pipeline 只在开关内派生 cfg 视图与种子",
          'if getattr(cfg, "formula_transform", False):' in _Path(
              ROOT, "redact", "pipeline.py").read_text(encoding="utf-8"))


def test_r137_formula_hardening() -> None:
    """第 57 节（r137 速度轮「先修 bug」）：公式模块病态输入回退加固。

    r136 的 ``transform_amount`` 用 Decimal 除法 + ``quantize``，受 decimal
    默认上下文精度 28 位限制：开启公式开关时超长数字串会让 quantize 抛
    ``InvalidOperation``，异常冒泡到 ``find()`` 使整批脱敏失败，而设计口径
    本该是「无法表达就回退既有逐位假名」。r137 改为纯整数 ROUND_HALF_UP
    + 位数守卫 + 字符串千分位分组，任意输入都走显式回退，绝不崩链路。
    """
    from decimal import Decimal as _Decimal
    from decimal import ROUND_HALF_UP as _HALF_UP
    from fractions import Fraction as _Fraction
    from pathlib import Path as _Path

    from redact import formula as _formula
    from redact.config import RedactConfig
    from redact.engine import RedactionEngine, apply_spans_to_chars
    from redact.mapping import MappingStore
    from redact.textnorm import FoldedText

    print("\n=== 57. 公式模块病态输入回退加固（r137 速度轮缺陷修复）===")

    plan = _formula.FormulaPlan(_Fraction(3, 2), 3, "r137plan")

    # ---- 1) 病态输入零异常、超长串显式回退 ----
    long_amounts = [
        "1234567890123456789012345678901234567890",
        "9" * 40 + "." + "9" * 40,
        "0" * 34 + "." + "0" * 34,
        "1234567890123456789",
    ]
    no_raise = True
    all_none = True
    for src in long_amounts:
        try:
            out = _formula.transform_amount(src, plan)
        except Exception:
            no_raise = False
            break
        all_none = all_none and out is None
    check("① 超长金额零异常（不再抛 InvalidOperation）", no_raise)
    check("① 超长金额全部显式回退 None", all_none)

    odd = ["", "abc", "-100", "+100", "1e5", "1.2.3", "0", "00",
           "000.00", "1,2,3"]
    odd_ok = True
    for src in odd:
        try:
            _formula.transform_amount(src, plan)
        except Exception:
            odd_ok = False
    check("① 非法/零值形态零异常", odd_ok)

    # ---- 2) 纯整数 ROUND_HALF_UP 与原 Decimal 实现逐例等价 ----
    vals = [_Fraction(1, 2), _Fraction(3, 4), _Fraction(5, 2),
            _Fraction(1, 20), _Fraction("12.345"),
            _Fraction("999.995"), _Fraction("0.05")]
    equiv = True
    for val in vals:
        for fl in (0, 1, 2, 3):
            old = (_Decimal(val.numerator)
                   / _Decimal(val.denominator)).quantize(
                       _Decimal(1).scaleb(-fl), rounding=_HALF_UP)
            if int(old.scaleb(fl)) != _formula._scaled_units(val, fl):
                equiv = False
    check("② 整数 ROUND_HALF_UP 与旧 Decimal 逐例一致（28 组）", equiv)

    check("② 位数守卫常量为 18", _formula._MAX_AMOUNT_DIGITS == 18)
    check("② 19 位以上一律回退",
          all(_formula.transform_amount("1" + "0" * (n - 1), plan) is None
              for n in (19, 24, 40)))
    check("② 18 位以内仍按公式缩放",
          _formula.transform_amount("100000000000000000", plan)
          == "150000000000000000")
    check("② 千分位纯字符串分组保位数",
          _formula._format_int_with_commas("1800000", True) == "1,800,000"
          and _formula._format_int_with_commas("001800", True) == "001,800")
    check("② 正常金额格式与结果零回归",
          _formula.transform_amount("¥1,200.00元", plan) == "¥1,800.00元"
          and _formula.transform_amount("0.5", plan) == "0.8")

    # ---- 3) 开启态真实链路：超长数字不再让整批崩溃 ----
    cfg_on = RedactConfig()
    cfg_on.formula_transform = True
    cfg_on.enabled = list(cfg_on.enabled) + ["AMOUNT", "DATE"]
    eng = RedactionEngine(cfg_on, formula_seed="case-137|long.txt")
    text = "赔偿金额 1234567890123456789012345678901234567890 元整。"
    folded = FoldedText(text)
    chars = list(text)
    link_ok = False
    try:
        spans = eng.find(folded, MappingStore())
        apply_spans_to_chars(folded, spans, chars)
        produced = "".join(chars)
        link_ok = (len(produced) == len(text) and produced != text
                   and not any(s.type == "AMOUNT" and s.replacement is None
                               for s in spans))
    except Exception:
        link_ok = False
    check("③ 开启态超长数字整批不崩且严格等长替换", link_ok)

    # ---- 4) 默认关零加载与静态守护（防回退） ----
    eng_off = RedactionEngine(RedactConfig())
    check("④ 默认关不加载公式模块与计划",
          eng_off._formula_mod is None and eng_off._formula_plan is None)
    src = _Path(ROOT, "redact", "formula.py").read_text(encoding="utf-8")
    check("④ 不再依赖 decimal 上下文精度",
          "from decimal import" not in src and "import decimal" not in src)
    check("④ 修复口径与位数守卫留在源码里",
          "_scaled_units" in src and "_MAX_AMOUNT_DIGITS" in src)
    check("④ 公式模块零联网关键词",
          not any(k in src for k in (
              "requests", "urllib", "httpx", "socket",
              "http://", "https://", "urlopen", "aiohttp")))
    check("④ 系数与平移量不落盘",
          "open(" not in src and "write" not in src)
    date_ok = True
    for value in ("2024-02-29", "0000-01-01", "9999-12-31",
                  "2024-13-01", "abcd-ef-gh"):
        try:
            _formula.transform_date(value, plan)
        except Exception:
            date_ok = False
    check("④ 日期病态输入零异常", date_ok)


def test_r328_gui_advanced_switches() -> None:
    """r328 / Z-0043：GUI 高级选项 8 开关默认值与映射守护。

    验证：①未调整时 _config_from_ui 的 8 字段 == RedactConfig 默认（产物不变）；
    ②入口与对话框承载齐全；③手工改状态后映射正确、不影响其他字段。
    """
    import os
    from pathlib import Path

    print("\n=== r328 GUI 高级选项开关映射（Z-0043）===")
    fields = (
        "overlap_trim", "merge_same_type", "strip_active_content",
        "verify_output", "context_enhance", "pdf_rasterize_scan",
        "pseudonym_randomize",   # r359：r341 新增随机化开关，与 gui.py:529 对齐
        "low_conf_threshold", "drop_line",
        # r362：报告/命名/线程/分片/噪声修复开关
        # r465：redact_filenames 迁至第一屏处理选项（不再由对话框承载），
        # 由本测试尾部的一屏复选框映射断言接管。
        "write_report", "max_workers",
        "batch_workers", "loose_detection",
    )
    # r364：loose_detection 是真实 cfg 字段（其余三项修复已固化无开关），
    # 所有字段都可与 RedactConfig 默认值直接比对。
    cfg_fields = list(fields)
    gui_src = Path(ROOT, "redact", "gui.py").read_text(encoding="utf-8")
    check("① GUI 有高级入口按钮",
          "self.btn_advanced = QPushButton" in gui_src and
          "self.btn_advanced.clicked.connect(self._open_advanced)" in gui_src)
    check("① 对话框承载 8 开关",
          all("\"%s\"" % f in gui_src for f in fields))
    # r364：全部字段（含 loose_detection）都直接映射为同名 cfg 赋值。
    check("① 配置映射齐全",
          all("cfg.%s = " % f in gui_src for f in fields))

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        skip("① 离屏配置映射实测", "PySide6 不可用：%s" % exc)
        return
    from redact.gui import MainWindow
    from redact.config import RedactConfig

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    check("① 状态字典键齐全", set(win._advanced) == set(fields))

    cfg0 = win._config_from_ui()
    dc = RedactConfig()
    # r364：所有高级字段都有同名 cfg 字段，直接与默认值比对
    diffs = [f for f in fields if getattr(cfg0, f) != getattr(dc, f)]
    check("① 未调整时各字段等于默认值（产物不变）", not diffs, repr(diffs))

    for f in fields[:7]:  # r359：7 个布尔开关（后 2 个是阈值字段）
        win._advanced[f] = not win._advanced[f]
    win._advanced["low_conf_threshold"] = 0.9
    win._advanced["drop_line"] = 0.3
    cfg1 = win._config_from_ui()
    mapped = all(getattr(cfg1, f) == win._advanced[f] for f in cfg_fields)
    check("② 状态修改后各字段映射正确", mapped)
    check("② 其他字段不受影响",
          cfg1.strategy == cfg0.strategy and cfg1.mask_char == cfg0.mask_char)

    # ---- r465：文件名脱敏开关在第一屏（处理选项框首位）且映射正确 ----
    ck = getattr(win, "ck_redact_filenames", None)
    check("③ 一屏复选框存在且默认勾选",
          ck is not None and ck.isChecked() is True)
    ck.setChecked(False)
    cfg2 = win._config_from_ui()
    check("③ 一屏复选框映射 cfg.redact_filenames",
          cfg2.redact_filenames is False)
    ck.setChecked(True)
    cfg3 = win._config_from_ui()
    check("③ 重新勾选恢复默认（产物不变）",
          cfg3.redact_filenames is True and cfg3.strategy == cfg0.strategy)


def test_r331_jieba_backend() -> None:
    """r331：jieba 替代 thulac 成为默认分词后端（方案 A）守护。"""
    from redact import ner as N

    print("\n=== r331 jieba 后端（替代 THULAC）===")
    check("① JiebaNER 可构造", N.JiebaNER(logger=lambda m: None) is not None)
    jn = N.JiebaNER(logger=lambda m: None)
    check("② 分词人名识别可用",
          any(x[0] == "PERSON" for x in jn.predict("当事人张伟到庭")))
    # 各档后端组合：auto/fast 走 jieba，full 含 jieba，thulac 仍显式可用
    N._ner_cache.clear()
    a = N.get_ner("auto", logger=lambda m: None)
    f = N.get_ner("fast", logger=lambda m: None)
    names_a = getattr(a, "name", "")
    names_f = getattr(f, "name", "")
    check("③ auto 档含 jieba", "jieba" in names_a, names_a)
    check("④ fast 档含 jieba", "jieba" in names_f, names_f)
    N._ner_cache.clear()
    logs = []
    t = N.get_ner("thulac", logger=logs.append)
    check("⑤ 旧 thulac 档已映射到 jieba（不报错）",
          "jieba" in getattr(t, "name", "") and any("映射" in x for x in logs),
          getattr(t, "name", ""))
    # 缓存重定向：构造后 jieba.dt.cache_file 指向应用名下
    import jieba
    cf = getattr(jieba.dt, "cache_file", "") or ""
    check("⑥ jieba 缓存已重定向到应用名下",
          "acala_jieba" in cf or cf == "", cf)


def test_r330_overlaps_optimized_equivalence() -> None:
    """r330：区间重叠查询优化（bisect + 前缀最大 end）与原线性实现等价性守护。

    该优化把 _scan_persons 的热点 _overlaps_any 从每次 O(m) 降到 O(log m)，
    但必须逐点等价——用随机区间 5000 组差分，任何不一致即判失败。
    """
    import random
    from redact.rules import _PreparedRanges, _overlaps_any

    print("\n=== r330 区间重叠优化等价性（吞吐，产物不变）===")
    def linear(s, e, ranges):
        return any(not (e <= rs or s >= re_) for rs, re_ in ranges)

    random.seed(20261116)
    mismatch = 0
    for _ in range(5000):
        ranges = []
        for _ in range(random.randint(0, 12)):
            a, b = random.randint(0, 100), random.randint(0, 100)
            ranges.append((min(a, b), max(a, b)) if a != b else (a, a + 1))
        s, e = random.randint(0, 100), random.randint(0, 100)
        prep = _PreparedRanges(ranges)
        if prep.overlaps(s, e) != linear(s, e, ranges):
            mismatch += 1
    check("① 随机 5000 组与线性实现完全一致", mismatch == 0, str(mismatch))

    # 空集 / None 边界（prepare_ranges 对空返回 None）
    from redact.rules import prepare_ranges
    check("② 空区间集返回 None", prepare_ranges([]) is None)
    check("③ None 视为不相交", _overlaps_any(1, 5, None) is False)
    check("④ 相邻不算相交", _overlaps_any(5, 10, [(2, 5)]) is False)


def test_r329_gui_theme() -> None:
    """r329：现代化主题守护——全局 QSS 只调颜色/圆角/字体，不碰尺寸度量。

    零滚动条是 r138 立下的硬约束，全局样式一旦加 padding/margin/min-height
    就可能把内容撑出视口。本测试静态守护 + 离屏实测折叠/展开态均无滚动条。
    """
    import os
    from pathlib import Path

    print("\n=== r329 GUI 现代化主题（视觉 + 零滚动条守护）===")
    gui = Path(ROOT, "redact", "gui.py").read_text(encoding="utf-8")
    check("① 全局主题常量存在", "_APP_QSS" in gui)
    # r359：r338 主题入口改为 _resolved_qss()（注入图标绝对路径后返回 _APP_QSS）。
    check("① MainWindow 应用了主题",
          "self.setStyleSheet(_resolved_qss())" in gui and "out = _APP_QSS" in gui)
    check("① 主题含现代配色（主色/圆角/控件态）",
          "#3370ff" in gui and "border-radius" in gui and "QTabBar::tab:selected" in gui)
    # 尺寸守护：只查真实全局尺寸属性；r346 的 QToolTip min/max-width 是独立
    # top-level 弹窗，不进入配置区 minimumSizeHint，须排除后再扫。
    qss = gui.split("_APP_QSS = \"\"\"", 1)[1].split("\"\"\"", 1)[0] if "_APP_QSS = \"\"\"" in gui else ""
    i = qss.find("QToolTip{")
    if i >= 0:
        j = qss.find("}", i)
        if j >= 0:
            qss = qss[:i] + qss[j + 1:]
    dangerous = [prop for prop in ("min-height", "min-width") if prop in qss]
    check("① 主题未用全局 min-height/min-width 撑视口", not dangerous, repr(dangerous))

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        skip("② 离屏零滚动条实测", "PySide6 不可用：%s" % exc)
        return
    from redact.gui import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow(); win.show(); app.processEvents()
    # r616：精简模式配置区无滚动容器，量 _cfg_widget 与 split 视口。
    scroll = win._cfg_scroll
    cfgw = win._cfg_widget
    split = win._cfg_split

    def _no_bars() -> bool:
        app.processEvents()
        hint = cfgw.minimumSizeHint()
        return (not scroll.horizontalScrollBar().isVisible()
                and not scroll.verticalScrollBar().isVisible()
                and hint.width() <= split.width() and hint.height() <= split.height())

    check("② 折叠态零滚动条且无裁切", _no_bars())
    win._toggle_types_body()
    check("② 展开态零滚动条且无裁切", _no_bars())


def test_r138_no_scrollbars_and_readme() -> None:
    """第 58 节（r138）：删掉 README 页眉页脚「不作脱敏」条目 + GUI 零滚动条。

    GUI 侧不是把滚动条隐藏（那会在窄窗口裁掉右列），而是把配置区内容
    压进视口：右留白归零、网格间距收紧、两个长下拉限制最小内容长度、
    主布局左右留白 12→8、复选框列间距 14→10。滚动区保留作小窗口兜底。
    """
    import re
    from pathlib import Path

    print("\n=== 58. README 口径修正与 GUI 零滚动条布局（r138）===")

    readme = Path(ROOT, "README.md").read_text(encoding="utf-8")
    about = Path(ROOT, "redact", "about.py").read_text(encoding="utf-8")
    gui = Path(ROOT, "redact", "gui.py").read_text(encoding="utf-8")
    old_phrase = "页眉页脚按确认口径不作脱敏要求"

    # ---- 1) 文档口径：旧句及其同主题残留都不再出现 ----
    check("① README 不再出现旧句", old_phrase not in readme)
    check("① README 已知限制不再写页眉页脚不作脱敏",
          "打印页眉页脚" not in readme and "不作脱敏" not in readme)
    # r328：按标题文字定位而非硬编码编号——r301 新增「场景预设」章后
    # 「已知限制」从十二顺延到十三，硬编码会让守护测试自身 IndexError。
    m_sec = re.search(r"^## [^\n]*已知限制[^\n]*\n(.*?)(?=^## |\Z)", readme, re.M | re.S)
    section = m_sec.group(1) if m_sec else ""
    nums = [int(n) for n in re.findall(r"^(\d+)\. ", section, re.M)]
    check("① 已知限制重编号为 1..5 连续", nums == [1, 2, 3, 4, 5], str(nums))
    check("① 关于页内嵌 README 同步删除",
          old_phrase not in about and "打印页眉页脚" not in about)
    # r359：r343 README 重构删了覆盖面表格行，措辞移到 ARCHITECTURE.md。
    arch = Path(ROOT, "ARCHITECTURE.md").read_text(encoding="utf-8")
    check("① 覆盖面仍声明页眉页脚已覆盖",
          "docx 正文/表格/文本框/页眉页脚/脚注" in arch)

    # ---- 2) GUI 布局静态守护（防后人改回宽间距 / 简单隐藏滚动条）----
    static = (
        ("② 配置区右留白归零", "cfg_layout.setContentsMargins(0, 0, 0, 0)" in gui),
        ("② 配置区网格间距压到 6", "cfg_layout.setSpacing(6)" in gui),
        ("② 主布局左右留白 8", "root.setContentsMargins(8, 12, 8, 12)" in gui),
        ("② NER 档位下拉限制最小内容长度",
         "self.cb_ner.setMinimumContentsLength(18)" in gui),
        ("② 肖像下拉限制最小内容长度",
         "self.cb_face_mode.setMinimumContentsLength(16)" in gui),
        ("② 复选框两列间距 10", "grid.setHorizontalSpacing(10)" in gui),
        ("② 保留滚动区兜底",
         "QScrollArea()" in gui and "setWidgetResizable(True)" in gui),
        ("② 未用 AlwaysOff 硬隐藏滚动条", "ScrollBarAlwaysOff" not in gui),
        ("② 实体类型默认仍折叠", "self.types_body.setVisible(False)" in gui),
    )
    for name, cond in static:
        check(name, cond)

    # ---- 3) 运行时：离屏实测两根滚动条都不出现，且内容不被裁切 ----
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        skip("③ 离屏 Qt 布局实测", f"PySide6 不可用：{exc}")
        return

    from redact.gui import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.show()
    # r616：精简模式配置区无滚动容器，量 _cfg_widget 与 split 视口。
    scroll = win._cfg_scroll
    cfgw = win._cfg_widget
    split = win._cfg_split

    def _state() -> tuple[bool, bool, bool, bool]:
        app.processEvents()
        hint = cfgw.minimumSizeHint()
        return (
            scroll.horizontalScrollBar().isVisible(),
            scroll.verticalScrollBar().isVisible(),
            hint.width() <= split.width(),
            hint.height() <= split.height(),
        )

    collapsed = _state()
    check("③ 折叠态无水平滚动条", not collapsed[0])
    check("③ 折叠态无垂直滚动条", not collapsed[1])
    check("③ 折叠态内容宽高都放得下（无裁切）", collapsed[2] and collapsed[3])

    win._toggle_types_body()
    expanded = _state()
    check("③ 展开态无水平滚动条", not expanded[0])
    check("③ 展开态无垂直滚动条", not expanded[1])
    check("③ 展开态内容宽高都放得下（无裁切）", expanded[2] and expanded[3])

    # 兜底仍在：缩到允许的最小窗口时内容仍可达，不是靠隐藏条裁掉内容
    win.resize(1000, 700)
    app.processEvents()
    # r616：精简模式零滚动——低频项已进弹窗，内容最小高度须在窗口内可达。
    check("③ 精简模式内容可达（零滚动兜底由弹窗承担）",
          win._cfg_widget.minimumSizeHint().height() <= win.height() - 80)
    check("③ 下拉最小内容长度已生效",
          win.cb_ner.minimumContentsLength() == 18
          and win.cb_face_mode.minimumContentsLength() == 16)
    win.close()


def test_r139_cross_industry_materials() -> None:
    """r139：跨行业材料模板（27 类 / 14 行业），既有 7 类零漂移、零联网。"""
    import re
    import shutil
    import tempfile
    from pathlib import Path

    from redact import cli, material
    from redact.config import OPTIONAL_ENTITIES, RedactConfig
    from redact.pipeline import run

    print("\n=== 59. 跨行业材料模板（r139）===")

    # ① 既有 7 类行为基线：key / label / extra_enabled 逐项硬编码，
    #    防止扩展时手滑改写 r121 的识别策略。
    legacy = {
        "general": ("通用材料", ()),
        "record": ("询问/调查笔录", ("DATE",)),
        "decision": ("处罚决定书", ("DATE", "AMOUNT")),
        "report": ("调查/结案报告", ("DATE", "AMOUNT")),
        "contract": ("合同/协议", ("AMOUNT", "ACCOUNT", "PROPERTY_CERT")),
        "lab": ("检验/检测/鉴定报告", ("DATE", "COORD")),
        "judgment": ("裁判文书", ("DATE", "AMOUNT")),
    }
    drift = [
        (k, material.PROFILES[k].label,
         tuple(material.PROFILES[k].extra_enabled), want)
        for k, want in legacy.items()
        if (k not in material.PROFILES
            or (material.PROFILES[k].label,
                tuple(material.PROFILES[k].extra_enabled)) != want)
    ]
    check("① r121 既有 7 类 key/label/策略零漂移", not drift, f"got={drift}")
    check("② 模板总数 27 / 行业分组 14",
          len(material.PROFILES) == 27 and len(material.sectors()) == 14,
          f"got={len(material.PROFILES)}/{len(material.sectors())}")

    by_sector: dict = {}
    for p in material.PROFILES.values():
        by_sector.setdefault(p.sector, []).append(p.key)
    check("③ 14 个行业每组至少 1 类模板",
          len(by_sector) == 14 and all(v for v in by_sector.values()))
    optional = frozenset(OPTIONAL_ENTITIES)
    check("④ 全部模板只额外启用可选实体（绝不抑制默认类型）",
          all(e in optional for p in material.PROFILES.values()
              for e in p.extra_enabled))
    check("⑤ 全部模板 key 与 dataclass.key 一致、说明字段齐备",
          all(k == p.key and p.reason and p.basis and p.focus
              for k, p in material.PROFILES.items()))

    # ⑥ 22 个跨行业代表文件名判定（文件名不含执法关键词，验证新增覆盖面）
    new_cases = {
        "门诊病历2026.pdf": "medical",
        "住院病案首页.docx": "medical",
        "血常规检验报告单.pdf": "medical",
        "医保结算单.pdf": "medical_billing",
        "银行流水_2026.xlsx": "finance_account",
        "个人征信报告.pdf": "credit_report",
        "保险理赔申请书.docx": "insurance",
        "交割单2026.xlsx": "securities",
        "学生学籍档案.docx": "education",
        "硕士学位论文盲审版.pdf": "thesis",
        "个人简历_张三.pdf": "hr",
        "劳动合同2026.docx": "hr",
        "不动产权证书.pdf": "property",
        "快递电子运单.pdf": "logistics",
        "交通事故认定书.docx": "traffic",
        "增值税发票.pdf": "tax_invoice",
        "病例报告表CRF.pdf": "research",
        "客服工单_export.csv": "customer_service",
        "采访记录.docx": "media",
        "民事起诉书.docx": "judicial_case",
        "仲裁申请书.pdf": "arbitration",
        "信访答复意见.docx": "government",
        "招标文件_2026.docx": "procurement",
    }
    bad = {name: (want, material.detect_material(name))
           for name, want in new_cases.items()
           if material.detect_material(name) != want}
    check("⑥ 23 个跨行业文件名判定全部正确", not bad, f"got={bad}")

    # ⑦ 具体行业词必须排在执法泛词之前；既有泛词判定不回归
    check("⑦ 具体行业词优先于执法泛词且泛词仍可命中",
          material.detect_material("血常规检验报告单.pdf") == "medical"
          and material.detect_material("检验报告.docx") == "lab"
          and material.detect_material("个人简历.docx") == "hr"
          and material.detect_material("采购合同2026.pdf") == "contract"
          and material.detect_material("询问笔录.docx") == "record"
          and material.detect_material("随便一个文件.txt") == "general")
    check("⑧ 文件名整体优先于正文、正文标题兜底仍生效",
          material.detect_material("询问笔录.docx", "采购合同金额若干") == "record"
          and material.detect_material("扫描件001.pdf",
                                       "行政处罚决定书\n当事人张三丰") == "decision")

    # ⑨ 手动指定模板（--material-profile）
    check("⑨ resolve_material 合法覆盖 / 非法回退通用 / 空值走自动判定",
          material.resolve_material("采购合同2026.pdf", override="medical") == "medical"
          and material.resolve_material("随便.txt", override="no_such") == "general"
          and material.resolve_material("随便.txt") == "general")
    check("⑩ RedactConfig.material_profile 默认空、material_routing 默认关",
          RedactConfig().material_profile == ""
          and RedactConfig().material_routing is False)
    args = cli.build_parser().parse_args(
        ["redact", "-i", "x", "--material-routing",
         "--material-profile", "finance_account"])
    check("⑪ CLI 解析 --material-profile 且两个开关可共存",
          args.material_profile == "finance_account"
          and args.material_routing is True)
    check("⑫ materials 子命令可解析",
          cli.build_parser().parse_args(["materials"]).cmd == "materials")

    note = material.note_for("medical")
    check("⑬ 报告备注含行业、人工复核与依据，且不含网络地址",
          "医疗健康" in note and "建议人工复核" in note and "依据" in note
          and "http" not in note)
    check("⑭ profile_lines 行数与模板数一致且确定性",
          len(material.profile_lines()) == len(material.PROFILES)
          and material.profile_lines() == material.profile_lines())
    check("⑮ sectors 去重且顺序稳定",
          len(set(material.sectors())) == len(material.sectors())
          and material.sectors() == material.sectors())
    base = tuple(RedactConfig().enabled)
    check("⑯ 27 类模板全部满足只增不减（前缀恒为全局开关）",
          all(material.effective_enabled(base, k)[:len(base)] == base
              for k in material.PROFILES))
    src = Path(ROOT, "redact", "material.py").read_text(encoding="utf-8")
    net = re.findall(r"requests|urllib|httpx|socket|aiohttp|urlopen|https?://", src)
    check("⑰ material.py 零联网（纯本地数据 + 纯函数）", not net,
          f"got={net[:5]}")

    # ⑱~⑳ 端到端：自动判定落 general；手动指定金融模板后策略生效，
    #    且备注写明具体行业与人工复核项。
    text = "合同金额12345.67元，收款账号6222020200001234567。\n"

    def _once(profile: str):
        td = Path(tempfile.mkdtemp(prefix="r139_test_"))
        try:
            case = td / "案"
            case.mkdir()
            (case / "普通文件.txt").write_text(text, encoding="utf-8")
            cfg = RedactConfig(use_ner="off")
            cfg.material_routing = True
            cfg.material_profile = profile
            out = td / "out"
            report = run([str(case)], cfg, log=lambda m: None,
                         out_root_override=str(out), max_workers=1)
            produced = (out / "普通文件_脱敏.txt").read_text(encoding="utf-8")
            notes = [n for r in report.results for n in r.notes
                     if "材料类型路由" in n]
            return produced, notes
        finally:
            shutil.rmtree(td, ignore_errors=True)

    auto, notes_auto = _once("")
    forced, notes_forced = _once("finance_account")
    check("⑱ 自动判定未命中行业词时沿用全局（金额/账号不脱）",
          "12345.67" in auto and "6222020200001234567" in auto)
    check("⑲ 手动指定金融模板后金额/账号被额外脱敏",
          "12345.67" not in forced
          and "6222020200001234567" not in forced)
    check("⑳ 真实报告备注写明手动指定的行业模板与人工复核",
          bool(notes_auto) and "通用" in notes_auto[0]
          and bool(notes_forced) and "金融 / 银行流水/账户明细" in notes_forced[0]
          and "建议人工复核" in notes_forced[0])


__all__ = [
    "test_r119_birthday_link",
    "test_r119_ocr_sidecar",
    "test_r119_switch_matrix",
    "test_r121_material_routing",
    "test_r124_image_ocr_sidecar",
    "test_r125_split_ocr_sidecar",
    "test_r131_review_enhance",
    "test_r128_pdfium_status",
    "test_r235_onnx_status",
    "test_r180_origin_provenance",
    "test_r133_atomic_and_progress_limits",
    "test_r136_formula_transform",
    "test_r137_formula_hardening",
    "test_r328_gui_advanced_switches",
    "test_r331_jieba_backend",
    "test_r330_overlaps_optimized_equivalence",
    "test_r329_gui_theme",
    "test_r138_no_scrollbars_and_readme",
    "test_r139_cross_industry_materials"
]
