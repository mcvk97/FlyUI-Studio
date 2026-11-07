"""截面编辑面板（逐截面）。

设计原则（2026-11-07 重做）：

1. **一个地方管截面**。原来参数面板里还有「截面」分组（截面数/截面形状/圆角半径），
   与这里的逐截面编辑重复；现在那个分组去掉，截面数也搬到本区标题行，
   参数面板只剩「总体」+「截面编辑」两块。
2. **形状决定参数**。OpenVSP 每种截面形状的参数集不同（点无尺寸、圆只有直径、
   椭圆宽高、超椭圆宽高+M/N、圆角矩形宽高+四角圆角），
   所以字段随形状动态生成，而不是一律给"宽/高"。
3. **一次只看一个截面**。标签页切的是当前截面，其余截面的参数不动。
4. **高级参数折叠**。四角圆角、斜切、梯形度、上下指数、聚类这类一次调不完的，
   收进「高级参数」里，默认不展开。

信号：
    paramChanged(key, value)      —— 改了一个字段
    action(action, cid, payload)  —— 新增/删除/复制截面
    focusSection(index)           —— 切到了第几个截面（主窗口据此在 3D 里高亮）
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from core.model.case import (FUSELAGE_COMMON_FIELDS, FUSELAGE_SECTION_SHAPES,
                             SEG_COUNT_SPEC, WING_SECTION_AIRFOILS,
                             WING_SECTION_FIELDS, shape_fields)
from host import theme
from host.widgets import ElidedLabel, NoWheelComboBox, NumericField, SliderField

# 归到「高级参数」里的机身字段：聚类 + 形状的高级项
FUSELAGE_ADVANCED = {"fwd_cluster", "aft_cluster"}

ROLE_UNIT_WORD = {"fuselage": "截面", "main_wing": "段",
                  "htail": "段", "vtail": "段"}

# 哪些角色支持截面编辑（param_panel 用它判断是否创建本区）
ROLE_FIELDS = {"fuselage": (), "main_wing": WING_SECTION_FIELDS,
               "htail": WING_SECTION_FIELDS, "vtail": WING_SECTION_FIELDS}

# 这些字段是"整数枚举型"，用 0/1/2/3 的档位而不是小数滑块
_INT_FIELDS = {"radius_sym", "top_bot_sym"}


class SectionEditor(QWidget):
    """逐截面编辑区。"""

    paramChanged = Signal(str, object)          # key, value
    action = Signal(str, str, object)           # action, comp_id, payload
    focusSection = Signal(int)                  # 当前截面序号（0 起）

    def __init__(self, parent=None):
        super().__init__(parent)
        self._comp = None
        self._index = 1
        self._editors = {}
        self._updating = False
        self._shape_sig = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        # --- 标题行：名称 + 截面数 ---
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.title = QLabel("截面编辑")
        head.addWidget(self.title)
        head.addStretch(1)
        self.count = QLabel("")
        head.addWidget(self.count)
        self.fld_count = NumericField(1, 12, 3, decimals=0, step=1.0, is_int=True)
        self.fld_count.setFixedWidth(84)
        self.fld_count.setToolTip("截面总数（机身为中间截面数，不含首尾两个尖头点）")
        self.fld_count.valueChanged.connect(self._on_count)
        head.addWidget(self.fld_count)
        self.lbl_count = QLabel("")
        head.addWidget(self.lbl_count)
        lay.addLayout(head)

        # --- 标签页：#0 #1 #2 ---
        self.tabs_row = QHBoxLayout()
        self.tabs_row.setContentsMargins(0, 0, 0, 0)
        self.tabs_row.setSpacing(4)
        lay.addLayout(self.tabs_row)
        self._tabs = []

        # --- 当前截面说明 ---
        self.meta = QLabel("")
        self.meta.setWordWrap(True)
        lay.addWidget(self.meta)

        # --- 工具栏：新增 / 复制 / 删除 ---
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)
        self.btn_add = QToolButton()
        self.btn_add.setText("＋ 新增截面")
        self.btn_add.setToolTip("在当前截面之后插入一个新截面（沿用本截面设置）")
        self.btn_add.clicked.connect(lambda: self._act("insert"))
        self.btn_copy = QToolButton()
        self.btn_copy.setText("⧉ 复制设置")
        self.btn_copy.setToolTip("把本截面的设置复制到其它截面")
        self.btn_copy.clicked.connect(lambda: self._act("copy"))
        self.btn_del = QToolButton()
        self.btn_del.setText("× 删除截面")
        self.btn_del.setToolTip("删除本截面（至少保留 1 个）")
        self.btn_del.clicked.connect(lambda: self._act("remove"))
        for b in (self.btn_add, self.btn_copy, self.btn_del):
            b.setAutoRaise(True)
            b.setCursor(Qt.PointingHandCursor)
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)

        # --- 形状选择 ---
        self.type_row = QWidget()
        type_lay = QVBoxLayout(self.type_row)
        type_lay.setContentsMargins(0, 0, 0, 0)
        type_lay.setSpacing(2)
        type_head = QHBoxLayout()
        type_head.setContentsMargins(0, 0, 0, 0)
        self.type_label = QLabel("截面形状")
        type_head.addWidget(self.type_label)
        type_head.addStretch(1)
        self.type_note = QLabel("只作用于本截面")
        type_head.addWidget(self.type_note)
        type_lay.addLayout(type_head)
        self.type_combo = NoWheelComboBox()
        # 用 currentTextChanged 而不是 currentIndexChanged：
        # 后者传的是下标（整数），当成参数值发下去就是"2"而不是"圆角矩形"。
        self.type_combo.currentTextChanged.connect(self._on_type)
        type_lay.addWidget(self.type_combo)
        self.type_hint = QLabel("")
        self.type_hint.setWordWrap(True)
        type_lay.addWidget(self.type_hint)
        lay.addWidget(self.type_row)

        # --- 基础字段 ---
        self.fields_box = QWidget()
        self.fields_lay = QVBoxLayout(self.fields_box)
        self.fields_lay.setContentsMargins(0, 0, 0, 0)
        self.fields_lay.setSpacing(8)
        lay.addWidget(self.fields_box)

        # --- 高级字段（可折叠） ---
        self.adv_head = QToolButton()
        self.adv_head.setText("▸ 高级参数")
        self.adv_head.setCheckable(True)
        self.adv_head.setChecked(False)
        self.adv_head.setAutoRaise(True)
        self.adv_head.clicked.connect(self._toggle_adv)
        self.adv_box = QWidget()
        self.adv_lay = QVBoxLayout(self.adv_box)
        self.adv_lay.setContentsMargins(8, 0, 0, 0)
        self.adv_lay.setSpacing(8)
        self.adv_box.setVisible(False)
        lay.addWidget(self.adv_head)
        lay.addWidget(self.adv_box)

        self.setVisible(False)
        self.apply_theme()

    # ---------- 主题 ----------

    def apply_theme(self):
        self.title.setStyleSheet(
            f"font-weight:600;font-size:{theme.FONT_SIZES['HEAD']}px;")
        self.count.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.lbl_count.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.meta.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.type_label.setStyleSheet(
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;")
        self.type_note.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.type_hint.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.adv_head.setStyleSheet(
            f"QToolButton{{border:none;text-align:left;padding:4px 2px;"
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;}}"
            f"QToolButton:hover{{color:{theme.ACCENT_TEXT};}}")
        for b in self._tabs:
            self._style_tab(b)
        for row in self.fields_box.findChildren(_FieldRow):
            row.apply_theme()
        for row in self.adv_box.findChildren(_FieldRow):
            row.apply_theme()

    @staticmethod
    def _style_tab(b):
        b.setStyleSheet(
            f"QToolButton{{border:1px solid {theme.LINE};border-radius:4px;"
            f"background:{theme.BG2};color:{theme.TEXT_DIM};"
            f"padding:4px 10px;font-size:{theme.FONT_SIZES['DESC']}px;"
            f"min-width:30px;}}"
            f"QToolButton:hover{{background:{theme.BG3};color:{theme.TEXT};}}"
            f"QToolButton:checked{{background:{theme.ACCENT_SOFT};"
            f"color:{theme.ACCENT_TEXT};border-color:{theme.ACCENT_LINE};"
            f"font-weight:600;}}")

    def _toggle_adv(self):
        on = self.adv_head.isChecked()
        self.adv_box.setVisible(on)
        self.adv_head.setText(("▾ " if on else "▸ ") + "高级参数")

    # ---------- 装载 ----------

    def show_component(self, comp):
        self._comp = comp
        role = comp["role"] if comp else None
        if not comp or role not in ROLE_FIELDS:
            self.setVisible(False)
            self._editors = {}
            return
        self.setVisible(True)
        n = self._count(comp)
        self._index = max(1, min(self._index, n))
        self._rebuild_tabs(n)
        self._reload()

    def _count(self, comp):
        params = comp.get("params") or {}
        try:
            return max(1, int(params.get("sec_count", 1)))
        except (TypeError, ValueError):
            return 1

    def _rebuild_tabs(self, n):
        while self.tabs_row.count():
            item = self.tabs_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._tabs = []
        for i in range(1, n + 1):
            b = QToolButton()
            b.setText("#%d" % (i - 1))
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=i: self._select(k))
            self._style_tab(b)
            self.tabs_row.addWidget(b)
            self._tabs.append(b)

    def _select(self, index):
        self._index = index
        self._reload()
        self.focusSection.emit(index - 1)

    def _clear_lay(self, lay):
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _reload(self):
        """按当前截面（与它的形状）重建字段。"""
        comp = self._comp
        if not comp:
            return
        role = comp["role"]
        n = self._count(comp)
        params = comp.get("params") or {}
        is_wing = role != "fuselage"
        word = ROLE_UNIT_WORD.get(role, "截面")

        for i, b in enumerate(self._tabs, 1):
            b.setChecked(i == self._index)

        # 标题：截面数（可直接改）
        spec = SEG_COUNT_SPEC.get(role)
        self.fld_count.blockSignals(True)
        if spec is not None:
            self.fld_count.setRange(spec.lo, spec.hi)
        self.fld_count.setValue(n, silent=True)
        self.fld_count.blockSignals(False)
        self.count.setText("")
        if is_wing:
            # n 段 = n+1 个截面，把换算写出来，省得用户以为丢了一段
            self.lbl_count.setText("%d 段 / %d 个截面" % (n, n + 1))
        else:
            self.lbl_count.setText("")

        if role == "fuselage":
            self.meta.setText("第 %d 个%s（共 %d 个）" % (self._index, word, n))
        else:
            self.meta.setText("第 %d 段（共 %d 段 · 边界为第 %d、%d 个截面）"
                              % (self._index, n, self._index, self._index + 1))

        # 形状下拉（翼面是翼型）
        choices = self._type_choices(role)
        shape = params.get(self._type_key(role, self._index))
        self._updating = True
        try:
            self.type_combo.clear()
            for c in choices:
                self.type_combo.addItem(c)
            if shape in choices:
                self.type_combo.setCurrentText(shape)
            self.type_hint.setText(self._type_hint(role, shape))
        finally:
            self._updating = False
        self.type_label.setText("翼型类型" if is_wing else "截面形状")

        # 字段
        self._clear_lay(self.fields_lay)
        self._clear_lay(self.adv_lay)
        self._editors = {}
        basic, advanced = self._field_list(role, shape)
        for item in basic:
            self._add_field(self.fields_lay, *item, params=params)
        for item in advanced:
            self._add_field(self.adv_lay, *item, params=params)
        self.adv_head.setVisible(bool(advanced))
        if not advanced:
            self.adv_box.setVisible(False)

        self._shape_sig = (role, self._index, shape)

    def _field_list(self, role, shape):
        """返回 (基础字段, 高级字段)；元素是 (键, 名, 单位, 最小, 最大, 说明)。"""
        if role != "fuselage":
            basic = []
            for f, cn, unit, lo, hi, desc in WING_SECTION_FIELDS:
                # 第 2 段起没有独立根弦（交界弦长 = 上一段梢弦）
                if f == "root_chord" and self._index >= 2:
                    continue
                basic.append((f, cn, unit, lo, hi, desc))
            return basic, []
        basic, advanced = [], []
        for f, cn, unit, lo, hi, desc in FUSELAGE_COMMON_FIELDS:
            item = (f, cn, unit, lo, hi, desc)
            (advanced if f in FUSELAGE_ADVANCED else basic).append(item)
        for f, cn, unit, lo, hi, desc, adv in shape_fields(shape):
            item = (f, cn, unit, lo, hi, desc)
            (advanced if adv else basic).append(item)
        return basic, advanced

    def _add_field(self, lay, f, cn, unit, lo, hi, desc, params=None):
        full = "sec%d_%s" % (self._index, f)
        val = (params or {}).get(full)
        if val is None:
            # 缺值说明该形状还没切过来（或老算例没这个键），不画空行
            return
        row = _FieldRow(cn, desc, unit)
        is_int = f in _INT_FIELDS
        ed = SliderField(lo, hi, val,
                         decimals=0 if is_int else (2 if hi - lo < 5 else 1),
                         step=1.0 if is_int else (0.05 if hi - lo < 5 else 0.1),
                         unit=unit, is_int=is_int)
        ed.setToolTip("%s\n范围：%s ~ %s%s" % (desc, lo, hi,
                                             (" " + unit) if unit else ""))
        ed.valueChanged.connect(lambda v, k=full: self._on_edit(k, v))
        ed.sliderReleased.connect(lambda v, k=full: self._on_edit(k, v))
        row.set_control(ed)
        lay.addWidget(row)
        self._editors[full] = ed

    # ---------- 类型 ----------

    @staticmethod
    def _type_key(role, index):
        return "sec%d_%s" % (index, "airfoil" if role != "fuselage" else "shape")

    @staticmethod
    def _type_choices(role):
        if role == "fuselage":
            return list(FUSELAGE_SECTION_SHAPES)
        return list(WING_SECTION_AIRFOILS)

    @staticmethod
    def _type_hint(role, cur):
        if role == "fuselage":
            return {
                "点": "「点」截面没有尺寸参数，机身在这里收成一个尖点。",
                "圆": "「圆」只有一个直径参数。",
                "椭圆": "「椭圆」用宽和高两个参数。",
                "超椭圆": "「超椭圆」比椭圆多两个指数（M/N）：2=椭圆，越大越方。",
                "圆角矩形": "「圆角矩形」有宽、高与圆角半径；四角可单独设，见高级参数。",
            }.get(cur or "椭圆", "")
        return "这里是「%s」翼型。改成别的翼型后，下面只显示该翼型真正有的参数。" % (
            cur or "NACA 2412")

    def _on_type(self, text):
        if self._updating or not self._comp:
            return
        self.type_hint.setText(self._type_hint(self._comp["role"], text))
        self._on_edit(self._type_key(self._comp["role"], self._index), text)
        # 形状变了，字段集也跟着变：先本地按新形状重画。
        # （缺的参数由命令层补齐，回填后 sync_values 会再校一次）
        if self._comp["role"] == "fuselage":
            self._reload()
            # 关键：本地这次重画用的是**旧参数**（新形状的字段还没被命令层补出来）。
            # 把指纹清掉，等命令回填后 sync_values 会再重画一次，
            # 否则指纹已等于新形状、sync 判定"没变"，字段就永远缺着。
            self._shape_sig = None

    # ---------- 编辑 ----------

    def _on_count(self, v):
        if self._updating or not self._comp:
            return
        self._on_edit("sec_count", int(v))

    def _on_edit(self, key, value):
        if self._updating or not self._comp:
            return
        self.paramChanged.emit(key, value)

    def _act(self, action):
        if not self._comp:
            return
        if action == "insert":
            self.action.emit("insert", self._comp["id"], {"after": self._index})
        elif action == "remove":
            self.action.emit("remove", self._comp["id"], {"index": self._index})
        elif action == "copy":
            self.action.emit("copy", self._comp["id"], {"index": self._index})

    def sync_values(self, comp):
        """命令回成功后刷新读数（结构没变就不重建控件）。"""
        if not comp:
            return
        self._comp = comp
        n = self._count(comp)
        if n != len(self._tabs):
            self._rebuild_tabs(n)
            self._index = max(1, min(self._index, n))
        params = comp.get("params") or {}
        shape = params.get(self._type_key(comp["role"], self._index))
        # 形状变了 → 字段集整个换一套，必须重建
        if getattr(self, "_shape_sig", None) != (comp["role"], self._index, shape):
            self._reload()
            return
        self._updating = True
        try:
            self.fld_count.setValue(n, silent=True)
            for key, ed in self._editors.items():
                v = params.get(key)
                if v is None:
                    continue
                if ed.value() != v:
                    ed.setValue(v)
        finally:
            self._updating = False


class _FieldRow(QWidget):
    """截面参数的一行：名称 + 说明 / 滑块 + 数值框。"""

    def __init__(self, name, desc, unit=""):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.label = QLabel(name)
        head.addWidget(self.label)
        self.desc = ElidedLabel(desc)
        self.desc.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        head.addWidget(self.desc, 1)
        lay.addLayout(head)

        self.control = QWidget()
        self.control_lay = QHBoxLayout(self.control)
        self.control_lay.setContentsMargins(0, 0, 0, 0)
        self.control_lay.setSpacing(8)
        lay.addWidget(self.control)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.apply_theme()

    def apply_theme(self):
        """内联样式不会被 QSS 覆盖，切主题时必须自己重设。"""
        self.label.setStyleSheet(
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;")
        self.desc.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")

    def set_control(self, widget):
        self.control_lay.addWidget(widget)
