"""质量属性录入（宿主层，报告功能区）。

**从参数面板搬过来的**（2026-11-07 用户要求）。原来它挂在参数面板最下面，
和几何参数混在一起：改翼展要往下滚过密度，改密度又要翻回上面看展长。
质量属性回答的是"这架飞机多重、重心在哪"，属于报告要回答的问题，
所以整块搬到「报告 → 质量属性」页，和总质量/部件质量表放在一起：
**上面看结果，下面改输入**，改完直接看到表格变化。

职责边界：这里只负责采集（材料 / 密度 / 单位面积质量），
计算在 core/geometry/massprop.py，命令是 model.setMass。
面板不猜默认值——未指定时由领域层给"基于默认密度"，界面如实标出来源。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
                               QWidget)

from core.model.case import MATERIALS
from host import theme
from host.widgets import NoWheelComboBox, NumericField

MASS_MODES = (("volume", "体积 × 密度"), ("areal", "面积 × 单位面积质量"))


class _Row(QWidget):
    """名称 + 控件的一行。

    这里不用 ParamRow 那套"名称一行、滑块一行"的两段式：
    密度是 10~20000 的量级、材料是下拉，套滑块没有意义，
    一行放下"名字 + 控件"最省竖向空间——报告页下面还有一张表要放。
    """

    def __init__(self, name, control, hint="", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.label = QLabel(name)
        # 88 px 刚好放得下最长的"单位面积质量"（13 px × 6 字）。
        # 72 px 时它会折成两行，把整行撑高、右侧数值框只剩一个箭头。
        self.label.setFixedWidth(88)
        lay.addWidget(self.label)
        lay.addWidget(control, 1)

        self.hint = QLabel(hint)
        self.hint.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")
        self.hint.setWordWrap(False)
        lay.addWidget(self.hint)

    def apply_theme(self):
        self.label.setStyleSheet(
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;")
        self.hint.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")


class MassPanel(QWidget):
    """质量属性录入区（材料 / 密度 / 口径）。"""

    massChanged = Signal(str, dict)          # comp_id, payload

    def __init__(self, parent=None):
        super().__init__(parent)
        self._comp = None
        self._state = {}                     # 当前部件的 mass 字典（用于判断"真的改了"）
        self._widgets = {}                   # 验收脚本按这个取控件
        self._updating = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.title = QLabel("质量属性录入")
        lay.addWidget(self.title)

        self.cmb_material = NoWheelComboBox()
        self.cmb_material.addItem("（用模板默认材料）", "")
        for name in MATERIALS:
            self.cmb_material.addItem(name, name)
        self.cmb_material.setToolTip("材料库给的是等效密度（经验值），可再用下面的密度手工覆盖")
        self.cmb_material.currentIndexChanged.connect(lambda _i: self._emit())
        lay.addWidget(_Row("材料", self.cmb_material, "内置库"))

        self.fld_density = NumericField(10.0, 20000.0, 1600.0,
                                        decimals=0, step=50.0, is_int=True,
                                        unit="kg/m³")
        self.fld_density.setToolTip("手工密度优先于材料库；改它只影响质量与重心，不改外形")
        self.fld_density.valueChanged.connect(lambda _v: self._emit())
        lay.addWidget(_Row("密度", self.fld_density, "kg/m³"))

        self.cmb_mode = NoWheelComboBox()
        for key, label in MASS_MODES:
            self.cmb_mode.addItem(label, key)
        self.cmb_mode.setToolTip("薄壁件（机翼/尾翼）用单位面积质量更贴近工程习惯")
        self.cmb_mode.currentIndexChanged.connect(lambda _i: self._emit())
        lay.addWidget(_Row("质量口径", self.cmb_mode, ""))

        self.fld_areal = NumericField(0.1, 500.0, 8.0,
                                      decimals=2, step=0.5, unit="kg/m²")
        self.fld_areal.setToolTip("仅当口径为「面积 × 单位面积质量」时生效")
        self.fld_areal.valueChanged.connect(lambda _v: self._emit())
        lay.addWidget(_Row("单位面积质量", self.fld_areal, "kg/m²"))

        self.lbl_source = QLabel("")
        lay.addWidget(_Row("取值来源", self.lbl_source, ""))

        self.btn_reset = QPushButton("恢复默认")
        self.btn_reset.setFixedHeight(24)
        self.btn_reset.setToolTip("清除手工密度与单位面积质量，回到模板默认材料")
        self.btn_reset.clicked.connect(self._reset)
        lay.addWidget(self.btn_reset)

        self._widgets = {
            "material": self.cmb_material,
            "density": self.fld_density,
            "mode": self.cmb_mode,
            "areal": self.fld_areal,
            "reset": self.btn_reset,
        }
        self._rows = []
        self.set_component(None)
        self.apply_theme()

    # ---------- 数据 ----------

    def set_component(self, comp):
        """装载一个部件的质量属性（comp 为 model.state 的条目）。"""
        self._comp = comp
        mass = (comp or {}).get("mass") or {}
        self._state = mass
        self._updating = True
        try:
            idx = self.cmb_material.findData(mass.get("material") or "")
            self.cmb_material.setCurrentIndex(max(0, idx))
            self.fld_density.setValue(float(mass.get("density_effective") or 1600.0),
                                      silent=True)
            mode = mass.get("mass_mode") or "volume"
            self.cmb_mode.setCurrentIndex(0 if mode == "volume" else 1)
            self.fld_areal.setValue(float(mass.get("areal_mass_effective") or 8.0),
                                    silent=True)
        finally:
            self._updating = False
        self._sync_enabled()
        self._sync_source(mass)
        self.setEnabled(bool(comp))
        # 没有选中部件时标题要说明白，否则会以为面板坏了
        self.title.setText("质量属性录入" if comp else "质量属性录入 · 未选择部件")

    def _sync_source(self, mass):
        src = mass.get("density_source")
        text = {"manual": "手工指定", "material": "材料库",
                "default": "基于默认密度"}.get(src, "—")
        self.lbl_source.setText(text)
        self.lbl_source.setToolTip(
            "「基于默认密度」的部件，其质量与重心不能作为工程结论" if src == "default" else "")
        self.lbl_source.setStyleSheet(
            f"color:{theme.WARN if src == 'default' else theme.TEXT_DIM};"
            f"font-size:{theme.FONT_SIZES['BODY']}px;")

    def _sync_enabled(self):
        is_areal = self.cmb_mode.currentData() == "areal"
        self.fld_areal.setEnabled(is_areal)
        self.fld_density.setEnabled(not is_areal)

    # ---------- 编辑 ----------

    def _emit(self):
        if self._updating or not self._comp:
            return
        self._sync_enabled()
        payload = {
            "material": self.cmb_material.currentData() or "",
            "mass_mode": self.cmb_mode.currentData(),
        }
        # 只有用户真的改动过才下发密度/面积质量，
        # 避免"看一眼就变成手工值"（那会把材料库/默认值永久盖掉）
        base = self._state or {}
        if abs(self.fld_density.value() - float(base.get("density_effective") or -1)) > 1e-6:
            payload["density"] = self.fld_density.value()
        if abs(self.fld_areal.value() - float(base.get("areal_mass_effective") or -1)) > 1e-6:
            payload["areal_mass"] = self.fld_areal.value()
        self.massChanged.emit(self._comp["id"], payload)

    def _reset(self):
        if not self._comp:
            return
        self.massChanged.emit(self._comp["id"], {"material": "", "clear_density": True,
                                                 "clear_areal": True, "mass_mode": "volume"})

    # ---------- 主题 ----------

    def apply_theme(self):
        self.title.setStyleSheet(
            f"font-weight:600;font-size:{theme.FONT_SIZES['HEAD']}px;"
            f"color:{theme.TEXT};")
        self.btn_reset.setStyleSheet("")
        for row in self.findChildren(_Row):
            row.apply_theme()
        self._sync_source(self._state or {})
