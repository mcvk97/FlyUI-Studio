"""参数面板（数据驱动，FR-MDL-02/03/04/09）。

面板不认识任何具体参数：从 model.state 的 params_cn 生成控件。
加参数只改领域层 PARAM_SPECS，界面自动跟随。

M2 增量：
- 分组折叠（FR-MDL-03）：每个参数都带 group，按声明顺序出可折叠小节；
- 影响提示（FR-MDL-04 / FR-MDL-10）：聚焦某个参数时，底部固定一行说明
  "改它会牵连什么"。做成一行动态提示而不是每行都铺，是因为 12 个参数
  每个下面挂两行说明会把面板撑成两屏，反而看不见参数本身；
- 枚举参数：翼型、安装方式这类走下拉，不再强行转数字；
- 质量属性区：材料库 + 密度覆盖 + 单位面积质量，未填时写明"基于默认密度"。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QToolButton, QVBoxLayout,
                               QWidget)

from host.theme import LINE, TEXT_DIM, WARN


class _Group(QWidget):
    """可折叠分组：标题行 + 表单体。默认展开。"""

    def __init__(self, title, collapsed=False, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._title = title
        self.btn = QToolButton()
        # 不用 setArrowType：没有图标时箭头会画在文字上（文字被压成一团）。
        # 直接把箭头写进文本，位置永远对。
        self.btn.setText(("▾ " if not collapsed else "▸ ") + title)
        self.btn.setCheckable(True)
        self.btn.setChecked(not collapsed)
        self.btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.btn.setStyleSheet(
            "QToolButton{border:none;padding:4px 2px;font-weight:600;"
            f"color:#9dadc0;}} QToolButton:hover{{color:#e8eef6;}}")
        self.btn.clicked.connect(self._toggle)
        lay.addWidget(self.btn)

        self.body = QWidget()
        self.form = QFormLayout(self.body)
        self.form.setContentsMargins(6, 0, 4, 6)
        self.form.setSpacing(6)
        self.form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.body.setVisible(not collapsed)
        lay.addWidget(self.body)

    def _toggle(self):
        on = self.btn.isChecked()
        self.body.setVisible(on)
        self.btn.setText(("▾ " if on else "▸ ") + self._title)

    def add_row(self, label_widget, field_widget):
        self.form.addRow(label_widget, field_widget)


class ParamPanel(QWidget):
    paramChanged = Signal(str, str, object)      # comp_id, key, value
    massChanged = Signal(str, dict)              # comp_id, payload

    def __init__(self, parent=None):
        super().__init__(parent)
        self._comp = None
        self._editors = {}
        self._groups = {}
        self._dirty_guard = False
        self._updating = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)

        self.title = QLabel("未选择部件")
        self.title.setStyleSheet("font-weight:600;font-size:13px;")
        self.hint = QLabel("在左侧部件树中选择一个部件")
        self.hint.setStyleSheet(f"color:{TEXT_DIM};font-size:12px;")
        outer.addWidget(self.title)
        outer.addWidget(self.hint)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet(f"color:{LINE};")
        outer.addWidget(line)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        self.host = QWidget()
        self.host_lay = QVBoxLayout(self.host)
        self.host_lay.setContentsMargins(0, 2, 4, 2)
        self.host_lay.setSpacing(2)
        scroll.setWidget(self.host)
        outer.addWidget(scroll, 1)

        # 影响提示：固定一行，聚焦哪个参数就显示哪个的说明
        self.impact = QLabel("")
        self.impact.setWordWrap(True)
        self.impact.setMinimumHeight(30)
        self.impact.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.impact.setStyleSheet(
            f"color:{TEXT_DIM};font-size:11px;background:rgba(255,255,255,.02);"
            f"border:1px solid {LINE};border-radius:4px;padding:4px 6px;")
        outer.addWidget(self.impact)

    # ---------- 填充 ----------

    def show_component(self, comp):
        """comp 为 model.state 的一个条目（含 params_cn 与 mass）。"""
        self._comp = comp
        self._clear()
        if not comp:
            self.title.setText("未选择部件")
            self.hint.setText("在左侧部件树中选择一个部件")
            self.impact.setText("")
            return
        self.title.setText(comp["name"])
        mass = comp.get("mass") or {}
        badge = " · 基于默认密度" if mass.get("defaulted") else ""
        self.hint.setText(f"{comp['label']} · 参数 {len(comp['params'])} 项{badge}")

        self._build_groups(comp)
        self._build_mass(comp)
        self.host_lay.addStretch(1)

    def _build_groups(self, comp):
        order = []
        buckets = {}
        for spec in comp["params_cn"]:
            g = spec.get("group") or "基本"
            if g not in buckets:
                buckets[g] = []
                order.append(g)
            buckets[g].append(spec)
        # 关键参数（≤6 个）置顶：载荷类参数比分段数更常改
        key_first = {"main_wing": ("span", "root_chord", "sweep", "x_pos"),
                     "htail": ("span", "arm", "incidence"),
                     "vtail": ("height", "arm"),
                     "fuselage": ("length", "max_width", "max_height"),
                     "pod": ("length", "max_diameter", "y_pos")}.get(comp["role"], ())
        for gname in order:
            rows = buckets[gname]
            rows.sort(key=lambda s: (0 if s["key"] in key_first else 1))
            grp = _Group(gname)
            for spec in rows:
                self._add_row(grp, spec, comp["params"].get(spec["key"]))
            self.host_lay.addWidget(grp)
            self._groups[gname] = grp

    def _clear(self):
        while self.host_lay.count():
            item = self.host_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._editors.clear()
        self._groups.clear()
        self._mass_widgets = {}

    def _add_row(self, grp, spec, value):
        key, cn, unit = spec["key"], spec["cn"], spec["unit"]
        lo, hi, desc = spec["min"], spec["max"], spec["desc"]
        impact = spec.get("impact") or ""

        label = QLabel(cn)
        label.setToolTip(f"{desc}\n{impact}".strip())
        if unit:
            ulab = QLabel(unit)
            ulab.setStyleSheet(f"color:{TEXT_DIM};font-size:11px;")
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(4)
            hl.addWidget(label)
            hl.addWidget(ulab)
            hl.addStretch(1)
            label_widget = holder
        else:
            label_widget = label

        if spec.get("kind") == "choice":
            ed = QComboBox()
            ed.addItems(spec.get("choices") or [])
            cur = value if value in (spec.get("choices") or []) else spec["default"]
            ed.setCurrentText(str(cur))
            ed.setToolTip(f"{desc}\n{impact}".strip())
            ed.currentTextChanged.connect(lambda v, k=key: self._on_edit(k, v))
            ed.installEventFilter(self)
            ed.setProperty("flyui_impact", impact or desc)
        else:
            is_int = isinstance(spec["default"], int) and float(hi).is_integer()
            ed = QSpinBox() if is_int else QDoubleSpinBox()
            if is_int:
                ed.setRange(int(lo), int(hi))
                ed.setSingleStep(1)
            else:
                ed.setRange(float(lo), float(hi))
                ed.setDecimals(2 if hi - lo < 5 else 1)
                ed.setSingleStep(0.05 if hi - lo < 5 else 0.1)
            ed.setKeyboardTracking(False)      # 只在编辑结束时触发，天然防抖
            ed.setValue(value if value is not None else spec["default"])
            ed.setToolTip(f"{desc}\n范围：{lo} ~ {hi}{(' ' + unit) if unit else ''}\n{impact}")
            ed.valueChanged.connect(lambda v, k=key: self._on_edit(k, v))
            ed.installEventFilter(self)
            ed.setProperty("flyui_impact", impact or desc)
        ed.setProperty("invalid", "false")
        self._editors[key] = ed
        grp.add_row(label_widget, ed)

    # ---------- 质量属性 ----------

    def _build_mass(self, comp):
        mass = comp.get("mass") or {}
        grp = _Group("质量属性", collapsed=False)
        w = {}

        cmb = QComboBox()
        cmb.addItem("（用模板默认材料）", "")
        for name in ("复合材料", "铝合金", "钢", "钛合金", "轻木", "泡沫芯"):
            cmb.addItem(name, name)
        idx = cmb.findData(mass.get("material") or "")
        cmb.setCurrentIndex(max(0, idx))
        cmb.setToolTip("材料库给的是等效密度（经验值），可再用下面的密度手工覆盖")
        cmb.currentIndexChanged.connect(lambda _i: self._emit_mass())
        w["material"] = cmb

        dens = QDoubleSpinBox()
        dens.setRange(10.0, 20000.0)
        dens.setDecimals(0)
        dens.setSingleStep(50.0)
        dens.setKeyboardTracking(False)
        dens.setValue(float(mass.get("density_effective") or 1600.0))
        dens.setToolTip("手工密度优先于材料库；修改后按此值计算质量")
        dens.valueChanged.connect(lambda _v: self._emit_mass())
        dens.installEventFilter(self)
        dens.setProperty("flyui_impact", "密度直接决定质量与重心；改它不会改变外形")
        w["density"] = dens

        mode = QComboBox()
        mode.addItem("体积 × 密度", "volume")
        mode.addItem("面积 × 单位面积质量", "areal")
        mode.setCurrentIndex(0 if (mass.get("mass_mode") or "volume") == "volume" else 1)
        mode.setToolTip("薄壁件（机翼/尾翼）用单位面积质量更贴近工程习惯")
        mode.currentIndexChanged.connect(lambda _i: self._emit_mass())
        w["mode"] = mode

        areal = QDoubleSpinBox()
        areal.setRange(0.1, 500.0)
        areal.setDecimals(2)
        areal.setSingleStep(0.5)
        areal.setKeyboardTracking(False)
        areal.setValue(float(mass.get("areal_mass_effective") or 8.0))
        areal.setToolTip("仅当口径为“面积 × 单位面积质量”时生效")
        areal.valueChanged.connect(lambda _v: self._emit_mass())
        w["areal"] = areal

        reset = QPushButton("恢复默认")
        reset.setFixedHeight(24)
        reset.setToolTip("清除手工密度与单位面积质量，回到模板默认材料")
        reset.clicked.connect(self._reset_mass)
        w["reset"] = reset

        src = mass.get("density_source")
        src_text = {"manual": "手工指定", "material": "材料库", "default": "基于默认密度"}.get(
            src, "基于默认密度")
        state = QLabel(src_text)
        state.setStyleSheet(
            f"color:{WARN if src == 'default' else TEXT_DIM};font-size:11px;")

        grp.add_row(QLabel("材料"), cmb)
        grp.add_row(QLabel("密度"), dens)
        grp.add_row(QLabel("质量口径"), mode)
        grp.add_row(QLabel("单位面积质量"), areal)
        grp.add_row(QLabel("取值来源"), state)
        grp.add_row(QLabel(""), reset)
        self.host_lay.addWidget(grp)
        self._groups["质量属性"] = grp
        self._mass_widgets = w
        self._mass_state = mass
        self._sync_mass_enabled()

    def _sync_mass_enabled(self):
        w = getattr(self, "_mass_widgets", {}) or {}
        if not w:
            return
        is_areal = w["mode"].currentData() == "areal"
        w["areal"].setEnabled(is_areal)
        w["density"].setEnabled(not is_areal)

    def _emit_mass(self):
        if self._dirty_guard or self._updating or not self._comp:
            return
        self._sync_mass_enabled()
        w = getattr(self, "_mass_widgets", {}) or {}
        if not w:
            return
        self._updating = True
        try:
            payload = {
                "material": w["material"].currentData() or "",
                "mass_mode": w["mode"].currentData(),
            }
            # 只有用户真的改动过才下发密度/面积质量，避免"看一眼就变成手工值"
            base = self._mass_state or {}
            if abs(w["density"].value() - float(base.get("density_effective") or -1)) > 1e-6:
                payload["density"] = w["density"].value()
            if abs(w["areal"].value() - float(base.get("areal_mass_effective") or -1)) > 1e-6:
                payload["areal_mass"] = w["areal"].value()
            self.massChanged.emit(self._comp["id"], payload)
        finally:
            self._updating = False

    def _reset_mass(self):
        if not self._comp:
            return
        self.massChanged.emit(self._comp["id"], {"material": "", "clear_density": True,
                                                 "clear_areal": True, "mass_mode": "volume"})

    # ---------- 影响提示 ----------

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.FocusIn:
            tip = obj.property("flyui_impact")
            if tip:
                self.impact.setText(str(tip))
        return super().eventFilter(obj, ev)

    # ---------- 编辑 ----------

    def _on_edit(self, key, value):
        if self._dirty_guard or self._updating or not self._comp:
            return
        self.paramChanged.emit(self._comp["id"], key, value)

    # ---------- 外部反馈 ----------

    def mark_invalid(self, key):
        ed = self._editors.get(key)
        if ed is not None:
            ed.setProperty("invalid", "true")
            ed.style().unpolish(ed)
            ed.style().polish(ed)

    def clear_invalid(self):
        for ed in self._editors.values():
            ed.setProperty("invalid", "false")
            ed.style().unpolish(ed)
            ed.style().polish(ed)

    def refresh_values(self, comp):
        """命令回成功后，用权威值回填（保证界面永远来自 Case）。"""
        if not comp:
            return
        self._dirty_guard = True
        try:
            for key, ed in self._editors.items():
                v = comp["params"].get(key)
                if v is None:
                    continue
                if isinstance(ed, QComboBox):
                    if ed.currentText() != str(v):
                        ed.setCurrentText(str(v))
                elif ed.value() != v:
                    ed.setValue(v)
        finally:
            self._dirty_guard = False
