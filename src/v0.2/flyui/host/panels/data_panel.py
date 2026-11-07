"""数据面板：几何摘要、逐部件数据、证据与假设、任务台账。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QLabel,
                               QPlainTextEdit, QSizePolicy, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout,
                               QWidget, QFrame)

from host import theme
from host.panels.mass_panel import MassPanel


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


# 密度来源的中文标签。取值来自三处：
#   领域层 effective_density() → manual / material / default
#   OpenVSP 后端历史口径 → component / kernel
# 都要能显示，不能因为没命中就渲染成空括号（那样等于没说来源）。
DENSITY_SRC_LABEL = {
    "manual": "手工", "material": "材料库", "default": "默认",
    "component": "部件设定", "kernel": "内核",
}


class DataPanel(QTabWidget):
    issueActivated = Signal(str)          # 点一条提示 → 定位到部件

    def __init__(self, parent=None):
        super().__init__(parent)
        self._issue_ids = []
        self._name_by_id = {}         # 部件 id → 名称（几何核对页要显示中文名）
        self._log_lines = []          # [(level, text)]，切主题时整段重渲染
        self._log_cap = 2000
        self._build_metrics()
        self._build_parts()
        self._build_readback()
        self._build_mass()
        self._build_issues()
        self._build_log()
        self.apply_theme()

    # ---------- 摘要 ----------

    def _build_metrics(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        self.lbl_state = QLabel("尚无几何数据")
        self.lbl_state.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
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

        self.note = QLabel(
            "⚠ 以上为解析几何预览值，非 OpenVSP 工程结果。\n"
            "湿面积 / 体积须接入 CompGeom 后才有权威值（口径见 DR-04）。")
        self.note.setWordWrap(True)
        self.note.setMinimumHeight(56)          # 保证两行字放得下，不被表格挤压
        self.note.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        lay.addWidget(self.note)
        self.addTab(w, "几何摘要")

    # ---------- 主题 ----------

    def apply_theme(self):
        """重设写死在标签上的颜色（QSS 管不到内联样式）。

        各页在 __init__ 里按顺序搭好，这里用 hasattr 兜一层：
        将来若有人在构建中途调用 apply_theme，也不至于抛 AttributeError。
        """
        self.lbl_state.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.note.setStyleSheet(
            f"color:{theme.WARN};font-size:{theme.FONT_SIZES['MICRO']}px;background:{theme.WARN_BG};"
            f"border:1px solid {theme.WARN}44;border-radius:5px;padding:6px;")
        if hasattr(self, "lbl_mass"):
            self.lbl_mass.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
            self.note_mass.setStyleSheet(
                f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['MICRO']}px;"
                f"border:1px solid {theme.LINE};border-radius:5px;padding:6px;")
            self.lbl_issues.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
            self.note_issues.setStyleSheet(
                f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['MICRO']}px;"
                f"border:1px solid {theme.LINE};border-radius:5px;padding:6px;")
        if hasattr(self, "lbl_readback"):
            self.lbl_readback.setStyleSheet(
                f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
            self.note_readback.setStyleSheet(
                f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['MICRO']}px;"
                f"border:1px solid {theme.LINE};border-radius:5px;padding:6px;")
        if hasattr(self, "mass_panel"):
            self.mass_panel.apply_theme()
        # 台账每行是带颜色标签的富文本，写进去的颜色不会跟着主题变，
        # 必须用缓存的原文整段重画（深色主题的浅灰字在白底上读不出来）
        if self._log_lines:
            self._render_log()

    def show_result(self, result):
        if not result:
            self.lbl_state.setText("尚无几何数据")
            self.tbl.setRowCount(0)
            return
        st = result.get("stats", {})
        env = st.get("envelope", {})
        rows = [
            ("三角面总数", f"{st.get('triangles', 0):,}", "面", None),
            ("湿面积（近似）", f"{st.get('wet_area_m2', 0):.3f}", "m²", theme.WARN),
            ("外形长度", f"{env.get('length', 0):.3f}", "m", None),
            ("外形翼展", f"{env.get('span', 0):.3f}", "m", None),
            ("外形高度", f"{env.get('height', 0):.3f}", "m", None),
            ("输入版本 revision", result.get("input_revision", "—"), "", None),
            ("验证状态", {"unverified": "未验证", "stale": "已过期"}.get(
                result.get("verification"), result.get("verification", "")), "", theme.WARN),
            ("构建耗时", f"{result.get('elapsed_ms', 0):.1f}", "ms", None),
            ("几何后端", result.get("backend", "—"), "", theme.TEXT_DIM),
        ]
        self.tbl.setRowCount(len(rows))
        for i, (k, v, u, color) in enumerate(rows):
            self.tbl.setItem(i, 0, _item(k))
            self.tbl.setItem(i, 1, _item(v, Qt.AlignRight | Qt.AlignVCenter, color, True))
            self.tbl.setItem(i, 2, _item(u, Qt.AlignLeft | Qt.AlignVCenter, theme.TEXT_DIM))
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
        self._name_by_id = {c.get("id"): c.get("name", "") for c in components
                            if c.get("id")}
        self.tbl_parts.setRowCount(len(components))
        for i, c in enumerate(components):
            b = c.get("bbox") or [0, 0, 0, 0, 0, 0]
            self.tbl_parts.setItem(i, 0, _item(c.get("name", "")))
            self.tbl_parts.setItem(i, 1, _item(f"{c.get('triangles', 0):,}",
                                               Qt.AlignRight | Qt.AlignVCenter))
            self.tbl_parts.setItem(i, 2, _item(f"{b[0]:.2f} ~ {b[1]:.2f}",
                                               Qt.AlignRight | Qt.AlignVCenter, theme.TEXT_DIM))
            self.tbl_parts.setItem(i, 3, _item(f"{b[2]:.2f} ~ {b[3]:.2f}",
                                               Qt.AlignRight | Qt.AlignVCenter, theme.TEXT_DIM))

    # ---------- 几何核对（界面设定 vs 内核回读） ----------

    def _build_readback(self):
        """新建一页「几何核对」：左边界面填的数，右边 OpenVSP 真算出来的数。

        为什么单独一页：这是判断"参数改了、几何有没有跟上"的唯一硬证据。
        展长/面积/MAC 三者的内核值来自 WingGeom（解析量），
        界面值来自梯形公式——两套算法并列，差多少一眼就看出来。
        """
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        self.lbl_readback = QLabel("尚未重建，无核对数据")
        self.lbl_readback.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.lbl_readback.setWordWrap(True)
        lay.addWidget(self.lbl_readback)

        self.tbl_readback = QTableWidget(0, 6)
        self.tbl_readback.setHorizontalHeaderLabels(
            ["部件", "项目", "界面设定", "内核回读", "偏差", "判定"])
        self.tbl_readback.verticalHeader().setVisible(False)
        self.tbl_readback.setAlternatingRowColors(True)
        self.tbl_readback.setSelectionMode(QAbstractItemView.NoSelection)
        head = self.tbl_readback.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3, 4, 5):
            head.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_readback, 1)

        self.note_readback = QLabel(
            "内核回读值由 OpenVSP 在整机模型上算出（WingGeom / Design），"
            "界面设定值由梯形公式算；偏差超过 0.5% 会标「注意」。")
        self.note_readback.setWordWrap(True)
        self.note_readback.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        lay.addWidget(self.note_readback)
        self.addTab(w, "几何核对")

    def show_readback(self, readback, missed=None):
        """填「几何核对」页。readback: {comp_id: [{label,unit,user,kernel}]}。"""
        rows = []
        for cid, items in (readback or {}).items():
            name = self._name_by_id.get(cid, cid)
            for it in items or []:
                rows.append((name, it.get("label", ""), it.get("unit", ""),
                             it.get("user"), it.get("kernel")))
        self.tbl_readback.setRowCount(len(rows))
        for i, (name, label, unit, user, kernel) in enumerate(rows):
            dev = None
            if isinstance(user, (int, float)) and isinstance(kernel, (int, float)):
                if abs(user) > 1e-9:
                    dev = (kernel - user) / user * 100.0
            ok = dev is None or abs(dev) <= 0.5
            self.tbl_readback.setItem(i, 0, _item(name))
            self.tbl_readback.setItem(i, 1, _item(label))
            self.tbl_readback.setItem(
                i, 2, _item("—" if user is None else f"{user:.4f} {unit}",
                            Qt.AlignRight | Qt.AlignVCenter))
            self.tbl_readback.setItem(
                i, 3, _item("—" if kernel is None else f"{kernel:.4f} {unit}",
                            Qt.AlignRight | Qt.AlignVCenter, None, True))
            self.tbl_readback.setItem(
                i, 4, _item("—" if dev is None else f"{dev:+.2f}%",
                            Qt.AlignRight | Qt.AlignVCenter,
                            theme.OK if ok else theme.WARN))
            self.tbl_readback.setItem(
                i, 5, _item("通过" if ok else "注意", Qt.AlignLeft | Qt.AlignVCenter,
                            theme.OK if ok else theme.WARN))

        missed = missed or {}
        if not rows:
            self.lbl_readback.setText(
                "当前后端不提供几何回读（解析预览后端），仅 OpenVSP 后端有此项。")
        elif missed:
            flat = ["%s：%s" % (self._name_by_id.get(cid, cid), "、".join(keys))
                    for cid, keys in missed.items()]
            self.lbl_readback.setText(
                "⚠ 有参数写进去但内核没认（这些入口改了不会改变几何）：" + "；".join(flat))
        else:
            self.lbl_readback.setText("全部参数均已落地，几何与界面设定一致。")
        self.note_readback.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['MICRO']}px;"
            f"border:1px solid {theme.LINE};border-radius:5px;padding:6px;")

    # ---------- 质量属性 ----------

    def _build_mass(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        self.lbl_mass = QLabel("尚无质量属性")
        self.lbl_mass.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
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

        # 录入区固定在表格下方（2026-11-07 从参数面板搬来）：
        # 这一页回答"多重、重心在哪"，所以结论表在上、输入在下，
        # 改完密度立刻看到表格与总质量变化，不用来回切面板。
        self.mass_panel = MassPanel()
        lay.addWidget(self.mass_panel)

        self.note_mass = QLabel(
            "口径：均质假设、逐部件密度；不含内部结构、设备、燃油与载荷。\n"
            "标“基于默认密度”的部件，其质量与重心不能作为工程结论。")
        self.note_mass.setWordWrap(True)
        self.note_mass.setMinimumHeight(48)
        self.note_mass.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.note_mass.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['MICRO']}px;"
                                     f"border:1px solid {theme.LINE};border-radius:5px;padding:6px;")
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
            src = DENSITY_SRC_LABEL.get(c.get("density_source"), "")
            # 材料名可能为空（沿用模板默认），留空会显示成 " 1600（）" 这种
            # 什么都不说明的格子；写"模板默认"才读得懂。
            mat = c.get("material") or "模板默认"
            den = c.get("density")
            text = f"{mat} {den:.0f}" if isinstance(den, (int, float)) else mat
            if src:
                text += f"（{src}）"
            it = _item(text, None,
                       theme.WARN if c.get("density_source") == "default" else theme.TEXT_DIM)
            it.setToolTip(f"{mat} · {('%.0f ' % den) if isinstance(den, (int, float)) else ''}"
                          f"{unit}{('（' + src + '）') if src else ''}")
            self.tbl_mass.setItem(i, 0, _item(c.get("name", "")))
            self.tbl_mass.setItem(i, 1, it)
            self.tbl_mass.setItem(i, 2, _item(f"{c.get('mass_kg', 0):,.1f}",
                                              Qt.AlignRight | Qt.AlignVCenter))
            self.tbl_mass.setItem(i, 3, _item(f"{c.get('share', 0):.1f}%",
                                              Qt.AlignRight | Qt.AlignVCenter, theme.TEXT_DIM))

    # ---------- 提示（越界 / 穿模粗判） ----------

    def _build_issues(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        self.lbl_issues = QLabel("重建后自动检查")
        self.lbl_issues.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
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
        self.note_issues.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['MICRO']}px;"
                                       f"border:1px solid {theme.LINE};border-radius:5px;padding:6px;")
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
                                                theme.ERR if is_err else theme.WARN, True))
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
        self._log_lines.append((level, text))
        if len(self._log_lines) > self._log_cap:
            del self._log_lines[: len(self._log_lines) - self._log_cap]
        self._append_line(level, text)

    @staticmethod
    def _log_color(level):
        return {"error": theme.ERR, "warn": theme.WARN, "info": theme.OK}.get(
            level, theme.TEXT_DIM)

    def _append_line(self, level, text):
        # 正文颜色必须取当前主题的 TEXT：以前写死 #dbe2ea，
        # 切到浅色主题后白底浅灰字，台账整页读不出来
        self.log.appendHtml(
            f'<span style="color:{self._log_color(level)}">[{level}]</span> '
            f'<span style="color:{theme.TEXT}">{_esc(text)}</span>')

    def _render_log(self):
        self.log.clear()
        for level, text in self._log_lines:
            self._append_line(level, text)

    def clear_log(self):
        self._log_lines = []
        self.log.clear()


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
