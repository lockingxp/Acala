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
import threading
import time
import traceback
from typing import Callable, List, Optional

from PySide6.QtCore import Qt, QThread, QMimeData, Signal, QTimer, QObject, QPoint, QRect, QSettings
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,   # r340：高级选项复核双阈值用到，此前漏导入致按钮点击 NameError
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QRubberBand,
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

from .config import ENTITY_LABELS, RedactConfig
from . import pipeline
from . import __version__ as _PKG_VERSION


# ---------------------------------------------------------------- 拖放列表


# r329 现代化主题（r334 应用户要求删除深色主题，固定单一浅色 WorkBuddy 风格）。
# 白底 + 蓝灰点缀；全局 QSS 只改「颜色 / 圆角 / 控件态 / 字体」，不改尺寸类属性
#（padding / margin / min-height / min-width），以免撑破 r138 的零滚动布局。
# 显式覆盖 QScrollArea 内容 widget 背景，杜绝白块残留。
# 拖放列表的专属态仍在 DropListWidget 自身 setStyleSheet，此处定义基础态。
# r346：QToolTip 原 background/color 同为 #1f2329（深色模式残留→黑底黑字不可读），
# 改浅底深字；并给固定宽度区间（240~360px）让长提示折行，避免单行横条铺满界面
# （截图证实）。QToolTip 是独立 top-level 窗口，宽度不影响主界面零滚动布局。

# r436（r408 红线 P2）：19 处重复的小提示内联样式抽常量——同一样式串散落
# 各页面控件，改色须逐处替换；统一从这里取。
_QSS_HINT = "color:#8b98ab;font-size:11px;"    # 次要说明文字
_QSS_OK = "color:#5fd49a;font-size:11px;"      # 成功状态
_QSS_WARN = "color:#f0b45b;font-size:11px;"    # 警示状态

_APP_QSS = """
QWidget{font-family:"Segoe UI","Microsoft YaHei",sans-serif;font-size:12px;color:#1f2329;}
QMainWindow,QDialog{background:#f7f8fa;}
QScrollArea{background:#f7f8fa;border:0;}
QScrollArea > QWidget > QWidget{background:#f7f8fa;}
QTabWidget::pane{border:1px solid #dee0e3;border-radius:8px;background:#ffffff;}
QTabBar::tab{padding:8px 18px;color:#646a73;background:transparent;border:1px solid transparent;
  border-bottom:2px solid transparent;margin:0 2px;}
QTabBar::tab:selected{color:#3370ff;border-bottom:2px solid #3370ff;font-weight:600;}
QTabBar::tab:hover:!selected{color:#1f2329;background:#f2f3f5;}
QGroupBox{border:1px solid #dee0e3;border-radius:8px;background:#ffffff;margin-top:10px;
  font-weight:600;color:#1f2329;}
QGroupBox::title{subcontrol-origin:margin;subcontrol-position:top left;left:12px;padding:0 4px;
  color:#3370ff;}
QPushButton{background:#ffffff;color:#1f2329;border:1px solid #c9cdd4;border-radius:6px;
  padding:5px 14px;}
QPushButton:hover{background:#f2f3f5;border-color:#3370ff;}
QPushButton:pressed{background:#e8efff;}
QPushButton:disabled{color:#a8abb2;background:#f7f8fa;border-color:#dee0e3;}
QLineEdit,QPlainTextEdit,QTextEdit,QSpinBox,QDoubleSpinBox{background:#ffffff;
  border:1px solid #c9cdd4;border-radius:6px;padding:3px 7px;selection-background-color:#e8efff;}
QLineEdit:focus,QPlainTextEdit:focus,QTextEdit:focus,QSpinBox:focus,QDoubleSpinBox:focus{
  border-color:#3370ff;}
QComboBox{background:#ffffff;border:1px solid #c9cdd4;border-radius:6px;padding:3px 8px;}
QComboBox:hover{border-color:#3370ff;}
QComboBox QAbstractItemView{background:#ffffff;border:1px solid #c9cdd4;
  selection-background-color:#e8efff;}
QCheckBox::indicator{width:15px;height:15px;border-radius:4px;
  border:1px solid #c9cdd4;background:#ffffff;}
QCheckBox::indicator:checked{background:#ffffff;border-color:#c9cdd4;
  image:url(__CHECK_ICON__);}                 /* 开关：黑色对勾 */
QRadioButton::indicator{width:15px;height:15px;border-radius:8px;
  border:1px solid #c9cdd4;background:#ffffff;}
QRadioButton::indicator:checked{background:#ffffff;border-color:#c9cdd4;
  image:url(__RADIO_ICON__);}                 /* 多选一：黑色实心圆点 */
QCheckBox::indicator:hover,QRadioButton::indicator:hover{border-color:#8b98ab;}
QProgressBar{border:0;border-radius:6px;background:#dee0e3;height:8px;text-align:center;}
QProgressBar::chunk{border-radius:6px;background:#3370ff;}
QScrollBar:vertical{width:10px;background:transparent;}
QScrollBar::handle:vertical{background:#c9cdd4;border-radius:5px;}
QScrollBar::handle:vertical:hover{background:#3370ff;}
QScrollBar:horizontal{height:10px;background:transparent;}
QScrollBar::handle:horizontal{background:#c9cdd4;border-radius:5px;}
QToolTip{background:#ffffff;color:#1f2329;border:1px solid #c9cdd4;border-radius:4px;padding:6px 10px;
  min-width:240px;max-width:360px;}
QSplitter::handle{background:#dee0e3;}
QListWidget{background:#ffffff;border:1px solid #dee0e3;border-radius:6px;}
QListWidget::item{padding:3px 6px;}
QListWidget::item:selected{background:#e8efff;color:#1f2329;}
details,summary{color:#646a73;}
"""

_STYLE_IDLE = (
    "DropListWidget{border:2px dashed #c9cdd4;border-radius:8px;"
    "background:#fafbfc;}"
    "DropListWidget::item{padding:3px 6px;}"
)
_STYLE_HOT = (
    "DropListWidget{border:2px solid #3370ff;border-radius:8px;"
    "background:#e8efff;}"
    "DropListWidget::item{padding:3px 6px;}"
)


def _asset_path(name: str) -> Optional[str]:
    """返回随包 assets 文件的绝对路径（源码态/PyInstaller 解包态通用）。"""
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "assets", name)
        return p if os.path.isfile(p) else None
    except Exception:
        return None


def _resolved_qss() -> str:
    """把 QSS 里的图标占位符替换为随包图标绝对路径（r338）。

    Qt 样式表 `image:url()` 相对路径在打包/多工作目录下不稳定，故填绝对路径；
    `__file__` 在源码态与 PyInstaller 解包态都指向 app/redact/gui.py，assets 同目录。
    对勾 / 圆点分别用于复选框（开关）/ 单选框（多选一）；图标缺失时退化为
    空心框，绝不因可选装饰导致界面起不来。
    """
    out = _APP_QSS
    for ph, name in (("__CHECK_ICON__", "check_black.png"),
                     ("__RADIO_ICON__", "radio_black.png")):
        icon = _asset_path(name)
        if icon:
            out = out.replace(ph, icon.replace("\\", "/"))
        else:
            out = out.replace("image:url(%s);" % ph, "")
    return out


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
            painter.setPen(QColor("#8b98ab"))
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


def _dialog_button_row(save_text: str = "保存并关闭",
                       cancel_text: str = "取消"
                       ) -> tuple[QHBoxLayout, QPushButton, QPushButton]:
    """对话框底部按钮行：右对齐 stretch + 主按钮 + 取消（r479 抽取自三处重复）。

    只负责摆位与构造，信号连接与业务留在各对话框（View 层零业务下沉）。
    """
    bb = QHBoxLayout()
    save = QPushButton(save_text)
    cancel = QPushButton(cancel_text)
    bb.addStretch(1)
    bb.addWidget(save)
    bb.addWidget(cancel)
    return bb, save, cancel


class Worker(QThread):
    logLine = Signal(str)
    progress = Signal(int, int, str)
    pageProgress = Signal(int, int, str)
    finishedWith = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable, parent=None):
        super().__init__(parent)
        self._fn = fn
        # r436（r408 红线 P2）：裸 bool 跨线程读写欠规范（GIL 下实际安全），
        # 改 threading.Event——与主窗口 _pause_flag 同一原语。
        self._cancel_evt = threading.Event()

    def cancel(self) -> None:
        self._cancel_evt.set()

    def run(self) -> None:
        try:
            report = self._fn(
                log=lambda m: self.logLine.emit(str(m)),
                progress=lambda d, t, n: self.progress.emit(d, t, n),
                page_progress=lambda d, t, n: self.pageProgress.emit(d, t, n),
                cancel=lambda: self._cancel_evt.is_set(),
            )
            self.finishedWith.emit(report)
        except Exception:
            self.failed.emit(traceback.format_exc())


# ---------------------------------------------------------------- 主窗口


class _PageCanvas(QLabel):
    """r353：划词补标的页面画布——支持鼠标拖选矩形（橡皮筋）。"""

    def __init__(self, scale: float, on_select, parent=None):
        super().__init__(parent)
        self._scale = scale
        self._on_select = on_select      # 回调：拖选结束（widget 矩形）
        self._origin: Optional[QPoint] = None
        self._rubber: Optional[QRubberBand] = None
        self.setMouseTracking(False)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self._origin = ev.position().toPoint()
            if self._rubber is None:
                self._rubber = QRubberBand(QRubberBand.Rectangle, self)
            self._rubber.setGeometry(QRect(self._origin, QRect()))
            self._rubber.show()
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        if self._rubber is not None and self._origin is not None:
            self._rubber.setGeometry(
                QRect(self._origin, ev.position().toPoint()).normalized())
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self._rubber is not None and self._origin is not None:
            r = QRect(self._origin, ev.position().toPoint()).normalized()
            self._rubber.hide()
            self._origin = None
            # 有效拖选：面积过小（<6x6）视为误触，忽略。
            if r.width() >= 6 and r.height() >= 6:
                self._on_select(r)
        super().mouseReleaseEvent(ev)


class SelectionMarkDialog(QDialog):
    """r353（Z-0045）：版式划词补标对话框。

    PDF 渲染成图（pypdfium2，离线），用户在版式上拖选矩形，按字符坐标反查
    抽出文本，一键并入强制脱敏词库（黑名单）。与现有黑名单对话框同一落盘
    文件与口径（prepare 清洗、去重保序）；扫描件无文字层时明确提示。

    注意：本对话框内所有控件均持实例属性——局部变量作父容器会被 GC 级联
    销毁子 widget（项目实证坑）。
    """

    def __init__(self, parent=None, default_dir: str = ""):
        super().__init__(parent)
        self.setWindowTitle("划词补标（PDF）— 拖选取词进强制脱敏词库")
        self.setMinimumWidth(760)
        self.setMinimumHeight(560)
        self._pdf_path: str = ""
        self._page_index: int = 0
        self._page_count: int = 0
        self._page_w: float = 0.0
        self._page_h: float = 0.0
        self._default_dir = default_dir or os.getcwd()
        self._scale = 2.0

        v = QVBoxLayout(self)

        top = QHBoxLayout()
        self.btn_open = QPushButton("打开 PDF…")
        self.btn_prev = QPushButton("上一页")
        self.btn_next = QPushButton("下一页")
        self.lbl_page = QLabel("未打开文件")
        top.addWidget(self.btn_open)
        top.addWidget(self.btn_prev)
        top.addWidget(self.lbl_page)
        top.addWidget(self.btn_next)
        top.addStretch(1)
        v.addLayout(top)

        # 页面画布（滚动区兜底大页）
        self.scroll = QScrollArea()
        self.canvas = _PageCanvas(self._scale, self._on_rect_selected)
        self.scroll.setWidget(self.canvas)
        self.scroll.setWidgetResizable(False)
        self.scroll.setMinimumHeight(300)
        v.addWidget(self.scroll, 1)

        v.addWidget(QLabel("拖选抽到的文本（可手工微调后再加入词库）："))
        self.ed_text = QPlainTextEdit()
        self.ed_text.setMinimumHeight(90)
        self.ed_text.setPlaceholderText(
            "先打开 PDF，再在页面图上按住左键拖选；扫描件无文字层会提示。")
        v.addWidget(self.ed_text, 0)

        bb = QHBoxLayout()
        self.btn_add = QPushButton("加入强制脱敏词库")
        self.btn_add.setEnabled(False)
        self.btn_close = QPushButton("关闭")
        bb.addStretch(1)
        bb.addWidget(self.btn_add)
        bb.addWidget(self.btn_close)
        v.addLayout(bb)

        self.btn_open.clicked.connect(self._pick_pdf)
        self.btn_prev.clicked.connect(lambda: self._goto(self._page_index - 1))
        self.btn_next.clicked.connect(lambda: self._goto(self._page_index + 1))
        self.btn_add.clicked.connect(self._add_to_wordlist)
        self.btn_close.clicked.connect(self.reject)

    # ---- 文件与翻页 ----

    def _pick_pdf(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 PDF", self._default_dir, "PDF 文件 (*.pdf)")
        if not path:
            return
        try:
            # r356：页数探测也是 pdfium 调用，并入进程级锁防并发 0xc000001d。
            from .formats.pdf_handler import _pdfium_section
            import pypdfium2 as pdfium
            with _pdfium_section():
                doc = pdfium.PdfDocument(path)
                try:
                    n = len(doc)
                finally:
                    doc.close()
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"PDF 打开失败：{exc}")
            return
        self._pdf_path = path
        self._page_count = n
        self._goto(0)

    def _goto(self, index: int) -> None:
        if not self._pdf_path:
            return
        index = max(0, min(index, self._page_count - 1))
        self._page_index = index
        img = self._render_current()
        if img is None:
            QMessageBox.warning(self, "渲染失败", "该页渲染失败（可能损坏或加密）。")
            return
        self._show_image(img)
        self.lbl_page.setText(f"第 {index + 1}/{self._page_count} 页 · 拖选取词")

    def _render_current(self):
        from .selection_mark import render_page_image
        img = render_page_image(self._pdf_path, self._page_index,
                                scale=self._scale)
        if img is None:
            return None
        # 记录页面尺寸（点），供坐标换算（渲染像素 / scale = 页面点数）。
        self._page_w = img.width() / self._scale
        self._page_h = img.height() / self._scale
        return img

    def _show_image(self, pil_img) -> None:
        data = pil_img.tobytes()
        qimg = QImage(data, pil_img.width(), pil_img.height(),
                      pil_img.width() * 3, QImage.Format_RGB888)
        self.canvas.setPixmap(QPixmap.fromImage(qimg))
        self.canvas.setFixedSize(pil_img.width(), pil_img.height())
        self.scroll.verticalScrollBar().setValue(0)
        self.scroll.horizontalScrollBar().setValue(0)

    # ---- 划选取词 ----

    def _on_rect_selected(self, widget_rect: QRect) -> None:
        from .selection_mark import widget_rect_to_pdf, extract_text_in_rect
        rect_pdf = widget_rect_to_pdf(
            (float(widget_rect.x()), float(widget_rect.y()),
             float(widget_rect.x() + widget_rect.width()),
             float(widget_rect.y() + widget_rect.height())),
            self._page_w, self._page_h, scale=self._scale)
        text = extract_text_in_rect(self._pdf_path, self._page_index, rect_pdf)
        if text is None:
            QMessageBox.information(
                self, "未抽到文本",
                "该矩形内没有文字层文本（扫描件？）。\n"
                "扫描件请改用「强制脱敏词库」对话框手工录入。")
            return
        cur = self.ed_text.toPlainText().strip()
        self.ed_text.setPlainText((cur + "\n" + text).strip() if cur else text)
        self.btn_add.setEnabled(True)

    # ---- 入词库 ----

    def _add_to_wordlist(self) -> None:
        from . import wordlist
        from .selection_mark import merge_into_wordlist

        path = wordlist.default_path()
        try:
            existing = ""
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    existing = fh.read()
        except OSError as exc:
            QMessageBox.warning(self, "词库读取失败", f"无法读取词库文件：{exc}")
            return
        new_words = [ln.strip() for ln in
                     self.ed_text.toPlainText().splitlines() if ln.strip()]
        body, added = merge_into_wordlist(existing, new_words)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
        except OSError as exc:
            QMessageBox.warning(self, "词库保存失败",
                                f"无法写入词库文件（目录可能只读）：\n{path}\n{exc}")
            return
        QMessageBox.information(
            self, "已加入词库",
            f"提交 {len(new_words)} 个词，新增 {added} 个（重复已去重）：\n{path}\n\n"
            "跨批次持久生效，将作用于后续脱敏。")
        self.ed_text.clear()
        self.btn_add.setEnabled(False)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        # r329：现代化浅色主题——全局 QSS 只调颜色/圆角/字体，不动尺寸度量。
        # r338：选中态为黑色对勾/圆点（图标绝对路径运行时注入），非蓝色实心块。
        self.setStyleSheet(_resolved_qss())
        # r338：应用图标（文档脱敏 + 盾牌，随包 assets），窗口与任务栏一致。
        _ico = _asset_path("app_icon.png")
        if _ico:
            self.setWindowIcon(QIcon(_ico))
        self.setWindowTitle(f"走马楼 · 文书脱敏 v{_PKG_VERSION}")
        # r616（双视图模式）：首次运行进精简 1024×560；完整模式 1180×800。
        # 偏好存 QSettings（用户配置目录，仅一条 view_mode，非明文业务数据）。
        self._settings = QSettings("Zoumalou", "RedactView")
        # r617：首次运行协议——同意后才能继续使用。
        if not str(self._settings.value("agreement_accepted", "")):
            if not self._show_first_run_agreement():
                QApplication.quit()
                return
        saved_mode = str(self._settings.value("view_mode", "compact"))
        self._view_mode = saved_mode if saved_mode in ("compact", "full") else "compact"
        self._worker: Optional[Worker] = None
        # r436：复核页专用 Worker 槽——与主执行页 _worker 互不干扰
        # （批量运行中仍可载入映射表/生成 AI 建议，与原同步行为一致）。
        self._review_worker: Optional[Worker] = None
        # r356：已创建但尚未收到 QThread.finished 的 Worker 强引用池。
        # QThread 对象无 parent 时只靠 _worker 一个引用，线程 run() 内 emit
        # 完成信号后、run() 返回前这段窗口里置 None 会析构运行中线程 → qFatal
        # （Qt6Core 0xc0000409）。保活到 finished 真正到达才 deleteLater。
        self._retired_workers: List[Worker] = []
        # r352：暂停/恢复——批次运行中临时让出电脑。Event 被工作线程（
        # batch_runner 轮询）与主线程（按钮切换）共享，threading.Event 线程安全。
        self._pause_flag: Optional[threading.Event] = None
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
            "pseudonym_randomize": _dc.pseudonym_randomize,
            "low_conf_threshold": _dc.low_conf_threshold,
            "drop_line": _dc.drop_line,
            # r362：报告/命名/线程/分片与噪声修复开关
            "write_report": _dc.write_report,
            "max_workers": _dc.max_workers,
            "batch_workers": _dc.batch_workers,
            # r364：仅宽松识别可关（策略性变更）；其余三项纯 bug 修复已固化
            "loose_detection": _dc.loose_detection,
        }
        # P0 可读性（2026-11-27 用户令）：假名视觉样式（加粗/颜色/下划线/斜体）。
        # 会话级状态（与 _advanced 同模式），默认全关=产物逐字节不变；
        # 三页（脱敏/还原/复核）按钮共享同一状态源。
        self._pseudonym_style: dict = dict(_dc.pseudonym_style)
        # r543：用户自定义正则（补漏模式）。会话级状态，默认空列表=
        # 引擎行为零变化；管理对话框编辑，compile 校验+样例计时预检
        # （防 ReDoS）后才入库。
        self._custom_patterns: list = []

        tabs = QTabWidget()
        tabs.addTab(self._build_redact_tab(), "脱敏")
        tabs.addTab(self._build_restore_tab(), "还原")
        tabs.addTab(self._build_audit_tab(), "审计（r77）")
        tabs.addTab(self._build_review_tab(), "复核（r102）")
        # r107：关于页（作者 / 版权 / README / 更新记录），放最后。
        tabs.addTab(self._build_about_tab(), "关于")
        self.setCentralWidget(tabs)
        # r616：tab 栏右上角视图模式切换按钮（任何页都可一键切换）。
        self._tabs = tabs
        self._btn_view_mode = QPushButton("")
        self._btn_view_mode.setFlat(True)
        self._btn_view_mode.setCursor(Qt.PointingHandCursor)
        self._btn_view_mode.clicked.connect(self.toggle_view_mode)
        tabs.setCornerWidget(self._btn_view_mode, Qt.TopRightCorner)
        self._apply_view_mode(self._view_mode)
        self._install_tooltips()
        self._refresh_config_summary()
        # r534：样式按钮显示当前样式摘要（默认「红·粗」），让初始状态可见
        self._refresh_style_buttons()

    # —— r617：首次运行用户协议 ——

    _AGREEMENT_TEXT = (
        "走马楼（本程序）使用协议\n\n"
        "一、工具用途\n"
        "本程序为离线文档脱敏工具，用于在完全离线的环境下，"
        "对包含个人信息的执法案卷等文档进行自动化脱敏处理，"
        "以降低敏感信息在流转与公示环节的暴露风险。\n\n"
        "二、离线保证\n"
        "本程序完全离线运行，不发起任何网络请求，"
        "不联网、不上传、不下载。脱敏处理全部在本机完成，"
        "原文不离开本机。脱敏功能不依赖网络，"
        "「禁止联网」按钮为系统级兜底（Windows 防火墙出站规则）。\n\n"
        "三、产物限制\n"
        "脱敏产物不等于《个人信息保护法》意义上的匿名化。"
        "假名替换、等长遮罩等策略均可能被还原或推断，"
        "对外公示前须人工复核。AI 辅助建议为本地规则生成，"
        "不保证准确采纳，采纳与否由使用者判断。\n\n"
        "四、数据处理\n"
        "默认不生成映射表（产物不可还原）。生成映射表时，"
        "映射表为加密文件，凭密码可还原原文；映射表与脱敏稿"
        "须分开保管，不得随脱敏稿一同外发。原文不落盘为脱敏产物，"
        "但原始输入文件仍保留在磁盘，使用者须自行妥善保管。\n\n"
        "五、使用者责任\n"
        "使用者须确保脱敏后的产物在对外流转前经过人工复核。"
        "本程序不替代法律判断，不保证脱敏产物的合规性。"
        "使用者对脱敏产物的用途与流转承担全部责任。\n\n"
        "六、同意\n"
        "点击「同意并继续」即表示您已阅读并理解上述条款，"
        "同意按上述约定使用本程序。点击「不同意并退出」则不启动程序。"
    )

    def _show_first_run_agreement(self) -> bool:
        """首次运行用户协议弹窗。同意返回 True，不同意返回 False。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("首次运行 · 用户协议")
        dlg.setFixedWidth(560)
        dlg.setFixedHeight(520)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(8)

        title = QLabel("走马楼 使用协议")
        title.setStyleSheet(
            "QLabel{font-size:15px;font-weight:700;color:#1f2329;}"
        )
        lay.addWidget(title)

        body = QLabel(self._AGREEMENT_TEXT)
        body.setWordWrap(True)
        body.setStyleSheet(
            "QLabel{font-size:12px;color:#1f2329;"
            "background:#f7f8fa;border:1px solid #e0e3e8;"
            "border-radius:6px;padding:10px 12px;}"
        )
        body.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        body.setMinimumHeight(360)
        lay.addWidget(body, 1)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        btn_disagree = QPushButton("不同意并退出")
        btn_disagree.setStyleSheet(
            "QPushButton{background:#e0e3e8;color:#1f2329;"
            "padding:8px 16px;border:1px solid #c5c8ce;border-radius:6px;}"
            "QPushButton:hover{background:#d0d3d8;}")
        btn_agree = QPushButton("同意并继续")
        btn_agree.setStyleSheet(
            "QPushButton{background:#3370ff;color:#ffffff;"
            "font-weight:700;padding:8px 16px;border:none;border-radius:6px;}"
            "QPushButton:hover{background:#2860e0;}")
        btn_agree.setDefault(True)
        row.addWidget(btn_disagree)
        row.addStretch(1)
        row.addWidget(btn_agree)
        lay.addLayout(row)

        btn_disagree.clicked.connect(dlg.reject)
        btn_agree.clicked.connect(dlg.accept)
        if dlg.exec() == QDialog.Accepted:
            self._settings.setValue("agreement_accepted", True)
            return True
        return False

    # —— r616：双视图模式（精简 1024×560 / 完整 1180×800）——

    def _refresh_config_summary(self) -> None:
        """精简模式：右侧「当前配置摘要」面板——展示策略/NER/实体类型/关键选项。

        完整模式此面板隐藏（三 box 直接平铺，不需要摘要）。
        """
        lb = getattr(self, "_lb_config_summary", None)
        if lb is None:
            return
        if self._view_mode != "compact":
            lb.hide()
            return
        from .config import DEFAULT_ENABLED
        try:
            ner_combo = getattr(self, "cb_ner", None)
            ner_label = ""
            if ner_combo is not None:
                txt = ner_combo.currentText()
                ner_label = txt.split("（")[0] if "（" in txt else txt
        except Exception:
            ner_label = "未知"
        n_types = sum(1 for ck in self.ck_types.values() if ck.isChecked())
        n_default = len(DEFAULT_ENABLED)
        ocr = "开" if self.ck_ocr.isChecked() else "关"
        mask_char = self.ed_mask_char.text() or "＊"
        strategy = "假名" if self._strategy_data.get(
            self._strategy_buttons.checkedButton(), "pseudonym") == "pseudonym" else "遮罩"
        lines = [
            "策略：%s    遮罩字符：%s" % (strategy, mask_char),
            "NER：%s    OCR：%s" % (ner_label, ocr),
            "实体类型：%d/%d 类已启用（默认 %d 类）" % (n_types, len(self.ck_types), n_default),
            "映射表：%s" % ("生成" if self.ck_write_mapping.isChecked() else "不生成"),
        ]
        lb.setText("\n".join(lines))
        lb.show()

    def _apply_view_mode(self, mode: str) -> None:
        """切换视图模式：只改容器与窗口尺寸，控件实例/勾选状态/业务读取全部不变。

        精简模式：cfg_widget 直接驻留 split 左栏（零滚动），详细配置三个 box
        reparent 进弹窗；完整模式：cfg_widget 回到 _cfg_scroll，三个 box 回主布局。
        """
        self._view_mode = mode
        compact = (mode == "compact")
        root = getattr(self, "_redact_root", None)
        if root is not None:
            root.setSpacing(4 if compact else 10)
            if compact:
                root.setContentsMargins(8, 4, 8, 4)
            else:
                root.setContentsMargins(8, 12, 8, 12)
        btn = getattr(self, "_btn_view_mode", None)
        if btn is not None:
            btn.setText("完整模式 ▸" if compact else "精简模式 ◂")
            btn.setToolTip(
                "当前：精简模式（1024×560，零滚动）。点此切换到完整模式（1180×800）。"
                if compact else
                "当前：完整模式（1180×800，设置区可滚动）。点此切换到精简模式（1024×560）。")

        # 必须先完成 reparent 再设尺寸：否则 Qt 仍按旧布局的 minimumSizeHint
        # 顶住新尺寸（实测完整→精简切回时被顶到 612 而非 560）。
        split = getattr(self, "_cfg_split", None)
        cfg_widget = getattr(self, "_cfg_widget", None)
        if split is None or cfg_widget is None:
            return

        # cfg_widget 两模式都常驻 split：完整模式 1180×800 本就能容纳全部
        # 设置，无需滚动容器（原 _cfg_scroll 是历史兜底，保留实例但不挂载）。
        # 若首次调用时它还在 scroll 里，先摘下再挂进 split。
        cfg_scroll = getattr(self, "_cfg_host_scroll", None)
        if cfg_scroll is not None and cfg_scroll.widget() is cfg_widget:
            cfg_scroll.takeWidget()
        if cfg_widget.parent() is not split:
            cfg_widget.setParent(None)
            split.addWidget(cfg_widget)
            split.setStretchFactor(0, 0)
            split.setStretchFactor(1, 1)
        cfg_widget.show()
        self._reparent_detail_boxes(compact)
        if hasattr(self, "_reparent_review_boxes"):
            self._reparent_review_boxes(compact)
        self._refresh_config_summary()

        # 激活布局，让 minimumSizeHint 按新内容重算，再设尺寸约束。
        lay = self.layout()
        if lay is not None:
            lay.activate()
        if compact:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(1024, 560)
            self.resize(1024, 560)
        else:
            self.setMinimumSize(1000, 700)
            self.setMaximumSize(16777215, 16777215)
            self.resize(1180, 800)
        self._settings.setValue("view_mode", mode)

    def toggle_view_mode(self) -> None:
        """一键切换：精简 ↔ 完整。"""
        nxt = "compact" if self._view_mode == "full" else "full"
        self._apply_view_mode(nxt)

    def _open_detail_config(self) -> None:
        """精简模式：弹出 NER / 处理选项 / 实体类型设置（弹窗内可滚动）。"""
        dlg = getattr(self, "_detail_dlg", None)
        if dlg is None:
            dlg = QDialog(self)
            dlg.setWindowTitle("详细配置（NER / 处理选项 / 实体类型）")
            dlg.resize(900, 640)
            outer = QVBoxLayout(dlg)
            outer.setContentsMargins(10, 10, 10, 10)
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.NoFrame)
            host = QWidget()
            lay = QVBoxLayout(host)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            sa.setWidget(host)
            outer.addWidget(sa)
            row = QHBoxLayout()
            btn_close = QPushButton("完成")
            btn_close.clicked.connect(dlg.accept)
            row.addStretch(1)
            row.addWidget(btn_close)
            outer.addLayout(row)
            self._detail_dlg = dlg
            self._detail_scroll = sa
            self._detail_layout = lay
        dlg.exec()

    def _reparent_detail_boxes(self, compact: bool) -> None:
        """把三个 box 在「详细配置弹窗」与「主界面 cfg 网格」间搬运。"""
        lay = getattr(self, "_cfg_layout", None)
        if lay is None:
            return
        boxes = (self._box_ner, self._box_options, self._box_types)
        if compact:
            if getattr(self, "_detail_layout", None) is None:
                # 预建弹窗（不 exec），仅为拿到承载布局。
                self._open_detail_config_host_only()
            host_lay = self._detail_layout
            for b in boxes:
                if b.parent() is self._cfg_widget:
                    b.setParent(None)
                if b.parent() is not host_lay.parentWidget():
                    host_lay.addWidget(b)
            btn = getattr(self, "_btn_detail", None)
            if btn is not None:
                if btn.parent() is not self._cfg_widget:
                    lay.addWidget(btn, 1, 0, 1, 2)
                btn.show()
        else:
            for b in boxes:
                if b.parent() is getattr(self, "_detail_host", None):
                    b.setParent(None)
                if b.parent() is self._cfg_widget:
                    lay.removeWidget(b)
            # 完整模式：ner 占 (0,1)，先摘掉精简模式的「详细配置」按钮。
            btn = getattr(self, "_btn_detail", None)
            if btn is not None:
                if btn.parent() is self._cfg_widget:
                    lay.removeWidget(btn)
                btn.setParent(None)
                btn.hide()
            lay.addWidget(self._box_ner, 0, 1)
            lay.addWidget(self._box_options, 1, 0, 1, 2)
            lay.addWidget(self._box_types, 2, 0, 1, 2)

    def _open_detail_config_host_only(self) -> None:
        """只构建弹窗宿主（不 exec）——供 _reparent_detail_boxes 取布局。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("详细配置（NER / 处理选项 / 实体类型）")
        dlg.resize(900, 640)
        outer = QVBoxLayout(dlg)
        outer.setContentsMargins(10, 10, 10, 10)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        sa.setWidget(host)
        outer.addWidget(sa)
        row = QHBoxLayout()
        btn_close = QPushButton("完成")
        btn_close.clicked.connect(dlg.accept)
        row.addStretch(1)
        row.addWidget(btn_close)
        outer.addLayout(row)
        self._detail_dlg = dlg
        self._detail_scroll = sa
        self._detail_host = host
        self._detail_layout = lay

    # —— r534：假名样式按钮的动态标签 ——
    _STYLE_COLOR_LABELS = {"#FF0000": "红", "#0000FF": "蓝", "#008000": "绿",
                           "#800080": "紫", "#FFA500": "橙"}

    def _style_button_label(self) -> str:
        """按当前 _pseudonym_style 生成按钮文本（三页共用）。"""
        s = self._pseudonym_style
        if not s:
            return "假名样式…（全关）"
        parts = []
        if s.get("bold"):
            parts.append("粗")
        if s.get("underline"):
            parts.append("下划线")
        if s.get("italic"):
            parts.append("斜体")
        c = self._STYLE_COLOR_LABELS.get(str(s.get("color") or "").upper())
        if c:
            parts.append(c)
        return ("假名样式…（%s）" % "·".join(parts)) if parts else "假名样式…（全关）"

    def _refresh_style_buttons(self) -> None:
        """三页「假名样式…」按钮统一刷新为当前样式摘要。"""
        label = self._style_button_label()
        for attr in ("btn_pseudonym_style", "btn_pseudonym_style_restore",
                     "btn_pseudonym_style_review"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setText(label)

    def _install_tooltips(self) -> None:
        """集中式悬浮说明（r348）：为所有功能控件补齐 tooltip。

        背景：逐个控件 setToolTip 分散在 5 个 tab 的构建函数里，既易漏又难审计；
        这里按控件文本一次覆盖全部功能位，新增控件若漏配可由 tooltip 审计脚本发现。
        只处理有可见文本的功能控件，跳过 Qt 内部滚动条/表格角按钮。
        """
        tips = {
            # —— 脱敏页：文件与按钮 ——
            "禁止联网":
                "向 Windows 防火墙添加出站阻止规则，从系统层面禁止本程序"
                "联网（完全离线的兜底保障）；需管理员权限，可随时恢复。",
            "添加文件": "选择单个文件加入待处理队列；支持批量多选。",
            "添加文件夹": "选择文件夹加入队列，自动递归子目录。",
            "移除选中": "从队列移除当前选中的文件，不删除磁盘原文件。",
            "清空": "清空待处理队列（不删除磁盘文件）。",
            # r353（Z-0045）：划词补标。
            "划词补标（PDF）": "打开 PDF 版式渲染图，按住左键拖选取词，一键并入强制脱敏词库；扫描件无文字层请手工录入。",
            "打开剪贴板脱敏": "打开剪贴板工具：对剪贴板文本就地脱敏，不落盘、不联网。",
            "开始脱敏": "按当前策略与实体类型处理队列全部文件，产物写到源文件夹同级。",
            # r352：暂停/恢复按钮（文本随状态切换，两个态都注册）。
            "暂停": "挂起运行中的脱敏子进程，电脑可临时他用；大批量分片模式可用。",
            "恢复": "恢复已暂停的脱敏，子进程从挂起点继续。",
            "全选": "勾选全部实体类型（包括日期/金额等默认关闭项）。",
            "全不选": "取消勾选全部实体类型。",
            "仅默认启用": "恢复为产品默认启用项，符合执法案卷流转口径。",
            "展开调整 ▸": "展开实体类型的逐项细调（按类型分别指定策略）。",
            # —— 脱敏页：策略单选 ——
            "假名替换（全案一致，可还原）": "用假名替换实体，同批同原文同假名；凭加密映射表可还原，供内部核对。",
            "等长遮罩（保留版式，不可还原）": "用等长遮罩字符替换，保留原版式；底层原文已删除，不可还原。",
            "混合脱敏（姓名假名 / 证件号遮罩）": "按类型分别处理：姓名用假名、证件号等用等长遮罩（per_type 策略）。",
            "公示隐名（保留姓氏＋某，不可还原）": "上网文书公开口径：当事人保留姓氏、名字以某替代，不可还原；对应 public_doc 预设。",
            # —— 脱敏页：NER 与选项 ——
            "递归子目录": "处理文件夹时是否递归其子目录，默认开启。",
            "启用 OCR（扫描件/图片）": "对扫描 PDF 与图片启用 OCR 识别后再脱敏；较慢但可处理无文本层文件。",
            "清理文档属性（作者等）": "删除文档元数据中的作者/单位等属性，防止批量替换残留的敏感信息泄漏。",
            "doc 走本机 WPS/Word 转换": "调用本机 Office 转换 doc 格式；核心功能不依赖此项，默认关闭。",
            "生成映射表（可还原）": "开启后落盘加密映射表，凭密码可还原原文；默认关闭，产物不可还原。",
            # —— 还原页 ——
            "浏览文件夹…": "选择待还原的文件夹（还原页）。",
            "浏览文件…": "选择待还原的单个文件（还原页）。",
            "载入映射表": "选择脱敏时生成的加密映射表 .map，供还原使用。",
            "开始还原": "凭映射表与密码把脱敏稿还原为原文；仅供内部核对，产物即原文不可外发。",
            # —— 审计页 ——
            "开始审计": "扫描脱敏产物中的原文残留与漏网实体，确认脱敏稿真的干净。",
            "生成完整性清单": "为产物生成文件哈希清单，便于交付后核验文件未被改动。",
            "校验完整性清单": "按已有清单复算哈希，检查产物是否被改动。",
            # —— 复核页 ——
            "全部设为保留": "把当前复核列表中的候选全部标记为保留（不脱敏）。",
            "导出复核记录": "导出人工复核决策为 JSON，供留痕或后续统计。",
            "导出复核稿": "导出复核稿并生成加密映射表，须填写复核密码。",
            "生成 AI 建议": "用本地规则与可选 jieba 分词为候选生成假名建议，全程离线。",
            "批量设为同一代号": "选中多行后统一指定假名代号，批量裁决同类实体。",
            "撤销": "撤销上一步复核裁决（仅本会话内有效）。",
            "重做": "重做已撤销的复核裁决。",
            "添加补录": "把手动填写的漏识别实体补录进复核清单。",
            "删除选中": "从复核清单删除选中的补录条目。",
            # 通用文件选择按钮（同一按钮在多处复用，具体用途看相邻标签）
            "选择…": "打开文件选择对话框，选取对应的文件或映射表。",
            "浏览…": "打开文件/文件夹选择对话框，选取对应路径。",
            "保存进度": "把当前复核决策保存到本机文件（只记决策，绝不含原文）。",
            "恢复进度": "从本机进度文件恢复上次的复核决策。",
        }
        # 输入框按其 placeholder 给悬浮说明（placeholder 被挤窄时 tooltip 仍可读）
        field_tips = {
            "待还原的文件或文件夹路径，多个用分号隔开": "填写脱敏稿路径，多个用英文分号分隔；或用「浏览…」选择。",
            "选择脱敏输出的 脱敏映射表.map": "选择脱敏时生成的加密映射表，用于复核与导出复核稿。",
            "原始待脱敏源（文件夹或文件），用于重跑生成复核稿": "指向脱敏前的原始文件，用于导出复核稿时重建映射关系；须与脱敏稿对应。",
            "选中多行后填写统一代号，如「某某甲」": "给复核列表中选中的多行统一指定假名代号，再点「批量设为同一代号」。",
            "源文件中真实存在的文本（如漏识别的人名 / 地址片段）": "手动补录引擎漏识别的实体原文；仅存在于本批复核，不改动源文件。",
            "留空 = 按类型自动生成假名；填写 = 自定义替换值": "留空由引擎按实体类型生成假名；填写则使用你指定的替换值。",
        }
        from PySide6.QtWidgets import QAbstractButton, QLineEdit
        for obj in self.findChildren(QObject):
            if not isinstance(obj, (QAbstractButton, QLineEdit)):
                continue  # 跳过 QLayout 等无 toolTip 方法的对象
            if not obj.isEnabled() or obj.toolTip().strip():
                continue
            if isinstance(obj, QAbstractButton):
                text = obj.text().strip()
                if text in tips:
                    obj.setToolTip(tips[text])
            elif isinstance(obj, QLineEdit):
                ph = obj.placeholderText().strip()
                if ph in field_tips:
                    obj.setToolTip(field_tips[ph])
        # 明确语义的少数控件用实例属性精准补（避免同名按钮误伤）
        for attr, tip in (
            ("cb_pdf_mode", "PDF 处理模式：真清洗删除底层文本（默认）；光栅化整页转图最彻底；覆盖层只叠白块、底层原文仍在，勿用于敏感分发。"),
            ("sp_pdf_dpi", "光栅化分辨率；自动按内存选择，一般无需调整，调高会显著增大体积。"),
            ("cb_manual_type", "选择要补录的实体类型，配合下方原文与替换值添加补录项。"),
            ("cb_review_progress", "勾选后允许保存/恢复复核进度；文件只记决策、绝不含原文或默认假名。"),
            ("ed_restore_map", "选择脱敏时生成的加密映射表 .map 文件；与密码配套使用。"),
            ("ed_restore_pwd", "映射表加密密码，至少 8 位且含字母与数字。"),
            ("ed_audit_password", "映射表加密密码，用于审计时载入映射表扫描原文残留。"),
        ):
            obj = getattr(self, attr, None)
            if obj is not None and not obj.toolTip().strip():
                obj.setToolTip(tip)
        # 剩余的密码框（复核页）与「模式：」下拉：按类型 + 相邻语义兜底
        for obj in self.findChildren(QObject):
            if not isinstance(obj, (QLineEdit, QComboBox)) or obj.toolTip().strip():
                continue
            if type(obj).__name__ == "qt_spinbox_lineedit":
                continue
            if isinstance(obj, QLineEdit) and obj.echoMode() == QLineEdit.Password:
                obj.setToolTip("映射表加密密码，至少 8 位且含字母与数字。")
            elif isinstance(obj, QComboBox):
                obj.setToolTip("选择处理模式；具体选项含义见各项文字。")
        # r349：统一折行后处理——中文无空格，Qt 无法在 QSS max-width 内自动断行，
        # 长单行会把 tooltip 撑宽、在窗口右缘被裁（截图证实）。按 24 字宽在标点处
        # 优先断行，保证任意 tooltip 都不会长出屏幕。已有 \n 的段落分别处理。
        for obj in self.findChildren(QObject):
            tip = getattr(obj, "toolTip", lambda: "")()
            if not tip:
                continue
            lines = []
            for para in tip.split("\n"):
                while len(para) > 24:
                    cut = self._tip_break_at(para, 24)
                    lines.append(para[:cut])
                    para = para[cut:].lstrip()
                if para:
                    lines.append(para)
            folded = "\n".join(lines)
            if folded != tip:
                obj.setToolTip(folded)

    @staticmethod
    def _tip_break_at(text: str, width: int) -> int:
        """返回 tooltip 折行断点：优先最后一个标点/空格，否则硬切 width。"""
        for punct in ("；", "，", "。", "、", "：", "；", " "):
            pos = text.rfind(punct, 0, width + 1)
            if pos >= width // 2:  # 断点不能太靠前，否则出现极短行
                return pos + 1
        return width

    # ------------------------------------------------------------ 脱敏页

    def _build_redact_tab(self) -> QWidget:
        w = QWidget()
        root = QVBoxLayout(w)
        # r616：精简模式压缩间距（10→6、上下 12→6）省回约 36px，
        # 让 1024×560 窗口不被 minimumSizeHint 顶高；完整模式维持原值。
        root.setSpacing(4)
        root.setContentsMargins(8, 4, 8, 4)
        self._redact_root = root

        # r616：一句话提示与「禁止联网」按钮同行——按钮收窄为固定宽度，
        # 不再横贯整行（原实测 1162×34），给 560px 高窗口省回一行。
        header = QLabel("拖入文件/文件夹即可批量脱敏；完成后可在「还原」页凭映射表还原出原文。")
        header.setStyleSheet(_QSS_HINT)
        header.setWordWrap(True)
        # r534（2026-11-29 用户令）：醒目位置放「禁止本项目联网」——
        # 完全离线铁律的系统级兜底（Windows 防火墙出站规则阻止本 exe）。
        b_fw = QPushButton("禁止联网")
        b_fw.setStyleSheet(
            "QPushButton{background:#c0392b;color:#ffffff;font-weight:700;"
            "font-size:13px;padding:8px 10px;border:none;border-radius:6px;}"
            "QPushButton:hover{background:#a93226;}"
            "QPushButton:pressed{background:#8f2a20;}")
        b_fw.setFixedWidth(96)
        b_fw.clicked.connect(self._open_firewall_dialog)
        self.btn_firewall = b_fw   # 持实例属性，防 GC 级联销毁
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        top_row.addWidget(header, 1)
        top_row.addWidget(b_fw, 0)
        root.addLayout(top_row)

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
        # r353（Z-0045）：版式划词补标——PDF 渲染图上拖选取词，一键进强制词库。
        b_mark = QPushButton("划词补标（PDF）")
        b_mark.clicked.connect(self._open_selection_mark)
        self.btn_selection_mark = b_mark   # 持实例属性，防 GC 级联销毁
        grid.addWidget(b_mark, 2, 0, 1, 2)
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
        clip_hint.setStyleSheet(_QSS_HINT)
        cv.addWidget(clip_hint)
        b_clip = QPushButton("打开剪贴板脱敏")
        b_clip.clicked.connect(self._open_clipboard_dialog)
        self.btn_clipboard = b_clip
        cv.addWidget(b_clip)
        lv.addWidget(g_clip, 0)  # 固定高度，不挤压文件列表

        split.addWidget(left)

        # —— 右栏：配置（r616 精简模式零滚动；完整模式用 QScrollArea 兜底） ——
        # 两个容器共用同一个 cfg_widget：切换模式时 reparent，控件实例不变。
        self._cfg_scroll = QScrollArea()
        self._cfg_scroll.setWidgetResizable(True)
        self._cfg_scroll.setFrameShape(QFrame.NoFrame)
        self._cfg_scroll.setMinimumWidth(460)
        cfg_widget = QWidget()
        self._cfg_widget = cfg_widget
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
        # r616：三个 box 提升为实例属性，可在「精简/完整」两模式间 reparent，
        # 控件实例与勾选状态全程不变（业务层 _collect_config 零改动）。
        self._box_strategy = self._build_strategy_box()
        self._box_ner = self._build_ner_box()
        self._box_options = self._build_options_box()
        self._box_types = self._build_types_box()
        self._cfg_layout = cfg_layout
        # 精简模式：主界面只留策略框 + 详细配置入口；完整模式：入口隐藏、三 box 归位。
        self._btn_detail = QPushButton("详细配置…")
        self._btn_detail.setToolTip(
            "打开 NER / 处理选项 / 实体类型的完整设置（完整模式下这些设置直接显示在主界面）。")
        self._btn_detail.clicked.connect(self._open_detail_config)
        cfg_layout.addWidget(self._box_strategy, 0, 0, 1, 2)
        cfg_layout.addWidget(self._btn_detail, 1, 0, 1, 2)
        # r616：精简模式右侧空白填充——「当前配置摘要」面板展示关键状态。
        self._lb_config_summary = QLabel("")
        self._lb_config_summary.setWordWrap(True)
        self._lb_config_summary.setStyleSheet(
            "QLabel{background:#f0f2f5;border:1px solid #e0e3e8;"
            "border-radius:6px;padding:10px 12px;color:#1f2329;font-size:12px;}")
        self._lb_config_summary.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        cfg_layout.addWidget(self._lb_config_summary, 2, 0, 1, 2)
        cfg_layout.setColumnStretch(0, 1)
        cfg_layout.setColumnStretch(1, 1)
        # 行权重：不给任何行拉伸 → 各行按内容高度紧凑排列，
        # 纵向余量全部留给滚动区顶部（首屏优先显示高频项）
        cfg_layout.setRowStretch(0, 0)
        cfg_layout.setRowStretch(1, 0)
        cfg_layout.setRowStretch(2, 0)
        # r616：默认「精简模式」——cfg_widget 直接放进 split（零滚动）；
        # 完整模式由 _apply_view_mode reparent 回 _cfg_scroll。
        self._cfg_scroll.setWidget(cfg_widget)
        self._cfg_host_scroll = self._cfg_scroll
        QTimer.singleShot(0, self._reset_settings_scroll)

        split.addWidget(cfg_widget)
        self._cfg_split = split

        split.setStretchFactor(0, 0)   # 左栏固定宽度
        split.setStretchFactor(1, 1)   # 右栏弹性
        root.addWidget(split, 3)

        # 执行栏
        self.btn_run = QPushButton("开始脱敏")
        self.btn_run.setMinimumWidth(120)
        # r149：动态脱敏预览——选中单个文件时内存脱敏预览（不落盘），确认后导出
        self.btn_preview = QPushButton("预览")
        self.btn_preview.setMinimumWidth(90)
        self.btn_preview.setToolTip(
            "选中单个文件时，内存脱敏预览（不落盘），确认后导出。")
        # r352：暂停/恢复——大批量分片运行中临时挂起子进程，让出电脑。
        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setMinimumWidth(90)
        self.btn_pause.setEnabled(False)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setMinimumWidth(90)
        self.btn_cancel.setEnabled(False)
        # r441：运行完毕后自动退出——批处理/还原/审计等主任务完成后关窗，
        # 适合无人值守或批量跑完即走；默认关（保持现状，不打扰交互用户）。
        self.ck_quit_on_done = QCheckBox("完成后退出")
        self.ck_quit_on_done.setToolTip(
            "勾选后，当前批处理跑完（成功或失败均算完毕）并关闭完成提示窗，"
            "程序自动退出。适合批量跑完即走；不勾选则保持界面。")
        self.btn_run.clicked.connect(self._run)
        self.btn_preview.clicked.connect(self._preview)
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_cancel.clicked.connect(self._cancel)
        hb = QHBoxLayout()
        hb.addWidget(self.btn_run)
        hb.addWidget(self.btn_preview)
        hb.addWidget(self.btn_pause)
        hb.addWidget(self.btn_cancel)
        hb.addWidget(self.ck_quit_on_done)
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
        # r616：隐藏时不再保留占位高度——真实字体下该 18px 会把
        # 1024×560 精简窗口顶到 585（实测），PDF 页进出时的行跳由
        # 固定窗口尺寸吸收（精简模式窗口本来就是固定的）。
        self.page_progress.setVisible(False)
        root.addWidget(self.page_progress)

        # r354：取消「处理小结」面板——运行中恒定不变易误导（用户以为统计卡住），
        # 完成后由弹窗展示完整统计（进度信息已有进度条承担）。
        root.addSpacing(6)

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
        # r473：策略增至 5 行——压缩行距与边距，保证配置区展开态不溢出
        # 1px 触发滚动条（r329 零滚动条守护）。
        f.setVerticalSpacing(2)
        f.setContentsMargins(8, 4, 8, 4)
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
            # r473：类型占位符（人名1/地址1/机构1…）。可读性优先，
            # 不等长版式会跳；.doc 二进制/OFD 在分发处 fail-closed 拒绝。
            # 文案刻意短——配置区零横向滚动守护（r329）对最小宽度敏感。
            ("类型占位符（人名1/地址1/机构1）", "placeholder"),
        ):
            rb = QRadioButton(label)
            if data == "pseudonym":
                rb.setChecked(True)
            self._strategy_data[rb] = data
            self._strategy_buttons.addButton(rb)
            f.addRow(rb)
        g.setToolTip(
            "假名替换＝去标识化，可凭映射表还原；等长遮罩不可逆但未做匿名化评价；"
            "公示隐名＝保留姓氏、其余逐字替换为「某」，同姓不同名会合并，不可还原；"
            "类型占位符＝「人名1/地址1/电话1/机构1」可读占位，不必严格等长"
            "（版式会跳，.doc 二进制/OFD 版式文档不支持，会拒绝处理）。\n"
            "各策略都不是《个人信息保护法》意义上的匿名化，对外公示前须人工复核，"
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
        # r465：文件/文件夹名称脱敏提到第一屏（用户指令：手写区 todo_input
        # 0-0006）——原藏在「高级选项」对话框里，用户不知道产物文件名已被
        # 脱敏、也无处一键关。放处理选项首位（首屏高频项），与高级对话框
        # 同一配置源（读点在 _collect_config，默认值仍出自 RedactConfig）。
        self.ck_redact_filenames = QCheckBox("文件/文件夹名称脱敏（默认开）")
        self.ck_redact_filenames.setChecked(bool(RedactConfig().redact_filenames))
        self.ck_redact_filenames.setToolTip(
            "对文件名/目录名里的敏感实体一并替换（与正文同一映射表，"
            "跨文件同原文同假名）。会改变输出路径，须重新定位产物；"
            "关闭后文件名保持原名（含明文敏感信息，请自行核查）。")
        self.ck_recursive = QCheckBox("递归子目录")
        self.ck_recursive.setChecked(True)
        self.ck_ocr = QCheckBox("启用 OCR（扫描件/图片识别）")
        self.ck_ocr.setChecked(True)
        self.ck_ocr.setToolTip(
            "OCR 是处理扫描页与独立图片的前提。关闭后扫描件不再识别、"
            "独立图片与扫描件开关会联动取消；文档内嵌图片将原样保留并在"
            "日志中明确警告（禁止外发）。")
        self.ck_meta = QCheckBox("清理文档属性（作者等）")
        self.ck_meta.setChecked(True)
        self.ck_com = QCheckBox("老式文档先转格式再脱敏（默认开）")
        self.ck_com.setChecked(bool(RedactConfig().use_com))
        self.ck_com.setToolTip(
            "旧版 .doc/.wps 先经本机 WPS/Word 转成新格式再脱敏，能处理内嵌照片。"
            "转换在独立子进程运行并带超时保护；本机无 Office 时自动回退原路径。"
            "\n产物格式（r535）：默认输出 .docx 现代格式；必须交付 .doc 原格式时，"
            "在配置文件设 doc_keep_legacy=true 转回原格式（原路径保留）。")
        # r447：用户重设格式开关口径——PDF/OFD 始终处理（不再暴露开关）；
        # 独立图片文件与 PDF 扫描页合并为一个「扫描件」开关，关 OCR 时联动
        # 取消。扫描件判定沿用 pdf_handler._has_text：文本层稀疏的页即扫描页，
        # 走光栅化+OCR 涂黑；文字页走文本层等长替换，不受此开关影响。
        self.ck_process_scans = QCheckBox("处理扫描件（独立图片 + PDF 扫描页）")
        self.ck_process_scans.setChecked(False)
        self.ck_process_scans.setToolTip(
            "勾选：独立图片文件与 PDF 中文本层稀疏的扫描页都做 OCR 识别并"
            "像素级涂黑（扫描页判定=无可复制文字的页）。\n"
            "取消勾选：独立图片不生成脱敏稿、不进产物；但 PDF 扫描页因不能"
            "单独删页，会原样留在脱敏稿中（含未脱敏图文、仅报告告警），"
            "这类产物禁止外发。\n"
            "文字型 PDF、OFD、Word 等文档始终处理，不受此开关影响。"
            "需先开启上方 OCR 开关；关闭 OCR 会自动取消本项。")
        # r447：内嵌图片/扫描页原样保留的显式警告——两种情况下产物都含
        # 未脱敏敏感信息，禁止外发（r446 已在实际产物写入时告警，这里前置）。
        self.lb_embedded_warn = QLabel(
            "⚠ 有未脱敏内容原样留在产物中（禁止外发），详见此项提示")
        self.lb_embedded_warn.setToolTip(
            "两种未处理情形：\n"
            "① 关闭 OCR：Word/PPT 等文档内嵌的照片（含证件信息）不脱敏；\n"
            "② 取消「处理扫描件」：PDF 扫描页不脱敏并原样留在产物中，"
            "独立图片则直接不进产物。\n"
            "请开启 OCR 并勾选扫描件后重跑，再对外提供。")
        self.lb_embedded_warn.setWordWrap(False)
        self.lb_embedded_warn.setStyleSheet("color: #b00;")
        self.lb_embedded_warn.setVisible(False)
        self.ck_ocr.toggled.connect(self._on_ocr_toggled)
        self.ck_process_scans.toggled.connect(
            lambda _checked: self._refresh_embedded_warning())
        # 初始化即按默认态求值（OCR 开、扫描件关 → 扫描页未处理 → 警告应显示）
        self._refresh_embedded_warning()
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
        # r466 修复：ck_ocr_sidecar / ck_ocr_sidecar_images 已移入下方
        # g_ocr 的 side_row（r447「OCR 开关集中一处」），不再进主网格——
        # 原实现两处都 addWidget，Qt 后加者胜，主网格 (3,1)/(4,0) 两格
        # 空置、face_row 行号按 9 个控件推导与实际 7 个不符。
        checks = (self.ck_redact_filenames,
                  self.ck_recursive, self.ck_meta, self.ck_com,
                  self.ck_detect_seals, self.cb_material_profile,
                  self.ck_formula_transform)
        for i, c in enumerate(checks):
            grid.addWidget(c, i // 2, i % 2)
        # P0 可读性：假名样式按钮放主网格 (3,1) 空置格——零新增行/列，
        # 守住 r138/r90 零滚动布局（NER 行塞第 4 个按钮会撑宽 59px 触发
        # 水平滚动条）。三页（脱敏/还原/复核）共享同一设置状态。
        self.btn_pseudonym_style = QPushButton("假名样式…")
        self.btn_pseudonym_style.setToolTip(
            "脱敏产物中假名的视觉样式：加粗/颜色/下划线/斜体（当前作用于 "
            "docx）。让脱敏部分一眼可辨，便于人工核对；默认全关，产物与"
            "历史版本逐字节一致。三页（脱敏/还原/复核）共用同一设置。")
        self.btn_pseudonym_style.clicked.connect(self._open_pseudonym_style)
        grid.addWidget(self.btn_pseudonym_style, len(checks) // 2, 1)
        # r125：肖像行放到复选框之后的下一行，行号按控件数推导。此前硬编码
        # 为 4，r121 增加复选框后与末行两个控件同格重叠，这里一并修正。
        face_row = QHBoxLayout()
        face_row.addWidget(QLabel("肖像处理："))
        face_row.addWidget(self.cb_face_mode, 1)
        grid.addLayout(face_row, (len(checks) + 1) // 2, 0, 1, 2)
        outer.addLayout(grid)

        # r447：OCR 相关开关集中一处（总开关→扫描件→文字版），去掉原
        # 「处理 PDF/OFD」开关（PDF/OFD 始终处理）。联动与警告见 _on_ocr_toggled。
        g_ocr = QGroupBox("扫描件与 OCR")
        ocr_box = QVBoxLayout(g_ocr)
        ocr_box.setContentsMargins(8, 4, 8, 4)
        ocr_box.setSpacing(2)
        ocr_row = QHBoxLayout()
        ocr_row.addWidget(self.ck_ocr)
        ocr_row.addWidget(self.ck_process_scans)
        ocr_box.addLayout(ocr_row)
        side_row = QHBoxLayout()
        side_row.addWidget(self.ck_ocr_sidecar)
        side_row.addWidget(self.ck_ocr_sidecar_images)
        ocr_box.addLayout(side_row)
        ocr_box.addWidget(self.lb_embedded_warn)
        outer.addWidget(g_ocr)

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
        lb_pdf.setStyleSheet(_QSS_HINT)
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
        self.cb_ner.addItem("最高召回（jieba+tagger-35m，最全但较慢）", "max_recall")
        self.cb_ner.addItem("关闭 NER（只跑规则层）", "off")
        f.addRow("模式：", self.cb_ner)
        self.ed_officers = QLineEdit()
        # r347：框被两个词库按钮挤窄，长 placeholder 显示不全（截图证实）→
        # 缩短为最短提示，完整用途与分隔规则移到 tooltip（悬浮可读）。
        self.ed_officers.setPlaceholderText("逗号分隔，例：张伟,李明")
        self.ed_officers.setToolTip(
            "填写本案必须脱敏的执法人员姓名，逗号分隔。\n"
            "命中在任意位置强制脱敏，按「执法人员」类型进报告与复核台。\n"
            "仅本批生效、不跨批次持久；不能压过白名单豁免。\n"
            "与「强制脱敏词库」不同：词库跨批持久、优先于白名单、兜底识别器漏掉的词。\n"
            "例：张伟,李 明,库尔班·买买提")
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
            "维护「必须脱敏」的词（本地纯文本文件，跨批次持久）。\n"
            "兜底识别器漏掉的词：项目代号、单位简称等；只补不抢，\n"
            "与已识别区间重叠则跳过；命中优先于白名单豁免。\n"
            "与「执法人员」栏不同：后者仅本批生效、按人名类型进报告。\n"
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
        # r347：密码框第一屏无说明，用户不知道强度规则 → placeholder + tooltip 双提示。
        # 规则权威源 redact/mapping.py validate_password：≥8 位且同时含字母与数字
        # （不强制大写/特殊符号）。
        self.ed_password.setPlaceholderText("≥8位，含字母和数字")
        self.ed_password.setToolTip(
            "映射表加密密码：至少 8 位，且同时包含字母和数字。\n"
            "不强制大写与特殊符号；密码是还原原文的唯一凭据，请务必记牢。"
            "映射表含真实敏感信息，不得随脱敏稿外发。")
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
        self.lb_ner_hint.setStyleSheet(_QSS_HINT)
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


    def _build_types_box(self) -> QGroupBox:
        """实体类型开关：默认启用项勾选，可选项（日期/金额/权属证书/坐标）不勾。

        复选框按 ENTITY_LABELS 声明顺序排列（默认项在前、可选项在后），
        tooltip 显示类型英文键（配合 CLI --entities 使用）。

        r391：全部实体类型统一进本面板（原 GUI_HIDDEN_TYPES 只配不显示，
        需手改 config.json）。36 项 6 列占 6 行，grid 包进 QScrollArea 限高
        200px：展开态不超小屏视口，行多时区域内滚动，折叠态高度不变。
        """
        from .config import DEFAULT_ENABLED

        g = QGroupBox("实体类型（不勾选即不脱敏该类信息）")
        self.ck_types = {}
        # r90：**只设一次布局**。此前先 setLayout(grid) 后又 QVBoxLayout(g)，
        # Qt 只保留最后一次 → 网格被丢弃、只剩按钮行（截图证实）。
        outer = QVBoxLayout()
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        inner = QWidget()
        grid = QGridLayout(inner)
        grid.setHorizontalSpacing(10)
        # r138：4 行复选框各让 1px，给展开态多留约 3px 纵向余量。
        grid.setVerticalSpacing(1)
        # r90：6 列（整行宽度下 22 项 = 4 行；半栏 3 列需 8 行会被裁）
        # r107：CUSTOM（强制脱敏词）不进类型开关——它由词库驱动而非识别器，
        # 勾选/取消都不影响词库命中，放这里会误导用户。
        # r391：GUI_HIDDEN_TYPES 其余类型取消隐藏，全部类型统一入口可配置。
        # r488：40 项（+产品名/登记证号/备案号/许可证号）6 列会到 7 行，
        # 撑破配置区零滚动条约束（r329 实测 widget 高超视口 5px）——
        # 改 7 列保持 6 行，行高与布局结构不变。
        cols = 7
        for i, (type_key, label) in enumerate(ENTITY_LABELS.items()):
            if type_key == "CUSTOM":
                continue
            ck = QCheckBox(label)
            ck.setChecked(type_key in DEFAULT_ENABLED)
            ck.setToolTip(type_key)
            self.ck_types[type_key] = ck
            grid.addWidget(ck, i // cols, i % cols)
        scroll = QScrollArea()
        scroll.setWidget(inner)
        scroll.setWidgetResizable(True)
        # 限高保护：6 行 ≈ 145px 自然展开刚显示全；小屏/窄窗时区域内部滚动，
        # 不把配置区整体撑出视口（r138/r329 零滚动条约束）。
        scroll.setMaximumHeight(170)
        outer.addWidget(scroll)
        # 底部一行：全选 / 全不选 / 仅默认（22 个复选框逐个点很费事）
        row = QHBoxLayout()
        row.setContentsMargins(0, 4, 0, 0)
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_def = QPushButton("仅默认启用")
        b_all.clicked.connect(lambda: self._set_all_types(True))
        b_none.clicked.connect(lambda: self._set_all_types(False))
        b_def.clicked.connect(self._set_default_types)
        for b in (b_all, b_none, b_def):
            row.addWidget(b)
        row.addStretch(1)
        outer.addLayout(row)

        # r90：默认**折叠**——22 项复选框占 146px，是配置区高度的主要来源，
        # 而 95% 的用户用默认启用集即可。折叠后标题显示「已启用 N/22」，
        # 需要调整时才展开。勾选状态在折叠期间完整保留。
        self.types_body = QWidget()
        self.types_body.setLayout(outer)
        self.types_body.setVisible(False)
        fold_row = QHBoxLayout()
        fold_row.setContentsMargins(0, 0, 0, 0)
        b_fold = QPushButton("展开调整 ▸")
        b_fold.setFlat(True)
        b_fold.setCursor(Qt.PointingHandCursor)
        b_fold.clicked.connect(self._toggle_types_body)
        self._btn_types_fold = b_fold
        self.lb_types_count = QLabel("")
        self.lb_types_count.setStyleSheet(_QSS_HINT)
        fold_row.addWidget(self.lb_types_count)
        fold_row.addStretch(1)
        fold_row.addWidget(b_fold)

        root_layout = QVBoxLayout(g)
        root_layout.setContentsMargins(8, 8, 8, 8)
        root_layout.setSpacing(1)
        root_layout.addLayout(fold_row)
        root_layout.addWidget(self.types_body)
        # 复选框状态变化时更新计数
        for ck in self.ck_types.values():
            ck.stateChanged.connect(self._update_types_count)
        self._update_types_count()
        # r536 合并：John 新增按钮后展开态该组box被父布局拉伸（163→210），
        # 配置区总高 757 > 视口 590 触发垂直滚动条。固定上限=折叠态高度，
        # 展开的实体类型由内部 QScrollArea 承载（本就可滚），父布局零增高。
        g.setMaximumHeight(165)
        return g

    def _toggle_types_body(self) -> None:
        """展开/折叠实体类型列表（r90）。"""
        show = not self.types_body.isVisible()
        self.types_body.setVisible(show)
        self._btn_types_fold.setText("收起 ▾" if show else "展开调整 ▸")

    def _update_types_count(self) -> None:
        """更新「已启用 N/22」摘要（r90）+ 刷新配置摘要面板。"""
        from .config import DEFAULT_ENABLED
        n = sum(1 for ck in self.ck_types.values() if ck.isChecked())
        self.lb_types_count.setText("已启用 %d / %d 类（默认 %d 类）"
                                    % (n, len(self.ck_types), len(DEFAULT_ENABLED)))
        self._refresh_config_summary()

    def _set_all_types(self, checked: bool) -> None:
        """批量勾选/取消全部实体类型（r90）。"""
        for ck in self.ck_types.values():
            ck.setChecked(checked)

    def _set_default_types(self) -> None:
        """恢复为「仅默认启用项勾选」（r90）。"""
        from .config import DEFAULT_ENABLED
        for key, ck in self.ck_types.items():
            ck.setChecked(key in DEFAULT_ENABLED)

    # ------------------------------------------------------------ 还原页

    def _build_restore_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(10)

        tip = QLabel("本工具默认不生成映射表；如需还原，请先在「脱敏」页勾选"
                     "「生成映射表（可还原）」并重新处理。\n"
                     "凭「脱敏稿 + 映射表 + 密码」还原出原文（仅假名替换模式可还原）；"
                     "还原产物仅限内部核对，切勿直接外发。")
        tip.setWordWrap(True)
        tip.setStyleSheet(_QSS_HINT)
        v.addWidget(tip)

        g = QGroupBox("还原设置")
        f = QFormLayout(g)

        self.ed_restore_inputs = QLineEdit()
        self.ed_restore_inputs.setPlaceholderText("待还原的文件或文件夹路径，多个用分号隔开")
        b_in = QPushButton("浏览…")
        b_in.clicked.connect(self._pick_restore)
        row_in = QHBoxLayout()
        row_in.addWidget(self.ed_restore_inputs, 1)
        row_in.addWidget(b_in)
        f.addRow("待还原：", row_in)

        self.ed_restore_map = QLineEdit()
        b_map = QPushButton("选择…")
        b_map.clicked.connect(self._pick_map)
        row_map = QHBoxLayout()
        row_map.addWidget(self.ed_restore_map, 1)
        row_map.addWidget(b_map)
        f.addRow("映射表：", row_map)

        self.ed_restore_pwd = QLineEdit()
        self.ed_restore_pwd.setEchoMode(QLineEdit.Password)
        f.addRow("密码：", self.ed_restore_pwd)
        v.addWidget(g)

        row_actions = QHBoxLayout()
        self.btn_restore = QPushButton("开始还原")
        self.btn_restore.setMinimumWidth(120)
        self.btn_restore.clicked.connect(self._restore)
        row_actions.addWidget(self.btn_restore)
        # r336 / Z-0044：AI 回稿回填——把 AI 返回的含假名文本换回原文。
        self.btn_ai_restore = QPushButton("AI 回稿回填…")
        self.btn_ai_restore.setToolTip(
            "粘贴 AI 返回的含假名文本，用产生该批假名的映射表换回原文；纯本地、不联网。")
        self.btn_ai_restore.clicked.connect(self._open_ai_restore_dialog)
        row_actions.addWidget(self.btn_ai_restore)
        # P0 可读性：假名样式按钮（与脱敏页共享同一设置状态）。
        self.btn_pseudonym_style_restore = QPushButton("假名样式…")
        self.btn_pseudonym_style_restore.setToolTip(
            "脱敏产物中假名的视觉样式（加粗/颜色/下划线/斜体），与脱敏页"
            "「假名样式…」共用同一设置。")
        self.btn_pseudonym_style_restore.clicked.connect(
            self._open_pseudonym_style)
        row_actions.addWidget(self.btn_pseudonym_style_restore)
        row_actions.addStretch(1)
        v.addLayout(row_actions)

        self.restore_log = QTextEdit()
        self.restore_log.setReadOnly(True)
        self.restore_log.setFont(QFont("Consolas", 9))
        v.addWidget(self.restore_log, 1)
        return w

    # ------------------------------------------------------------ 审计页

    def _build_audit_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(10)

        tip = QLabel("审计上一次（或某次）脱敏批处理的输出目录：\n"
                     "① 原文敏感串有没有残留在 `*_脱敏` 输出里；\n"
                     "② 假名之外的原文有没有被漏脱（引擎重扫描，已知假名会先-token化-，不误报）。")
        tip.setWordWrap(True)
        tip.setStyleSheet(_QSS_HINT)
        v.addWidget(tip)

        # r152 修复（真实功能 bug，r77 遗留）：g / f 原为局部父容器，构造
        # 函数返回后 Python wrapper 被 GC，shiboken 级联销毁 QFormLayout
        # 管理的全部 widget —— 实测 ed_audit_inputs / password / whitelist
        # 的 C++ 对象均 isValid()==False，审计页输入框与「浏览…」按钮在
        # 真实 GUI 里不可用。提升为实例属性保住引用即可，布局结构不变。
        self._audit_group = QGroupBox("审计设置")
        self._audit_form = QFormLayout(self._audit_group)
        f = self._audit_form

        # r152 修复：row_aud 原为局部 QHBoxLayout，函数返回后 Python 引用消失
        # 被 GC，Qt 级联销毁其管理的 ed_audit_inputs（C++ 对象失效），导致
        # 「浏览…」与审计输入框在离屏/真实运行中都不可用。把 layout 与按钮
        # 提升为实例属性保住引用，这是「父 QFormLayout 未正确接管所有权」的
        # 最小修复，不改布局结构（审计页不属于 r138 的 _cfg_scroll）。
        self.ed_audit_inputs = QLineEdit()
        self.ed_audit_inputs.setPlaceholderText("脱敏输出所在的根目录（含 *_脱敏 文件 + 脱敏映射表.map）")
        self._btn_audit_pick = QPushButton("浏览…")
        self._btn_audit_pick.clicked.connect(self._pick_audit_dir)
        self._audit_row = QHBoxLayout()
        self._audit_row.addWidget(self.ed_audit_inputs, 1)
        self._audit_row.addWidget(self._btn_audit_pick)
        f.addRow("输出目录：", self._audit_row)

        self.ed_audit_password = QLineEdit()
        self.ed_audit_password.setEchoMode(QLineEdit.Password)
        f.addRow("映射表密码：", self.ed_audit_password)

        self.ed_audit_whitelist = QLineEdit()
        self.ed_audit_whitelist.setPlaceholderText("例：县人民法院（额外白名单词）")
        f.addRow("额外白名单：", self.ed_audit_whitelist)

        self.btn_audit = QPushButton("开始审计")
        self.btn_audit.setMinimumWidth(120)
        self.btn_audit.clicked.connect(self._audit)
        # J-0273：文档级泄漏门禁（业务逻辑在 audit_gate，GUI 只接线）。
        self.btn_audit_gate = QPushButton("生成门禁判定")
        self.btn_audit_gate.setToolTip(
            "按文档级口径判定上一次审计结果：任一份文档有残留或不可判定即不合格，\n"
            "PDF 产物还须逐份完成渲染页复核确认后才算发布通过。需先点「开始审计」。")
        self.btn_audit_gate.clicked.connect(self._audit_gate_build)
        self.btn_audit_ack = QPushButton("渲染复核确认…")
        self.btn_audit_ack.setToolTip(
            "对 PDF 产物逐份确认已完成人工渲染页复核（红章/图片/签名等渲染层\n"
            "残留无法被文本抽取发现，须人工查看渲染页）。")
        self.btn_audit_ack.clicked.connect(self._audit_gate_acknowledge)
        # J-0285：审计证明文件导出（指纹+分类计数+门禁结论，零明文）。
        self.btn_audit_export = QPushButton("导出证明文件…")
        self.btn_audit_export.setToolTip(
            "把上一次审计结果导出为可交付的 JSON 证明文件：逐文件 SHA256 指纹、\n"
            "分类计数与文档级门禁结论。零明文（路径只出指纹），可用「生成完整性\n"
            "清单」复算核对。须先点「开始审计」。")
        self.btn_audit_export.clicked.connect(self._audit_export_proof)
        # J-0291：审计报告对比（整改前后有效性证据，GB/T 46903 整改台账）。
        self.btn_audit_diff = QPushButton("对比上次报告")
        self.btn_audit_diff.setToolTip(
            "把本次审计结果与会话内上一次审计对比：泄漏新增/解决/持续计数与\n"
            "各项计数变化，用于整改复测闭环。零明文（路径只出指纹、命中词\n"
            "不出现）。须在本会话内审计过两次。")
        self.btn_audit_diff.clicked.connect(self._audit_diff_last)
        row_gate = QHBoxLayout()
        row_gate.addWidget(self.btn_audit)
        row_gate.addStretch(1)
        row_gate.addWidget(self.btn_audit_gate)
        row_gate.addWidget(self.btn_audit_ack)
        row_gate.addWidget(self.btn_audit_export)
        row_gate.addWidget(self.btn_audit_diff)
        v.addLayout(row_gate)
        self._last_audit_report = None
        self._release_gate = None
        self._prev_audit_report = None

        # r152：离线完整性清单入口。放在「审计」标签页内部（该页不属于
        # r138 测量的 _cfg_scroll 配置区，也不新增标签页），复用上面的
        # 输出目录输入框与下面的日志区，仅新增 2 个按钮 + 1 个 GroupBox，
        # 不触碰零滚动条布局。默认不点击即零行为、零联网、零原文落盘。
        self._integrity_group = QGroupBox(
            "离线完整性清单（r151 · 独立工具，不影响脱敏链路）")
        self._integrity_layout = QVBoxLayout(self._integrity_group)
        self._integrity_layout.setSpacing(6)
        self._integrity_tip = QLabel(
            "对上方「输出目录」生成 SHA256 哈希链清单 / 复算校验产物是否被改动。"
            "清单与报告可复算、零原文；不是电子签章或可信时间戳。")
        self._integrity_layout.addWidget(self._integrity_tip)
        self._integrity_row = QHBoxLayout()
        self.btn_integrity_create = QPushButton("生成完整性清单")
        self.btn_integrity_create.clicked.connect(self._integrity_create)
        self.btn_integrity_verify = QPushButton("校验完整性清单")
        self.btn_integrity_verify.clicked.connect(self._integrity_verify)
        self._integrity_row.addWidget(self.btn_integrity_create)
        self._integrity_row.addWidget(self.btn_integrity_verify)
        self._integrity_row.addStretch(1)
        self._integrity_layout.addLayout(self._integrity_row)
        v.addWidget(self._integrity_group)

        self.audit_log = QTextEdit()
        self.audit_log.setReadOnly(True)
        self.audit_log.setFont(QFont("Consolas", 9))
        v.addWidget(self.audit_log, 1)
        return w

    def _pick_audit_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择脱敏输出根目录")
        if d:
            self.ed_audit_inputs.setText(d)

    def _audit(self) -> None:
        from .audit import audit_verify

        d = self.ed_audit_inputs.text().strip()
        if not d or not os.path.isdir(d):
            QMessageBox.information(self, "提示", "请填写脱敏输出的根目录")
            return
        if self._worker is not None:
            return
        # r409：audit_verify 含全目录重扫描（IO+引擎），主线程跑会冻结 UI——
        # 迁入 Worker；参数在主线程取快照，日志经 logLine 信号回传。
        if hasattr(self, "btn_integrity_create"):
            self.btn_integrity_create.setEnabled(False)
            self.btn_integrity_verify.setEnabled(False)
        self.btn_audit.setEnabled(False)
        self.audit_log.clear()
        # 新审计开始：上一轮报告与门禁判定全部失效（结果须与审计一一对应）。
        # J-0291：旧报告移入 _prev（会话内对比用），不落盘零明文风险。
        self._prev_audit_report = getattr(self, "_last_audit_report", None)
        self._last_audit_report = None
        self._release_gate = None
        self.audit_log.append(f"[audit] 审计目录：{d}")
        password = self.ed_audit_password.text()
        whitelist = [w.strip() for w in self.ed_audit_whitelist.text().split(",")
                     if w.strip()]

        def fn(log, progress, cancel, page_progress=None):
            return audit_verify(
                d, password=password, whitelist_words=whitelist,
                no_run=True, log=log,
            )

        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self.audit_log.append)
        w.finishedWith.connect(self._audit_done)
        w.failed.connect(self._audit_failed)
        self._worker = w
        self._retired_workers.append(w)
        w.start()

    def _audit_done(self, report) -> None:
        self._release_worker()
        self._last_audit_report = report
        self.audit_log.append("")
        self.audit_log.append(report.render())
        # r401/r405：摘要带上「无法判定」计数——passed=False 时用户需要
        # 区分是真泄漏、重扫描遗漏、还是抽取失败须人工复核。
        QMessageBox.information(self, "审计完成",
                                f"通过={report.passed}，真泄漏={report.total_true}，"
                                f"重扫描遗漏={report.re_scan_hits}，"
                                f"无法判定={len(report.unverifiable)}")
        self.btn_audit.setEnabled(True)
        if hasattr(self, "btn_integrity_create"):
            self.btn_integrity_create.setEnabled(True)
            self.btn_integrity_verify.setEnabled(True)

    def _audit_diff_last(self) -> None:
        """J-0291：本次审计 vs 会话内上一次审计（整改复测闭环，零明文）。"""
        from .audit_proof import diff_reports

        prev = getattr(self, "_prev_audit_report", None)
        curr = getattr(self, "_last_audit_report", None)
        if prev is None or curr is None:
            QMessageBox.information(
                self, "提示", "须在本会话内审计两次后才能对比"
                "（当前对比的是最近两次结果）。")
            return
        d = diff_reports(prev, curr)
        self.audit_log.append("")
        self.audit_log.append("[对比] 最近两次审计（整改复测）：")
        self.audit_log.append(
            "  泄漏：解决 %d，新增 %d，持续 %d（改进=%s）"
            % (d["leaks_resolved"], d["leaks_new"], d["leaks_persist"],
               "是" if d["improved"] else "否"))
        self.audit_log.append(
            "  计数变化字段：%s" % ("、".join(d["changed_fields"])
                                    if d["changed_fields"] else "无"))
        for k in ("files_checked", "leaks_total", "whitelist_total",
                  "re_scan_total", "unverifiable_total"):
            self.audit_log.append(
                "  %s：%s → %s" % (k, d["prev_counts"][k],
                                   d["curr_counts"][k]))
        QMessageBox.information(
            self, "审计报告对比",
            "泄漏：解决 %d / 新增 %d / 持续 %d；%s"
            % (d["leaks_resolved"], d["leaks_new"], d["leaks_persist"],
               "整改有效" if d["improved"] else "未见改善，须复核整改措施"))

    def _audit_failed(self, tb: str) -> None:
        self._release_worker()
        self.audit_log.append(tb)
        last = tb.splitlines()[-1] if tb.splitlines() else "未知错误"
        QMessageBox.critical(self, "审计出错", last)
        self.btn_audit.setEnabled(True)
        if hasattr(self, "btn_integrity_create"):
            self.btn_integrity_create.setEnabled(True)
            self.btn_integrity_verify.setEnabled(True)

    def _audit_gate_build(self) -> None:
        """J-0273：按文档级口径判定上一次审计结果（任一残留/不可判定 → 不合格）。"""
        from .audit_gate import ReleaseGate, document_verdicts

        report = getattr(self, "_last_audit_report", None)
        if report is None:
            QMessageBox.information(self, "提示", "请先「开始审计」，再生成门禁判定。")
            return
        gate = ReleaseGate(document_verdicts(report))
        self._release_gate = gate
        self.audit_log.append("")
        self.audit_log.append("[门禁] 文档级判定（任一残留/不可判定 → 该文档不合格）：")
        for v in gate.verdicts:
            state = "合格" if v.passed else "不合格"
            pages = "，%d 页" % v.pages if v.pages >= 0 else ""
            self.audit_log.append(
                "  %s（%s%s）：泄漏 %d，重扫描 %d，不可判定 %s → %s"
                % (os.path.basename(v.file), v.file_ext or "(无扩展名)", pages,
                   v.leaks, v.re_scan, "是" if v.unverifiable else "否", state))
        s = gate.summary()
        self.audit_log.append(
            "[门禁] 汇总：文档 %d/%d 合格，泄漏合计 %d，重扫描合计 %d，"
            "不可判定 %d，PDF 渲染复核待确认 %d 份，发布门禁%s"
            % (s["docs_pass"], s["docs_total"], s["leaks_total"],
               s["re_scan_total"], s["unverifiable_total"],
               s["pdf_render_pending"], "通过" if s["release_ready"] else "未通过"))
        QMessageBox.information(
            self, "文档级门禁",
            "合格 %d/%d 份；PDF 渲染复核待确认 %d 份；发布门禁%s。"
            % (s["docs_pass"], s["docs_total"], s["pdf_render_pending"],
               "通过" if s["release_ready"] else "未通过"))

    def _audit_gate_acknowledge(self) -> None:
        """J-0273：逐份确认 PDF 渲染页人工复核完成（文本抽取通过 ≠ 渲染层无残留）。"""
        gate = getattr(self, "_release_gate", None)
        if gate is None:
            QMessageBox.information(self, "提示", "请先「生成门禁判定」。")
            return
        pending = gate.render_pending
        if not pending:
            QMessageBox.information(
                self, "提示", "没有待确认的 PDF 渲染复核（全部已确认或本批无 PDF 产物）。")
            return
        names = [os.path.basename(v.file) for v in pending]
        sel, ok = QInputDialog.getItem(
            self, "渲染复核确认",
            "选择已完成人工渲染页复核的 PDF（逐份确认）：",
            names, 0, False)
        if not ok:
            return
        gate.acknowledge_render(pending[names.index(sel)].file)
        self.audit_log.append("[门禁] 渲染复核已确认：%s（剩余待确认 %d 份）"
                              % (sel, len(gate.render_pending)))
        if gate.release_ready:
            self.audit_log.append("[门禁] 发布门禁通过：全部文档合格且渲染复核已完成。")
            QMessageBox.information(
                self, "发布门禁", "通过：全部文档合格且 PDF 渲染复核已完成。")

    def _audit_export_proof(self) -> None:
        """J-0285：导出审计证明文件（指纹+分类计数+门禁结论，零明文 JSON）。"""
        from .audit_proof import build_proof, write_proof

        report = getattr(self, "_last_audit_report", None)
        if report is None:
            QMessageBox.information(self, "提示", "请先「开始审计」，再导出证明文件。")
            return
        gate = getattr(self, "_release_gate", None)
        default_name = time.strftime("审计证明_%Y%m%d_%H%M%S.json")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出审计证明文件", default_name,
            "JSON 证明文件 (*.json);;所有文件 (*)")
        if not path:
            return
        proof = build_proof(report, gate=gate,
                            created=time.strftime("%Y-%m-%d %H:%M:%S"))
        write_proof(proof, path)
        n_docs = len(proof["documents"])
        self.audit_log.append(
            "[证明] 已导出：%s（文档 %d 份，门禁%s生成，发布结论 %s）"
            % (os.path.basename(path), n_docs,
               "已" if gate is not None else "未",
               "通过" if proof["release_ready"] else
               ("未通过" if gate is not None else "未判定")))
        QMessageBox.information(
            self, "审计证明文件",
            "已导出：%s\n文档 %d 份；零明文（路径只出指纹），"
            "可用「生成完整性清单」复算核对。"
            % (path, n_docs))

    # -------------------------------------------------- 离线完整性清单（r152）

    def _integrity_dir(self) -> str:
        """取审计页的输出目录并校验；无效时提示并返回空串。"""
        d = self.ed_audit_inputs.text().strip()
        if not d or not os.path.isdir(d):
            QMessageBox.information(self, "提示", "请先在上方填写脱敏输出的根目录")
            return ""
        return d

    def _integrity_create(self) -> None:
        """生成离线完整性清单（显式点击才执行，默认零行为）。

        r409：create_manifest 遍历全目录逐文件哈希，主线程跑会冻结 UI——迁 Worker。
        """
        from . import integrity

        d = self._integrity_dir()
        if not d:
            return
        if self._worker is not None:
            return
        self.btn_integrity_create.setEnabled(False)
        self.btn_integrity_verify.setEnabled(False)
        self.audit_log.append(f"[integrity] 正在生成清单：{d}")

        def fn(log, progress, cancel, page_progress=None):
            return integrity.create_manifest(d)

        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self.audit_log.append)
        w.finishedWith.connect(self._integrity_create_done)
        w.failed.connect(self._integrity_failed)
        self._worker = w
        self._retired_workers.append(w)
        w.start()

    def _integrity_create_done(self, result) -> None:
        from . import integrity

        self._release_worker()
        target, manifest = result
        s = manifest["summary"]  # type: ignore[index]
        self.audit_log.append("")
        self.audit_log.append("[integrity] 完整性清单已生成")
        self.audit_log.append(f"  路径：{target}")
        self.audit_log.append(f"  纳入文件数：{s['file_count']}")    # type: ignore[index]
        self.audit_log.append(f"  总字节数：{s['total_bytes']}")     # type: ignore[index]
        self.audit_log.append(f"  批次聚合哈希：{s['batch_digest']}")  # type: ignore[index]
        self.audit_log.append("  建议：把批次聚合哈希抄录到与产物分开保管的介质作外部信任锚点。")
        self.audit_log.append("  边界：" + integrity.DISCLAIMER)
        QMessageBox.information(
            self, "生成完成",
            f"已生成 {integrity.MANIFEST_FILENAME}\n"
            f"纳入 {s['file_count']} 个文件"  # type: ignore[index]
        )
        self.btn_integrity_create.setEnabled(True)
        self.btn_integrity_verify.setEnabled(True)

    def _integrity_verify(self) -> None:
        """复算校验完整性清单（显式点击才执行）。

        r409：verify_manifest 同样全目录重算哈希，迁 Worker。
        """
        from . import integrity

        d = self._integrity_dir()
        if not d:
            return
        if self._worker is not None:
            return
        self.btn_integrity_create.setEnabled(False)
        self.btn_integrity_verify.setEnabled(False)
        self.audit_log.append(f"[integrity] 正在校验清单：{d}")

        def fn(log, progress, cancel, page_progress=None):
            return integrity.verify_manifest(d)

        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self.audit_log.append)
        w.finishedWith.connect(self._integrity_verify_done)
        w.failed.connect(self._integrity_failed)
        self._worker = w
        self._retired_workers.append(w)
        w.start()

    def _integrity_verify_done(self, report) -> None:
        self._release_worker()
        self.audit_log.append("")
        self.audit_log.append(report.render())
        QMessageBox.information(
            self, "校验完成",
            "一致（产物未被改动）" if report.passed else
            f"发现差异：改动 {len(report.changed)} / 新增 {len(report.added)}"
            f" / 缺失 {len(report.missing)}"
        )
        self.btn_integrity_create.setEnabled(True)
        self.btn_integrity_verify.setEnabled(True)

    def _integrity_failed(self, tb: str) -> None:
        self._release_worker()
        last = tb.splitlines()[-1] if tb.splitlines() else "未知错误"
        if "FileNotFoundError" in tb:
            self.audit_log.append("[integrity] 清单文件不存在，请先点「生成完整性清单」。")
            QMessageBox.information(self, "提示", "清单文件不存在，请先生成。")
        else:
            self.audit_log.append(f"[integrity] 失败：{last}")
            QMessageBox.critical(self, "完整性操作失败", last)
        self.btn_integrity_create.setEnabled(True)
        self.btn_integrity_verify.setEnabled(True)

    # ------------------------------------------------------------ 复核页（r102）

    def _build_review_tab(self) -> QWidget:
        """交互式人工复核工作台（r102）。

        仅当「脱敏」页勾选「生成映射表」并跑出 .map 后可载入条目复核；
        默认不生成映射表时此处无数据可载，与 r93「默认不可还原」口径一致。
        复核稿从【源文件】重跑生成，仅被改动的条目使用新值，其余与正常脱敏一致。
        """
        # r177：用 QScrollArea 包裹整个内容。复核页控件较多（设置 / 表格 /
        # 批量 / 进度 / 补录 / 日志 / 进度条），窗口较矮时底部会被截断且无滚动；
        # 包裹后内容超高可滚动，与「脱敏」页（r90 已用 QScrollArea）保持一致。
        # r616：去掉整页 QScrollArea（精简模式零滚动条）；低频区块收进弹窗。
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(6)

        tip = QLabel(
            "复核台依赖落盘映射表：仅当「脱敏」页勾选「生成映射表」并跑出 .map 后，"
            "这里才能载入条目复核。默认不生成映射表时无数据可载。\n"
            "复核稿从【源文件】重跑生成，仅改动条目用新值；复核记录/产物须本机保管、"
            "不得随脱敏稿外发。批量/撤销/进度/补录见「复核工具…」。")
        tip.setWordWrap(True)
        tip.setStyleSheet(_QSS_HINT)
        v.addWidget(tip)

        g = QGroupBox("复核设置")
        f = QFormLayout(g)
        self.ed_review_map = QLineEdit()
        self.ed_review_map.setPlaceholderText("选择脱敏输出的 脱敏映射表.map")
        b_map = QPushButton("选择…")
        b_map.clicked.connect(self._pick_review_map)
        row_map = QHBoxLayout()
        row_map.addWidget(self.ed_review_map, 1)
        row_map.addWidget(b_map)
        f.addRow("映射表：", row_map)

        self.ed_review_pwd = QLineEdit()
        self.ed_review_pwd.setEchoMode(QLineEdit.Password)
        f.addRow("映射表密码：", self.ed_review_pwd)

        self.ed_review_source = QLineEdit()
        self.ed_review_source.setPlaceholderText("原始待脱敏源（文件夹或文件），用于重跑生成复核稿")
        b_src = QPushButton("浏览文件夹…")
        b_src.clicked.connect(self._pick_review_source_dir)
        b_src_file = QPushButton("浏览文件…")
        b_src_file.clicked.connect(self._pick_review_source_file)
        row_src = QHBoxLayout()
        row_src.addWidget(self.ed_review_source, 1)
        row_src.addWidget(b_src)
        row_src.addWidget(b_src_file)
        f.addRow("源文件：", row_src)
        # P0 可读性：假名样式按钮（与脱敏/还原页共享同一设置状态）。
        row_style = QHBoxLayout()
        self.btn_pseudonym_style_review = QPushButton("假名样式…")
        self.btn_pseudonym_style_review.setToolTip(
            "脱敏产物中假名的视觉样式（加粗/颜色/下划线/斜体），与脱敏页"
            "「假名样式…」共用同一设置；复核稿重跑时同样生效。")
        self.btn_pseudonym_style_review.clicked.connect(
            self._open_pseudonym_style)
        row_style.addWidget(self.btn_pseudonym_style_review)
        row_style.addStretch(1)
        f.addRow("假名样式：", row_style)
        v.addWidget(g)

        hb = QHBoxLayout()
        self.btn_review_load = QPushButton("载入映射表")
        self.btn_review_load.clicked.connect(self._review_load)
        self.btn_review_all_keep = QPushButton("全部设为保留")
        self.btn_review_all_keep.clicked.connect(self._review_all_keep)
        # J-0258：风险排序 + 低风险自动批准（业务逻辑在 review_risk，GUI 只接线）。
        self.btn_review_risk_sort = QPushButton("按风险排序")
        self.btn_review_risk_sort.setToolTip(
            "按风险分降序重排复核列表：证件/人名等直接标识符与长文本优先，\n"
            "同分保持原序；AI 建议列与撤销栈同步重排，排序不改变任何决策。")
        self.btn_review_risk_sort.clicked.connect(self._review_sort_by_risk)
        self.btn_review_auto_approve = QPushButton("自动批准低风险")
        self.btn_review_auto_approve.setToolTip(
            "标出低风险保留项（如短日期/金额）无需逐条确认，并选中第一条\n"
            "需人工复核的行；证件/人名等直接标识符与回填/改名决策永不自动批准。")
        self.btn_review_auto_approve.clicked.connect(self._review_auto_approve)
        self.btn_review_record = QPushButton("导出复核记录")
        self.btn_review_record.clicked.connect(self._review_export_record)
        self.btn_review_export = QPushButton("导出复核稿")
        self.btn_review_export.clicked.connect(self._review_export)
        hb.addWidget(self.btn_review_load)
        hb.addWidget(self.btn_review_all_keep)
        hb.addWidget(self.btn_review_risk_sort)
        hb.addWidget(self.btn_review_auto_approve)
        hb.addStretch(1)
        hb.addWidget(self.btn_review_record)
        hb.addWidget(self.btn_review_export)
        v.addLayout(hb)

        # r149 路线 C：AI 辅助复核（本地模型，离线）。默认关、绝不自动套用决策。
        self._review_box_ai = QGroupBox("AI 辅助复核（路线 C，本地模型，离线）")
        ga = self._review_box_ai
        fa = QFormLayout(ga)
        row_ai = QHBoxLayout()
        self.cb_review_ai = QCheckBox("启用 AI 辅助建议")
        self.cb_review_ai.setToolTip(
            "勾选后点击「生成 AI 建议」：基于本地规则 + 可选 jieba 分词，\n"
            "对每条复核项给出提示/建议（如审判人员姓名通常应保留）。\n"
            "AI 仅标记，绝不自动套用决策；是否采纳由你在表格里点「采纳选中行建议」。")
        self.cb_review_ai_thulac = QCheckBox("分词精检(jieba)")
        self.cb_review_ai_thulac.setToolTip(
            "启用 jieba 分词做二次提示（如人名里混入地名/机构片段）。\n"
            "首次会加载本地模型，稍慢；不勾则仅用纯规则。")
        self.btn_review_ai_gen = QPushButton("生成 AI 建议")
        self.btn_review_ai_gen.clicked.connect(self._review_ai_gen)
        self.btn_review_ai_apply = QPushButton("采纳选中行建议")
        self.btn_review_ai_apply.clicked.connect(self._review_ai_apply)
        self.btn_review_ai_apply.setEnabled(False)
        row_ai.addWidget(self.cb_review_ai)
        row_ai.addWidget(self.cb_review_ai_thulac)
        row_ai.addWidget(self.btn_review_ai_gen)
        row_ai.addWidget(self.btn_review_ai_apply)
        row_ai.addStretch(1)
        fa.addRow(row_ai)

        # r149 路线 C：第 6 列「AI 建议」（默认关，绝不自动套用决策）。
        self.review_table = QTableWidget(0, 6)
        self.review_table.setHorizontalHeaderLabels(
            ["类型", "原文（归一化）", "默认假名", "决策", "自定义值", "AI 建议"])
        self.review_table.horizontalHeader().setStretchLastSection(True)
        self.review_table.setColumnWidth(0, 90)
        self.review_table.setColumnWidth(1, 200)
        self.review_table.setColumnWidth(2, 160)
        self.review_table.setColumnWidth(3, 120)
        self.review_table.setColumnWidth(4, 160)
        # r131：支持多行选中，供「批量同代号」使用（按行选，不含表头）。
        self.review_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.review_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        # J-0290：键盘优先 triage——表格聚焦时 A=保留假名 R=回填原文 Z=预览。
        # eventFilter 只在 review_table 有焦点时拦截按键，输入框打字不受影响。
        self.review_table.installEventFilter(self)
        self.review_table.setToolTip(
            "键盘操作（表格聚焦时）：A=保留假名（通过）· R=回填原文 · Z=预览详情；\n"
            "裁决后自动跳到下一行。方向键/Home/End 照常导航。")
        v.addWidget(self.review_table, 1)

        # r131：批量同代号 + 撤销栈（纯内存，不落盘）。
        self._review_box_batch = QGroupBox("批量与撤销（r131）")
        gb = self._review_box_batch
        fb = QFormLayout(gb)
        row_batch = QHBoxLayout()
        self.ed_batch_alias = QLineEdit()
        self.ed_batch_alias.setPlaceholderText("选中多行后填写统一代号，如「某某甲」")
        self.btn_review_batch = QPushButton("批量设为同一代号")
        self.btn_review_batch.clicked.connect(self._review_batch_apply)
        row_batch.addWidget(self.ed_batch_alias, 1)
        row_batch.addWidget(self.btn_review_batch)
        fb.addRow("批量代号：", row_batch)
        row_undo = QHBoxLayout()
        self.btn_review_undo = QPushButton("撤销")
        self.btn_review_redo = QPushButton("重做")
        self.btn_review_undo.clicked.connect(self._review_undo)
        self.btn_review_redo.clicked.connect(self._review_redo)
        row_undo.addWidget(self.btn_review_undo)
        row_undo.addWidget(self.btn_review_redo)
        row_undo.addStretch(1)
        fb.addRow("决策历史：", row_undo)

        # r131：复核进度显式开关。默认关时按钮禁用、不写盘、不读盘。
        self._review_box_progress = QGroupBox("复核进度（r131）")
        gp = self._review_box_progress
        fp = QFormLayout(gp)
        self.cb_review_progress = QCheckBox(
            "允许保存 / 恢复复核进度（只记录决策，绝不含原文）")
        self.cb_review_progress.setChecked(False)
        self.cb_review_progress.toggled.connect(self._review_progress_toggled)
        fp.addRow(self.cb_review_progress)
        row_prog = QHBoxLayout()
        self.btn_review_progress_save = QPushButton("保存进度")
        self.btn_review_progress_restore = QPushButton("恢复进度")
        self.btn_review_progress_save.clicked.connect(self._review_progress_save)
        self.btn_review_progress_restore.clicked.connect(self._review_progress_restore)
        self.btn_review_progress_save.setEnabled(False)
        self.btn_review_progress_restore.setEnabled(False)
        row_prog.addWidget(self.btn_review_progress_save)
        row_prog.addWidget(self.btn_review_progress_restore)
        row_prog.addStretch(1)
        fp.addRow(row_prog)

        # r104：人工补录漏项——复核人指出识别器漏掉的实体，
        # 重跑时引擎对漏检的出现位置主动补缺（填补缝隙，不碰已脱敏区间）。
        self._review_box_manual = QGroupBox("人工补录漏项（r104）")
        gm = self._review_box_manual
        fm = QFormLayout(gm)
        self.cb_manual_type = QComboBox()
        for t, lab in ENTITY_LABELS.items():
            self.cb_manual_type.addItem(lab, t)
        self.ed_manual_text = QLineEdit()
        self.ed_manual_text.setPlaceholderText("源文件中真实存在的文本（如漏识别的人名 / 地址片段）")
        self.ed_manual_pseudo = QLineEdit()
        self.ed_manual_pseudo.setPlaceholderText("留空 = 按类型自动生成假名；填写 = 自定义替换值")
        fm.addRow("实体类型：", self.cb_manual_type)
        fm.addRow("原文：", self.ed_manual_text)
        fm.addRow("替换值：", self.ed_manual_pseudo)
        hm = QHBoxLayout()
        self.btn_manual_add = QPushButton("添加补录")
        self.btn_manual_add.clicked.connect(self._review_manual_add)
        self.btn_manual_del = QPushButton("删除选中")
        self.btn_manual_del.clicked.connect(self._review_manual_del)
        hm.addWidget(self.btn_manual_add)
        hm.addWidget(self.btn_manual_del)
        hm.addStretch(1)
        fm.addRow(hm)
        self.manual_list = QListWidget()
        self.manual_list.setMaximumHeight(96)
        fm.addRow(self.manual_list)

        self.review_log = QTextEdit()
        self.review_log.setReadOnly(True)
        self.review_log.setFont(QFont("Consolas", 9))
        self.review_log.setMaximumHeight(88)
        v.addWidget(self.review_log)

        self.review_progress = QProgressBar()
        self.review_progress.setTextVisible(True)
        self.review_progress.setFormat("%p%")
        v.addWidget(self.review_progress)

        self.review_pairs: list = []      # 当前载入的原始 ReviewPair 列表
        self.review_rows: list = []       # 每行控件：(combo, custom_edit)
        self.review_manuals: list = []    # r104：人工补录条目 ManualEntry 列表
        self.review_history = None        # r131：撤销栈，载入映射表时初始化
        self._review_guard = False        # r131：程序化改控件时抑制信号重复入栈
        self._review_root = w
        self._review_layout = v
        # r616：低频区块默认进「复核工具」弹窗；完整模式由 _apply_review_mode 归位。
        self._review_tool_dlg = QDialog(self)
        self._review_tool_dlg.setWindowTitle("复核工具（AI 建议 / 批量撤销 / 进度 / 补录）")
        self._review_tool_dlg.resize(760, 620)
        tool_outer = QVBoxLayout(self._review_tool_dlg)
        tool_outer.setContentsMargins(10, 10, 10, 10)
        tool_sa = QScrollArea()
        tool_sa.setWidgetResizable(True)
        tool_sa.setFrameShape(QFrame.NoFrame)
        tool_host = QWidget()
        tool_lay = QVBoxLayout(tool_host)
        tool_lay.setContentsMargins(0, 0, 0, 0)
        tool_lay.setSpacing(8)
        tool_sa.setWidget(tool_host)
        tool_outer.addWidget(tool_sa)
        tool_row = QHBoxLayout()
        tool_close = QPushButton("完成")
        tool_close.clicked.connect(self._review_tool_dlg.accept)
        tool_row.addStretch(1)
        tool_row.addWidget(tool_close)
        tool_outer.addLayout(tool_row)
        self._review_tool_host = tool_host
        self._review_tool_layout = tool_lay
        # 「复核工具…」入口按钮放在按钮行（hb）末尾，任何模式都可打开。
        self._btn_review_tool = QPushButton("复核工具…")
        self._btn_review_tool.clicked.connect(self._open_review_tools)
        hb.addWidget(self._btn_review_tool)
        self._reparent_review_boxes(True)
        return w

    def _open_review_tools(self) -> None:
        """打开复核工具弹窗（AI 建议 / 批量撤销 / 进度 / 补录）。"""
        self._review_tool_dlg.exec()

    def _reparent_review_boxes(self, compact: bool) -> None:
        """在精简/完整模式间搬运四个低频区块，控件实例与状态全程不变。"""
        lay = getattr(self, "_review_layout", None)
        if lay is None:
            return
        boxes = (self._review_box_ai, self._review_box_batch,
                 self._review_box_progress, self._review_box_manual)
        if compact:
            host_lay = self._review_tool_layout
            for b in boxes:
                if b.parent() is self._review_root:
                    b.setParent(None)
                if b.parent() is not self._review_tool_host:
                    host_lay.addWidget(b)
        else:
            for b in boxes:
                if b.parent() is self._review_tool_host:
                    b.setParent(None)
                if b.parent() is self._review_root:
                    lay.removeWidget(b)
            lay.addWidget(self._review_box_ai)
            lay.addWidget(self._review_box_batch)
            lay.addWidget(self._review_box_progress)
            lay.addWidget(self._review_box_manual)

    def _pick_review_map(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self, "选择脱敏映射表", filter="映射表 (*.map);;所有文件 (*.*)")
        if p:
            self.ed_review_map.setText(p)

    def _pick_review_source_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择源文件夹")
        if d:
            self.ed_review_source.setText(d)

    def _pick_review_source_file(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self, "选择源文件",
            filter=("文档 (*.doc *.docx *.wps *.pdf *.xlsx *.xlsm *.txt *.md *.csv "
                    "*.ofd *.rtf *.pptx *.odt *.ods *.odp *.html *.htm *.eml "
                    "*.svg *.xml *.gif *.db *.sqlite *.sqlite3);;所有文件 (*.*)"))
        if p:
            self.ed_review_source.setText(p)

    def _review_log(self, msg: str) -> None:
        self.review_log.append(msg)

    def _review_load(self) -> None:
        from . import review as review_mod

        map_path = self.ed_review_map.text().strip()
        if not map_path or not os.path.isfile(map_path):
            QMessageBox.information(self, "提示", "请先选择有效的脱敏映射表 .map")
            return
        if self._review_worker is not None:
            return
        # r436（r408 红线 P1）：load_review_pairs 解密+解析整张映射表，
        # 大表（数千条）主线程跑会冻结 UI——迁 Worker；表格装配留在主线程回调。
        self.btn_review_load.setEnabled(False)
        self._review_log("正在载入映射表…")
        pwd = self.ed_review_pwd.text()

        def fn(log, progress, cancel, page_progress=None):
            return review_mod.load_review_pairs(map_path, pwd)

        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self._review_log)
        w.finishedWith.connect(self._review_load_done)
        w.failed.connect(self._review_load_failed)
        self._review_worker = w
        self._retired_workers.append(w)
        w.start()

    def _review_load_done(self, pairs) -> None:
        from . import review_enhance

        self._release_review_worker()
        self.btn_review_load.setEnabled(True)
        if not pairs:
            QMessageBox.information(self, "提示", "该映射表没有可复核条目。")
            return
        self.review_pairs = pairs
        self.review_manuals = []
        # r149：每次载入新映射表，清空上轮 AI 建议（AI 仅辅助，不跨案卷残留）。
        self.review_ai_suggestions = {}
        self.btn_review_ai_apply.setEnabled(False)
        self._review_manual_render()
        self.review_history = review_enhance.ReviewHistory()
        self._review_build_table_body(pairs)
        self.review_history.push(self.review_history.snapshot(self._review_decisions()))
        self._review_sync_history_buttons()
        self._review_log(
            "已载入 %d 条；类型分布：" % len(pairs)
            + "，".join("%s %d" % (ENTITY_LABELS.get(t, t), n)
                        for t, n in getattr(self, "_review_table_counts", {}).items()))

    def _review_build_table_body(self, pairs) -> None:
        """按 pairs 顺序重建复核表格行体（J-0258 排序/撤销共用）。

        条目携带当前决策（decision/custom_pseudonym），重建即还原界面；
        guard 抑制程序化改动重复入撤销栈。AI 建议列单独渲染。
        """
        from .review import ReviewDecision

        counts: dict = {}
        self._review_guard = True
        try:
            self.review_table.setRowCount(len(pairs))
            self.review_rows = []
            for i, p in enumerate(pairs):
                counts[p.type] = counts.get(p.type, 0) + 1
                self.review_table.setItem(
                    i, 0, QTableWidgetItem(ENTITY_LABELS.get(p.type, p.type)))
                self.review_table.setItem(i, 1, QTableWidgetItem(p.original))
                self.review_table.setItem(i, 2, QTableWidgetItem(p.pseudonym))
                combo = QComboBox()
                combo.addItem("保留", ReviewDecision.KEEP)
                combo.addItem("授权回填（恢复原文）", ReviewDecision.RESTORE)
                combo.addItem("修改假名", ReviewDecision.CUSTOM)
                cur = combo.findData(p.decision)
                combo.setCurrentIndex(cur if cur >= 0 else 0)
                custom = QLineEdit()
                custom.setEnabled(p.decision == ReviewDecision.CUSTOM)
                custom.setText(p.custom_pseudonym
                               if p.decision == ReviewDecision.CUSTOM else "")
                custom.setPlaceholderText("选「修改假名」后填写")
                combo.currentIndexChanged.connect(
                    lambda idx_, c=custom, cb=combo: c.setEnabled(
                        cb.itemData(idx_) == ReviewDecision.CUSTOM))
                # r131：用户改动入撤销栈；程序化恢复时用 _review_guard 抑制。
                # 用无参 lambda 包装，避免 currentIndexChanged(int) 的参数传到槽。
                combo.currentIndexChanged.connect(lambda *_: self._review_on_edit())
                custom.editingFinished.connect(lambda: self._review_on_edit())
                self.review_table.setCellWidget(i, 3, combo)
                self.review_table.setCellWidget(i, 4, custom)
                self.review_rows.append((combo, custom))
        finally:
            self._review_guard = False
        self._review_render_ai_column()
        self._review_table_counts = counts

    def _review_render_ai_column(self) -> None:
        """把 self.review_ai_suggestions（按行键）渲染进「AI 建议」列。

        J-0258：排序会重排行序，建议字典随置换同步重键后调用本方法重画。
        """
        from .review_ai import LEVEL_WARN

        sug = getattr(self, "review_ai_suggestions", {}) or {}
        for i in range(len(self.review_pairs)):
            s = sug.get(i)
            if s is None:
                # 与原同步版一致：无建议行写「—」占位，保持表格列对齐。
                self.review_table.setItem(i, 5, QTableWidgetItem("—"))
                continue
            item = QTableWidgetItem(s.render())
            item.setToolTip(s.detail)
            if s.level == LEVEL_WARN:
                item.setForeground(Qt.red)
            self.review_table.setItem(i, 5, item)

    def _review_load_failed(self, tb: str) -> None:
        self._release_review_worker()
        self.btn_review_load.setEnabled(True)
        last = tb.splitlines()[-1] if tb.splitlines() else "未知错误"
        self._review_log("载入失败：%s" % last)
        QMessageBox.critical(self, "载入失败", last)

    def _review_all_keep(self) -> None:
        for combo, _ in self.review_rows:
            combo.setCurrentIndex(0)

    def _review_sort_by_risk(self) -> None:
        """J-0258：按风险分降序重排复核列表（高风险优先，不改任何决策）。"""
        from . import review_risk

        if not self.review_pairs:
            QMessageBox.information(self, "提示", "请先载入映射表。")
            return
        decisions = self._review_decisions()
        ordered = review_risk.sort_by_risk(decisions)
        if [id(p) for p in ordered] == [id(p) for p in decisions]:
            self._review_log("当前顺序已是风险降序，无需重排。")
            return
        # 新索引 -> 旧索引 的置换：AI 建议列与撤销栈同步重排，保持行对齐
        # （撤销栈快照按位置存决策，排序不同步会让 undo 改错行）。
        index_of = {id(p): i for i, p in enumerate(decisions)}
        perm = [index_of[id(p)] for p in ordered]
        sug = getattr(self, "review_ai_suggestions", {}) or {}
        if sug:
            self.review_ai_suggestions = {new_i: sug[old_i]
                                          for new_i, old_i in enumerate(perm)
                                          if old_i in sug}
        if self.review_history is not None:
            self.review_history.reorder(perm)
        self.review_pairs = ordered
        self._review_build_table_body(ordered)
        self._review_log("已按风险降序排序（高风险优先）；决策与 AI 建议未改变，撤销栈已同步。")

    def _review_auto_approve(self) -> None:
        """J-0258：标出低风险保留项（无需逐条确认），聚焦高风险待决条目。"""
        from . import review_risk

        if not self.review_pairs:
            QMessageBox.information(self, "提示", "请先载入映射表。")
            return
        decisions = self._review_decisions()
        approved, pending = review_risk.auto_approve(decisions)
        # J-0290：三区计数（auto_pass/抽查/人工），只做展示不改决策口径。
        zones = {"auto_pass": 0, "spot_check": 0, "manual": 0}
        for p in decisions:
            zones[review_risk.risk_zone(p)] = \
                zones.get(review_risk.risk_zone(p), 0) + 1
        self._review_log(
            "自动批准：%d 条低风险保留项可保持默认（阈值 %.2f）；%d 条需人工逐条确认"
            "（证件/人名等直接标识符与回填/改名决策永不自动批准）。"
            "三区分布：自动通过 %d / 抽查 %d / 人工 %d。"
            % (len(approved), review_risk.AUTO_APPROVE_THRESHOLD, len(pending),
               zones["auto_pass"], zones["spot_check"], zones["manual"]))
        if pending:
            index_of = {id(p): i for i, p in enumerate(decisions)}
            row = index_of[id(pending[0])]
            self.review_table.selectRow(row)
            self.review_table.scrollTo(self.review_table.currentIndex())

    # ---------------- r149 路线 C：AI 辅助复核（本地模型，绝不自动套用） ----------------

    def _review_ai_gen(self) -> None:
        """生成 AI 辅助建议（路线 C）：纯本地规则 + 可选 jieba 分词，绝不自动套用决策。"""
        from . import review_ai

        if not self.review_pairs:
            QMessageBox.information(self, "提示", "请先载入映射表。")
            return
        if not self.cb_review_ai.isChecked():
            QMessageBox.information(self, "提示", "请先勾选「启用 AI 辅助建议」。")
            return
        if self._review_worker is not None:
            return
        # r436（r408 红线 P1）：suggest 逐条跑（thulac 分词 + 规则），
        # 数千条主线程跑会冻结 UI——整循环迁 Worker；表格装配留主线程回调。
        use_thulac = self.cb_review_ai_thulac.isChecked()
        pairs = list(self.review_pairs)
        self.btn_review_ai_gen.setEnabled(False)
        self._review_log("正在生成 AI 建议…")

        def fn(log, progress, cancel, page_progress=None):
            from .review_ai import LEVEL_WARN, ReviewSuggestion

            suggestions: dict = {}
            for i, p in enumerate(pairs):
                if cancel():
                    break
                try:
                    s = review_ai.suggest(p, enabled=True, use_thulac=use_thulac)
                except Exception as exc:
                    s = ReviewSuggestion(LEVEL_WARN, "建议生成失败", str(exc)[:120], None)
                if s is not None:
                    suggestions[i] = s
                if i % 200 == 199:
                    log("已分析 %d / %d 条…" % (i + 1, len(pairs)))
            return suggestions

        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self._review_log)
        w.finishedWith.connect(self._review_ai_gen_done)
        w.failed.connect(self._review_ai_gen_failed)
        self._review_worker = w
        self._retired_workers.append(w)
        w.start()

    def _review_ai_gen_done(self, suggestions) -> None:
        self._release_review_worker()
        self.btn_review_ai_gen.setEnabled(True)
        self.review_ai_suggestions = suggestions or {}
        self._review_render_ai_column()
        self.btn_review_ai_apply.setEnabled(bool(self.review_ai_suggestions))
        self._review_log("AI 建议已生成：%d / %d 条有提示（仅辅助，未套用任何决策）。"
                         % (len(self.review_ai_suggestions), len(self.review_pairs)))

    def _review_ai_gen_failed(self, tb: str) -> None:
        self._release_review_worker()
        self.btn_review_ai_gen.setEnabled(True)
        last = tb.splitlines()[-1] if tb.splitlines() else "未知错误"
        self._review_log("AI 建议生成失败：%s" % last)
        QMessageBox.critical(self, "AI 建议生成失败", last)

    def _review_ai_apply(self) -> None:
        """采纳选中行的 AI 建议：仅当用户显式点击才套用 recommended 决策。"""

        sug = getattr(self, "review_ai_suggestions", {}) or {}
        if not sug:
            QMessageBox.information(self, "提示", "请先「生成 AI 建议」。")
            return
        rows = sorted({ix.row() for ix in self.review_table.selectedIndexes()})
        if not rows:
            QMessageBox.information(
                self, "提示",
                "请先在表格中选中要采纳建议的行（可按 Ctrl / Shift 多选）。")
            return
        applied = 0
        self._review_guard = True
        try:
            for i in rows:
                s = sug.get(i)
                if not s or not s.recommended:
                    continue
                if i >= len(self.review_rows):
                    continue
                combo, _custom = self.review_rows[i]
                idx = combo.findData(s.recommended)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                applied += 1
        finally:
            self._review_guard = False
        if applied:
            self.review_history.push(
                self.review_history.snapshot(self._review_decisions()))
            self._review_sync_history_buttons()
            self._review_log("已采纳 %d 行 AI 建议（决策已套用，请人工复核确认）。" % applied)

    # ---------------- r131：批量同代号 / 撤销栈 / 复核进度 ----------------

    def _review_apply_pairs(self, pairs) -> None:
        """把决策列表写回表格控件；guard 抑制程序化改动重复入栈。"""
        from .review import ReviewDecision

        self._review_guard = True
        try:
            for p, (combo, custom) in zip(pairs, self.review_rows):
                idx = combo.findData(p.decision)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                custom.setText(p.custom_pseudonym
                               if p.decision == ReviewDecision.CUSTOM else "")
                custom.setEnabled(p.decision == ReviewDecision.CUSTOM)
        finally:
            self._review_guard = False

    def _review_sync_history_buttons(self) -> None:
        h = self.review_history
        self.btn_review_undo.setEnabled(bool(h and h.can_undo))
        self.btn_review_redo.setEnabled(bool(h and h.can_redo))

    def _review_on_edit(self) -> None:
        """用户改动一个决策后压栈（程序化恢复期间跳过）。"""
        if self._review_guard or self.review_history is None or not self.review_pairs:
            return
        self.review_history.push(self.review_history.snapshot(self._review_decisions()))
        self._review_sync_history_buttons()

    def eventFilter(self, obj, event):
        """J-0290：复核表格键盘优先 triage（A=保留假名 R=回填原文 Z=预览）。

        只拦截 review_table 自身的按键（表格有焦点时）；输入框/下拉的
        打字与选择不受影响。方向键导航交回 Qt 默认处理。
        """
        from PySide6.QtCore import QEvent

        if obj is self.review_table and event.type() == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_A:
                self._review_keyboard_decide("keep")
                return True
            if key == Qt.Key_R:
                self._review_keyboard_decide("restore")
                return True
            if key == Qt.Key_Z:
                self._review_preview_current()
                return True
        return super().eventFilter(obj, event)

    def _review_keyboard_decide(self, action: str) -> None:
        """单键裁决当前行并自动前进到下一行（J-0290）。

        经 combo.setCurrentIndex 改决策——自然触发 _review_on_edit 入撤销栈，
        与鼠标操作完全同路径；已是目标决策时不产生重复栈帧。
        """
        from .review import ReviewDecision

        if not self.review_rows:
            return
        row = self.review_table.currentRow()
        if row < 0 or row >= len(self.review_rows):
            return
        combo, _custom = self.review_rows[row]
        want = (ReviewDecision.KEEP if action == "keep"
                else ReviewDecision.RESTORE)
        idx = combo.findData(want)
        if idx >= 0 and idx != combo.currentIndex():
            combo.setCurrentIndex(idx)
        nxt = row + 1
        if nxt < self.review_table.rowCount():
            self.review_table.selectRow(nxt)
            self.review_table.setCurrentCell(nxt, 1)

    def _review_preview_current(self) -> None:
        """Z 键：当前行候选详情预览（原文/假名/风险分/三区/决策）。"""
        from .review import ReviewDecision
        from .review_risk import risk_zone, span_risk

        if not self.review_pairs:
            return
        row = self.review_table.currentRow()
        if row < 0 or row >= len(self.review_pairs):
            return
        p = self.review_pairs[row]
        combo, custom = self.review_rows[row]
        dec = combo.currentData()
        dec_name = {ReviewDecision.KEEP: "保留假名",
                    ReviewDecision.RESTORE: "授权回填",
                    ReviewDecision.CUSTOM: "修改假名"}.get(dec, str(dec))
        if dec == ReviewDecision.CUSTOM and custom.text().strip():
            dec_name += "（%s）" % custom.text().strip()
        zone = {"auto_pass": "自动通过区", "spot_check": "抽查区",
                "manual": "人工区"}.get(risk_zone(p), risk_zone(p))
        QMessageBox.information(
            self, "候选预览（Z）",
            "类型：%s\n原文：%s\n默认假名：%s\n风险分：%.2f（%s）\n当前决策：%s"
            % (ENTITY_LABELS.get(p.type, p.type), p.original, p.pseudonym,
               span_risk(p), zone, dec_name))

    def _review_batch_apply(self) -> None:
        from . import review_enhance
        from .review import ReviewDecision

        if not self.review_pairs:
            QMessageBox.information(self, "提示", "请先载入映射表。")
            return
        rows = sorted({ix.row() for ix in self.review_table.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "提示", "请先在表格中选中要设置的行（可按 Ctrl / Shift 多选）。")
            return
        alias = self.ed_batch_alias.text().strip()
        try:
            out = review_enhance.apply_batch_pseudonym(
                self._review_decisions(), rows, alias)
        except ValueError as exc:
            QMessageBox.information(self, "提示", str(exc))
            return
        self._review_apply_pairs(out)
        self.review_history.push(self.review_history.snapshot(out))
        self._review_sync_history_buttons()
        self._review_log(f"批量同代号：{len(rows)} 条设为「{alias}」"
                         f"（{ReviewDecision.CUSTOM} 决策）。")

    def _review_undo(self) -> None:
        if self.review_history is None:
            return
        state = self.review_history.undo()
        if state is None:
            return
        self._review_apply_pairs(self.review_history.apply(self._review_decisions(), state))
        self._review_sync_history_buttons()
        self._review_log("已撤销上一步决策改动。")

    def _review_redo(self) -> None:
        if self.review_history is None:
            return
        state = self.review_history.redo()
        if state is None:
            return
        self._review_apply_pairs(self.review_history.apply(self._review_decisions(), state))
        self._review_sync_history_buttons()
        self._review_log("已重做决策改动。")

    def _review_progress_toggled(self, on: bool) -> None:
        self.btn_review_progress_save.setEnabled(on)
        self.btn_review_progress_restore.setEnabled(on)

    def _review_map_bytes(self) -> bytes:
        """读取映射表原始字节，用于进度文件指纹（不解析、不解密、不落盘）。"""
        path = self.ed_review_map.text().strip()
        if not path or not os.path.isfile(path):
            raise OSError("映射表路径无效")
        with open(path, "rb") as fh:
            return fh.read()

    def _review_progress_save(self) -> None:
        from . import review_enhance

        if not self.cb_review_progress.isChecked() or not self.review_pairs:
            return
        default = review_enhance.progress_path_for(self.ed_review_map.text().strip())
        path, _ = QFileDialog.getSaveFileName(
            self, "保存复核进度", default, filter="复核进度 (*.review.json)")
        if not path:
            return
        try:
            review_enhance.save_review_progress(
                path, self._review_map_bytes(), self._review_decisions(),
                len(self.review_manuals), enabled=True)
        except (review_enhance.ReviewProgressError, OSError) as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self._review_log(f"复核进度已保存：{path}（仅决策，不含原文；补录项需重新录入）。")

    def _review_progress_restore(self) -> None:
        from . import review_enhance

        if not self.cb_review_progress.isChecked() or not self.review_pairs:
            return
        default = review_enhance.progress_path_for(self.ed_review_map.text().strip())
        path, _ = QFileDialog.getOpenFileName(
            self, "恢复复核进度", os.path.dirname(default),
            filter="复核进度 (*.review.json *.json);;所有文件 (*.*)")
        if not path:
            return
        try:
            out, unmatched = review_enhance.restore_review_progress(
                path, self._review_map_bytes(), self._review_pairs_for_restore(),
                enabled=True)
        except (review_enhance.ReviewProgressError, OSError) as exc:
            QMessageBox.critical(self, "恢复失败", str(exc))
            return
        self._review_apply_pairs(out)
        self.review_history.push(self.review_history.snapshot(out))
        self._review_sync_history_buttons()
        self._review_log(f"已恢复复核进度：{len(out)} 条决策"
                         + (f"，{unmatched} 条未匹配保持默认" if unmatched else "")
                         + "；人工补录项不随进度保存，需重新录入。")

    def _review_pairs_for_restore(self):
        """恢复时用的基底：仅类型/原文/默认假名，不含当前决策。"""
        from . import review as review_mod
        return [review_mod.ReviewPair(type=p.type, original=p.original,
                                     pseudonym=p.pseudonym)
                for p in self.review_pairs]

    # ---------------- r104：人工补录 ----------------

    def _review_manual_add(self) -> None:
        from . import review as review_mod

        etype = self.cb_manual_type.currentData()
        text = self.ed_manual_text.text().strip()
        pseudo = self.ed_manual_pseudo.text().strip()
        entry = review_mod.ManualEntry(type=etype, original=text, pseudonym=pseudo)
        if not entry.is_valid():
            QMessageBox.information(self, "提示", "补录的实体类型与原文不能为空。")
            return
        if any(m.type == entry.type and m.normalized_original() == entry.normalized_original()
               for m in self.review_manuals):
            QMessageBox.information(self, "提示", "该补录条目已存在（类型与原文归一化后相同）。")
            return
        self.review_manuals.append(entry)
        self._review_manual_render()
        self.ed_manual_text.clear()
        self.ed_manual_pseudo.clear()
        self._review_log(
            f"已添加补录：{ENTITY_LABELS.get(entry.type, entry.type)} / "
            f"{entry.original}" + (f" / 自定义值：{entry.pseudonym}" if entry.pseudonym else " / 自动假名"))

    def _review_manual_del(self) -> None:
        row = self.manual_list.currentRow()
        if 0 <= row < len(self.review_manuals):
            self.review_manuals.pop(row)
            self._review_manual_render()

    def _review_manual_render(self) -> None:
        self.manual_list.clear()
        for m in self.review_manuals:
            label = f"{ENTITY_LABELS.get(m.type, m.type)} ｜ {m.original}" \
                    + (f" ｜ 自定义值：{m.pseudonym}" if m.pseudonym else " ｜ 自动假名")
            self.manual_list.addItem(label)

    # ---------------- 决策收集 ----------------

    def _review_decisions(self):
        from . import review as review_mod
        from .review import ReviewDecision

        out = []
        for p, (combo, custom) in zip(self.review_pairs, self.review_rows):
            decision = combo.currentData()
            custom_val = custom.text().strip()
            out.append(review_mod.ReviewPair(
                type=p.type, original=p.original, pseudonym=p.pseudonym,
                decision=decision,
                custom_pseudonym=custom_val if decision == ReviewDecision.CUSTOM else ""))
        return out

    def _review_export_record(self) -> None:
        from . import review as review_mod

        if not self.review_pairs:
            QMessageBox.information(self, "提示", "请先载入映射表。")
            return
        decisions = self._review_decisions()
        map_path = self.ed_review_map.text().strip()
        out_root = os.path.dirname(os.path.abspath(map_path)) if map_path else ""
        default_rec = os.path.join(out_root or ".", "复核记录.json")
        rec_path, _ = QFileDialog.getSaveFileName(
            self, "导出复核记录", default_rec, filter="JSON (*.json)")
        if not rec_path:
            return
        review_mod.export_review_record(
            decisions, rec_path, source_root=self.ed_review_source.text().strip(),
            output_root=out_root, manual_entries=list(self.review_manuals))
        QMessageBox.information(self, "完成", f"复核记录已导出：{rec_path}")

    def _review_export(self) -> None:
        from . import review as review_mod
        from .review import ReviewDecision

        map_path = self.ed_review_map.text().strip()
        source = self.ed_review_source.text().strip()
        if not map_path or not os.path.isfile(map_path):
            QMessageBox.information(self, "提示", "请先选择有效的映射表。")
            return
        if not source or not (os.path.isfile(source) or os.path.isdir(source)):
            QMessageBox.information(self, "提示", "请选择原始待脱敏源（文件夹或文件）。")
            return
        decisions = self._review_decisions()
        if any(d.decision == ReviewDecision.CUSTOM and not d.custom_pseudonym
               for d in decisions):
            QMessageBox.information(self, "提示", "「修改假名」的条目必须填写自定义值。")
            return
        manuals = list(self.review_manuals)
        # 复核重跑沿用「脱敏」页当前设置（策略/跳过开关等）；若与原脱敏设置不同，
        # 未改条目可能略有差异——此处强制生成映射表，保持与「可用复核台」口径一致。
        cfg = self._config_from_ui()
        cfg.write_mapping = True
        cfg.password = self.ed_review_pwd.text()
        if not cfg.password:
            QMessageBox.warning(self, "需要密码",
                "导出复核稿会生成映射表，必须填写复核密码，否则映射表将明文落盘。")
            return
        from .mapping import validate_password
        _pw_err = validate_password(cfg.password)
        if _pw_err:
            QMessageBox.warning(self, "密码太弱",
                "复核密码不合格：%s。规则：至少 8 位，且同时包含字母和数字。" % _pw_err)
            return
        out_root_override = os.path.dirname(os.path.abspath(map_path)) + "_复核"
        if self._worker is not None:
            return
        self.btn_review_export.setEnabled(False)
        self.btn_run.setEnabled(False)
        self.review_log.clear()
        self.review_progress.setValue(0)

        def fn(log, progress, cancel, page_progress=None):
            return review_mod.apply_review(
                map_path, source, decisions, cfg, log=log,
                out_root_override=out_root_override, manual_entries=manuals)

        # r356：parent=self 让 Qt 持有 QThread 的 C++ 对象，Python 引用置 None
        # 不再触发析构；finished 由 run() 返回后发出，那时 deleteLater 才安全。
        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self._review_log)
        w.progress.connect(self._review_on_progress)
        w.finishedWith.connect(self._review_on_done)
        w.failed.connect(self._review_on_failed)
        self._worker = w
        self._retired_workers.append(w)
        w.start()

    def _review_on_progress(self, done: int, total: int, name: str) -> None:
        if total > 0:
            self.review_progress.setValue(int(done * 100 / total))

    def _review_on_done(self, report) -> None:
        self._release_worker()
        self.review_progress.setValue(100)
        self.review_log.append("")
        self.review_log.append(report.render())
        out_dir = os.path.dirname(os.path.abspath(
            self.ed_review_map.text().strip())) + "_复核"
        try:
            QMessageBox.information(
                self, "复核稿完成",
                f"处理文件：{len(report.results)}（成功 {report.ok_count}）\n"
                f"替换实体：{report.replaced_total} 处\n"
                f"复核稿已写入：{out_dir}\n"
                f"（含改写后的映射表；敏感信息须本机保管、不得随脱敏稿外发）")
        finally:
            # r358：弹窗关闭后才恢复按钮——模态期间保持禁用，杜绝将来
            # 弹窗改非模态时被再次点击触发第二个任务。finally 保证异常也恢复。
            self.btn_review_export.setEnabled(True)
            self.btn_run.setEnabled(True)

    def _review_on_failed(self, tb: str) -> None:
        self._release_worker()
        self.review_log.append(tb)
        try:
            QMessageBox.critical(self, "出错", "导出复核稿异常，详见日志。")
        finally:
            self.btn_review_export.setEnabled(True)
            self.btn_run.setEnabled(True)

    # ------------------------------------------------------------ 关于页（r107）

    def _build_about_tab(self) -> QWidget:
        """关于：作者 / 版权声明 / README / 更新记录，全部本地离线内容。

        文档由 redact.about 提供：源码模式读工程根文件，目录版 / exe
        回退到打包时内嵌进 about.py 的副本（_pack_patch.py 自动刷新）。
        """
        from . import about as _about

        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(14, 12, 14, 12)

        head = QLabel(_about.summary_text(_PKG_VERSION))
        head.setStyleSheet("font-size:13px;")
        head.setWordWrap(True)
        root.addWidget(head)

        root.addSpacing(6)

        tabs = QTabWidget()
        tabs.addTab(self._doc_browser(_about.readme_text()), "说明（README）")
        tabs.addTab(self._doc_browser(_about.whatsnew_text()), "更新记录")
        root.addWidget(tabs, 1)
        return w

    @staticmethod
    def _doc_browser(text: str) -> QTextBrowser:
        """只读文档视图：按 Markdown 渲染（表格 / 列表 / 代码块），纯文本兜底。"""
        tb = QTextBrowser()
        tb.setOpenExternalLinks(True)
        try:
            tb.setMarkdown(text)
        except Exception:
            tb.setPlainText(text)
        # setMarkdown 对空内容不报错但无意义，统一兜底为纯文本
        if not tb.toPlainText().strip():
            tb.setPlainText(text)
        return tb

    # ------------------------------------------------------------ 槽函数

    def _sync_page_progress_visible(self) -> None:
        """队列里确有 PDF 时才显示「PDF 逐页进度」条（r90：省一行高度）。"""
        try:
            has_pdf = any(
                str(self.list_widget.item(i).text()).lower().endswith(".pdf")
                for i in range(self.list_widget.count()))
        except Exception:
            has_pdf = False
        if has_pdf or not self.btn_run.isEnabled():
            # 运行中保持可见，避免进度条中途消失
            self.page_progress.setVisible(True)
        else:
            self.page_progress.setVisible(False)

    def _add_paths(self, paths: List[str]) -> None:
        existing = {self.list_widget.item(i).text()
                    for i in range(self.list_widget.count())}
        for p in paths:
            ap = os.path.abspath(p)
            if ap not in existing:
                self.list_widget.addItem(ap)
                existing.add(ap)
        self._sync_page_progress_visible()
        self._log(f"已添加 {len(paths)} 个路径，共 {self.list_widget.count()} 项")

    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "选择文件")
        if files:
            self._add_paths(files)
        self._sync_page_progress_visible()

    def _pick_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择文件夹")
        if d:
            self._add_paths([d])

    def _remove_selected(self) -> None:
        for item in self.list_widget.selectedItems():
            self.list_widget.takeItem(self.list_widget.row(item))
        # r359：移除最后一个 PDF 后立即同步进度条显隐，避免滞后跳变。
        self._sync_page_progress_visible()

    def _pick_restore(self) -> None:
        p = QFileDialog.getExistingDirectory(self, "选择待还原的文件夹")
        if p:
            self.ed_restore_inputs.setText(p)

    def _pick_map(self) -> None:
        p, _ = QFileDialog.getOpenFileName(self, "选择映射表", filter="映射表 (*.map);;所有文件 (*.*)")
        if p:
            self.ed_restore_map.setText(p)

    def _open_selection_mark(self) -> None:
        """r353（Z-0045）：版式划词补标——PDF 渲染图上拖选取词进强制词库。"""
        default_dir = ""
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            p = os.path.dirname(it.text()) if it else ""
            if p and os.path.isdir(p):
                default_dir = p
                break
        dlg = SelectionMarkDialog(self, default_dir=default_dir)
        dlg.exec_()

    def _open_blacklist(self) -> None:
        """r107：强制脱敏词库（黑名单）维护对话框（r481：对话框构造见 ui 子模块）。"""
        from . import wordlist
        from .ui.wordlist_dialogs import edit_wordlist, load_initial

        path = wordlist.default_path()
        hint = (
            "每行一个词，# 开头为注释，空行忽略。文件：\n%s\n"
            "按原样匹配（区分大小写与全/半角），允许字间 0~1 个空白/连字符；\n"
            "去分隔符后不足 2 字符的词自动忽略。识别器漏掉的命中会被强制\n"
            "遮罩，且优先于白名单豁免；与已识别区间重叠的出现按已替换处理。" % path)
        edit_wordlist(self, title="强制脱敏词库（黑名单）", hint=hint, path=path,
                      initial_text=load_initial(path, example=wordlist.example_text()),
                      log=lambda m: self._log(
                          m.replace("强制脱敏词库（黑名单）已保存", "强制脱敏词库已保存")))

    def _open_whitelist(self) -> None:
        """r109：豁免词库（白名单）维护对话框——与黑名单风格统一。"""
        from . import wordlist
        from .ui.wordlist_dialogs import edit_wordlist, load_initial

        path = wordlist.default_path(wordlist.WHITELIST_FILENAME)
        hint = (
            "每行一个词，# 开头为注释，空行忽略。文件：\n%s\n"
            "这些词整体不脱敏（如需要保留的机关全称）；空白按子串匹配。\n"
            "注意：强制脱敏词库的命中优先于白名单——必脱的词填黑名单。" % path)
        edit_wordlist(self, title="豁免词库（白名单）", hint=hint, path=path,
                      initial_text=load_initial(path, example=""),
                      log=lambda m: self._log(m.replace("豁免词库（白名单）已保存", "豁免词库已保存")))

    def _open_advanced(self) -> None:
        """r328 / Z-0043：高级选项对话框。

        承载 8 个原本只能改 config.json 的开关：6 个 bool（脱敏质量/安全）
        + 2 个复核双阈值。对话框不占主窗口布局，故 r138 零滚动条不受影响。
        状态存 self._advanced，未打开或未调整时保持 RedactConfig 默认值，
        默认链路产物逐字节不变。
        """
        dlg = QDialog(self)
        dlg.setWindowTitle("高级选项（脱敏质量与安全）")
        v = QVBoxLayout(dlg)
        hint = QLabel(
            "这些开关默认与本版本一致，未调整时脱敏结果逐字节不变。\n"
            "前三项直接关系漏脱与安全，建议按需开启；阈值调整只影响报告的"
            "复核分桶，不改变脱敏结果。")
        hint.setWordWrap(True)
        hint.setStyleSheet(_QSS_HINT)
        v.addWidget(hint)

        f = QFormLayout()
        cks: dict = {}
        specs = (
            ("overlap_trim", "跨类型重叠裁剪（修漏脱，r273）",
             "重叠候选裁剪后保留剩余子段，减少跨类型部分重叠的漏脱。开启会改变产物，须重跑验证。"),
            ("merge_same_type", "同类型并集合并（修漏脱，r293）",
             "同类型相交或相邻的候选先并集合并再仲裁，避免同类型重叠时留明文。开启会改变产物。"),
            ("strip_active_content", "剥离 SVG/HTML 脚本与外链（安全硬化，r176）",
             "剥离 on* 事件、javascript:/data:text/html 伪协议与外链资源，降低脱敏稿打开时触发脚本或泄露 URL 的风险。"),
            ("verify_output", "产物原文残留验证（默认开）",
             "写盘后重抽文本比对本批原文是否残留，只记数量不记原文。关掉只少一层防线，不改变脱敏结果。"),
            ("context_enhance", "上下文置信度增强（默认开，r58）",
             "按实体类型的标签词提升置信度。关闭会改变部分低置信度命中的分桶。"),
            ("pdf_rasterize_scan", "扫描页自动转图涂黑（默认开）",
             "扫描型 PDF 页自动光栅化后像素级涂黑；关闭则按 PDF 方式设置处理。"),
            ("pseudonym_randomize", "假名批次间随机化（默认开，r341）",
             "开启：同原文每批假名不同，防映射表反推（r334）。关闭：退回确定性假名，"
             "同原文任何批次都同假名，便于跨批对照/复现历史产物。关闭会改变产物，须重跑。"),
            ("write_report", "生成脱敏报告文件（默认开，r362）",
             "开启：每个输出根写一份脱敏报告.txt。关闭：只把报告显示在界面，不落盘。"),
            ("loose_detection", "宽松识别（默认开，r364）",
             "变形电话正则、证件语境下强制替换校验位不过的号、低文本度段落识别。"
             "取消勾选可退回原策略（疑似号仅上报不替换）；业务词保护/地址清洗/"
             "证件号一致性/二进制守卫为错误修复，始终生效不可关闭。"),
        )
        for key, label, tip in specs:
            ck = QCheckBox(label)
            ck.setChecked(bool(self._advanced[key]))
            ck.setToolTip(tip)
            cks[key] = ck
            f.addRow(ck)

        sp_low = QDoubleSpinBox()
        sp_low.setRange(0.0, 1.0)
        sp_low.setSingleStep(0.05)
        sp_low.setDecimals(2)
        sp_low.setValue(float(self._advanced["low_conf_threshold"]))
        sp_low.setToolTip("低于此值的命中进「建议人工复核」节。只影响报告分桶，不改脱敏结果。")
        f.addRow("复核线（低置信阈值）：", sp_low)
        sp_drop = QDoubleSpinBox()
        sp_drop.setRange(0.0, 1.0)
        sp_drop.setSingleStep(0.05)
        sp_drop.setDecimals(2)
        sp_drop.setValue(float(self._advanced["drop_line"]))
        sp_drop.setToolTip("低于此值的候选直接丢弃、连复核都不进。须低于复核线。")
        f.addRow("丢弃线：", sp_drop)
        # r362：线程数与分片设置入口（用户长期诉求：自主选择几线程/多大分片）
        sp_workers = QSpinBox()
        sp_workers.setRange(0, 64)
        sp_workers.setValue(int(self._advanced["max_workers"]))
        sp_workers.setToolTip("文件级并发线程数；0 为自动按机器性能分档，调大提升多核吞吐。")
        f.addRow("并发线程数（0=自动）：", sp_workers)
        sp_bworkers = QSpinBox()
        sp_bworkers.setRange(0, 16)
        sp_bworkers.setValue(int(self._advanced["batch_workers"]))
        sp_bworkers.setToolTip(
            "分片模式并发子进程数；0=自动按机器分档（≤4 核 1 路，更多核按内存取 1/2/4），"
            "默认 1；调大提升大批量吞吐但增加模型内存占用。")
        f.addRow("分片并发进程数：", sp_bworkers)
        sp_shard_n = QSpinBox()
        sp_shard_n.setRange(1, 100000)
        sp_shard_n.setValue(int(getattr(self, "_shard_threshold", 100)))
        sp_shard_n.setToolTip("文件数达到此值即自动启用子进程分片，默认 100。")
        f.addRow("分片阈值（文件数）：", sp_shard_n)
        sp_shard_mb = QDoubleSpinBox()
        sp_shard_mb.setRange(1.0, 10240.0)
        sp_shard_mb.setDecimals(1)
        sp_shard_mb.setValue(float(getattr(self, "_shard_size_mb", 1024.0)))
        sp_shard_mb.setToolTip("输入总大小达到此值（MB）也自动分片，默认 1024（1GB）。")
        f.addRow("分片阈值（MB）：", sp_shard_mb)
        v.addLayout(f)

        # r543：自定义正则管理入口（高级功能归高级选项，零主布局改动）
        row_cp = QHBoxLayout()
        b_cp = QPushButton("自定义正则（补漏）…")
        b_cp.setToolTip(
            "维护用户自定义正则规则：识别器与全部补召层都覆盖不到的形态\n"
            "（领域特有编号/代号/行文惯例）由自写正则兜底补召。\n"
            "命中按「强制脱敏词」假名替换、可还原；与主路命中重叠自动让位。\n"
            "入库前做正则编译校验+样例计时预检（防灾难性回溯）。")
        b_cp.clicked.connect(self._open_custom_patterns)
        row_cp.addWidget(b_cp)
        row_cp.addStretch(1)
        v.addLayout(row_cp)

        bb, save, cancel = _dialog_button_row()
        v.addLayout(bb)
        save.clicked.connect(dlg.accept)
        cancel.clicked.connect(dlg.reject)
        if dlg.exec_() == QDialog.Accepted:
            low, drop = float(sp_low.value()), float(sp_drop.value())
            # 双阈值约束：丢弃线必须低于复核线（config.py 语义），非法则回退默认值
            if drop >= low:
                QMessageBox.warning(
                    self, "阈值不合法",
                    f"丢弃线（{drop:.2f}）必须低于复核线（{low:.2f}），本次未保存，请重设。")
                return
            for key, ck in cks.items():
                self._advanced[key] = ck.isChecked()
            self._advanced["low_conf_threshold"] = low
            self._advanced["drop_line"] = drop
            # r362：线程/分片数值写入（分片阈值单独存，供 use_shard 判定用）
            self._advanced["max_workers"] = int(sp_workers.value())
            self._advanced["batch_workers"] = int(sp_bworkers.value())
            self._shard_threshold = int(sp_shard_n.value())
            self._shard_size_mb = float(sp_shard_mb.value())
            self._log("高级选项已更新（保存后对本次及后续脱敏生效）")

    def _open_custom_patterns(self) -> None:
        """r543：用户自定义正则管理对话框（J-0248，补漏模式）。

        列表管理（勾选=启用）+ 添加/编辑/删除；编辑区带 compile 校验与
        样例计时预检（样例匹配超过 0.5s 警告灾难性回溯风险）。规则存
        self._custom_patterns（会话级），_collect_config 时直传引擎。
        语义与强制脱敏词库同构：只补不抢、CUSTOM 假名可还原。
        """
        import re
        dlg = QDialog(self)
        dlg.setWindowTitle("自定义正则（补漏模式）")
        v = QVBoxLayout(dlg)
        hint = QLabel(
            "识别器与全部补召层都覆盖不到的形态，由自写正则兜底补召。\n"
            "命中按「强制脱敏词」类型假名替换（可还原）；与主路命中重叠\n"
            "自动让位（只补不抢）。规则仅本会话生效，默认空=零变化。")
        hint.setWordWrap(True)
        hint.setStyleSheet(_QSS_HINT)
        v.addWidget(hint)

        lw = QListWidget(dlg)
        lw.setMinimumHeight(160)
        for item in self._custom_patterns:
            it = QListWidgetItem(("[%s] %s" %
                                  ("√" if item.get("enabled", True) else " ",
                                   item.get("name", ""))))
            it.setData(Qt.UserRole, dict(item))
            lw.addItem(it)
        v.addWidget(lw)

        row_btn = QHBoxLayout()
        b_add = QPushButton("添加…")
        b_edit = QPushButton("编辑…")
        b_del = QPushButton("删除")
        row_btn.addWidget(b_add)
        row_btn.addWidget(b_edit)
        row_btn.addWidget(b_del)
        v.addLayout(row_btn)

        def _reload():
            lw.clear()
            for item in self._custom_patterns:
                it = QListWidgetItem(("[%s] %s" %
                                      ("√" if item.get("enabled", True)
                                       else " ", item.get("name", ""))))
                it.setData(Qt.UserRole, dict(item))
                lw.addItem(it)

        def _current_index():
            r = lw.currentRow()
            return r if r >= 0 else None

        def _edit_dialog(item=None):
            ed = QDialog(dlg)
            ed.setWindowTitle("编辑规则" if item else "添加规则")
            fv = QVBoxLayout(ed)
            form = QFormLayout()
            ed_name = QLineEdit()
            ed_name.setText(item.get("name", "") if item else "")
            ed_pat = QLineEdit()
            ed_pat.setText(item.get("pattern", "") if item else "")
            ed_pat.setToolTip(
                "Python 正则（在折叠文本上匹配）。只写「要找什么」，\n"
                "替换由引擎按强制脱敏词假名生成。")
            form.addRow("规则名：", ed_name)
            form.addRow("正则：", ed_pat)
            fv.addLayout(form)
            ed_sample = QPlainTextEdit()
            ed_sample.setPlaceholderText(
                "（可选）粘贴一段样例文本，点「测试」看命中数与耗时")
            ed_sample.setMaximumHeight(80)
            fv.addWidget(QLabel("样例文本（测试预检）："))
            fv.addWidget(ed_sample)
            ed_out = QLabel("")
            ed_out.setWordWrap(True)
            fv.addWidget(ed_out)
            row_t = QHBoxLayout()
            b_test = QPushButton("测试")
            row_t.addWidget(b_test)
            row_t.addStretch(1)
            fv.addLayout(row_t)

            def _do_test():
                pat = ed_pat.text()
                try:
                    rx = re.compile(pat)
                except re.error as exc:
                    ed_out.setText("正则非法：%s" % exc)
                    return
                # r613（J-0241）：嵌套量词是灾难性回溯的必要结构，
                # config 入库时会整条丢弃——录入时即提示，避免用户
                # 保存后才发现规则静默消失。
                from .regex_guard import has_nested_repeat
                if has_nested_repeat(pat):
                    ed_out.setText(
                        "⚠ 正则含嵌套量词（如 (a+)+），可能灾难性回溯；"
                        "该规则禁止入库，请改写为无嵌套形式。")
                    return
                sample = ed_sample.toPlainText()
                if not sample:
                    ed_out.setText("正则合法。填入样例文本可测命中与耗时。")
                    return
                # r544 审计：回溯爆炸的正则会在 findall 上挂死 GUI 线程——
                # 测试放子线程 + 2 秒超时。shutdown(wait=False) 立即返回
                # 不等挂死线程（泄漏一个忙线程优于界面冻结；进程退出时
                # 解释器会兜底回收）。
                import time as _t
                from concurrent.futures import ThreadPoolExecutor

                def _run():
                    t0 = _t.perf_counter()
                    hits = len(rx.findall(sample))
                    return hits, _t.perf_counter() - t0

                _pool = ThreadPoolExecutor(max_workers=1)
                fut = _pool.submit(_run)
                try:
                    hits, el = fut.result(timeout=2.0)
                except TimeoutError:
                    _pool.shutdown(wait=False)
                    ed_out.setText(
                        "⚠ 样例匹配超过 2 秒未完成——灾难性回溯，"
                        "该正则禁止入库，请简化（缩小嵌套/量化器范围）。")
                    return
                _pool.shutdown(wait=False)
                msg = "命中 %d 处，耗时 %.3f 秒" % (hits, el)
                if el > 0.5:
                    msg += "（⚠ 超过 0.5 秒，疑灾难性回溯，请简化正则）"
                ed_out.setText(msg)

            b_test.clicked.connect(_do_test)
            bb2, ok2, cancel2 = _dialog_button_row()
            fv.addLayout(bb2)
            ok2.clicked.connect(ed.accept)
            cancel2.clicked.connect(ed.reject)
            if ed.exec_() != QDialog.Accepted:
                return None
            name = ed_name.text().strip()
            pat = ed_pat.text()
            if not name or not pat:
                QMessageBox.warning(ed, "不完整",
                                    "规则名与正则均不能为空。")
                return None
            try:
                re.compile(pat)
            except re.error as exc:
                QMessageBox.warning(ed, "正则非法",
                                    "正则编译失败：%s" % exc)
                return None
            # r544 审计：编辑时保留原 enabled（双击禁用后编辑保存不得重置）
            return {"name": name, "pattern": pat,
                    "enabled": bool(item.get("enabled", True)) if item else True}

        def _on_add():
            item = _edit_dialog(None)
            if item is not None:
                self._custom_patterns.append(item)
                _reload()

        def _on_edit():
            r = _current_index()
            if r is None:
                return
            item = _edit_dialog(dict(self._custom_patterns[r]))
            if item is not None:
                self._custom_patterns[r] = item
                _reload()

        def _on_del():
            r = _current_index()
            if r is None:
                return
            # 勾选切换与删除分离：双击列表项切换启用状态
            del self._custom_patterns[r]
            _reload()

        def _on_dbl(r):
            if 0 <= r < len(self._custom_patterns):
                self._custom_patterns[r]["enabled"] = not \
                    self._custom_patterns[r].get("enabled", True)
                _reload()

        b_add.clicked.connect(_on_add)
        b_edit.clicked.connect(_on_edit)
        b_del.clicked.connect(_on_del)
        lw.itemDoubleClicked.connect(
            lambda it: _on_dbl(lw.row(it)))
        bb, save, cancel = _dialog_button_row()
        v.addLayout(bb)
        save.clicked.connect(dlg.accept)
        cancel.clicked.connect(dlg.reject)
        if dlg.exec_() == QDialog.Accepted:
            self._log("自定义正则已更新（%d 条，保存后对本次脱敏生效）"
                      % len(self._custom_patterns))

    def _open_pseudonym_style(self) -> None:
        """P0 可读性（2026-11-27 用户令）：假名样式对话框。

        设置脱敏产物中假名的视觉样式（加粗/颜色/下划线/斜体），让脱敏
        部分一眼可辨、便于人工核对。状态存 self._pseudonym_style，三页
        （脱敏/还原/复核）按钮共享；默认全关时产物逐字节不变。
        当前作用于 docx（run 级 rPr 注入）；txt 无样式概念。
        """
        dlg = QDialog(self)
        dlg.setWindowTitle("假名样式（脱敏产物可读性）")
        v = QVBoxLayout(dlg)
        hint = QLabel(
            "给脱敏产物中的假名套用视觉样式，让「哪些内容被脱敏过」一眼可辨。\n"
            "当前作用于 docx 产物（run 级）；txt 等纯文本无样式概念。\n"
            "默认红色加粗；全部不勾选时产物与历史版本逐字节一致。\n"
            "同一设置在脱敏/还原/复核三页共用。")
        hint.setWordWrap(True)
        hint.setStyleSheet(_QSS_HINT)
        v.addWidget(hint)

        f = QFormLayout()
        ck_bold = QCheckBox("加粗")
        ck_bold.setChecked(bool(self._pseudonym_style.get("bold")))
        ck_bold.setToolTip("假名以粗体显示（w:b）。")
        ck_underline = QCheckBox("下划线")
        ck_underline.setChecked(bool(self._pseudonym_style.get("underline")))
        ck_underline.setToolTip("假名加下划线（w:u single）。")
        ck_italic = QCheckBox("斜体")
        ck_italic.setChecked(bool(self._pseudonym_style.get("italic")))
        ck_italic.setToolTip("假名以斜体显示（w:i）。")
        cb_color = QComboBox()
        _COLORS = (
            ("默认（不着色）", ""),
            ("红", "#FF0000"),
            ("蓝", "#0000FF"),
            ("绿", "#008000"),
            ("紫", "#800080"),
            ("橙", "#FFA500"),
        )
        for _label, _hex in _COLORS:
            cb_color.addItem(_label, _hex)
        _cur = str(self._pseudonym_style.get("color") or "")
        _idx = max(0, cb_color.findData(_cur))
        cb_color.setCurrentIndex(_idx)
        cb_color.setToolTip("假名文字颜色（w:color）。默认不着色。")
        f.addRow("加粗：", ck_bold)
        f.addRow("下划线：", ck_underline)
        f.addRow("斜体：", ck_italic)
        f.addRow("颜色：", cb_color)
        v.addLayout(f)

        note = QLabel(
            "提示：样式只改变观感，不影响脱敏与还原逻辑；"
            "映射表与报告不受影响。")
        note.setWordWrap(True)
        note.setStyleSheet(_QSS_HINT)
        v.addWidget(note)

        bb, save, cancel = _dialog_button_row()
        v.addLayout(bb)
        save.clicked.connect(dlg.accept)
        cancel.clicked.connect(dlg.reject)
        if dlg.exec_() == QDialog.Accepted:
            style = {}
            if ck_bold.isChecked():
                style["bold"] = True
            if ck_underline.isChecked():
                style["underline"] = True
            if ck_italic.isChecked():
                style["italic"] = True
            color = str(cb_color.currentData() or "")
            if color:
                style["color"] = color
            self._pseudonym_style = style
            self._refresh_style_buttons()   # r534：按钮摘要同步
            if style:
                self._log("假名样式已更新：" + "、".join(
                    (["加粗"] if style.get("bold") else [])
                    + (["下划线"] if style.get("underline") else [])
                    + (["斜体"] if style.get("italic") else [])
                    + ([f"颜色 {style['color']}"] if style.get("color") else []))
                    + "（对本次及后续脱敏的 docx 产物生效）")
            else:
                self._log("假名样式已全部关闭（产物与历史版本一致）")

    # ------------------------------------------------------------ 联网管控
    def _open_firewall_dialog(self) -> None:
        """r534（2026-11-29 用户令）：联网管控对话框。

        用 Windows 防火墙出站规则阻止本程序联网——完全离线铁律的
        系统级兜底，比代码自律更强：用户可在防火墙控制面板核验，
        也可随时在本对话框一键恢复。
        需要管理员权限：无权限时经 UAC 提权执行 netsh。
        """
        from . import firewall as fw

        dlg = QDialog(self)
        dlg.setWindowTitle("联网管控（Windows 防火墙）")
        v = QVBoxLayout(dlg)
        blocked = fw.rule_exists()
        status = QLabel(
            "当前状态：已禁止联网（防火墙出站规则生效中）" if blocked
            else "当前状态：未阻止（规则不存在）")
        status.setStyleSheet(_QSS_OK if blocked else _QSS_WARN)
        v.addWidget(status)

        hint = QLabel(
            "本程序完全离线运行，此按钮是系统级兜底：向 Windows 防火墙"
            "添加一条出站阻止规则，禁止本程序（%s）发起任何网络连接。\n"
            "· 需要 Windows 管理员权限，点击后会弹出 UAC 确认框；\n"
            "· 规则名「%s」，可随时在 Windows 防火墙控制面板核验；\n"
            "· 恢复联网：点下方「恢复本项目联网」删除规则即可。\n"
            "注意：本程序脱敏功能不依赖网络，禁止联网不影响任何功能。"
            % (fw.exe_path() or "（未检测到 exe）", fw.RULE_NAME))
        hint.setWordWrap(True)
        hint.setStyleSheet(_QSS_HINT)
        v.addWidget(hint)

        btn_block = QPushButton("禁止本项目联网")
        btn_block.setEnabled(not blocked)
        btn_unblock = QPushButton("恢复本项目联网")
        btn_unblock.setEnabled(blocked)
        row = QHBoxLayout()
        row.addWidget(btn_block)
        row.addWidget(btn_unblock)
        v.addLayout(row)

        result = QLabel("")
        result.setWordWrap(True)
        v.addWidget(result)

        def _apply(fn) -> None:
            ok, msg = fn()
            result.setText(msg)
            result.setStyleSheet(_QSS_OK if ok else _QSS_WARN)
            self._log(("联网管控：" if ok else "联网管控失败：") + msg)
            # 刷新状态与按钮可用性
            now_blocked = fw.rule_exists()
            status.setText(
                "当前状态：已禁止联网（防火墙出站规则生效中）" if now_blocked
                else "当前状态：未阻止（规则不存在）")
            status.setStyleSheet(_QSS_OK if now_blocked else _QSS_WARN)
            btn_block.setEnabled(not now_blocked)
            btn_unblock.setEnabled(now_blocked)

        btn_block.clicked.connect(lambda: _apply(fw.block))
        btn_unblock.clicked.connect(lambda: _apply(fw.unblock))

        def _apply_with_notice(fn) -> None:
            # r537 审计：fw.block/unblock 同步轮询规则生效（最长 30s），
            # 期间 GUI 主线程阻塞——先说明预期，避免「未响应」误判卡死。
            QMessageBox(
                QMessageBox.Information, "需要管理员权限",
                "点击「确定」后将弹出 UAC 授权框；\n"
                "授权后本窗口可能短暂无响应（最多 30 秒），\n"
                "规则生效后会自动刷新状态。",
                QMessageBox.Ok, self).exec_()
            _apply(fn)

        btn_block.clicked.connect(lambda: _apply_with_notice(fw.block))
        btn_unblock.clicked.connect(lambda: _apply_with_notice(fw.unblock))

        bb, close, _cancel = _dialog_button_row(save_text="关闭")
        v.addLayout(bb)
        close.clicked.connect(dlg.accept)
        dlg.exec_()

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
            mapping = MappingStore(cfg.password, cfg.session_salt)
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
        hint.setStyleSheet(_QSS_HINT)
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
        status.setStyleSheet(_QSS_OK)
        v.addWidget(status)

        # 当前剪贴板富格式来源（读取时设置；None 表示走纯文本）
        clip_state = {"html": None, "rtf": None}
        # r436（r408 红线 P1）：引擎构建（含 NER 模型加载，auto 档 487MB）
        # 原在对话框打开时主线程同步跑——打开即冻结数秒。改为只在主线程
        # 取控件快照（_config_from_ui 只读控件状态，开销小），重资源在
        # 「脱敏」点击后的 Worker 线程里惰性构建并缓存复用。
        cfg = self._config_from_ui()
        eng_state = {"engine": None, "mapping": None}

        def ensure_engine():
            """Worker 线程内构建/复用引擎与映射表（禁止在主线程调用）。"""
            if eng_state["engine"] is None or eng_state["mapping"] is None:
                try:
                    from . import wordlist
                    cfg.blacklist = wordlist.load(wordlist.default_path())
                except OSError:
                    cfg.blacklist = []
                mp = MappingStore(cfg.password, cfg.session_salt)
                ni = _ner.get_ner(cfg.use_ner, logger=self._log)
                eng_state["engine"] = RedactionEngine(
                    cfg, ner=ni, logger=self._log, formula_seed="")
                eng_state["mapping"] = mp
            return eng_state["engine"], eng_state["mapping"]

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
            # r409：引擎脱敏（长文本 NER+规则全量扫描）是重计算，主线程跑
            # 会冻结对话框——迁 Worker；剪贴板写回与 UI 更新留在主线程回调。
            if getattr(dlg, "_working", False):
                return
            html_snap = clip_state["html"]
            rtf_snap = clip_state["rtf"]
            raw = te_in.toPlainText()
            if html_snap is None and rtf_snap is None and not raw.strip():
                status.setText("输入为空，无需脱敏。")
                status.setStyleSheet(_QSS_WARN)
                return
            dlg._working = True
            b_redact.setEnabled(False)
            status.setText("脱敏中…")
            status.setStyleSheet(_QSS_HINT)

            def fn(log, progress, cancel, page_progress=None):
                # r436：引擎（含 NER 模型）在此处首次使用时构建——模型加载
                # 也落在 Worker 线程，对话框打开与点击都不冻结。
                engine, mapping = ensure_engine()
                if html_snap is not None:
                    out_html, out_plain, count = redact_rich_html(
                        html_snap, engine, mapping)
                    return ("HTML", out_html, out_plain, count)
                if rtf_snap is not None:
                    out_rtf, out_plain, count = redact_rich_rtf(
                        rtf_snap.decode("utf-8", "ignore"), engine, mapping)
                    return ("RTF", out_rtf, out_plain, count)
                result, count = self._redact_clipboard_text(raw, engine, mapping)
                return ("纯文本", None, result, count)

            w = Worker(fn, self)
            w.finished.connect(self._on_worker_finished)
            self._retired_workers.append(w)
            w.finishedWith.connect(_on_done)
            w.failed.connect(_on_failed)
            w.start()

        def _on_done(result) -> None:
            kind, rich, out_plain, count = result
            try:
                if kind == "HTML":
                    md = QMimeData()
                    md.setHtml(rich)
                    md.setText(out_plain)
                    QApplication.clipboard().setMimeData(md)
                elif kind == "RTF":
                    md = QMimeData()
                    md.setData("application/rtf", rich.encode("utf-8", "ignore"))
                    md.setText(out_plain)
                    QApplication.clipboard().setMimeData(md)
                else:
                    QApplication.clipboard().setText(out_plain)
                te_out.setPlainText(out_plain)
                size_kb = len(out_plain.encode("utf-8", "ignore")) / 1024.0
                status.setText(
                    f"已脱敏并复制到剪贴板（{kind}）：替换 {count} 处，"
                    f"结果约 {size_kb:.1f} KB。"
                    f"注意：本次未生成映射表，脱敏稿不可还原。")
                status.setStyleSheet(_QSS_OK)
            except RuntimeError:
                return  # 对话框已被用户关闭：仅丢弃结果，剪贴板不回写
            finally:
                dlg._working = False
                b_redact.setEnabled(True)

        def _on_failed(tb: str) -> None:
            try:
                last = tb.splitlines()[-1] if tb.splitlines() else "未知错误"
                status.setText(f"脱敏失败：{last}")
                status.setStyleSheet("color:#ff7b7b;font-size:11px;")
                self._log(f"剪贴板脱敏失败：{last!r}")
            except RuntimeError:
                return
            finally:
                dlg._working = False
                b_redact.setEnabled(True)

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
        # r447：PDF/OFD 始终处理（GUI 不再暴露开关，内部字段写死 False）；
        # 扫描件开关统一管独立图片文件（skip_images）与 PDF 扫描页（use_ocr
        # 为总闸，见 ck_ocr 联动）。OCR 关闭时扫描件开关已被联动取消。
        cfg.skip_images = not self.ck_process_scans.isChecked()
        # r448：GUI 扫描件开关同时管独立图片与 PDF 扫描页
        cfg.skip_scan_pages = not self.ck_process_scans.isChecked()
        cfg.skip_pdf = False
        cfg.skip_ofd = False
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
        # P0 可读性：假名样式（r534 默认红色加粗；显式全关=产物逐字节不变）
        cfg.pseudonym_style = dict(self._pseudonym_style)
        cfg.write_mapping = self.ck_write_mapping.isChecked()
        cfg.use_ner = self.cb_ner.currentData() or "auto"
        # r328 / Z-0043：高级选项对话框状态（未调整时全部 = RedactConfig 默认值）
        cfg.overlap_trim = bool(self._advanced["overlap_trim"])
        cfg.merge_same_type = bool(self._advanced["merge_same_type"])
        cfg.strip_active_content = bool(self._advanced["strip_active_content"])
        cfg.verify_output = bool(self._advanced["verify_output"])
        cfg.context_enhance = bool(self._advanced["context_enhance"])
        cfg.pdf_rasterize_scan = bool(self._advanced["pdf_rasterize_scan"])
        cfg.pseudonym_randomize = bool(self._advanced["pseudonym_randomize"])
        cfg.low_conf_threshold = float(self._advanced["low_conf_threshold"])
        cfg.drop_line = float(self._advanced["drop_line"])
        # r362：新开关贯通（报告/命名/线程/分片/噪声修复）
        cfg.write_report = bool(self._advanced["write_report"])
        # r465：开关移到第一屏处理选项，读点随迁（高级对话框不再有此项）
        cfg.redact_filenames = self.ck_redact_filenames.isChecked()
        cfg.max_workers = int(self._advanced["max_workers"])
        cfg.batch_workers = int(self._advanced["batch_workers"])
        cfg.batch_shard_threshold = int(getattr(self, "_shard_threshold", 100))
        cfg.batch_shard_size_mb = float(getattr(self, "_shard_size_mb", 1024.0))
        # r364：仅宽松识别可关；其余三项纯 bug 修复已固化无开关
        cfg.loose_detection = bool(self._advanced["loose_detection"])
        # r543：用户自定义正则（补漏模式）——会话级列表直传引擎
        cfg.custom_patterns = [dict(x) for x in self._custom_patterns]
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
            # r409：权威映射在 config 层（default_per_type_strategy），
            # View 不再内联业务字典。
            from .config import default_per_type_strategy
            cfg.per_type_strategy = default_per_type_strategy()
        return cfg

    # ------------------------------------------------------------ 执行

    def _preview(self) -> None:
        """r149：动态脱敏预览——选中单个文件时内存脱敏预览（不落盘）。"""
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QTextEdit, \
            QPushButton, QHBoxLayout, QLabel

        items = [self.list_widget.item(i).text()
                 for i in range(self.list_widget.count())]
        if len(items) != 1:
            QMessageBox.information(self, "提示",
                "预览仅支持单个文件，请先只选一个文件。")
            return
        src = items[0]
        import os
        if not os.path.isfile(src):
            QMessageBox.information(self, "提示",
                "预览仅支持文件，不支持文件夹。")
            return

        cfg = self._config_from_ui()
        try:
            from . import wordlist
            cfg.blacklist = wordlist.load(wordlist.default_path())
        except OSError:
            cfg.blacklist = []

        dlg = QDialog(self)
        dlg.setWindowTitle("脱敏预览")
        dlg.setMinimumWidth(600)
        dlg.setMinimumHeight(400)
        lay = QVBoxLayout(dlg)

        info = QLabel(f"文件：{os.path.basename(src)}")
        lay.addWidget(info)

        te = QTextEdit()
        te.setReadOnly(True)
        lay.addWidget(te, 1)

        status = QLabel("正在脱敏预览…")
        status.setStyleSheet(_QSS_HINT)
        lay.addWidget(status)

        hb = QHBoxLayout()
        btn_close = QPushButton("关闭")
        btn_export = QPushButton("导出脱敏文件")
        btn_close.clicked.connect(dlg.accept)
        btn_export.clicked.connect(lambda: (dlg.done(1), self._export_preview(src, cfg)))
        hb.addWidget(btn_close)
        hb.addWidget(btn_export)
        lay.addLayout(hb)

        def fn(log, progress, cancel, page_progress=None):
            from .formats.txt_handler import redact_text_in_memory
            from .mapping import MappingStore
            from .engine import RedactionEngine
            from . import ner as _ner

            ner_inst = _ner.get_ner(cfg.use_ner, logger=log)
            engine = RedactionEngine(cfg, ner=ner_inst,
                                     logger=log, formula_seed="")
            mapping = MappingStore(cfg.password, cfg.session_salt)

            # 读取文件文本（复用 txt_handler 编码探测）
            from .formats.txt_handler import _read
            raw = _read(src)
            if not raw.strip():
                return "", 0
            return redact_text_in_memory(raw, engine, mapping)

        w = Worker(fn, self)
        w.finished.connect(lambda r: te.setPlainText(r[0]) or
                           status.setText(f"脱敏完成：{r[1]} 处替换"))
        w.failed.connect(lambda e: status.setText(f"预览失败：{e}") or
                         status.setStyleSheet(_QSS_WARN))
        self._retired_workers.append(w)
        w.start()
        dlg.exec()

    def _export_preview(self, src: str, cfg) -> None:
        """r149：预览后导出——调用主脱敏流程处理该文件。"""
        import os
        from .pipeline import run as pipeline_run

        dst = os.path.splitext(src)[0] + "_脱敏" + os.path.splitext(src)[1]
        self._log(f"预览导出：{os.path.basename(src)} → {os.path.basename(dst)}")
        pipeline_run([src], cfg, log=self._log, progress=None)

    def _run(self) -> None:
        if self._worker is not None:
            return
        inputs = [self.list_widget.item(i).text() for i in range(self.list_widget.count())]
        if not inputs:
            QMessageBox.information(self, "提示", "请先拖入或选择要脱敏的文件/文件夹")
            return
        cfg = self._config_from_ui()
        # r335：映射表落盘必须设密码（空则拒绝）——前端先拦，给明确提示，
        # 后端 pipeline.run 还有同一条校验兜底（CLI/webgui/分片同口径）。
        if cfg.write_mapping and not cfg.password:
            QMessageBox.warning(self, "需要密码",
                "已勾选「生成映射表」，但未填写映射表密码。\n"
                "映射表含原文与假名的对应关系，无密码将明文落盘，存在反推风险。\n"
                "请填写密码，或取消勾选「生成映射表」。")
            return
        # r339：密码强度规则（≥8 位、字母+数字），前端先拦给即时提示。
        if cfg.write_mapping:
            from .mapping import validate_password
            _pw_err = validate_password(cfg.password)
            if _pw_err:
                QMessageBox.warning(self, "密码太弱",
                    "映射表密码不合格：%s。\n"
                    "规则：至少 8 位，且同时包含字母和数字（不区分大小写）。" % _pw_err)
                return
        # r107：从词库文件加载强制脱敏词（对话框维护的持久文件；默认无文件=空）。
        try:
            from . import wordlist

            cfg.blacklist = wordlist.load(wordlist.default_path())
        except OSError as exc:
            self._log(f"强制脱敏词库读取失败，已按空词库继续：{exc}")
        self.btn_run.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self._pause_flag = threading.Event()
        self.btn_pause.setText("暂停")
        self.log.clear()
        self.progress.setValue(0)
        self.page_progress.setValue(0)
        self.page_progress.setFormat("PDF 逐页进度（处理 PDF 时激活）")

        # r178：大批量走短生命周期子进程分片（直击 r171 根因）；小批量仍进程内
        # pipeline.run（字节级产物逐字节不变）。GUI 是 windowed exe，分片子进程
        # 必须改用同目录 console 兄弟 exe（走马楼_CLI.exe），否则 stdout→devnull
        # 会让看门狗/进度心跳失效。
        # r409：分片决策（阈值判定 / 兄弟 exe 探测 / 批次临时目录）下沉
        # batch_runner.plan_shard，View 只消费 ShardPlan。
        from .batch_runner import (
            plan_shard, run_sharded, ShardedReport, cleanup_batch_dir,
        )

        plan = plan_shard(inputs, cfg)
        use_shard = plan.use_shard
        override_exe = plan.override_exe
        cfg_json_dir = plan.cfg_json_dir

        # r352：暂停按钮仅分片模式（大批量）可用——含 exe 缺失降级后的最终判定；
        # 小批量进程内 pipeline.run 不支持挂起，保持禁用。
        self.btn_pause.setEnabled(bool(use_shard))

        def fn(log, progress, cancel, page_progress=None):
            if use_shard:
                try:
                    summary = run_sharded(
                        inputs, cfg, log=log, progress=progress, cancel=cancel,
                        recursive=getattr(cfg, "recursive", True),
                        workers=max(0, int(getattr(cfg, "batch_workers", 1) or 0)),
                        override_exe=override_exe,
                        cfg_json_dir=cfg_json_dir,
                        # r352：暂停/恢复——轮询本 Event，挂起运行中子进程。
                        pause_cb=lambda: (
                            self._pause_flag.is_set()
                            if self._pause_flag is not None else False),
                    )
                finally:
                    # r265：子进程已全部结束（正常完成、取消或异常均会到这里），
                    # 立即删除本批次临时目录，避免配置与路径信息残留。
                    cleanup_batch_dir(cfg_json_dir)
                # r436（r408 红线 P1）：报告装配下沉 batch_runner.from_summary，
                # View 只消费现成 ShardedReport。
                return ShardedReport.from_summary(
                    summary, cfg.write_mapping,
                    mapping_password=getattr(cfg, "password", ""),
                    cfg=cfg)
            return pipeline.run(inputs, cfg, log=log, progress=progress,
                               cancel=cancel, page_progress_callback=page_progress)

        # r356：parent=self + retired 保活 + finished→deleteLater，杜绝
        # 完成信号到达时线程尚未返回就被析构（Qt6Core 0xc0000409 实证）。
        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self._log)
        w.progress.connect(self._on_progress)
        w.pageProgress.connect(self._on_page_progress)
        w.finishedWith.connect(self._on_done)
        w.failed.connect(self._on_failed)
        self._worker = w
        self._retired_workers.append(w)
        self._run_start = time.time()
        w.start()

    def _refresh_embedded_warning(self) -> None:
        """r449：OCR 关闭或扫描件关闭时都显示「原样保留、禁止外发」警告。

        两种未处理情形：①关 OCR→文档内嵌照片不脱敏；②关扫描件→PDF 扫描页
        不脱敏（独立图片直接不进产物）。任一成立就警告，默认态（OCR 开、
        扫描件关）也必须让用户看见——此前只在关 OCR 时显示，默认态无提示。
        """
        unsafe = (not self.ck_ocr.isChecked()
                  or not self.ck_process_scans.isChecked())
        self.lb_embedded_warn.setVisible(bool(unsafe))

    def _on_ocr_toggled(self, checked: bool) -> None:
        """r447：OCR 总开关联动扫描件/文字版开关，并刷新风险警告。"""
        if not checked:
            self.ck_process_scans.setChecked(False)
            self.ck_process_scans.setEnabled(False)
            self.ck_ocr_sidecar.setChecked(False)
            self.ck_ocr_sidecar.setEnabled(False)
            self.ck_ocr_sidecar_images.setChecked(False)
            self.ck_ocr_sidecar_images.setEnabled(False)
        else:
            self.ck_process_scans.setEnabled(True)
            self.ck_ocr_sidecar.setEnabled(True)
            self.ck_ocr_sidecar_images.setEnabled(True)
        self._refresh_embedded_warning()

    def _toggle_pause(self) -> None:
        """r352：切换暂停/恢复。挂起运行中子进程，方便临时用电脑。"""
        if self._pause_flag is None or self._worker is None:
            return
        if self._pause_flag.is_set():
            self._pause_flag.clear()
            self.btn_pause.setText("暂停")
            self.btn_pause.setToolTip("挂起运行中的脱敏子进程，电脑可临时他用；大批量分片模式可用。")
            self._log("已恢复脱敏。")
        else:
            self._pause_flag.set()
            self.btn_pause.setText("恢复")
            self.btn_pause.setToolTip("恢复已暂停的脱敏，子进程从挂起点继续。")
            self._log("已暂停：脱敏子进程已挂起，电脑可临时他用；再点「恢复」继续。")

    def _cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            # r352：若正处于暂停态，先解除，避免取消请求被暂停等待阻塞。
            if self._pause_flag is not None:
                self._pause_flag.clear()
                self.btn_pause.setText("暂停")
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
        # r359：清空后进度条应回到隐藏态（运行中由 btn_run 禁用保持可见）。
        self._sync_page_progress_visible()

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
        self._release_worker()
        self.btn_cancel.setEnabled(False)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText("暂停")
        self.progress.setValue(100)
        self.progress.setFormat("%p%")
        self.page_progress.setValue(self.page_progress.maximum())
        self.page_progress.setFormat("PDF 逐页进度（空闲）")
        self._log("")
        self._log(report.render())
        # r354：完成后弹窗展示完整统计（原底部「处理小结」面板已取消）。
        # r442：勾选「完成后退出」时**不弹模态窗**——模态窗必须人工点确定，
        # 否则程序退出流程永远到不了（用户实测反馈）。统计已由上面的
        # report.render() 写入日志，静默收尾即可。
        if self.ck_quit_on_done.isChecked():
            self.btn_run.setEnabled(True)
            self._sync_page_progress_visible()
        else:
            try:
                QMessageBox.information(self, "脱敏完成", self._summary_text(report))
            finally:
                # r358：btn_run 在弹窗关闭后才恢复，模态期间保持禁用防重入。
                self.btn_run.setEnabled(True)
                # r359：运行结束后按队列当前内容同步进度条显隐。
                self._sync_page_progress_visible()
        self._maybe_quit_on_done()

    def _maybe_quit_on_done(self) -> None:
        """r441：勾选「完成后退出」时，主任务收尾后关闭窗口并退出应用。

        QTimer.singleShot(0) 延后到事件循环下一轮——让 finished 信号的
        deleteLater 与本次回调栈先走完，避免在信号槽里直接销毁窗口/线程
        （r356 的 0xc0000409 教训）。closeEvent 会照常守卫仍运行的线程。
        """
        if not self.ck_quit_on_done.isChecked():
            return
        self._log("已勾选「完成后退出」，程序即将关闭。")

        def _quit() -> None:
            app = QApplication.instance()
            if app is not None:
                self.close()
                app.quit()

        QTimer.singleShot(0, _quit)

    def _summary_text(self, report) -> str:
        """构建完成弹窗的统计文本（原 _show_summary，r354 改为弹窗内容）。"""
        elapsed = getattr(report, "elapsed", 0.0) or 0.0
        _mm = int(elapsed // 60)
        _ss = elapsed % 60
        _tstr = f"{elapsed:.1f} 秒" if elapsed < 60 else f"{_mm} 分 {_ss:.1f} 秒"
        total = len(getattr(report, "results", []) or [])
        ok = int(getattr(report, "ok_count", 0) or 0)
        hold = int(getattr(report, "hold", 0) or 0)
        skip = int(getattr(report, "skipped", 0) or 0)
        lines = [f"处理文件：{total} 个（成功 {ok}" +
                 (f"，隔离 {hold}" if hold else "") +
                 (f"，跳过 {skip}" if skip else "") + "）",
                 f"替换实体：{getattr(report, 'replaced_total', 0)} 处 ｜ 耗时：{_tstr}"]
        if getattr(report, "stats", None):
            top = sorted(report.stats.items(), key=lambda kv: -kv[1])[:6]
            parts = [f"{ENTITY_LABELS.get(t, t)} {n}" for t, n in top]
            lines.append("类型分布：" + "，".join(parts))
        if getattr(report, "mapping_files", None):
            lines.append(f"映射表：{len(report.mapping_files)} 个（请本机妥善保管）")
        else:
            lines.append("映射表：未生成（默认，产物不可还原）")
        # r450：未脱敏扫描页数（分片路径经 root_stats 回传）——必须让用户在
        # 完成弹窗里看到「产物含未脱敏扫描页、禁止外发」。
        _su = int(getattr(report, "scan_unredacted", 0) or 0)
        if _su:
            lines.append(f"⚠ 警告：{_su} 页扫描页未脱敏（原页含未脱敏信息已保留，"
                         f"产物禁止外发，需人工处理）")
        return "\n".join(lines)

    def _on_failed(self, tb: str) -> None:
        self._release_worker()
        self.btn_cancel.setEnabled(False)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText("暂停")
        self._log(tb)
        # r442：勾选自动退出时不弹出错模态窗（会挡住退出），异常已在日志。
        if self.ck_quit_on_done.isChecked():
            self.btn_run.setEnabled(True)
        else:
            try:
                QMessageBox.critical(self, "出错", "处理过程中出现异常，详见日志。")
            finally:
                self.btn_run.setEnabled(True)
        # r441：失败也算「运行完毕」，勾选后同样退出（日志已写明异常）。
        self._maybe_quit_on_done()

    # ------------------------------------------------------------ r356：线程安全回收

    def _release_worker(self) -> None:
        """r356：业务完成/失败回调里只断开「当前任务」引用，不碰 QThread 对象。

        为什么不能 self._worker = None：finishedWith.emit() 是在 Worker.run()
        内发出的 queued 信号，GUI 线程执行本槽时工作线程可能还没从 run() 返回。
        PySide6 对无 parent 的 QObject 按 Python 引用计数析构，引用归零会当场
        delete 仍在运行的 QThread → Qt qFatal → 0xc0000409（2026-11-17 实证）。
        真正的对象回收统一交给 _on_worker_finished（QThread.finished 在 run()
        返回后才发出，此时线程已结束，deleteLater 安全）。
        """
        self._worker = None
        self._pause_flag = None

    def _release_review_worker(self) -> None:
        """r436：复核页 Worker 的完成/失败回调里断开引用（同 _release_worker
        的析构时序理由，只是操作独立的 _review_worker 槽）。"""
        self._review_worker = None

    def _on_worker_finished(self) -> None:
        """QThread.finished 槽：线程已结束，此刻才允许安排对象析构。"""
        w = self.sender()
        if w is None:
            return
        try:
            self._retired_workers.remove(w)
        except ValueError:
            pass
        # deleteLater 排到事件循环尾部，确保不会与仍在执行的相关槽重入。
        w.deleteLater()

    def closeEvent(self, event) -> None:
        """r356：关窗前先取消并等待线程退出，杜绝「析构运行中 QThread」。

        没有这个守卫时，用户在批次/复核运行中点 X：最后一个窗口关闭 →
        app.exec() 返回 → MainWindow 析构 → 其持有的 _worker / _retired_workers
        析构仍在运行的 QThread → 与完成回调同款 0xc0000409 fastfail。
        同时保证暂停态子进程被恢复/终止，不留挂起孤儿。
        """
        live = [w for w in self._retired_workers if w.isRunning()]
        if live:
            # 先清暂停标志，让 batch_runner 的暂停循环恢复或走取消分支；
            # 再置 cancel，等当前文件边界/kill 收尾。
            if self._pause_flag is not None:
                self._pause_flag.clear()
            for w in live:
                w.cancel()
            # 上限 12s：单个子进程 kill+wait 上限 10s，留 2s 给线程收尾。
            # wait 会阻塞 GUI 线程，但这是在窗口关闭路径，必须等线程结束。
            stuck = [w for w in live if not w.wait(12000)]
            if stuck:
                # 线程仍未退出：绝对不能放行析构（会重演 0xc0000409）。
                # 拒绝本次关闭，提示用户稍后重试；任务已在取消中，很快会结束。
                QTimer.singleShot(
                    0, lambda: QMessageBox.information(
                        self, "请稍候",
                        "后台任务仍在收尾，窗口暂不关闭。\n"
                        "已发送取消请求，请等几秒后重试关闭窗口。"))
                event.ignore()
                return
        event.accept()

    # ------------------------------------------------------------ 还原

    def _restore(self) -> None:
        raw = self.ed_restore_inputs.text().strip()
        mapping = self.ed_restore_map.text().strip()
        if not raw or not mapping:
            QMessageBox.information(self, "提示", "请填写待还原路径与映射表路径")
            return
        if self._worker is not None:
            return
        inputs = [p.strip() for p in raw.replace(";", "|").split("|") if p.strip()]
        cfg = RedactConfig(password=self.ed_restore_pwd.text())
        # r409：run_restore 逐文件解密+回写，主线程跑会冻结 UI——迁 Worker。
        self.btn_restore.setEnabled(False)

        def fn(log, progress, cancel, page_progress=None):
            return pipeline.run_restore(inputs, cfg, mapping, log=log)

        w = Worker(fn, self)
        w.finished.connect(self._on_worker_finished)
        w.logLine.connect(self.restore_log.append)
        w.finishedWith.connect(self._restore_done)
        w.failed.connect(self._restore_failed)
        self._worker = w
        self._retired_workers.append(w)
        w.start()

    def _restore_done(self, report) -> None:
        self._release_worker()
        self.restore_log.append("")
        self.restore_log.append(report.render())
        QMessageBox.information(self, "完成", "还原结束，详见日志。")
        self.btn_restore.setEnabled(True)

    def _restore_failed(self, tb: str) -> None:
        self._release_worker()
        self.restore_log.append(tb)
        last = tb.splitlines()[-1] if tb.splitlines() else "未知错误"
        QMessageBox.critical(self, "出错", last)
        self.btn_restore.setEnabled(True)

    def _open_ai_restore_dialog(self) -> None:
        """r336 / Z-0044：AI 回稿回填对话框。

        把 AI（Kimi/DeepSeek/ChatGPT 等）返回的含假名文本，用产生该批假名的
        映射表换回原文。纯本地纯内存：不写盘、不联网、不改映射表。默认带出
        还原页已填的映射表路径与密码，用户可独立修改。
        r334 后假名批次间随机——必须用对的映射表，UI 明确告知此约束。
        """
        from .mapping import MappingStore, restore_ai_text

        dlg = QDialog(self)
        dlg.setWindowTitle("AI 回稿回填（本地 · 不联网）")
        dlg.resize(680, 520)
        v = QVBoxLayout(dlg)
        hint = QLabel(
            "把 AI 返回的含假名文本粘到下方，点「回填」换回原文。\n"
            "· 必须用产生这批假名的同一张映射表（假名按批次随机，跨批次不通用）；\n"
            "· 全程本地内存处理：不写盘、不联网、不改动映射表；\n"
            "· 回填结果请人工复核后再使用。")
        hint.setWordWrap(True)
        hint.setStyleSheet(_QSS_HINT)
        v.addWidget(hint)

        f = QFormLayout()
        ed_map = QLineEdit(self.ed_restore_map.text().strip())
        ed_pwd = QLineEdit(self.ed_restore_pwd.text())
        ed_pwd.setEchoMode(QLineEdit.Password)
        row_map = QHBoxLayout()
        b_pick = QPushButton("选择…")

        def pick() -> None:
            p, _ = QFileDialog.getOpenFileName(
                dlg, "选择映射表", filter="映射表 (*.map);;所有文件 (*.*)")
            if p:
                ed_map.setText(p)
        b_pick.clicked.connect(pick)
        row_map.addWidget(ed_map, 1)
        row_map.addWidget(b_pick)
        f.addRow("映射表：", row_map)
        f.addRow("密码：", ed_pwd)
        v.addLayout(f)

        v.addWidget(QLabel("AI 回稿文本（含假名）："))
        te_in = QTextEdit()
        te_in.setPlaceholderText("在此粘贴 AI 返回的文本，例如：当事人A 于 2026年…向 机构001 提交…")
        v.addWidget(te_in, 1)
        btn_run = QPushButton("回填为原文")
        v.addWidget(btn_run)
        v.addWidget(QLabel("回填结果："))
        te_out = QTextEdit()
        te_out.setReadOnly(True)
        v.addWidget(te_out, 1)
        status = QLabel("")
        status.setWordWrap(True)
        v.addWidget(status)

        def do_restore() -> None:
            map_path = ed_map.text().strip()
            raw = te_in.toPlainText()
            if not map_path or not os.path.isfile(map_path):
                QMessageBox.information(dlg, "提示", "请先选择有效的映射表文件。")
                return
            if not raw.strip():
                QMessageBox.information(dlg, "提示", "请先粘贴 AI 回稿文本。")
                return
            # r006（r408 红线收尾）：MappingStore.load 要做 PBKDF2 密钥
            # 派生 + 全表解密，restore_ai_text 全文多趟替换——主线程跑会
            # 冻结对话框。迁 Worker（与剪贴板/审计同款）；快照参数在主
            # 线程取，结果经信号回主线程更新 UI。
            if getattr(dlg, "_working", False):
                return
            pwd_snap = ed_pwd.text()
            dlg._working = True
            btn_run.setEnabled(False)
            status.setText("回填中…")
            status.setStyleSheet(_QSS_HINT)

            def fn(log, progress, cancel, page_progress=None):
                store = MappingStore.load(map_path, pwd_snap)
                result, count = restore_ai_text(raw, store)
                # J-0282：回填后即时校验（假名残留检测 + 覆盖统计，零明文）。
                from .restore_verify import verify_restore

                vr = verify_restore(raw, result, store)
                return result, count, vr

            def _on_done(res) -> None:
                result, count, vr = res
                te_out.setPlainText(result)
                msg = "已回填 %d 处；结果仅在内存，未写盘、未联网，请人工复核。" % count
                if vr.matched:
                    msg += "\n还原校验：机会 %d，已还原 %d，残留 %d" % (
                        vr.opportunities, vr.restored, vr.leftover)
                if vr.leftover > 0:
                    msg += "\n⚠ 有假名残留，回填不完整：请确认使用的是产生这批假名的同一张映射表。"
                    status.setText(msg)
                    status.setStyleSheet("color:#ff7b7b;font-size:11px;")
                else:
                    status.setText(msg)
                    status.setStyleSheet(_QSS_OK)
                self._log(f"AI 回稿回填：{count} 处（映射表 {os.path.basename(map_path)}）")
                dlg._working = False
                btn_run.setEnabled(True)

            def _on_failed(tb: str) -> None:
                last = tb.splitlines()[-1] if tb.splitlines() else "未知错误"
                status.setText("回填失败：%s" % last)
                status.setStyleSheet("color:#ff7b7b;font-size:11px;")
                self._log(f"AI 回稿回填失败：{last}")
                dlg._working = False
                btn_run.setEnabled(True)

            w = Worker(fn, self)
            w.finished.connect(self._on_worker_finished)
            self._retired_workers.append(w)
            w.finishedWith.connect(_on_done)
            w.failed.connect(_on_failed)
            w.start()

        btn_run.clicked.connect(do_restore)
        dlg.exec_()


# ---------------------------------------------------------------- 入口


def launch() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = MainWindow()
    win.show()
    return app.exec()
