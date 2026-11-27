"""词库维护对话框（r481：从 gui.py 下沉的 View 子模块）。

MainWindow 只保留两个薄包装入口（_open_blacklist / _open_whitelist），
本模块负责对话框构造、词库文本编辑与保存——词条的解析/归一的纯逻辑
仍由 wordlist 模块承载（View 层不写业务）。

提示样式沿用主窗口同款次要文字色，保持 Mica/全局 Fluent 视觉一致。
"""

from __future__ import annotations

import os
from typing import Callable

from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QPlainTextEdit, QPushButton, QVBoxLayout)

_HINT_QSS = "color:#8b98ab;font-size:11px;"


def edit_wordlist(parent, *, title: str, hint: str, path: str,
                  initial_text: str, log: Callable[[str], None]) -> None:
    """显示词库编辑对话框，用户确认后保存词条。

    Args:
        parent: 对话框父窗口（模态归属）。
        title: 窗口标题。
        hint: 说明文字（可含文件名，已由调用方格式化）。
        path: 词库文件绝对路径。
        initial_text: 文本框初始内容（文件缺失时为示例注释）。
        log: 日志回调（MainWindow._log，避免 View 直接耦合主窗口）。
    """
    from .. import wordlist

    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    v = QVBoxLayout(dlg)
    label = QLabel(hint)
    label.setWordWrap(True)
    label.setStyleSheet(_HINT_QSS)
    v.addWidget(label)

    editor = QPlainTextEdit()
    editor.setMinimumWidth(420)
    editor.setMinimumHeight(220)
    editor.setPlainText(initial_text)
    v.addWidget(editor)

    bb = QHBoxLayout()
    save = QPushButton("保存并关闭")
    cancel = QPushButton("取消")
    bb.addStretch(1)
    bb.addWidget(save)
    bb.addWidget(cancel)
    v.addLayout(bb)
    save.clicked.connect(dlg.accept)
    cancel.clicked.connect(dlg.reject)

    if dlg.exec_() != QDialog.Accepted:
        return
    words = wordlist.prepare(wordlist.parse_lines(editor.toPlainText().splitlines()))
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(words) + "\n" if words else "")
        log(f"{title}已保存：{path}（{len(words)} 个生效词）")
    except OSError as exc:
        QMessageBox.warning(parent, "词库保存失败",
                            f"无法写入词库文件（目录可能只读）：\n{path}\n{exc}")


def load_initial(path: str, *, example: str) -> str:
    """读词库文件作初始文本；缺失返回示例，读失败返回空串（不抛异常）。"""
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
    except OSError:
        return ""
    return example
