"""最左侧功能栏（宿主层）。

界面分区是固定的四栏：

    功能栏 | 部件树 | 整机预览 / 部件预览 | 功能区

这条栏只做一件事：决定最右侧"This is what you are configuring"的那一栏
显示哪个功能的详细设置。**同一时刻只有一个功能是激活的**——
原来的图标轨是"动作轨"（点了就执行：适配视图、撤销、截图），
动作可以叠加、没有"当前状态"；功能是互斥的，必须能看出现在在哪一页。

排序（用户 2026-11-06 指定，不要随意调整）：
    模型 → 参数 → 渲染 → 导出 → 报告 → AI

为什么不用 QTabBar / QListWidget：
- 竖直排布 + 图标在上、中文在下，QTabBar 只能横排或转 90°（文字会跟着转）；
- QListWidget 的一行放不下"图标 + 两段文字"，且选中态样式不好和全局 QSS 对齐。
自己拼 QToolButton + QLabel，宽度和字号完全可控。

"参数"是默认激活项：选部件 → 调参数是主循环，启动就该落在这一页。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QLabel, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from host import icons, theme

# 功能栏尺寸（2026-11-21 用户要求「最左边那列大一点」）：
# 原来 66 px 宽 / 22 px 图标 / 12 px 标签，比右侧 14 px 正文明显偏小。
RAIL_W = 78
ICON_SZ = 26

# (键, 图标, 标签, 提示)。键同时也是功能区堆栈的页名，两处必须一致。
FUNCTIONS = (
    ("model", "model", "模型", "部件清单与增删改"),
    ("params", "params", "参数", "当前部件的几何参数与截面编辑"),
    ("render", "render", "渲染", "视图、配色与出图设置"),
    ("export", "export", "导出", "导出几何、数据与模板"),
    ("report", "report", "报告", "几何摘要、质量属性与校验提示"),
    ("ai", "ai", "AI", "自然语言指令（预留）"),
)


class FuncButton(QWidget):
    """一格功能：上面图标，下面中文标签。

    不用 QToolButton 的 ToolButtonTextUnderIcon：那个样式把文字压成两行、
    字号也不受控，中文标签在这种窄栏里会被截成"参..."。
    """

    def __init__(self, icon_name, label, tip="", parent=None):
        super().__init__(parent)
        self._icon_name = icon_name
        self.setFixedWidth(RAIL_W - 10)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 3, 0, 3)
        lay.setSpacing(1)

        self.btn = QToolButton()
        self.btn.setCheckable(True)
        self.btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setFixedSize(RAIL_W - 10, 32)
        self.btn.setIconSize(QSize(ICON_SZ, ICON_SZ))
        self.btn.setToolTip(tip)
        lay.addWidget(self.btn)

        self.text_lbl = QLabel(label)
        self.text_lbl.setAlignment(Qt.AlignCenter)
        # 标签高度留足：13 px 的字 + 上下各 2 px 呼吸（2026-11-21）
        self.text_lbl.setFixedHeight(20)
        self.text_lbl.setToolTip(tip)
        lay.addWidget(self.text_lbl)

        self._icon_color = theme.TEXT_DIM
        self._apply_icon()

    def _apply_icon(self):
        self.btn.setIcon(icons.icon(self._icon_name, self._icon_color, ICON_SZ))

    def set_icon_color(self, color):
        self._icon_color = color
        self._apply_icon()

    def set_label_color(self, color):
        self.text_lbl.setStyleSheet(
            f"color:{color};font-size:{theme.FONT_SIZES['DESC']}px;background:transparent;")


class FunctionRail(QWidget):
    """互斥功能栏。信号 `changed(key)` 由主窗口接到功能区堆栈。"""

    changed = Signal(str)

    def __init__(self, current="params", parent=None):
        super().__init__(parent)
        self.setObjectName("FuncRail")
        self.setFixedWidth(RAIL_W)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(5, 8, 5, 8)
        lay.setSpacing(4)

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = {}            # 键 -> FuncButton（验收脚本按这个取）

        for key, icon_name, label, tip in FUNCTIONS:
            b = FuncButton(icon_name, label, tip)
            b.btn.clicked.connect(lambda _c=False, k=key: self._on_click(k))
            lay.addWidget(b)
            self.group.addButton(b.btn)
            self.buttons[key] = b

        lay.addStretch(1)
        self._current = None
        self.apply_theme()
        self.set_current(current, emit=False)

    # ---------- 状态 ----------

    def current(self):
        return self._current

    def set_current(self, key, emit=True):
        """设置激活功能。`emit=False` 用于初始化/外部同步，避免回环。"""
        b = self.buttons.get(key)
        if b is None:
            return
        changed = key != self._current
        self._current = key
        # 互斥组里逐个 setChecked：直接 b.btn.setChecked(True) 在 exclusive
        # 组里会正确互斥，但显式清一遍更稳（组内按钮重建时状态会残留）。
        for k, btn in self.buttons.items():
            btn.btn.setChecked(k == key)
        self.apply_theme()
        if emit and changed:
            self.changed.emit(key)

    def _on_click(self, key):
        self.set_current(key, emit=True)

    # ---------- 主题 ----------

    def apply_theme(self):
        c = theme.tokens()
        for key, b in self.buttons.items():
            on = key == self._current
            b.set_icon_color(c["ACCENT_TEXT"] if on else c["TEXT_DIM"])
            b.set_label_color(c["ACCENT_TEXT"] if on else c["TEXT_DIM"])
