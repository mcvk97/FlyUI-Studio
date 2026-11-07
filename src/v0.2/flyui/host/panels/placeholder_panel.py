"""功能区占位页（宿主层）。

右侧功能区一次只显示一个功能。本轮只有「参数」和「报告」有真实内容，
其余（模型 / 渲染 / 导出 / AI）先占住位置——

**占位页不是空白页**：一块纯白/纯黑的区域会让人以为界面没加载出来。
这里明确写出"该功能区已预留"+"计划包含什么"，用户点进来能立刻分清
"还没做"和"坏了"。

宽度、内外边距与 ParamPanel 一致，切换功能时右侧栏不会跳宽跳窄。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QLabel, QSizePolicy, QVBoxLayout,
                               QWidget)

from host import theme


class PlaceholderPanel(QWidget):
    """带标题、说明与计划清单的占位页。

    title    —— 功能区名（与左侧功能栏标签一致）
    summary  —— 一句话说明这个功能将来负责什么
    planned  —— 计划包含的条目，逐行列出（空列表则不显示该段）
    """

    def __init__(self, title, summary="", planned=(), parent=None):
        super().__init__(parent)
        self._title = title
        self.setObjectName("FuncPage")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)

        self.lbl_title = QLabel(title)
        lay.addWidget(self.lbl_title)

        self.lbl_summary = QLabel(summary)
        self.lbl_summary.setWordWrap(True)
        lay.addWidget(self.lbl_summary)

        self.line = QFrame()
        self.line.setFrameShape(QFrame.HLine)
        lay.addWidget(self.line)

        self.card = QFrame()
        self.card.setObjectName("PlaceholderCard")
        self.card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        cl = QVBoxLayout(self.card)
        cl.setContentsMargins(16, 20, 16, 20)
        cl.setSpacing(8)

        self.lbl_state = QLabel("该功能区已预留")
        self.lbl_state.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.lbl_state)

        self.lbl_hint = QLabel("本轮只搭建界面框架，内容按后续排期补。\n"
                               "其余功能区不受影响，可随时来回切换。")
        self.lbl_hint.setAlignment(Qt.AlignCenter)
        self.lbl_hint.setWordWrap(True)
        cl.addWidget(self.lbl_hint)

        if planned:
            self.lbl_planned = QLabel("计划包含\n" + "\n".join("· " + p for p in planned))
            self.lbl_planned.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            self.lbl_planned.setWordWrap(True)
            self.lbl_planned.setContentsMargins(0, 8, 0, 0)
            cl.addWidget(self.lbl_planned)
        else:
            self.lbl_planned = None

        cl.addStretch(1)
        lay.addWidget(self.card, 1)
        self.apply_theme()

    def apply_theme(self):
        self.lbl_title.setStyleSheet(
            f"font-weight:600;font-size:{theme.FONT_SIZES['TITLE']}px;"
            f"color:{theme.TEXT};")
        self.lbl_summary.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.line.setStyleSheet(f"color:{theme.LINE};")
        self.card.setStyleSheet(
            f"QFrame#PlaceholderCard{{background:{theme.BG2};"
            f"border:1px dashed {theme.LINE};border-radius:8px;}}")
        self.lbl_state.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['HEAD']}px;"
            f"font-weight:600;background:transparent;")
        self.lbl_hint.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['DESC']}px;"
            f"background:transparent;")
        if self.lbl_planned is not None:
            self.lbl_planned.setStyleSheet(
                f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['DESC']}px;"
                f"background:transparent;")
