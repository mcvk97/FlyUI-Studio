"""部件单独预览窗口（宿主层）。

用途：把某一个部件从整机里摘出来单独看——检查翼型、扭转、整流罩形状这类
细节，整机视图里挤在一起看不清。

设计约定：
- 只读：预览窗口不写任何数据，改参数仍回主窗口；
- 同一份几何：从主窗口的 OBJ 里按 group 过滤，不重新建模，不产生第二真相源；
- 窗口可多开，但同一部件只开一个（避免用户以为参数不同步）；
- 关闭即销毁，不留后台资源。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from host import theme
from host.theme import Badge
from host.viewport import MeshViewport, VIEW_PRESETS


class PartPreview(QDialog):
    """单部件 3D 预览。"""

    def __init__(self, comp_id, comp_name, role_label, obj_path,
                 groups, group_name, stats=None, role=None):
        # parent 传 None：让它成为真正的顶层窗口。
        # 挂在主窗口下面（transient child）在部分窗口管理器下会被主窗口
        # 里的原生 OpenGL 子窗口压住，表现为"预览窗被切掉一半"。
        super().__init__(None)
        self.comp_id = comp_id
        self._role = role or ""
        self._obj = obj_path
        self._groups = groups or []
        self._group = group_name
        self.setWindowTitle(f"部件预览 — {comp_name}")
        self.setWindowFlag(Qt.Window, True)
        self.resize(760, 620)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # ---- 头部：名称 + 类型 + 摘要
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel(comp_name)
        title.setStyleSheet(
            f"font-size:{theme.FONT_SIZES['TITLE']}px;font-weight:600;")
        head.addWidget(title)
        self.badge = Badge(role_label, "info")
        head.addWidget(self.badge)
        head.addStretch(1)
        self.lbl_stats = QLabel(stats or "")
        self.lbl_stats.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        head.addWidget(self.lbl_stats)
        lay.addLayout(head)

        # ---- 工具条
        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(QLabel("视图"))
        self.cmb_view = QComboBox()
        views = [("iso", "等轴测"), ("front", "前视"),
                 ("top", "俯视"), ("side", "侧视")]
        # 从正前方看薄翼面只有一条边，没有信息量，翼面就不给这个选项
        if self._role in ("main_wing", "htail", "vtail"):
            views = [v for v in views if v[0] != "front"]
        for k, label in views:
            self.cmb_view.addItem(label, k)
        self.cmb_view.setFixedWidth(96)
        bar.addWidget(self.cmb_view)

        self.btn_fit = QPushButton("适配")
        self.btn_fit.setFixedWidth(56)
        self.btn_fit.setToolTip("让部件铺满窗口（Home）")
        bar.addWidget(self.btn_fit)

        self.btn_clip = QPushButton("剖切")
        self.btn_clip.setCheckable(True)
        self.btn_clip.setFixedWidth(62)
        bar.addWidget(self.btn_clip)

        bar.addStretch(1)
        tip = QLabel("左键拖动旋转 · 滚轮缩放 · 中键平移")
        self.lbl_tip = tip
        tip.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        bar.addWidget(tip)
        lay.addLayout(bar)

        # ---- 视口
        self.viewport = MeshViewport(self, enable=True)
        self.viewport._single_part = True
        lay.addWidget(self.viewport, 1)

        # ---- 接线
        self.cmb_view.currentIndexChanged.connect(self._on_view_pick)
        self.btn_fit.clicked.connect(lambda: self.viewport.set_view(self._default_view()))
        self.btn_clip.toggled.connect(self._toggle_clip)
        self.viewport.failed.connect(lambda m: self.lbl_stats.setText(m))

        # 剖切只对"有内腔"的部件有意义。机翼/尾翼的上下表面之间没有实体，
        # 沿对称面切下去只剩上下两条边，屏幕上就是一根线，所以对这个视图
        # 关掉剖切，避免用户以为模型坏了。
        self._can_clip = self._role in ("fuselage", "pod")
        self.btn_clip.setEnabled(self._can_clip)
        if self._can_clip:
            self.btn_clip.setToolTip("沿对称面剖开，看内部结构与部件布局")
        else:
            self.btn_clip.setToolTip("翼面上下表面之间是空的，单件剖开只剩一条边；"
                                     "要看装在哪请回主视图用剖切")

        # 先 show 再 start：VTK 需要真实窗口尺寸才能建好渲染上下文
        self.show()
        self.viewport.start()
        self._loaded_once = False
        self.reload(obj_path, groups, group_name)
        self.cmb_view.blockSignals(True)
        self.cmb_view.setCurrentIndex(0)     # "等轴测"（翼面会映射到高俯角版本）
        self.cmb_view.blockSignals(False)
        self.viewport.set_view(self._default_view())

    # ---------- 数据 ----------

    def apply_theme(self):
        self.lbl_stats.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.lbl_tip.setStyleSheet(f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.badge.apply_theme()
        self.viewport.set_theme(theme.current_name())

    def reload(self, obj_path, groups=None, group_name=None, stats=None):
        """重新加载几何（主窗口重建后调用）。

        第一次加载要"适配视图"，之后保持用户当前视角——
        否则用户刚转到一个好看的角度，一改参数就被拉回默认位置。
        """
        self._obj = obj_path or self._obj
        self._groups = groups if groups is not None else self._groups
        self._group = group_name or self._group
        if stats:
            self.lbl_stats.setText(stats)
        if not self._obj:
            return False
        ok = self.viewport.load_obj(self._obj, self._groups,
                                    only={self._group},
                                    keep_view=self._loaded_once)
        self._loaded_once = True
        if not ok:
            self.lbl_stats.setText("该部件暂无网格数据")
        return ok

    def screenshot(self, path):
        return self.viewport.screenshot(path)

    def showEvent(self, ev):
        """首次真正显示后再适配一次视角。

        构造里 show() 时布局尚未定稿，视口还是默认尺寸，此时 ResetCamera
        算出的距离是按错的宽高比来的，画面会把翼尖切掉。
        """
        super().showEvent(ev)
        if not getattr(self, "_fitted", False):
            self._fitted = True
            QTimer.singleShot(0, lambda: self.viewport.set_view(self._default_view()))

    # ---------- 交互 ----------

    def _default_view(self):
        """默认视角：水平翼面用专用俯角，其他部件用普通等轴测。

        翼面不能和机身共用等轴测——等轴测俯角只有 20° 出头，13 m 翼展在
        屏幕上会被压成一条斜线，看起来像"一根窄条"，翼型和后掠都看不出来。
        """
        return "wing" if self._role in ("main_wing", "htail") else "iso"

    def _on_view_pick(self, i):
        key = self.cmb_view.itemData(i)
        self.viewport.set_view(self._default_view() if key == "iso" else key)

    def _toggle_clip(self, on):
        self.btn_clip.setText("合上" if on else "剖切")
        self.viewport.set_clip(0.5 if on else None)  # 0.5 = 正好切在对称面
