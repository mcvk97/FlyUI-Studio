"""数据面板：几何摘要、逐部件数据、证据与假设、任务台账。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QLabel,
                               QPlainTextEdit, QSizePolicy, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout,
                               QWidget, QFrame)

from host.theme import ERR, LINE, OK, TEXT_DIM, WARN


def _item(text, align=None, color=None, bold=False):
    it = QTableWidgetItem(str(text))
    if align is not None:
        it.setTextAlignment(align)
    if color:
        it.setForeground(QColor(color))
    if bold:
        f = QFont()
        f.setBold(True)
        it.setFont(f)
    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
    return it


class DataPanel(QTabWidget):
    issueActivated = Signal(str)          # 点一条提示 → 定位到部件

    def __init__(self, parent=None):
        super().__init__(parent)
        self._issue_ids = []
        self._build_metrics()
        self._build_parts()
        self._build_mass()
        self._build_issues()
        self._build_log()

    # ---------- 摘要 ----------

    def _build_metrics(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        self.lbl_state = QLabel("尚无几何数据")
        self.lbl_state.setStyleSheet(f"color:{TEXT_DIM};font-size:12px;")
        self.lbl_state.setWordWrap(True)
        lay.addWidget(self.lbl_state)

        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["项", "数值", "单位"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionMode(QAbstractItemView.NoSelection)
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl, 1)

        note = QLabel(
            "⚠ 以上为解析几何预览值，非 OpenVSP 工程结果。\n"
            "湿面积 / 体积须接入 CompGeom 后才有权威值（口径见 DR-04）。")
        note.setWordWrap(True)
        note.setMinimumHeight(56)          # 保证两行字放得下，不被表格挤压
        note.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        note.setStyleSheet(f"color:{WARN};font-size:11px;background:#2b2410;"
                           f"border:1px solid {WARN}44;border-radius:5px;padding:6px;")
        lay.addWidget(note)
        self.addTab(w, "几何摘要")

    def show_result(self, result):
        if not result:
            self.lbl_state.setText("尚无几何数据")
            self.tbl.setRowCount(0)
            return
        st = result.get("stats", {})
        env = st.get("envelope", {})
        rows = [
            ("三角面总数", f"{st.get('triangles', 0):,}", "面", None),
            ("湿面积（近似）", f"{st.get('wet_area_m2', 0):.3f}", "m²", WARN),
            ("外形长度", f"{env.get('length', 0):.3f}", "m", None),
            ("外形翼展", f"{env.get('span', 0):.3f}", "m", None),
            ("外形高度", f"{env.get('height', 0):.3f}", "m", None),
            ("输入版本 revision", result.get("input_revision", "—"), "", None),
            ("验证状态", {"unverified": "未验证", "stale": "已过期"}.get(
                result.get("verification"), result.get("verification", "")), "", WARN),
            ("构建耗时", f"{result.get('elapsed_ms', 0):.1f}", "ms", None),
            ("几何后端", result.get("backend", "—"), "", TEXT_DIM),
        ]
        self.tbl.setRowCount(len(rows))
        for i, (k, v, u, color) in enumerate(rows):
            self.tbl.setItem(i, 0, _item(k))
            self.tbl.setItem(i, 1, _item(v, Qt.AlignRight | Qt.AlignVCenter, color, True))
            self.tbl.setItem(i, 2, _item(u, Qt.AlignLeft | Qt.AlignVCenter, TEXT_DIM))
        self.lbl_state.setText(
            f"revision {result.get('revision')} 的几何预览 · "
            f"{len(result.get('components', []))} 个部件")

    # ---------- 逐部件 ----------

    def _build_parts(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        self.tbl_parts = QTableWidget(0, 4)
        self.tbl_parts.setHorizontalHeaderLabels(["部件", "三角面", "X 范围(m)", "Y 范围(m)"])
        self.tbl_parts.verticalHeader().setVisible(False)
        self.tbl_parts.setAlternatingRowColors(True)
        self.tbl_parts.setSelectionMode(QAbstractItemView.NoSelection)
        self.tbl_parts.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            self.tbl_parts.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_parts, 1)
        self.addTab(w, "逐部件")

    def show_parts(self, components):
        components = components or []
        self.tbl_parts.setRowCount(len(components))
        for i, c in enumerate(components):
            b = c.get("bbox") or [0, 0, 0, 0, 0, 0]
            self.tbl_parts.setItem(i, 0, _item(c.get("name", "")))
            self.tbl_parts.setItem(i, 1, _item(f"{c.get('triangles', 0):,}",
                                               Qt.AlignRight | Qt.AlignVCenter))
            self.tbl_parts.setItem(i, 2, _item(f"{b[0]:.2f} ~ {b[1]:.2f}",
                                               Qt.AlignRight | Qt.AlignVCenter, TEXT_DIM))
            self.tbl_parts.setItem(i, 3, _item(f"{b[2]:.2f} ~ {b[3]:.2f}",
                                               Qt.AlignRight | Qt.AlignVCenter, TEXT_DIM))

    # ---------- 质量属性 ----------

    def _build_mass(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        self.lbl_mass = QLabel("尚无质量属性")
        self.lbl_mass.setStyleSheet(f"color:{TEXT_DIM};font-size:12px;")
        self.lbl_mass.setWordWrap(True)
        lay.addWidget(self.lbl_mass)

        self.tbl_mass = QTableWidget(0, 4)
        self.tbl_mass.setHorizontalHeaderLabels(["部件", "材料 · 密度", "质量(kg)", "占比"])
        self.tbl_mass.verticalHeader().setVisible(False)
        self.tbl_mass.setAlternatingRowColors(True)
        self.tbl_mass.setSelectionMode(QAbstractItemView.NoSelection)
        self.tbl_mass.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            self.tbl_mass.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_mass, 1)

        self.note_mass = QLabel(
            "口径：均质假设、逐部件密度；不含内部结构、设备、燃油与载荷。\n"
            "标“基于默认密度”的部件，其质量与重心不能作为工程结论。")
        self.note_mass.setWordWrap(True)
        self.note_mass.setMinimumHeight(48)
        self.note_mass.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.note_mass.setStyleSheet(f"color:{TEXT_DIM};font-size:11px;"
                                     f"border:1px solid {LINE};border-radius:5px;padding:6px;")
        lay.addWidget(self.note_mass)
        self.addTab(w, "质量属性")

    def show_mass(self, mass):
        mass = mass or {}
        comps = mass.get("components") or []
        if not comps:
            self.lbl_mass.setText("尚无质量属性")
            self.tbl_mass.setRowCount(0)
            return
        cg = mass.get("cg") or [0, 0, 0]
        inr = mass.get("inertia") or {}
        tags = []
        if mass.get("based_on_default_density"):
            tags.append("部分部件基于默认密度")
        if mass.get("unreliable_volume"):
            tags.append("体积不可靠：" + "、".join(mass["unreliable_volume"]))
        self.lbl_mass.setText(
            f"总质量 {mass.get('total_mass_kg', 0):,.1f} kg　"
            f"重心 X {cg[0]:.2f} / Y {cg[1]:.2f} / Z {cg[2]:.2f} m\n"
            f"Ixx {inr.get('Ixx', 0):,.0f} · Iyy {inr.get('Iyy', 0):,.0f} · "
            f"Izz {inr.get('Izz', 0):,.0f} kg·m²"
            + (f"　⚠ {'；'.join(tags)}" if tags else ""))
        self.tbl_mass.setRowCount(len(comps))
        for i, c in enumerate(comps):
            unit = c.get("density_unit", "kg/m³")
            src = {"manual": "手工", "material": "材料库", "default": "默认"}.get(
                c.get("density_source"), "")
            it = _item(f"{c.get('material', '')} {c.get('density', 0):.0f}（{src}）",
                       None, WARN if c.get("density_source") == "default" else TEXT_DIM)
            it.setToolTip(f"{c.get('material', '')} · {c.get('density', 0):.0f} {unit}"
                          f"（{src}）")
            self.tbl_mass.setItem(i, 0, _item(c.get("name", "")))
            self.tbl_mass.setItem(i, 1, it)
            self.tbl_mass.setItem(i, 2, _item(f"{c.get('mass_kg', 0):,.1f}",
                                              Qt.AlignRight | Qt.AlignVCenter))
            self.tbl_mass.setItem(i, 3, _item(f"{c.get('share', 0):.1f}%",
                                              Qt.AlignRight | Qt.AlignVCenter, TEXT_DIM))

    # ---------- 提示（越界 / 穿模粗判） ----------

    def _build_issues(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        self.lbl_issues = QLabel("重建后自动检查")
        self.lbl_issues.setStyleSheet(f"color:{TEXT_DIM};font-size:12px;")
        self.lbl_issues.setWordWrap(True)
        lay.addWidget(self.lbl_issues)

        self.tbl_issues = QTableWidget(0, 2)
        self.tbl_issues.setHorizontalHeaderLabels(["级别", "说明与处理建议"])
        self.tbl_issues.verticalHeader().setVisible(False)
        self.tbl_issues.setAlternatingRowColors(True)
        self.tbl_issues.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_issues.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_issues.setWordWrap(True)
        head = self.tbl_issues.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        head.setSectionResizeMode(1, QHeaderView.Stretch)
        # 右栏只有 330 px：拆成"说明 + 建议"两列时每列都读不全，
        # 所以建议并进同一格的第二行（→ 前缀），整行宽度都给文字。
        self.tbl_issues.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tbl_issues.cellClicked.connect(self._on_issue_click)
        lay.addWidget(self.tbl_issues, 1)

        self.note_issues = QLabel(
            "穿模为包围盒粗判（M3 换表面采样）：大后掠、大上反的翼面在包围盒角落"
            "可能误报。已声明“结构连接”的部件对不参与告警。")
        self.note_issues.setWordWrap(True)
        self.note_issues.setMinimumHeight(46)
        self.note_issues.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.note_issues.setStyleSheet(f"color:{TEXT_DIM};font-size:11px;"
                                       f"border:1px solid {LINE};border-radius:5px;padding:6px;")
        lay.addWidget(self.note_issues)
        self.addTab(w, "提示")

    def show_issues(self, interference):
        interference = interference or {}
        issues = interference.get("issues") or []
        self._issue_ids = [(it.get("ids") or [None])[0] for it in issues]
        errs = interference.get("error_count", 0)
        warns = interference.get("warn_count", 0)
        if not issues:
            self.lbl_issues.setText("未发现越界或穿模（包围盒粗判）")
        else:
            self.lbl_issues.setText(f"{errs} 项错误 · {warns} 项提示（包围盒粗判）")
        self.tbl_issues.setRowCount(len(issues))
        for i, it in enumerate(issues):
            is_err = it.get("severity") == "error"
            self.tbl_issues.setItem(i, 0, _item("错误" if is_err else "提示", None,
                                                ERR if is_err else WARN, True))
            body = it.get("text", "")
            if it.get("fix"):
                body += f"\n→ {it['fix']}"
            cell = _item(body)
            cell.setToolTip(f"{it.get('text', '')}\n{it.get('fix', '')}")
            self.tbl_issues.setItem(i, 1, cell)
        self.tbl_issues.resizeRowsToContents()

    def _on_issue_click(self, row, _col):
        if 0 <= row < len(self._issue_ids) and self._issue_ids[row]:
            self.issueActivated.emit(self._issue_ids[row])

    # ---------- 台账 ----------

    def _build_log(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        f = QFont("Consolas")
        f.setStyleHint(QFont.Monospace)
        f.setPointSize(9)
        self.log.setFont(f)
        lay.addWidget(self.log, 1)
        self.addTab(w, "台账")

    def append_log(self, level, text):
        color = {"error": ERR, "warn": WARN, "info": OK}.get(level, TEXT_DIM)
        self.log.appendHtml(
            f'<span style="color:{color}">[{level}]</span> '
            f'<span style="color:#dbe2ea">{_esc(text)}</span>')

    def clear_log(self):
        self.log.clear()


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
