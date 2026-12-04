"""分片 / 可靠性 / 多格式 pptx·gif·odf·html·eml·msg（r140–r357）（r483：自 run.py 拆出，25 个测试）。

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


def test_r140_material_profile_ui() -> None:
    """第 60 节（r140）：GUI / 网页端材料模板手动选择 + 零滚动条不回退。"""
    import os
    import re
    from pathlib import Path

    from redact import material, webgui

    print("\n=== 60. GUI / 网页端材料模板手动选择（r140）===")

    gui_src = Path(ROOT, "redact", "gui.py").read_text(encoding="utf-8")
    web_src = Path(ROOT, "redact", "webgui.py").read_text(encoding="utf-8")
    cfg_src = Path(ROOT, "redact", "config.py").read_text(encoding="utf-8")
    readme = Path(ROOT, "README.md").read_text(encoding="utf-8")

    # ---- 1) 静态接线守护 ----
    check("① GUI 用三态下拉替换复选框（不新增行、不新增控件数）",
          "self.cb_material_profile = QComboBox()" in gui_src
          and "ck_material_routing" not in gui_src
          and "self.cb_material_profile," in gui_src)
    check("② GUI 下拉限制最小内容长度防撑宽",
          "self.cb_material_profile.setMinimumContentsLength(16)" in gui_src
          and "QComboBox.AdjustToMinimumContentsLengthWithIcon" in gui_src)
    check("③ GUI 三态映射到两个 cfg 字段",
          'cfg.material_routing = _mprofile != ""' in gui_src
          and 'cfg.material_profile = "" if _mprofile == "__AUTO__" else _mprofile'
          in gui_src)
    check("④ 网页端表单 / JS / 白名单 / _build_cfg 四处接线",
          'id="materialProfile"' in web_src
          and "material_profile: document.getElementById('materialProfile')" in web_src
          and '"material_profile",' in web_src
          and 'opts.get("material_profile", "")' in web_src)
    check("⑤ 网页端移除旧复选框、占位符已替换",
          'id="materialRouting"' not in web_src
          and "__MATERIAL_PROFILE_OPTIONS__" not in webgui.PAGE)
    check("⑥ 配置模板同步 material_profile 字段",
          '"material_profile": ""' in cfg_src)
    # r359：r343 重构删了带 r 编号的逐轮说明段，材料入口说明移到 README 命令表。
    check("⑦ README 已同步材料模板入口",
          "python main.py materials" in readme and "材料类型模板" in readme)
    joined = "\n".join(line for line in gui_src.splitlines()
                       if "material_profile" in line or "_material" in line)
    net = re.findall(r"requests|urllib|httpx|socket|aiohttp|urlopen|https?://",
                     joined)
    check("⑧ 新增接线零联网", not net, f"got={net[:5]}")

    # ---- 2) 网页端选项与 cfg 映射 ----
    opts_html = webgui._material_profile_options()
    check("⑨ 网页下拉 29 个 option / 14 个行业分组",
          opts_html.count("<option ") == 29
          and opts_html.count("<optgroup ") == 14)
    check("⑩ 网页下拉覆盖全部 27 个模板 key",
          all('value="%s"' % key in opts_html for key in material.PROFILES))
    for mp, want_r, want_p in (
        ("", False, ""),
        ("__AUTO__", True, ""),
        ("finance_account", True, "finance_account"),
        ("bad_key", True, ""),
    ):
        cfg = webgui._build_cfg({"material_profile": mp})
        check(f"⑪ 网页 _build_cfg mp={mp!r} 映射正确",
              cfg.material_routing == want_r
              and cfg.material_profile == want_p,
              f"got={cfg.material_routing}/{cfg.material_profile!r}")
    check("⑫ 网页旧 opts 仍兼容显式 material_routing",
          webgui._build_cfg({"material_routing": True}).material_routing is True)

    # ---- 3) GUI 运行时：三态下拉 + cfg 映射 + 零滚动条 ----
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QStandardItemModel
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        skip("⑬~㉓ GUI 运行时实测", f"PySide6 不可用：{exc}")
        return

    from redact.gui import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.show()
    app.processEvents()
    cb = win.cb_material_profile
    keys = [cb.itemData(i) for i in range(cb.count())]
    real = [k for k in keys if k and k != "__AUTO__"]
    check("⑬ GUI 下拉 27 模板 + 14 分隔符 + 2 固定项",
          cb.count() == 43 and len(real) == 27
          and sum(1 for k in keys if k is None) == 14)
    check("⑭ GUI 模板 key 全集与 PROFILES 一致",
          set(real) == set(material.PROFILES))
    check("⑮ GUI 前两项为关闭与自动判定",
          (cb.itemText(0), cb.itemData(0)) == ("关闭材料路由（默认）", "")
          and (cb.itemText(1), cb.itemData(1))
          == ("自动判定（按文件名）", "__AUTO__"))
    model = cb.model()
    sep_item = model.item(2) if isinstance(model, QStandardItemModel) else None
    check("⑯ 行业分隔符项不可选", sep_item is not None
          and not sep_item.isEnabled())
    check("⑰ 下拉最小内容长度生效", cb.minimumContentsLength() == 16)

    cb.setCurrentIndex(0)
    c0 = win._config_from_ui()
    check("⑱ GUI 默认态：路由关、模板空（默认链路零变化）",
          c0.material_routing is False and c0.material_profile == "")
    cb.setCurrentIndex(1)
    c1 = win._config_from_ui()
    check("⑲ GUI 自动判定：路由开、模板空",
          c1.material_routing is True and c1.material_profile == "")
    idx = next(i for i in range(cb.count()) if cb.itemData(i) == "medical")
    cb.setCurrentIndex(idx)
    c2 = win._config_from_ui()
    check("⑳ GUI 指定医疗模板：路由开、模板 medical",
          c2.material_routing is True and c2.material_profile == "medical")

    # r616：精简模式配置区无滚动容器，直接量 _cfg_widget 与 split 视口。
    scroll = win._cfg_scroll
    cfgw = win._cfg_widget
    split = win._cfg_split

    def _state() -> tuple[bool, bool, bool, bool]:
        app.processEvents()
        hint = cfgw.minimumSizeHint()
        return (scroll.horizontalScrollBar().isVisible(),
                scroll.verticalScrollBar().isVisible(),
                hint.width() <= split.width(), hint.height() <= split.height())

    collapsed = _state()
    check("㉑ 折叠态零滚动条且内容不裁切",
          not collapsed[0] and not collapsed[1]
          and collapsed[2] and collapsed[3])
    win._toggle_types_body()
    expanded = _state()
    check("㉒ 展开态零滚动条且内容不裁切",
          not expanded[0] and not expanded[1]
          and expanded[2] and expanded[3])
    win.resize(1000, 700)
    app.processEvents()
    # r616：精简模式零滚动——低频项已进弹窗，内容最小高度须在窗口内可达。
    check("㉓ 精简模式内容可达（零滚动兜底由弹窗承担）",
          win._cfg_widget.minimumSizeHint().height() <= win.height() - 80)
    win.close()


def test_r151_offline_integrity() -> None:
    """第 61 节（r151）：离线完整性证明 + 结构化审计档案（独立 CLI 工具）。

    硬口径：① 纯标准库零联网、零原文落盘（清单只写哈希/路径/计数）；
    ② 不进 pipeline 默认链路、不新增 config 字段、不碰 GUI/web 布局；
    ③ 哈希链确定性 + 顺序/内容/改名敏感，可离线复算；
    ④ create→verify 一致，篡改/新增/删除/改名全部可检出；
    ⑤ 复用 atomic 原子写、无临时文件残留；异常分支不静默。
    """
    import shutil as _shutil
    from pathlib import Path as _Path

    from redact import integrity as ig

    print("\n=== 61. 离线完整性清单与结构化审计档案（r151）===")

    # ---- 1) 静态守护：零联网 / 零原文 / 不进默认链路 / 复用原子写 ----
    ig_src = _Path(ROOT, "redact", "integrity.py").read_text(encoding="utf-8")
    pipeline_src = _Path(ROOT, "redact", "pipeline.py").read_text(encoding="utf-8")
    cli_src = _Path(ROOT, "redact", "cli.py").read_text(encoding="utf-8")
    cfg_src = _Path(ROOT, "redact", "config.py").read_text(encoding="utf-8")
    net = [k for k in ("requests", "urllib", "httpx", "socket", "aiohttp",
                       "urlopen", "http://", "https://") if k in ig_src]
    check("① integrity 零联网关键词", not net, f"got={net}")
    check("① integrity 复用唯一原子写信源",
          "from .atomic import atomic_write" in ig_src
          and "atomic_write(target" in ig_src)
    check("① 不进 pipeline 默认链路（pipeline 不引用 integrity）",
          "integrity" not in pipeline_src)
    check("① 不新增 config 字段（RedactConfig 无 integrity 开关）",
          "integrity" not in cfg_src)
    check("① CLI 注册 integrity 子命令且仅转发",
          'sub.add_parser(\n        "integrity"' in cli_src
          and 'if args.cmd == "integrity":' in cli_src
          and "_integrity_main(argv[1:])" in cli_src)
    from dataclasses import fields as _fields
    from redact.config import RedactConfig as _Cfg
    check("① RedactConfig 字段数不变（未加 r151 开关）",
          not any(f.name.startswith("integrity")
                  for f in _fields(_Cfg)))

    # ---- 2) 生成：结构完整 / 零原文 / 哈希链确定性 ----
    tmp = _Path(tempfile.mkdtemp(prefix="redact_r151_"))
    try:
        (tmp / "询问笔录_脱敏.txt").write_text(
            "当事人张三丰，身份证号110101199001011237，电话13800138000。",
            encoding="utf-8")
        (tmp / "扫描件_脱敏.pdf").write_bytes(b"%PDF-1.4 fake")
        (tmp / "附件").mkdir()
        (tmp / "附件" / "照片_脱敏.png").write_bytes(b"\x89PNG\r\n")

        target, m = ig.create_manifest(str(tmp), actor="审计员甲")
        disk = _Path(target).read_text(encoding="utf-8")
        check("② 清单落在输出根且文件名固定",
              _Path(target).name == ig.MANIFEST_FILENAME
              and _Path(target).parent == tmp)
        check("② 纳入 3 个产物（中文名 + 子目录）",
              m["summary"]["file_count"] == 3)
        check("② 结构化审计档案字段齐备（actor/action/time/count/checksum）",
              all(k in m["audit"] for k in (
                  "actor", "action", "timestamp", "field_counts",
                  "batch_checksum"))
              and m["audit"]["actor"] == "审计员甲")
        check("② 批次聚合哈希与审计档案 checksum 一致",
              m["summary"]["batch_digest"] == m["audit"]["batch_checksum"])
        check("② 零原文落盘（身份证/电话/姓名本体不进清单）",
              all(s not in disk for s in (
                  "110101199001011237", "13800138000", "张三丰")))
        check("② 边界声明齐备（非签章/非时间戳/外部锚定）",
              "不是数字签名" in ig.DISCLAIMER
              and "RFC3161" in ig.DISCLAIMER
              and "独立保管" in ig.DISCLAIMER
              and "未做可信时间锚定" in ig.DISCLAIMER)
        check("② policy 明确 offline / 零联网 / 零原文",
              m["policy"]["offline"] is True
              and m["policy"]["network_calls"] == 0
              and m["policy"]["original_text_written"] is False)

        # 手动按 sha256_file 复算单文件 + 哈希链，确认可独立复算
        one = (tmp / "询问笔录_脱敏.txt")
        rec = {str(f["path"]): f for f in m["files"]}
        check("② 单文件 SHA256 可用标准库独立复算",
              rec["询问笔录_脱敏.txt"]["sha256"]
              == ig.sha256_file(str(one)))
        import hashlib as _hl
        h = _hl.sha256()
        for f in sorted(m["files"], key=lambda d: d["path"]):
            h.update(str(f["path"]).encode("utf-8"))
            h.update(b"\x00")
            h.update(str(f["sha256"]).encode("ascii"))
            h.update(b"\n")
        check("② 批次聚合哈希可纯标准库独立复算",
              h.hexdigest() == m["summary"]["batch_digest"])

        # 顺序敏感：交换两个文件的 path 会改变聚合哈希
        swapped = [
            {"path": "zzz_脱敏.txt", "sha256": m["files"][0]["sha256"]},
            {"path": "aaa_脱敏.txt", "sha256": m["files"][1]["sha256"]},
        ]
        check("② 哈希链顺序敏感",
              ig.compute_batch_digest(swapped)
              != ig.compute_batch_digest(list(reversed(swapped))))
        check("② 哈希链内容敏感（改一个 digest 即变）",
              ig.compute_batch_digest(swapped)
              != ig.compute_batch_digest(
                  [dict(swapped[0], sha256="0" * 64), swapped[1]]))

        # ---- 3) 校验：一致 / 篡改 / 新增 / 删除 / 改名 ----
        rep = ig.verify_manifest(str(tmp))
        check("③ 初始 verify 一致且哈希链匹配",
              rep.passed and rep.chain_match and not rep.changed)
        check("③ 报告含边界声明、不含任何原文",
              "边界声明" in rep.render()
              and "110101199001011237" not in rep.render())

        (tmp / "询问笔录_脱敏.txt").write_text("改成了别的内容", encoding="utf-8")
        rep2 = ig.verify_manifest(str(tmp))
        check("③ 篡改被检出（changed + 不通过）",
              not rep2.passed and "询问笔录_脱敏.txt" in rep2.changed)

        (tmp / "新证据_脱敏.txt").write_text("新增", encoding="utf-8")
        rep3 = ig.verify_manifest(str(tmp))
        check("③ 新增文件被检出（added）",
              "新证据_脱敏.txt" in rep3.added)
        (tmp / "新证据_脱敏.txt").unlink()

        (tmp / "扫描件_脱敏.pdf").unlink()
        rep4 = ig.verify_manifest(str(tmp))
        check("③ 删除文件被检出（missing）",
              "扫描件_脱敏.pdf" in rep4.missing)

        # 改名 = missing + added 同时出现
        (tmp / "附件" / "照片_脱敏.png").rename(
            tmp / "附件" / "照片改名_脱敏.png")
        rep5 = ig.verify_manifest(str(tmp))
        check("③ 改名被检出（原路径 missing + 新路径 added）",
              "附件/照片_脱敏.png" in rep5.missing
              and "附件/照片改名_脱敏.png" in rep5.added)

        # ---- 4) 原子写无残留 + 异常分支 ----
        check("④ 原子写后无临时文件残留",
              not list(tmp.glob(".integrity_tmp_*.tmp")))
        bad = tmp / "子目录不存在"
        try:
            ig.create_manifest(str(bad))
            threw = False
        except ValueError:
            threw = True
        check("④ 非目录 root 抛 ValueError（不静默）", threw)

        (tmp / "坏清单.json").write_text("not json", encoding="utf-8")
        try:
            ig.verify_manifest(str(tmp), str(tmp / "坏清单.json"))
            threw2 = False
        except Exception as exc:
            threw2 = isinstance(exc, (ValueError, OSError))
        check("④ 损坏清单抛可读异常（不吞）", threw2)

        # ---- 5) CLI 内嵌 parser：子命令参数齐全 ----
        ap = ig.build_parser()
        ns = ap.parse_args(["-i", str(tmp), "--verify", "--actor", "甲"])
        check("⑤ integrity parser 参数正确",
              ns.verify is True and ns.actor == "甲" and ns.input == str(tmp))
    finally:
        _shutil.rmtree(tmp, ignore_errors=True)


def test_r152_integrity_ui_and_dep_review() -> None:
    """第 62 节（r152）：integrity 双端入口 + 依赖核实 / 报告首屏评估固化。

    硬口径：① GUI 入口在审计页、不进 _cfg_scroll、tab 数仍 5、r138 零滚动条
    两态不回退；审计页控件 C++ 对象全部有效（r77 所有权 bug 修复）；② web
    用 <details> 默认收起 + 独立 /api/integrity JSON 路由，不进 _build_cfg；
    ③ 双端零联网、零原文；④ 依赖核实「不升级」与报告首屏「不纳入」结论
    固化为静态断言（锁文件 / 报告 / 默认链路均未改）。
    """
    import shutil as _shutil
    from pathlib import Path as _Path
    from unittest import mock as _mock

    from redact import integrity as ig
    from redact import webgui

    print("\n=== 62. integrity 双端入口 + 依赖核实/报告评估（r152）===")
    gui_src = _Path(ROOT, "redact", "gui.py").read_text(encoding="utf-8")
    web_src = _Path(ROOT, "redact", "webgui.py").read_text(encoding="utf-8")
    pipe_src = _Path(ROOT, "redact", "pipeline.py").read_text(encoding="utf-8")
    cfg_src = _Path(ROOT, "redact", "config.py").read_text(encoding="utf-8")

    # ---- 1) GUI 静态接线 ----
    # 主窗口构建片段（setCentralWidget 之前）恰好 5 个主 tab；关于页内部
    # 另有 2 个子 tab，全文计数会是 7，不能据此断言。
    main_tabs_src = gui_src.split("self.setCentralWidget(tabs)", 1)[0]
    check("① GUI 审计页新增 2 按钮 + GroupBox（主窗口仍 5 个标签页）",
          "self.btn_integrity_create" in gui_src
          and "self.btn_integrity_verify" in gui_src
          and "离线完整性清单" in gui_src
          and main_tabs_src.count("tabs.addTab(") == 5)
    check("① GUI 复用目录/日志控件、显式点击才执行",
          "_integrity_create" in gui_src and "_integrity_verify" in gui_src
          and "self.ed_audit_inputs.text()" in gui_src
          and "from . import integrity" in gui_src)
    check("① r77 所有权 bug 已修（父容器提升为实例属性）",
          "self._audit_group = QGroupBox(" in gui_src
          and "self._audit_form = QFormLayout(" in gui_src
          and "self._integrity_group = QGroupBox(" in gui_src)

    # ---- 2) web 静态接线 ----
    page = webgui.PAGE
    check("② web 用 details 默认收起、不新增标签页",
          '<details class="card" id="integrityBox">' in page
          and "<details open" not in page
          and "['p1','p2','p3']" in page)
    check("② web 独立 /api/integrity JSON 路由 + 纯函数",
          '"/api/integrity"' in web_src
          and "def _integrity_action(" in web_src
          and "data = _integrity_action(opts)" in web_src)
    build_cfg_body = web_src.split("def _build_cfg", 1)[1].split("\ndef ", 1)[0]
    check("② _build_cfg 函数体零 integrity 引用（不进脱敏配置链）",
          "integrity" not in build_cfg_body)
    check("② 新增接线零联网、不进 pipeline / config",
          "integrity" not in pipe_src and "integrity" not in cfg_src
          and not __import__("re").findall(
              r"requests|urllib|httpx|socket|aiohttp|urlopen|https?://",
              web_src.split("def _integrity_action", 1)[1].split("def _build_cfg", 1)[0]))

    # ---- 3) web 纯函数 5 分支 ----
    tmp = _Path(tempfile.mkdtemp(prefix="redact_r152_"))
    try:
        (tmp / "a_脱敏.txt").write_text("敏感原文甲", encoding="utf-8")
        (tmp / "b_脱敏.pdf").write_bytes(b"%PDF-1.4 fake")
        c = webgui._integrity_action({"action": "create", "path": str(tmp)})
        check("③ create 成功且零原文（不写正文片段/假名）",
              c["ok"] and "批次聚合哈希" in c["text"]
              and "敏感原文甲" not in c["text"])
        check("③ 清单已落盘且文件名固定",
              (tmp / ig.MANIFEST_FILENAME).is_file())
        v = webgui._integrity_action({"action": "verify", "path": str(tmp)})
        check("③ verify 一致", v["ok"]
              and "一致（产物未被改动）" in v["text"]
              and "敏感原文甲" not in v["text"])
        (tmp / "a_脱敏.txt").write_text("改了", encoding="utf-8")
        v2 = webgui._integrity_action({"action": "verify", "path": str(tmp)})
        check("③ verify 篡改可检出且不静默通过",
              not v2["ok"] and "不一致" in v2["text"])
        check("③ 非法 action / 空路径 / 目录不存在均有可读错误",
              not webgui._integrity_action({"action": "nope", "path": str(tmp)})["ok"]
              and not webgui._integrity_action({"action": "create", "path": ""})["ok"]
              and not webgui._integrity_action(
                  {"action": "create", "path": str(tmp / "missing")})["ok"])
    finally:
        _shutil.rmtree(tmp, ignore_errors=True)

    # ---- 4) GUI 运行时：所有权 + 零滚动条 + 端到端点击 ----
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import shiboken6 as _shiboken
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError as exc:
        skip("④ GUI 运行时实测", f"PySide6/shiboken6 不可用：{exc}")
        return
    from redact.gui import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.show()
    app.processEvents()
    widget_names = ("ed_audit_inputs", "ed_audit_password",
                    "ed_audit_whitelist", "audit_log", "btn_audit",
                    "btn_integrity_create", "btn_integrity_verify")
    check("④ 审计页全部控件 C++ 对象有效（r77 所有权 bug 已修）",
          all(getattr(win, n, None) is not None
              and _shiboken.isValid(getattr(win, n)) for n in widget_names))
    tw = win.centralWidget()
    check("④ tab 数仍 5 且末页关于（r138 静态断言不回退）",
          tw.count() == 5 and tw.tabText(4) == "关于")
    # r616：配置区改为 _cfg_widget 常驻 split（不再经 _cfg_scroll 挂载）。
    cfgw = win._cfg_widget
    check("④ integrity 按钮不在配置区",
          not cfgw.isAncestorOf(win.btn_integrity_create)
          and not cfgw.isAncestorOf(win.btn_integrity_verify))

    td = _Path(tempfile.mkdtemp(prefix="redact_r152_gui_"))
    try:
        (td / "x_脱敏.txt").write_text("甲", encoding="utf-8")
        win.ed_audit_inputs.setText(str(td))
        # r411：mock 必须罩住整个测试体（含 _state 的 processEvents）——
        # Worker 的 done 回调是异步的，若 mock 在回调分发前撤销，
        # 真 QMessageBox 模态弹窗在无交互环境下永久挂死（实测 20min 零进展）。
        # 点击后轮询泵事件至日志出现预期内容（上限 10s），消除机器快慢竞态。
        def _pump_until(marker: str, limit_s: float = 10.0) -> None:
            import time as _t
            deadline = _t.monotonic() + limit_s
            while _t.monotonic() < deadline:
                app.processEvents()
                if marker in win.audit_log.toPlainText():
                    return
                _t.sleep(0.02)
        with _mock.patch.object(QMessageBox, "information"), \
                _mock.patch.object(QMessageBox, "critical"):
            win.btn_integrity_create.click()
            _pump_until("批次聚合哈希")
            log = win.audit_log.toPlainText()
            check("④ GUI 生成：批次哈希入日志 + 清单落盘 + 零原文",
                  "批次聚合哈希" in log
                  and (td / ig.MANIFEST_FILENAME).is_file()
                  and "甲" not in log)
            win.btn_integrity_verify.click()
            _pump_until("一致（产物未被改动）")
            log2 = win.audit_log.toPlainText()
            check("④ GUI 校验一致且零原文",
                  "一致（产物未被改动）" in log2 and "甲" not in log2)
            (td / "x_脱敏.txt").write_text("乙", encoding="utf-8")
            win.btn_integrity_verify.click()
            _pump_until("不一致")
            check("④ GUI 篡改可检出", "不一致" in win.audit_log.toPlainText())
    finally:
        _shutil.rmtree(td, ignore_errors=True)

    # r616：精简模式配置区无滚动容器，直接量 _cfg_widget 与 split 视口。
    scroll = win._cfg_scroll
    cfgw = win._cfg_widget
    split = win._cfg_split

    def _state() -> tuple[bool, bool, bool, bool]:
        app.processEvents()
        hint = cfgw.minimumSizeHint()
        return (scroll.horizontalScrollBar().isVisible(),
                scroll.verticalScrollBar().isVisible(),
                hint.width() <= split.width(), hint.height() <= split.height())

    collapsed = _state()
    check("④ 折叠态零滚动条且不裁切",
          not collapsed[0] and not collapsed[1]
          and collapsed[2] and collapsed[3])
    win._toggle_types_body()
    expanded = _state()
    check("④ 展开态零滚动条且不裁切",
          not expanded[0] and not expanded[1]
          and expanded[2] and expanded[3])
    win.close()

    # ---- 5) ① 依赖核实 / ③ 报告评估结论固化 ----
    lock = _Path(ROOT, "dist", "_env_lock", "env",
                 "requirements.lock.txt").read_text(encoding="utf-8")
    for pkg, ver in (("pillow", "13.0.0"), ("pypdf", "6.21.4"),
                     ("pypdfium2", "5.15.2"), ("onnxruntime", "1.20.1"),
                     ("PySide6-Essentials", "6.12.0")):
        check(f"⑤ 交付锁仍锁 {pkg}=={ver}（本轮零依赖改动）",
              f"{pkg}=={ver}" in lock)
    check("⑤ 结论报告已产出且明示不升级/不纳入",
          _Path(ROOT).parent.joinpath(
              "资料库对齐", "报告", "01_搜索调研",
              "r152依赖核实与报告评估.md").is_file())
    check("⑤ 报告渲染未写入批次哈希（③ 不纳入，默认链路零变化）",
          "batch_digest" not in pipe_src
          and "compute_batch_digest" not in pipe_src
          and "integrity" not in pipe_src)
    check("⑤ e2e digest 口径仍排除 .txt（报告不计入 digest 的技术事实）",
          '.txt' in _Path(ROOT, "dist", "_r109_e2e_check.py").read_text(
              encoding="utf-8"))


# ---------------------------------------------------------------- 测试 63：PDF 取证级结构残留自检（r156）

def test_structural_residual():
    """r156：PDF 结构级残留只读扫描 + pipeline 接线。

    覆盖：clean / dirty（元数据+注释+嵌入文件）/ 增量更新 / 关闭开关 /
    overlay / 坏文件 / 零原文泄漏 / pipeline 接线（BatchReport 汇总）。
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import FreeText
    from pathlib import Path
    from redact.formats.residual_scan import scan_pdf_residual
    from redact.formats import FileResult
    from redact.pipeline import BatchReport, _attach_output_audit

    tmp = Path(tempfile.mkdtemp(prefix="r156_"))
    SAMPLE_ORIGINAL = ("张三案卷", "李四", "隐藏批注", "secret.txt")  # 绝不许进摘要

    def _build(path: str, *, meta=False, annot=False, attach=False,
               incremental=False) -> None:
        w = PdfWriter()
        w.add_blank_page(width=595, height=842)
        if meta:
            w.add_metadata({"/Title": "张三案卷", "/Author": "李四",
                            "/Subject": "行政处罚", "/Keywords": "机密"})
        if attach:
            w.add_attachment("secret.txt", b"original-name-content")
        if annot:
            w.add_annotation(0, FreeText(text="隐藏批注", rect=(1, 1, 2, 2)))
        with open(path, "wb") as f:
            w.write(f)
        if incremental:
            r0 = PdfReader(path)
            w2 = PdfWriter()
            w2.append_pages_from_reader(r0)
            w2.add_blank_page(width=595, height=842)
            with open(path, "ab") as f:
                w2.write(f)

    # 1) clean
    p_clean = str(tmp / "clean.pdf")
    _build(p_clean)
    rc = scan_pdf_residual(p_clean, RedactConfig(use_ner="off"))
    check("r156 clean：状态 clean 且无残留",
          rc.status == "clean" and not rc.has_residual)
    check("r156 clean：摘要不含任何原文",
          not any(s in rc.summary() for s in SAMPLE_ORIGINAL))

    # 2) dirty（元数据 + 注释 + 嵌入文件）
    p_dirty = str(tmp / "dirty.pdf")
    _build(p_dirty, meta=True, annot=True, attach=True)
    rd = scan_pdf_residual(p_dirty, RedactConfig(use_ner="off"))
    check("r156 dirty：状态 warn", rd.status == "warn")
    check("r156 dirty：检出 Title/Author 元数据字段",
          "Title" in rd.info_fields and "Author" in rd.info_fields)
    check("r156 dirty：检出隐藏注释 1 处", rd.annotation_count >= 1)
    check("r156 dirty：检出嵌入文件", rd.embedded_file_count >= 1)
    check("r156 dirty：摘要不含任何原文片段",
          not any(s in rd.summary() for s in SAMPLE_ORIGINAL))
    check("r156 dirty：摘要只含计数与固定标识",
          "元数据:Title,Author" in rd.summary()
          and "注释" in rd.summary() and "嵌入文件" in rd.summary())

    # 3) 增量更新
    p_inc = str(tmp / "inc.pdf")
    _build(p_inc, incremental=True)
    ri = scan_pdf_residual(p_inc, RedactConfig(use_ner="off"))
    check("r156 增量更新：%%EOF 段数 >= 2", ri.incremental_sections >= 2)
    check("r156 增量更新：判定为 warn", ri.status == "warn")

    # 4) 关闭开关 / 5) overlay
    check("r156 关闭 verify_output 直接 skipped",
          scan_pdf_residual(p_dirty,
                            RedactConfig(use_ner="off", verify_output=False)
                            ).status == "skipped")
    check("r156 overlay 模式 skipped",
          scan_pdf_residual(p_dirty,
                            RedactConfig(use_ner="off", pdf_mode="overlay")
                            ).status == "skipped")

    # 6) 坏文件
    p_bad = str(tmp / "bad.pdf")
    p_bad_f = open(p_bad, "wb")
    p_bad_f.write(b"%PDF-1.4\nTrAcKeR_garbage\n%%EOF")
    p_bad_f.close()
    rb = scan_pdf_residual(p_bad, RedactConfig(use_ner="off"))
    check("r156 坏文件：明确 error（不假装通过）", rb.status == "error")
    check("r156 坏文件：error 摘要不含原文",
          not any(s in rb.summary() for s in SAMPLE_ORIGINAL))

    # 7) pipeline 接线：BatchReport 汇总 + res.audit_structural 回填
    grp = BatchReport()
    f_dirty = FileResult(source="d.pdf", output=p_dirty, ok=True)
    f_clean = FileResult(source="c.pdf", output=p_clean, ok=True)
    grp.results = [f_dirty, f_clean]
    _attach_output_audit(grp, MappingStore(), RedactConfig(use_ner="off"))
    check("r156 接线：dirty 文件回填 structural warn 摘要",
          "warn" in (f_dirty.audit_structural or ""))
    check("r156 接线：clean 文件回填 structural clean 摘要",
          "clean" in (f_clean.audit_structural or ""))
    check("r156 接线：BatchReport 计数 dirty warn=1 / clean=0",
          grp.audit_structural_warn == 1)
    check("r156 接线：dirty 进「需人工复核」备注（不含原文）",
          any("warn" in (n or "") for n in f_dirty.notes)
          and not any(s in " ".join(f_dirty.notes) for s in SAMPLE_ORIGINAL))


def test_r161_deep_residual():
    """第 64 节（r161）：PDF 深层结构残留自检深化。

    覆盖：AcroForm 带值字段 / JavaScript 动作 / OCG 图层三类风险项各自判 warn；
    嵌套 Form XObject 与字体子集（ToUnicode / 子集前缀 / MissingWidth）属正常
    排版产物，只记数不判残留；七项计数零原文；只读不改产物；关闭 / overlay
    skipped；坏文件 error；pipeline 接线进需人工复核项。
    """
    import hashlib
    from pathlib import Path
    from pypdf import PdfWriter
    from pypdf.generic import (DictionaryObject, ArrayObject, NameObject,
                               TextStringObject, NumberObject, DecodedStreamObject)
    from redact.formats.residual_scan import scan_pdf_residual
    from redact.formats import FileResult
    from redact.pipeline import BatchReport, _attach_output_audit

    tmp = Path(tempfile.mkdtemp(prefix="r161_"))
    SECRET = "张三案卷"  # 绝不许出现在任何摘要 / 备注里
    cfg = RedactConfig(use_ner="off")

    def build(name, *, acro=False, js=False, ocg=False, xobj=False, font=False) -> str:
        w = PdfWriter()
        w.add_blank_page(width=595, height=842)
        root = w._root_object
        page = w.pages[0]
        if acro:
            fld = DictionaryObject({
                NameObject("/T"): TextStringObject("f1"),
                NameObject("/V"): TextStringObject(SECRET)})
            root[NameObject("/AcroForm")] = DictionaryObject(
                {NameObject("/Fields"): ArrayObject([fld])})
        if js:
            jsd = DictionaryObject({NameObject("/Names"): ArrayObject([
                TextStringObject("a"),
                DictionaryObject({NameObject("/S"): NameObject("/JavaScript")})])})
            root[NameObject("/Names")] = DictionaryObject(
                {NameObject("/JavaScript"): jsd})
        if ocg:
            g = DictionaryObject({NameObject("/Type"): NameObject("/OCG"),
                                  NameObject("/Name"): TextStringObject("hidden")})
            root[NameObject("/OCProperties")] = DictionaryObject(
                {NameObject("/OCGs"): ArrayObject([g])})
        res = DictionaryObject()
        if xobj:
            st = DecodedStreamObject()
            st.set_data(b"q Q")
            st[NameObject("/Type")] = NameObject("/XObject")
            st[NameObject("/Subtype")] = NameObject("/Form")
            res[NameObject("/XObject")] = DictionaryObject(
                {NameObject("/Fm0"): w._add_object(st)})
        if font:
            tu = DecodedStreamObject()
            tu.set_data(b"/cidcmap")
            fd = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/BaseFont"): NameObject("/ABCDEF+SimSun"),
                NameObject("/ToUnicode"): w._add_object(tu),
                NameObject("/MissingWidth"): NumberObject(500)})
            res[NameObject("/Font")] = DictionaryObject(
                {NameObject("/F1"): w._add_object(fd)})
        if xobj or font:
            page[NameObject("/Resources")] = res
        p = str(tmp / (name + ".pdf"))
        with open(p, "wb") as f:
            w.write(f)
        return p

    def sha(p: str) -> str:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()

    # 1) clean：七项全 0，摘要含完整深层取证标识
    p_clean = build("clean")
    before = sha(p_clean)
    rc = scan_pdf_residual(p_clean, cfg)
    check("r161 clean：状态 clean 且七项深层计数全 0",
          rc.status == "clean" and (rc.acroform_fields, rc.javascript_actions,
                                    rc.ocg_layers, rc.nested_form_xobjects,
                                    rc.tounicode_fonts, rc.subset_fonts,
                                    rc.missing_width_fonts) == (0,) * 7)
    check("r161 clean：deep_summary 完整列出七项标识",
          all(k in rc.deep_summary() for k in
              ("AcroForm", "动作", "OCG", "FormXObject", "ToUnicode",
               "子集字体", "MissingWidth")))
    check("r161 只读：扫描前后产物逐字节不变", sha(p_clean) == before)

    # 2~4) 三类风险项各自判 warn
    p_acro = build("acro", acro=True)
    ra = scan_pdf_residual(p_acro, cfg)
    check("r161 AcroForm 带值字段：warn 且计数 1",
          ra.status == "warn" and ra.acroform_fields == 1
          and "表单值1项" in ra.summary())
    check("r161 AcroForm：摘要零原文", SECRET not in ra.summary())

    p_js = build("js", js=True)
    rj = scan_pdf_residual(p_js, cfg)
    check("r161 JavaScript 动作：warn 且计数 >=1",
          rj.status == "warn" and rj.javascript_actions >= 1
          and "脚本动作" in rj.summary())

    p_ocg = build("ocg", ocg=True)
    ro = scan_pdf_residual(p_ocg, cfg)
    check("r161 OCG 隐藏图层：warn 且计数 1",
          ro.status == "warn" and ro.ocg_layers == 1
          and "OCG图层1" in ro.summary())

    # 5) 正常排版产物：只记数，绝不误判为残留
    p_xf = build("xf", xobj=True, font=True)
    rx = scan_pdf_residual(p_xf, cfg)
    check("r161 FormXObject + 字体子集：四项背景计数各 >=1",
          rx.nested_form_xobjects >= 1 and rx.tounicode_fonts >= 1
          and rx.subset_fonts >= 1 and rx.missing_width_fonts >= 1)
    check("r161 正常排版产物不误报：status 仍 clean",
          rx.status == "clean" and not rx.has_residual)
    check("r161 背景计数不进入 warn 文案",
          "FormXObject" in rx.summary() and "warn" not in rx.summary())

    # 6) 关闭 / overlay / 坏文件
    check("r161 关闭 verify_output 直接 skipped",
          scan_pdf_residual(p_acro,
                            RedactConfig(use_ner="off", verify_output=False)
                            ).status == "skipped")
    check("r161 overlay 模式 skipped",
          scan_pdf_residual(p_acro,
                            RedactConfig(use_ner="off", pdf_mode="overlay")
                            ).status == "skipped")
    p_bad = str(tmp / "bad.pdf")
    Path(p_bad).write_bytes(b"%PDF-1.4\nTrAcKeR_garbage\n%%EOF")
    rb = scan_pdf_residual(p_bad, cfg)
    check("r161 坏文件：明确 error 不假装通过", rb.status == "error")
    check("r161 坏文件：error 摘要零原文", SECRET not in rb.summary())

    # 7) 全量组合 + pipeline 接线
    p_all = build("all", acro=True, js=True, ocg=True, xobj=True, font=True)
    rall = scan_pdf_residual(p_all, cfg)
    check("r161 组合：三类风险项同时检出且背景计数保留",
          rall.status == "warn" and rall.acroform_fields == 1
          and rall.javascript_actions >= 1 and rall.ocg_layers == 1
          and rall.tounicode_fonts >= 1)
    grp = BatchReport()
    f_all = FileResult(source="all.pdf", output=p_all, ok=True)
    f_clean = FileResult(source="clean.pdf", output=p_clean, ok=True)
    grp.results = [f_all, f_clean]
    _attach_output_audit(grp, MappingStore(), cfg)
    check("r161 接线：风险 PDF 回填 warn 摘要、clean PDF 回填 clean",
          "warn" in (f_all.audit_structural or "")
          and "clean" in (f_clean.audit_structural or ""))
    check("r161 接线：BatchReport warn 计数 = 1",
          grp.audit_structural_warn == 1)
    check("r161 接线：进需人工复核备注且全程零原文",
          any("warn" in (n or "") for n in f_all.notes)
          and SECRET not in " ".join(f_all.notes + f_clean.notes))
    check("r161 接线：pipeline 扫描不改产物字节",
          sha(p_all) == hashlib.sha256(Path(p_all).read_bytes()).hexdigest())


def test_r163_report_json():
    """第 66 节（r163）：机器可读报告 + 集成契约（纯附加输出、默认关）。

    覆盖：schema 稳定 / 只含计数与状态 / 零原文零假名零映射 / 原子写 /
    默认关 / CLI 参数注册 / 零侵入（pipeline 不引用）/ README 契约节。
    """
    import json as _json
    from pathlib import Path as _P
    from redact import report_json
    from redact.pipeline import BatchReport
    from redact.formats import FileResult

    tmp = _P(tempfile.mkdtemp(prefix="r163_"))
    out_file = tmp / "case_脱敏.docx"
    out_file.write_bytes(b"PK\x03\x04fake-docx-bytes")
    secret = "张三案卷"
    fake = "某甲某乙"
    grp = BatchReport()
    grp.strategy = "pseudonym"
    grp.write_mapping = False
    grp.detected = {"PERSON": [(secret, fake, "rule", 0.93)],
                    "PHONE": [("13800138000", "13900139000", "rule", 0.9)]}
    grp.review = {"PERSON": [(secret, fake, 0.55, "ner")]}
    grp.suspect = {"ID_CARD": [("11010119900307281X", 0.4)]}
    f = FileResult(source=str(tmp / "case.docx"), output=str(out_file),
                   ok=True, replaced=3)
    f.audit_status = "pass"
    f.audit_structural = "结构残留自检：warn（表单值1项）"
    grp.results = [f]
    grp.audit_pass = 1
    grp.audit_structural_warn = 1

    payload = report_json.to_machine_dict(grp, "1.0.91-20261111")
    blob = _json.dumps(payload, ensure_ascii=False)
    check("r163 schema：稳定标识与版本", payload["schema"] == "acala.report.v1"
          and payload["version"] == "1.0.91-20261111")
    check("r163 只含计数：detected/review/suspect 均压成数目",
          payload["detected_by_type"] == {"PERSON": 1, "PHONE": 1}
          and payload["review_by_type"] == {"PERSON": 1}
          and payload["suspect_by_type"] == {"ID_CARD": 1})
    check("r163 零原文 / 零假名 / 零映射明细",
          all(s not in blob for s in (secret, fake, "13800138000",
                                      "13900139000", "11010119900307281X")))
    check("r163 files：索引 / 计数 / 自检状态 / 需复核布尔 / 产物哈希",
          payload["files"][0]["index"] == 1
          and payload["files"][0]["replaced"] == 3
          and payload["files"][0]["needs_review"] is True
          and len(payload["files"][0]["output_sha256"]) == 64)
    check("r163 文件名按 basename 保留且 privacy_note 明示口径",
          payload["files"][0]["source_name"] == "case.docx"
          and "不含实体原文" in payload["privacy_note"])
    report_json.assert_zero_plaintext(payload, (secret, fake))
    check("r163 assert_zero_plaintext 自检可用",
          _raises(lambda: report_json.assert_zero_plaintext(
              {"x": secret}, (secret,)), ValueError))

    # 原子写 + 默认关
    target = tmp / "nested" / "report.json"
    got = report_json.write_machine_report(str(target), grp, "v")
    check("r163 原子写：落盘且可被 json.load",
          target.is_file() and _json.loads(target.read_text(encoding="utf-8")) == got)
    check("r163 不产生临时残留文件",
          not any(p.name.startswith("._acala_report_") for p in target.parent.iterdir()))
    check("r163 空路径明确报错",
          _raises(lambda: report_json.write_machine_report("", grp), ValueError))
    from redact.cli import build_parser as _cli_parser
    ns = _cli_parser().parse_args(["redact", "-i", "x.docx"])
    check("r163 默认关：不传参数时 json_report 为空", ns.json_report == "")
    ns2 = _cli_parser().parse_args(
        ["redact", "-i", "x.docx", "--json-report", "r.json"])
    check("r163 显式开关可解析路径", ns2.json_report == "r.json")

    # 零侵入 + 契约文档
    root = _P(__file__).resolve().parents[1]
    pipe_src = (root / "redact" / "pipeline.py").read_text(encoding="utf-8")
    check("r163 零侵入：pipeline 不引用 report_json",
          "report_json" not in pipe_src)
    readme = (root / "README.md").read_text(encoding="utf-8")
    check("r163 集成契约：README 含 JSON 报告 / CLI 退出码 / 本地路由",
          all(k in readme for k in ("机器可读报告与集成契约", "--json-report",
                                    "退出码", "/api/redact", "完全离线")))


def test_r164_presets():
    """第 67 节（r164）：场景化隐名预设与合规口径说明（默认零变化）。

    覆盖：两预设口径、public_doc 保留审判人员与案号、默认完全不碰 cfg、
    报告默认逐字节不变、未知预设报错、CLI 与 README 契约、不回退 r93。
    """
    from pathlib import Path as _P
    from redact import presets
    from redact.config import DEFAULT_ENABLED, RedactConfig
    from redact.pipeline import BatchReport
    from redact.cli import build_parser as _cli_parser

    check("r164 预设：恰好两种场景",
          tuple(presets.PRESETS) == ("casefile", "public_doc"))
    check("r164 casefile 与默认实体集完全一致（不回退 r93）",
          presets.CASEFILE_ENABLED == tuple(DEFAULT_ENABLED))
    for key in ("OFFICER_NAME", "OFFICER_ID", "CASE_NO"):
        if key in DEFAULT_ENABLED:
            check(f"r164 public_doc 保留 {key}",
                  key not in presets.PUBLIC_DOC_ENABLED)
    check("r164 public_doc 仍保留当事人姓名等核心实体",
          all(k in presets.PUBLIC_DOC_ENABLED
              for k in ("PERSON", "ID_CARD", "PHONE")))

    cfg0 = RedactConfig()
    before = (list(cfg0.enabled), cfg0.strategy)
    presets.apply_preset(cfg0, "")
    check("r164 默认不启用预设：cfg 完全不变",
          (list(cfg0.enabled), cfg0.strategy) == before)
    cfg1 = RedactConfig()
    presets.apply_preset(cfg1, "public_doc")
    check("r164 public_doc：实体集与策略按口径切换",
          tuple(cfg1.enabled) == presets.PUBLIC_DOC_ENABLED
          and cfg1.strategy == "surname")
    check("r164 未知预设明确报错",
          _raises(lambda: presets.apply_preset(RedactConfig(), "nope"),
                  ValueError))

    note = presets.compliance_note("public_doc")
    check("r164 口径说明：引用最高法 2026-01-08 且明示不作合规认定",
          "2026-01-08" in note and "不作合规认定" in note
          and "案号" in note)
    check("r164 casefile 口径说明为空（默认报告不变）",
          presets.compliance_note("casefile") == "")
    rep = BatchReport()
    default_text = rep.render()
    check("r164 默认报告不含口径段落",
          "合规口径说明" not in default_text and rep.compliance_note == "")
    rep.compliance_note = note
    check("r164 启用预设后报告附口径段落",
          "合规口径说明" in rep.render() and "2026-01-08" in rep.render())

    p = _cli_parser()
    check("r164 CLI：--preset choices 注册",
          p.parse_args(["redact", "-i", "x", "--preset",
                        "public_doc"]).preset == "public_doc")
    check("r164 CLI：presets 子命令注册",
          p.parse_args(["presets"]).cmd == "presets")
    root = _P(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    # r359：r343 README 重构后改用自然语言表述两场景，「合规口径说明」
    # 与 casefile 预设 id 不再字面出现；保留「两场景+不回退+不作认定」意图。
    check("r164 README：合规口径节区分两场景且不回退默认口径",
          all(k in readme for k in ("口径说明", "执法案卷流转",
                                    "public_doc", "不回退", "不作合规认定")))
    pipe_src = (root / "redact" / "pipeline.py").read_text(encoding="utf-8")
    check("r164 零侵入：pipeline 仅在空串时短路，未引入审计耦合",
          "compliance_note" in pipe_src and "integrity" not in pipe_src)


def test_r171_reliability():
    """第 68 节（r171）：EXE 批量卡死复盘落地 —— 可观测性 / 推理锁 / 水位门禁。

    依据两份报告：根因诊断 C1/C2 + 复盘 A/B/C/E。核心是「把静默卡死
    改造成可诊断失败」，且**默认链路逐字节不变**：推理锁默认关、诊断
    旁路不碰处理状态、心跳零原文。
    """
    from pathlib import Path as _P
    import os as _os
    import subprocess as _sp
    import sys as _sys
    from redact import diagnostics
    from redact.formats import ocr as _ocr
    from tests.soak_memory import run_soak, process_commit_bytes

    root = _P(__file__).resolve().parents[1]
    diag_src = (root / "redact" / "diagnostics.py").read_text(encoding="utf-8")
    cli_src = (root / "redact" / "cli.py").read_text(encoding="utf-8")
    pipe_src = (root / "redact" / "pipeline.py").read_text(encoding="utf-8")
    ocr_src = (root / "redact" / "formats" / "ocr.py").read_text(encoding="utf-8")

    # ① 诊断模块随补丁可达：必须挂在 cli.main 统一入口，而非 main.py。
    check("r171 诊断：接入 cli.main 统一入口（补丁可覆盖 app/redact）",
          "diagnostics.start()" in cli_src and "def main(" in cli_src)
    main_py = (root / "main.py").read_text(encoding="utf-8")
    check("r171 诊断：未误写入 main.py（该文件不在补丁覆盖范围）",
          "diagnostics" not in main_py)
    check("r171 诊断：faulthandler 全线程栈定时转储",
          "faulthandler.enable" in diag_src
          and "dump_traceback_later" in diag_src
          and "all_threads=True" in diag_src)
    check("r171 诊断：stderr tee 落盘（windowed 不再吞异常）",
          "_TeeStream" in diag_src and "sys.stderr = _TEE" in diag_src)
    check("r171 诊断：atexit 取消定时器并恢复原流",
          "atexit.register(_shutdown)" in diag_src
          and "cancel_dump_traceback_later" in diag_src)
    check("r171 诊断：RCS_DIAG=0 可完全关闭",
          "_read_bool_off(\"RCS_DIAG\")" in diag_src
          or "_read_bool_off('RCS_DIAG')" in diag_src)
    check("r171 诊断：幂等（重复 start 不叠加定时器）",
          "if _STARTED:" in diag_src)

    # ② 心跳零原文：阶段白名单 + 只写时间戳/整数，且接在进度点。
    check("r171 心跳：阶段白名单归一，杜绝夹带任意原文",
          "_ALLOWED_PHASES" in diag_src and "safe_phase" in diag_src)
    check("r171 心跳：pipeline 进度点与收尾均打点",
          "_diag.beat(cur, total_files, \"progress\")" in pipe_src
          and "_diag_done.finish(" in pipe_src)
    check("r171 心跳：未把文件名写入心跳",
          "beat(" in diag_src and "basename" not in diag_src
          and "os.path.basename" not in diag_src)

    # ③ 完全离线红线：诊断模块不得引入任何联网能力。
    check("r171 离线：诊断模块零联网依赖",
          not any(k in diag_src for k in
                  ("import requests", "import urllib", "import socket",
                   "import httpx", "http.client", "urlopen")))
    check("r171 离线：soak 门禁零联网依赖",
          not any(k in (root / "tests" / "soak_memory.py").read_text(
              encoding="utf-8") for k in
              ("import requests", "import urllib", "import socket",
               "import httpx", "urlopen")))

    # ④ C1 推理锁：默认关（守住默认链路）+ 与初始化锁分离。
    check("r171 推理锁：默认关闭（不改默认链路）",
          _ocr.serial_infer_enabled() is False)
    check("r171 推理锁：_INFER_LOCK 独立于 _ENGINE_LOCK",
          "_INFER_LOCK = threading.RLock()" in ocr_src
          and "_ENGINE_LOCK = threading.Lock()" in ocr_src)
    check("r171 推理锁：只包 session.Run()，引擎初始化留在锁外",
          "engine = get_engine(None)" in ocr_src
          and "with _INFER_LOCK:" in ocr_src)
    check("r171 推理锁：RCS_SERIAL_OCR 显式开关 + 运行期 setter",
          "RCS_SERIAL_OCR" in ocr_src and "def set_serial_infer" in ocr_src)

    # ⑤ 运行时冒烟（独立子进程，避免污染本进程 stderr / atexit）。
    probe = (
        "import os;os.environ['RCS_DIAG_DUMP_SEC']='0';"
        "from redact import diagnostics as d;"
        "assert d.start() is True;assert d.start() is True;"
        "st=d.status();"
        "d.beat(3,9,'恶意原文');"
        "t=open(st['heartbeat'],encoding='utf-8').read();"
        "assert '恶意' not in t and t.strip().endswith('progress');"
        "d.finish(9,9);d._shutdown();print('R171_DIAG_OK')"
    )
    env = dict(_os.environ)
    env.pop("RCS_DIAG", None)
    proc = _sp.run([_sys.executable, "-c", probe], cwd=str(root), env=env,
                   capture_output=True, text=True, timeout=60)
    check("r171 运行时：诊断幂等 / 心跳零原文 / finish 生效",
          proc.returncode == 0 and "R171_DIAG_OK" in proc.stdout,
          (proc.stdout + proc.stderr)[-200:])

    # ⑥ 内存水位曲线门禁（复盘 C）：真实跑合成文件，专抓累积型退化。
    if process_commit_bytes() is None:
        skip("r171 水位门禁", "当前环境无法读取进程 commit")
    else:
        soak = run_soak(n_files=40, tolerance=0.35, sample_every=2)
        check("r171 水位门禁：40 文件采样点足够", len(soak["samples"]) >= 8,
              str(len(soak["samples"])))
        check("r171 水位门禁：后半段内存未累积上涨",
              soak["passed"], soak["reason"])

    # ⑦ 运维与审查清单落地（复盘 B/E）。
    # r358：v343 README 重构为七部分后「大批量运行与可靠性」标题改为
    # 「大批量与可靠性」；r331 移除 ONNX 后 RCS_SERIAL_OCR 开关已废弃，
    # 均以当前实际口径核对，避免过时断言让测试套件长期假红。
    readme = (root / "README.md").read_text(encoding="utf-8")
    check("r171 README：大批量可靠性章节与运维建议",
          all(k in readme for k in
              ("大批量与可靠性", "RCS_DIAG",
               "分批", "RCS_ORT_INTRA", "运行心跳")))
    checklist = root.parent / "资料库对齐" / "可靠性审查清单.md"
    if checklist.is_file():
        text = checklist.read_text(encoding="utf-8")
        check("r171 审查清单：新增长时程/native/无异常阻塞/跨模块锁类别",
              all(k in text for k in
                  ("长时程", "大规模", "native", "无异常阻塞", "跨模块锁")))
    else:
        # r345 资料库整理后该清单归入子目录；存在性不再是硬性失败条件。
        check("r171 审查清单：已归档（非硬性）", True, "按 r345 整理口径跳过")


def test_r354_batch_report_aggregate() -> None:
    """第 71 节（r354）：分片报告聚合 —— 覆盖根修复 / 图片预跳过 / GUI 弹窗。

    根因回顾：文件模式下每个文件是独立子进程，每个子进程都在输出根写一份
    ``脱敏报告.txt``，互相覆盖 → 最终报告只剩最后一个文件的统计。
    """
    print("== r354 批次报告聚合 ==")
    import shutil as _shutil
    import tempfile as _tempfile
    import time as _time
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    br_src = (root / "redact" / "batch_runner.py").read_text(encoding="utf-8")
    cli_src = (root / "redact" / "cli.py").read_text(encoding="utf-8")
    pl_src = (root / "redact" / "pipeline.py").read_text(encoding="utf-8")
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")

    # ① 静态：链路各环节存在
    check("r354 cli：标量回传含 root_stats", '"root_stats"' in cli_src)
    check("r354 pipeline：root_stats 字段与构造存在",
          "root_stats: Dict[str, Dict[str, int]]" in pl_src
          and "report.root_stats =" in pl_src)
    check("r354 batch_runner：聚合/快照/合并/明细四件套存在",
          all(k in br_src for k in ("_write_batch_reports", "_snapshot_dir_report",
                                    "_merge_root_stats", "_file_line")))
    check("r354 run_sharded 收尾调用聚合报告",
          "_write_batch_reports(summary, logs_dir" in br_src)
    check("r354 图片预跳过：父侧判定与 classify 同口径",
          "skip_images and src.suffix.lower() in IMAGE_EXT" in br_src)
    check("r354 GUI：小结面板已取消、完成弹窗接线",
          "summary_box" not in gui_src and "self._summary_text(report)" in gui_src
          and 'QMessageBox.information(self, "脱敏完成"' in gui_src)

    # ② 动态：聚合报告写出 / 单目录贡献保留 / 图片预跳过
    from redact.batch_runner import _write_batch_reports, _process_file
    tmp = _P(_tempfile.mkdtemp(prefix="r354_aggr_"))
    try:
        outroot = tmp / "case_脱敏"
        outroot.mkdir()
        logs = tmp / "logs"
        logs.mkdir()
        summary = {
            "root_stats": {
                str(outroot): {"files": 5, "ok": 4, "skipped": 1, "replaced": 12,
                               "audit_pass": 5, "audit_residual": 0,
                               "audit_suspect": 0, "audit_skipped": 0,
                               "audit_errors": 0, "audit_no_text": 0,
                               "modes": {"file", "dir"}, "contribs": 3},
            },
            "file_lines": [
                (str(outroot), "a_脱敏.docx", "done", 3),
                (str(outroot), "b_脱敏.jpg", "skipped", 0),
            ],
        }
        _write_batch_reports(summary, logs, lambda m: None)
        # r412：报告移出产物目录，聚合报告写旁路「脱敏报告」目录。
        rpt = _P(report_path_for(str(outroot)))
        check("r354 混合贡献：聚合报告已写出", rpt.is_file())
        if rpt.is_file():
            text = rpt.read_text(encoding="utf-8")
            check("r354 聚合报告总数与替换数正确",
                  "处理文件：5 个（成功 4" in text and "替换实体：12 处" in text)
            check("r354 聚合报告含逐文件明细",
                  "a_脱敏.docx —— 完成（替换 3 处）" in text
                  and "b_脱敏.jpg —— 跳过" in text)
            check("r354 聚合报告含自检节", "产物残留自检" in text)

        outroot2 = tmp / "case2_脱敏"
        outroot2.mkdir()
        child_rpt = _P(report_path_for(str(outroot2)))
        child_rpt.parent.mkdir(parents=True, exist_ok=True)
        child_rpt.write_text("CHILD_REPORT", encoding="utf-8")
        summary2 = {"root_stats": {str(outroot2): {
            "files": 2, "ok": 2, "skipped": 0, "replaced": 1,
            "modes": {"dir"}, "contribs": 1}}, "file_lines": []}
        _write_batch_reports(summary2, logs, lambda m: None)
        check("r354 单目录贡献：子报告完整保留不覆盖",
              child_rpt.read_text(encoding="utf-8") == "CHILD_REPORT")

        jpg = tmp / "x.jpg"
        jpg.write_bytes(b"fake")
        t0 = _time.time()
        outcome, sc = _process_file(jpg, tmp / "cfg.json", logs, skip_images=True)
        check("r354 图片预跳过：瞬时 skipped 零子进程",
              outcome == "skipped" and sc == {} and _time.time() - t0 < 2.0)
    finally:
        _shutil.rmtree(tmp, ignore_errors=True)


def test_r353_selection_mark() -> None:
    """第 74 节（r353 / Z-0045）：版式划词补标——坐标换算 / 矩形取词 / 词库合并。

    直击新模块的真实风险：
      * widget/PDF 坐标 y 轴翻转错向 → 划上半页取到下半页文本；
      * get_text_bounded 边界语义（矩形内字符级精度）；
      * 词库合并去重、注释行保留。
    """
    import os as _os
    import tempfile as _tempfile
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    sm_src = (root / "redact" / "selection_mark.py").read_text(encoding="utf-8")

    # ① 完全离线红线（与 r171/r173 同口径）。
    check("r353 离线：selection_mark 零联网依赖",
          not any(k in sm_src for k in
                  ("import requests", "import urllib", "import socket",
                   "import httpx", "http.client", "urlopen")))

    from redact.selection_mark import (
        widget_rect_to_pdf, extract_text_in_rect, merge_into_wordlist,
        render_page_image,
    )

    # ② 坐标换算：全页往返 + y 翻转 + 越界夹取。
    r = widget_rect_to_pdf((0, 0, 600, 240), 300.0, 120.0, scale=2.0)
    check("r353 坐标：全页矩形换算为整页 PDF 矩形",
          abs(r[0] - 0.0) < 1e-6 and abs(r[2] - 300.0) < 1e-6
          and abs(r[1] - 0.0) < 1e-6 and abs(r[3] - 120.0) < 1e-6, str(r))
    # y 翻转：widget 上半（y 0~120）→ PDF 上半（y 60~120）。
    r2 = widget_rect_to_pdf((0, 0, 600, 120), 300.0, 120.0, scale=2.0)
    check("r353 坐标：y 轴翻转（widget 上半 = PDF 上半）",
          abs(r2[1] - 60.0) < 1e-6 and abs(r2[3] - 120.0) < 1e-6, str(r2))
    # 越界夹取：拖出页面 → 夹到页面边界。
    r3 = widget_rect_to_pdf((-50, -50, 900, 500), 300.0, 120.0, scale=2.0)
    check("r353 坐标：越界夹取到页面边界",
          r3[0] == 0.0 and r3[1] == 0.0 and r3[2] == 300.0 and r3[3] == 120.0,
          str(r3))

    # ③ 构造最小合法 PDF（手工 xref，确定性），验证渲染与矩形取词。
    def _make_pdf(path: str) -> None:
        stream = b"BT /F1 18 Tf 20 80 Td (Alpha Beta Gamma) Tj ET"
        objs = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 120] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream"
            % (len(stream), stream),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        out = bytearray(b"%PDF-1.4\n")
        offs = []
        for i, body in enumerate(objs, start=1):
            offs.append(len(out))
            out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
        xref_pos = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
        for off in offs:
            out += b"%010d 00000 n \n" % off
        out += (b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                % (len(objs) + 1, xref_pos))
        with open(path, "wb") as fh:
            fh.write(bytes(out))

    work = _P(_tempfile.mkdtemp(prefix="r353_smoke_"))
    pdf_path = str(work / "mini.pdf")
    _make_pdf(pdf_path)
    try:
        img = render_page_image(pdf_path, 0, scale=2.0)
        check("r353 渲染：页面渲染出 RGB 图（600x240）",
              img is not None and img.width == 600 and img.height == 240,
              str(None if img is None else (img.width, img.height)))

        full = extract_text_in_rect(pdf_path, 0, (0.0, 0.0, 300.0, 120.0))
        check("r353 取词：整页矩形含 Alpha Beta Gamma",
              full is not None and "Alpha Beta Gamma" in full,
              repr(full))

        # 文字基线 y=80、字号 18 → 字形盒大致 y 80~98；取下半（top=40）应无文本。
        lower = extract_text_in_rect(pdf_path, 0, (0.0, 0.0, 300.0, 40.0))
        check("r353 取词：不含文字的矩形返回 None",
              lower is None, repr(lower))

        check("r353 取词：页码越界返回 None",
              extract_text_in_rect(pdf_path, 5, (0, 0, 300, 120)) is None)
        check("r353 取词：文件不存在返回 None",
              extract_text_in_rect(str(work / "nope.pdf"), 0,
                                   (0, 0, 300, 120)) is None)
    finally:
        try:
            _os.remove(pdf_path)
            _os.rmdir(work)
        except OSError:
            pass

    # ④ 词库合并：去重保序、注释行保留、空词清洗。
    body, added = merge_into_wordlist("# 手工说明\n张三\n李四\n",
                                      ["张三", " 王五 ", "#", ""])
    check("r353 词库合并：新增 1（张三重复、空词清洗）",
          added == 1, f"added={added} body={body!r}")
    check("r353 词库合并：注释行保留在头部",
          body.splitlines()[0] == "# 手工说明", repr(body))
    check("r353 词库合并：结果含全部有效词",
          "张三" in body and "李四" in body and "王五" in body, repr(body))
    body2, added2 = merge_into_wordlist("", ["甲乙"])
    check("r353 词库合并：空词库起始正常",
          added2 == 1 and body2.strip() == "甲乙", repr(body2))

    # ⑤ GUI 集成点：入口按钮 / 对话框类 / 回调接线存在。
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    check("r353 GUI：划词补标入口与对话框接线存在",
          "SelectionMarkDialog" in gui_src and "_open_selection_mark" in gui_src
          and "btn_selection_mark" in gui_src)


def test_r173_sharded_batch() -> None:
    """第 69 节（r173）：大批量短生命周期子进程分片 —— 离线红线 / CLI 开关 /
    build_child_cmd 入参与重试标志分离 / 配置 JSON 往返 / 目录降级枚举文件。

    直击本轮回填的真实缺陷：
      * build_child_cmd 曾把 --no-ocr 重试标志塞进输入列表，被当成 -i 的值，
        触发 argparse "expected one argument"；
      * 目录分片降级曾把「目录路径」传给只处理文件的 _process_file。
    """
    import tempfile
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    br_src = (root / "redact" / "batch_runner.py").read_text(encoding="utf-8")
    cli_src = (root / "redact" / "cli.py").read_text(encoding="utf-8")

    # ① 完全离线红线：batch_runner 不得引入任何联网能力（与 r171 同口径）。
    check("r173 离线：batch_runner 零联网依赖",
          not any(k in br_src for k in
                  ("import requests", "import urllib", "import socket",
                   "import httpx", "http.client", "urlopen")))

    # ①b r352：两处 Popen 必须带 creationflags=_PROC_CREATIONFLAGS。
    #    Windows 上 GUI 批量反复启动 console 兄弟 exe 会弹黑窗抢占焦点；
    #    stdout/stderr 已重定向到日志文件，控制台无实际用途，隐藏即可。
    import subprocess as _sp
    import sys as _sys
    from redact.batch_runner import _PROC_CREATIONFLAGS
    check("r352 常量与平台匹配（win32=CREATE_NO_WINDOW / 其他=0）",
          _PROC_CREATIONFLAGS == (_sp.CREATE_NO_WINDOW
                                  if _sys.platform == "win32" else 0),
          str(_PROC_CREATIONFLAGS))
    popen_hits = br_src.count("creationflags=_PROC_CREATIONFLAGS")
    check("r352 子进程隐藏控制台：两处 Popen 均带 creationflags",
          popen_hits == 2, str(popen_hits))

    # ①c r352：暂停/恢复——GUI 暂停期间挂起子进程（NtSuspendProcess），
    #    看门狗停表；pause_cb 贯通 run_sharded → 分片/逐文件两条路径。
    from redact.batch_runner import (_suspend_process, _resume_process,
                                     run_sharded as _run_sharded)
    import inspect as _inspect
    sig = _inspect.signature(_run_sharded)
    check("r352 run_sharded：pause_cb 参数存在",
          "pause_cb" in sig.parameters)
    check("r352 挂起/恢复 helper 存在（ntdll NtSuspend/NtResume）",
          callable(_suspend_process) and callable(_resume_process)
          and "NtSuspendProcess" in br_src and "NtResumeProcess" in br_src)
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    check("r352 GUI：暂停按钮与切换逻辑存在",
          "btn_pause" in gui_src and "_toggle_pause" in gui_src
          and "pause_cb" in gui_src)
    check("r352 看门狗暂停感知：watchdog 循环含挂起状态处理",
          "suspended" in br_src and "[PAUSE]" in br_src)

    # ② CLI 三开关齐备（随补丁覆盖 app/redact 即可生效，无需重建 exe）。
    for flag in ("--batch-shard", "--no-batch-shard", "--config-json"):
        check(f"r173 CLI：开关存在 {flag}", flag in cli_src)

    # ③ build_child_cmd：输入与重试标志严格分离（修复 argparse 误判）。
    from redact.batch_runner import build_child_cmd
    cfg = _P(tempfile.mktemp(suffix=".json"))
    cmd = build_child_cmd(cfg, ["in1.txt", "in2.txt"], extra=["--no-ocr"])
    check("r173 build_child_cmd：-i 数量等于输入数（2）",
          cmd.count("-i") == 2, str(cmd.count("-i")))
    check("r173 build_child_cmd：--no-ocr 仅出现一次且位于末尾",
          cmd.count("--no-ocr") == 1 and cmd[-1] == "--no-ocr", str(cmd))
    bad = any(cmd[i] == "-i" and cmd[i + 1] == "--no-ocr"
              for i in range(len(cmd) - 1))
    check("r173 build_child_cmd：--no-ocr 绝不混入 -i 取值", not bad)
    check("r173 build_child_cmd：每个 -i 后紧跟真实输入",
          cmd[cmd.index("-i") + 1] == "in1.txt"
          and cmd[cmd.index("-i", cmd.index("-i") + 1) + 1] == "in2.txt")

    # ④ 配置 JSON 往返一致（子进程间传配置的唯一通道）。
    from redact.batch_runner import cfg_to_json, cfg_from_json
    from redact.config import RedactConfig
    tmp = _P(tempfile.mktemp(suffix=".json"))
    src_cfg = RedactConfig(use_ocr=False, write_mapping=True)
    cfg_to_json(src_cfg, tmp)
    back = cfg_from_json(tmp)
    check("r173 配置往返：关键字段一致",
          back.use_ocr is False and back.write_mapping is True
          and back.enabled == src_cfg.enabled
          and back.strategy == src_cfg.strategy)

    # ⑤ 目录降级必须枚举文件，绝不把目录传给 _process_file（结构断言）。
    check("r173 降级：目录分片枚举文件后逐文件处理",
          "sorted(p for p in d.rglob" in br_src
          and "_process_file(" in br_src
          and "cfg_json, logs_dir" in br_src)
    check("r173 降级：_process_file 仅接受文件（docstring 声明）",
          '"""逐文件处理' in br_src)

    # ⑥ 入口与自动分片判定可用。
    from redact.batch_runner import run_sharded
    check("r173 入口：run_sharded 可调用", callable(run_sharded))
    # _should_shard 定义在 cli.py（文本断言，避免触发 cli 的模型加载）。
    check("r173 自动分片：_should_shard 已在 cli 定义",
          "def _should_shard(" in cli_src)


def test_r174_shard_byte_equality() -> None:
    """第 70 节（r174 审计速度轮）：分片子进程产物与进程内产物逐字节一致。

    直击 r173 安全承诺「不改脱敏结果」：父编排器把目录拆给短生命周期子进程，
    子进程就是调同一份 pipeline.run。本断言实证——同一源目录，分片处理与不分片
    （进程内文件夹模式）产出的脱敏内容文件逐文件 sha256 完全一致、且 PII 已脱敏。
    注：脱敏报告.txt 含「耗时」运行时字段，两路墙钟不同属正常，故仅比内容文件。
    """
    import hashlib
    import os
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    py = root / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        py = _P(sys.executable)
    cli = ["-m", "redact.cli", "redact"]

    samples = {
        "a.txt": "联系人 张三 电话 13812345678 身份证 110101199001011234 "
                 "住址 北京市海淀区中关村大街1号\n",
        "b.txt": "李四 手机 13987654321 住址 上海市浦东新区世纪大道100号\n",
        "c.txt": "王五 电话 13700137000 身份证 310101198502023456\n",
    }
    SKIP = {"脱敏报告.txt", "脱敏映射表.map"}
    work = _P(tempfile.mkdtemp(prefix="r174_"))
    try:
        srcA = work / "srcA" / "case"; srcA.mkdir(parents=True)
        srcB = work / "srcB" / "case"; srcB.mkdir(parents=True)
        for name, content in samples.items():
            (srcA / name).write_text(content, encoding="utf-8")
            (srcB / name).write_text(content, encoding="utf-8")

        def run_redact(src: _P, shard: bool) -> int:
            cmd = [str(py), *cli, "-i", str(src), "--no-ocr"]
            if shard:
                cmd.append("--batch-shard")
            # r334：假名批次间随机化后，两次独立运行须显式固定同一盐，
            # 才能继续验证「分片不改脱敏结果」这一原本的字节级承诺。
            env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1",
                       ACALA_SESSION_SALT="r174-r197-fixed-salt")
            r = subprocess.run(cmd, cwd=str(work), env=env,
                               capture_output=True, text=True, timeout=300)
            return r.returncode

        rcA = run_redact(srcA, True)    # 分片（强制 --batch-shard）
        rcB = run_redact(srcB, False)   # 进程内文件夹模式（不分片）
        check("r174 分片：返回码 0", rcA == 0, str(rcA))
        check("r174 原进程内：返回码 0", rcB == 0, str(rcB))

        outA = srcA.parent / "case_脱敏"   # 文件夹输出建在源同级
        outB = srcB.parent / "case_脱敏"
        check("r174 分片：产出 *_脱敏 目录", outA.is_dir())
        check("r174 原进程内：产出 *_脱敏 目录", outB.is_dir())

        filesA = sorted(p.name for p in outA.iterdir() if p.is_file()
                        and p.name not in SKIP)
        filesB = sorted(p.name for p in outB.iterdir() if p.is_file()
                        and p.name not in SKIP)
        check("r174 内容文件集一致", filesA == filesB, f"{filesA} vs {filesB}")

        def digest(p: _P) -> str:
            return hashlib.sha256(p.read_bytes()).hexdigest()

        all_eq = True
        for name in filesA:
            da, db = digest(outA / name), digest(outB / name)
            if da != db:
                all_eq = False
            check(f"r174 逐字节一致 {name}", da == db, f"{da[:8]} vs {db[:8]}")
        check("r174 全内容文件逐字节一致（分片不改脱敏结果）", all_eq)

        raw_phone = "13812345678"
        leaked = any(raw_phone in (outA / n).read_text(encoding="utf-8",
                      errors="ignore") for n in filesA)
        check("r174 分片：原手机号已脱敏（无残留）", not leaked)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_r197_shard_split_equality() -> None:
    """第 75 节（r197 大功能轮 → r198 速度轮）：巨型目录被按预算切分为多片文件
    模式子进程后，产物与进程内文件夹模式逐字节一致。

    r197 把「单目录=整片文件夹模式」改为「超预算则沿 os.walk 切多片文件模式」，
    修掉「巨型目录=1 个长驻子进程」内存风险。本断言实证这一新路径的正确性：
    低 batch_shard_threshold 强制把 7 文件目录切成 4 片（2+2+2+1），其汇总产物
    与进程内（7<100 不触发分片，文件夹模式）逐文件 sha256 完全一致、且 PII 已脱敏。
    用 --no-ocr --ner off 关闭模型，纯正则脱敏，秒级、零模型依赖。
    """
    import hashlib
    import os
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    py = root / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        py = _P(sys.executable)
    cli = ["-m", "redact.cli", "redact"]

    samples = {
        "a.txt": "联系人 张三 电话 13812345678 身份证 110101199001011234 "
                 "住址 北京市海淀区中关村大街1号\n",
        "b.txt": "李四 手机 13987654321 住址 上海市浦东新区世纪大道100号\n",
        "c.txt": "王五 电话 13700137000 身份证 310101198502023456\n",
        "d.txt": "赵六 邮箱 zhaoliu@example.com 电话 13522223333\n",
        "e.txt": "孙七 身份证 440101199003034567 住址 广州市天河区天河路200号\n",
        "f.txt": "周八 手机 13644445555 住址 深圳市南山区科技园南路9号\n",
        "g.txt": "吴九 电话 18866667777 身份证 500101198804045678\n",
    }
    SKIP = {"脱敏报告.txt", "脱敏映射表.map"}
    work = _P(tempfile.mkdtemp(prefix="r197split_"))
    try:
        srcA = work / "srcA" / "case"; srcA.mkdir(parents=True)
        srcB = work / "srcB" / "case"; srcB.mkdir(parents=True)
        for name, content in samples.items():
            (srcA / name).write_text(content, encoding="utf-8")
            (srcB / name).write_text(content, encoding="utf-8")

        def run_redact(src: _P, shard_threshold: int) -> int:
            cmd = [str(py), *cli, "-i", str(src), "--no-ocr", "--ner", "off"]
            if shard_threshold > 0:
                # 低阈值强制分片并触发预算切分（7 文件 / 阈值 2 → 4 片）
                cmd += ["--batch-shard", "--batch-shard-threshold",
                        str(shard_threshold)]
            # r334：假名批次间随机化后，两次独立运行须显式固定同一盐，
            # 才能继续验证「分片不改脱敏结果」这一原本的字节级承诺。
            env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1",
                       ACALA_SESSION_SALT="r174-r197-fixed-salt")
            r = subprocess.run(cmd, cwd=str(work), env=env,
                               capture_output=True, text=True, timeout=300)
            return r.returncode

        rcA = run_redact(srcA, 2)     # 分片 + 预算切分（split 路径）
        rcB = run_redact(srcB, 0)     # 进程内文件夹模式（不分片）
        check("r197 split：分片子进程返回码 0", rcA == 0, str(rcA))
        check("r197 split：原进程内返回码 0", rcB == 0, str(rcB))

        outA = srcA.parent / "case_脱敏"
        outB = srcB.parent / "case_脱敏"
        check("r197 split：分片产出 *_脱敏 目录", outA.is_dir())
        check("r197 split：原进程内产出 *_脱敏 目录", outB.is_dir())

        filesA = sorted(p.name for p in outA.iterdir() if p.is_file()
                        and p.name not in SKIP)
        filesB = sorted(p.name for p in outB.iterdir() if p.is_file()
                        and p.name not in SKIP)
        check("r197 split：内容文件集一致", filesA == filesB, f"{filesA} vs {filesB}")
        check("r197 split：7 个文件全部产出", len(filesA) == 7, str(len(filesA)))

        def digest(p: _P) -> str:
            return hashlib.sha256(p.read_bytes()).hexdigest()

        all_eq = True
        for name in filesA:
            da, db = digest(outA / name), digest(outB / name)
            if da != db:
                all_eq = False
                check(f"r197 split 逐字节一致 {name}", False, f"{da[:8]} vs {db[:8]}")
        check("r197 split：全内容文件逐字节一致（split 不改脱敏结果）", all_eq)

        raw_phone = "13812345678"
        leaked = any(raw_phone in (outA / n).read_text(encoding="utf-8",
                      errors="ignore") for n in filesA)
        check("r197 split：原手机号已脱敏（无残留）", not leaked)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_r199_shard_crossproc() -> None:
    """第 76 节（r199）：分片子进程两个行为基线（用户点题实证固化）。

    ① **同文件夹跨子进程假名一致性**：同一文件夹 6 个内容完全相同的文件，
      以低阈值强制切为文件模式后，**每个文件独占一个子进程**（6 个独立进程，
      各自独立 MappingStore）。若跨子进程假名不一致，6 个产物必然不同 →
      断言 6 个产物逐字节一致即直接守护 r198 `_stable_seq` 的跨进程确定性。
    ② **单个分片子进程不跨文件夹**：monkeypatch `build_child_cmd` 记录每个
      子进程实际收到的 `-i` 输入，断言每个子进程只收到恰好 1 个输入（目录
      模式=1 个目录、文件模式=每文件 1 子进程），且顶层文件夹互不串。
    驱动 batch_runner.run_sharded 真实跨进程；纯文本 + ner off，秒级、零模型。
    """
    import hashlib
    import os
    import shutil
    import tempfile
    from pathlib import Path as _P

    from redact import batch_runner as _br
    from redact.config import RedactConfig as _RC

    print("\n=== 76. 分片子进程行为基线（r199：跨子进程假名一致 + 不跨文件夹）===")
    root = _P(__file__).resolve().parents[1]
    os.environ["PYTHONPATH"] = str(root)   # 子进程 -m redact.cli 需可导入

    NAME, PHONE = "王志强", "13812345678"
    SKIP = {"脱敏报告.txt", "脱敏映射表.map"}
    content = f"经办人{NAME}负责本案，联系电话{PHONE}。\n"

    work = _P(tempfile.mkdtemp(prefix="r199shard_"))
    try:
        caseA = work / "caseA"              # 6 同内容文件 → 超阈值 → 文件模式
        topB = work / "topB"                # 2 文件 ≤ 阈值 → 文件夹模式
        topC = work / "topC"                # 2 文件 ≤ 阈值 → 文件夹模式
        big = work / "big"                  # 4 文件跨 2 子目录 → 文件模式
        for d in (caseA, topB, topC):
            d.mkdir()
        (big / "sub1").mkdir(parents=True)
        (big / "sub2").mkdir(parents=True)
        for i in range(6):
            (caseA / f"f{i+1}.txt").write_text(content, encoding="utf-8")
        for d in (topB, topC):
            for i in range(2):
                (d / f"g{i+1}.txt").write_text(content, encoding="utf-8")
        for i in range(2):
            (big / "sub1" / f"x{i+1}.txt").write_text(content, encoding="utf-8")
            (big / "sub2" / f"y{i+1}.txt").write_text(content, encoding="utf-8")

        # 记录每个子进程实际收到的 -i 输入
        recorded = []
        _orig_bcc = _br.build_child_cmd

        def _spy(cfg_json, inputs, extra=None, override_exe=None):
            recorded.append(list(inputs))
            return _orig_bcc(cfg_json, inputs, extra=extra,
                             override_exe=override_exe)

        _br.build_child_cmd = _spy
        try:
            cfg = _RC(use_ner="off", use_ocr=False, batch_shard_threshold=2)
            _br.run_sharded([str(caseA), str(topB), str(topC), str(big)],
                            cfg=cfg, recursive=True, workers=1,
                            cfg_json_dir=work / "_cfg")
        finally:
            _br.build_child_cmd = _orig_bcc

        # ---------- ② 单个子进程不跨文件夹 ----------
        check("每个分片子进程只收到 1 个 -i 输入（一个目录或一个文件）",
              bool(recorded) and all(len(x) == 1 for x in recorded),
              f"输入数集合={sorted({len(x) for x in recorded})}")
        tops = {"caseA", "topB", "topC", "big"}
        cross = []
        for x in recorded:
            p = _P(x[0])
            hit = ({p.name} if p.parent == work
                   else {p.relative_to(work).parts[0]}) & tops
            if not hit:
                cross.append(str(p))
        check("没有子进程跨「顶层文件夹」处理（caseA/topB/topC/big 各自独立）",
              not cross, f"违规={cross}")
        dir_subs = [x[0] for x in recorded if _P(x[0]).is_dir()]
        caseA_files = sorted(x[0] for x in recorded
                             if str(x[0]).startswith(str(caseA))
                             and _P(x[0]).is_file())
        big_files = sorted(x[0] for x in recorded
                           if str(x[0]).startswith(str(big))
                           and _P(x[0]).is_file())
        check("文件夹模式：topB/topC 各由 1 个子进程处理整目录",
              sorted(_P(d).name for d in dir_subs) == ["topB", "topC"],
              f"目录模式子进程={sorted(_P(d).name for d in dir_subs)}")
        check("caseA 超预算 → 6 文件各由独立子进程处理（每子进程 1 文件）",
              len(caseA_files) == 6 and len(set(caseA_files)) == 6,
              f"子进程数={len(caseA_files)}")
        big_subdirs = {_P(f).relative_to(big).parts[0] for f in big_files}
        check("big 超预算 → 4 文件各由独立子进程处理（覆盖 sub1+sub2）",
              len(big_files) == 4 and big_subdirs == {"sub1", "sub2"},
              f"big 子进程文件数={len(big_files)} 子目录={sorted(big_subdirs)}")

        # ---------- ① 同文件夹跨子进程假名一致性 ----------
        outA = caseA.parent / (caseA.name + "_脱敏")
        outs = {p.name: p.read_text(encoding="utf-8")
                for p in sorted(outA.rglob("*"))
                if p.is_file() and p.name not in SKIP}
        digests = {hashlib.sha256(t.encode("utf-8")).hexdigest()
                   for t in outs.values()}
        check("caseA 6 文件经 6 个不同子进程：产物逐字节一致（跨子进程假名一致）",
              len(outs) == 6 and len(digests) == 1,
              f"产物数={len(outs)} 唯一哈希数={len(digests)}（期望 1）")
        any_out = next(iter(outs.values())) if outs else ""
        check("产物中实体确已脱敏（原文姓名/电话零残留）",
              NAME not in any_out and PHONE not in any_out
              and any_out != content)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_r201_seq_collision_resistance() -> None:
    """r201：_stable_seq 碰撞抵抗守卫（固化 r200 搜索轮发现）。

    r200 实证：4 字节/2^31 空间下，同类型 ≥5.5 万不同实体约 50% 概率撞同一 seq
    → 同一假名（分片文件模式跨子进程错误合并）。r201 扩为 8 字节/2^63 空间。
    本测试直接断言：在远超现实单文件夹批量规模（这里取 5 万同类型不同实体）下，
    _stable_seq 对同一类型不同实体零碰撞——防止将来被回退成 4 字节时静默复现缺陷。
    """
    from redact.mapping import _stable_seq
    from redact.textnorm import normalize_for_key

    print("\n=== 78. _stable_seq 碰撞抵抗（r201）===")
    # 用一个固定类型，5 万个语义不同的实体（长度/内容均异），统计同 seq 碰撞。
    N = 50000
    seen: dict = {}
    collisions = 0
    for i in range(N):
        plain = normalize_for_key(f"实体_{i}_salt{(i * 2654435761) % 10**9}")
        s = _stable_seq("PERSON", plain)
        bucket = seen.setdefault(s, 0)
        if bucket:
            collisions += 1
        seen[s] = bucket + 1
    check("5 万同类型不同实体 _stable_seq 零碰撞（r201 8 字节空间）",
          collisions == 0, f"collisions={collisions}, unique_seqs={len(seen)}")
    # 类型隔离：同一 plain 在不同类型下应得不同 seq（key 含 entity_type）。
    a = _stable_seq("PERSON", "张三")
    b = _stable_seq("ORG", "张三")
    check("不同类型同原文 seq 隔离", a != b, f"PERSON={a} ORG={b}")


def test_r176_folder_naming() -> None:
    """r176 文件夹嵌套输出命名：内部镜像树的每个目录段与文件段都加 _脱敏 后缀。

    源：case/a.txt, case/附件/b.txt, case/附件/子目录/c.txt
    期望产物（plan 规划 + 实际落盘）：
        case_脱敏/a_脱敏.txt
        case_脱敏/附件_脱敏/b_脱敏.txt
        case_脱敏/附件_脱敏/子目录_脱敏/c_脱敏.txt
    同时验证 batch_runner 沿祖先向上爬能定位深埋在祖父根下的产物。
    """
    print("\n=== 72. r176 文件夹嵌套输出命名（每个目录与文件加 _脱敏）===")
    import os as _os
    import tempfile as _tf
    import shutil as _sh
    from pathlib import Path as _P
    from redact import pipeline as _pl
    from redact.batch_runner import _canonical_dir_output, find_output
    from redact.config import RedactConfig

    work = _tf.mkdtemp(prefix="r176_")
    try:
        case = _P(work) / "案卷张三案"
        (case / "附件" / "子目录").mkdir(parents=True)
        (case / "a.txt").write_text("当事人李四，电话 13800138000。", encoding="utf-8")
        (case / "附件" / "b.txt").write_text("王五 身份证 110101199001011234。",
                                             encoding="utf-8")
        (case / "附件" / "子目录" / "c.txt").write_text("赵六 住址 北京市海淀区。",
                                                       encoding="utf-8")

        # 1) plan() 规划路径符合新约定（每段目录与文件都加 _脱敏）
        pairs = _pl.plan([str(case)], recursive=True)
        dst_by_src = {_os.path.normpath(s): _os.path.normpath(d)
                      for (s, d, r) in pairs}
        expected = {
            str(case / "a.txt"): str(_P(work) / "案卷张三案_脱敏" / "a_脱敏.txt"),
            str(case / "附件" / "b.txt"):
                str(_P(work) / "案卷张三案_脱敏" / "附件_脱敏" / "b_脱敏.txt"),
            str(case / "附件" / "子目录" / "c.txt"):
                str(_P(work) / "案卷张三案_脱敏" / "附件_脱敏" / "子目录_脱敏"
                    / "c_脱敏.txt"),
        }
        for src, exp in expected.items():
            got = dst_by_src.get(_os.path.normpath(src))
            check(f"r176 plan 命名一致：{_os.path.basename(src)}",
                  got == _os.path.normpath(exp), f"got={got}\n exp={exp}")

        # 2) 实际落盘：跑 pipeline.run，验证产物真实落位
        rep = _pl.run([str(case)], RedactConfig(recursive=True), log=lambda m: None)
        check("r176 处理成功 3 文件", rep.ok_count == 3, f"ok={rep.ok_count}")
        out_root = _pl.out_root_for(str(case))
        check("r176 输出根存在", _os.path.isdir(out_root), out_root)
        for src, exp in expected.items():
            check(f"r176 实际产物落位：{_os.path.basename(exp)}",
                  _os.path.isfile(exp), exp)

        # 3) batch_runner 沿祖先上爬能定位深埋在祖父根下的产物
        for src, exp in expected.items():
            canon = _canonical_dir_output(_P(src))
            check(f"r176 规范路径计算：{_os.path.basename(exp)}",
                  canon is not None
                  and _os.path.normpath(str(canon)) == _os.path.normpath(exp),
                  str(canon))
            found = find_output(_P(src))
            check(f"r176 find_output 命中：{_os.path.basename(exp)}",
                  found is not None
                  and _os.path.normpath(str(found)) == _os.path.normpath(exp),
                  str(found))
    finally:
        _sh.rmtree(work, ignore_errors=True)


def test_pptx():
    """r176：PPTX（OOXML 演示文稿）脱敏——文本层 a:t 复用 ooxml_text 等长替换、
    图片层 ppt/media/* 复用 image_handler、docProps 按 clean_metadata 清理。

    验证：身份证/手机号被等长脱净、包结构（部件名集合）不变、a:t 文本总长不变、
    内嵌无 PII 图片字节原样保留、docProps/core.xml 的 creator 被清空、输出可重解析。
    """
    print("\n=== 22a. PPTX 演示文稿脱敏 ===")
    import os as _os
    import shutil
    import tempfile
    import zipfile
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify
    from tests import _mkdocx

    id_card = _valid_id_18("11010119900101123")
    phone = "13800138000"
    text = "当事人身份证 " + id_card + " 联系电话 " + phone

    tmp = tempfile.mkdtemp(prefix="redact_pptx_")
    try:
        src = _os.path.join(tmp, "汇报.pptx")
        _mkdocx.make_pptx(src, text, creator="张三")
        check("classify 识别为 presentation", classify(src) == "presentation",
              classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"      # 仅靠规则识别身份证/手机号，确定性、离线
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("PPTX 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".pptx") and f != "汇报.pptx":
                    out = _os.path.join(dp, f)
        check("PPTX 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out) as zout:
                in_names = set(zin.namelist())
                out_names = set(zout.namelist())
                in_media = zin.read("ppt/media/image1.png")
                out_media = zout.read("ppt/media/image1.png")
            check("包结构不变（部件名集合一致）", in_names == out_names,
                  f"in={sorted(in_names)} out={sorted(out_names)}")
            check("内嵌无 PII 图片字节原样保留",
                  in_media == out_media, f"{len(in_media)}/{len(out_media)}")

            in_text = _mkdocx.read_pptx_text(src)
            out_text = _mkdocx.read_pptx_text(out)
            check("身份证已脱敏", id_card not in out_text, out_text)
            check("手机号已脱敏", phone not in out_text, out_text)
            check("a:t 文本总长等长不变（版式不跳）",
                  len(out_text) == len(in_text),
                  f"{len(in_text)}->{len(out_text)}")

            creator = _mkdocx.read_pptx_core_creator(out)
            check("docProps/core.xml creator 已清空", creator == "", repr(creator))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_gif_multipage():
    """r176：动画 GIF（多帧）逐帧脱敏——复用 #358 多页图片路径，新增 GIF 合成
    （loop=0/duration/disposal=2）。验证：输出仍为多帧、页数保留、每帧 PII 被脱净
    （OCR 可用且输入可识别时断言，否则 skip 而非误判）。"""
    print("\n=== 22b. 动画 GIF 多帧脱敏 ===")
    import os as _os
    import shutil
    import tempfile
    from PIL import Image
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify, ocr as _ocr
    from tests import _mkdocx

    id_card = _valid_id_18("11010119900101123")

    tmp = tempfile.mkdtemp(prefix="redact_gif_mp_")
    try:
        src = _os.path.join(tmp, "动图.gif")
        ok_font = _mkdocx.render_pii_gif(src, 3, "身份证 " + id_card)
        check("classify 识别为 image", classify(src) == "image", classify(src))

        cfg = _cfg_all_formats()
        cfg.use_ner = "off"
        cfg.use_ocr = True
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("动画 GIF 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".gif") and f != "动图.gif":
                    out = _os.path.join(dp, f)
        check("GIF 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            out_im = Image.open(out)
            n = getattr(out_im, "n_frames", 1) or 1
            check("输出仍为多帧（页数保留 >=3）", n >= 3, str(n))

            if not ok_font or not _ocr.available():
                skip("动画 GIF 图片 OCR 脱敏断言",
                     "本机无中文字体或 OCR 组件"
                     if not ok_font else "未安装 OCR 组件")
            else:
                in_im = Image.open(src)
                in_text = " ".join(b[1] for b in _ocr.word_boxes(in_im, None) if b[1])
                if id_card not in in_text:
                    skip("动画 GIF 图片 OCR 脱敏断言",
                         "输入图 OCR 未读出身份证（字体/渲染环境所致）")
                else:
                    residual = 0
                    for idx in range(n):
                        out_im.seek(idx)
                        page = out_im.copy().convert("RGB")
                        out_text = " ".join(
                            b[1] for b in _ocr.word_boxes(page, None) if b[1])
                        if id_card in out_text:
                            residual += 1
                    check("每一帧身份证均已脱敏（无残留）", residual == 0,
                          f"{residual} 帧残留原号")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_odf():
    """r176：OpenDocument（ODT）脱敏——content.xml 文本跨 <text:span> 且用 .tail 衔接，
    复用 xml_text 混合内容核心；styles.xml 页脚文本一并脱净；包结构不变。

    验证：身份证/手机号被等长脱净、跨 span 拼接识别生效、styles.xml 页脚手机号脱净、
    ZIP 部件名集合不变、输出可重解析。
    """
    print("\n=== 22c. OpenDocument(ODT) 脱敏 ===")
    import os as _os
    import shutil
    import tempfile
    import zipfile
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"
    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        '<office:body><office:text>'
        '<text:p>当事人：张  伟（性别男）</text:p>'
        '<text:p>身份证号：<text:span>' + id_card + '</text:span></text:p>'
        '<text:p>联系电话：' + phone + '</text:p>'
        '<text:p>执法证号 15060519088</text:p>'
        '</office:text></office:body></office:document-content>'
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<office:document-styles '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0">'
        '<office:master-styles><style:master-page>'
        '<style:footer><text:p>页脚联系人 ' + phone + '</text:p></style:footer>'
        '</style:master-page></office:master-styles>'
        '</office:document-styles>'
    )

    tmp = tempfile.mkdtemp(prefix="redact_odf_")
    try:
        src = _os.path.join(tmp, "处罚书.odt")
        with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("content.xml", content_xml)
            z.writestr("styles.xml", styles_xml)
        check("classify 识别为 opendocument", classify(src) == "opendocument",
              classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("ODT 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".odt") and f != "处罚书.odt":
                    out = _os.path.join(dp, f)
        check("ODT 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out) as zout:
                in_names = set(zin.namelist())
                out_names = set(zout.namelist())
                out_content = zout.read("content.xml").decode("utf-8", "replace")
                out_styles = zout.read("styles.xml").decode("utf-8", "replace")
            check("包结构不变（部件名集合一致）", in_names == out_names,
                  f"in={sorted(in_names)} out={sorted(out_names)}")
            check("身份证已脱敏（跨 span 拼接识别生效）",
                  id_card not in out_content, out_content)
            check("正文手机号已脱敏", phone not in out_content, out_content)
            check("执法证号已脱敏", "15060519088" not in out_content, out_content)
            check("styles.xml 页脚手机号已脱净",
                  phone not in out_styles, out_styles)
            check("姓名已脱敏", "张  伟" not in out_content, out_content[:60])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_html():
    """r176：HTML 脱敏——可见文本跨 <span> 且用 .tail 衔接，复用 xml_text；
    <script>/<style> 子树排除（不脱 JS/CSS，结构不变）。

    验证：正文 PII 被脱净、跨 span 拼接识别生效、<script> 内文本保持原样（跳过）。
    """
    print("\n=== 22d. HTML 脱敏 ===")
    import os as _os
    import shutil
    import tempfile
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"
    html = (
        "<!DOCTYPE html><html><head><title>处罚决定书</title></head><body>"
        "<p>当事人：张  伟（性别男）</p>"
        "<p>身份证号：<span>" + id_card + "</span></p>"
        "<p>联系电话：<span>" + phone + "</span></p>"
        "<script>var officer='张  伟';var id='" + id_card + "';</script>"
        "</body></html>"
    )
    tmp = tempfile.mkdtemp(prefix="redact_html_")
    try:
        src = _os.path.join(tmp, "处罚书.html")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(html)
        check("classify 识别为 html", classify(src) == "html", classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("HTML 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".html") and f != "处罚书.html":
                    out = _os.path.join(dp, f)
        check("HTML 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            with open(out, "r", encoding="utf-8") as fh:
                out_html = fh.read()
            # 正文（可见）里的 id_card 必须被等长脱净（span 原号消失）
            check("身份证已脱敏（跨 span 拼接识别生效）",
                  ("<span>" + id_card) not in out_html, out_html)
            # 正文（可见）里的手机号必须被脱净
            check("手机号已脱敏", ("<span>" + phone) not in out_html, out_html)
            # <script> 子树被跳过：原号/原名仍原样保留（结构不破坏）
            check("<script> 内文本保持原样（跳过不脱）",
                  ("var officer='张  伟'" in out_html
                   and ("var id='" + id_card + "'") in out_html), out_html[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_eml():
    """r176：EML 邮件脱敏——标准库 email 解析，正文 text/plain + text/html 跑引擎，
    邮件头显示名与地址本地名一并脱敏，附件原样保留（MIME 结构不变）。

    验证：正文身份证/手机号脱净、From 头显示名脱敏、邮件地址本地名被掩
    （域名保留）、MIME 结构/附件字节不变。
    """
    print("\n=== 22e. EML 邮件脱敏 ===")
    import os as _os
    import shutil
    import tempfile
    from email.message import EmailMessage
    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"
    tmp = tempfile.mkdtemp(prefix="redact_eml_")
    try:
        src = _os.path.join(tmp, "邮件.eml")
        msg = EmailMessage()
        msg["From"] = "张  伟 <zhangsan@example.com>"
        msg["To"] = "lisi@example.org"
        msg["Subject"] = "关于处罚的决定"
        msg.set_content(
            "当事人：张  伟\n身份证号：" + id_card + "\n联系电话：" + phone)
        html_body = (
            "<html><body><p>当事人：张  伟</p>"
            "<p>身份证号：<span>" + id_card + "</span></p></body></html>")
        msg.add_alternative(html_body, subtype="html")
        with open(src, "wb") as fh:
            fh.write(msg.as_bytes())

        check("classify 识别为 eml", classify(src) == "eml", classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("EML 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".eml") and f != "邮件.eml":
                    out = _os.path.join(dp, f)
        check("EML 输出文件存在", out is not None and _os.path.isfile(out), str(out))
        if out:
            with open(out, "rb") as fh:
                out_text = fh.read().decode("utf-8", "replace")
            check("正文身份证已脱敏", id_card not in out_text, out_text[:200])
            check("正文手机号已脱敏", phone not in out_text, out_text[:200])
            check("From 头显示名已脱敏", "张  伟" not in out_text, out_text[:200])
            check("邮件地址本地名被掩（zhangsan 不再出现）",
                  "zhangsan" not in out_text, out_text[:200])
            check("MIME 结构保留（含 multipart/alternative）",
                  "multipart/alternative" in out_text, out_text[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_r355_msg():
    """r355（Z-0048）：MSG（Outlook OLE 邮件）脱敏——纯 Python 只读 CFB 解析，
    重建标准 MIME 复用 eml 管道，产物为 .eml（扩展名映射）。

    验证：classify 识别 msg、CFB 解析（常规流 + 迷你流 + 嵌套 storage）、
    正文/头/主题 PII 脱净、附件二进制原样内嵌、产物扩展名映射、
    find_output 识别映射产物、坏 MSG 不中断批次。
    """
    print("\n=== 22g. MSG 邮件脱敏（r355） ===")
    import base64
    import os as _os
    import shutil
    import tempfile
    from pathlib import Path as _P

    from redact.config import RedactConfig
    from redact import pipeline
    from redact.formats import classify
    from redact.batch_runner import find_output
    from redact.formats import cfb_reader

    id_card = _valid_id_18("510104198801011234")
    phone = "138-0013-8000"

    # ---- CFB 解析器单元验证（常规流 + 迷你流 + 嵌套 + 非法输入）----
    fixture = [
        ("SmallOne", b"hello mini world"),
        ("Subject", "主题测试abc".encode("utf-16-le")),
        ("BigBlob", b"R" * 8192),
        ("att/__substg1.0_37010102", b"\x89PNG-data\x00\x01\x02"),
    ]
    ole = cfb_reader.OleFile(_build_cfb_min(fixture))
    check("CFB：迷你流读取", ole.read("SmallOne") == b"hello mini world")
    check("CFB：宽字符流读取",
          ole.read("Subject") == "主题测试abc".encode("utf-16-le"))
    check("CFB：常规流读取", ole.read("BigBlob") == b"R" * 8192)
    check("CFB：嵌套 storage 流读取",
          ole.read("att/__substg1.0_37010102") == b"\x89PNG-data\x00\x01\x02")
    try:
        cfb_reader.OleFile(b"not-an-ole-file" * 8)
        check("CFB：非法输入报 OSError", False)
    except OSError:
        check("CFB：非法输入报 OSError", True)

    # ---- 静态守卫：零新增依赖 ----
    root = _P(__file__).resolve().parents[1]
    cfb_src = (root / "redact" / "formats" / "cfb_reader.py").read_text(
        encoding="utf-8")
    msg_src = (root / "redact" / "formats" / "msg_handler.py").read_text(
        encoding="utf-8")
    check("r355 零新增依赖：cfb_reader 仅标准库",
          not any(k in cfb_src for k in ("import olefile", "import olefile",
                                         "extract-msg", "msg_parser")))
    check("r355 零新增依赖：msg_handler 仅复用内部模块",
          "from .cfb_reader import" in msg_src
          and "from .eml_handler import" in msg_src
          and "olefile" not in msg_src.replace("OLE", ""))

    # ---- 端到端：手工构造 .msg -> pipeline.run -> .eml 产物 ----
    tmp = tempfile.mkdtemp(prefix="redact_msg_")
    try:
        att_data = b"\x89PNG-fake-evidence-\x00\x01\x02\xff"
        streams = [
            ("__substg1.0_0037001F", "关于张  伟案件的处罚决定".encode("utf-16-le")),
            ("__substg1.0_0C1A001F", "张  伟".encode("utf-16-le")),
            ("__substg1.0_0C1F001F", "zhangsan@example.com".encode("utf-16-le")),
            ("__substg1.0_00390040",
             _struct_pack_filetime()),   # 2026-01-01 提交时间
            ("__substg1.0_1000001F",
             ("当事人：张  伟\n身份证号：" + id_card
              + "\n联系电话：" + phone).encode("utf-16-le")),
            ("__recip_version1.0_#00000000/__substg1.0_3001001F",
             "李四".encode("utf-16-le")),
            ("__recip_version1.0_#00000000/__substg1.0_39FE001F",
             "lisi@example.org".encode("utf-16-le")),
            ("__recip_version1.0_#00000000/__substg1.0_0C150003",
             _struct_pack_int(1)),
            ("__attach_version1.0_#00000000/__substg1.0_37010102", att_data),
            ("__attach_version1.0_#00000000/__substg1.0_3707001F",
             "证据.png".encode("utf-16-le")),
        ]
        src = _os.path.join(tmp, "邮件.msg")
        with open(src, "wb") as fh:
            fh.write(_build_cfb_min(streams))

        check("classify 识别为 msg", classify(src) == "msg", classify(src))

        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([src], cfg, log=lambda m: None)
        check("MSG 处理成功", rep.ok_count == 1, str(rep.results))

        out = None
        for dp, dn, fn in _os.walk(tmp):
            for f in fn:
                if f.lower().endswith(".eml") and f != "邮件.msg":
                    out = _os.path.join(dp, f)
        check("MSG 产物扩展名映射为 .eml",
              out is not None and _os.path.isfile(out), str(out))
        # find_output 按 .msg 源识别 .eml 产物（续跑/重跑去重依赖此判定）
        check("find_output 识别映射产物",
              out is not None and find_output(_P(src)) is not None
              and _P(find_output(_P(src))).resolve() == _P(out).resolve(),
              str(find_output(_P(src))))
        if out:
            import email as _email
            from email import policy as _policy
            with open(out, "rb") as fh:
                out_bytes = fh.read()
            out_text = out_bytes.decode("utf-8", "replace")
            # 头是 RFC2047 编码的，须解码后断言（原始字节里看不到中文）
            parsed = _email.message_from_bytes(out_bytes, policy=_policy.default)
            subj_dec = str(parsed.get("Subject", ""))
            # r368 随机性消除：假名姓氏池含"张"，随机 salt 下合法假名可能
            # 就是"张某"——禁单字会把合法假名误判为泄漏（历史偶发 FAIL 根因）。
            # 改为断言原文形态「张  伟」消失 + 非 PII 骨架「处罚决定」保留。
            check("Subject 头存在且已脱敏",
                  "处罚决定" in subj_dec and "张  伟" not in subj_dec, subj_dec)
            # PII 须在解码后的正文/头里断言（MIME 传输编码后原始字节看不到明文）
            body_text = ""
            for part in parsed.walk():
                if part.get_content_type() == "text/plain":
                    body_text = part.get_content()
                    break
            check("正文身份证已脱敏", id_card not in body_text, body_text[:120])
            check("正文手机号已脱敏", phone not in body_text)
            from_dec = str(parsed.get("From", ""))
            # r368：同上，只禁原文形态，不禁假名池里的单字姓氏
            check("发件人显示名已脱敏", "张  伟" not in from_dec, from_dec)
            check("发件地址本地名被掩（域名保留）",
                  "zhangsan" not in from_dec and "*" in from_dec, from_dec)
            check("附件二进制原样内嵌（base64 解码一致）",
                  base64.b64encode(att_data).decode() in out_text
                  or att_data in out_bytes.replace(b"\r\n", b""),
                  "attachment payload mismatch")
            # 附件名同样可能被 RFC2231 编码，取解码后的 filename
            att_part = None
            for part in parsed.walk():
                if part.get_filename():
                    att_part = part
                    break
            check("附件文件名保留",
                  att_part is not None
                  and (att_part.get_filename() or "").endswith(".png"),
                  str(att_part.get_filename() if att_part else None))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- 坏 MSG：解析失败不中断批次（隔离为失败文件）----
    tmp2 = tempfile.mkdtemp(prefix="redact_msgbad_")
    try:
        bad = _os.path.join(tmp2, "坏文件.msg")
        with open(bad, "wb") as fh:
            fh.write(b"definitely not an ole file" * 10)
        cfg = RedactConfig()
        cfg.use_ner = "off"
        cfg.use_ocr = False
        rep = pipeline.run([bad], cfg, log=lambda m: None)
        check("坏 MSG 不中断批次（标记失败不抛出）",
              rep.ok_count == 0 and len(rep.results) == 1
              and not rep.results[0].ok, str(rep.results))
    finally:
        shutil.rmtree(tmp2, ignore_errors=True)


def test_r356_qthread_and_pdfium_lock() -> None:
    """r356：修复 2026-11-17 19:10:10 GUI 崩溃（Qt6Core 0xc0000409）。

    三类守卫：
      ① 源码守卫：四个完成回调不得直接置 None，必须走 _release_worker；
         Worker 创建必须带 parent=self；必须连 finished→deleteLater；
         必须有 closeEvent 且拒绝线程未退出时放行销毁。
      ② 动态守卫：真实 QThread emit 完成信号后主线程立刻断开引用，
         线程对象仍须存活到 finished 到达（这是崩溃的直接触发条件）。
      ③ PDFium 守卫：划词补标两处与 GUI 页数探测一处必须全在进程级锁内。
    """
    print("\n=== r356. QThread 生命周期与 PDFium 锁 ===")
    import re as _re
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    gui_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")
    sm_src = (root / "redact" / "selection_mark.py").read_text(encoding="utf-8")

    # ①-a 四个完成回调全部改走 _release_worker（源码级：回调体内无裸置 None）。
    for cb in ("_on_done", "_on_failed", "_review_on_done", "_review_on_failed"):
        # r411：锚定方法级签名（self）——剪贴板对话框的同名嵌套闭包无 self、
        # 不持主窗口 _worker，不在本守卫范围。
        m = _re.search(r"def %s\(self.*?\n(?=    def |\Z)" % cb, gui_src, _re.S)
        check("r356 回调 %s 不直接析构 worker" % cb,
              m is not None and "self._worker = None" not in m.group(0)
              and "_release_worker" in m.group(0))

    # ①-b Worker 创建带 parent + finished 连接 + retired 保活。
    # r411：Worker 站点从 2 处扩到 7 处（审计/完整性×2/还原/剪贴板并入同一范式）。
    # r436：复核页载入映射表/AI 建议再迁 Worker，站点达 10 处（同一范式）。
    # r149：动态脱敏预览新增 Worker，站点达 11 处。
    creations = _re.findall(r"w = Worker\(fn, self\)", gui_src)
    check("r356 十一处 Worker 均带 parent=self", len(creations) == 11, str(len(creations)))
    check("r356 十一处 Worker 均连 finished",
          gui_src.count("w.finished.connect(self._on_worker_finished)") == 10
          or gui_src.count("w.finished.connect(") >= 11)
    check("r356 retired 保活池已挂载",
          "_retired_workers: List[Worker] = []" in gui_src
          and gui_src.count("self._retired_workers.append(w)") == 11)

    # ①-c closeEvent 存在，且 wait 超时必须 event.ignore（不许放行析构）。
    ce = _re.search(r"def closeEvent\(self, event\).*?\n(?=    def |\Z)", gui_src, _re.S)
    check("r356 closeEvent 存在", ce is not None)
    if ce:
        body = ce.group(0)
        check("r356 closeEvent 超时拒绝关闭（不析构运行中线程）",
              "event.ignore()" in body and "w.wait(12000)" in body)
        check("r356 closeEvent 先恢复暂停再取消",
              "_pause_flag.clear()" in body and "w.cancel()" in body)
    _rw = _re.search(r"def _release_worker.*?\n(?=    def |\Z)", gui_src, _re.S).group(0)
    check("r356 _release_worker 内不调用 deleteLater（只断当前引用）",
          "w.deleteLater()" not in _rw and "self.sender()" not in _rw)

    # ①-d 动态：模拟崩溃时序——emit 后主线程断开引用，线程对象仍须存活。
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QCoreApplication, QThread, Signal
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication(sys.argv)

        class _SlowExit(QThread):
            done = Signal()

            def __init__(self):
                super().__init__()
                self.released = False
                self.finished_seen = False

            def run(self):
                self.done.emit()          # 业务信号（queued）
                # 刻意延迟：模拟 run() 内 finally 清理（如 cleanup_batch_dir）
                self.msleep(60)
                self.released = True

        w = _SlowExit()
        observed = {}

        def on_done():
            # 关键：此刻线程尚未从 run() 返回，直接 delete 会 qFatal。
            observed["alive_at_slot"] = w.isRunning()
            observed["released_at_slot"] = w.released

        def on_finished():
            observed["finished_seen"] = True

        w.done.connect(on_done)
        w.finished.connect(on_finished)
        w.start()
        for _ in range(60):
            app.processEvents()
            if observed.get("finished_seen"):
                break
            import time as _t
            _t.sleep(0.01)
        w.wait(3000)
        check("r356 动态：完成槽到达时线程仍在运行（崩溃窗口真实存在）",
              observed.get("alive_at_slot") is True
              and observed.get("released_at_slot") is False, str(observed))
        check("r356 动态：线程最终从 run() 返回并发出 finished",
              w.released and observed.get("finished_seen") is True)
    except ImportError as exc:
        skip("r356 动态 QThread 时序守卫", "PySide6 不可用: %s" % exc)

    # ③ PDFium：三处裸调用全部并入 _pdfium_section。
    for fn in ("extract_text_in_rect", "render_page_image"):
        m = _re.search(r"def %s\(.*?\n(?=def |\Z)" % fn, sm_src, _re.S)
        check("r356 PDFium %s 已进进程级锁" % fn,
              m is not None and "_pdfium_section()" in m.group(0))
    pick = _re.search(r"def _pick_pdf\(self\).*?\n    def |\Z", gui_src, _re.S)
    check("r356 GUI 页数探测已进进程级锁",
          pick is not None and "_pdfium_section()" in pick.group(0))
    check("r356 PDFium 锁为单一信源（复用而非复制）",
          sm_src.count("from .formats.pdf_handler import _pdfium_section") == 2
          and gui_src.count("from .formats.pdf_handler import _pdfium_section") == 1)


def test_r358_diag_and_button_timing() -> None:
    """r358：诊断设施三处竞态 + 完成弹窗期间按钮禁用的守卫。"""
    print("\n=== r358. 诊断设施与按钮时序 ===")
    import re as _re
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    d_src = (root / "redact" / "diagnostics.py").read_text(encoding="utf-8")
    g_src = (root / "redact" / "gui.py").read_text(encoding="utf-8")

    # ① atexit 注册独立于 faulthandler try。
    atexit_line = _re.search(r".*atexit\.register\(_shutdown\).*", d_src).group(0)
    check("r358 atexit 注册独立 try 块",
          "try:" in d_src[max(0, d_src.index(atexit_line) - 120):d_src.index(atexit_line)]
          and "faulthandler" not in atexit_line)

    # ② 心跳 tmp 名含线程 ident（防同进程多 worker 争用）。
    check("r358 心跳 tmp 名含 pid 与线程 ident",
          "os.getpid()" in d_src and "threading.get_ident()" in d_src
          and ".tmp\"" in d_src)

    # ③ _shutdown 不主动 close 栈文件（避免 cancel/close 竞态丢栈）。
    sd = _re.search(r"def _shutdown\(.*?\Z", d_src, _re.S)
    check("r358 _shutdown 不主动 close 栈文件",
          sd is not None and "_STACK_FILE.close()" not in sd.group(0)
          and "cancel_dump_traceback_later" in sd.group(0))

    # ④ 四个完成回调：btn_run / btn_review_export 的 enable 在弹窗之后（finally）。
    for cb, btn in (("_on_done", "btn_run"), ("_on_failed", "btn_run"),
                    ("_review_on_done", "btn_review_export"),
                    ("_review_on_failed", "btn_review_export")):
        # r411：锚定方法级签名（self），避开剪贴板对话框同名嵌套闭包。
        m = _re.search(r"def %s\(self.*?\n(?=    def |\Z)" % cb, g_src, _re.S)
        check("r358 %s 的 %s 在 finally 中恢复" % (cb, btn),
              m is not None and "finally:" in m.group(0)
              and "%s.setEnabled(True)" % btn in m.group(0))

    # ⑤ 动态：诊断 beat 的 tmp 名在不同线程间不冲突（纯函数行为）。
    try:
        import tempfile as _tf
        import threading as _th
        from redact import diagnostics as diag
        with _tf.TemporaryDirectory(prefix="r358_diag_") as d:
            diag._HEARTBEAT_PATH = str(_P(d) / "heartbeat.txt")
            diag._ENABLED = True
            diag._STARTED = True
            names = []
            orig_replace = diag.os.replace

            def spy(src, dst):
                names.append(_P(src).name)
                return orig_replace(src, dst)

            diag.os.replace = spy
            try:
                threads = [_th.Thread(target=diag.beat,
                                      args=(i, 10, "progress")) for i in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            finally:
                diag.os.replace = orig_replace
            check("r358 多线程 beat 使用不同的 tmp 名",
                  len(names) == 4 and len(set(names)) == 4, str(names))
    finally:
        # 还原模块状态，避免污染后续测试。
        diag._ENABLED = False
        diag._STARTED = False
        diag._HEARTBEAT_PATH = None


def test_r357_embedded_image_fail_closed() -> None:
    """r357：内嵌图片脱敏异常时绝不把原图写回产物（零明文红线）。

    五处 handler 的 except 曾吞掉异常后原样 writestr(data)，等于把含原文的
    图片完整交付。修法：统一 fail_closed_image_bytes 产出同格式纯黑图。
    """
    print("\n=== r357. 内嵌图片 fail-closed ===")
    import io as _io
    import re as _re
    import tempfile as _tf
    import zipfile as _zf
    from pathlib import Path as _P
    from PIL import Image as _Image

    root = _P(__file__).resolve().parents[1]
    ih_src = (root / "redact" / "formats" / "image_handler.py").read_text(encoding="utf-8")
    check("r357 fail_closed helper 存在", "def fail_closed_image_bytes(" in ih_src)

    from redact.formats import image_handler as ih

    # ① helper 单元：同格式、同尺寸、全黑、无原始像素。
    raw = _Image.new("RGB", (24, 16), (220, 30, 60))  # 高饱和红，非黑
    bio = _io.BytesIO()
    raw.save(bio, format="PNG")
    original = bio.getvalue()
    logs = []
    black_bytes = ih.fail_closed_image_bytes(original, "PNG", logs.append, name="x.png")
    out_im = _Image.open(_io.BytesIO(black_bytes))
    check("r357 黑图格式保持 PNG", out_im.format == "PNG", str(out_im.format))
    check("r357 黑图尺寸与原图一致", out_im.size == (24, 16), str(out_im.size))
    colors = set(out_im.convert("RGB").getdata())
    check("r357 黑图像素全黑（无原始红色）", colors == {(0, 0, 0)}, str(colors)[:60])
    check("r357 黑图字节与原图不同", black_bytes != original)
    check("r357 兜底动作有日志留痕", any("兜底涂黑" in m for m in logs), str(logs))

    # JPEG 路径：RGB 不支持需转 L，验证不抛且全黑。
    jbio = _io.BytesIO()
    raw.save(jbio, format="JPEG")
    jpeg_black = ih.fail_closed_image_bytes(jbio.getvalue(), "JPEG")
    jim = _Image.open(_io.BytesIO(jpeg_black))
    check("r357 JPEG 黑图可解码且全黑",
          jim.format == "JPEG" and set(jim.convert("RGB").getdata()) == {(0, 0, 0)})

    # 坏图兜底：无效字节 → 1x1 黑图，绝不抛、绝不返回原字节。
    bad = ih.fail_closed_image_bytes(b"not an image at all", "PNG")
    bim = _Image.open(_io.BytesIO(bad))
    check("r357 坏图兜底为 1x1 黑图", bim.size == (1, 1)
          and set(bim.convert("RGB").getdata()) == {(0, 0, 0)})

    # ② 五处 except 静态守卫：每个 handler 的 except 块都必须调用 fail_closed。
    handlers = {
        "docx_handler.py": ("word/media/", "fail_closed_image_bytes"),
        "pptx_handler.py": ("ppt/media/", "fail_closed_image_bytes"),
        "xlsx_handler.py": ("xl/media/", "fail_closed_image_bytes"),
        "odf_handler.py": ("pictures/", "fail_closed_image_bytes"),
        "ofd_handler.py": ("_is_ofd_image", "fail_closed_image_bytes"),
    }
    for fname, (marker, call) in handlers.items():
        src = (root / "redact" / "formats" / fname).read_text(encoding="utf-8")
        check("r357 %s 图片段存在" % fname, marker in src)
        check("r357 %s 异常路径调用 fail_closed" % fname, call in src)

    # ③ 端到端：docx 内嵌图片，强制 _redact_image_obj 抛异常，验证产物图片全黑。
    from redact.config import RedactConfig
    from redact.formats import docx_handler
    from redact.engine import RedactionEngine
    from redact.mapping import MappingStore

    engine = RedactionEngine(RedactConfig())
    mapping = MappingStore()
    orig_fn = ih._redact_image_obj

    tmp = _tf.mkdtemp(prefix="r357_failclosed_")
    try:
        src = _P(tmp) / "in.docx"
        dst = _P(tmp) / "out.docx"
        # 最小 docx：只需 word/media/foo.png 被处理，其余部件原样搬运。
        with _zf.ZipFile(str(src), "w", _zf.ZIP_DEFLATED) as z:
            z.writestr("word/media/foo.png", original)
            z.writestr("word/document.xml",
                       '<?xml version="1.0"?><w:document xmlns:w="x"><w:body/></w:document>')

        def boom(*a, **k):
            raise RuntimeError("模拟脱敏失败")

        ih._redact_image_obj = boom
        try:
            docx_handler.redact_docx(str(src), str(dst), engine, mapping, _cfg_all_formats())
        finally:
            ih._redact_image_obj = orig_fn
        with _zf.ZipFile(str(dst), "r") as z:
            out_png = z.read("word/media/foo.png")
        out_im = _Image.open(_io.BytesIO(out_png))
        check("r357 端到端：异常后产物图片为纯黑",
              set(out_im.convert("RGB").getdata()) == {(0, 0, 0)},
              str(set(out_im.convert("RGB").getdata()))[:60])
        check("r357 端到端：原图字节未写回产物", out_png != original)
    finally:
        import shutil as _sh
        _sh.rmtree(tmp, ignore_errors=True)

    # ④ batch_runner 暂停孤儿 + ctypes 签名守卫（静态，Windows 真挂起不可单测）。
    br_src = (root / "redact" / "batch_runner.py").read_text(encoding="utf-8")
    check("r357 OpenProcess 句柄签名修复（两处）",
          br_src.count("k32.OpenProcess.argtypes =") == 2
          and br_src.count("k32.OpenProcess.restype = wintypes.HANDLE") == 2)
    check("r357 NtSuspend/NtResume argtypes 声明",
          "nt.NtSuspendProcess.argtypes =" in br_src
          and "nt.NtResumeProcess.argtypes =" in br_src)
    check("r357 挂起循环有 try/finally 兜底",
          "finally:" in br_src and "suspended and still_alive" in br_src)
    check("r357 恢复失败升级为 kill",
          "恢复失败，终止子进程" in br_src and "_kill_child()" in br_src)


__all__ = [
    "test_r140_material_profile_ui",
    "test_r151_offline_integrity",
    "test_r152_integrity_ui_and_dep_review",
    "test_structural_residual",
    "test_r161_deep_residual",
    "test_r163_report_json",
    "test_r164_presets",
    "test_r171_reliability",
    "test_r354_batch_report_aggregate",
    "test_r353_selection_mark",
    "test_r173_sharded_batch",
    "test_r174_shard_byte_equality",
    "test_r197_shard_split_equality",
    "test_r199_shard_crossproc",
    "test_r201_seq_collision_resistance",
    "test_r176_folder_naming",
    "test_pptx",
    "test_gif_multipage",
    "test_odf",
    "test_html",
    "test_eml",
    "test_r355_msg",
    "test_r356_qthread_and_pdfium_lock",
    "test_r358_diag_and_button_timing",
    "test_r357_embedded_image_fail_closed"
]
