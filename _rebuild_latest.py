# -*- coding: utf-8 -*-
"""从「基线全量包 + 补丁包」重建到资料库最新版，并做 sha256 逐字节校验。

背景（来自云端迭代日志 r65 / r78）：
  - 补丁基线固定为 2026-11-01 最初全量发布；每个补丁都是「原始发布 -> 当前」
    的自包含累计完整差异（含全量 _patch_meta.json 哈希）-> 只需最新一个补丁包
    即可重建。本地实测：单独叠加 v1.0.24 一个包即可 21/21 逐字节还原当前工程。
  - --patches 链模式仅作兼容兜底；裁决一律用补丁包内 _patch_meta.json 的逐文件哈希。

用法：
  python _rebuild_latest.py --selftest
      用归档内全部补丁链自检（自动取最新补丁），结果应与当前工程 redact/ 逐字节一致。
  python _rebuild_latest.py --patch <补丁.zip>
      基线 + 单个自包含补丁（v1.0.39 升级只需这一个）。缺省只重建到临时目录并校验，不改动工程。
  python _rebuild_latest.py --patches <zip1> <zip2> ...
      基线 + 顺序补丁链（兼容兜底，单包校验失败时再用）。
  python _rebuild_latest.py --patch <补丁.zip> --apply
      校验通过后把重建结果写入当前工程（redact/ 与根目录文档文件）。

退出码：0 校验通过；1 校验失败或缺文件；2 参数错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
ARCH = os.path.join(ROOT, "dist", "archive")
BASE_PKG = os.path.join(ARCH, "脱敏工程_云端同步包.zip")
SKIP_NAMES = {"_patch_meta.json", "SYNC_MANIFEST.json", "_deleted.json"}

# 1104→1110 补丁前缀历经「不动脱敏_」→「不动脱敏_」→「不动脱敏_」（恢复工具保留全部旧前缀兼容），
# 便于用尚未改名的历史归档副本做自检，不影响正常发布口径。
PATCH_PREFIXES = ("脱敏工具_补丁_v1.0.", "执法案卷脱敏工具_补丁_v1.0.", "不动脱敏_补丁_v1.0.")


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def version_of(init_text: str) -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', init_text)
    return m.group(1) if m else "?"


def norm_rel(name: str) -> str | None:
    """补丁包内路径可能带 app/ 前缀（日志约定：解压到 tmp 根，不能双重嵌套）。"""
    if name.endswith("/"):
        return None
    base = os.path.basename(name)
    if base in SKIP_NAMES:
        return None
    rel = name[4:] if name.startswith("app/") else name
    if rel.startswith("/") or ".." in rel.split("/"):
        return None
    return rel.replace("\\", "/")


def apply_zip(tmp: str, pkg: str) -> tuple[int, dict | None, str | None, list[str]]:
    """把一个包覆盖写入 tmp，返回 (写入文件数, meta, WHATSNEW 文本, 补丁根目录配套文件)。"""
    written = 0
    meta = None
    whatsnew = None
    root_files: list[str] = []
    with zipfile.ZipFile(pkg) as z:
        for name in z.namelist():
            if name.endswith("_patch_meta.json"):
                try:
                    meta = json.loads(z.read(name))
                except (ValueError, KeyError):
                    pass
                continue
            if os.path.basename(name) == "WHATSNEW.md":
                try:
                    whatsnew = z.read(name).decode("utf-8", "replace")
                except KeyError:
                    pass
            rel = norm_rel(name)
            if rel is None:
                continue
            # 补丁自带的根目录配套文件（应用补丁.bat / 更新说明.txt 等），升级时一并落盘
            if "/" not in rel and rel != "WHATSNEW.md" and rel not in SKIP_NAMES:
                root_files.append(rel)
            dst = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(z.read(name))
            written += 1
    return written, meta, whatsnew, root_files


def verify_meta(tmp: str, meta: dict | None) -> tuple[int, int, list[str]]:
    """用 meta.files 校验重建产物。meta 的 key 相对 redact/（见 _patch_meta.json）。"""
    if not meta or "files" not in meta:
        return 0, 0, ["补丁包内无 _patch_meta.json / files 字段"]
    ok, bad = 0, []
    for rel, expect in meta["files"].items():
        target = os.path.join(tmp, "redact", *rel.split("/"))
        if not os.path.isfile(target):
            bad.append(f"{rel}: 重建产物缺失")
        elif sha_file(target) != expect:
            bad.append(f"{rel}: sha256 不符（说明该包不是自包含，需要补丁链）")
        else:
            ok += 1
    return ok, len(meta["files"]), bad


def compare_local(tmp: str) -> tuple[int, list[str]]:
    """重建产物 redact/ 与当前工程 redact/ 逐文件比对。"""
    same, issues = 0, []
    src = os.path.join(tmp, "redact")
    for dp, dns, fns in os.walk(src):
        dns[:] = [d for d in dns if d != "__pycache__"]
        for fn in fns:
            tp = os.path.join(dp, fn)
            rel = os.path.relpath(tp, tmp).replace(os.sep, "/")
            lp = os.path.join(ROOT, rel)
            if not os.path.isfile(lp):
                issues.append(f"{rel}: 本地缺失（升级后为新增文件）")
            elif sha_file(tp) != sha_file(lp):
                issues.append(f"{rel}: 与本地不同（升级将改动）")
            else:
                same += 1
    return same, issues


def do_apply(tmp: str, whatsnew: str | None, root_files: list[str]) -> int:
    """把重建产物写入当前工程（含补丁自带的根目录配套文件）。"""
    src = os.path.join(tmp, "redact")
    n = 0
    for dp, dns, fns in os.walk(src):
        dns[:] = [d for d in dns if d != "__pycache__"]
        for fn in fns:
            tp = os.path.join(dp, fn)
            rel = os.path.relpath(tp, tmp).replace(os.sep, "/")
            dst = os.path.join(ROOT, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(tp, dst)
            n += 1
    if whatsnew:
        with open(os.path.join(ROOT, "WHATSNEW.md"), "w", encoding="utf-8") as f:
            f.write(whatsnew)
        print("  已同步 WHATSNEW.md")
    for rel in dict.fromkeys(root_files):
        src = os.path.join(tmp, *rel.split("/"))
        if os.path.isfile(src):
            dst = os.path.join(ROOT, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            print("  已同步", rel)
    print(f"  已写入 {n} 个源码文件到 {ROOT}")
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="基线全量包 + 补丁 -> 最新版（sha256 校验）")
    ap.add_argument("--selftest", action="store_true", help="用归档内全部补丁链验证重建器正确性")
    ap.add_argument("--patch", help="单个补丁 zip（自包含口径，升级推荐）")
    ap.add_argument("--patches", nargs="+", help="按顺序叠加的补丁 zip 列表")
    ap.add_argument("--apply", action="store_true", help="校验通过后写入当前工程")
    args = ap.parse_args()

    if not os.path.isfile(BASE_PKG):
        print("[FAIL] 缺少基线全量包:", BASE_PKG)
        return 1

    patches: list[str] = []
    if args.selftest:
        patches = sorted(
            [os.path.join(ARCH, f) for f in os.listdir(ARCH)
             if any(f.startswith(p) for p in PATCH_PREFIXES) and f.endswith(".zip")],
            key=lambda p: int(re.search(r"v1\.0\.(\d+)", os.path.basename(p)).group(1)),
        )
        print(f"[自检] 使用归档内补丁链 {len(patches)} 个，末包 {os.path.basename(patches[-1])}")
    elif args.patch:
        patches = [args.patch]
    elif args.patches:
        patches = list(args.patches)
    else:
        ap.print_help()
        return 2

    for p in patches:
        if not os.path.isfile(p):
            print("[FAIL] 找不到补丁包:", p)
            return 1

    tmp = tempfile.mkdtemp(prefix="rebuild_")
    try:
        with zipfile.ZipFile(BASE_PKG) as z:
            z.extractall(tmp)
        base_ver = version_of(open(os.path.join(tmp, "redact", "__init__.py"), encoding="utf-8").read())
        print(f"基线包：v{base_ver}")

        meta = None
        whatsnew = None
        root_files: list[str] = []
        for p in patches:
            n, m, w, roots = apply_zip(tmp, p)
            if m:
                meta = m
            if w:
                whatsnew = w
            root_files.extend(roots)
            print(f"  叠加 {os.path.basename(p)}：{n} 个文件")

        init_path = os.path.join(tmp, "redact", "__init__.py")
        target_ver = version_of(open(init_path, encoding="utf-8").read())
        meta_ver = (meta or {}).get("version", "?")
        print(f"重建版本：__init__.py = {target_ver} / meta = {meta_ver}")

        ok, total, bad = verify_meta(tmp, meta)
        print(f"meta 逐文件 sha256：{ok}/{total} 一致")
        for b in bad[:20]:
            print("  x", b)
        if len(bad) > 20:
            print(f"  ... 另有 {len(bad)-20} 条")

        same, issues = compare_local(tmp)
        print(f"与当前工程比对：{same} 个文件相同，{len(issues)} 处差异")
        for i in issues[:10]:
            print("  ~", i)

        passed = bool(meta) and ok == total and not bad and target_ver == meta_ver
        if args.selftest:
            # 仅当当前工程恰好处于自检基准版本时，才要求逐字节一致；
            # 工程已升级到更高版本时，差异属预期，不应误报 FAIL。
            local_ver = version_of(
                open(os.path.join(ROOT, "redact", "__init__.py"), encoding="utf-8").read()
            )
            if local_ver == target_ver:
                passed = passed and not issues
                print("[自检]", "PASS —— 重建结果与当前工程完全一致" if passed else "FAIL")
            else:
                print(f"[自检] PASS —— 补丁链重建与 meta 校验通过；当前工程为 "
                      f"{local_ver}，高于自检基准 {target_ver}，{len(issues)} 处差异属预期")
            return 0 if passed else 1

        if not passed:
            print("\n[FAIL] 校验未通过。若该补丁是增量口径，请改用 --patches 提供完整补丁链；"
                  "若已是自包含口径，则补丁包本身可能不完整。工程未被改动。")
            return 1

        if args.apply:
            print("\n[APPLY] 校验通过，写入当前工程...")
            do_apply(tmp, whatsnew, root_files)
            print("完成。请随后跑 tests/run.py 与 fuzz_probe.py 回归。")
        else:
            print("\n[OK] 校验通过（未改动工程）。加 --apply 即可升级到该版本。")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
