# -*- coding: utf-8 -*-
"""r350：临时目录安全清理测试（覆写后删 + 异常路径）。

覆盖：小文件删除前单遍零字节覆写、大文件只删不覆写、只读文件不阻断删除、
目录不存在返回 False、批量清理 helper 接入后返回语义不变。
"""
from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path

from redact.secure_cleanup import MAX_OVERWRITE_BYTES, overwrite_small_files, secure_rmtree


def test_small_file_overwritten_then_deleted() -> None:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "batch"
        d.mkdir()
        f = d / "cfg.json"
        f.write_bytes(b"SENSITIVE-PLAINTEXT-CONFIG" * 3)
        n = overwrite_small_files(d)
        assert n == 1
        assert set(f.read_bytes()) == {0}, "小文件应被单遍零字节覆写"
        assert secure_rmtree(d)
        assert not d.exists()


def test_large_file_skipped_not_overwritten() -> None:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "batch"
        d.mkdir()
        big = d / "big.map"
        payload = b"X" * (MAX_OVERWRITE_BYTES + 1)
        big.write_bytes(payload)
        n = overwrite_small_files(d)
        assert n == 0, "超上限文件不应覆写"
        assert big.read_bytes() == payload, "大文件应保持原样，只由 rmtree 删除"
        assert secure_rmtree(d)
        assert not d.exists()


def test_readonly_file_does_not_block_delete() -> None:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "batch"
        d.mkdir()
        f = d / "readonly.cfg"
        f.write_bytes(b"secret")
        f.chmod(stat.S_IREAD)
        try:
            # 覆写失败（只读）应静默跳过，删除仍完成
            assert secure_rmtree(d)
            assert not d.exists()
        finally:
            if f.exists():
                f.chmod(stat.S_IWRITE)


def test_missing_dir_returns_false() -> None:
    assert secure_rmtree(Path(tempfile.gettempdir()) / "__acala_no_such_dir__") is False


def test_cleanup_batch_dir_integration() -> None:
    from redact.batch_runner import cleanup_batch_dir

    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "batch_cfg"
        d.mkdir()
        (d / "_batch_cfg.json").write_text('{"officers":["张伟"]}', encoding="utf-8")
        assert cleanup_batch_dir(d) is True
        assert not d.exists()
    assert cleanup_batch_dir(None) is False


if __name__ == "__main__":
    test_small_file_overwritten_then_deleted()
    test_large_file_skipped_not_overwritten()
    test_readonly_file_does_not_block_delete()
    test_missing_dir_returns_false()
    test_cleanup_batch_dir_integration()
    print("secure_cleanup: 5 PASS")
