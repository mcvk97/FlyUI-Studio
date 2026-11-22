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

from PySide6.QtCore import QRegularExpression, Qt, Signal
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from core.model.case import (FUSELAGE_COMMON_FIELDS, FUSELAGE_SECTION_SHAPES,
                             SEG_COUNT_SPEC, WING_SECTION_AIRFOILS,
                             WING_SECTION_FIELDS, section_count, shape_fields)
from host import theme
from host.widgets import (ElidedLabel, FlowLayout, NoWheelComboBox,
                          NumericField)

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

        # --- 标题 ---
        # 2026-11-22 用户要求取消「中间截面 [N] 个」这个参数框：截面数是
        # 「＋新增截面 / ×删除截面」的自然结果（翼面一直是这么做的），
        # 再摆一个数字框既重复、又会让人以为它能单独设定数量，
        # 还会和按钮的下限打架。共几个截面写在下面 meta 行里。
        self.title = QLabel("截面编辑")
        lay.addWidget(self.title)

        # --- 标签页：0 1 2 …（按宽度自动换行，见 FlowLayout 说明） ---
        self.tabs_row = FlowLayout(hspacing=4, vspacing=4)
        lay.addLayout(self.tabs_row)
        self._tabs = []

        # --- 编号说明：页签上只有数字，含义写在这一行 ---
        self.lbl_legend = QLabel("")
        self.lbl_legend.setWordWrap(True)
        lay.addWidget(self.lbl_legend)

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
        self.btn_add.setToolTip(
            "在当前段之后插入一个截面：机翼会因此多分成一段（每段可单独设参数）")
        self.btn_add.clicked.connect(lambda: self._act("insert"))
        self.btn_del = QToolButton()
        self.btn_del.setText("× 删除截面")
        self.btn_del.setToolTip("删除本截面（至少保留 1 个）")
        self.btn_del.clicked.connect(lambda: self._act("remove"))
        for b in (self.btn_add, self.btn_del):
            b.setAutoRaise(True)
            b.setCursor(Qt.PointingHandCursor)
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)

        # 复制/粘贴单独一行：这两个是"取"和"写"两步，不能合成一个按钮。
        # 原来只有一个「复制设置」，点一下就把当前截面套到**其余全部**截面
        # （model.copySection 的 targets 默认留空 = 全量），属于误伤式操作。
        bar2 = QHBoxLayout()
        bar2.setContentsMargins(0, 0, 0, 0)
        bar2.setSpacing(6)
        self.btn_copy = QToolButton()
        self.btn_copy.setText("⧉ 复制设置")
        self.btn_copy.setToolTip("只把本截面的设置放进剪贴板，不改模型")
        self.btn_copy.clicked.connect(lambda: self._act("copy"))
        self.btn_paste = QToolButton()
        self.btn_paste.setText("⎘ 粘贴设置")
        self.btn_paste.setToolTip("把剪贴板里的设置写到**当前这一个截面**，其它截面不动")
        self.btn_paste.setEnabled(False)
        self.btn_paste.clicked.connect(lambda: self._act("paste"))
        for b in (self.btn_copy, self.btn_paste):
            b.setAutoRaise(True)
            b.setCursor(Qt.PointingHandCursor)
            bar2.addWidget(b)
        bar2.addStretch(1)
        lay.addLayout(bar2)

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
        self.meta.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        # 这行是"0 = 机头端 / 5 = 机尾端"的解释，属于要读懂的说明，不是角标
        self.lbl_legend.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['DESC']}px;")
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
            f"padding:2px 4px;font-size:{theme.FONT_SIZES['DESC']}px;"
            f"min-width:22px;}}"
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
        """当前部件有几个中间截面（机身）/ 几段（翼面）。

        口径直接取内核的 `section_count`（含上下限夹取），不在界面里另写一套。
        这里原来是 `max(1, ...)`：机身下限放开到 0 之后，面板仍把 0 当成 1，
        删空后页签还显示 3 个、和算例对不上（2026-11-22 实测）。
        """
        role = (comp or {}).get("role")
        if role not in SEG_COUNT_SPEC:
            return 1
        return section_count(role, comp.get("params") or {})

    def _rebuild_tabs(self, n):
        """页签：机身按「截面 0 = 机头 … 截面 n+1 = 机尾」连续编号；翼面按段号。

        机头/机尾用**逻辑索引 0 与 n+1**，参数键沿用 sec0_*/sec{n+1}_*——
        这样校验、touched 标记、存档清理都不用新增机制（2026-11-08）。

        页签上只写数字（2026-11-14 用户要求把「机头」改成「截面 0」）：
        13 个页签要写「截面 n」根本排不下，左栏 218 px 里只会被压成省略号，
        反而看不出到底有几个截面。数字 + 下面一行图例，数量一眼能数。
        """
        while self.tabs_row.count():
            item = self.tabs_row.takeAt(0)
            w = item.widget()
            if w is not None:
                # deleteLater 只是**延后释放**：对象要等到事件循环处理
                # DeferredDelete 才真正消失，而 Qt 的 processEvents() 默认
                # 不处理它 —— 结果就是旧控件一直挂在父控件上、停在原位，
                # 新参数块叠上去后看起来像"两套控件重叠"（2026-11-08 实测：
                # 机身切到机翼后，面板里同时存在两套截面编辑器按钮）。
                # 先 hide + 脱离父控件，界面立刻干净；deleteLater 照旧负责释放。
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._tabs, self._tab_index = [], []
        role = (self._comp or {}).get("role")
        is_fus = role == "fuselage"
        seq = ([0] + list(range(1, n + 1)) + [n + 1]) if is_fus else list(range(1, n + 1))
        for k in seq:
            if is_fus and k == 0:
                tip = "截面 0 · 机头端截面（默认「点」= 尖头）"
            elif is_fus and k == n + 1:
                tip = "截面 %d · 机尾端截面（默认「点」= 尖头）" % k
            elif is_fus:
                tip = "截面 %d / 共 %d 个截面（0 = 机头，%d = 机尾）" % (k, n + 2, n + 1)
            else:
                tip = "第 %d 段 / 共 %d 段（截面 %d → %d）" % (k, n, k, k + 1)
            b = QToolButton()
            b.setText(str(k))
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(26)
            b.setMinimumWidth(26)
            b.clicked.connect(lambda _c=False, idx=k: self._select(idx))
            self._style_tab(b)
            self.tabs_row.addWidget(b)
            self._tabs.append(b)
            self._tab_index.append(k)
        self.lbl_legend.setText(
            "0 = 机头端 · %d = 机尾端 · 中间 %d 个截面" % (n + 1, n) if is_fus
            else "数字 = 第几段（共 %d 段，%d 个截面）" % (n, n + 1))

    def _select(self, index):
        self._index = index
        self._reload()
        n = self._count(self._comp) if self._comp else 1
        # 机头/机尾没有"第几个截面"的高亮位置，发 -1 让主窗口清掉截面环
        self.focusSection.emit(index - 1 if 1 <= index <= n else -1)

    def _clear_lay(self, lay):
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                # deleteLater 只是**延后释放**：对象要等到事件循环处理
                # DeferredDelete 才真正消失，而 Qt 的 processEvents() 默认
                # 不处理它 —— 结果就是旧控件一直挂在父控件上、停在原位，
                # 新参数块叠上去后看起来像"两套控件重叠"（2026-11-08 实测：
                # 机身切到机翼后，面板里同时存在两套截面编辑器按钮）。
                # 先 hide + 脱离父控件，界面立刻干净；deleteLater 照旧负责释放。
                w.hide()
                w.setParent(None)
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

        # 截面数变了以后旧的"机尾"索引可能越界，统一归到 n+1
        if self._index > n:
            self._index = n + 1
        for i, b in enumerate(self._tabs):
            b.setChecked(getattr(self, "_tab_index", [])[i] == self._index)

        # 标题行已不再挂数量框（2026-11-22）：截面数归「＋新增 / ×删除」管。
        # 翼面与机身口径一致，不再有"这个数字只对机身显示"的分支。

        if role == "fuselage":
            # 编号口径（2026-11-14 用户要求）：「机头」改叫「截面 0」，机尾是「截面 n+1」，
            # 与 OpenVSP 的 Section 列表一一对得上，数一遍就知道缺没缺。
            if self._index == 0:
                self.meta.setText("截面 0 · 机头端（默认「点」= 尖头）")
            elif self._index == n + 1:
                self.meta.setText("截面 %d · 机尾端（默认「点」= 尖头）" % (n + 1))
            else:
                self.meta.setText("截面 %d / 共 %d 个（中间 %d 个）"
                                  % (self._index, n + 2, n))
        else:
            if n == 1:
                self.meta.setText("第 1 段 · 根部截面 → 梢部截面（中间不插截面）")
            else:
                self.meta.setText("第 %d 段 / 共 %d 段 · 截面 %d → %d"
                                  % (self._index, n, self._index, self._index + 1))

        # 增删按钮跟着数量变灰：删到下限时不必点了才知道"没得删"。
        # 机身下限是 0（只剩机头/机尾），翼面是 1 段（根+梢）。
        spec = SEG_COUNT_SPEC.get(role)
        if spec is not None:
            at_lo = n <= spec.lo
            at_hi = n >= spec.hi
            self.btn_del.setEnabled(not at_lo)
            self.btn_add.setEnabled(not at_hi)
            self.btn_del.setToolTip(
                ("只剩机头与机尾两个截面，没有中间截面可删了"
                 if role == "fuselage" else "至少要留 1 段，不能再删")
                if at_lo else "删除本截面")
            self.btn_add.setToolTip(
                ("已达上限 %d 个截面" % spec.hi) if at_hi else
                "在当前段之后插入一个截面：机翼会因此多分成一段"
                "（每段可单独设参数）")

        # 形状下拉（翼面是翼型）
        choices = self._type_choices(role)
        shape = params.get(self._type_key(role, self._index))
        self._updating = True
        try:
            self.type_combo.clear()
            for c in choices:
                self.type_combo.addItem(c)
            # 翼型允许**任意 NACA 四位**（2026-11-14 用户要求）：真实模型的
            # 翼型（0018/0010/2412…）远超预设，纯下拉会把它们替换成最近的预设。
            # 机身截面形状仍走下拉（形状是内核枚举，不能自由输入）。
            free = role != "fuselage"
            self.type_combo.setEditable(free)
            if free:
                self.type_combo.setInsertPolicy(NoWheelComboBox.NoInsert)
                if not getattr(self, "_type_validator", None):
                    self._type_validator = QRegularExpressionValidator(
                        QRegularExpression(
                            r"(?:NACA\s*)?\d{0,4}",
                            QRegularExpression.CaseInsensitiveOption),
                        self.type_combo)
                    self.type_combo.setValidator(self._type_validator)
            if shape:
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
        # 端截面的 X 位置是派生量（不存进 params），这里补一个只读展示值，
        # 让「所有截面都有 x/y/z」在界面上成立
        view_params = params
        if role == "fuselage" and (self._index == 0 or self._index > n):
            view_params = dict(params)
            view_params["sec%d_xloc" % self._index] = (
                0.0 if self._index == 0 else 1.0)
        for item in basic:
            self._add_field(self.fields_lay, *item, params=view_params)
        for item in advanced:
            self._add_field(self.adv_lay, *item, params=view_params)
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
        # 机头/机尾：X 只读展示，Y/Z 可调（2026-11-22 用户要求"所有截面都要有 x、y、z"）。
        # X 给不了可编辑——OpenVSP 里端截面的 XLocPercent 是派生量（机头恒 0、
        # 机尾恒 100%，写了会被直接抹回，实测），硬做成可编辑只会让用户以为坏了。
        n = self._count(self._comp) if self._comp else 1
        is_cap = self._index == 0 or self._index > n
        if is_cap:
            basic.append(("xloc", "X 轴位置（占机身长）", "", 0.0, 1.0,
                          "机头端固定 0、机尾端固定 1：端截面的 X 由机身首尾决定"))
            for f, cn, unit, lo, hi, desc in FUSELAGE_COMMON_FIELDS:
                if f in ("yoff", "zoff"):
                    basic.append((f, cn, unit, lo, hi, desc))
        else:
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
        # 端截面的 X 是派生量：只展示、不可改（2026-11-22）
        readonly = bool(
            f == "xloc" and self._comp and self._comp.get("role") == "fuselage"
            and (self._index == 0 or self._index > self._count(self._comp)))
        row = _FieldRow(cn, desc, unit)
        is_int = f in _INT_FIELDS
        # 截面字段**不用滑块**（2026-11-08 用户要求）：一个截面动辄七八个字段，
        # 每条都带滑块会把面板拉成两屏，而且截面值多是精确数值不是"拖着手感调"。
        # 只留数字框 + 左右步进箭头。
        ed = NumericField(lo, hi, val,
                          decimals=0 if is_int else (2 if hi - lo < 5 else 1),
                          step=1.0 if is_int else (0.05 if hi - lo < 5 else 0.1),
                          unit=unit, is_int=is_int)
        if readonly:
            # 不给信号：端截面的 X 写不进 OpenVSP，连上只会产生"改了又弹回去"
            ed.setEnabled(False)
            ed.setToolTip(
                "机头端固定 0、机尾端固定 1。\n"
                "OpenVSP 里端截面的 X 由机身首尾决定，不能单独移动。\n"
                "要改机身长度请用「机身长度」；要整体前后移动请用「X 位置」。")
        else:
            ed.setToolTip("%s\n范围：%s ~ %s%s" % (desc, lo, hi,
                                                 (" " + unit) if unit else ""))
            ed.valueChanged.connect(lambda v, k=full: self._on_edit(k, v))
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
        if self._comp["role"] != "fuselage":
            # 可编辑翼型：**凑满四位**才提交。"N"、"NA"、"NACA 00" 这些半成品
            # 送进命令层会直接被拒，界面还会弹一串错。
            import re as _re
            if not _re.match(r"^\s*(?:NACA\s*)?\d{4}\s*$", str(text), _re.I):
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
        elif action in ("copy", "paste"):
            self.action.emit(action, self._comp["id"], {"index": self._index})

    def set_paste_enabled(self, on):
        """剪贴板里有没有内容 —— 没有就禁用「粘贴设置」，省得点了报错。"""
        if hasattr(self, "btn_paste"):
            self.btn_paste.setEnabled(bool(on))

    def sync_values(self, comp):
        """命令回成功后刷新读数（结构没变就不重建控件）。"""
        if not comp:
            return
        self._comp = comp
        n = self._count(comp)
        # 机身的页签是「机头 + n 个截面 + 机尾」共 n+2 个，不能拿 n 直接比，
        # 否则每次 sync 都会误判"页签数变了"，把机头(0)/机尾(n+1)夹回中间截面
        expected_tabs = n + 2 if comp.get("role") == "fuselage" else n
        if expected_tabs != len(self._tabs):
            self._rebuild_tabs(n)
            if comp.get("role") == "fuselage" and self._index in (0, n + 1):
                pass                     # 机头/机尾索引固定，不参与夹取
            else:
                self._index = max(1, min(self._index, n))
        params = comp.get("params") or {}
        shape = params.get(self._type_key(comp["role"], self._index))
        # 形状变了 → 字段集整个换一套，必须重建
        if getattr(self, "_shape_sig", None) != (comp["role"], self._index, shape):
            self._reload()
            return
        self._updating = True
        try:
            for key, ed in self._editors.items():
                v = params.get(key)
                if v is None:
                    continue
                if ed.value() != v:
                    ed.setValue(v)
        finally:
            self._updating = False


class _FieldRow(QWidget):
    """截面参数的一行：名称 + 说明 / 数值框（带步进箭头，不带滑块）。"""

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
