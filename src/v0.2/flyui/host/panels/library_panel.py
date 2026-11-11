"""模型库（宿主层，「模型」功能区）。

职责边界：
- 这里只**展示**素材、发出动作请求；
- 扫描与解析在 `infra/library/local.py`，建算例在 `app/commands/library_cmds.py`。
  面板不碰磁盘、不猜参数。

为什么解析要"选中才做"：反解一份 vsp3 要起内核（~0.5 s），100 份素材就是 1 分钟。
列表只读文件大小与时间，点中哪一行再解析哪一行，结果由 infra 层按
(大小, 修改时间) 缓存，第二次打开即秒开。

缩略图本轮不做（用户 2026-11-11 决定）：先出文字卡片，3D 缩略图按 sha256
缓存、只渲染选中那一份，留到 P1。
"""

from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from host import theme
from host.widgets import NoWheelComboBox

# 右栏只有 ~260 px：列一多，"名称"就被挤成几像素宽。
# 只留名称/部件/状态，尺寸与时间放详情卡——那里有的是地方。
COLUMNS = ("名称", "部件", "状态")


class LibraryPanel(QWidget):
    """外部 vsp3 素材库。"""

    askAddDir = Signal()
    askRemoveDir = Signal(str)
    askRefresh = Signal(str)              # 搜索词
    askInspect = Signal(str, str)         # id, path
    askNewCase = Signal(str, str, str)    # id, path, name
    askReveal = Signal(str)               # path

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self._details = {}                # id -> 解析结果（本次会话缓存）

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(7)

        # ---- 素材目录行
        row = QHBoxLayout()
        row.setSpacing(6)
        self.lbl_dir = QLabel("素材目录")
        self.cmb_dir = NoWheelComboBox()
        self.cmb_dir.setMinimumWidth(150)
        self.btn_add = QPushButton("添加目录…")
        self.btn_del = QPushButton("移出")
        self.btn_reload = QPushButton("刷新")
        for b in (self.btn_add, self.btn_del, self.btn_reload):
            b.setFixedHeight(24)
            b.setStyleSheet("padding:2px 8px;")
        row.addWidget(self.lbl_dir)
        row.addWidget(self.cmb_dir, 1)
        row.addWidget(self.btn_add)
        row.addWidget(self.btn_del)
        row.addWidget(self.btn_reload)
        lay.addLayout(row)

        # ---- 搜索 + 计数
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.edit_search = QLineEdit()
        self.edit_search.setPlaceholderText("按名称或路径筛选…")
        self.edit_search.setClearButtonEnabled(True)
        self.edit_search.setFixedHeight(24)
        self.lbl_count = QLabel("—")
        row2.addWidget(self.edit_search, 1)
        row2.addWidget(self.lbl_count)
        lay.addLayout(row2)

        # ---- 表格
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, len(COLUMNS)):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        lay.addWidget(self.table, 1)

        # ---- 详情卡
        self.lbl_detail = QLabel("选中一份素材查看部件构成与主要尺寸。")
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setMinimumHeight(96)
        self.lbl_detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lay.addWidget(self.lbl_detail)

        # ---- 动作
        row3 = QHBoxLayout()
        row3.setSpacing(6)
        self.btn_reveal = QPushButton("在文件夹中显示")
        self.btn_new = QPushButton("用此模型新建算例")
        self.btn_new.setDefault(True)
        for b in (self.btn_reveal, self.btn_new):
            b.setFixedHeight(26)
            b.setStyleSheet("padding:3px 10px;")
        row3.addStretch(1)
        row3.addWidget(self.btn_reveal)
        row3.addWidget(self.btn_new)
        lay.addLayout(row3)

        # ---- 接线
        self.btn_add.clicked.connect(self.askAddDir.emit)
        self.btn_del.clicked.connect(self._on_remove_dir)
        self.btn_reload.clicked.connect(lambda: self.askRefresh.emit(
            self.edit_search.text().strip()))
        self.edit_search.returnPressed.connect(
            lambda: self.askRefresh.emit(self.edit_search.text().strip()))
        self.table.itemSelectionChanged.connect(self._on_select)
        self.table.itemDoubleClicked.connect(lambda _it: self._emit_new())
        self.btn_new.clicked.connect(self._emit_new)
        self.btn_reveal.clicked.connect(self._on_reveal)

        self._sync_buttons()
        self.apply_theme()

    # ---------------------------------------------------------------- 数据

    def show_items(self, items, dirs=None, errors=None, keep_selection=True):
        prev = self.current()
        prev_id = prev["id"] if prev else None
        self._items = list(items or [])
        if dirs is not None:
            cur = self.cmb_dir.currentText()
            self.cmb_dir.blockSignals(True)
            self.cmb_dir.clear()
            for d in dirs:
                self.cmb_dir.addItem(d)
            if cur:
                i = self.cmb_dir.findText(cur)
                if i >= 0:
                    self.cmb_dir.setCurrentIndex(i)
            elif self.cmb_dir.count():
                self.cmb_dir.setCurrentIndex(0)
            self.cmb_dir.blockSignals(False)

        self.table.blockSignals(True)
        self.table.setRowCount(len(self._items))
        for r, it in enumerate(self._items):
            self._fill_row(r, it)
        self.table.blockSignals(False)

        n = len(self._items)
        bad = [e for e in (errors or []) if e.get("reason")]
        self.lbl_count.setText("%d 份素材" % n if n else "没有素材")
        if bad:
            self.lbl_count.setText("%d 份素材 · %d 个目录读不了" % (n, len(bad)))
        if prev_id and keep_selection:
            for r, it in enumerate(self._items):
                if it["id"] == prev_id:
                    self.table.selectRow(r)
                    break
        self._sync_buttons()

    def _fill_row(self, r, it):
        name = QTableWidgetItem(it.get("name") or "")
        name.setData(Qt.UserRole, it)
        name.setToolTip(it.get("path") or "")
        self.table.setItem(r, 0, name)
        det = self._details.get(it["id"]) or {}
        geoms = it.get("geoms") or det.get("geoms")
        self.table.setItem(r, 1, QTableWidgetItem(str(geoms) if geoms else "—"))
        if it.get("indexed") or det:
            state, color = "已解析", theme.TEXT_DIM
        elif it.get("stale"):
            state, color = "缓存过期", theme.WARN
        else:
            state, color = "待解析", theme.TEXT_MUTE
        cell = QTableWidgetItem(state)
        cell.setForeground(QColor(color))
        self.table.setItem(r, 2, cell)

    @staticmethod
    def _num(v):
        return "%.2f" % v if isinstance(v, (int, float)) and v else "—"

    @staticmethod
    def _time(mt):
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(mt)))
        except (TypeError, ValueError, OSError):
            return "—"

    def show_detail(self, info):
        """解析结果：成功给卡片，失败给原因。"""
        if not info:
            self.lbl_detail.setText("选中一份素材查看部件构成与主要尺寸。")
            self.lbl_detail.setStyleSheet(
                f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['BODY']}px;")
            return
        self._details[info.get("id") or ""] = info
        if info.get("error"):
            self.lbl_detail.setText("⚠ " + str(info["error"]))
            self.lbl_detail.setStyleSheet(
                f"color:{theme.ERR};font-size:{theme.FONT_SIZES['BODY']}px;")
        else:
            roles = info.get("roles") or {}
            parts = " · ".join("%s %d" % (k, v) for k, v in roles.items()) or "—"
            lines = [
                "<b>%s</b>" % self._esc(os.path.basename(info.get("path") or "")),
                "部件：%s　共 %s 件" % (parts, info.get("geoms") or "—"),
                "机长 %s m　翼展 %s m" % (self._num(info.get("length_m")),
                                         self._num(info.get("span_m"))),
                "<span style='color:%s;font-size:%dpx'>%s<br>%s</span>" % (
                    theme.TEXT_MUTE, theme.FONT_SIZES["MICRO"],
                    self._esc(self._time(info.get("mtime"))),
                    self._esc(info.get("path") or "")),
            ]
            self.lbl_detail.setText("<br>".join(lines))
            self.lbl_detail.setStyleSheet(
                f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;"
                f"background:{theme.BG2};border:1px solid {theme.LINE};"
                "border-radius:4px;padding:6px;")
        # 解析回来要顺手把表格补齐：只更新尺寸列、状态还停在"待解析"的话，
        # 用户会以为这次点击没生效
        for r, it in enumerate(self._items):
            if it["id"] == (info.get("id") or ""):
                it["geoms"] = info.get("geoms") or it.get("geoms")
                it["indexed"] = not info.get("error")
                self._fill_row(r, it)
                break

    @staticmethod
    def _esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))

    # ---------------------------------------------------------------- 选中

    def current(self):
        rows = self.table.selectionModel().selectedRows() \
            if self.table.selectionModel() else []
        if not rows:
            return None
        it = self.table.item(rows[0].row(), 0)
        return it.data(Qt.UserRole) if it else None

    def _on_select(self):
        self._sync_buttons()
        it = self.current()
        if not it:
            return
        need = not it.get("indexed") or it.get("stale")
        cached = self._details.get(it["id"])
        if cached:
            self.show_detail(cached)
        elif need:
            self.lbl_detail.setText("正在解析…")
            self.lbl_detail.setStyleSheet(
                f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['BODY']}px;")
            self.askInspect.emit(it["id"], it["path"])

    def _emit_new(self):
        it = self.current()
        if it:
            self.askNewCase.emit(it["id"], it["path"], it.get("name") or "")

    def _on_reveal(self):
        it = self.current()
        if it:
            self.askReveal.emit(it["path"])

    def _on_remove_dir(self):
        d = self.cmb_dir.currentText()
        if d:
            self.askRemoveDir.emit(d)

    def _sync_buttons(self):
        ok = self.current() is not None
        self.btn_new.setEnabled(ok)
        self.btn_reveal.setEnabled(ok)
        self.btn_del.setEnabled(self.cmb_dir.count() > 0)

    # ---------------------------------------------------------------- 主题

    def apply_theme(self):
        self.lbl_dir.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['BODY']}px;")
        self.lbl_count.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")
        if not self.lbl_detail.text().startswith("⚠"):
            self.lbl_detail.setStyleSheet(
                f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['BODY']}px;")
        self.table.setStyleSheet(
            f"QTableWidget{{background:{theme.BG1};border:1px solid {theme.LINE};"
            f"alternate-background-color:{theme.BG_ALT};}}"
            f"QTableWidget::item{{padding:2px 4px;}}"
            f"QTableWidget::item:selected{{background:{theme.BG_HOVER};"
            f"color:{theme.TEXT};}}"
            f"QHeaderView::section{{background:{theme.BG2};color:{theme.TEXT_DIM};"
            f"border:0;border-bottom:1px solid {theme.LINE};padding:3px 4px;"
            f"font-size:{theme.FONT_SIZES['MICRO']}px;}}")
