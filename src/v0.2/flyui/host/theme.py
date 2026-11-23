"""主题与通用控件。中文界面、深色/浅色双主题、高 DPI 友好。

主题做成"令牌表 + 动态取值"，不是两套写死的 QSS：

- 颜色全部收进 `_THEMES`，模块级用 PEP 562 的 `__getattr__` 转发，
  所以 `theme.LINE` 永远返回**当前**主题的值，不需要重启程序；
- 全局 QSS 由 `build_qss()` 生成，切换时整份替换（Qt 自带重绘）；
- 内联样式（`setStyleSheet` 写在控件上的那些）QSS 覆盖不到，各面板
  自己实现 `apply_theme()`，由 `on_theme_changed` 回调统一触发。

为什么不用 `from host.theme import LINE`：那是导入时快照，切主题后
不会变。新代码一律 `from host import theme` 再 `theme.LINE`。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QSize, QSettings
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

# ---------------------------------------------------------------- 令牌表

DARK = {
    "name": "dark", "label": "深色",
    "ACCENT": "#4c8dff", "ACCENT_SOFT": "#1f3352", "ACCENT_HOVER": "#5c99ff",
    "ACCENT_TEXT": "#dce6f5", "ACCENT_LINE": "#2f4a72",
    "BG0": "#0e1218", "BG1": "#151a22", "BG2": "#1c222c", "BG3": "#232a34",
    "BG_ALT": "#171d25", "BG_HOVER": "#22364f",
    "LINE": "#2a323e", "LINE_SOFT": "#232a34",
    "TEXT": "#dbe2ea", "TEXT_DIM": "#8b95a3", "TEXT_MUTE": "#5f6875",
    "TEXT_ON_ACCENT": "#ffffff",
    "SCROLL": "#333c49", "SCROLL_HOVER": "#47525f",
    "OK": "#3fb950", "WARN": "#d29922", "ERR": "#f85149",
    "OK_BG": "#12281a", "WARN_BG": "#2b2410", "ERR_BG": "#2b1517",
    "INFO_BG": "#152238", "DIM_BG": "#1b212a",
    "INPUT_BG": "#1c222c", "INPUT_DISABLED": "#5a6472", "INPUT_DISABLED_LINE": "#232a34",
    "INVALID_BG": "#2b1a1c",
    "VIEW_BG": (0.070, 0.086, 0.114), "VIEW_BG2": (0.16, 0.19, 0.25),
    "VIEW_EMPTY": "#8b95a1",
    "GRID": (0.22, 0.26, 0.32),
}

LIGHT = {
    "name": "light", "label": "浅色",
    "ACCENT": "#2563eb", "ACCENT_SOFT": "#dbeafe", "ACCENT_HOVER": "#1d4ed8",
    "ACCENT_TEXT": "#1e3a8a", "ACCENT_LINE": "#93b4f0",
    "BG0": "#f4f6f9", "BG1": "#ffffff", "BG2": "#f0f3f7", "BG3": "#e4e9f0",
    "BG_ALT": "#fafbfd", "BG_HOVER": "#e8eefb",
    "LINE": "#d5dce6", "LINE_SOFT": "#e3e8ef",
    "TEXT": "#1b2430", "TEXT_DIM": "#5b6673", "TEXT_MUTE": "#8b95a2",
    "TEXT_ON_ACCENT": "#ffffff",
    "SCROLL": "#c3cbd6", "SCROLL_HOVER": "#a8b2bf",
    "OK": "#1a7f37", "WARN": "#9a6700", "ERR": "#c6282f",
    "OK_BG": "#e6f5ea", "WARN_BG": "#fdf4d9", "ERR_BG": "#fbe8e9",
    "INFO_BG": "#e6effd", "DIM_BG": "#eef1f5",
    "INPUT_BG": "#ffffff", "INPUT_DISABLED": "#9aa4b1", "INPUT_DISABLED_LINE": "#e3e8ef",
    "INVALID_BG": "#fbe8e9",
    # 3D 视口：浅主题下用近白的灰渐变，否则中间一块黑板和四周割裂
    "VIEW_BG": (0.945, 0.955, 0.968), "VIEW_BG2": (1.0, 1.0, 1.0),
    "VIEW_EMPTY": "#8b95a2",
    "GRID": (0.78, 0.81, 0.85),
}

# ---------------------------------------------------------------- 字号层级

# 原来字号是散的：11px 用于单位与状态、12px 用于说明、13px 用于标题，
# 全局默认字号还是系统默认。结果是"标题比正文还小"、参数名和说明同一个大小，
# 扫一眼分不清哪个是能改的、哪个是解释。
#
# 这里定死一套层级，界面各处只引用语义名（不写死 px）：
#   TITLE  面板/窗口主标题
#   HEAD   分组小节标题（几何参数、截面编辑…）
#   BODY   正文与可编辑控件（参数名、按钮、表格内容）
#   DESC   辅助说明（单位、影响提示、表格副文本）
#   MICRO  极小的角标与元信息（计数、徽标）
# 字号阶梯（px）。2026-11-20 用户要求"有主次、不能过小"：
# 原来是 16/14/13/12/11 —— 相邻两级只差 1 px，标题和正文看着差不多；
# 而最小的 11 px 在 1366×768 的笔记本上基本是"糊成一片"。
# 2026-11-21 用户复核：20/18 的顶部太抢，改成 18/16/14/13/12——
# 相邻级差 2/2/1/1，既分得出主次，又不会有大小跳。
#   TITLE 页面/对话框主标题（模型库大标题、关于框）
#   HEAD  分区标题（部件树、显示、参数分组）与卡片标题
#   BODY  正文：树节点、参数名、按钮、列表项
#   DESC  次要说明：副标题、摘要、行内提示
#   MICRO 最小：单位、角标、计数
# 数值是**像素**，任何控件（QSS 或 QFont）读同一个令牌就该显示同样大小。
FONT_SIZES = {
    "TITLE": 18,
    "HEAD": 16,
    "BODY": 14,
    "DESC": 13,
    "MICRO": 12,
}


def fs(name):
    """取语义字号（px）。`theme.fs("HEAD")` → 14"""
    return FONT_SIZES[name]


def fs_px(name):
    return f"{FONT_SIZES[name]}px"

_THEMES = {"dark": DARK, "light": LIGHT}
_current = "dark"
_listeners = []


def current_name():
    return _current


def is_dark():
    return _current == "dark"


def tokens(name=None):
    return _THEMES.get(name or _current, DARK)


def __getattr__(name):
    """`theme.LINE` 这类访问永远取当前主题的值（PEP 562）。"""
    t = _THEMES[_current]
    if name in t:
        return t[name]
    raise AttributeError(f"theme has no token {name!r}")


def on_theme_changed(cb):
    """注册主题切换回调；重复注册同一函数会被忽略。"""
    if cb not in _listeners:
        _listeners.append(cb)


_ARROW_CACHE = {}


def _arrow_png(kind, color):
    """把下拉三角渲染成 PNG，返回 QSS 能用的路径。

    为什么必须落文件：QSS 的 `image:` 只认 `url(...)`，塞不进 QPixmap。
    之前 `QComboBox::drop-down` 只写了 border/width 却没给 down-arrow，
    Qt 就认定"这个子控件我自己画"，结果一枚箭头都不画——所有下拉框
    看起来就是个普通输入框（2026-11-22 用户反馈"下拉菜单没有向下箭头"）。

    文件按「种类 + 颜色」命名：切主题时颜色变、自然换一张，不互相覆盖。
    没有 QApplication 时（纯逻辑测试）返回空串，调用方会跳过这条 QSS，
    不能因为画不出图标把整个主题装配拖崩。
    """
    key = (kind, color)
    if key in _ARROW_CACHE:
        return _ARROW_CACHE[key]
    path = ""
    try:
        import os
        import tempfile
        from host import icons
        d = os.path.join(tempfile.gettempdir(), "flyui_qss")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "chevron_%s_%s.png" % (kind, color.strip("#")))
        if not os.path.exists(p):
            icons.render(kind, color, 12, ratio=2).save(p, "PNG")
        path = p.replace("\\", "/")
    except Exception:            # noqa: BLE001  图标缺失不该阻断主题
        path = ""
    _ARROW_CACHE[key] = path
    return path


def build_qss(t=None):
    c = t or _THEMES[_current]
    f = FONT_SIZES
    # 下拉三角（QComboBox / 菜单子项 / 「添加部件」按钮）
    _down = _arrow_png("chevron_down", c["TEXT_DIM"])
    _right = _arrow_png("chevron_right", c["TEXT_DIM"])
    _down_css = f"image: url({_down}); width: 10px; height: 10px;" if _down else ""
    _right_css = f"image: url({_right}); width: 10px; height: 10px;" if _right else ""
    _rule_down = (f"QComboBox::down-arrow {{ {_down_css} }}"
                  if _down_css else "")
    _menu_img = f"url({_down})" if _down else "none"
    _rule_right = (f"QMenu::right-arrow {{ {_right_css} }}"
                   if _right_css else "")
    return f"""
* {{ font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", sans-serif;
    font-size: {f['BODY']}px; }}
QMainWindow, QWidget {{ background: {c['BG0']}; color: {c['TEXT']}; }}
/* 3D 视口是 QVTKRenderWindowInteractor 的原生子窗口：QSS 的父级背景会被它
   继承绘制，把 VTK 渲出的画面整块盖住（表现为视口一片空白）。这里显式放行。 */
QVTKRenderWindowInteractor {{ background: transparent; border: none; }}
QWidget#Sidebar, QWidget#RightBar, QWidget#FuncPage {{ background: {c['BG1']}; }}
QWidget#PreviewBand {{ background: {c['BG1']}; border-top: 1px solid {c['LINE']}; }}
/* 3D 视口的空状态卡片：**必须自带不透明背景**。它是叠在 VTK 原生窗口上的
   Qt 控件，原生窗口区域不会参与 Qt 的透明合成——透明底会露出未初始化的
   黑像素（浅色主题下就是视口中间一条黑带，2026-11-23 用户截图）。 */
QFrame#ViewEmpty {{ background: {c['BG1']}; border: 1px solid {c['LINE']};
    border-radius: 8px; }}
QFrame#ViewEmpty QLabel {{ background: transparent; color: {c['TEXT_DIM']};
    font-size: {f['BODY']}px; }}
/* 最左侧功能栏：底色比侧栏深一档，与部件树分开；选中项用左侧竖条 + 浅底，
   竖条是唯一不依赖颜色深浅的"当前在哪一页"标记，浅色主题下也认得出。 */
QWidget#FuncRail {{ background: {c['BG0']}; border-right: 1px solid {c['LINE']}; }}
QWidget#FuncRail QToolButton {{ padding: 0; border: none;
    border-left: 2px solid transparent; border-radius: 6px;
    color: {c['TEXT_DIM']}; }}
QWidget#FuncRail QToolButton:hover {{ background: {c['BG2']}; }}
QWidget#FuncRail QToolButton:checked {{ background: {c['ACCENT_SOFT']};
    border-left: 2px solid {c['ACCENT']}; color: {c['ACCENT_TEXT']}; }}
QLabel {{ color: {c['TEXT']}; background: transparent; }}
QMenuBar {{ background: {c['BG1']}; color: {c['TEXT']}; border-bottom: 1px solid {c['LINE']}; }}
QMenuBar::item {{ padding: 5px 11px; background: transparent; }}
QMenuBar::item:selected {{ background: {c['ACCENT_SOFT']}; }}
QMenu {{ background: {c['BG1']}; color: {c['TEXT']}; border: 1px solid {c['LINE']}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
QMenu::item:selected {{ background: {c['ACCENT_SOFT']}; color: {c['TEXT']}; }}
QMenu::separator {{ height: 1px; background: {c['LINE']}; margin: 4px 8px; }}
QToolBar {{ background: {c['BG1']}; border-bottom: 1px solid {c['LINE']}; spacing: 4px; padding: 4px 6px; }}
QToolBar QLabel {{ color: {c['TEXT_DIM']}; font-size: {f['DESC']}px; }}
QToolButton {{ background: transparent; color: {c['TEXT']}; padding: 5px 9px; border-radius: 5px; }}
QToolButton:hover {{ background: {c['BG2']}; }}
QToolButton:pressed {{ background: {c['ACCENT_SOFT']}; }}
QPushButton {{ background: {c['BG2']}; color: {c['TEXT']}; border: 1px solid {c['LINE']};
               padding: 6px 12px; border-radius: 5px; }}
QPushButton:hover {{ border-color: {c['ACCENT']}; }}
QPushButton:pressed {{ background: {c['ACCENT_SOFT']}; }}
QPushButton#primary {{ background: {c['ACCENT']}; border-color: {c['ACCENT']}; color: {c['TEXT_ON_ACCENT']}; font-weight: 600; }}
QPushButton#primary:hover {{ background: {c['ACCENT_HOVER']}; }}
QPushButton:disabled {{ color: {c['INPUT_DISABLED']}; border-color: {c['INPUT_DISABLED_LINE']}; }}
/* 「添加部件」：主操作按钮，视觉上要能一眼找到 */
QToolButton#addPart {{
    background: {c['ACCENT_SOFT']}; color: {c['ACCENT_TEXT']};
    border: 1px solid {c['ACCENT_LINE']}; border-radius: 5px;
    padding: 7px 10px; text-align: left; font-weight: 600; font-size: {f['BODY']}px; }}
QToolButton#addPart:hover {{ background: {c['BG_HOVER']}; border-color: {c['ACCENT']}; }}
QToolButton#addPart:pressed {{ background: {c['ACCENT']}; color: {c['TEXT_ON_ACCENT']}; }}
QToolButton#addPart::menu-indicator {{ image: {_menu_img}; subcontrol-position: right center;
    right: 8px; width: 10px; height: 10px; }}
/* 主题切换：两个互斥的分段按钮 */
QPushButton#themeSeg {{ background: {c['BG2']}; border: 1px solid {c['LINE']};
    border-radius: 5px; padding: 4px 10px; color: {c['TEXT_DIM']}; }}
QPushButton#themeSeg:checked {{ background: {c['ACCENT_SOFT']}; color: {c['ACCENT_TEXT']};
    border-color: {c['ACCENT_LINE']}; font-weight: 600; }}
/* 「显示模式」实体/线框：同一套分段按钮视觉（2026-11-18 用户要求并排勾选，不用下拉） */
QPushButton#segBtn {{ background: {c['BG2']}; border: 1px solid {c['LINE']};
    border-radius: 5px; padding: 4px 8px; color: {c['TEXT_DIM']};
    font-size: {f['DESC']}px; }}
QPushButton#segBtn:hover {{ border-color: {c['ACCENT']}; }}
QPushButton#segBtn:checked {{ background: {c['ACCENT_SOFT']}; color: {c['ACCENT_TEXT']};
    border-color: {c['ACCENT_LINE']}; font-weight: 600; }}
/* 左栏上下分栏的拖动手柄：默认太细，抓不住 */
QSplitter#SideSplit::handle {{ background: {c['BG1']}; height: 7px; }}
QSplitter#SideSplit::handle:hover {{ background: {c['ACCENT_LINE']}; }}
QTreeWidget, QTableWidget, QListWidget, QPlainTextEdit, QTextEdit {{
    background: {c['BG1']}; alternate-background-color: {c['BG_ALT']};
    border: 1px solid {c['LINE']}; border-radius: 6px; selection-background-color: {c['ACCENT_SOFT']};
    selection-color: {c['TEXT']}; }}
QHeaderView::section {{ background: {c['BG2']}; color: {c['TEXT_DIM']}; border: none;
    border-bottom: 1px solid {c['LINE']}; padding: 6px 6px; font-size: {f['DESC']}px; }}
QTreeWidget::item {{ padding: 4px 2px; }}
QTreeWidget::item:selected {{ background: {c['ACCENT_SOFT']}; color: {c['TEXT']}; }}
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox {{
    background: {c['INPUT_BG']}; border: 1px solid {c['LINE']}; border-radius: 4px;
    padding: 4px 6px; color: {c['TEXT']}; min-height: 20px; }}
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {c['ACCENT']}; }}
QLineEdit[invalid="true"], QDoubleSpinBox[invalid="true"] {{ border-color: {c['ERR']}; background: {c['INVALID_BG']}; }}
/* 下拉框：右侧保留一条 18 px 的箭头区，箭头图片按主题色生成
   （QComboBox 覆盖了 ::drop-down 就必须显式给 ::down-arrow，否则空白） */
QComboBox::drop-down {{ border: none; width: 18px; }}
{_rule_down}
{_rule_right}
QComboBox QAbstractItemView {{ background: {c['BG1']}; color: {c['TEXT']};
    border: 1px solid {c['LINE']}; selection-background-color: {c['ACCENT_SOFT']};
    selection-color: {c['TEXT']}; }}
QGroupBox {{ border: 1px solid {c['LINE']}; border-radius: 6px; margin-top: 14px; padding-top: 6px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {c['TEXT_DIM']}; }}
QTabWidget::pane {{ border: 1px solid {c['LINE']}; border-radius: 6px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {c['TEXT_DIM']}; padding: 7px 16px;
    border-bottom: 2px solid transparent; font-size: {f['BODY']}px; }}
QTabBar::tab:selected {{ color: {c['TEXT']}; border-bottom: 2px solid {c['ACCENT']}; }}
QSplitter::handle {{ background: {c['LINE']}; }}
QSplitter::handle:hover {{ background: {c['ACCENT']}; }}
QStatusBar {{ background: {c['BG1']}; border-top: 1px solid {c['LINE']}; color: {c['TEXT_DIM']}; }}
QStatusBar QLabel {{ color: {c['TEXT_DIM']}; font-size: {f['DESC']}px; }}
QProgressBar {{ background: {c['BG2']}; border: none; border-radius: 3px; height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {c['ACCENT']}; border-radius: 3px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c['SCROLL']}; border-radius: 5px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: {c['SCROLL_HOVER']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: {c['SCROLL']}; border-radius: 5px; min-width: 24px; }}
QCheckBox {{ spacing: 6px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {c['LINE']};
    border-radius: 3px; background: {c['INPUT_BG']}; }}
QCheckBox::indicator:checked {{ background: {c['ACCENT']}; border-color: {c['ACCENT']}; }}
QToolTip {{ background: {c['BG1']}; color: {c['TEXT']}; border: 1px solid {c['LINE']}; padding: 4px 6px; }}

/* 滑块：参数行里的连续调节。轨道细、手柄大，暗色下不发白。 */
QSlider::groove:horizontal {{ height: 4px; background: {c['BG3']}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {c['ACCENT']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {c['ACCENT']}; width: 13px; height: 13px;
    margin: -5px 0; border-radius: 7px; border: 2px solid {c['BG1']}; }}
QSlider::handle:horizontal:hover {{ background: {c['ACCENT_HOVER']}; }}
QSlider::groove:horizontal:disabled {{ background: {c['BG2']}; }}
QSlider::handle:horizontal:disabled {{ background: {c['INPUT_DISABLED']}; }}

/* 数值步进控件：◀ 值 ▶。不用 QSpinBox —— 它的滚轮会误改参数。 */
NumericField {{ background: {c['INPUT_BG']}; border: 1px solid {c['LINE']}; border-radius: 4px; }}
NumericField[focused="true"] {{ border-color: {c['ACCENT']}; }}
NumericField[invalid="true"] {{ border-color: {c['ERR']}; background: {c['INVALID_BG']}; }}
NumericField[warn="true"] {{ border-color: {c['WARN']}; }}
/* 只读数值（如端截面的 X 位置）：虚线框 + 深底，一眼看出"能看不能改" */
NumericField:disabled {{ background: {c['BG0']}; border: 1px dashed {c['INPUT_DISABLED_LINE']}; }}
QToolButton#numStep {{ background: transparent; border: none; color: {c['TEXT_DIM']};
    padding: 0; margin: 0; border-radius: 3px; }}
QToolButton#numStep:hover {{ background: {c['BG3']}; color: {c['TEXT']}; }}
QToolButton#numStep:pressed {{ background: {c['ACCENT_SOFT']}; color: {c['ACCENT_TEXT']}; }}
QToolButton#numStep:disabled {{ color: {c['INPUT_DISABLED']}; }}
QLineEdit#numEdit {{ background: transparent; border: none; padding: 0; margin: 0;
    color: {c['TEXT']}; }}
QLineEdit#numEdit:focus {{ border: none; }}
QLineEdit#numEdit:disabled {{ color: {c['INPUT_DISABLED']}; }}

/* 参数行的分段小标题（"几何参数"这类）：字大一号 + 左侧竖条 + 下方细线 */
QToolButton#groupHead {{ border: none; border-left: 3px solid {c['ACCENT']};
    background: transparent; color: {c['TEXT']}; font-size: {f['HEAD']}px;
    font-weight: 600; padding: 6px 2px 6px 7px; text-align: left; }}
QToolButton#groupHead:hover {{ background: {c['BG2']}; }}
/* 截面编辑的段号标签页（#0 #1 #2 …） */
QToolButton#secTab {{ border: 1px solid {c['LINE']}; border-radius: 4px;
    background: {c['BG2']}; color: {c['TEXT_DIM']}; padding: 4px 10px;
    font-size: {f['DESC']}px; min-width: 30px; }}
QToolButton#secTab:hover {{ background: {c['BG3']}; color: {c['TEXT']}; }}
QToolButton#secTab:checked {{ background: {c['ACCENT_SOFT']}; color: {c['ACCENT_TEXT']};
    border-color: {c['ACCENT_LINE']}; font-weight: 600; }}
"""


def _make_palette(t):
    """与主题配套的调色板。

    QSS 只覆盖它认识的控件与子控件；原生对话框、菜单阴影、VTK 原生子窗口
    周围那圈底色都取 palette。只换 QSS 不换 palette，浅色主题下会留下深色
    边角（表现为"切了主题但窗口某几块还是黑的"）。
    """
    from PySide6.QtGui import QPalette
    p = QPalette()
    p.setColor(QPalette.Window, QColor(t["BG0"]))
    p.setColor(QPalette.WindowText, QColor(t["TEXT"]))
    p.setColor(QPalette.Base, QColor(t["BG1"]))
    p.setColor(QPalette.AlternateBase, QColor(t["BG_ALT"]))
    p.setColor(QPalette.Text, QColor(t["TEXT"]))
    p.setColor(QPalette.Button, QColor(t["BG2"]))
    p.setColor(QPalette.ButtonText, QColor(t["TEXT"]))
    p.setColor(QPalette.BrightText, QColor(t["ERR"]))
    p.setColor(QPalette.Highlight, QColor(t["ACCENT_SOFT"]))
    p.setColor(QPalette.HighlightedText, QColor(t["TEXT"]))
    p.setColor(QPalette.ToolTipBase, QColor(t["BG1"]))
    p.setColor(QPalette.ToolTipText, QColor(t["TEXT"]))
    p.setColor(QPalette.PlaceholderText, QColor(t["TEXT_MUTE"]))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        p.setColor(QPalette.Disabled, role, QColor(t["INPUT_DISABLED"]))
    return p


# ---------------------------------------------------------------- 切换

def apply_theme(app, name):
    """切主题：替换全局 QSS + 调色板 + 通知各面板重设内联样式。"""
    global _current
    _current = name if name in _THEMES else "dark"
    if app is not None:
        app.setPalette(_make_palette(tokens()))
        app.setStyleSheet(build_qss(tokens()))
    for cb in list(_listeners):
        try:
            cb(_current)
        except Exception:            # noqa: BLE001  主题刷新不应拖垮界面
            pass
    return _current


def init_app(argv, theme_name=None):
    """创建 QApplication 并装配主题（读上次的选择）。"""
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("FlyUI Studio")
    app.setOrganizationName("FlyUI")
    app.setStyle("Fusion")
    if theme_name is None:
        theme_name = QSettings("FlyUI", "FlyUI Studio").value("ui/theme", "dark")
    apply_theme(app, str(theme_name))
    app.setWindowIcon(app_icon())
    return app


def save_theme_choice(name):
    QSettings("FlyUI", "FlyUI Studio").setValue("ui/theme", name)


# ---------------------------------------------------------------- 图标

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
    p.setBrush(QColor(DARK["ACCENT"]))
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


# ---------------------------------------------------------------- 通用控件

class Badge(QLabel):
    """小标签：用于显示"估算""过期""未验证"。"""

    KINDS = ("ok", "warn", "err", "info", "dim")

    def __init__(self, text="", kind="dim", parent=None):
        super().__init__(text, parent)
        self._kind = kind
        self.set_kind(kind)
        self.setAlignment(Qt.AlignCenter)

    def set_kind(self, kind, text=None):
        self._kind = kind
        t = tokens()
        fg, bg = {
            "ok": (t["OK"], t["OK_BG"]),
            "warn": (t["WARN"], t["WARN_BG"]),
            "err": (t["ERR"], t["ERR_BG"]),
            "info": (t["ACCENT"], t["INFO_BG"]),
            "dim": (t["TEXT_DIM"], t["DIM_BG"]),
        }.get(kind, (t["TEXT_DIM"], t["DIM_BG"]))
        self.setStyleSheet(
            f"color:{fg};background:{bg};border:1px solid {fg}55;border-radius:8px;"
            f"padding:1px 7px;font-size:{FONT_SIZES['MICRO']}px;")
        if text is not None:
            self.setText(text)

    def apply_theme(self):
        self.set_kind(self._kind, self.text())


class SectionTitle(QWidget):
    """小节标题 + 可选右侧控件。

    原来是「加粗 + 大一点点」，在深色底上跟正文几乎分不出来。
    现在字号走语义层级（HEAD），并带一条左侧竖条——
    竖条是唯一不依赖颜色深浅的分组标识，浅色主题下也能分辨。
    """

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setObjectName("SectionTitle")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lab = QLabel(text)
        lab.setFont(_font(FONT_SIZES["HEAD"], bold=True))
        self.lab = lab
        lay.addWidget(lab)
        lay.addStretch(1)
        self.lay = lay
        self.apply_theme()
        # 内联样式切主题时不会自动重刷，自己登记一次
        on_theme_changed(lambda _name: self.apply_theme())

    def setText(self, text):     # noqa: N802  与 QLabel 同名接口
        self.lab.setText(text)

    def apply_theme(self):
        c = tokens()
        self.setStyleSheet(
            f"QWidget#SectionTitle {{ border-left: 3px solid {c['ACCENT']};"
            f"background: transparent; }}"
            f"QLabel {{ color: {c['TEXT']}; font-size: {FONT_SIZES['HEAD']}px;"
            f"font-weight: 600; padding-left: 7px; }}")


def _font(size, bold=False):
    """按 px 造一个字体。

    QSS 里的 font-size 用 px，而 QFont 用 pointSize，两套单位混用会差几个像素。
    凡是走 QFont 的地方（QLabel.setFont）都统一用这里换算，避免字号对不上。
    """
    f = QFont()
    dpi = 96.0
    try:
        from PySide6.QtGui import QGuiApplication
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            dpi = screen.logicalDotsPerInch() or dpi
    except Exception:            # noqa: BLE001  无窗口环境（如单测）时退回 96
        pass
    # px → pt。2026-11-20 修：原来写成 size * dpi / 72（反了），13 px 被算成
    # 17.3 pt ≈ 23 px —— 同一个 HEAD 令牌，QSS 里渲染 14 px、SectionTitle 里
    # 渲染 25 px，"标题和正文没主次"有一半是这个来的。现在两边严格一致。
    f.setPointSizeF(size * 72.0 / dpi)
    f.setBold(bold)
    return f


class HLine(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.HLine)
        self.setFixedHeight(1)
        self.apply_theme()

    def apply_theme(self):
        self.setStyleSheet(f"color:{tokens()['LINE']};")
