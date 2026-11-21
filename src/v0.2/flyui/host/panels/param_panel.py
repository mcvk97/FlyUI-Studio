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
  **2026-11-07 起整块搬到「报告 → 质量属性」页**（见 panels/mass_panel.py）：
  它回答的是"多重、重心在哪"，属于报告结论，不该夹在几何参数中间。

界面重做（本轮）：
- **行式布局**（借鉴 vsp-copilot）：每行两段——上面是"参数名 + 说明"，
  下面是"滑块 + 数字框"。原来是把参数名放左边、数字框放右边，
  一行只装得下一个参数，12 个参数要滚两屏；现在一行还是只装一个参数，
  但名字和说明在同一行、控件在下一行，字号也能放大——原来 11px 的说明
  和 13px 的标题挤在一起，分不清哪个是能改的、哪个是解释。
- **字号走语义层级**（theme.FONT_SIZES）：标题 16 / 小节 14 / 正文 13 /
  说明 12 / 角标 11。原来散着写 11px、12px、13px，同级参数字号不一致。
- **截面编辑**：逐站位/逐段单独一个分区，带 #0/#1 标签页，
  参数只作用在当前站位。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRegularExpression, Qt, Signal
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from core.model.case import POSITION_KEYS, is_section_group
from host import theme
from host.panels.section_panel import ROLE_FIELDS, SectionEditor
from host.widgets import ElidedLabel, NoWheelComboBox, NumericField, SliderField


class ParamRow(QWidget):
    """一行参数：上=名称+说明，下=滑块+数字框（或下拉框）。

    名称与说明同行、左右分布：说明文字是"这个参数是干什么的"，
    放在名字右边一眼就能读到；控件另起一行，给滑块留出横向空间。
    """

    def __init__(self, name, desc, unit="", parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.label = QLabel(name)
        self.label.setStyleSheet(
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;")
        head.addWidget(self.label)

        self.desc = ElidedLabel(desc)
        self.desc.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.desc.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        head.addWidget(self.desc, 1)

        # 单位单独一个标签、固定在最右（2026-11-20）：
        # 原来把"单位 m"拼在说明文字末尾，说明一长就被省略号吃掉——
        # 用户看到"单位 …"，读不出这个数是米还是度。单位只有一两个字，
        # 独占一小格比跟着说明滚动可靠得多。
        self.unit = QLabel("")
        self.unit.setFixedWidth(34)
        self.unit.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        head.addWidget(self.unit)
        lay.addLayout(head)

        self.set_unit(unit)
        self.control = QWidget()
        self.control_lay = QHBoxLayout(self.control)
        self.control_lay.setContentsMargins(0, 0, 0, 0)
        self.control_lay.setSpacing(8)
        lay.addWidget(self.control)

    def set_control(self, widget):
        """把控件放进第二行。"""
        while self.control_lay.count():
            item = self.control_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
        self.control_lay.addWidget(widget)

    def set_unit(self, text):
        """单位：「m」「deg」「片」这些。空单位（类别型参数）不占视觉重量。"""
        self.unit.setText(text or "")
        self.unit.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")

    def set_desc(self, text):
        self.desc.setText(text)

    def mark_invalid(self, on=True):
        color = theme.ERR if on else theme.TEXT
        self.label.setStyleSheet(
            f"color:{color};font-size:{theme.FONT_SIZES['BODY']}px;")

    def apply_theme(self):
        self.label.setStyleSheet(
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;")
        self.desc.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")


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
        self.btn.setObjectName("groupHead")
        self.btn.clicked.connect(self._toggle)
        lay.addWidget(self.btn)

        self.body = QWidget()
        self.form = QVBoxLayout(self.body)
        self.form.setContentsMargins(8, 2, 4, 8)
        self.form.setSpacing(8)
        self.body.setVisible(not collapsed)
        lay.addWidget(self.body)
        self.apply_theme()

    def _toggle(self):
        on = self.btn.isChecked()
        self.body.setVisible(on)
        self.btn.setText(("▾ " if on else "▸ ") + self._title)

    def add_row(self, row):
        self.form.addWidget(row)

    def apply_theme(self):
        # 标题样式由 QSS（#groupHead）统一管，这里只管悬停时的文字色
        self.btn.setStyleSheet(
            "QToolButton{border:none;border-left:3px solid transparent;"
            "padding:6px 2px 6px 7px;text-align:left;font-weight:600;"
            f"font-size:{theme.FONT_SIZES['HEAD']}px;color:{theme.TEXT};}}"
            f"QToolButton:hover{{color:{theme.ACCENT_TEXT};}}")


def _slider_span(lo, hi, value):
    """滑块占用的那一段量程（软量程）。

    为什么要分两套：`SliderField` 把量程线性映射到 1000 格，而滑块在界面上
    只有一百来像素。机长 1~60 m 这种量程，一像素就是 0.4 m——用户想微调
    0.1 m 完全做不到。这里只把**当前值附近**的一段交给滑块，数字框仍是全量程。
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = (float(lo) + float(hi)) / 2.0
    lo, hi = float(lo), float(hi)
    if hi - lo < 1e-9:
        return lo, hi
    # 三段取大：当前值的 ±30%（大参数才有意义）、全量程的 10%（小参数兜底）、
    # 再留 8 个步进的余量。最后夹到半量程，别超过硬范围。
    rng = hi - lo
    half = max(abs(v) * 0.3, rng * 0.10, 8 * 0.1)
    half = min(half, rng / 2.0)
    return max(lo, v - half), min(hi, v + half)


class ParamPanel(QWidget):
    paramChanged = Signal(str, str, object)      # comp_id, key, value
    sectionCommand = Signal(str, str, object)    # action, cid, payload
    sectionFocus = Signal(str, int)              # comp_id, 截面序号（0 起）

    def __init__(self, parent=None):
        super().__init__(parent)
        self._comp = None
        self._marks = {}
        self._editors = {}
        self._rows = {}
        self._groups = {}
        self._dirty_guard = False
        self._updating = False
        self._sig = None            # 当前面板的结构指纹（变了才重建控件）
        self._sec_index = 0         # 截面编辑当前选中的站位/段号
        # 位置口径：{部件 id: "abs" | "rel"}。用户确认用下拉切换，不同时占位。
        # rel 只对"有父件"的部件开放——同级部件之间不存在相对关系。
        self._pos_mode = {}
        self._pos_shift = {}        # key -> (绝对 - 相对)，把输入值换算回绝对

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)

        self.title = QLabel("未选择部件")
        self.hint = QLabel("在左侧部件树中选择一个部件")
        outer.addWidget(self.title)
        outer.addWidget(self.hint)

        self.line = QFrame()
        self.line.setFrameShape(QFrame.HLine)
        outer.addWidget(self.line)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        # **禁止横向滚动**（用户 2026-11-14）：右栏只有 ~270 px，一旦出现横向滚动条，
        # 用户会以为要左右拖着看参数，而不是把栏拖宽。内容一律按宽度自适应、
        # 超长文字用省略号（ElidedLabel），宁可行高变化也不横向滑动。
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.host = QWidget()
        # Ignored：让宿主永远接受"比 sizeHint 更窄"的宽度，否则某个子控件
        # 的最小宽度会把整页顶宽，横向滚动条就又会冒出来
        self.host.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.host_lay = QVBoxLayout(self.host)
        self.host_lay.setContentsMargins(0, 2, 4, 2)
        self.host_lay.setSpacing(10)
        scroll.setWidget(self.host)
        outer.addWidget(scroll, 1)

        # 影响提示：固定一行，聚焦哪个参数就显示哪个的说明
        self.impact = QLabel("")
        self.impact.setWordWrap(True)
        self.impact.setMinimumHeight(30)
        self.impact.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        outer.addWidget(self.impact)
        self.apply_theme()

    # ---------- 主题 ----------

    def apply_theme(self):
        self.title.setStyleSheet(
            f"font-weight:600;font-size:{theme.FONT_SIZES['TITLE']}px;")
        self.hint.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.line.setStyleSheet(f"color:{theme.LINE};")
        self.impact.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;"
            f"background:{theme.BG2};"
            f"border:1px solid {theme.LINE};border-radius:4px;padding:5px 7px;")
        for g in self._groups.values():
            g.apply_theme()
        for r in self._rows.values():
            r.apply_theme()
        if getattr(self, "_sec_editor", None):
            self._sec_editor.apply_theme()

    # ---------- 填充 ----------

    def show_component(self, comp, marks=None):
        """comp 为 model.state 的一个条目（含 params_cn 与 mass）。

        marks: {参数 key: (severity, 说明)} —— 组合校验命中的参数，
        用来把"平尾力臂太大"这类提示落到具体那一行上。
        """
        self._comp = comp
        self._marks = marks or {}
        self._clear()
        if not comp:
            self._sig = None
            self.title.setText("未选择部件")
            self.hint.setText("在左侧部件树中选择一个部件")
            self.impact.setText("")
            return
        self.title.setText(comp["name"])
        n_mark = len(self._marks)
        mtext = f" · 提示 {n_mark} 项" if n_mark else ""
        self.hint.setText(f"{comp['label']} · 参数 {len(comp['params'])} 项{mtext}")

        # **总体参数在上、截面设置在下**（2026-11-07 用户要求）。
        # 阅读顺序 = 设计顺序：先定整机/整体尺寸，再进到某一个截面的细节。
        # 反过来时，用户一打开面板先看到"第1段展长"这种最细的字段，
        # 反而看不见"翼展/机长"这些决定构型的量。
        self._build_groups(comp)
        self._build_section(comp)
        self.host_lay.addStretch(1)
        self._sig = self._signature(comp)

        if self._marks:
            sev, first = next(iter(self._marks.values()))
            self.impact.setText(f"{'⚠' if sev == 'warn' else '✕'} {first}")
            self.impact.setStyleSheet(self._impact_style(sev))
        else:
            self.impact.setText("")

    def _impact_style(self, severity=None):
        if severity == "warn":
            fg, bg = theme.WARN, theme.WARN_BG
        elif severity == "error":
            fg, bg = theme.ERR, theme.ERR_BG
        else:
            fg, bg = theme.TEXT_DIM, theme.BG2
        return (f"color:{fg};font-size:{theme.FONT_SIZES['DESC']}px;background:{bg};"
                f"border:1px solid {fg}55;border-radius:4px;padding:5px 7px;")

    def _build_groups(self, comp):
        """按分组铺开参数。

        **逐站位/逐段的参数不进这里**——它们由「截面编辑」分区单独呈现
        （一次只看一个截面，带 #0/#1 标签页）。否则 3 个站位 × 4 个字段
        会和整体参数混在一起，用户分不清哪个是"整机的"、哪个是"这一截的"。
        """
        order = []
        buckets = {}
        for spec in comp["params_cn"]:
            g = spec.get("group") or "基本"
            # 截面数（sec_count）不在这里出现——它就在「截面编辑」区标题行上，
            # 与截面列表放一起（改数量要立刻看到列表变化）。
            if spec.get("key") == "sec_count":
                continue
            # 逐截面/逐段的分组名形如"第1截面""第2段"，交给下方「截面编辑」区。
            # 这里必须用正则精确匹配：原来的写法是
            #   g[1:].rstrip("站位段").isdigit()
            # 术语改成"第1截面"之后，rstrip 只削"站位段"三个字，削不掉"面"，
            # 判定失败 → 逐截面参数又冒出来一遍（与截面编辑区完全重复）。
            if is_section_group(g):
                continue
            if g not in buckets:
                buckets[g] = []
                order.append(g)
            buckets[g].append(spec)
        # 关键参数（≤6 个）置顶：载荷类参数比分段数更常改
        # 分组顺序固定（用户要求"位置 → 总体参数 → 截面编辑"）：
        # 先定"在哪"，再定"多大"，最后才进截面细节。
        prio = {"位置": 0, "总体参数": 1}
        order.sort(key=lambda g: prio.get(g, 2))
        key_first = {"main_wing": ("span", "root_chord", "sweep", "x_pos"),
                     "htail": ("span", "x_pos", "incidence"),
                     "vtail": ("height", "x_pos"),
                     "fuselage": ("length",),
                     "pod": ("length", "max_diameter", "y_pos")}.get(comp["role"], ())

        # ---- 位置口径：绝对 / 相对父件（用户确认用下拉切换，不同时占位）----
        rel = comp.get("rel_pos")
        has_parent = bool(comp.get("parent")) and rel is not None
        cid = comp["id"]
        mode = self._pos_mode.get(cid, "abs") if has_parent else "abs"
        self._pos_mode[cid] = mode
        self._pos_shift = {}
        if mode == "rel" and rel:
            for i, k in enumerate(POSITION_KEYS):
                cur = comp["params"].get(k)
                if isinstance(cur, (int, float)):
                    # 存"绝对 - 相对"当偏移量：用户改相对值时加上它即得绝对坐标，
                    # 不用再去查父件参考点，也不会因为父件同时被改而错位。
                    self._pos_shift[k] = float(cur) - float(rel[i])

        for gname in order:
            rows = buckets[gname]
            rows.sort(key=lambda s: (0 if s["key"] in key_first else 1))
            grp = _Group(gname)
            pos_row_done = False
            for spec in rows:
                key = spec["key"]
                val = comp["params"].get(key)
                # 口径下拉要落在**这一组里第一个位置参数之前**。
                # 不能写死 x_pos：短舱/螺旋桨的 y_pos 是"关键参数"会被排到最前，
                # 写死的话下拉会插在 y_pos 和 x_pos 之间，把三个坐标劈成两半。
                if has_parent and key in POSITION_KEYS and not pos_row_done:
                    self._add_pos_mode_row(grp, cid, mode, comp)
                    pos_row_done = True
                if mode == "rel" and key in self._pos_shift:
                    val = rel[POSITION_KEYS.index(key)]
                    spec = dict(spec)
                    spec["cn"] = spec["cn"] + "（相对父件）"
                self._add_row(grp, spec, val)
            self.host_lay.addWidget(grp)
            self._groups[gname] = grp

    def _add_pos_mode_row(self, grp, cid, mode, comp):
        """位置口径下拉：绝对（相对机头）/ 相对（相对父件自身原点）。"""
        pname = comp.get("parent_name") or "父件"
        row = ParamRow("位置口径",
                       "绝对=坐标轴下的坐标（X 沿机身、Y 横向、Z 向上）；相对=从%s的自身原点量，父件移动时跟着走" % pname)
        ed = NoWheelComboBox()
        ed.addItems(["绝对位置（模型坐标）", "相对位置（相对%s）" % pname])
        ed.setCurrentIndex(0 if mode == "abs" else 1)
        ed.setToolTip("同级部件之间没有相对关系；只有父-子之间才有相对位置。")
        ed.currentIndexChanged.connect(
            lambda i, c=cid: self._set_pos_mode(c, "abs" if i == 0 else "rel"))
        ed.setProperty("flyui_impact", "绝对与相对只是同一组坐标的两种读法；"
                                       "改相对位置会换算成绝对坐标写进模型")
        ed.installEventFilter(self)
        row.set_control(ed)
        grp.add_row(row)

    def _set_pos_mode(self, cid, mode):
        if self._pos_mode.get(cid) == mode:
            return
        self._pos_mode[cid] = mode
        if self._comp:
            # 整块重画：三行位置参数的名称/取值都要换口径
            self.show_component(self._comp, self._marks)

    def _build_section(self, comp):
        """截面编辑分区（逐站位 / 逐段）。

        放在整体参数**之后**：整体参数是上游（改它会重置所有截面的建议值），
        截面编辑是最精细的一层，从上往下读正好是"由粗到细"。
        """
        role = comp["role"]
        if role not in ROLE_FIELDS:
            self._sec_editor = None
            return
        grp = _Group("截面编辑")
        self._sec_editor = SectionEditor()
        self._sec_editor.paramChanged.connect(self._on_edit)
        self._sec_editor.action.connect(self._on_section_action)
        self._sec_editor.focusSection.connect(self._on_section_focus)
        self._sec_editor.show_component(comp)
        grp.add_row(self._sec_editor)
        self.host_lay.addWidget(grp)
        self._groups["截面编辑"] = grp

    def _on_section_action(self, action, cid, payload):
        """截面编辑区的增删复制 → 交给主窗口发命令。"""
        self.sectionCommand.emit(action, cid, payload)

    def _on_section_focus(self, index):
        """切了截面 → 主窗口据此在 3D 里高亮该截面。"""
        if self._comp:
            self.sectionFocus.emit(self._comp["id"], index)

    def _clear(self):
        while self.host_lay.count():
            item = self.host_lay.takeAt(0)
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
        self._editors.clear()
        self._rows.clear()
        self._groups.clear()
        self._sec_editor = None

    def _add_row(self, grp, spec, value):
        key, cn, unit = spec["key"], spec["cn"], spec["unit"]
        lo, hi, desc = spec["min"], spec["max"], spec["desc"]
        impact = spec.get("impact") or ""
        mark = self._marks.get(key)

        # 说明文字只放"这个参数是干什么的"；单位单独占最右一小格
        # （拼在说明末尾会被省略号吃掉，2026-11-20 修）
        desc_text = desc or ""

        row = ParamRow(("⚠ " if mark else "") + cn, desc_text, unit)
        row.setToolTip("\n".join(x for x in (desc, impact) if x))
        if mark:
            row.mark_invalid(True)

        if spec.get("kind") == "choice":
            ed = NoWheelComboBox()
            ed.addItems(spec.get("choices") or [])
            cur = value if value in (spec.get("choices") or []) else spec["default"]
            if spec.get("free"):
                # 自由项（翼型）：预设之外还要能手输 NACA 四位。
                # 提交时机要小心：每敲一个字符都提交会把 "N"、"NA" 这类半成品
                # 送进代理层，报一串错。所以只在**凑满四位数字**时提交一次，
                # 再加上失焦与选中项两种兜底。
                ed.setEditable(True)
                ed.setInsertPolicy(QComboBox.NoInsert)
                ed.setValidator(QRegularExpressionValidator(
                    QRegularExpression(r"(?:NACA\s*)?\d{0,4}",
                                       QRegularExpression.CaseInsensitiveOption), ed))
                full = QRegularExpression(r"^\s*(?:NACA\s*)?\d{4}\s*$",
                                          QRegularExpression.CaseInsensitiveOption)
                # 现有值不在预设里（模板带进来的 0018 之类）也要显示出来
                if value:
                    ed.setCurrentText(str(value))
                ed.currentTextChanged.connect(
                    lambda v, k=key, re=full: self._on_edit(k, v)
                    if re.match(v).hasMatch() else None)
                ed.activated.connect(lambda _i, k=key, w=ed: self._on_edit(
                    k, w.currentText()))
                ed.lineEdit().editingFinished.connect(
                    lambda k=key, w=ed: self._on_edit(k, w.currentText()))
            else:
                ed.setCurrentText(str(cur))
                ed.currentTextChanged.connect(lambda v, k=key: self._on_edit(k, v))
            ed.setToolTip(f"{desc}\n{impact}".strip())
            ed.installEventFilter(self)
            ed.setProperty("flyui_impact", impact or desc)
            row.set_control(ed)
        else:
            is_int = isinstance(spec["default"], int) and float(hi).is_integer()
            decimals = 0 if is_int else (2 if hi - lo < 5 else 1)
            step = 1 if is_int else (0.05 if hi - lo < 5 else 0.1)
            cur = value if value is not None else spec["default"]
            # 滑块用"软量程"、数字框用全量程：机长 1~60 m 的滑块一像素就是
            # 零点几米，想从 12.19 调到 12.50 根本做不到（用户 2026-11-14）。
            # 软量程按当前值取 ±40%，且不小于全量程的 5%（小参数不抖）。
            s_lo, s_hi = _slider_span(lo, hi, cur)
            ed = SliderField(lo, hi, cur,
                             decimals=decimals, step=step, is_int=is_int,
                             unit=unit, slider_lo=s_lo, slider_hi=s_hi)
            ed.setToolTip(
                f"{desc}\n可输入范围：{lo} ~ {hi}{(' ' + unit) if unit else ''}"
                f"\n滑块量程：{s_lo:g} ~ {s_hi:g}（只覆盖常用段，精确值直接输入）"
                f"\n{impact}")
            ed.valueChanged.connect(lambda v, k=key: self._on_edit(k, v))
            ed.sliderReleased.connect(
                lambda v, k=key: self._on_edit(k, v))
            # 两层都要装：Tab 聚焦落在控件本体上，鼠标点击落在内部
            # QLineEdit 上。只装后者会让键盘用户的"影响提示"不刷新。
            ed.installEventFilter(self)
            ed.field.installEventFilter(self)
            ed.field.edit.installEventFilter(self)
            ed.setProperty("flyui_impact", impact or desc)
            row.set_control(ed)
        if mark:
            if isinstance(ed, SliderField):
                ed.field.mark_warn(mark[0] != "error", mark[1])
        ed.setProperty("invalid", "false")
        self._editors[key] = ed
        self._rows[key] = row
        grp.add_row(row)

    # ---------- 影响提示 ----------

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.FocusIn:
            tip = obj.property("flyui_impact")
            if tip:
                self.impact.setText(str(tip))
                self.impact.setStyleSheet(self._impact_style())
        return super().eventFilter(obj, ev)

    # ---------- 编辑 ----------

    def _on_edit(self, key, value):
        if self._dirty_guard or self._updating or not self._comp:
            return
        # 「相对位置」口径：界面填的是相对父件的偏移，模型要的是绝对坐标，
        # 这里按"绝对 - 相对"的偏移量换算回去（父件同时被改也不会错位）。
        if self._pos_shift and key in self._pos_shift:
            try:
                value = round(float(value) + self._pos_shift[key], 4)
            except (TypeError, ValueError):
                pass
        self.paramChanged.emit(self._comp["id"], key, value)

    # ---------- 外部反馈 ----------

    def mark_invalid(self, key, message=None):
        """命令拒绝时标红：把"为什么被拒"落在被拒的那个控件上。"""
        ed = self._editors.get(key)
        if ed is None:
            return
        if isinstance(ed, SliderField):
            ed.field.flash_error(message or "该值未被接受")
        elif isinstance(ed, NumericField):
            ed.flash_error(message or "该值未被接受")
        else:
            ed.setProperty("invalid", "true")
            ed.style().unpolish(ed)
            ed.style().polish(ed)

    def clear_invalid(self):
        for ed in self._editors.values():
            if isinstance(ed, SliderField):
                ed.field._clear_invalid()
                continue
            if isinstance(ed, NumericField):
                ed._clear_invalid()
                continue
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
                self._set_editor(ed, v)
        finally:
            self._dirty_guard = False

    @staticmethod
    def _set_editor(ed, v):
        """把权威值写回控件。

        下拉框与数值控件的取值接口不同（currentText vs value），
        混着写会漏掉一类——之前 NoWheelComboBox 走 value() 分支就崩了。
        """
        if isinstance(ed, NoWheelComboBox):
            if ed.currentText() != str(v):
                ed.setCurrentText(str(v))
            return
        if isinstance(ed, (SliderField, NumericField)):
            if ed.value() != v:
                ed.setValue(v)
            return
        if ed.currentText() != str(v):
            ed.setCurrentText(str(v))

    # ---------- 增量同步（不重建控件） ----------

    def show_empty(self, title, hint):
        """空状态（空白画布 / 没选中部件）：只给一句"下一步去哪"，不画参数行。"""
        self._comp = None
        self._sig = None
        self._clear()
        self.title.setText(title)
        self.hint.setText(hint)
        self.impact.setText("")

    def sync_component(self, comp, marks=None):
        """同一个部件的权威状态变了：**只更新数值与提示，不重建控件**。

        为什么必须增量：改动参数后命令会回填权威值，若此时整块面板重建，
        用户正在编辑的输入框会被销毁——焦点丢失、光标位置丢失、
        刚输入但还没提交的内容直接消失。实测表现为"打不进字"。

        什么时候才允许重建：换了部件、部件角色变了（参数集不同）、
        或者分组结构变了。这几种情况用 `_signature` 判定。
        """
        if not comp:
            self.show_component(None, marks)
            return

        sig = self._signature(comp)
        if sig != self._sig:
            self.show_component(comp, marks)
            return

        self._comp = comp
        self._marks = marks or {}
        self._dirty_guard = True
        try:
            # 1) 数值回填
            for key, ed in self._editors.items():
                v = comp["params"].get(key)
                if v is None:
                    continue
                # 相对位置口径下，控件里显示的是"绝对 - 偏移"，
                # 直接回填绝对值会让三个框在每次改参数后跳成另一组数
                if key in self._pos_shift and isinstance(v, (int, float)):
                    v = round(float(v) - self._pos_shift[key], 4)
                self._set_editor(ed, v)
            # 2) 校验提示（⚠ 与文案）跟着更新
            self._sync_marks()
            # 3) 标题栏统计
            self._sync_header(comp)
            # 4) 截面编辑区读数刷新（段数变了要重建标签页）
            if getattr(self, "_sec_editor", None):
                self._sec_editor.sync_values(comp)
        finally:
            self._dirty_guard = False

    def _signature(self, comp):
        """面板结构指纹：变了才允许重建控件。

        必须含 parent / 位置口径：父子级一改，"位置口径"下拉与三行位置的
        名称都要变；漏了它，右键设完父级面板看上去毫无反应。
        """
        return (comp["id"], comp["role"],
                comp.get("parent"),
                self._pos_mode.get(comp["id"], "abs"),
                tuple(s["key"] for s in comp["params_cn"]),
                tuple(g for g, _ in self._group_order(comp)))

    def _group_order(self, comp):
        order, buckets = [], {}
        for spec in comp["params_cn"]:
            g = spec.get("group") or "基本"
            if g not in buckets:
                buckets[g] = []
                order.append(g)
            buckets[g].append(spec)
        return [(g, buckets[g]) for g in order]

    def _sync_marks(self):
        """把组合校验的命中提示增量贴到对应行上（不重建控件）。"""
        for key, ed in self._editors.items():
            mark = self._marks.get(key)
            row = self._rows.get(key)
            if row is not None:
                if mark:
                    row.label.setText("⚠ " + row.label.text().lstrip("⚠ "))
                    row.mark_invalid(True)
                else:
                    row.label.setText(row.label.text().lstrip("⚠ "))
                    row.mark_invalid(False)
            # 只有数值控件有"标琥珀"这个概念；下拉框靠标签上的 ⚠ 表示
            if isinstance(ed, SliderField):
                ed.field.mark_warn(bool(mark) and mark[0] != "error",
                                   mark[1] if mark else None)
            elif isinstance(ed, NumericField):
                ed.mark_warn(bool(mark) and mark[0] != "error",
                             mark[1] if mark else None)
        if self._marks:
            sev, first = next(iter(self._marks.values()))
            self.impact.setText(f"{'⚠' if sev == 'warn' else '✕'} {first}")
            self.impact.setStyleSheet(self._impact_style(sev))
        else:
            self.impact.setText("")

    def _sync_header(self, comp):
        n_mark = len(self._marks)
        mtext = f" · 提示 {n_mark} 项" if n_mark else ""
        self.hint.setText(f"{comp['label']} · 参数 {len(comp['params'])} 项{mtext}")
