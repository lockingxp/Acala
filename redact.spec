# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（目录模式 / onedir）。

产出 dist\\执法案卷脱敏工具\\ 文件夹，里面有：
    执法案卷脱敏工具.exe      薄启动器
    app\\redact\\*.py          业务源码（补丁更新时直接覆盖这里）
    models\\cluener_onnx\\     ONNX NER 模型（397MB）
    _internal\\                第三方依赖（含 thulac 模型约 510MB）

与「单文件 exe」的区别：这里不把所有东西压进一个巨大 exe，而是
按正常目录结构摆放，启动快、文件可单独查看、便于排查问题。

设计要点（支持「补丁更新」）：
  业务源码以**源码形式**放在 app/ 目录，运行时由 main.py 的
  _AppPackageFinder 优先加载 app/redact，从而补丁只需覆盖 app/，
  无需重新打包几百 MB 的依赖与模型。
"""

from PyInstaller.utils.hooks import collect_submodules, collect_data_files

# r90：动态扫描的 hiddenimports 走**缓存**。
# 此前本 spec 每次构建都重新执行 collect_submodules（PIL / rapidocr /
# pyclipper+shapely+cv2 / lxml 共 268 个模块），实测单次扫描 28.4s，
# 且因内容顺序不稳定导致 PyInstaller 判定「excludes changed」→ 全量重建
# （增量构建 146.6s vs 冷构建 148.4s，加速比仅 1.01x，等于没增量）。
# 现改为读取 _pyi_hidden_cache.json（依赖版本变化时自动失效重扫），
# 扫描耗时 28.4s → 0.5s，且 hiddenimports 内容恒定 → 可正确增量。
import os as _os
import sys as _sys
# spec 由 PyInstaller 以 exec() 执行，__file__ 未定义；
# SPECPATH 是 PyInstaller 6.x 注入的 spec 绝对路径，取不到则退回 cwd。
_spec_dir = _os.path.dirname(_os.path.abspath(
    globals().get("SPECPATH") or _os.getcwd()))
_sys.path.insert(0, _spec_dir)
from _pyi_hidden_cache import get_modules as _get_hidden_modules

hiddenimports = list(_get_hidden_modules())

# openpyxl / pypdf 子模块众多，全量 collect_submodules 扫描耗时很长，
# 这里只列出脱敏功能真正会触达的模块。
hiddenimports += [
    "openpyxl", "openpyxl.workbook", "openpyxl.worksheet",
    "openpyxl.styles", "openpyxl.styles.stylesheet",
    "openpyxl.styles.fonts", "openpyxl.styles.fills",
    "openpyxl.styles.borders", "openpyxl.styles.alignment",
    "openpyxl.styles.protection", "openpyxl.styles.differential",
    "openpyxl.cell._writer", "openpyxl.utils.datetime",
    "openpyxl.utils.exceptions", "openpyxl.utils.formulas",
    "openpyxl.reader.excel", "openpyxl.reader.strings",
    "openpyxl.packaging.core", "openpyxl.packaging.manifest",
    "openpyxl.packaging.relationship",
    "pypdf", "pypdf.generic", "pypdf.generic._data_structures",
    "pypdf.generic._base", "pypdf.generic._utils",
    "pypdf._reader", "pypdf._writer", "pypdf._doc_common",
    "pypdf._text_extraction", "pypdf._crypt_providers",
    "pypdf._codecs", "pypdf.errors", "pypdf.filters",
    "pypdf.constants", "pypdf.xmp", "pypdf.annotations",
    "pypdfium2", "pypdfium2._helpers", "pypdfium2.raw",
]

# 可选 AI 组件：装了就一起打包，没装就跳过（缺失时运行时自动降级）
#
# 注意：这里**不能**用 collect_submodules("onnxruntime")——
# onnxruntime 1.20 的包结构里带 transformers / tools 等大子包，
# 递归扫描一次要好几分钟（实测构建从 7 分钟拖到 30+ 分钟）。
# 改为精确列出运行时真正需要的模块。
# rapidocr_onnxruntime 的子模块已在缓存里（含）
hiddenimports += [
    "onnxruntime",
    "onnxruntime.capi",
    "onnxruntime.capi._pybind_state",
    "onnxruntime.capi.onnxruntime_inference_collection",
    "onnxruntime.capi.onnxruntime_pybind11_state",
    "onnxruntime.capi._pybind_state",
    "onnxruntime.capi._customop",
    "onnxruntime.capi.onnxruntime_pybind11_mlvalue",
    "onnxruntime.capi.onnxruntime_pybind11_state",
    "onnxruntime.exceptions",
    "onnxruntime.capi.onnxruntime_providers_shared",
]

# rapidocr 在 ch_ppocr_v3_det 内部才懒加载这些 C 扩展，
# PyInstaller 静态分析会漏掉 → 打包后运行时导入失败 →
# 报 "module 'ch_ppocr_v3_det' has no attribute 'TextDetector'"。
# 必须显式收集。
# pyclipper / shapely / cv2 的子模块已在缓存里（含）

# numpy：只列出常用子模块（collect_submodules 扫描 numpy 也偏慢）
hiddenimports += [
    "numpy", "numpy.core", "numpy.lib", "numpy.linalg",
    "numpy.fft", "numpy.random", "numpy.ctypeslib",
    "numpy._core._multiarray_umath",
]

# thulac：模型 NER 后端。包结构不大，但 collect_submodules 会真的导入
# 模块（连带加载 510MB 模型），这里直接列出确切模块名。
hiddenimports += [
    "thulac",
    "thulac.base",
    "thulac.base.AlphaBeta",
    "thulac.base.Dat",
    "thulac.base.Node",
    "thulac.base.WordWithTag",
    "thulac.base.compatibility",
    "thulac.character",
    "thulac.character.CBModel",
    "thulac.character.CBNGramFeature",
    "thulac.character.CBTaggingDecoder",
    "thulac.manage",
    "thulac.manage.Filter",
    "thulac.manage.Postprocesser",
    "thulac.manage.Preprocesser",
    "thulac.manage.Punctuation",
    "thulac.manage.SoExtention",
    "thulac.manage.TimeWord",
    "thulac.manage.verbword",
    "thulac.models",
]

datas = []
for _m in ("rapidocr_onnxruntime",):
    try:
        datas += collect_data_files(_m)
    except Exception:
        pass

# 把 rapidocr 自带的 .onnx 模型文件也确保打进包（缺失会让 OCR 启动失败）
import os as _os
try:
    import rapidocr_onnxruntime as _ro
    _ro_dir = _os.path.dirname(_ro.__file__)
    for _root, _dirs, _files in _os.walk(_ro_dir):
        for _f in _files:
            if _f.endswith(".onnx"):
                datas.append((_os.path.join(_root, _f),
                              _os.path.relpath(_root, _ro_dir)))
except Exception:
    pass

# thulac 的模型数据（.bin/.dat/.txt 共约 510MB）同样**不**走 datas，
# 改由 _copy_payload.py 在构建后直接复制到 _internal/thulac/models/
# （thulac 用 os.path.dirname(__file__)+"/models/" 定位，必须放这个位置）。

# 业务源码（app/redact）——补丁更新的载体。
# 以源码形式随包分发，运行时优先于 exe 内嵌的 pyc。
_APP_SRC = _os.path.join(os.getcwd(), "redact")
if _os.path.isdir(_APP_SRC):
    for _root, _dirs, _files in _os.walk(_APP_SRC):
        if "__pycache__" in _root:
            continue
        _rel = _os.path.join("app", "redact",
                             _os.path.relpath(_root, _APP_SRC))
        for _f in _files:
            # r95：YuNet ONNX 与许可证/来源说明也是随包业务资产，
            # 不打进 datas 的话 exe 版会「代码在、模型不在」。
            if _f.endswith(".py") or _f.endswith((".onnx", ".txt")):
                datas.append((_os.path.join(_root, _f), _rel))

# ---------------------------------------------------------------- 大文件策略
# ONNX NER 模型（397MB）与 thulac 模型（510MB）**不**作为 datas 交给
# PyInstaller：那样会让 PyInstaller 对每个文件做二进制依赖探测，
# 实测单次构建要 30 分钟以上（CPU 持续满载却无产出）。
#
# 改为：构建完成后由 _copy_payload.py 直接复制到产物目录：
#   models/cluener_onnx/          ONNX 模型（exe 同级，ner.py 优先在此查找）
#   _internal/thulac/models/      thulac 模型（thulac 用 __file__ 相对定位）
# 这样构建回到 5-8 分钟，且大文件路径完全可控。

# 随包分发缺失的 VC++ 运行库（onnxruntime 原生扩展需要 msvcp140_atomic_wait.dll 等）。
# 这些 DLL 在部分干净 Windows 上缺失，会导致 onnxruntime 加载失败、OCR 整体不可用。
# 把 DLL 放到项目根目录的 _vcredist_crt/ 下即可被打包（PyInstaller 从项目根运行）。
_CRT_DIR = _os.path.join(os.getcwd(), "_vcredist_crt")
binaries = []
if _os.path.isdir(_CRT_DIR):
    for _f in _os.listdir(_CRT_DIR):
        if _f.lower().endswith(".dll"):
            binaries.append((_os.path.join(_CRT_DIR, _f), "."))


a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 排除构建期/无关的大包，显著缩短依赖分析时间。
    # torch/transformers 只在打包机上用于把 BERT 权重转成 ONNX，
    # 运行期完全不需要（自带 _WordPiece 分词器，不依赖 transformers）。
    excludes=[
        "tkinter", "matplotlib", "scipy", "pytest", "jupyter",
        "torch", "torchvision", "torchaudio", "transformers",
        "tensorflow", "keras", "jax", "flax",
        "IPython", "notebook", "nbconvert", "nbformat",
        "plotly", "bokeh", "altair", "streamlit",
        "dask", "polars", "ray", "optuna",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

# 注意：目录模式下 EXE 不再内联全部二进制，只打包脚本本身；
# 真正的依赖由下面的 COLLECT 收集到同名文件夹里。
#
# r85：双 EXE 设计。
#   主 exe  console=False —— 双击启动 GUI 不带命令行黑窗；
#   CLI exe console=True  —— 保留控制台，命令行输出（redact/audit/restore
#                            等子命令的日志与进度）直接可见。
# 两者共用同一份 scripts（main.py 无参数=GUI、带参数=CLI），COLLECT 只收集一份依赖。
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="执法案卷脱敏工具",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

cli_exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="执法案卷脱敏工具_CLI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    cli_exe,
    a.binaries,
    a.datas,
    [],
    name="执法案卷脱敏工具",
    strip=False,
    upx=False,
    upx_exclude=[],
)
