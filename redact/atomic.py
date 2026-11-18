# -*- coding: utf-8 -*-
"""原子写统一信源（r133）：同目录唯一临时文件 + 可选 fsync + os.replace。

背景：r124 的 ``ocr_sidecar._atomic_write`` 与 r131 的
``review_enhance.save_review_progress`` 各写了一套原子写，前者用
``tempfile.mkstemp`` 生成唯一临时名，后者用 ``os.getpid()`` 拼固定名（r132
速度轮记录的理论并发竞态）。本模块把「唯一命名、写后刷新、原子替换、
异常必清理」收成一处，两处调用方只保留各自的前缀与持久性语义。

设计约束（勿回退）：
  * 临时文件必须在目标文件**同目录**，否则 ``os.replace`` 可能跨卷失败；
  * 文本写入沿用 ``os.fdopen(fd, "w", encoding=...)`` 的默认 newline 语义，
    保证 Windows 上 r119 起 OCR 文字版的 CRLF 产物逐字节不变；
  * 主链路异常绝不被 finally 的清理动作覆盖 —— 清理失败是该模块唯一的
    静默边界（``except OSError``），与 r93 ``_append_log_file`` 同口径；
  * 纯标准库、零联网、零日志、不写除目标外的任何持久文件。

本模块**不被 pipeline 引用**，默认脱敏链路不会加载它；仅 OCR 文字版
（两个开关默认关）与复核进度（显式开关默认关）在被用户启用时调用。
"""
from __future__ import annotations

import os
import tempfile
import time
from typing import Union

DEFAULT_PREFIX = ".redact_tmp_"
Payload = Union[bytes, bytearray, str]


def atomic_write(path: str, payload: Payload, *,
                 prefix: str = DEFAULT_PREFIX,
                 encoding: str = "utf-8",
                 fsync: bool = True) -> None:
    """把 ``payload`` 原子写到 ``path``，失败时绝不留临时文件或半成品。

    Args:
        path: 目标文件路径（相对路径按当前工作目录解析）。
        payload: ``bytes`` / ``bytearray`` / ``str``；``str`` 按 ``encoding``
            以文本模式写入（保留平台默认换行语义）。
        prefix: 临时文件名前缀，仅可含文件名字符，便于人工识别来源。
        encoding: 文本写入编码。
        fsync: 是否在 ``os.replace`` 前 ``os.fsync``；调用方可沿用原有语义。

    Raises:
        TypeError: ``payload`` 类型不支持。
        ValueError: ``prefix`` 含路径分隔符。
        OSError: 创建临时文件、写入、刷新或替换失败（原样抛出，不吞）。
    """
    if not isinstance(payload, (bytes, bytearray, str)):
        raise TypeError("atomic_write 只接受 bytes / bytearray / str")
    if not prefix or os.path.basename(prefix) != prefix:
        raise ValueError("临时文件前缀不能包含路径分隔符或为空")

    target = os.path.abspath(path)
    directory = os.path.dirname(target) or "."
    fd = -1
    tmp_path = ""
    try:
        # mkstemp 由内核保证唯一，消除基于 pid 的固定名并发竞态。
        fd, tmp_path = tempfile.mkstemp(
            prefix=prefix, suffix=".tmp", dir=directory)
        if isinstance(payload, str):
            with os.fdopen(fd, "w", encoding=encoding) as fh:
                fd = -1  # fd 已由文件对象接管，finally 不再重复 close
                fh.write(payload)
                fh.flush()
                if fsync:
                    os.fsync(fh.fileno())
        else:
            with os.fdopen(fd, "wb") as fh:
                fd = -1
                fh.write(bytes(payload))
                fh.flush()
                if fsync:
                    os.fsync(fh.fileno())
        # r359：Windows 下目标可能被杀软/索引器瞬时占用（WinError 5/32）。
        # 临时名已唯一、内容已 fsync，仅对 replace 本身做有界退避重试；
        # 耗尽仍原样抛 OSError，交调用方按既有降级路径记日志，不掩盖真错误。
        for attempt in range(5):
            try:
                os.replace(tmp_path, target)
                break
            except OSError as exc:
                if (os.name != "nt"
                        or getattr(exc, "winerror", None) not in (5, 32)
                        or attempt == 4):
                    raise
                time.sleep(0.01 * (2 ** attempt))
        tmp_path = ""  # 已成功搬移，finally 无需再清理
    finally:
        if fd != -1:
            os.close(fd)
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                # 唯一静默边界：清理失败不能覆盖写入/替换阶段的真实异常；
                # 临时文件带可识别前缀且位于产物同目录，便于人工排查。
                pass


__all__ = ["atomic_write", "DEFAULT_PREFIX", "Payload"]
