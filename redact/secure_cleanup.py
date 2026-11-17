# -*- coding: utf-8 -*-
"""临时目录安全清理统一信源（r350）：删除前对小文件单遍零字节覆写，再删除。

背景：r333/r334 的《临时目录清理审计与反恢复擦除调研》确认——全树 mkdtemp/
mkstemp 与 rmtree/unlink 配对完整、退出即清（含异常路径），但 `rm` 是逻辑删除：
HDD 可恢复、SSD 靠 TRIM 不可验证。报告建议「应用层补小文件覆写后删」作为纵深
防御一层，并要求不碰磁盘级擦除红线、不做多遍覆写（NIST SP 800-88 Rev.2 明确
单遍足够）。本模块即该建议的落地。

设计约束（勿回退）：
  * 只覆写小文件（≤ MAX_OVERWRITE_BYTES，默认 1 MiB）：配置项 / 小 .map 这类；
    大案卷文件覆写会显著拖慢且对 SSD 无意义，直接删除不覆写。
  * 单遍零字节覆写：HDD 上满足 NIST Clear 级、挡普通恢复工具；SSD 磨损均衡下
    不完备但无害。绝不做多遍覆写、绝不执行磁盘级擦除命令。
  * 静默降级：覆写失败（只读、占用等）不影响删除，删除失败不抛异常——与
    atomic.py 的「清理失败是唯一静默边界」同口径，绝不中断主流程。
  * 纯标准库、零联网、零外部依赖；不改变调用方的返回语义。
"""
from __future__ import annotations

import logging
import stat
from pathlib import Path

# 超过此大小的文件只删不覆写：大文件覆写拖慢且 SSD 无意义。
MAX_OVERWRITE_BYTES = 1024 * 1024  # 1 MiB

_LOG = logging.getLogger(__name__)


def overwrite_small_files(path: Path, limit: int = MAX_OVERWRITE_BYTES) -> int:
    """在删除前对目录内小文件做单遍零字节覆写。

    Args:
        path: 待清理的目录路径（不存在或非目录时直接返回 0）。
        limit: 单文件覆写大小上限（字节），超过则跳过。

    Returns:
        成功覆写的文件数（失败的不计入，静默跳过）。
    """
    if not path.is_dir():
        return 0
    done = 0
    try:
        entries = list(path.rglob("*"))
    except OSError:  # pragma: no cover - 权限/枚举失败
        return 0
    for p in entries:
        try:
            if not p.is_file() or p.is_symlink():
                continue
            if p.stat().st_size > limit:
                continue
            # 单遍覆写：写同长度零字节。失败不影响后续删除。
            with p.open("r+b") as fh:
                length = fh.seek(0, 2)
                fh.seek(0)
                fh.write(b"\x00" * length)
                fh.flush()
            done += 1
        except OSError:  # pragma: no cover - 只读/占用等，静默降级
            continue
    return done


def secure_rmtree(path: str | Path, *, limit: int = MAX_OVERWRITE_BYTES) -> bool:
    """覆写小文件后整目录删除，返回目录是否已不存在。

    语义与裸 shutil.rmtree(ignore_errors=True) 对齐——失败返回 False、不抛异常；
    调用方（batch_runner.cleanup_batch_dir / webgui._cleanup_tmp_dir）据此保持
    原有返回语义不变。

    Args:
        path: 待删除目录。
        limit: 单文件覆写上限，默认 1 MiB。

    Returns:
        True=目录已不存在；False=仍存在（清理失败或传入非路径）。
    """
    try:
        target = Path(path)
    except (TypeError, ValueError):
        return False
    if not target.exists():
        return False
    try:
        n = overwrite_small_files(target, limit)
        if n:
            _LOG.debug("临时目录预覆写 %d 个小文件：%s", n, target)
    except Exception as exc:  # pragma: no cover - 兜底，覆写绝不阻断删除
        _LOG.debug("临时目录预覆写跳过：%s", exc)
    # Windows：只读文件会让 rmtree 静默失败（目录残留）。这里在删除前统一
    # 去掉只读属性——只作用于即将删除的临时目录内部，不动任何外部文件。
    try:
        for p in target.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    p.chmod(p.stat().st_mode | stat.S_IWRITE)
            except OSError:
                continue
    except OSError:
        pass
    import shutil
    shutil.rmtree(str(target), ignore_errors=True)
    return not target.exists()
