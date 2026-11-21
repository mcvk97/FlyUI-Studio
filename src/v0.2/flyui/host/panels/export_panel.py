"""导出页（宿主层，导出功能区）。

只做三件事：显示"能不能导、导了什么"、发出动作请求、按状态禁用按钮。
真正的导出在内核/命令层——界面不碰文件。

状态分三档（FR-EXP-07）：
- 未保存算例 → 全部禁用（不知道往哪写）
- 参数改过但没重建 → 可用，但提示"导出时按当前参数重建"
- 已就绪 → 可用

刻意**不因为"校验过期"禁用几何导出**：STL/三视图/参数表都不依赖校验结论，
拦下来只会让用户先去点一次校验。校验的状态仍然显示在这里，供出报告前判断。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from host import theme
from host.widgets import NoWheelComboBox


class _Block(QWidget):
    """一块：标题 + 按钮 + 说明。"""

    def __init__(self, title, hint="", parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        self.lbl_title = QLabel(title)
        self.lbl_hint = QLabel(hint)
        self.lbl_hint.setWordWrap(True)
        self.row = QHBoxLayout()
        self.row.setSpacing(6)
        lay.addWidget(self.lbl_title)
        lay.addLayout(self.row)
        lay.addWidget(self.lbl_hint)


class ExportPanel(QWidget):
    """导出功能区。"""

    exportVsp3 = Signal()
    exportStl = Signal(bool)          # binary
    exportViews = Signal()
    exportParams = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 12, 10, 8)
        lay.setSpacing(12)

        # ---- 状态条
        # wordWrap 的 QLabel 在布局里算高度时会低估自己，两行文字会顶到下一块标题上；
        # 给个最小高度把它钉住，比事后调 spacing 可靠。
        self.lbl_state = QLabel("—")
        self.lbl_state.setWordWrap(True)
        self.lbl_state.setMinimumHeight(58)
        self.lbl_state.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lay.addWidget(self.lbl_state)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFixedHeight(1)
        self._line = line
        lay.addWidget(line)

        # ---- OpenVSP 工程
        self.blk_vsp3 = _Block("OpenVSP 工程（.vsp3）",
                               "算例的核心文件，保存时自动写回；这里可再导一份副本。")
        self.btn_vsp3 = QPushButton("导出 .vsp3")
        self.btn_vsp3.setFixedHeight(28)
        self.blk_vsp3.row.addWidget(self.btn_vsp3)
        self.blk_vsp3.row.addStretch(1)
        lay.addWidget(self.blk_vsp3)

        # ---- 整机 STL
        self.blk_stl = _Block("整机网格（STL）",
                              "按当前参数重建后导出，单位 m、坐标系与算例一致。")
        self.cmb_stl = NoWheelComboBox()
        self.cmb_stl.addItem("二进制（体积小）", True)
        self.cmb_stl.addItem("ASCII（文本可读）", False)
        self.cmb_stl.setFixedHeight(28)
        self.btn_stl = QPushButton("导出 STL")
        self.btn_stl.setFixedHeight(28)
        self.blk_stl.row.addWidget(self.cmb_stl, 1)
        self.blk_stl.row.addWidget(self.btn_stl)
        lay.addWidget(self.blk_stl)

        # ---- 三视图
        self.blk_views = _Block("三视图（PNG / PDF）",
                                "前视 / 俯视 / 侧视 / 等轴测，A4 无标注，300 dpi。"
                                "PDF 为位图版（运行环境无矢量导出器）。")
        self.btn_views = QPushButton("导出三视图")
        self.btn_views.setFixedHeight(28)
        self.blk_views.row.addWidget(self.btn_views)
        self.blk_views.row.addStretch(1)
        lay.addWidget(self.blk_views)

        # ---- 参数表
        self.blk_csv = _Block("参数表（CSV）",
                              "含逐截面 / 逐段参数与质量口径，UTF-8 BOM，可直接进 Excel。")
        self.btn_csv = QPushButton("导出参数表")
        self.btn_csv.setFixedHeight(28)
        self.blk_csv.row.addWidget(self.btn_csv)
        self.blk_csv.row.addStretch(1)
        lay.addWidget(self.blk_csv)

        # ---- 分件（未实现）
        self.blk_parts = _Block("分件网格（STL/OBJ）",
                                "逐件导出，按部件名命名。尚未实现（P1）。")
        self.btn_parts = QPushButton("暂未实现")
        self.btn_parts.setFixedHeight(28)
        self.btn_parts.setEnabled(False)
        self.blk_parts.row.addWidget(self.btn_parts)
        self.blk_parts.row.addStretch(1)
        lay.addWidget(self.blk_parts)

        lay.addStretch(1)

        self.btn_vsp3.clicked.connect(self.exportVsp3.emit)
        self.btn_stl.clicked.connect(
            lambda: self.exportStl.emit(bool(self.cmb_stl.currentData())))
        self.btn_views.clicked.connect(self.exportViews.emit)
        self.btn_csv.clicked.connect(self.exportParams.emit)

        self._ready = {}
        self._results = {}
        self.apply_theme()

    # ---------------------------------------------------------------- 状态

    def set_state(self, ready):
        """ready = export.ready 的返回。"""
        self._ready = ready or {}
        can = bool(self._ready.get("can_export"))
        for b in (self.btn_vsp3, self.btn_stl, self.btn_views, self.btn_csv):
            b.setEnabled(can)
        msg = self._ready.get("message") or "—"
        geo = self._ready.get("geometry") or {}
        chk = self._ready.get("check") or {}
        color = theme.OK
        if not can:
            color = theme.TEXT_MUTE
        elif self._ready.get("needs_rebuild"):
            color = theme.WARN
        geo_txt = ("已写回核心 .vsp3" if geo.get("fresh") else
                   ("有改动，导出时重建" if geo.get("has_vsp3")
                    else "尚未生成核心 .vsp3"))
        self.lbl_state.setText(
            "<span style='color:%s;font-weight:600'>%s</span><br>"
            "<span style='color:%s;font-size:%dpx'>几何：%s　　校验：%s</span>" % (
                color, msg, theme.TEXT_DIM, theme.FONT_SIZES["MICRO"],
                geo_txt, chk.get("text") or "未校验"))
        self.lbl_state.setStyleSheet(
            f"font-size:{theme.FONT_SIZES['BODY']}px;padding-top:2px;")

    def set_result(self, kind, info):
        """记录一次导出结果，显示在该块下方（"上次：…"）。"""
        if not info:
            return
        self._results[kind] = info
        if kind == "vsp3":
            self.blk_vsp3.lbl_hint.setText(
                "上次：%s · %s KB · %d 个部件" % (
                    os.path.basename(info.get("path") or ""),
                    round((info.get("bytes") or 0) / 1024.0),
                    info.get("geom_count") or 0))
        elif kind == "stl":
            self.blk_stl.lbl_hint.setText(
                "上次：%s · %s 面 · %s KB（%s）" % (
                    os.path.basename(info.get("path") or ""),
                    info.get("triangles") or 0,
                    round((info.get("bytes") or 0) / 1024.0),
                    "二进制" if info.get("binary") else "ASCII"))
        elif kind == "views":
            self.blk_views.lbl_hint.setText(
                "上次：three_view.png / .pdf · 共 %d 个文件 · %s ms"
                % (len(info.get("files") or []), info.get("elapsed_ms") or 0))
        elif kind == "params":
            self.blk_csv.lbl_hint.setText(
                "上次：%s · %s 行" % (os.path.basename(info.get("path") or ""),
                                    info.get("rows") or 0))
        self.blk_vsp3.lbl_hint.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")

    # ---------------------------------------------------------------- 主题

    def apply_theme(self):
        self._line.setStyleSheet(f"background:{theme.LINE};border:0;")
        for blk in (self.blk_vsp3, self.blk_stl, self.blk_views,
                    self.blk_csv, self.blk_parts):
            blk.lbl_title.setStyleSheet(
                f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;"
                "font-weight:600;")
            blk.lbl_hint.setStyleSheet(
                f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")
        # 状态条是富文本，颜色是烤进去的：换主题必须按当前令牌重画一遍
        if self._ready:
            self.set_state(self._ready)
        else:
            self.lbl_state.setStyleSheet(
                f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['BODY']}px;")
