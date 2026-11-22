"""通用输入控件（宿主层）。

`NumericField` 替代 QSpinBox，原因是三件事 QSpinBox 做不好：

1. **滚轮误改值**。参数面板整体在 QScrollArea 里，用户滚动找参数时鼠标
   一停在输入框上，值就被悄悄改了——而且改完立刻触发重建。这里把滚轮
   事件显式 ignore（向上传给滚动区），滚动就是滚动。
2. **上下小箭头太窄**。QSpinBox 自带的 up/down 只有 12 px 宽、没有前景色，
   实际屏幕上就是两根细线（截图里那条竖线）。改成 ◀ / ▶ 放在两侧，
   一眼能看出"这里可以步进"。
3. **量级差异大**。翼展 0.5 m 和密度 1600 kg/m³ 共用一种交互时，
   必须支持加速：Shift ×10，长按自动连发。

数值校验放在控件内部：输入非法/越界不弹窗，边框转红并回滚到当前权威值
——参数面板一屏十来个参数，弹窗会打断连续调参的节奏。

**左键是输入，不是拖动**（这条是修出来的，不是设计出来的）：
最初把"按住数字左右拖动微调"也挂在左键上，结果手抖 3 px 就把值改了，
用户想点进框里打数字时打不进去——实测点一下框再打字，
文本变成 `23.512` 这种前后拼接的垃圾。现在：

- 左键点击 = 定位光标，并把全文选中（直接打字即替换）
- 左键拖选 = 选中文本的一部分（不改值）
- **Ctrl + 左键拖动** = 微调数值
- 上下方向键 = 步进（Shift ×10）

拖动微调这个功能本身留着，只是换到不会误触的组合键上。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QDoubleValidator, QCursor
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel,
                               QLayout, QLineEdit, QSizePolicy, QSlider,
                               QToolButton, QWidget)

from host import theme      # theme 不 import widgets，不存在循环依赖


class NoWheelComboBox(QComboBox):
    """滚轮不改选项的下拉框。

    QComboBox 默认一滚就切选项，在可滚动的参数面板里同样会误操作。
    ignore 之后事件冒泡给父级滚动区，滚动就是滚动。
    """

    def wheelEvent(self, ev):
        ev.ignore()


class NoWheelSlider(QSlider):
    """滚轮不改数值的滑块。

    参数面板整体在 QScrollArea 里，用户滚轮翻页时鼠标只要扫过某一行，
    QSlider 就会把值改掉——而且参数一改就触发重建，等于"滚个页面把模型改了"。
    这里把滚轮显式 ignore，事件冒泡到父级滚动区，滚动就是滚动。
    鼠标拖动滑块、点轨道、键盘微调都照常可用。
    """

    def wheelEvent(self, ev):
        ev.ignore()


def _fmt(v, decimals):
    if decimals <= 0:
        return str(int(round(float(v))))
    s = f"{float(v):.{decimals}f}"
    # 去掉纯尾零，让 4.20 显示成 4.2、8.00 显示成 8；但保留小数点后至少 1 位
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _has_ctrl(ev):
    """事件自身是否带 Ctrl 修饰。

    不能用 QApplication.keyboardModifiers()：它在合成事件（自动化测试、
    某些远程会话）下不反映真实按键状态，会把 Ctrl+拖动判成普通点击。
    """
    return bool(ev.modifiers() & Qt.ControlModifier)


def _has_shift(ev):
    return bool(ev.modifiers() & Qt.ShiftModifier)


class ElidedLabel(QLabel):
    """会自动省略的标签。

    为什么需要它：参数说明是一句完整的话（"机身顶点到机尾末端的距离"），
    QLabel 的 sizeHint 就是这整句话的宽度。放在参数行里，
    它会把整行撑得比面板还宽，右侧的数字框被挤出可视区——
    表现是"数字框只剩一个 ◀ 箭头"。

    这里让它可以自由收缩（sizePolicy Ignored），超出宽度时显示省略号，
    完整文字仍在 tooltip 里。
    """

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._full = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)

    def setText(self, text):        # noqa: N802
        self._full = text
        self._elide()

    def fullText(self):             # noqa: N802
        return self._full

    def _elide(self):
        metrics = self.fontMetrics()
        avail = max(0, self.width() - 2)
        super().setText(metrics.elidedText(self._full, Qt.ElideRight, avail))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._elide()


class NumericField(QWidget):
    """◀ 值 ▶ 三段式数值输入。对外接口与 QDoubleSpinBox 兼容的子集。"""

    valueChanged = Signal(object)

    def __init__(self, lo, hi, value, decimals=2, step=0.1, is_int=False,
                 unit="", parent=None):
        super().__init__(parent)
        self._lo, self._hi = float(lo), float(hi)
        self._decimals = 0 if is_int else max(0, int(decimals))
        self._step = float(step) or (1.0 if is_int else 0.1)
        self._is_int = is_int
        self._unit = unit or ""
        self._value = self._clamp(value)
        self._invalid = False
        self._warn = False
        self._focused = False
        self._drag = None            # (起始 x, 起始值) —— 仅 Ctrl 拖动时非空
        self._press_pos = None        # 普通左键按下的位置，用于判定"单击"
        self._press_value = 0.0
        self._silent = False

        self.setObjectName("NumericField")
        # 关键：普通 QWidget 不会绘制 QSS 里的 background/border，
        # 少了这个属性，控件只剩两枚悬空的箭头，看不出是一个输入框。
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(26)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.IBeamCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

        self.btn_prev = self._mk_button("◀", "减小（按住连发 · Shift ×10）")
        self.btn_next = self._mk_button("▶", "增大（按住连发 · Shift ×10）")
        lay.addWidget(self.btn_prev)

        self.edit = QLineEdit()
        self.edit.setObjectName("numEdit")
        # 水平居中（2026-11-22 用户要求）：左右各一枚箭头，数字靠右会贴着 ▶
        # 显得挤，居中后「◀ 12.19 ▶」在视觉上是平衡的一整块。
        self.edit.setAlignment(Qt.AlignHCenter | Qt.AlignVCenter)
        self.edit.setFrame(False)
        self.edit.setMinimumWidth(28)
        self.edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        from PySide6.QtGui import QFont
        f = QFont("Consolas")
        f.setStyleHint(QFont.Monospace)
        # 数值是"要读准"的主角，不该比说明文字还小：跟正文同字号（px→pt）。
        # 原来写死 9 pt ≈ 12 px，字号上调后正文 14 px，数字反而更小（2026-11-20）。
        f.setPointSizeF(theme.FONT_SIZES["BODY"] * 72.0 / 96.0)
        self.edit.setFont(f)
        self.edit.setText(self._text())
        self.edit.installEventFilter(self)
        self.edit.setToolTip(self._tooltip())
        lay.addWidget(self.edit, 1)

        lay.addWidget(self.btn_next)

        self.btn_prev.clicked.connect(lambda: self._bump(-1))
        self.btn_next.clicked.connect(lambda: self._bump(+1))
        self.edit.returnPressed.connect(self._commit)
        self.edit.editingFinished.connect(self._commit)

        self._flash = QTimer(self)
        self._flash.setSingleShot(True)
        self._flash.timeout.connect(self._clear_invalid)

    # ---------- 构造 ----------

    def _mk_button(self, text, tip):
        b = QToolButton()
        b.setObjectName("numStep")
        b.setText(text)
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedWidth(26)
        b.setFixedHeight(26)
        # 箭头用字号放大，不要靠图标：QToolButton 无图标时文字会垂直偏上，
        # 这里用 stylesheet 定死字号与对齐，两枚箭头在任何 DPI 下都一样大。
        f = b.font()
        f.setPointSizeF(max(9.0, f.pointSizeF() + 0.5))
        b.setFont(f)
        b.setAutoRaise(True)
        # 长按连发：调整大参数时不用点几十次
        b.setAutoRepeat(True)
        b.setAutoRepeatDelay(420)
        b.setAutoRepeatInterval(60)
        b.setFocusPolicy(Qt.NoFocus)     # 点箭头不抢走输入框焦点
        return b

    # ---------- 兼容 QDoubleSpinBox 的接口 ----------

    def value(self):
        return self._value

    def setValue(self, v, silent=False):
        try:
            nv = self._clamp(v)
        except (TypeError, ValueError):
            return
        changed = abs(nv - self._value) > 1e-12
        self._value = nv
        self.edit.setText(self._text())
        if changed and not silent and not self._silent:
            self.valueChanged.emit(self._value)

    def setRange(self, lo, hi):
        self._lo, self._hi = float(lo), float(hi)

    def setDecimals(self, d):
        self._decimals = max(0, int(d))
        self.edit.setText(self._text())

    def setSingleStep(self, s):
        self._step = float(s)

    def singleStep(self):
        return self._step

    def setEnabled(self, on):                     # noqa: N802  Qt 命名
        super().setEnabled(on)
        self.edit.setEnabled(on)
        self.btn_prev.setEnabled(on)
        self.btn_next.setEnabled(on)
        self._repolish()

    # ---------- 校验与显示 ----------

    def _clamp(self, v):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return self._value if hasattr(self, "_value") else self._lo
        if f < self._lo:
            f = self._lo
        elif f > self._hi:
            f = self._hi
        return int(round(f)) if self._is_int else round(f, max(0, self._decimals) + 2)

    def _text(self):
        return _fmt(self._value, self._decimals)

    def _tooltip(self):
        unit = f" {self._unit}" if self._unit else ""
        return (f"范围 {_fmt(self._lo, self._decimals)} ~ "
                f"{_fmt(self._hi, self._decimals)}{unit}\n"
                f"点击后直接输入，回车确认；◀ ▶ 步进（Shift ×10）\n"
                f"按住 Ctrl 左右拖动可微调，上下方向键也可步进")

    def _paint_state(self):
        self.setProperty("focused", "true" if self._focused else "false")
        self.setProperty("invalid", "true" if self._invalid else "false")
        self.setProperty("warn", "true" if self._warn else "false")
        self._repolish()

    def _repolish(self):
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mark_warn(self, on=True, tip=None):
        """参数组合校验命中时标琥珀（不是错误，别用红）。"""
        self._warn = bool(on)
        if tip:
            self.setToolTip(f"{self._tooltip()}\n\n{tip}")
        self._paint_state()

    def flash_error(self, text):
        """提交被拒绝：边框转红 1.2 s，同时用 tooltip 说明原因。"""
        self._invalid = True
        self.setToolTip(f"{text}\n\n{self._tooltip()}")
        self._paint_state()
        self._flash.start(1200)

    def _clear_invalid(self):
        self._invalid = False
        self.edit.setText(self._text())
        self.setToolTip(self._tooltip())
        self._paint_state()

    # ---------- 交互 ----------

    def _bump(self, sign, mult=None):
        if mult is None:
            mult = 10.0 if (QApplication.keyboardModifiers() & Qt.ShiftModifier) else 1.0
        self.setValue(self._value + sign * self._step * mult)

    def _commit(self):
        raw = self.edit.text().strip().replace(",", "")
        if not raw:
            self.edit.setText(self._text())
            return
        try:
            v = float(raw)
        except ValueError:
            self.edit.setText(self._text())
            self.flash_error("请输入数字")
            return
        unit = f" {self._unit}" if self._unit else ""
        if v < self._lo - 1e-9 or v > self._hi + 1e-9:
            self.edit.setText(self._text())
            self.flash_error(
                f"超出允许范围：{_fmt(self._lo, self._decimals)} ~ "
                f"{_fmt(self._hi, self._decimals)}{unit}")
            return
        v = int(round(v)) if self._is_int else v
        if abs(v - self._value) <= 1e-12:
            self.edit.setText(self._text())
            return
        self.setValue(v)
        self.edit.setText(self._text())

    def eventFilter(self, obj, ev):
        et = ev.type()
        if obj is self.edit:
            if et == QEvent.FocusIn:
                self._focused = True
                self._paint_state()
            elif et == QEvent.FocusOut:
                self._focused = False
                self._paint_state()
            elif et == QEvent.KeyPress:
                # 上下方向键步进：QLineEdit 拿到焦点后按键不会再冒到外层
                # NumericField.keyPressEvent，所以必须在这里拦
                if ev.key() in (Qt.Key_Up, Qt.Key_Down):
                    mult = 10.0 if (QApplication.keyboardModifiers()
                                    & Qt.ShiftModifier) else 1.0
                    self._bump(+1 if ev.key() == Qt.Key_Up else -1, mult)
                    return True
            elif et == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                if _has_ctrl(ev):
                    # Ctrl + 按下 = 开始微调拖动。必须带 Ctrl：
                    # 不带的话手抖 3 px 就会把值改掉，用户根本没法点进框里打字。
                    self._drag = (ev.globalPosition().toPoint().x(), self._value)
                    self.edit.setFocus(Qt.MouseFocusReason)
                    return True
                # 普通左键：只记位置，让 QLineEdit 自己去处理光标与文本选择
                self._press_pos = ev.globalPosition().toPoint()
                self._press_value = self._value
            elif et == QEvent.MouseMove and self._drag is not None:
                dx = ev.globalPosition().toPoint().x() - self._drag[0]
                if abs(dx) < 3:
                    return False
                self.edit.setCursor(QCursor(Qt.SizeHorCursor))
                self.edit.deselect()
                mult = 4.0 if _has_shift(ev) else 1.0
                steps = round(dx / 4.0) * mult
                self.setValue(self._drag[1] + steps * self._step)
                return True
            elif et == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton:
                if self._drag is not None:
                    moved = abs(ev.globalPosition().toPoint().x() - self._drag[0]) >= 3
                    self._drag = None
                    self.edit.unsetCursor()
                    if moved:
                        self.edit.setText(self._text())
                        return True
                else:
                    # 单击（未拖动）：全文选中，直接打字即替换整个值。
                    # 不这样做的话，打字会插在光标处变成 "23.512" 这种拼接值。
                    pos = self._press_pos
                    self._press_pos = None
                    if pos is not None:
                        moved = (ev.globalPosition().toPoint() - pos).manhattanLength()
                        if moved <= 4:
                            self.edit.selectAll()
        return super().eventFilter(obj, ev)

    def wheelEvent(self, ev):
        """滚轮交给父级滚动区——参数面板里滚动不该改值。"""
        ev.ignore()

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        self.edit.setFocus(Qt.TabFocusReason)
        self.edit.selectAll()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Up, Qt.Key_Down):
            self._bump(+1 if ev.key() == Qt.Key_Up else -1)
            return
        super().keyPressEvent(ev)


class SliderField(QWidget):
    """滑块 + 数值框的组合控件（借鉴 vsp-copilot 的参数行）。

    布局（与参考图一致）：

        机身长度                    机身首尾总长 ｜ 单位 m
        ──────────────────●──────────────        [ 19.5 ]

    上面一行是"名字 + 说明"，下面一行是"滑块 + 数字框"。
    滑块拖动时实时改数值框，松手才提交（否则每拖一格就触发一次重建）。

    为什么滑块要用整数刻度再换算：QSlider 只支持整数范围，
    直接拿浮点范围当刻度会让 0.01 级的参数（比如密度）完全没法调。
    这里内部按 (value - lo) / (hi - lo) × STEPS 映射，
    STEPS 取 1000 档，精度约 0.1%，对所有参数都够用。
    """

    STEPS = 1000
    valueChanged = Signal(object)
    sliderReleased = Signal(object)

    def __init__(self, lo, hi, value, decimals=2, step=0.1, is_int=False,
                 unit="", parent=None, slider_lo=None, slider_hi=None):
        super().__init__(parent)
        self._lo, self._hi = float(lo), float(hi)
        if self._hi <= self._lo:
            self._hi = self._lo + 1.0
        # 滑块另有"软量程"：数字框管全范围，滑块只管当前值附近的一段。
        # 机长 1~60 m 那种量级，滑块一像素就是零点几米，调 12.19→12.50
        # 根本做不到（用户 2026-11-14）。软量程不改变可输入范围。
        self._s_lo = float(slider_lo) if slider_lo is not None else self._lo
        self._s_hi = float(slider_hi) if slider_hi is not None else self._hi
        if self._s_hi - self._s_lo < 1e-9:
            self._s_lo, self._s_hi = self._lo, self._hi
        self._decimals = 0 if is_int else max(0, int(decimals))
        self._step = float(step) or (1.0 if is_int else 0.1)
        self._is_int = is_int
        self._syncing = False

        self.slider = NoWheelSlider(Qt.Horizontal)
        self.slider.setRange(0, self.STEPS)
        self.slider.setSingleStep(
            max(1, int(round(self._step / (self._hi - self._lo) * self.STEPS))))
        self.slider.setPageStep(max(1, self.slider.singleStep() * 5))
        self.slider.setFixedHeight(20)
        self.slider.setCursor(Qt.PointingHandCursor)

        self.field = NumericField(self._lo, self._hi, value, decimals=decimals,
                                  step=self._step, is_int=is_int, unit=unit)
        # 数字框宽度：两侧各有一枚 ◀/▶（26 px），字号上调后 96 px 只给数字
        # 留 44 px，1234.5 这种就放不下了。给到 112（2026-11-20）。
        self.field.setFixedWidth(112)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.field)

        self.slider.valueChanged.connect(self._on_slider)
        self.slider.sliderReleased.connect(self._on_release)
        self.field.valueChanged.connect(self._on_field)

        self.setValue(value, silent=True)

    # ---------- 值 ----------

    def value(self):
        return self.field.value()

    def setValue(self, v, silent=False):     # noqa: N802  与 NumericField 同名
        """设置数值。

        **必须把变化发出去**（silent=False 时）：外部代码（命令回填、
        测试、撤销恢复）都靠这个信号知道值变了。
        之前这里用 `_updating` 挡住信号，导致 setValue 改完没人知道——
        表现是"界面上的值变了，但算例里的值没变"。

        `_syncing` 只用来挡**滑块↔数字框之间的回环**，
        它不参与"要不要发信号"的判断。
        """
        self.field.setValue(v, silent=silent)
        self._sync_slider()

    def _sync_slider(self):
        """把数字框的值同步到滑块位置（不触发回环）。"""
        self._syncing = True
        try:
            self.slider.setValue(self._to_slider(self.field.value()))
        finally:
            self._syncing = False

    def setRange(self, lo, hi, slider_lo=None, slider_hi=None):   # noqa: N802
        self._lo, self._hi = float(lo), float(hi)
        self._s_lo = float(slider_lo) if slider_lo is not None else self._lo
        self._s_hi = float(slider_hi) if slider_hi is not None else self._hi
        self.field.setRange(lo, hi)
        self.setValue(self.field.value(), silent=True)

    def setEnabled(self, on):                # noqa: N802
        super().setEnabled(on)
        self.slider.setEnabled(on)
        self.field.setEnabled(on)

    def setToolTip(self, tip):               # noqa: N802
        super().setToolTip(tip)
        self.slider.setToolTip(tip)

    # ---------- 换算 ----------

    def _to_slider(self, v):
        ratio = (float(v) - self._s_lo) / (self._s_hi - self._s_lo)
        return max(0, min(self.STEPS, int(round(ratio * self.STEPS))))

    def _from_slider(self, pos):
        v = self._s_lo + (self._s_hi - self._s_lo) * (pos / float(self.STEPS))
        if self._is_int:
            v = int(round(v))
        else:
            v = round(v, self._decimals)
        return max(self._lo, min(self._hi, v))

    # ---------- 信号 ----------

    def _on_slider(self, pos):
        if self._syncing:
            return
        # 拖动过程中只更新数字框，不提交——每拖一格就触发一次重建的话，
        # 界面会卡得没法用。
        self.field.setValue(self._from_slider(pos), silent=True)

    def _on_release(self):
        """滑块松手：提交当前值。"""
        self.sliderReleased.emit(self.field.value())

    def _on_field(self, v):
        if self._syncing:
            return
        self._sync_slider()
        self.valueChanged.emit(v)


class FlowLayout(QLayout):
    """按可用宽度自动换行的水平布局。

    为什么需要：截面页签要放 n+2 个（F-16 机身 13 个），而左栏只有 218 px。
    原来用 QHBoxLayout 硬排一行，后半截被压成省略号「截...4 ...」，
    用户以为"截面只有 5 个"——实际是排不下（2026-11-14 用户反馈）。
    这里按宽度换行，窗口拉宽会重新排，高度跟着变。

    计数/取放接口与 QLayout 一致，`count() / itemAt() / takeAt()` 可直接用。
    """

    def __init__(self, parent=None, margin=0, hspacing=4, vspacing=4):
        super().__init__(parent)
        self._items = []
        self._h = hspacing
        self._v = vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    # ---- QLayout 必须实现的部分 ----
    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        if 0 <= i < len(self._items):
            return self._items.pop(i)
        return None

    def expandingDirections(self):
        return Qt.Orientations()

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    # ---- 排布 ----
    def _layout(self, rect, test_only):
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = area.x(), area.y(), 0
        for it in self._items:
            hint = it.sizeHint()
            w, h = hint.width(), hint.height()
            if x + w > area.right() + 1 and line_h > 0:
                x = area.x()
                y += line_h + self._v
                line_h = 0
            if not test_only:
                it.setGeometry(QRect(QPoint(x, y), QSize(w, h)))
            x += w + self._h
            line_h = max(line_h, h)
        return y + line_h - rect.y() + m.bottom()
