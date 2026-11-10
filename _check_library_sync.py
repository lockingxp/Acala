"""资料库收口对齐检查器（只读）。

云端口径（迭代日志 1104 追加段）：五项核对 + 环境主包/分卷扩展项，共六项：
  1. 本地 __version__ / WHATSNEW 头 / dist 补丁 / dist/archive 归档四者一致
  2. 云端最新补丁版本 == 本地 __version__
  3. 云端迭代日志与本地快照轮次一致、不落后于版本轮次，且正文含当前版本号
     （搜索轮不打补丁、不 bump 版本，日志轮次可领先 WHATSNEW 头的版本轮次）
  4. 本地归档补丁全部有对应云端 drive 节点
  5. tests 工具链同步包：包内 MANIFEST 与当前 tests/ 一致，云端版本与本地包一致
  6. 环境主包 MANIFEST / 33 个 wheel 哈希 / 5 个分卷齐备且 ≤100 MiB，云端节点齐备

退出码：0 = ALIGNED；1 = 未对齐；2 = 网络/授权异常（不得当作已对齐）。
本脚本只读，不修改任何本地或云端内容。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
ARCHIVE = ROOT / "dist" / "archive"
ENV_LOCK = ROOT / "dist" / "_env_lock"
ALIGN_DIR = ROOT.parent / "资料库对齐"

SPACE_ID = "FOo7ApDMg5p1YCpyaGYF55"
LOG_NODE = "REDACTED_NODE_ID"
# 本机 yw 的 skill 缓存路径（云端原版写死 N:/... 是 john 机器路径，本机需重定向）。
SKILL_DIR = Path(
    "./.workbuddy/plugins/cache/workbuddy-builtin/"
    "skill-library/5.9.3-wb.42398134.gd4692421.hd4338c001c60"
)
SPACE_API = SKILL_DIR / "space_api.py"
DOC_READ = SKILL_DIR / "doc" / "get_doc_reviews.py"

# 用户 1104 23:3x 命名规则：补丁前缀「执法案卷脱敏工具_」→「脱敏工具_」。
# 云端 drive 节点 title 不带 .zip 扩展名，本地归档文件名带 .zip，故用两条正则。
PATCH_STEM = "脱敏工具_补丁_v"
PATCH_RE = re.compile(rf"^{re.escape(PATCH_STEM)}(1\.0\.\d+-\d{{8}})\.zip$")
TITLE_RE = re.compile(rf"^{re.escape(PATCH_STEM)}(1\.0\.\d+-\d{{8}})$")
MAX_PART_BYTES = 100 * 1024 * 1024


def patch_filename(version: str) -> str:
    """按统一命名规则生成补丁文件名（含 .zip）。"""
    return f"{PATCH_STEM}{version}.zip"


class RemoteError(RuntimeError):
    """资料库读取失败（网络、授权或脚本异常）。"""


def sha_bytes(data: bytes) -> str:
    """计算字节串的 sha256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    """计算文件的 sha256 十六进制摘要（分块读，适配大 wheel）。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_json(script: Path, *args: str) -> dict[str, Any]:
    """调用资料库脚本并解析单行 JSON 响应。

    Args:
        script: space_api.py 等脚本路径。
        *args: 传给脚本的 CLI 参数。

    Returns:
        解析后的响应 dict。

    Raises:
        RemoteError: 脚本缺失、退出码非零、空输出或响应带 error 字段。
    """
    if not script.is_file():
        raise RemoteError(f"脚本不存在：{script}")
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        raise RemoteError(f"{script.name} 无有效输出（exit={proc.returncode}）")
    try:
        payload = json.loads(out.splitlines()[0])
    except (ValueError, IndexError) as exc:
        raise RemoteError(f"{script.name} 输出不可解析：{exc}") from exc
    if "error" in payload:
        raise RemoteError(f"{script.name} 返回错误：{payload['error']}")
    return payload


def remote_nodes() -> list[dict[str, Any]]:
    """读取空间全部节点（递归展开文件夹，适配 r85 文件夹收纳后的结构）。

    list-nodes 只返回顶层；文件夹节点的 nodes 字段是子节点 id 字符串
    列表，需对每个子节点再调 node-info 取元信息（title/kind/ext）。
    """
    data = run_json(SPACE_API, "space.workspace.list-nodes",
                    "--space-id", SPACE_ID, "--limit", "100")["data"]
    if data.get("hasMore"):
        raise RemoteError("空间节点超过单页上限，检查器需分页后再判定")
    out: list[dict[str, Any]] = []
    for n in data.get("nodes", []):
        out.append(n)
        for child in n.get("nodes") or []:
            if isinstance(child, dict):
                out.append(child)
                continue
            # id 字符串：逐个查 node-info
            info = run_json(SPACE_API, "space.workspace.node-info",
                            "--node-id", str(child))["data"]
            node = info.get("node") or {}
            if node:
                out.append(node)
    return out


def remote_log_text() -> str:
    """读取云端迭代日志 doc 的最新正文（组件 read-back 文本）。

    r153：迭代日志 doc 正文已超过内联代理载荷上限（E_PAYLOAD_TOO_LARGE），
    主路径失败时改走 export/export_node.py 的导出兜底（签名 URL 下载全量
    Markdown），导出的纯文本同样满足下游的轮次/版本号核对。
    """
    proc = subprocess.run(
        [sys.executable, str(DOC_READ), "--page-id", LOG_NODE],
        capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    out = proc.stdout or ""
    if proc.returncode == 0 and "KS_DOC_REVIEWS" in out:
        return out
    # 主路径失败（含大载荷）→ export 兜底；两者皆败才报错
    export = SKILL_DIR / "export" / "export_node.py"
    tmp = ROOT / "dist" / "_aligned_log_export.md"
    proc2 = subprocess.run(
        [sys.executable, str(export), "--node-id", LOG_NODE,
         "--out", str(tmp)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    if proc2.returncode != 0 or not tmp.is_file():
        raise RemoteError("迭代日志 doc 读取失败（内联与大载荷导出均失败）")
    try:
        return tmp.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RemoteError(f"迭代日志导出文件读取失败：{exc}")


def local_version() -> str:
    """读取 redact/__init__.py 中的 __version__。"""
    text = (ROOT / "redact" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    return m.group(1) if m else ""


def whatsnew_head() -> tuple[str, str]:
    """返回 (WHATSNEW 头版本号, 头里的轮次 rNN)。"""
    text = (ROOT / "WHATSNEW.md").read_text(encoding="utf-8")
    m = re.search(r"^##\s+v(1\.0\.\d+-\d{8})（r(\d+)", text, re.M)
    return (m.group(1), "r" + m.group(2)) if m else ("", "")


def archive_patch_versions() -> list[str]:
    """列出本地归档中的所有补丁版本（升序）。"""
    out = []
    for p in ARCHIVE.glob(f"{PATCH_STEM}*.zip"):
        m = PATCH_RE.match(p.name)
        if m:
            out.append(m.group(1))
    return sorted(out, key=lambda v: int(v.split("-")[0].split(".")[-1]))


def cloud_patch_versions(nodes: list[dict[str, Any]]) -> list[str]:
    """列出云端补丁 drive 节点的版本（升序）。"""
    out = []
    for n in nodes:
        if n.get("kind") != "drive":
            continue
        m = TITLE_RE.match(n.get("title", ""))
        if m:
            out.append(m.group(1))
    return sorted(out, key=lambda v: int(v.split("-")[0].split(".")[-1]))


def manifest_lines(raw: str) -> list[tuple[str, str]]:
    """解析 `sha256  相对路径` 清单行，跳过注释与空行。"""
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            out.append((parts[0], parts[1].strip()))
    return out


# ---------------------------------------------------------------- 六项检查


def check_local(nodes: list[dict[str, Any]], log: str) -> tuple[bool, str]:
    """1. 本地四处版本一致（__version__ / WHATSNEW / dist 补丁 / 归档）。"""
    ver = local_version()
    wn, _ = whatsnew_head()
    dist_patch = ROOT / "dist" / patch_filename(ver)
    arch = ARCHIVE / patch_filename(ver)
    meta_ver = ""
    with zipfile.ZipFile(dist_patch) as z:
        meta_ver = json.loads(z.read("_patch_meta.json"))["version"]
    ok = bool(ver) and wn == ver and meta_ver == ver and dist_patch.is_file() and arch.is_file()
    if arch.is_file() and dist_patch.is_file():
        ok = ok and sha_file(arch) == sha_file(dist_patch)
    return ok, f"__version__={ver} / WHATSNEW={wn} / meta={meta_ver} / dist+archive 同源"


def check_cloud_patch(nodes: list[dict[str, Any]], log: str) -> tuple[bool, str]:
    """2. 云端最新补丁版本 == 本地 __version__。"""
    ver = local_version()
    cloud = cloud_patch_versions(nodes)
    latest = cloud[-1] if cloud else "（无）"
    return latest == ver, f"云端最新 {latest} / 本地 {ver}（云端补丁节点 {len(cloud)} 个）"


def check_cloud_log(nodes: list[dict[str, Any]], log: str) -> tuple[bool, str]:
    """3. 云端日志与本地快照轮次一致、不落后于版本轮次，且正文含当前版本号。

    r91 修：原先断言「云端日志最大轮次 == WHATSNEW 头的版本轮次」，
    隐含假设是每轮都会打补丁并 bump 版本。但搜索轮 / 纯调研轮按 r81 先例
    不打补丁、不改 WHATSNEW，日志轮次必然领先版本轮次，旧断言会误判为未对齐。
    真正需要防的失配是两类：版本已 bump 但日志没跟上；云端写了但本地快照没写。
    """
    ver_round = whatsnew_head()[1]  # 版本轮次，如 r90
    rounds = [int(x) for x in re.findall(r"第(\d+)轮", log)]
    latest = max(rounds) if rounds else -1
    ver = local_version()

    # 快照倒序（最新轮在前），只按二级标题取轮次，避免正文里提及的历史轮次干扰。
    snapshot = ALIGN_DIR / "脱敏引擎迭代日志.md"
    snap_text = snapshot.read_text(encoding="utf-8") if snapshot.is_file() else ""
    snap_rounds = [int(x) for x in re.findall(r"^## 第(\d+)轮", snap_text, re.M)]
    snap_latest = max(snap_rounds) if snap_rounds else -1

    not_behind = latest >= int(ver_round[1:])
    has_ver_round = f"第{ver_round[1:]}轮" in log
    has_ver = ver in log
    synced = latest > 0 and latest == snap_latest
    ok = not_behind and has_ver_round and has_ver and synced
    return ok, (
        f"云端日志 r{latest} / 本地快照 r{snap_latest} / 版本轮次 {ver_round}；"
        f"正文含 {ver}；日志不落后于版本={not_behind}、云端本地同步={synced}"
    )


def check_archives_uploaded(nodes: list[dict[str, Any]], log: str) -> tuple[bool, str]:
    """4. 本地归档补丁全部有云端 drive 节点（单向：允许云端保留更多历史包）。"""
    local_v = archive_patch_versions()
    cloud_v = set(cloud_patch_versions(nodes))
    missing = [v for v in local_v if v not in cloud_v]
    return not missing, (
        f"本地归档 {len(local_v)} 个 / 云端 {len(cloud_v)} 个；"
        f"未上传={missing or '无'}（云端多出的历史包属正常）"
    )


def check_tests_bundle(nodes: list[dict[str, Any]], log: str) -> tuple[bool, str]:
    """5. tests 同步包内容与当前 tests/ 一致，云端节点版本与本地包一致。"""
    pkgs = sorted(ARCHIVE.glob("脱敏引擎_tests工具链_v*.zip"))
    if not pkgs:
        return False, "本地缺 tests 工具链同步包"
    pkg = pkgs[-1]
    m = re.search(r"v(1\.0\.\d+-\d{8})", pkg.name)
    ver = m.group(1) if m else ""
    with zipfile.ZipFile(pkg) as z:
        entries = manifest_lines(z.read("MANIFEST.sha256").decode("utf-8"))
        ok = bad = 0
        for expect, rel in entries:
            in_zip = sha_bytes(z.read(rel)) if rel in z.namelist() else ""
            on_disk = sha_file(ROOT / rel) if (ROOT / rel).is_file() else ""
            if expect == in_zip == on_disk:
                ok += 1
            else:
                bad += 1
    cloud = [n for n in nodes if n.get("kind") == "drive"
             and "tests工具链" in n.get("title", "") and ver in n.get("title", "")]
    # r90：不再硬编码文件数（此前写死 25，r90 新增 tests/run_tiered.py 后
    # 变成 26 个文件 → 误报 FAIL）。改为「与 MANIFEST 条目数一致」。
    return (
        ok == len(entries) and bad == 0 and bool(cloud),
        f"v{ver} MANIFEST {ok}/{ok + bad} 与 tests/ 逐字节一致，云端节点 {len(cloud)} 个",
    )


def check_env_bundle(nodes: list[dict[str, Any]], log: str) -> tuple[bool, str]:
    """6. 环境主包自洽、分卷齐备且 ≤100 MiB、云端主包与 5 个分卷节点齐备。"""
    main = sorted(ARCHIVE.glob("脱敏引擎_Python环境与依赖_v*.zip"))
    parts = sorted(ARCHIVE.glob("脱敏引擎_离线依赖wheel_v*_part??of05.zip"))
    if not main or not ENV_LOCK.is_dir():
        return False, "本地缺环境主包或解压目录 dist/_env_lock/"
    m = re.search(r"v(1\.0\.\d+-\d{8})", main[-1].name)
    ver = m.group(1) if m else ""

    def check_manifest(name: str, base: Path) -> tuple[int, int]:
        """校验一份 sha256 清单，返回 (一致数, 不一致数)。"""
        lines = manifest_lines((ENV_LOCK / name).read_text(encoding="utf-8"))
        ok = 0
        for expect, rel in lines:
            f = base.joinpath(*rel.split("/"))
            if f.is_file() and sha_file(f) == expect:
                ok += 1
        return ok, len(lines)

    env_ok, env_total = check_manifest("MANIFEST.sha256", ENV_LOCK)
    wh_ok, wh_total = check_manifest("wheels.manifest.sha256", ENV_LOCK)
    sizes = [p.stat().st_size for p in parts]
    part_ok = len(parts) == 5 and all(s <= MAX_PART_BYTES for s in sizes)
    cloud_main = [n for n in nodes if n.get("kind") == "drive"
                  and "Python环境与依赖" in n.get("title", "") and ver in n.get("title", "")]
    cloud_parts = [n for n in nodes if n.get("kind") == "drive"
                   and "离线依赖wheel" in n.get("title", "") and ver in n.get("title", "")]
    ok = (env_ok == env_total == 14 and wh_ok == wh_total == 33
          and part_ok and bool(cloud_main) and len(cloud_parts) == 5)
    return ok, (
        f"v{ver} 主包 MANIFEST {env_ok}/{env_total}、wheel {wh_ok}/{wh_total}、"
        f"分卷 {len(parts)} 个（最大 {max(sizes) / 1024 / 1024:.1f} MiB）、"
        f"云端主包 {len(cloud_main)} / 分卷 {len(cloud_parts)}"
    )


CHECKS: list[tuple[str, Callable[[list[dict[str, Any]], str], tuple[bool, str]]]] = [
    ("本地版本四处一致", check_local),
    ("云端最新补丁版本", check_cloud_patch),
    ("云端迭代日志轮次", check_cloud_log),
    ("归档补丁全部已上传", check_archives_uploaded),
    ("tests 工具链同步包", check_tests_bundle),
    ("环境主包与离线分卷", check_env_bundle),
]


def main() -> int:
    """跑六项核对并给出 ALIGNED / NOT ALIGNED / 远程异常结论。"""
    try:
        nodes = remote_nodes()
        log = remote_log_text()
    except (RemoteError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"[REMOTE ERROR] 无法读取资料库：{exc}")
        print("结论: UNKNOWN（网络/授权异常，不得当作已对齐）")
        return 2

    passed = 0
    for idx, (title, fn) in enumerate(CHECKS, 1):
        try:
            ok, detail = fn(nodes, log)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
            ok, detail = False, f"检查异常：{type(exc).__name__}: {exc}"
        passed += int(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {idx}. {title} —— {detail}")

    aligned = passed == len(CHECKS)
    print(f"\n结论: {'ALIGNED' if aligned else 'NOT ALIGNED'}（{passed}/{len(CHECKS)}）")
    return 0 if aligned else 1


if __name__ == "__main__":
    raise SystemExit(main())
