"""把目录打包结果 dist/执法案卷脱敏工具/ 组装成可分发 zip。

目录模式（onedir）：dist 下是一个文件夹，里面有 exe 和全部依赖。
本脚本把两个启动器 bat、README 一并塞进该文件夹，再整体打成 zip，
使用者解压后双击「脱敏工具_GUI.bat」即可。
"""
import os
import zipfile
import shutil
import datetime
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
APP_DIR = os.path.join(DIST, "执法案卷脱敏工具")
EXE = os.path.join(APP_DIR, "执法案卷脱敏工具.exe")


def _dist_version_short() -> str:
    """读取当前发布版本短号（与 _patch_meta.json 一致，去掉 -日期 后缀）。

    r145 起目录版命名约定：``执法案卷脱敏工具_<版本号>``（去掉「目录版」+ 日期）。
    """
    import json
    meta = json.load(open(os.path.join(ROOT, "_patch_meta.json"), encoding="utf-8"))
    return str(meta["version"]).split("-")[0]


DATE = datetime.date.today().strftime("%Y%m%d")  # 保留备用（日志/备注）
ZIP_PATH = os.path.join(DIST, f"执法案卷脱敏工具_{_dist_version_short()}.zip")

INTO_APP = [
    ("脱敏工具_GUI.bat", "脱敏工具_GUI.bat"),
    ("脱敏工具_CLI.bat", "脱敏工具_CLI.bat"),
    ("README.md", "README.md"),
]

QUICK = (
    "执法案卷脱敏工具 · 目录版 快速使用\r\n"
    "================================\r\n\r\n"
    "1. 解压本压缩包到任意文件夹（路径不要含中文/空格最佳）。\r\n"
    "2. 进入解压出的「执法案卷脱敏工具」文件夹，双击「脱敏工具_GUI.bat」\r\n"
    "   打开图形界面；或直接双击里面的「执法案卷脱敏工具.exe」。\r\n"
    "3. 在界面里把要脱敏的文件/文件夹拖入，选择脱敏策略，点开始。\r\n"
    "   命令行模式：双击「脱敏工具_CLI.bat」（也可把文件拖到它上面）。\r\n\r\n"
    "说明：\r\n"
    "- 文本型 PDF/Word/Excel/TXT 会真正清洗原文并重绘脱敏文本（底层无原文）。\r\n"
    "- 扫描件/图片会自动 OCR 识别后涂黑。\r\n"
    "- 中文 NER 已内置三种引擎（词典 / thulac / ONNX BERT），\r\n"
    "  全部离线可用，**无需任何下载**；默认「自动」会融合三者。\r\n"
    "- 若 OCR 报错，请安装「Microsoft Visual C++ 2015-2022 可再发行组件(x64)」：\r\n"
    "  https://learn.microsoft.com/zh-CN/cpp/windows/latest-supported-vc-redist\r\n"
    "  （本包已内置运行库，多数机器无需再装。）\r\n"
    "- 还原功能：把「脱敏稿 + 映射表(redact_map.json) + 口令」交给本工具，\r\n"
    "  可还原出原文（仅假名替换模式可还原；遮罩/光栅模式原文已删除不可恢复）。\r\n"
    "\r\n"
    "更新：\r\n"
    "- 业务源码在 app\\redact\\ 目录，更新时只需覆盖该目录（补丁包仅几十 KB）。\r\n"
)


def main():
    if not os.path.isfile(EXE):
        raise SystemExit(f"找不到 exe：{EXE}\n请先运行 build.bat 完成目录打包")

    for src, dst in INTO_APP:
        s = os.path.join(ROOT, src)
        if os.path.isfile(s):
            shutil.copy2(s, os.path.join(APP_DIR, dst))

    # 中文快速上手说明（UTF-8 BOM，老记事本不乱码）
    qpath = os.path.join(APP_DIR, "快速使用.txt")
    with open(qpath, "w", encoding="utf-8-sig") as fh:
        fh.write(QUICK)

    if os.path.isfile(ZIP_PATH):
        os.remove(ZIP_PATH)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, _dirs, files in os.walk(APP_DIR):
            for fn in sorted(files):
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, APP_DIR)
                z.write(full, rel)
    print(f"已生成目录版 zip：{ZIP_PATH}")
    print(f"大小：{os.path.getsize(ZIP_PATH)/1024/1024:.1f} MB")
    print(f"文件夹路径：{APP_DIR}")

    # 同步建立补丁基线：本次发布的源码即为后续补丁的对比基准
    try:
        import subprocess
        subprocess.run([sys.executable, os.path.join(ROOT, "_pack_patch.py"),
                        "--baseline"], check=True)
    except Exception as exc:
        print(f"[警告] 建立补丁基线失败：{exc}")


if __name__ == "__main__":
    main()
