"""生成「更新补丁包」——只含变更文件，用户覆盖到已有安装目录即可。

背景
----
全量包约 1GB（内含 thulac 模型 510MB + ONNX NER 模型 397MB + 依赖），
每次改动都重打 1GB 不现实。因此：

  * 全量包：app\\redact\\ 下放**业务源码**，补丁只覆盖这个目录；
  * 补丁包：只含相对基线发生变化（或新增/删除）的 .py 文件 + 一键应用脚本。

用法
----
    # 1) 首次：为当前源码建立基线（发布全量包时同步执行）
    python _pack_patch.py --baseline

    # 2) 之后：改完代码生成补丁（自动对比基线）
    python _pack_patch.py

    # 3) 发布了新的全量包后，重建基线
    python _pack_patch.py --baseline

补丁包结构
----------
    不动脱敏_补丁_v1.0.<修订号>-YYYYMMDD.zip
        应用补丁.bat              ← 双击即用（自动找同级安装目录并覆盖）
        更新说明.txt
        app\\redact\\*.py          ← 变更的源码文件
        _patch_meta.json          ← 版本号、变更清单
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re as _re
import shutil
import subprocess
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(ROOT, "redact")
BASELINE_DIR = os.path.join(ROOT, "_patch_baseline")
BASELINE_META = os.path.join(BASELINE_DIR, "_baseline.json")
DIST = os.path.join(ROOT, "dist")
DATE = datetime.date.today().strftime("%Y%m%d")

# 用户 1104→1110 命名规则：补丁文件名前缀历经「不动脱敏_」→「不动脱敏_」→「不动脱敏_」。
# 只改补丁包名，主程序 exe / 源码包 / 目录版包名保持原产品名不变。
PATCH_STEM = "不动脱敏_补丁_v"


# ---------------------------------------------------------------- 工具


def _hash_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# 双机协同（防分叉/抢占/篡夺）：把补丁归属信息内嵌进 _patch_meta.json，使「谁拥有
# 哪个版本、内容是否一致」可审计。云端标题机器限定在 _upload_drive.py 落地。
KNOWN_HOSTS = {"ZJL-PC-5b2e4801": "MACHINE_A", "REDACTED_HOSTNAME": "MACHINE_B"}


def _machine_tag(override: str = "") -> str:
    if override:
        return _re.sub(r"[^A-Z0-9]", "", override.upper())[:12]
    import socket
    h = socket.gethostname()
    if h in KNOWN_HOSTS:
        return KNOWN_HOSTS[h]
    return _re.sub(r"[^A-Z0-9]", "", h.upper())[:6] or "UNKNOWN"


def _git_short() -> str:
    """当前 git HEAD 短哈希；非 git 仓库或失败返回 ''（不阻断打包）。"""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, cwd=ROOT, timeout=20,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def _src_tree_sha() -> str:
    """redact/ 下全部 .py 与白名单资产的确定性树哈希（排序后拼接 sha256）。

    双机同版本不同源码树 → 树哈希不同 = 分叉特征，供 patch_ledger 账本审计发现。
    """
    files = []
    for root, dirs, names in os.walk(SRC_DIR):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fn in names:
            if fn.endswith(".py"):
                files.append(os.path.relpath(os.path.join(root, fn), SRC_DIR))
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.replace("\\", "/").encode("utf-8"))
        h.update(b"\x00")
        h.update(_hash_file(os.path.join(SRC_DIR, rel)).encode("ascii"))
    return h.hexdigest()


def _whatsnew_round() -> str:
    """WHATSNEW 头里的轮次（如 r235）；解析失败返回 ''。"""
    p = os.path.join(ROOT, "WHATSNEW.md")
    if not os.path.isfile(p):
        return ""
    with open(p, "r", encoding="utf-8") as fh:
        m = _re.search(r"^##\s+v\d[\d.]*-\d{8}（r(\d+)", fh.read(), _re.M)
    return "r" + m.group(1) if m else ""


def _collect_sources() -> dict:
    """扫描 redact/ 下的业务源码与随包资产，返回 {相对路径: sha256}。

    r95：补丁必须自包含、可独立应用。此前只收 .py，YuNet ONNX 这类
    **随包二进制资产**会被漏掉，用户应用补丁后代码在、模型不在，功能直接
    报错。故把 ``redact/assets/`` 下的白名单文件一并纳入差异计算与 zip。
    只允许小体积资产（模型 232KB），>1MB 的一律走全量包/离线 asset 包，
    避免补丁被大文件撑爆。
    """
    out = {}
    for root, dirs, files in os.walk(SRC_DIR):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, SRC_DIR).replace("\\", "/")
            is_asset = rel.startswith("assets/") and os.path.splitext(fn)[1].lower() in (
                ".onnx", ".txt", ".md", ".json",
                ".png", ".ico",   # r338：选中态图标 + 应用图标（均 <32KB）
            )
            if not (fn.endswith(".py") or is_asset):
                continue
            if is_asset and os.path.getsize(full) > 1024 * 1024:
                # r150：大资产（ONNX NER 模型 35.6MB + tokenizer 4.3MB）跳过补丁，
                # 走全量包分发
                print(f"  [SKIP] {rel} ({os.path.getsize(full)//1024}KB) 超过 1MB，跳过补丁")
                continue
            out[rel] = _hash_file(full)
    return out


def _bump_version(date: str) -> str:
    """把 redact/__init__.py 的 __version__ 提升一号。

    云端发布口径：版本形如 ``1.0.<修订号>-<yyyymmdd>``，同日修订号加一，
    跨天只增不减（修订号不重置）。这样主界面版本号随每次补丁更新而改变。

    Args:
        date: 打包日期 ``YYYYMMDD``。

    Returns:
        新的版本号字符串。
    """
    init_path = os.path.join(SRC_DIR, "__init__.py")
    content = ""
    if os.path.isfile(init_path):
        with open(init_path, "r", encoding="utf-8") as fh:
            content = fh.read()
    m = _re.search(r'__version__\s*=\s*["\']1\.0\.(\d+)-\d{8}["\']', content)
    revision = int(m.group(1)) + 1 if m else 1
    new_ver = f"1.0.{revision}-{date}"
    if content:
        content, n = _re.subn(
            r'__version__\s*=\s*["\'][^"\']*["\']',
            f'__version__ = "{new_ver}"',
            content,
        )
        if n:
            with open(init_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
    return new_ver


def _write_baseline() -> None:
    os.makedirs(BASELINE_DIR, exist_ok=True)
    meta = {
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "files": _collect_sources(),
    }
    with open(BASELINE_META, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    # 另存一份源码副本，便于「回滚到基线」
    snap = os.path.join(BASELINE_DIR, "snapshot")
    if os.path.isdir(snap):
        shutil.rmtree(snap, ignore_errors=True)
    shutil.copytree(
        SRC_DIR, snap,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    print(f"已建立补丁基线：{BASELINE_META}")
    print(f"  基线文件数：{len(meta['files'])}")


def _load_baseline() -> dict:
    if not os.path.isfile(BASELINE_META):
        raise SystemExit(
            "尚未建立补丁基线。请先执行：\n"
            "    python _pack_patch.py --baseline"
        )
    with open(BASELINE_META, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- 应用脚本

APPLY_BAT = """@echo off
chcp 65001 >nul
setlocal
REM ============================================================
REM  不动脱敏 —— 补丁应用脚本
REM  用法：把本补丁包解压到安装目录（含 不动脱敏.exe 的目录），
REM        然后双击本文件。或直接把本补丁包拖到该目录下再运行本文件。
REM ============================================================

set "PATCH_DIR=%~dp0"

REM 自动定位安装目录（exe 所在目录）
set "TARGET="
if exist "%PATCH_DIR%不动脱敏.exe" (
    set "TARGET=%PATCH_DIR%"
) else (
    REM 往上找两级
    if exist "%PATCH_DIR%..\\不动脱敏.exe" (
        set "TARGET=%PATCH_DIR%..\\"
    ) else (
        if exist "%PATCH_DIR%..\\..\\不动脱敏.exe" (
            set "TARGET=%PATCH_DIR%..\\..\\"
        )
    )
)

if "%TARGET%"=="" (
    echo [错误] 附近找不到「不动脱敏.exe」。
    echo.
    echo 请把补丁包里的 app 文件夹和本文件一起复制到安装目录，
    echo 即：包含「不动脱敏.exe」的那个文件夹，然后再运行本文件。
    echo.
    pause
    exit /b 1
)

echo 安装目录：%TARGET%
echo 正在应用补丁…
if exist "%PATCH_DIR%app" (
    xcopy /E /I /Y /Q "%PATCH_DIR%app" "%TARGET%app" >nul
    if errorlevel 1 (
        echo [错误] 覆盖失败，请确认目录权限。
        pause
        exit /b 1
    )
)

echo.
echo [完成] 补丁已应用，直接运行「不动脱敏.exe」即可。
echo.
pause
"""

README_TXT = """不动脱敏 —— 更新补丁
================================

使用方法
--------
1. 把本补丁包解压，得到一个文件夹。
2. 把里面的 app 文件夹 + 「应用补丁.bat」复制到你的安装目录
   （即包含「不动脱敏.exe」的那个文件夹）。
   —— 也可以直接把整个补丁包解压到安装目录里。
3. 双击「应用补丁.bat」，提示「补丁已应用」即完成。
4. 重新运行「不动脱敏.exe」。

说明
----
* 本补丁只包含业务逻辑的源码变更（app/redact/*.py），
  不含数百 MB 的模型与第三方依赖，因此体积很小、更新很快。
* 如果你的安装目录里没有 app 文件夹，说明装的是旧版本，
  请先下载最新的全量包再应用补丁。
* 建议更新前把旧的 app 文件夹重命名为 app_backup 以便回滚。
"""


def _write_meta(cur_files: dict, changed: list, added: list, removed: list,
                version: str = DATE) -> str:
    tag = _machine_tag()
    payload = {
        "version": version,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "changed": sorted(changed),
        "added": sorted(added),
        "removed": sorted(removed),
        "files": cur_files,
        # 双机协同归属信息（所有权 + 分叉可审计）
        "builder_machine": tag,
        "builder_round": _whatsnew_round(),
        "git_commit": _git_short(),
        "src_sha256": _src_tree_sha(),
        "cloud_title": f"{PATCH_STEM}{version}__{tag}",
    }
    path = os.path.join(ROOT, "_patch_meta.json")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path


# ---------------------------------------------------------------- 主流程

_ABOUT_PATH = os.path.join(SRC_DIR, "about.py")
_DOC_BEGIN, _DOC_END = "# @pack-docs-begin@", "# @pack-docs-end@"


def refresh_about_docs() -> None:
    """把工程根 README.md / WHATSNEW.md 内嵌进 redact/about.py（r107）。

    打包后的 exe / 目录版拿不到工程根目录的文档，GUI「关于」页依赖内嵌
    副本兜底。每次生成补丁前自动刷新，补丁随之携带最新文档（单一信源，
    无需手动同步两份）。文档若含三引号会直接报错——内嵌只用原始三引号
    定界，含三引号会写出语法错误的 about.py。
    """
    if not os.path.isfile(_ABOUT_PATH):
        print("redact/about.py 不存在，跳过文档内嵌。")
        return
    with open(_ABOUT_PATH, "r", encoding="utf-8") as fh:
        src = fh.read()
    # 行首锚定匹配：模块 docstring 里也会提及本标记（反引号包裹、带缩进），
    # find() 会误命中 docstring 而破坏文件。
    m_begin = _re.search(r"^# @pack-docs-begin@$", src, _re.M)
    m_end = _re.search(r"^# @pack-docs-end@$", src, _re.M)
    if not m_begin or not m_end or m_end.start() < m_begin.start():
        raise SystemExit("redact/about.py 中找不到文档标记块（@pack-docs-begin/end）")
    i, j = m_begin.start(), m_end.start()
    blocks = []
    for name, var in (("README.md", "README_DOC"), ("WHATSNEW.md", "WHATSNEW_DOC")):
        path = os.path.join(ROOT, name)
        if not os.path.isfile(path):
            print(f"  跳过：工程根没有 {name}")
            continue
        with open(path, "r", encoding="utf-8") as fh:
            body = fh.read()
        if '"""' in body:
            raise SystemExit(
                f"{name} 含三引号，无法内嵌进 about.py；请先消除（或改用单引号代码块）")
        blocks.append(f"{var} = r\"\"\"\n{body.rstrip()}\"\"\"")
    if not blocks:
        return
    src = src[:i] + _DOC_BEGIN + "\n" + "\n\n".join(blocks) + "\n" + src[j:]
    with open(_ABOUT_PATH, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(src)
    print(f"已内嵌文档至 redact/about.py：{', '.join(b.split(' = ')[0] for b in blocks)}")


def make_patch() -> None:
    # r107：先刷新 about.py 内嵌文档，再 diff——补丁才能携带最新 README/WHATSNEW。
    refresh_about_docs()
    baseline = _load_baseline()
    base_files: dict = baseline["files"]
    cur_files = _collect_sources()

    changed = [f for f, h in cur_files.items()
               if f in base_files and base_files[f] != h]
    added = [f for f in cur_files if f not in base_files]
    removed = [f for f in base_files if f not in cur_files]

    if not (changed or added or removed):
        print("与基线一致，没有需要打包的变更。")
        return

    # 有变更 → 提升版本号，让主界面版本号随补丁更新而改变
    new_version = _bump_version(DATE)
    # 重新收集（__init__.py 已被版本号改动），确保补丁内含最新版本号
    cur_files = _collect_sources()
    changed = [f for f, h in cur_files.items()
               if f in base_files and base_files[f] != h]
    added = [f for f in cur_files if f not in base_files]
    removed = [f for f in base_files if f not in cur_files]

    os.makedirs(DIST, exist_ok=True)
    zip_path = os.path.join(DIST, f"{PATCH_STEM}{new_version}.zip")
    if os.path.isfile(zip_path):
        os.remove(zip_path)

    meta_path = _write_meta(cur_files, changed, added, removed, version=new_version)

    def _root_bytes(name: str, fallback: str) -> bytes:
        """优先取工程根目录的已发布配套文件，缺失才回退到内置模板。

        已发布版本的「应用补丁.bat / 更新说明.txt」可能比脚本内的模板更新，
        直接复用文件可保证补丁与云端发布版逐字节一致。
        """
        path = os.path.join(ROOT, name)
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                return fh.read()
        return fallback.encode("utf-8-sig")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        # 相对 11-01 基线的完整差异（自包含，无需补丁链）；zip 内路径统一用 /，
        # Windows 的 os.path.join 会写入反斜杠，跨机器解压会产生双重目录。
        for rel in sorted(set(changed) | set(added)):
            src = os.path.join(SRC_DIR, rel.replace("/", os.sep))
            z.write(src, "app/redact/" + rel)
        # removed 文件不落 zip：空标记会被人误读为「漏文件」，且手工解压
        # 会以 0 字节覆盖用户已有内容。删除的权威来源是 _patch_meta.json 的
        # removed 列表（_apply_patches.py 按它 unlink），不在 zip 里留痕迹。
        # 应用脚本、说明与完整更新记录
        z.writestr("应用补丁.bat", _root_bytes("应用补丁.bat", APPLY_BAT))
        z.writestr("更新说明.txt", _root_bytes("更新说明.txt", README_TXT))
        with open(os.path.join(ROOT, "WHATSNEW.md"), "rb") as fh:
            z.writestr("WHATSNEW.md", fh.read().replace(b"\r\n", b"\n"))
        z.write(meta_path, "_patch_meta.json")

    # 归档副本与云端 drive 上传源保持同一份字节，避免「本地/云端两个版本」。
    archive = os.path.join(DIST, "archive")
    os.makedirs(archive, exist_ok=True)
    arc_path = os.path.join(archive, os.path.basename(zip_path))
    shutil.copy2(zip_path, arc_path)

    print(f"版本：v{new_version}")
    print(f"补丁包：{zip_path}")
    print(f"归档：{arc_path}")
    print(f"大小：{os.path.getsize(zip_path)/1024:.1f} KB")
    print(f"变更 {len(changed)} 个 / 新增 {len(added)} 个 / 删除 {len(removed)} 个")
    for f in sorted(changed):
        print(f"   ~ {f}")
    for f in sorted(added):
        print(f"   + {f}")
    for f in sorted(removed):
        print(f"   - {f}")

    # 双机协同收尾：打印机器限定上传命令 + 账本记账命令（归属 git/源码树/补丁哈希）。
    tag = _machine_tag()
    patch_sha = _hash_file(zip_path)
    title = f"{PATCH_STEM}{new_version}"
    print()
    print("【双机协同】上传（标题机器限定，防抢占/篡夺）：")
    print(f"  python _upload_drive.py \"{zip_path}\" REDACTED_NODE_ID \"{title}\" --machine-tag {tag}")
    print("【双机协同】记账（防分叉，使「谁拥有此版本」可审计）：")
    print(f"  python ../工程工具链/patch_ledger.py claim {new_version} "
          f"{_git_short()} {_src_tree_sha()} {patch_sha}")


def main() -> None:
    ap = argparse.ArgumentParser(description="生成/维护不动脱敏的更新补丁")
    ap.add_argument("--baseline", action="store_true",
                    help="把当前源码设为补丁基线（发布全量包后执行）")
    ap.add_argument("--refresh-about", action="store_true",
                    help="只把 README/WHATSNEW 内嵌进 redact/about.py，不打包")
    args = ap.parse_args()
    if args.baseline:
        _write_baseline()
    elif args.refresh_about:
        refresh_about_docs()
    else:
        make_patch()


if __name__ == "__main__":
    main()
