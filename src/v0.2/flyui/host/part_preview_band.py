"""主视口下方的部件预览带。

替代原来"双击弹一个独立窗口"的做法。弹出窗口的问题很实际：

- 每开一个部件就多一个顶层窗口，桌面很快被铺满，切回主窗口还得再找；
- 改一个参数，主视图和预览窗各刷一次，窗口一多就开始卡；
- 想对比"改完到底变了没有"，得在两个窗口之间来回移动视线。

所以改成主视口正下方的一条常驻预览带：默认跟随部件树的选中项，
眼动距离最短；`钉住` 后固定看某一个（对比参数前后用），
`最小化` 收成 30 px 标题条（想看整机大图时腾地方）。

资源口径：整条带只有一个 VTK 视口，切换部件是重载同一份 OBJ 并按
group 过滤，不新建渲染上下文——所以切到第 10 个部件和第 1 个一样快。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QToolButton, QVBoxLayout, QWidget)

from host import theme
from host.viewport import MeshViewport
from host.widgets import ElidedLabel, NoWheelComboBox

# 标题条高度跟着字号走：2026-11-20 字号上调后 30 px 装不下 18 px 的
# 标题（上下会被切掉一半），抬到 34。
COLLAPSED_H = 34
DEFAULT_H = 250


class PartPreviewBand(QWidget):
    """单选跟随的部件预览带（可钉住 / 可最小化）。"""

    pinnedChanged = Signal(bool)

    def __init__(self, enable_3d=True, parent=None):
        super().__init__(parent)
        self._display_mode = "surface"
        self.setObjectName("PreviewBand")
        # 自定义 QWidget 子类默认不画 QSS 背衬，否则整条带会透出父级底色
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._enable3d = enable_3d
        self._ctx = None            # 当前显示的部件上下文
        self._pinned = False
        self._collapsed = False
        self._started = False
        self._fitted = False        # 当前部件是否已按真实尺寸取过景
        self._last_h = DEFAULT_H

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 4, 8, 6)
        outer.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(6)

        self.btn_min = QToolButton()
        self.btn_min.setText("▾")
        self.btn_min.setToolTip("最小化预览带")
        self.btn_min.setFixedSize(22, 22)
        self.btn_min.clicked.connect(self.toggle_collapse)
        head.addWidget(self.btn_min)

        self.title = QLabel("部件预览")
        # 标题不参与压缩（squeeze 会让它显示成"部件…"），留着自然宽度
        self.title.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        head.addWidget(self.title)

        # 统计串（"三角面 4,208 · 7.05 × 1.76 × 1.62 m"）比标题长得多，
        # 窗口一窄就被右边那排按钮压掉半句（2026-11-20 用户反馈"这一行字被遮挡"）。
        # 换成会自动省略的标签 + 吃满剩余宽度：优先保证按钮完整、文字带省略号，
        # 完整内容仍在 tooltip 里。
        self.lbl_stats = ElidedLabel("")
        self.lbl_stats.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        head.addWidget(self.lbl_stats, 1)

        self.btn_pin = QPushButton("钉住")
        self.btn_pin.setCheckable(True)
        self.btn_pin.setMinimumHeight(26)
        self.btn_pin.setToolTip("钉住当前部件：切换树上选中时预览不跟着变（对比改参前后用）")
        self.btn_pin.toggled.connect(self._on_pin)
        head.addWidget(self.btn_pin)

        self.tools = QWidget()
        tl = QHBoxLayout(self.tools)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(4)

        self.cmb_view = NoWheelComboBox()
        # 不再写死宽度：字号变大后 88 px 会把"等轴测"截成"等轴…"，
        # 交给控件按内容自适应，只给一个下限。
        self.cmb_view.setMinimumWidth(96)
        self.cmb_view.setFixedHeight(26)
        self.cmb_view.currentIndexChanged.connect(self._on_view_pick)
        tl.addWidget(self.cmb_view)

        self.btn_fit = QPushButton("适配")
        self.btn_fit.setMinimumWidth(52)
        self.btn_fit.setFixedHeight(26)
        self.btn_fit.setToolTip("让部件铺满预览区")
        self.btn_fit.clicked.connect(self._fit)
        tl.addWidget(self.btn_fit)

        self.btn_clip = QPushButton("剖切")
        self.btn_clip.setCheckable(True)
        self.btn_clip.setMinimumWidth(52)
        self.btn_clip.setFixedHeight(26)
        self.btn_clip.toggled.connect(self._toggle_clip)
        tl.addWidget(self.btn_clip)

        self.btn_float = QPushButton("放大")
        self.btn_float.setMinimumWidth(52)
        self.btn_float.setFixedHeight(26)
        self.btn_float.setToolTip("在独立大窗口中查看（细节校对用）")
        tl.addWidget(self.btn_float)

        head.addWidget(self.tools)
        outer.addLayout(head)

        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        if enable_3d:
            self.viewport = MeshViewport(self, enable=True)
            self.viewport._single_part = True
            self.viewport.failed.connect(lambda m: self.lbl_stats.setText(m))
        else:
            self.viewport = None
        self.empty = QLabel("在左侧部件树里选一个部件，这里显示单件视图", self)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # 空状态标签必须真的进布局。原来只给了它 sizePolicy 没 addWidget，
        # 它就是个**没有父控件的顶层窗口**——没选中部件时（空白算例）
        # 屏幕中央会蹦出一个孤立的小窗，关掉它还会再弹。
        bl.addWidget(self.empty)
        if self.viewport is not None:
            bl.addWidget(self.viewport)
            # **启动时先藏起来**（2026-11-22 用户反馈"启动后部件预览是黑色的"）：
            # 空算例里没有任何部件被选中，这个 VTK 视口从未 Initialize，
            # Windows 下就是一块纯黑的裸窗口，看起来像渲染坏了。
            # 交给空状态文字，等 show_part(ctx) 时再显示并建渲染上下文。
            self.viewport.setVisible(False)
        outer.addWidget(self.body, 1)

        self._build_view_items()
        self.setMinimumHeight(COLLAPSED_H)
        self.apply_theme()

    # ---------- 主题 ----------

    def set_display_mode(self, mode):
        """实体/线框：记住档位，新建的视口也按它初始化。

        预览带的视口是懒创建的，所以必须存一份——只在切换那一刻设现有视口，
        等用户换一个部件（视口重建成新的）就又回到实体了。
        """
        self._display_mode = "wireframe" if mode == "wireframe" else "surface"
        if self.viewport is not None:
            self.viewport.set_display_mode(self._display_mode)

    def apply_theme(self):
        self.title.setStyleSheet(
            f"font-weight:600;font-size:{theme.FONT_SIZES['HEAD']}px;"
            f"color:{theme.TEXT};")
        self.lbl_stats.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.empty.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.btn_min.setStyleSheet(
            f"QToolButton{{border:none;color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;}}"
            f"QToolButton:hover{{color:{theme.TEXT};}}")
        if self.viewport is not None:
            self.viewport.set_theme(theme.current_name())

    # ---------- 视图选项 ----------

    def _build_view_items(self):
        self.cmb_view.blockSignals(True)
        self.cmb_view.clear()
        for k, label in (("iso", "等轴测"), ("front", "前视"),
                         ("top", "俯视"), ("side", "侧视")):
            self.cmb_view.addItem(label, k)
        self.cmb_view.blockSignals(False)

    def _role_views(self):
        role = (self._ctx or {}).get("role")
        # 从正前方看薄翼面只有一条边，没有信息量 —— 翼面不给这个选项
        return [("iso", "等轴测"), ("front", "前视"), ("top", "俯视"),
                ("side", "侧视")] if role not in ("main_wing", "htail", "vtail") else \
               [("iso", "等轴测"), ("top", "俯视"), ("side", "侧视")]

    def _sync_view_items(self):
        want = self._role_views()
        cur = [(self.cmb_view.itemData(i), self.cmb_view.itemText(i))
               for i in range(self.cmb_view.count())]
        if cur == want:
            return
        self.cmb_view.blockSignals(True)
        self.cmb_view.clear()
        for k, label in want:
            self.cmb_view.addItem(label, k)
        self.cmb_view.setCurrentIndex(0)
        self.cmb_view.blockSignals(False)

    def _default_view(self):
        role = (self._ctx or {}).get("role")
        return "wing" if role in ("main_wing", "htail") else "iso"

    # ---------- 数据 ----------

    def show_part(self, ctx):
        """ctx: {id,name,label,role,obj,groups,group,stats}；None = 清空。"""
        if self._pinned and ctx is not None and (self._ctx or {}).get("id") \
                and ctx["id"] != self._ctx["id"]:
            return
        if ctx is None:
            self._ctx = None
            self.title.setText("部件预览")
            self.lbl_stats.setText("")
            self.btn_clip.setEnabled(False)
            self.btn_fit.setEnabled(False)
            self.empty.setText("在左侧部件树里选一个部件，这里显示单件视图")
            self.empty.setVisible(True)
            if self.viewport is not None:
                self.viewport.clear()
                self.viewport.setVisible(False)
            return

        same = (self._ctx or {}).get("id") == ctx.get("id")
        self._ctx = ctx
        if not same:
            self._fitted = False        # 换了部件：尺度不同，必须重新取景
        self.title.setText(f"部件预览 · {ctx['name']}")
        self.lbl_stats.setText(ctx.get("stats") or "")
        self._sync_view_items()

        role = ctx.get("role")
        can_clip = role in ("fuselage", "pod")
        self.btn_clip.setEnabled(can_clip)
        if not can_clip:
            self.btn_clip.setChecked(False)
        self.btn_clip.setToolTip(
            "沿对称面剖开，看内部布局" if can_clip else
            "翼面单件剖开只剩一条边；要看装在哪请回主视图用剖切")
        self.btn_fit.setEnabled(True)

        if self.viewport is None:
            self.empty.setText("3D 已禁用（--no-3d）")
            self.empty.setVisible(True)
            return
        self.empty.setVisible(False)
        self.viewport.setVisible(True)
        if not self._started:
            # VTK 需要真实窗口尺寸才能建渲染上下文：先 show 再 start
            self._started = True
            QTimer.singleShot(0, self._start_viewport)
        else:
            self._reload(keep_view=same and self._fitted)
            if not self._fitted:
                QTimer.singleShot(0, self._fit_once)
        self.cmb_view.blockSignals(True)
        self.cmb_view.setCurrentIndex(0)
        self.cmb_view.blockSignals(False)

    def _fit_once(self):
        """尺寸定型后再取景。

        不能在 body 刚 show 时算：那时视口还是 100×30，宽高比 3.3，
        算出来的相机距离只有 2 m 左右，8.5 m 的机身会顶满屏幕只露一角。
        """
        if self.viewport is None or self._ctx is None:
            return
        if self.viewport.width() < 120 or self.viewport.height() < 80:
            return
        # 网格还没加载时不能取景：set_view 在空场景上会把相机摆回原点，
        # 而且还会留下"已经 fit 过"的假标记，之后几何出来就再也缩不回去了。
        if not getattr(self.viewport, "_actors", None):
            return
        self.viewport.set_view(self._default_view())
        self._fitted = True

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if not getattr(self, "_fitted", False) and self._started and self._ctx is not None:
            self._fit_once()

    def _start_viewport(self):
        if self.viewport is None or self._ctx is None:
            return
        self.viewport.start()
        # 首次必须 fit：start() 里的 ResetCamera 跑在空场景上，距离是按默认
        # 包围球算的，不重算的话单件模型会顶满屏幕只看到一角。
        self._reload(keep_view=False)
        QTimer.singleShot(0, self._fit_once)

    def _reload(self, keep_view=None):
        ctx = self._ctx
        if not ctx or self.viewport is None:
            return
        if not ctx.get("obj"):
            self.lbl_stats.setText("该部件暂无网格数据")
            return
        ok = self.viewport.load_obj(
            ctx["obj"], ctx.get("groups") or [],
            only={ctx["group"]} if ctx.get("group") else None,
            keep_view=self._fitted if keep_view is None else keep_view)
        if not ok:
            self.lbl_stats.setText("该部件暂无网格数据")
        elif not self._fitted:
            # 兜底：首次选中部件时整机可能还没建完，那一次加载是空的，
            # 真正的几何要等重建完成才进来。fit 只能在有网格之后做。
            QTimer.singleShot(0, self._fit_once)

    def current_id(self):
        return (self._ctx or {}).get("id")

    def current_ctx(self):
        return self._ctx

    # ---------- 钉住 / 折叠 ----------

    def _on_pin(self, on):
        self._pinned = bool(on)
        self.btn_pin.setText("已钉住" if on else "钉住")
        self.pinnedChanged.emit(self._pinned)

    def is_pinned(self):
        return self._pinned

    def toggle_collapse(self):
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, on):
        self._collapsed = bool(on)
        if on:
            self._last_h = max(self.height(), 120)
            self.body.setVisible(False)
            self.tools.setVisible(False)
            self.btn_min.setText("▸")
            self.btn_min.setToolTip("展开预览带")
            self.setFixedHeight(COLLAPSED_H)
        else:
            self.body.setVisible(True)
            self.tools.setVisible(True)
            self.btn_min.setText("▾")
            self.btn_min.setToolTip("最小化预览带")
            self.setMinimumHeight(120)
            self.setMaximumHeight(16777215)
            self.resize(self.width(), max(self._last_h, 160))
            if self.viewport is not None and self._ctx is not None:
                if not self._started:
                    self._started = True
                    QTimer.singleShot(0, self._start_viewport)
                elif not self._fitted:
                    QTimer.singleShot(0, self._fit_once)

    def is_collapsed(self):
        return self._collapsed

    # ---------- 交互 ----------

    def _on_view_pick(self, i):
        if self.viewport is None:
            return
        key = self.cmb_view.itemData(i)
        self.viewport.set_view(self._default_view() if key == "iso" else key)

    def _fit(self):
        if self.viewport is not None:
            self.viewport.set_view(self._default_view())

    def _toggle_clip(self, on):
        self.btn_clip.setText("合上" if on else "剖切")
        if self.viewport is not None:
            self.viewport.set_clip(0.5 if on else None)
