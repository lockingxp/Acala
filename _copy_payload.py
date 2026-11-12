"""构建后把大文件（模型）复制到打包产物目录。

为什么单独做
------------
ONNX NER 模型 397MB、thulac 模型 510MB，若作为 datas 交给 PyInstaller，
它会对每个文件做二进制依赖探测，实测单次构建 >30 分钟且 CPU 满载无产出。
改为构建完成后直接复制，既快又能让路径完全可控。

复制目标
--------
    dist/不动脱敏/app/redact/          业务源码（补丁覆盖这里）
    dist/不动脱敏/models/cluener_onnx/    ONNX 模型（exe 同级）
    dist/不动脱敏/_internal/thulac/models/ thulac 模型（相对 __file__）
    dist/不动脱敏/README.md              使用说明（关于页优先读本地文件）
    dist/不动脱敏/WHATSNEW.md           更新记录（关于页优先读本地文件）

用法
----
    python _copy_payload.py            # 构建后自动执行
"""

from __future__ import annotations

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
APP_DIR = os.path.join(DIST, "不动脱敏")


def _copy_tree(src: str, dst: str, label: str) -> int:
    if not os.path.isdir(src):
        print(f"[跳过] {label}：源目录不存在 {src}")
        return 0
    if os.path.isdir(dst):
        shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copytree(src, dst)
    total = 0
    for root, _dirs, files in os.walk(dst):
        for fn in files:
            total += os.path.getsize(os.path.join(root, fn))
    print(f"[完成] {label}：{total/1024/1024:.1f} MB -> {os.path.relpath(dst, ROOT)}")
    return total


def main() -> int:
    if not os.path.isdir(APP_DIR):
        raise SystemExit(f"找不到产物目录 {APP_DIR}，请先完成 PyInstaller 构建。")

    total = 0

    # 1) 业务源码 -> exe 同级 app/（补丁更新的目标目录）
    #    PyInstaller 会把 datas 收进 _internal/app/，但补丁应作用在
    #    用户可见的同级 app/ 目录，便于查看与手动覆盖。
    total += _copy_tree(
        os.path.join(ROOT, "redact"),
        os.path.join(APP_DIR, "app", "redact"),
        "业务源码 app/redact",
    )

    # 2) ONNX NER 模型 -> exe 同级 models/
    total += _copy_tree(
        os.path.join(ROOT, "models"),
        os.path.join(APP_DIR, "models"),
        "ONNX NER 模型",
    )

    # 3) thulac 模型 -> _internal/thulac/models/（thulac 按 __file__ 相对定位）
    try:
        import thulac
        th_dir = os.path.dirname(thulac.__file__)
    except Exception as exc:
        print(f"[警告] 未安装 thulac，跳过其模型复制（{exc}）")
        th_dir = None
    if th_dir:
        total += _copy_tree(
            os.path.join(th_dir, "models"),
            os.path.join(APP_DIR, "_internal", "thulac", "models"),
            "thulac 模型",
        )

    print(f"\n合计复制大文件：{total/1024/1024:.1f} MB")

    # 4) 根文档 README.md / WHATSNEW.md -> 产物根目录
    #    关于页（redact/about.py 的 _read_doc）优先读本地文件，读不到才回退
    #    到 about.py 内嵌常量。把这两个文件放进产物根，既能让桌面发行版
    #    目录里有独立文档可查，又能保证关于页始终显示最新文件内容。
    docs_copied = 0
    for _doc in ("README.md", "WHATSNEW.md"):
        _src = os.path.join(ROOT, _doc)
        if not os.path.isfile(_src):
            print(f"[跳过] 根文档不存在：{_doc}")
            continue
        _dst = os.path.join(APP_DIR, _doc)
        shutil.copy2(_src, _dst)
        docs_copied += 1
        print(f"[完成] 根文档 -> {os.path.relpath(_dst, ROOT)}")
    if docs_copied:
        print(f"\n合计复制根文档：{docs_copied} 个")

    return 0


if __name__ == "__main__":
    sys.exit(main())
