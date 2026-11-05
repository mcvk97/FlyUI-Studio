"""主题与通用控件。中文界面、深色工业风、高 DPI 友好。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

ACCENT = "#4c8dff"
ACCENT_SOFT = "#1f3352"
BG0 = "#0e1218"
BG1 = "#151a22"
BG2 = "#1c222c"
LINE = "#2a323e"
TEXT = "#dbe2ea"
TEXT_DIM = "#8b95a3"
OK = "#3fb950"
WARN = "#d29922"
ERR = "#f85149"

QSS = f"""
* {{ font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", sans-serif; }}
QMainWindow, QWidget {{ background: {BG0}; color: {TEXT}; }}
/* 3D 视口是 QVTKRenderWindowInteractor 的原生子窗口：QSS 的父级背景会被它
   继承绘制，把 VTK 渲出的画面整块盖住（表现为视口一片空白）。这里显式放行。 */
QVTKRenderWindowInteractor {{ background: transparent; border: none; }}
QWidget#Sidebar, QWidget#RightBar {{ background: {BG1}; }}
QLabel {{ color: {TEXT}; background: transparent; }}
QMenuBar {{ background: {BG1}; color: {TEXT}; border-bottom: 1px solid {LINE}; }}
QMenuBar::item {{ padding: 5px 11px; background: transparent; }}
QMenuBar::item:selected {{ background: {ACCENT_SOFT}; }}
QMenu {{ background: {BG2}; border: 1px solid {LINE}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
QMenu::item:selected {{ background: {ACCENT_SOFT}; }}
QToolBar {{ background: {BG1}; border-bottom: 1px solid {LINE}; spacing: 4px; padding: 4px 6px; }}
QToolButton {{ background: transparent; color: {TEXT}; padding: 5px 9px; border-radius: 5px; }}
QToolButton:hover {{ background: {BG2}; }}
QToolButton:pressed {{ background: {ACCENT_SOFT}; }}
QPushButton {{ background: {BG2}; color: {TEXT}; border: 1px solid {LINE};
               padding: 6px 12px; border-radius: 5px; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:pressed {{ background: {ACCENT_SOFT}; }}
QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: #ffffff; font-weight: 600; }}
QPushButton#primary:hover {{ background: #5c99ff; }}
QPushButton:disabled {{ color: #5a6472; border-color: #232a34; }}
/* 「添加部件」：主操作按钮，视觉上要能一眼找到 */
QToolButton#addPart {{
    background: {ACCENT_SOFT}; color: #dce6f5;
    border: 1px solid #2f4a72; border-radius: 5px;
    padding: 6px 10px; text-align: left; font-weight: 600; }}
QToolButton#addPart:hover {{ background: #22364f; border-color: {ACCENT}; color: #ffffff; }}
QToolButton#addPart:pressed {{ background: {ACCENT}; color: #ffffff; }}
QToolButton#addPart::menu-indicator {{ image: none; subcontrol-position: right center;
    right: 8px; }}
QTreeWidget, QTableWidget, QListWidget, QPlainTextEdit, QTextEdit {{
    background: {BG1}; alternate-background-color: #171d25;
    border: 1px solid {LINE}; border-radius: 6px; selection-background-color: {ACCENT_SOFT};
    selection-color: #ffffff; }}
QHeaderView::section {{ background: {BG2}; color: {TEXT_DIM}; border: none;
    border-bottom: 1px solid {LINE}; padding: 5px 6px; }}
QTreeWidget::item {{ padding: 3px 2px; }}
QTreeWidget::item:selected {{ background: {ACCENT_SOFT}; }}
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox {{
    background: {BG2}; border: 1px solid {LINE}; border-radius: 4px;
    padding: 4px 6px; color: {TEXT}; min-height: 18px; }}
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QLineEdit[invalid="true"], QDoubleSpinBox[invalid="true"] {{ border-color: {ERR}; background: #2b1a1c; }}
QComboBox::drop-down {{ border: none; width: 16px; }}
QComboBox QAbstractItemView {{ background: {BG2}; border: 1px solid {LINE};
    selection-background-color: {ACCENT_SOFT}; }}
QGroupBox {{ border: 1px solid {LINE}; border-radius: 6px; margin-top: 14px; padding-top: 6px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {TEXT_DIM}; }}
QTabWidget::pane {{ border: 1px solid {LINE}; border-radius: 6px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {TEXT_DIM}; padding: 6px 14px;
    border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QSplitter::handle {{ background: {LINE}; }}
QStatusBar {{ background: {BG1}; border-top: 1px solid {LINE}; color: {TEXT_DIM}; }}
QStatusBar QLabel {{ color: {TEXT_DIM}; }}
QProgressBar {{ background: {BG2}; border: none; border-radius: 3px; height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #333c49; border-radius: 5px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #47525f; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: #333c49; border-radius: 5px; min-width: 24px; }}
QCheckBox {{ spacing: 6px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {LINE};
    border-radius: 3px; background: {BG2}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QToolTip {{ background: {BG2}; color: {TEXT}; border: 1px solid {LINE}; padding: 4px 6px; }}
QSlider::groove:horizontal {{ height: 4px; background: {BG2}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {ACCENT}; width: 12px; margin: -5px 0; border-radius: 6px; }}
"""


def app_icon():
    """程序图标。

    打包版优先用 assets/flyui.ico —— Windows 任务栏与 Alt+Tab 只用 .ico 里的
    多尺寸位图，纯矢量 QPixmap 在部分缩放比下会糊。取不到时退回矢量绘制，
    这样源码跑与 exe 跑长得一样，也不会因为少一个文件就启动失败。
    """
    ico = _ico_path()
    if ico:
        qi = QIcon(ico)
        if not qi.isNull():
            return qi
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(ACCENT))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setBrush(QColor("#ffffff"))
    # 一个简化的飞机俯视轮廓
    p.drawPolygon([
        _pt(32, 10), _pt(35, 26), _pt(54, 34), _pt(54, 38), _pt(35, 34),
        _pt(35, 48), _pt(41, 53), _pt(41, 56), _pt(32, 53), _pt(23, 56),
        _pt(23, 53), _pt(29, 48), _pt(29, 34), _pt(10, 38), _pt(10, 34),
        _pt(29, 26),
    ])
    p.end()
    return QIcon(pm)


def _ico_path():
    """源码运行与 PyInstaller 打包 (sys._MEIPASS) 两种情况都要找得到。"""
    import os
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        os.path.join(here, "..", "assets", "flyui.ico"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "assets", "flyui.ico"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "flyui", "assets", "flyui.ico"),
    ]
    for c in cands:
        c = os.path.normpath(c)
        if c and os.path.exists(c):
            return c
    return None


def _pt(x, y):
    from PySide6.QtCore import QPoint
    return QPoint(x, y)


class Badge(QLabel):
    """小标签：用于显示"估算""过期""未验证"。"""

    STYLES = {
        "ok": (OK, "#12281a"),
        "warn": (WARN, "#2b2410"),
        "err": (ERR, "#2b1517"),
        "info": (ACCENT, "#152238"),
        "dim": (TEXT_DIM, "#1b212a"),
    }

    def __init__(self, text="", kind="dim", parent=None):
        super().__init__(text, parent)
        self.set_kind(kind)
        self.setAlignment(Qt.AlignCenter)

    def set_kind(self, kind, text=None):
        fg, bg = self.STYLES.get(kind, self.STYLES["dim"])
        self.setStyleSheet(
            f"color:{fg};background:{bg};border:1px solid {fg}55;border-radius:8px;"
            f"padding:1px 7px;font-size:11px;")
        if text is not None:
            self.setText(text)


class SectionTitle(QWidget):
    """小节标题 + 可选右侧控件。"""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lab = QLabel(text)
        f = QFont()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 0.5)
        lab.setFont(f)
        lay.addWidget(lab)
        lay.addStretch(1)
        self.lay = lay


class HLine(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.HLine)
        self.setStyleSheet(f"color:{LINE};")
        self.setFixedHeight(1)


def init_app(argv):
    """创建 QApplication 并统一主题。"""
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("FlyUI Studio")
    app.setOrganizationName("FlyUI")
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    app.setWindowIcon(app_icon())
    return app
