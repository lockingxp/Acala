"""
图形界面（PySide6）。

借鉴开源同级项目（基石 jishi 的「三栏界面 + 回溯面板」、AnoniMe 的
「分页式清爽布局」）做布局重构，本轮再做一次减法：
  · 拖放区与文件列表**合并**——列表本身就是拖放区：空列表显示拖入
    提示，队列非空时直接往列表上拖即可继续追加；
  · 右侧设置区**两栏平铺**（脱敏策略 ｜ 中文 NER 同行，处理选项横跨
    下方），减少纵向堆叠，窄屏仍可滚动；
  · 底部执行栏 + 进度条 + 「处理小结」结果面板 + 日志。
脱敏与还原两个页签，参数与命令行完全一致。
"""

from __future__ import annotations

import os
import sys
import time
import traceback
from typing import Callable, List, Optional

from PySide6.QtCore import Qt, QThread, QMimeData, Signal, QTimer
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .config import ENTITY_LABELS, OPTIONAL_ENTITIES, RedactConfig
from . import pipeline
from . import __version__ as _PKG_VERSION


# ---------------------------------------------------------------- 拖放列表


# r329：现代化主题（浅色）。此前只有拖放列表有样式，其余为 Qt 默认灰白，
# 观感停留在 Win95。全局 QSS 只改「颜色 / 圆角 / 控件态 / 字体」，不改
# 尺寸类属性（padding / margin / min-height / min-width），以免撑破 r138 的零滚动布局。
# 拖放列表的专属态仍在 DropListWidget 自身 setStyleSheet，此处定义基础态。
_APP_QSS = """
QWidget{font-family:"Segoe UI","Microsoft YaHei",sans-serif;font-size:12px;color:#1f2937;}
QMainWindow,QDialog{background:#f4f6fa;}
QTabWidget::pane{border:1px solid #dfe4ec;border-radius:8px;background:#ffffff;}
QTabBar::tab{padding:8px 18px;color:#5b6b7f;background:transparent;border:1px solid transparent;
  border-bottom:2px solid transparent;margin:0 2px;}
QTabBar::tab:selected{color:#2563eb;border-bottom:2px solid #2563eb;font-weight:600;}
QTabBar::tab:hover:!selected{color:#1f2937;background:#eef2f8;}
QGroupBox{border:1px solid #dfe4ec;border-radius:8px;background:#ffffff;margin-top:10px;
  font-weight:600;color:#374151;}
QGroupBox::title{subcontrol-origin:margin;subcontrol-position:top left;left:12px;padding:0 4px;
  color:#2563eb;}
QPushButton{background:#ffffff;color:#1f2937;border:1px solid #cbd5e1;border-radius:6px;
  padding:5px 14px;}
QPushButton:hover{background:#eef2f8;border-color:#93b4f5;}
QPushButton:pressed{background:#e0eaff;}
QPushButton:disabled{color:#9aa5b1;background:#f4f6fa;border-color:#e5e9f0;}
QLineEdit,QPlainTextEdit,QTextEdit,QSpinBox,QDoubleSpinBox{background:#ffffff;
  border:1px solid #cbd5e1;border-radius:6px;padding:3px 7px;selection-background-color:#dbeafe;}
QLineEdit:focus,QPlainTextEdit:focus,QTextEdit:focus,QSpinBox:focus,QDoubleSpinBox:focus{
  border-color:#2563eb;}
QComboBox{background:#ffffff;border:1px solid #cbd5e1;border-radius:6px;padding:3px 8px;}
QComboBox:hover{border-color:#93b4f5;}
QComboBox QAbstractItemView{background:#ffffff;border:1px solid #cbd5e1;
  selection-background-color:#dbeafe;}
QCheckBox::indicator,QRadioButton::indicator{width:15px;height:15px;border-radius:4px;
  border:1px solid #cbd5e1;background:#ffffff;}
QCheckBox::indicator:checked,QRadioButton::indicator:checked{background:#2563eb;border-color:#2563eb;}
QCheckBox::indicator:hover,QRadioButton::indicator:hover{border-color:#93b4f5;}
QProgressBar{border:0;border-radius:6px;background:#e5e9f0;height:8px;text-align:center;}
QProgressBar::chunk{border-radius:6px;background:#2563eb;}
QScrollBar:vertical{width:10px;background:transparent;}
QScrollBar::handle:vertical{background:#cbd5e1;border-radius:5px;}
QScrollBar::handle:vertical:hover{background:#9aa5b1;}
QScrollBar:horizontal{height:10px;background:transparent;}
QScrollBar::handle:horizontal{background:#cbd5e1;border-radius:5px;}
QToolTip{background:#1f2937;color:#ffffff;border:0;border-radius:4px;padding:4px 8px;}
QSplitter::handle{background:#e5e9f0;}
QListWidget{background:#ffffff;border:1px solid #dfe4ec;border-radius:6px;}
QListWidget::item{padding:3px 6px;}
QListWidget::item:selected{background:#dbeafe;color:#1f2937;}
details,summary{color:#5b6b7f;}
"""

_STYLE_IDLE = (
    "DropListWidget{border:2px dashed #9aa5b1;border-radius:8px;"
    "background:#f7f9fb;}"
    "DropListWidget::item{padding:3px 6px;}"
)
_STYLE_HOT = (
    "DropListWidget{border:2px solid #2f7de1;border-radius:8px;"
    "background:#eaf3ff;}"
    "DropListWidget::item{padding:3px 6px;}"
)


class DropListWidget(QListWidget):
    """文件队列本身即拖放区（拖放区与列表合并）。

    空列表时在视口正中绘制拖入提示；队列非空时仍接受拖放以继续追加。
    只有以 URL（文件/文件夹）形式进来的拖放被拦截；其它类型交给
    QListWidget 默认行为，不破坏内部交互。
    """

    pathsDropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(160)
        self.setStyleSheet(_STYLE_IDLE)
        # r90：原提示 5 行且含长路径说明，窄栏下会溢出虚线框（截图证实）。
        # 压缩为 4 行短句，完整说明移到 tooltip。
        self._hint = (
            "把文件或文件夹拖到这里\n"
            "拖文件夹自动递归，拖单文件直接处理\n"
            "（也可用下方按钮选择）"
        )
        self.setToolTip(
            "拖入文件夹：自动递归子目录，输出建在源文件夹【同级】"
            "「源文件夹名_脱敏」（内部每个目录与文件都加 `_脱敏` 后缀）。\n"
            "拖入单文件：输出保存在源文件同目录「源文件名_脱敏」。\n"
            "右侧「处理选项」里可分别关闭图片 / PDF / OFD 的处理。")

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.count() == 0:
            painter = QPainter(self.viewport())
            painter.setPen(QColor("#41546b"))
            font = QFont()
            font.setPointSize(10)
            painter.setFont(font)
            # r90：原用 Qt.AlignCenter 绘制多行文本**不换行**——行宽超出
            # 控件宽度时直接被裁掉（截图证实提示文字溢出虚线框）。
            # 加 Qt.TextWordWrap 让长句按控件宽度自动折行。
            painter.drawText(self.viewport().rect(),
                             Qt.AlignCenter | Qt.TextWordWrap, self._hint)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setStyleSheet(_STYLE_HOT)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:
        self.setStyleSheet(_STYLE_IDLE)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls()
                     if u.toLocalFile()]
            if paths:
                self.pathsDropped.emit(paths)
            event.acceptProposedAction()
            # r177：直接复位高亮样式，切勿再调 self.dragLeaveEvent(event)——
            # 该方法的形参类型是 QDragLeaveEvent，而 dropEvent 拿到的是
            # QDropEvent，误传会触发 TypeError（见诊断错误.log 实录）。
            self.setStyleSheet(_STYLE_IDLE)
        else:
            super().dropEvent(event)


# ---------------------------------------------------------------- 工作线程


class Worker(QThread):
    logLine = Signal(str)
    progress = Signal(int, int, str)
    pageProgress = Signal(int, int, str)
    finishedWith = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            report = self._fn(
                log=lambda m: self.logLine.emit(str(m)),
                progress=lambda d, t, n: self.progress.emit(d, t, n),
                page_progress=lambda d, t, n: self.pageProgress.emit(d, t, n),
                cancel=lambda: self._cancel,
            )
            self.finishedWith.emit(report)
        except Exception:
            self.failed.emit(traceback.format_exc())


# ---------------------------------------------------------------- 主窗口


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        # r329：现代化主题——全局 QSS 只调颜色/圆角/字体，不动尺寸度量。
        self.setStyleSheet(_APP_QSS)
        self.setWindowTitle(f"不动脱敏  v{_PKG_VERSION}")
        # r90：1040x720 在 1080p 屏上纵向只剩约 1/3 给配置区，
        # 改为 1180x800（1366x768 笔记本仍可用，滚动兜底）。
        self.resize(1180, 800)
        self.setMinimumSize(1000, 700)
        self._worker: Optional[Worker] = None
        # r328 / Z-0043：高级选项（脱敏质量/安全增强 + 复核双阈值）。
        # 这些 config 字段原本只能改 config.json，界面无入口；用对话框承载，
        # 不占主窗口常驻行，守住 r138 的零滚动布局。默认值全部取 RedactConfig，
        # 故未打开对话框时产物逐字节不变。
        _dc = RedactConfig()
        self._advanced: dict = {
            "overlap_trim": _dc.overlap_trim,
            "merge_same_type": _dc.merge_same_type,
            "strip_active_content": _dc.strip_active_content,
            "verify_output": _dc.verify_output,
            "context_enhance": _dc.context_enhance,
            "pdf_rasterize_scan": _dc.pdf_rasterize_scan,
            "low_conf_threshold": _dc.low_conf_threshold,
            "drop_line": _dc.drop_line,
        }

        tabs = QTabWidget()
        tabs.addTab(self._build_redact_tab(), "脱敏")
        tabs.addTab(self._build_restore_tab(), "还原")
        tabs.addTab(self._build_audit_tab(), "审计（r77）")
        tabs.addTab(self._build_review_tab(), "复核（r102）")
        # r107：关于页（作者 / 版权 / README / 更新记录），放最后。
        tabs.addTab(self._build_about_tab(), "关于")
        self.setCentralWidget(tabs)

    # ------------------------------------------------------------ 脱敏页

    def _build_redact_tab(self) -> QWidget:
        w = QWidget()
        root = QVBoxLayout(w)
        root.setSpacing(10)
        # r138：左右留白 12→8，给配置区多 8px 视口宽度；上下保持 12。
        root.setContentsMargins(8, 12, 8, 12)

        # 一句话提示
        header = QLabel("拖入文件/文件夹即可批量脱敏；完成后可在「还原」页凭映射表还原出原文。")
        header.setStyleSheet("color:#5b6b7f;font-size:11px;")
        header.setWordWrap(True)
        root.addWidget(header)

        # 中部分栏：左=文件队列（队列本身就是拖放区），右=可滚动配置
        split = QSplitter(Qt.Horizontal)

        # —— 左栏：待处理文件（拖放区与列表合并） ——
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        g_files = QGroupBox("待处理文件（可直接拖入）")
        gv = QVBoxLayout(g_files)
        self.list_widget = DropListWidget()
        self.list_widget.pathsDropped.connect(self._add_paths)
        gv.addWidget(self.list_widget, 1)

        grid = QGridLayout()
        b_file = QPushButton("添加文件")
        b_dir = QPushButton("添加文件夹")
        b_del = QPushButton("移除选中")
        b_clear = QPushButton("清空")
        b_file.clicked.connect(self._pick_files)
        b_dir.clicked.connect(self._pick_dir)
        b_del.clicked.connect(self._remove_selected)
        b_clear.clicked.connect(self._clear_list)
        self.btn_clear = b_clear
        grid.addWidget(b_file, 0, 0)
        grid.addWidget(b_dir, 0, 1)
        grid.addWidget(b_del, 1, 0)
        grid.addWidget(b_clear, 1, 1)
        gv.addLayout(grid)
        lv.addWidget(g_files, 1)

        # —— 左栏第二项：剪贴板纯文本脱敏（与「待处理文件」平级并列） ——
        # 粘贴 / 读剪贴板文字 → 脱敏 → 弹窗展示 + 自动回写剪贴板，保版式；
        # 不落盘、不生成映射表（不可还原，与「默认不生成映射表」口径一致）。
        g_clip = QGroupBox("剪贴板脱敏（纯文本 · 不落盘 · 不可还原）")
        cv = QVBoxLayout(g_clip)
        clip_hint = QLabel(
            "把剪贴板里的纯文本直接脱敏，结果弹窗展示并自动写回剪贴板；保留原换行/缩进/空格。\n"
            "不生成映射表，因此脱敏稿不可还原——请先确认再粘贴敏感内容。\n"
            "限制：无硬性字数上限（受内存限制）；启用「中文 NER」时超长文本会变慢，单次建议 ≤ 200 KB。")
        clip_hint.setWordWrap(True)
        clip_hint.setStyleSheet("color:#5b6b7f;font-size:11px;")
        cv.addWidget(clip_hint)
        b_clip = QPushButton("打开剪贴板脱敏")
        b_clip.clicked.connect(self._open_clipboard_dialog)
        self.btn_clipboard = b_clip
        cv.addWidget(b_clip)
        lv.addWidget(g_clip, 0)  # 固定高度，不挤压文件列表

        split.addWidget(left)

        # —— 右栏：配置（两栏平铺，可滚动） ——
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        # r166：给配置区一个稳妥最小宽（> 内容最小宽，留约 40px 余量）。
        # 否则分栏器按左栏文件列表的 sizeHint 分配，本机 offscreen 下左栏吃掉
        # 464px、配置区只剩 692px，而内容最小宽 868 → 水平滚动条必现。
        # 该下限与字体/DPI 无关（内容最小宽在多机实测均 ~865/692），保证零水平条。
        scroll.setMinimumWidth(730)
        self._cfg_scroll = scroll
        cfg_widget = QWidget()
        cfg_layout = QGridLayout(cfg_widget)
        # r138：这两处间距是水平滚动条的唯一来源。真实 Windows 平台实测：
        # 内容最小宽 874px、视口 869px，仅超 5px；而水平条一旦出现会吃掉
        # 约 17px 视口高度，又连锁触发垂直条（展开实体类型时明显）。
        # 右侧留白 8px 归零 + 网格间距 10→8，内容降到约 864px < 视口，
        # 水平条自然消失，垂直条也随之消失。滚动区保留作小窗口兜底，
        # 不改成 AlwaysOff——否则窄窗口下右列会被直接裁掉。
        cfg_layout.setContentsMargins(0, 0, 0, 0)
        cfg_layout.setSpacing(6)
        # r90 布局重排：改为「左栈 / 右栈」两列——
        #   左列 = 脱敏策略 + 处理选项（都是「怎么处理」）
        #   右列 = 中文 NER + 实体类型（都是「识别什么」）
        # 原布局的问题：处理选项 7 个复选框各占整行（右侧大片留白）、
        # 脱敏策略仅 2 行却与 6 行的 NER 框并排（下半留白）、
        # 实体类型横跨两列把左栏拉宽。现按语义分栈 + 内部网格化。
        cfg_layout.addWidget(self._build_strategy_box(), 0, 0)
        cfg_layout.addWidget(self._build_ner_box(), 0, 1)
        # r166：选项框横跨两列（原只占左列，与右列 NER 并排时两列宽度相加
        # 直接撑爆水平视口 —— 本机 offscreen 实测内容最小宽 868 > 视口 692，
        # 触发水平滚动条）。改为整行铺满后，并排行只剩「策略|NER」(582)，
        # 选项/类型各自占满整行，内容最小宽降到约 692（展开态），彻底无水平条。
        cfg_layout.addWidget(self._build_options_box(), 1, 0, 1, 2)
        # 实体类型（22 项）横跨两列放最后一行：半栏宽度下 3 列需 8 行
        # 会被裁掉底部（截图证实），整行 6 列只需 4 行且标签不换行。
        cfg_layout.addWidget(self._build_types_box(), 2, 0, 1, 2)
        cfg_layout.setColumnStretch(0, 1)
        cfg_layout.setColumnStretch(1, 1)
        # 行权重：不给任何行拉伸 → 各行按内容高度紧凑排列，
        # 纵向余量全部留给滚动区顶部（首屏优先显示高频项）
        cfg_layout.setRowStretch(0, 0)
        cfg_layout.setRowStretch(1, 0)
        cfg_layout.setRowStretch(2, 0)
        scroll.setWidget(cfg_widget)
        # r90：QScrollArea 会自动把滚动位置对齐到焦点控件（密码框在 NER
        # 框靠下位置），导致设置区顶部（脱敏策略框）被裁掉看不见。
        # 布局完成后延迟归零，并清除初始焦点。
        QTimer.singleShot(0, self._reset_settings_scroll)

        split.addWidget(scroll)

        split.setStretchFactor(0, 0)   # 左栏固定宽度
        split.setStretchFactor(1, 1)   # 右栏弹性
        root.addWidget(split, 3)

        # 执行栏
        self.btn_run = QPushButton("开始脱敏")
        self.btn_run.setMinimumWidth(120)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setMinimumWidth(90)
        self.btn_cancel.setEnabled(False)
        self.btn_run.clicked.connect(self._run)
        self.btn_cancel.clicked.connect(self._cancel)
        hb = QHBoxLayout()
        hb.addWidget(self.btn_run)
        hb.addWidget(self.btn_cancel)
        hb.addStretch(1)
        root.addLayout(hb)

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setFormat("%p%")
        root.addWidget(self.progress)

        # r80：第二个进度条——单 PDF 的逐页进度（仅处理 PDF 时活动）
        # r90：默认隐藏（不处理 PDF 时它永远显示「空闲」，白占一行高度），
        # 仅在队列里确有 PDF 时才显示。
        self.page_progress = QProgressBar()
        self.page_progress.setTextVisible(True)
        self.page_progress.setFormat("PDF 逐页进度（空闲）")
        self.page_progress.setValue(0)
        self.page_progress.setVisible(False)
        root.addWidget(self.page_progress)

        # 处理小结（结果 / 回溯面板）
        self.summary_box = QGroupBox("处理小结")
        sv = QVBoxLayout(self.summary_box)
        self.summary = QLabel("尚未处理。完成后这里显示本次脱敏的汇总与映射表位置。")
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("color:#5b6b7f;font-size:11px;")
        sv.addWidget(self.summary)
        self.summary_box.setFixedHeight(82)
        root.addWidget(self.summary_box)

        # 日志
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        self.log.setMinimumHeight(0)
        self.log.setMaximumHeight(150)
        # r90：原先 stretch=1 让日志区吃掉全部垂直余量（截图里日志区
        # 占 1/4 高度却完全空白，配置区被压扁）。改为**默认收起**：
        # 运行前日志无内容 → 高度 0，把纵向空间全留给配置区；
        # 开始脱敏时自动展开。
        self.log.setVisible(False)
        root.addWidget(self.log, 0)

        return w

    # ------------------------------------------------------------ 配置分组

    def _reset_settings_scroll(self) -> None:
        """把设置区滚动位置归零并清除初始焦点（r90）。

        QScrollArea 会自动滚动到焦点控件——密码框位于 NER 框下部，于是
        设置区顶部（脱敏策略框）被裁掉，用户第一眼看不到「策略」选择。
        此处归零滚动位置，并把焦点交回窗口本身。
        """
        scroll = getattr(self, "_cfg_scroll", None)
        if scroll is not None:
            bar = scroll.verticalScrollBar()
            bar.setValue(0)
            scroll.setFocusPolicy(Qt.NoFocus)
        self.setFocus(Qt.OtherFocusReason)

    def _build_strategy_box(self) -> QGroupBox:
        """脱敏策略（r107：下拉改平铺单选）。

        原 QComboBox 只显示一行，其余三个选项被藏在折叠列表里（用户反馈
        不知道还有「公示隐名」等选项）；改为平铺单选按钮后四个策略一次
        可见、点选即切。遮罩字符只在「等长遮罩」下生效 → 联动禁用，
        避免用户看到永远不生效的输入框。
        """
        g = QGroupBox("脱敏策略")
        f = QFormLayout(g)
        self._strategy_data = {}
        self._strategy_buttons = QButtonGroup(self)
        self._strategy_buttons.setExclusive(True)
        for label, data in (
            ("假名替换（全案一致，可还原）", "pseudonym"),
            ("等长遮罩（保留版式，不可还原）", "mask"),
            # r109：原标签「按类型分别配置」意义不明——实际是固定混合策略
            # （姓名/机构/地址类→假名，证号/账号类→遮罩），改写明实际效果。
            ("混合脱敏（姓名假名 / 证件号遮罩）", "per_type"),
            # r92：公示隐名（保留姓氏 + 某）。默认仍是 pseudonym，绝不改默认。
            ("公示隐名（保留姓氏＋某，不可还原）", "surname"),
        ):
            rb = QRadioButton(label)
            if data == "pseudonym":
                rb.setChecked(True)
            self._strategy_data[rb] = data
            self._strategy_buttons.addButton(rb)
            f.addRow(rb)
        g.setToolTip(
            "假名替换＝去标识化，可凭映射表还原；等长遮罩不可逆但未做匿名化评价；"
            "公示隐名＝保留姓氏、其余逐字替换为「某」，同姓不同名会合并，不可还原。\n"
            "三者都不是《个人信息保护法》意义上的匿名化，对外公示前须人工复核，"
            "并另行处理肖像与印章。")
        self.ed_mask_char = QLineEdit("＊")
        self.ed_mask_char.setMaximumWidth(60)
        # r90 起：遮罩字符单独一行（策略平铺后不再与下拉挤同一行）
        row_mask = QHBoxLayout()
        row_mask.addWidget(QLabel("遮罩字符："))
        row_mask.addWidget(self.ed_mask_char)
        row_mask.addStretch(1)
        f.addRow(row_mask)
        # 联动：非 mask 策略时禁用遮罩字符输入
        self._strategy_buttons.buttonToggled.connect(self._sync_mask_enabled)
        self._sync_mask_enabled()
        return g

    def _strategy_value(self) -> str:
        """当前选中的脱敏策略（r107：平铺单选按钮组的取值，默认兜底假名）。"""
        btn = self._strategy_buttons.checkedButton()
        if btn is None:
            return "pseudonym"
        return self._strategy_data.get(btn, "pseudonym")

    def _sync_mask_enabled(self, *args) -> None:
        """仅「等长遮罩」策略下允许编辑遮罩字符（r90）。"""
        try:
            is_mask = self._strategy_value() == "mask"
        except Exception:
            is_mask = False
        self.ed_mask_char.setEnabled(is_mask)
        self.ed_mask_char.setToolTip(
            "" if is_mask else "仅「等长遮罩」策略使用遮罩字符")

    def _build_options_box(self) -> QGroupBox:
        """处理选项（r90 重排）。

        原实现把 7 个复选框各用 addRow 放一整行 → 每个复选框右侧都是
        大片空白，而 PDF 的两项参数又孤零零挂在下面。现改为：
          · 复选框排成 2 列网格（占满宽度、无空档）
          · PDF 相关项独立子分组（只在处理 PDF 时才有意义）
        """
        g = QGroupBox("处理选项")
        outer = QVBoxLayout(g)
        # r95：新增肖像处理下拉后，把分组间距从 8 压到 6，配合网格 4→2
        # 抵消新增一行，守住 r90 的零滚动布局（量化验证见收口报告）。
        # r138：再压到 4，给「实体类型」展开态多留约 4px 纵向余量。
        outer.setSpacing(4)
        self.ck_recursive = QCheckBox("递归子目录")
        self.ck_recursive.setChecked(True)
        self.ck_ocr = QCheckBox("启用 OCR（扫描件/图片）")
        self.ck_ocr.setChecked(True)
        self.ck_meta = QCheckBox("清理文档属性（作者等）")
        self.ck_meta.setChecked(True)
        self.ck_com = QCheckBox("doc 走本机 WPS/Word 转换")
        # r90：三个格式开关统一为**正向表述**「处理 X 文件」且**默认全勾选**。
        # 原实现是反向的「忽略图片 / 忽略 PDF / 忽略 OFD（默认处理）」——
        # 最后一条的说明文字（默认处理）与开关语义（勾选=忽略）自相矛盾，
        # 用户无法从界面判断当前到底处理不处理。改为正向表述后：
        # 勾选=处理，一眼可知，且默认三个格式全部处理。
        self.ck_process_images = QCheckBox("处理图片文件（照片/扫描图）")
        self.ck_process_images.setChecked(True)
        self.ck_process_images.setToolTip("取消勾选则跳过所有图片文件（不脱敏）")
        self.ck_process_pdf = QCheckBox("处理 PDF 文件")
        self.ck_process_pdf.setChecked(True)
        self.ck_process_pdf.setToolTip("取消勾选则跳过所有 PDF 文件")
        self.ck_process_ofd = QCheckBox("处理 OFD 文件（版式文档/电子公文）")
        self.ck_process_ofd.setChecked(True)
        self.ck_process_ofd.setToolTip(
            "OFD（GB/T 33190-2016）按等长假名替换，版式与坐标不变；"
            "取消勾选则跳过")
        # r92 P1：只检测 + 计数，不改动图像；放在所有 OCR 早退分支之前。
        # r125：网格行号改为按控件数动态推导，不再依赖「恰好补齐某一行」。
        self.ck_detect_seals = QCheckBox("报告疑似印章区域（只提示）")
        self.ck_detect_seals.setToolTip(
            "检测图片中疑似红色印章区域并计数，只写入报告、不改动图像；"
            "默认关闭。人脸处理是下方独立选项。")
        # r119/r125：扫描型 PDF 附带 OCR 文字版（默认关）。r125 起与独立图片
        # 彻底拆开——案卷图片多为证据材料，不需要逐张转文字。
        self.ck_ocr_sidecar = QCheckBox("扫描型 PDF 附带 OCR 文字版")
        self.ck_ocr_sidecar.setChecked(False)
        self.ck_ocr_sidecar.setToolTip(
            "扫描页脱敏稿是位图、不可检索；勾选后在脱敏稿旁再输出一个"
            "_脱敏_OCR.txt（OCR 识别文本，已按同一批脱敏结果处理），"
            "便于检索与摘录。写盘前会检查原文残留，发现高置信残留则不产出。"
            "默认关闭；文字页本身有文本层不重复导出。"
            "本开关只作用于扫描型 PDF，不影响独立图片。")
        # r125：独立图片的 OCR 文字版单独一个开关，默认关，与上面互不联动。
        self.ck_ocr_sidecar_images = QCheckBox("独立图片附带 OCR 文字版")
        self.ck_ocr_sidecar_images.setChecked(False)
        self.ck_ocr_sidecar_images.setToolTip(
            "案卷里的图片多为证据材料，一般不需要转成可检索文字；文字版是"
            "纯文本，多一份副本就多一份暴露面，故默认关闭。仅在确需检索"
            "图片上的文字时勾选。与「扫描型 PDF」开关互相独立。")
        # r140：GUI 的材料路由由「复选框」改为单下拉，同时表达三种状态
        # （关闭 / 自动判定 / 手动指定 27 类跨行业模板）。r138 修好零滚动条后
        # 展开态垂直余量只有 24px、offscreen 水平余量只有 8px，新增一行下拉
        # 必然把两根滚动条撑回来；替换同格复选框既不增加行数，也不增加控件数。
        self.cb_material_profile = QComboBox()
        # 与 r138 两个长下拉同口径：按最小内容长度算 minimumSizeHint，
        # 否则 27 个模板里最长的标签会把整列撑宽、触发水平滚动条。
        self.cb_material_profile.setMinimumContentsLength(16)
        self.cb_material_profile.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cb_material_profile.addItem("关闭材料路由（默认）", "")
        self.cb_material_profile.addItem("自动判定（按文件名）", "__AUTO__")
        from . import material as _material

        for _sector in _material.sectors():
            self.cb_material_profile.insertSeparator(
                self.cb_material_profile.count())
            for _p in _material.list_profiles():
                if _p.sector != _sector:
                    continue
                _idx = self.cb_material_profile.count()
                self.cb_material_profile.addItem(
                    f"{_sector}｜{_p.label}", _p.key)
                self.cb_material_profile.setItemData(
                    _idx,
                    f"行业：{_sector}\n建议人工复核：{'、'.join(_p.focus[:3])}\n"
                    f"依据：{_p.basis}",
                    Qt.ToolTipRole,
                )
        self.cb_material_profile.setToolTip(
            "关闭=不启用材料路由（默认，产物与既有链路逐字节一致）；"
            "自动判定=按文件名套用 27 类跨行业模板；选具体模板=整批强制套用该类策略。\n"
            "模板只额外启用可选实体，绝不关闭任何默认脱敏类型（只增不减）。\n"
            "报告备注写明行业、建议人工复核字段与依据；复核项不保证自动覆盖。")
        # r136：金额 / 日期公式变形（用户拍板「全文同公式保比例」）。
        self.ck_formula_transform = QCheckBox("金额/日期公式变形（同公式保比例）")
        self.ck_formula_transform.setChecked(False)
        self.ck_formula_transform.setToolTip(
            "同一案卷内所有金额共用同一系数、所有普通日期共用同一整年平移量，"
            "保留金额比例与时间线间隔，便于脱敏后核对案情。开启后自动识别"
            "金额与日期；替换串严格等长，按原文精度四舍五入。"
            "与身份证联动的出生日期仍按既有规则保持身份一致。默认关闭。")
        # r95：肖像处理用三态下拉而非复选框——mask 会不可逆涂黑，
        # 误勾一次就可能毁掉正文，下拉能明确表达「选了哪种」。
        self.cb_face_mode = QComboBox()
        # r138：QComboBox 默认按**最长下拉项**算 minimumSizeHint（实测
        # 270px），单这一项就把左列撑宽。限制最小内容长度后文案仍完整
        # 显示，只在极窄窗口才省略，布局得以压缩。
        self.cb_face_mode.setMinimumContentsLength(16)
        self.cb_face_mode.addItem("关闭（默认，不检测人脸）", "off")
        self.cb_face_mode.addItem("只报告疑似人脸区域（不改图）", "report")
        self.cb_face_mode.addItem("报告并像素级涂黑（不可逆，可能盖住正文）", "mask")
        self.cb_face_mode.setToolTip(
            "随包 YuNet 模型（MIT，232KB），只检测人脸位置、不做身份识别，"
            "运行不联网。\n检测结果是「疑似」：可能漏检也可能误报，"
            "「0 处」不等于没有肖像；涂黑不可逆且可能盖住正文，"
            "对外公示前必须人工逐页复核。")

        grid = QGridLayout()
        # r138：两列复选框间距 14→10，再让出 4px，离屏/高分屏字体度量
        # 差异下也不触发水平滚动条。
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)
        checks = (self.ck_recursive, self.ck_ocr, self.ck_meta, self.ck_com,
                  self.ck_process_images, self.ck_process_pdf, self.ck_process_ofd,
                  self.ck_detect_seals, self.ck_ocr_sidecar,
                  self.ck_ocr_sidecar_images, self.cb_material_profile,
                  self.ck_formula_transform)
        for i, c in enumerate(checks):
            grid.addWidget(c, i // 2, i % 2)
        # r125：肖像行放到复选框之后的下一行，行号按控件数推导。此前硬编码
        # 为 4，r121 增加复选框后与末行两个控件同格重叠，这里一并修正。
        face_row = QHBoxLayout()
        face_row.addWidget(QLabel("肖像处理："))
        face_row.addWidget(self.cb_face_mode, 1)
        grid.addLayout(face_row, (len(checks) + 1) // 2, 0, 1, 2)
        outer.addLayout(grid)

        # PDF 子分组：与常规项分离，避免「跳过 PDF」和「PDF 模式」并列
        # 造成误解（都跳过 PDF 了还配 PDF 模式，是矛盾的两个选项）
        # r90：去掉 GroupBox 外框（只留一行内容），省掉标题与边框约 22px
        g_pdf = QWidget()
        f = QFormLayout(g_pdf)
        f.setContentsMargins(0, 0, 0, 0)
        self.cb_pdf_mode = QComboBox()
        self.cb_pdf_mode.addItem("真清洗（删除原文本指令并重绘）", "clean")
        self.cb_pdf_mode.addItem("整页光栅化（最彻底、不可编辑）", "raster")
        self.cb_pdf_mode.addItem("仅覆盖层（保留底层文本）", "overlay")
        # r73：默认自动，按物理内存选 DPI（8GB 机 180/16GB 机 200/32GB+ 机 240）；
        # 用户自填 >0 时视为手动覆盖。
        self.sp_pdf_dpi = QSpinBox()
        self.sp_pdf_dpi.setRange(0, 600)
        self.sp_pdf_dpi.setValue(0)
        self.sp_pdf_dpi.setSpecialValueText("自动（按内存）")
        # r90：模式与 DPI 同一行横排（原先上下两行 → 多占一行高度）
        row_pdf = QHBoxLayout()
        lb_pdf = QLabel("PDF 方式：")
        lb_pdf.setStyleSheet("color:#5b6b7f;font-size:11px;")
        row_pdf.addWidget(lb_pdf)
        row_pdf.addWidget(self.cb_pdf_mode, 1)
        row_pdf.addWidget(QLabel("DPI："))
        row_pdf.addWidget(self.sp_pdf_dpi)
        f.addRow(row_pdf)
        outer.addWidget(g_pdf)
        return g

    def _build_ner_box(self) -> QGroupBox:
        """NER 模式选择（r332 重构为四档）。

        ONNX（许可链条不清晰 + 实测零增益）与 THULAC（商用许可冲突）已移除，
        只剩两级后端：词典（零依赖）与 jieba 分词（MIT，纯本地）。
        auto 按可用提交额度在两者间选择；旧配置里的 fast/full/onnx/thulac
        由 get_ner 自动映射到 jieba，不报错。
        """
        g = QGroupBox("中文 NER（命名实体识别）")
        f = QFormLayout(g)
        self.cb_ner = QComboBox()
        # r138：限制最小内容长度，避免最长档位把右列撑宽触发水平滚动条。
        self.cb_ner.setMinimumContentsLength(18)
        self.cb_ner.addItem("自适应（按本机性能自动选，推荐）", "auto")
        self.cb_ner.addItem("仅内置词典（零依赖，常驻最小）", "dict")
        self.cb_ner.addItem("词典+jieba 分词（MIT，纯本地，识别更稳）", "jieba")
        self.cb_ner.addItem("关闭 NER（只跑规则层）", "off")
        f.addRow("模式：", self.cb_ner)
        self.ed_officers = QLineEdit()
        # r109：写明多个名字的连接方式（英文逗号分隔），消除歧义。
        self.ed_officers.setPlaceholderText("多个名字用英文逗号分隔，例：张伟，李 明")
        # r109：白名单由逗号文本框改为「豁免词库…」按钮 + 对话框，
        # 与黑名单（强制脱敏词库）风格统一；词库文件豁免词库.txt。
        self.btn_whitelist = QPushButton("豁免词库…")
        self.btn_whitelist.setToolTip(
            "维护「不脱敏」的词（本地纯文本文件，离线）。\n"
            "命中这些词的候选会被整体放行；强制脱敏词库的命中优先于白名单。")
        self.btn_whitelist.clicked.connect(self._open_whitelist)
        # r90：执法人员与词库按钮同一行（原先上下两行 → 省一行高度）
        # r107：行尾追加「强制脱敏词库」按钮（对话框编辑，不加表单行，
        # 保 r90 零滚动布局不变）。
        row_ner = QHBoxLayout()
        row_ner.addWidget(QLabel("执法人员："))
        row_ner.addWidget(self.ed_officers, 1)
        row_ner.addWidget(self.btn_whitelist)
        self.btn_blacklist = QPushButton("强制脱敏词库…")
        self.btn_blacklist.setToolTip(
            "维护「必须脱敏」的词（本地纯文本文件，离线）。\n"
            "识别器漏掉的词会被强制遮罩；命中优先于白名单豁免。\n"
            "默认只给注释示例，删掉行首 # 才生效。")
        self.btn_blacklist.clicked.connect(self._open_blacklist)
        row_ner.addWidget(self.btn_blacklist)
        # r328 / Z-0043：高级选项入口塞进同一行（零新增常驻行），点开才弹
        # 对话框承载 8 个原本只能改 config.json 的脱敏质量/安全开关。
        self.btn_advanced = QPushButton("高级选项…")
        self.btn_advanced.setToolTip(
            "脱敏质量与安全增强开关，以及复核双阈值。默认与本版本默认值一致，"
            "未调整时产物逐字节不变。")
        self.btn_advanced.clicked.connect(self._open_advanced)
        row_ner.addWidget(self.btn_advanced)
        f.addRow(row_ner)
        # r93：新开关塞进原本「映射表密码」那一行，表单行数不变，
        # r90 的零滚动布局（配置区 376px / 视口 389px）不受影响。
        self.ck_write_mapping = QCheckBox("生成映射表（可还原）")
        self.ck_write_mapping.setToolTip(
            "默认关闭：不落盘映射表，报告也不写「原文 -> 替换值」节选，"
            "产物不可还原，还原页与原文残留审计无凭据。\n"
            "需要内部核对或还原时勾选；映射表与报告均含真实敏感信息，"
            "须本机妥善保管、不得随脱敏稿外发。")
        self.ed_password = QLineEdit()
        self.ed_password.setEchoMode(QLineEdit.Password)
        self.ed_password.setMaximumWidth(160)
        self.ed_password.setEnabled(False)
        row_map = QHBoxLayout()
        row_map.addWidget(self.ck_write_mapping)
        row_map.addWidget(QLabel("密码："))
        row_map.addWidget(self.ed_password, 1)
        f.addRow(row_map)
        self.ck_write_mapping.toggled.connect(self.ed_password.setEnabled)
        # r90：本机能力探测结果移到**框底说明区**（原为独立表单行，
        # 长文本会把表单撑高并挤压右侧控件宽度）。
        self.lb_ner_hint = QLabel("")
        self.lb_ner_hint.setWordWrap(True)
        self.lb_ner_hint.setStyleSheet("color:#555;font-size:11px;")
        self.lb_ner_hint.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        hint_box = QVBoxLayout()
        hint_box.setContentsMargins(0, 4, 0, 0)
        hint_box.addWidget(self.lb_ner_hint)
        f.addRow(hint_box)
        QTimer.singleShot(0, self._refresh_ner_hint)
        return g

    def _refresh_ner_hint(self) -> None:
        """显示本机能力探测结果与自适应档的选择。"""
        try:
            from .capability import probe_machine
            p = probe_machine()
            combo, reason = p.recommend()
            self.lb_ner_hint.setText(
                "额度 %dMB ｜ CPU %s ｜ 自适应将选「%s」｜ 建议并发 %d"
                % (p.avail_commit_mib, p.cpu.label,
                   "仅词典" if combo == "dict" else "词典+jieba 分词",
                   p.recommend_workers()))
            self.lb_ner_hint.setToolTip(reason)
        except Exception as exc:
            self.lb_ner_hint.setText("（能力探测失败：%s）" % str(exc)[:60])

    # ------------------------------------------------------------ 剪贴板脱敏
    # r158+：纯文本「剪贴板 → 脱敏 → 弹窗展示 + 自动回写剪贴板」闭环。
    # 与文件脱敏的区别（必须明确告知用户）：零落盘、不生成映射表 → 不可还原；
    # 纯文本路径天然保版式（仅替换命中实体，换行/缩进/空格原样保留）。

    def _redact_clipboard_text(self, raw: str, engine=None, mapping=None) -> "tuple[str, int]":
        """内存内纯文本脱敏（零落盘、保版式），与 txt_handler.redact_text 同构。
        复用 GUI 当前配置（_config_from_ui），保证与文件脱敏口径一致。
        返回 (脱敏后文本, 替换处数)。engine/mapping 可外部传入以复用资源。
        """
        from .formats.txt_handler import redact_text_in_memory
        from .mapping import MappingStore
        from . import ner as _ner
        from .engine import RedactionEngine

        if engine is None or mapping is None:
            cfg = self._config_from_ui()
            # 强制脱敏词库（与文件脱敏一致）
            try:
                from . import wordlist
                cfg.blacklist = wordlist.load(wordlist.default_path())
            except OSError:
                cfg.blacklist = []
            mapping = MappingStore(cfg.password)
            ner_inst = _ner.get_ner(cfg.use_ner, logger=self._log)
            engine = RedactionEngine(cfg, ner=ner_inst, logger=self._log, formula_seed="")
        return redact_text_in_memory(raw, engine, mapping)

    def _open_clipboard_dialog(self) -> None:
        """剪贴板脱敏对话框：读取剪贴板（HTML/RTF/纯文本）→ 脱敏 → 展示 + 自动回写。

        保版式：剪贴板若携带 HTML/RTF 富格式（Word/PDF 复制常带），则只脱敏文本节点 /
        文本跑并原样写回富格式，表格、加粗等版式保留；仅含纯文本时走纯文本通道。
        不可还原：零落盘、不生成映射表。
        """
        from .formats.rich_text import redact_rich_html, redact_rich_rtf, _tokenize_rtf
        from . import ner as _ner
        from .mapping import MappingStore
        from .engine import RedactionEngine

        dlg = QDialog(self)
        dlg.setWindowTitle("剪贴板脱敏（富格式保版式 · 不落盘 · 不可还原）")
        dlg.resize(680, 560)
        v = QVBoxLayout(dlg)

        hint = QLabel(
            "读取剪贴板后点「脱敏」：结果展示于下方并自动写回剪贴板。\n"
            "· 保版式：若剪贴板含 Word/PDF 复制来的 HTML/RTF 富格式（表格、加粗等），"
            "将只脱敏文字、原样保留版式回写；仅含纯文本时按纯文本处理。\n"
            "· 不落盘、不生成映射表 —— 脱敏稿不可还原，请确认无误再粘贴敏感内容。\n"
            "· 限制：无硬性字数上限（受内存限制）；启用「中文 NER」时超长文本会变慢，单次建议 ≤ 200 KB。\n"
            "· 富格式来源以剪贴板原始内容为准；如需手改文字，请先清空后粘贴为纯文本。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#5b6b7f;font-size:11px;")
        v.addWidget(hint)

        src_lbl = QLabel("来源：纯文本")
        v.addWidget(src_lbl)
        v.addWidget(QLabel("输入（可从剪贴板粘贴，或点「读取剪贴板」；富格式来源只读展示）"))
        te_in = QPlainTextEdit()
        te_in.setMinimumHeight(150)
        te_in.setPlainText(QApplication.clipboard().text() or "")
        v.addWidget(te_in, 1)

        hb = QHBoxLayout()
        b_read = QPushButton("读取剪贴板")
        b_redact = QPushButton("脱敏")
        hb.addStretch(1)
        hb.addWidget(b_read)
        hb.addWidget(b_redact)
        v.addLayout(hb)

        v.addWidget(QLabel("脱敏结果（已自动复制到剪贴板；不可还原，请自行留存）"))
        te_out = QPlainTextEdit()
        te_out.setMinimumHeight(150)
        te_out.setReadOnly(True)
        v.addWidget(te_out, 1)

        status = QLabel("")
        status.setStyleSheet("color:#2e7d32;font-size:11px;")
        v.addWidget(status)

        # 当前剪贴板富格式来源（读取时设置；None 表示走纯文本）
        clip_state = {"html": None, "rtf": None}
        # 复用一次引擎资源（与文件脱敏口径一致）
        cfg = self._config_from_ui()
        try:
            from . import wordlist
            cfg.blacklist = wordlist.load(wordlist.default_path())
        except OSError:
            cfg.blacklist = []
        mapping = MappingStore(cfg.password)
        ner_inst = _ner.get_ner(cfg.use_ner, logger=self._log)
        engine = RedactionEngine(cfg, ner=ner_inst, logger=self._log, formula_seed="")

        def read_clipboard() -> None:
            clip_state["html"] = None
            clip_state["rtf"] = None
            md = QApplication.clipboard().mimeData()
            if md is None:
                te_in.setPlainText(QApplication.clipboard().text() or "")
                src_lbl.setText("来源：纯文本")
                return
            if md.hasHtml():
                clip_state["html"] = md.html()
                te_in.setPlainText(self._html_to_text(clip_state["html"]))
                src_lbl.setText("来源：HTML 富文本（脱敏后按原版式回写）")
            elif md.hasFormat("application/rtf") or md.hasFormat("text/rtf"):
                raw_rtf = bytes(md.data("application/rtf") or md.data("text/rtf") or b"")
                clip_state["rtf"] = raw_rtf
                segs, _ = _tokenize_rtf(raw_rtf.decode("utf-8", "ignore"))
                te_in.setPlainText("".join(c for t, c in segs if t))
                src_lbl.setText("来源：RTF 富文本（脱敏后按原版式回写）")
            else:
                te_in.setPlainText(md.text() or "")
                src_lbl.setText("来源：纯文本")

        def do_redact() -> None:
            try:
                if clip_state["html"] is not None:
                    out_html, out_plain, count = redact_rich_html(
                        clip_state["html"], engine, mapping)
                    md = QMimeData()
                    md.setHtml(out_html)
                    md.setText(out_plain)
                    QApplication.clipboard().setMimeData(md)
                    te_out.setPlainText(out_plain)
                    result, kind = out_plain, "HTML"
                elif clip_state["rtf"] is not None:
                    out_rtf, out_plain, count = redact_rich_rtf(
                        clip_state["rtf"].decode("utf-8", "ignore"), engine, mapping)
                    md = QMimeData()
                    md.setData("application/rtf", out_rtf.encode("utf-8", "ignore"))
                    md.setText(out_plain)
                    QApplication.clipboard().setMimeData(md)
                    te_out.setPlainText(out_plain)
                    result, kind = out_plain, "RTF"
                else:
                    raw = te_in.toPlainText()
                    if not raw.strip():
                        status.setText("输入为空，无需脱敏。")
                        status.setStyleSheet("color:#b26a00;font-size:11px;")
                        return
                    result, count = self._redact_clipboard_text(raw, engine, mapping)
                    QApplication.clipboard().setText(result)
                    te_out.setPlainText(result)
                    kind = "纯文本"
            except (RuntimeError, ValueError, MemoryError) as exc:
                status.setText(f"脱敏失败：{exc}")
                status.setStyleSheet("color:#c62828;font-size:11px;")
                self._log(f"剪贴板脱敏失败：{exc!r}")
                return
            size_kb = len(result.encode("utf-8", "ignore")) / 1024.0
            status.setText(
                f"已脱敏并复制到剪贴板（{kind}）：替换 {count} 处，结果约 {size_kb:.1f} KB。"
                f"注意：本次未生成映射表，脱敏稿不可还原。")
            status.setStyleSheet("color:#2e7d32;font-size:11px;")

        b_read.clicked.connect(read_clipboard)
        b_redact.clicked.connect(do_redact)
        dlg.exec_()

    @staticmethod
    def _html_to_text(html_src: str) -> str:
        """粗略提取 HTML 可见文本（仅用于输入框展示，非脱敏依据）。"""
        import re
        import html as _h
        txt = re.sub(r"<!--.*?-->", "", html_src, flags=re.S)
        txt = re.sub(r"<[^>]+>", "", txt)
        return _h.unescape(txt).strip()

    def _log(self, msg: str) -> None:
        self.log.append(msg)

    # ------------------------------------------------------------ 构建配置

    def _config_from_ui(self) -> RedactConfig:
        cfg = RedactConfig()
        cfg.strategy = self._strategy_value()
        cfg.mask_char = (self.ed_mask_char.text() or "＊").strip()[:1] or "＊"
        cfg.recursive = self.ck_recursive.isChecked()
        cfg.use_ocr = self.ck_ocr.isChecked()
        cfg.clean_metadata = self.ck_meta.isChecked()
        cfg.pdf_mode = self.cb_pdf_mode.currentData() or "clean"
        # 0 表示自动（r73：按物理内存在 redact_pdf 选取 180/200/240），>0 手动覆盖
        cfg.pdf_dpi = self.sp_pdf_dpi.value() or None
        cfg.use_com = self.ck_com.isChecked()
        # r90：GUI 用正向开关「处理 X 文件」，勾选=处理；
        # 内部字段仍是 skip_*（默认 False = 处理）。
        cfg.skip_images = not self.ck_process_images.isChecked()
        cfg.skip_pdf = not self.ck_process_pdf.isChecked()
        cfg.skip_ofd = not self.ck_process_ofd.isChecked()
        cfg.detect_seals = self.ck_detect_seals.isChecked()
        cfg.ocr_sidecar = self.ck_ocr_sidecar.isChecked()          # 扫描型 PDF
        cfg.ocr_sidecar_images = self.ck_ocr_sidecar_images.isChecked()  # 独立图片
        # r140：单下拉三态 → material_routing / material_profile 两个字段。
        # 选「自动判定」或具体模板都会隐含开启路由，关闭则两者归零。
        _mprofile = str(self.cb_material_profile.currentData() or "")
        if _mprofile not in ("", "__AUTO__"):
            from . import material as _material

            if _mprofile not in _material.PROFILES:
                _mprofile = ""  # 非法 key 回退关闭，绝不传到 pipeline
        cfg.material_routing = _mprofile != ""
        cfg.material_profile = "" if _mprofile == "__AUTO__" else _mprofile
        cfg.formula_transform = self.ck_formula_transform.isChecked()
        cfg.face_mode = self.cb_face_mode.currentData() or "off"
        cfg.write_mapping = self.ck_write_mapping.isChecked()
        cfg.use_ner = self.cb_ner.currentData() or "auto"
        # r328 / Z-0043：高级选项对话框状态（未调整时全部 = RedactConfig 默认值）
        cfg.overlap_trim = bool(self._advanced["overlap_trim"])
        cfg.merge_same_type = bool(self._advanced["merge_same_type"])
        cfg.strip_active_content = bool(self._advanced["strip_active_content"])
        cfg.verify_output = bool(self._advanced["verify_output"])
        cfg.context_enhance = bool(self._advanced["context_enhance"])
        cfg.pdf_rasterize_scan = bool(self._advanced["pdf_rasterize_scan"])
        cfg.low_conf_threshold = float(self._advanced["low_conf_threshold"])
        cfg.drop_line = float(self._advanced["drop_line"])
        # 实体类型：勾选集合即 cfg.enabled（全不勾 = 不脱敏任何类型）
        cfg.enabled = [t for t, ck in self.ck_types.items() if ck.isChecked()]
        cfg.officer_names = [x.strip() for x in self.ed_officers.text().split(",") if x.strip()]
        # r109：白名单由逗号文本框改为词库文件（豁免词库.txt），与黑名单统一；
        # 文件不存在 = 空白名单（零行为）。 Officers 仍用逗号分隔的文本框。
        from . import wordlist

        try:
            cfg.whitelist = wordlist.load(
                wordlist.default_path(wordlist.WHITELIST_FILENAME))
        except OSError:
            cfg.whitelist = []
        cfg.password = self.ed_password.text()
        if cfg.strategy == "per_type":
            cfg.per_type_strategy = {
                "PERSON": "pseudonym",
                "OFFICER_NAME": "pseudonym",
                "ORG": "pseudonym",
                "ADDRESS": "pseudonym",
                "ID_CARD": "mask",
                "OFFICER_ID": "mask",
                "PHONE": "mask",
                "BANK_CARD": "mask",
                "USCC": "mask",
                "CASE_NO": "mask",
                "PLATE": "mask",
                "EMAIL": "mask",
            }
        return cfg

    # ------------------------------------------------------------ 执行

    def _run(self) -> None:
        if self._worker is not None:
            return
        inputs = [self.list_widget.item(i).text() for i in range(self.list_widget.count())]
        if not inputs:
            QMessageBox.information(self, "提示", "请先拖入或选择要脱敏的文件/文件夹")
            return
        cfg = self._config_from_ui()
        # r107：从词库文件加载强制脱敏词（对话框维护的持久文件；默认无文件=空）。
        try:
            from . import wordlist

            cfg.blacklist = wordlist.load(wordlist.default_path())
        except OSError as exc:
            self._log(f"强制脱敏词库读取失败，已按空词库继续：{exc}")
        self.btn_run.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.log.clear()
        self.progress.setValue(0)
        self.page_progress.setValue(0)
        self.page_progress.setFormat("PDF 逐页进度（处理 PDF 时激活）")

        # r178：大批量走短生命周期子进程分片（直击 r171 根因）；小批量仍进程内
        # pipeline.run（字节级产物逐字节不变）。GUI 是 windowed exe，分片子进程
        # 必须改用同目录 console 兄弟 exe（不动脱敏_CLI.exe），否则 stdout→devnull
        # 会让看门狗/进度心跳失效。
        from pathlib import Path as _P
        import sys as _sys
        import tempfile as _tempfile
        from .batch_runner import (
            should_shard, run_sharded, ShardedReport, cleanup_batch_dir,
        )

        use_shard = should_shard(inputs,
                                 getattr(cfg, "batch_shard_threshold", 100),
                                 getattr(cfg, "batch_shard_size_mb", 1024.0))
        override_exe = None
        if use_shard:
            frozen = getattr(_sys, "frozen", False) and hasattr(_sys, "_MEIPASS")
            if frozen:
                cli_exe = _P(_sys.executable).with_name("不动脱敏_CLI.exe")
                if cli_exe.exists():
                    override_exe = str(cli_exe)
                else:
                    # 无 console 兄弟 exe：退化为进程内处理，避免 windowed 子进程
                    # 看门狗失效导致卡死无反馈。
                    use_shard = False
            # 源码态：子进程走 -m redact.cli，stdout 正常，无需 override_exe。
            # r265：批次目录按「进程号 + 毫秒时间戳」唯一化。原固定 acala_batch
            # 目录会被多实例共用、状态文件互相覆盖；该目录下落的配置 JSON 含
            # 输入输出路径与 officers 黑名单等配置，批次结束即整目录清理（见下面
            # fn 的 finally），不在系统临时目录长期残留。
            cfg_json_dir = (_P(_tempfile.gettempdir()) / "acala_batch"
                            / f"run_{os.getpid()}_{int(time.time() * 1000)}")
        else:
            cfg_json_dir = None

        def fn(log, progress, cancel, page_progress=None):
            if use_shard:
                try:
                    summary = run_sharded(
                        inputs, cfg, log=log, progress=progress, cancel=cancel,
                        recursive=getattr(cfg, "recursive", True),
                        override_exe=override_exe,
                        cfg_json_dir=cfg_json_dir,
                    )
                finally:
                    # r265：子进程已全部结束（正常完成、取消或异常均会到这里），
                    # 立即删除本批次临时目录，避免配置与路径信息残留。
                    cleanup_batch_dir(cfg_json_dir)
                return ShardedReport(
                    done=summary["done"], hold=summary["hold"],
                    skipped=summary["skipped"],
                    replaced_total=summary["replaced_total"],
                    ok_count=summary["ok_count"],
                    mapping_files=summary["mapping_files"],
                    elapsed=summary.get("elapsed", 0.0),
                    write_mapping=cfg.write_mapping,
                )
            return pipeline.run(inputs, cfg, log=log, progress=progress,
                               cancel=cancel, page_progress_callback=page_progress)

        self._worker = Worker(fn)
        self._worker.logLine.connect(self._log)
        self._worker.progress.connect(self._on_progress)
        self._worker.pageProgress.connect(self._on_page_progress)
        self._worker.finishedWith.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._run_start = time.time()
        self._worker.start()

    def _cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self.btn_cancel.setEnabled(False)
            # r111：取消语义升级为「撤回未开始 + 尽快中断运行中」。
            # 未开始的文件直接撤回；运行中的 PDF 会在**当前页 OCR 完成后**
            # 中断（页边界，通常数秒）、不产出该文件；docx/图片等秒级类型
            # 在文件边界停止。不再无脑等整个文件跑完。
            self._log("已请求取消：未开始的文件已撤回；运行中的 PDF 将在当前页完成后中断（不产出）。")

    def _clear_list(self) -> None:
        """r85：清空列表的联动保护。

        脱敏运行中清空列表只清除控件内容——已提交到管线的任务仍会处理完
        （保证输出与映射表一致性，否则中途丢弃会产生半成品输出）。
        900 文件场景下用户因此误以为「取消/清空都无效」，这里给出明确
        二次确认与操作指引，避免困惑。
        """
        if self._worker is not None:
            ret = QMessageBox.question(
                self, "脱敏进行中",
                "脱敏正在运行。清空列表不会停止已提交的任务\n"
                "（为保证输出一致性，已开始的文件会处理完）。\n\n"
                "如需停止，请点「取消」，未开始的文件会被撤回。\n"
                "仍要清空列表吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if ret != QMessageBox.Yes:
                return
        self.list_widget.clear()

    def _on_progress(self, done: int, total: int, name: str) -> None:
        if total > 0:
            self.progress.setValue(int(done * 100 / total))
        _el = time.time() - getattr(self, "_run_start", time.time())
        self.progress.setFormat(f"{done}/{total}  {name}  · {_el:.1f}s")

    def _on_page_progress(self, done: int, total: int, note: str) -> None:
        """r80：单 PDF 的逐页进度（仅在处理含 PDF 的输入时活动）。"""
        if total > 0:
            self.page_progress.setMaximum(total)
            self.page_progress.setValue(done)
        # 备注若含 % 会破坏 QProgressBar 格式串，先转义为 %% 占位
        safe = (note or "").replace("%", "%%")
        self.page_progress.setFormat(f"PDF 逐页 {done}/{total} · {safe}")

    def _on_done(self, report) -> None:
        self._worker = None
        self.btn_run.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.progress.setValue(100)
        self.progress.setFormat("%p%")
        self.page_progress.setValue(self.page_progress.maximum())
        self.page_progress.setFormat("PDF 逐页进度（空闲）")
        self._log("")
        self._log(report.render())
        self._show_summary(report)
        elapsed = getattr(report, "elapsed", 0.0) or 0.0
        _mm = int(elapsed // 60)
        _ss = elapsed % 60
        _tstr = f"{elapsed:.1f} 秒" if elapsed < 60 else f"{_mm} 分 {_ss:.1f} 秒"
        map_note = (
            "映射表已保存在输出目录下，请按报告提示做人工复核。"
            if getattr(report, "write_mapping", False)
            else "本次未生成映射表（默认），脱敏稿不可还原；\n"
                 "如需还原，请在脱敏设置中开启「生成映射表」后重新处理。"
        )
        QMessageBox.information(
            self, "脱敏完成",
            f"处理文件：{len(report.results)} 个（成功 {report.ok_count}）\n"
            f"替换实体：{report.replaced_total} 处\n"
            f"总耗时：{_tstr}\n\n" + map_note
        )

    def _show_summary(self, report) -> None:
        elapsed = getattr(report, "elapsed", 0.0) or 0.0
        lines = [
            f"处理文件：{len(report.results)} 个（成功 {report.ok_count}）",
            f"替换实体：{report.replaced_total} 处 ｜ 耗时：{elapsed:.1f} 秒",
        ]
        if getattr(report, "stats", None):
            top = sorted(report.stats.items(), key=lambda kv: -kv[1])[:6]
            parts = [f"{ENTITY_LABELS.get(t, t)} {n}" for t, n in top]
            lines.append("类型分布：" + "，".join(parts))
        if getattr(report, "mapping_files", None):
            lines.append(f"映射表：{len(report.mapping_files)} 个（请本机妥善保管）")
        else:
            lines.append("映射表：未生成（默认，产物不可还原）")
        self.summary.setText("\n".join(lines))

    def _on_failed(self, tb: str) -> None:
        self._worker = None
        self.btn_run.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self._log(tb)
        QMessageBox.critical(self, "出错", "处理过程中出现异常，详见日志。")

    # ------------------------------------------------------------ 还原

    def _restore(self) -> None:
        raw = self.ed_restore_inputs.text().strip()
        mapping = self.ed_restore_map.text().strip()
        if not raw or not mapping:
            QMessageBox.information(self, "提示", "请填写待还原路径与映射表路径")
            return
        inputs = [p.strip() for p in raw.replace(";", "|").split("|") if p.strip()]
        cfg = RedactConfig(password=self.ed_restore_pwd.text())
        self.btn_restore.setEnabled(False)
        try:
            report = pipeline.run_restore(inputs, cfg, mapping, log=self.restore_log.append)
            self.restore_log.append("")
            self.restore_log.append(report.render())
            QMessageBox.information(self, "完成", "还原结束，详见日志。")
        except Exception as exc:
            self.restore_log.append(traceback.format_exc())
            QMessageBox.critical(self, "出错", str(exc))
        finally:
            self.btn_restore.setEnabled(True)


# ---------------------------------------------------------------- 入口


def launch() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = MainWindow()
    win.show()
    return app.exec()
