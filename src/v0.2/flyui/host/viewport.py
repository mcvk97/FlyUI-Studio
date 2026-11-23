"""3D 视口（宿主层，VTK 原生渲染）。

设计约定：
- 视口只认"数据"：set_mesh(path) 读 OBJ，不参与任何建模逻辑；
- 剖切、着色、显隐都是显示状态，不回写 Case；
- 无 GPU / 无显示环境时优雅降级（提供 --no-3d），不得让主窗口启动失败。
"""

from __future__ import annotations

import os
import math

from PySide6.QtCore import Qt, QRect, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QFrame, QWidget, QVBoxLayout, QLabel, QSizePolicy

from host import theme

# 只 import 用到的 VTK 子模块（体积红线：禁止 import vtkmodules.all）
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkRenderingCore import (
    vtkActor, vtkPolyDataMapper, vtkRenderer, vtkRenderWindow, vtkRenderWindowInteractor,
    vtkProperty, vtkCellPicker, vtkBillboardTextActor3D,
)
from vtkmodules.vtkFiltersCore import (
    vtkFeatureEdges, vtkPolyDataNormals, vtkClipPolyData, vtkCutter,
    vtkAppendPolyData,
)
from vtkmodules.vtkFiltersModeling import vtkContourLoopExtraction
from vtkmodules.vtkCommonDataModel import vtkPlane
from vtkmodules.vtkInteractionStyle import vtkInteractorStyleTrackballCamera
import vtkmodules.vtkRenderingOpenGL2  # noqa: F401  注册 OpenGL2 渲染后端
import vtkmodules.vtkRenderingFreeType  # noqa: F401  文字渲染

# 部件配色（按 role）。两套：深色主题下飞机比背景亮，浅色主题下必须反过来
# ——沿用深色主题的浅灰机身，放在近白背景上会整架飞机"消失"。
PALETTES = {
    "dark": {
        "fuselage": (0.86, 0.88, 0.92),
        "main_wing": (0.29, 0.56, 0.85),
        "htail": (0.36, 0.72, 0.66),
        "vtail": (0.36, 0.72, 0.66),
        "pod": (0.85, 0.55, 0.30),
        "nacelle": (0.88, 0.62, 0.34),
    },
    "light": {
        "fuselage": (0.56, 0.60, 0.67),
        "main_wing": (0.16, 0.38, 0.68),
        "htail": (0.13, 0.50, 0.44),
        "vtail": (0.13, 0.50, 0.44),
        "pod": (0.72, 0.42, 0.18),
        "nacelle": (0.74, 0.44, 0.14),
    },
}
# 问题件的着色：错误红、提示琥珀。深色主题下提亮一档，浅色主题下压深一档，
# 保证两种底色上都能看清，同时保持"红=错、黄=提醒"这套语义不变。
ISSUE_COLORS = {
    "dark": {"error": (0.92, 0.27, 0.25), "warn": (0.88, 0.68, 0.18)},
    "light": {"error": (0.86, 0.16, 0.15), "warn": (0.78, 0.52, 0.02)},
}
ROLE_COLORS = PALETTES["dark"]          # 兼容旧引用

VIEW_PRESETS = {
    "iso": ((1.0, -1.0, 0.55), (0, 0, 1)),
    # 俯视/高俯角：up 取 -X。坐标系是 X 向后，所以 -X 朝屏幕上方 = 机头朝上，
    # 与航空三视图惯例一致；机翼自然横向展开，后掠角与梢根比一眼可见。
    "iso_high": ((0.45, -0.7, 1.0), (-1, 0, 0)),
    # 单看翼面用：接近正俯视、机头朝上，只加一点点侧偏留出立体感。
    # 侧偏大了翼展会在屏幕上转斜、右翼被推出画面，看着像"只有半片翼"。
    "wing": ((0.16, -0.18, 1.0), (-1, 0, 0)),
    "front": ((1.0, 0.0, 0.0), (0, 0, 1)),
    "top": ((0.0, 0.0, 1.0), (-1, 0, 0)),
    "side": ((0.0, 1.0, 0.0), (1, 0, 0)),
}


class MeshViewport(QWidget):
    """VTK 视口。所有交互只改显示状态。"""

    ready = Signal()
    failed = Signal(str)
    # 拖动高亮的截面对话框结束后发出：(部件名, 截面序号 0 起, 新位置占比)
    sectionDragged = Signal(str, int, float)
    # 在视口里点中某个部件（空白处点击发空串，用来取消选中）
    partPicked = Signal(str)

    def __init__(self, parent=None, enable=True):
        super().__init__(parent)
        self.setMinimumSize(320, 240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # 自定义 QWidget 子类默认不画 QSS 背衬，视口四周会露出父级底色
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._actors = {}          # comp_index -> actor
        self._labels = {}          # comp_index -> text actor
        self._groups = []          # 元数据
        self._clipper = None
        self._enabled = enable
        self._scene = None
        self._last_obj, self._last_groups = None, []
        self._only = None
        self._clip_frac = None     # 当前剖切位置；None=未剖切
        self._highlight_name = None
        self._issue_names = set()  # 越界/穿模命中的部件名
        # 单件预览时"未选中就压暗"没有意义：只有一个件，它就是主角。
        # 压暗会让浅色机身在深色底上变成一团灰，看不出曲面。
        self._single_part = False
        # 截面高亮（2026-11-07）：在机身某个截面的位置画一圈轮廓线，
        # 选中截面时显示，拖动它可改该截面的位置占比
        self._section_actor = None
        self._section_world = []      # 轮廓的世界坐标点
        self._section_meta = None     # {name, index, length, limits}
        self._section_from_mesh = False   # 当前截面轮廓是否来自真实网格切片
        self._drag = None             # 拖动中的状态
        # 显示模式（2026-11-07）：实体/线框、部件边界线、部件名称标注。
        # 三者互相独立：线框模式下不再叠边界线（会糊成一片）。
        self._display_mode = "surface"
        self._edges_on = False
        self._labels_on = False
        self._label_actors = {}       # 旧方案（VTK 3D 文字）保留键位兼容
        self._label_overlay = None    # 新的 Qt 覆盖层
        self._theme = theme.current_name()
        self._build_ui()

    # ---------- 初始化 ----------

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        if not self._enabled:
            lb = QLabel("3D 视图已禁用（--no-3d）")
            lb.setAlignment(Qt.AlignCenter)
            lay.addWidget(lb)
            self._off_label = lb
            (self._renderer, self._render_window) = (None, None)
            self._style_off_label()
            return

        from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
        self._interactor = QVTKRenderWindowInteractor(self)
        lay.addWidget(self._interactor)
        self._render_window = self._interactor.GetRenderWindow()
        # 关掉多重采样：多视口并存时（主视口 + 部件预览带），MSAA 的上下文
        # 共享会让 wglMakeCurrent 报 code 6（句柄无效），先出现的视口渲染失败。
        try:
            self._render_window.SetMultiSamples(0)
        except Exception:            # noqa: BLE001
            pass
        self._renderer = vtkRenderer()
        b1, b2 = theme.VIEW_BG, theme.VIEW_BG2
        self._renderer.SetBackground(*b1)
        self._renderer.SetBackground2(*b2)
        self._renderer.GradientBackgroundOn()
        self._render_window.AddRenderer(self._renderer)
        # 自定义交互样式：按下时若命中高亮的截面环，就走"拖动截面"而不是转相机
        style = _SectionDragStyle(self)
        self._interactor.SetInteractorStyle(style)
        # 空状态提示：**不能**用「透明 QLabel 直接叠在 VTK 原生窗口上」。
        # 原生窗口是独立 HWND，Qt 的透明子控件在那块矩形里不会被重绘，
        # 露出的是未初始化的黑像素——浅色主题下就是视口中间一条黑带
        # （2026-11-23 用户截图）。改成自带不透明背景的小卡片，
        # 卡片自己填色，无论底层是什么都不会再出黑块。
        self._placeholder = QFrame(self)
        self._placeholder.setObjectName("ViewEmpty")
        self._placeholder.setAttribute(Qt.WA_StyledBackground, True)
        pl = QVBoxLayout(self._placeholder)
        pl.setContentsMargins(18, 10, 18, 10)
        self._placeholder_text = QLabel("尚无几何 —— 点“重建模型”生成预览")
        self._placeholder_text.setAlignment(Qt.AlignCenter)
        pl.addWidget(self._placeholder_text)
        self._placeholder.hide()
        # 部件名称用 Qt 覆盖层画（VTK 的 3D 文本不支持中文）
        self._label_overlay = _PartLabels(self, self)
        self._label_overlay.setGeometry(self.rect())

    # ---------- 主题 ----------

    def _style_off_label(self):
        lb = getattr(self, "_off_label", None)
        if lb is not None:
            lb.setStyleSheet(
                f"color:{theme.TEXT_DIM};background:{theme.BG2};border-radius:6px")

    def set_theme(self, name):
        """切换视口配色：背景渐变 + 部件色 + 地面网格。"""
        self._theme = name if name in PALETTES else "dark"
        self._style_off_label()
        if not self._enabled or self._renderer is None:
            return
        self._renderer.SetBackground(*theme.VIEW_BG)
        self._renderer.SetBackground2(*theme.VIEW_BG2)
        if hasattr(self, "_placeholder"):
            # 卡片底色走全局 QSS（QFrame#ViewEmpty），这里只要重绘：
            # 它叠在原生窗口上，主题换了不主动 update 会留着旧底色
            self._placeholder.update()
        if hasattr(self, "_grid"):
            self._grid.GetProperty().SetColor(*theme.GRID)
        if getattr(self, "_overlay", None) is not None:
            # 角标层背景跟着主题走，否则浅色主题下左下角是一块黑方块
            self._overlay.SetBackground(*theme.VIEW_BG)
        self._apply_colors()
        # 名称标注的颜色是写死在标签上的，切主题必须重画，否则深色底上的浅字
        # 到了浅色主题会变成"白底白字"
        if self._labels_on:
            self._rebuild_labels()
        if getattr(self, "_label_overlay", None) is not None:
            self._label_overlay.update()
        self.render()

    def start(self):
        if self._enabled and self._render_window is not None:
            self._interactor.Initialize()
            self._renderer.ResetCamera()
            # 启动前若已经打开"显示坐标轴"，这里补建一次（角标必须在
            # interactor 初始化之后加 renderer 才稳）
            if getattr(self, "_axes_on", False):
                self.set_axes(True)
            self.render()
            self.ready.emit()

    # ---------- 数据 ----------

    def load_obj(self, path, groups=None, only=None, keep_view=False, data=None):
        """从 OBJ 重建场景。

        groups 为 [{group,name,role}]，来自构建结果的部件元数据；
        only 限定只加载哪些 group（部件单独预览用），None=全部；
        keep_view=True 时保留当前相机（参数微调后重载不至于跳回默认视角）。
        data 可直接传入已解析好的 OBJ 数据（{group: (points, tris)}），
        用于主视口与预览带共享同一次解析结果。

        **双缓冲**：新 actor 先在旁路建好，全部就绪后才替换旧 actor。
        旧写法是 `clear()` 先把场景清空再逐个 AddActor——中间那一帧
        场景里一个 actor 都没有，屏幕上出现整帧空白，用户看到的就是
        "改一下参数画面就闪一下"。现在旧场景一直留到新场景准备完毕，
        切换是原子的，看不到空白帧。
        """
        if not self._enabled or (path is None and data is None):
            return False
        if data is None:
            if path is None or not os.path.exists(path):
                return False
            try:
                data = read_obj_cached(path)
            except OSError as e:
                self.failed.emit(f"读取网格失败：{e}")
                return False

        meta = {g["group"]: g for g in (groups or [])}
        if path is not None:
            self._last_obj, self._last_groups = path, list(groups or [])
        self._only = set(only) if only else None

        # ---- 旁路构建：新 actor 先做好，暂时不加入渲染器 ----
        # 初始色必须取**当前主题**的调色板：这里以前固定用深色主题那套，
        # 浅色主题下首帧会先闪一下深色部件色，随后 _apply_colors() 才纠正。
        pal = PALETTES.get(self._theme, PALETTES["dark"])
        pending = []
        loaded = 0
        for gname, (points, tris) in data.items():
            if self._only is not None and gname not in self._only:
                continue
            if not tris:
                continue
            info = meta.get(gname, {})
            role = info.get("role", "")
            actor = self._make_actor(points, tris, pal.get(role, (0.7, 0.7, 0.7)))
            actor._flyui_role = role
            actor._flyui_name = info.get("name", gname)
            pending.append((gname, actor, info))
            loaded += 1

        if loaded == 0:
            # 真的没有几何可显示时才清空（老场景留着比空场景更可信）
            self.clear()
            self._show_placeholder()
            self.render()
            return False

        # ---- 原子切换：旧场景此刻才退出 ----
        old_actors = list(self._actors.values())
        for actor in old_actors:
            self._renderer.RemoveActor(actor)
            edges = getattr(actor, "_flyui_edges", None)
            if edges is not None:
                self._renderer.RemoveActor(edges)
        self._actors.clear()
        self._groups = []
        for gname, actor, info in pending:
            self._renderer.AddActor(actor)
            # 边界线是独立 actor（特征边），跟主体一起进出场景，
            # 这样显隐、剖切、选中态都不会出现"只有面没有线"的半截状态
            edges = getattr(actor, "_flyui_edges", None)
            if edges is not None:
                edges.PickableOff()
                self._renderer.AddActor(edges)
            self._actors[gname] = actor
            self._groups.append(info)
            self._apply_display(actor)

        self._placeholder.setVisible(False)
        if not keep_view:
            self._fit()
        else:
            self.render()
        # 重建几何换了新 actor：选中态与问题标红要重新贴上去，
        # 否则改一次参数、红色提示就没了（看起来像"问题被修好了"）。
        self._apply_colors()
        # 名称标注绑在 actor 上：几何换了必须重建，不然标签停在旧位置
        if self._labels_on:
            self._rebuild_labels()
        if getattr(self, "_label_overlay", None) is not None:
            self._label_overlay.update()
        # 重建几何会换成未剖切的新 actor：剖切状态要保持住，
        # 否则改一次参数剖切就悄悄失效了。
        if self._clip_frac is not None and loaded:
            self.set_clip(self._clip_frac)
        # 选中轮廓绑在 actor 的原始几何上：换了一批网格就必须重画，
        # 否则它还贴着上一版的位置（改参数后轮廓线"漂"在旧外形上）
        if loaded and getattr(self, "_highlight_name", None):
            self._rebuild_selection_outline(self._highlight_name)
        return loaded > 0

    def camera_state(self):
        """当前相机状态快照（测试与"视图是否被改动"判定用）。"""
        if not self._enabled or self._renderer is None:
            return {}
        cam = self._renderer.GetActiveCamera()
        pos, fp, up = cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp()
        dist = sum((pos[i] - fp[i]) ** 2 for i in range(3)) ** 0.5
        return {"position": pos, "focal": fp, "up": up, "distance": dist,
                "view_angle": cam.GetViewAngle()}

    def _make_actor(self, points, tris, color):
        vp = vtkPoints()
        vp.SetNumberOfPoints(len(points) // 3)
        for i in range(len(points) // 3):
            vp.SetPoint(i, points[i * 3], points[i * 3 + 1], points[i * 3 + 2])
        ca = vtkCellArray()
        for i in range(0, len(tris), 3):
            ca.InsertNextCell(3)
            ca.InsertCellPoint(tris[i])
            ca.InsertCellPoint(tris[i + 1])
            ca.InsertCellPoint(tris[i + 2])
        poly = vtkPolyData()
        poly.SetPoints(vp)
        poly.SetPolys(ca)

        normals = vtkPolyDataNormals()
        normals.SetInputData(poly)
        normals.SetFeatureAngle(50)
        normals.SplittingOn()
        normals.ConsistencyOn()
        normals.Update()

        mapper = vtkPolyDataMapper()
        mapper.SetInputConnection(normals.GetOutputPort())
        mapper.ScalarVisibilityOff()

        prop = vtkProperty()
        prop.SetColor(*color)
        prop.SetAmbient(0.25)
        prop.SetDiffuse(0.75)
        prop.SetSpecular(0.15)
        prop.SetSpecularPower(18)

        actor = vtkActor()
        actor.SetMapper(mapper)
        actor.SetProperty(prop)

        # 留一份"未被剖切污染"的原始几何快照。
        # 不能靠 mapper.GetInputConnection(0,0) 反查：剖切后 mapper 已经换成
        # 剖切管线，再取到的就是剖过的数据，反复剖会越剖越小、边界还会乱。
        actor._flyui_src = vtkPolyData()
        actor._flyui_src.DeepCopy(normals.GetOutput())
        actor._flyui_normals = normals     # 合上剖切时恢复原始渲染管线

        edges = vtkFeatureEdges()
        edges.SetInputConnection(normals.GetOutputPort())
        edges.BoundaryEdgesOff()
        edges.FeatureEdgesOn()
        edges.SetFeatureAngle(35)
        em = vtkPolyDataMapper()
        em.SetInputConnection(edges.GetOutputPort())
        ep = vtkProperty()
        ep.SetColor(0.10, 0.12, 0.15)
        ep.SetLineWidth(0.8)
        ea = vtkActor()
        ea.SetMapper(em)
        ea.SetProperty(ep)
        actor._flyui_edges = ea
        return actor

    # ---------- 显示模式 / 边界线 / 名称标注（2026-11-07） ----------

    def set_display_mode(self, mode):
        """surface=实体曲面，wireframe=线框。只改显示，不动几何。"""
        self._display_mode = "wireframe" if mode == "wireframe" else "surface"
        for actor in self._actors.values():
            self._apply_display(actor)
        self.render()

    def display_mode(self):
        return self._display_mode

    def set_edges_visible(self, on):
        """部件边界线（特征边）。与实体/线框正交，但线框模式下自动不叠。"""
        self._edges_on = bool(on)
        for actor in self._actors.values():
            self._apply_display(actor)
        self.render()

    def _apply_display(self, actor):
        prop = actor.GetProperty()
        if self._display_mode == "wireframe":
            prop.SetRepresentationToWireframe()
            prop.SetLineWidth(1.0)
        else:
            prop.SetRepresentationToSurface()
        edges = getattr(actor, "_flyui_edges", None)
        if edges is not None:
            # 线框模式整片都是边线，再叠特征边会糊成一坨黑
            show = self._edges_on and self._display_mode == "surface"
            edges.SetVisibility(1 if show else 0)

    def set_labels_visible(self, on):
        """部件名称标注（3D 广告牌文字，始终朝向相机）。"""
        self._labels_on = bool(on)
        self._rebuild_labels()

    def _rebuild_labels(self):
        """刷新部件名称（Qt 覆盖层，见 _PartLabels 的说明）。"""
        overlay = getattr(self, "_label_overlay", None)
        # 几何由 _build_ui / resizeEvent 维护，这里不碰（裸实例没有 rect()）
        if not self._labels_on or self._renderer is None or overlay is None:
            if overlay is not None:
                overlay.set_items([])
                overlay.hide()
            self.render()
            return
        items = []
        for actor in self._actors.values():
            name = getattr(actor, "_flyui_name", "")
            if not name:
                continue
            b = actor.GetBounds()        # xmin,xmax,ymin,ymax,zmin,zmax
            dz = max(1e-6, b[5] - b[4])
            # 放在包围盒顶部中心，再往上抬一点，免得压在几何上
            items.append((name, ((b[0] + b[1]) / 2.0, (b[2] + b[3]) / 2.0,
                                 b[5] + 0.03 * dz)))
        overlay.set_items(items)
        overlay.show()
        overlay.raise_()
        overlay.update()
        self.render()

    def _pick_at(self, pos):
        """在视口坐标处拾取部件，发出 partPicked。

        用 vtkCellPicker 而不是 vtkPropPicker：后者按包围盒判定，
        两块几何靠得近时会选中背景里那一件，用户会觉得"点这个选到那个"。
        """
        if not self._enabled or self._renderer is None:
            return
        picker = vtkCellPicker()
        picker.SetTolerance(0.005)
        try:
            picker.Pick(pos[0], pos[1], 0, self._renderer)
            actor = picker.GetActor()
        except Exception:                # noqa: BLE001
            return
        name = getattr(actor, "_flyui_name", "") if actor is not None else ""
        if actor is None:
            self.partPicked.emit("")     # 点空白 = 取消选中
            return
        if name:
            self.partPicked.emit(name)

    # ---------- 显示状态 ----------

    def set_parts_visible(self, visible_map):
        """visible_map: {name 或 group: bool}"""
        for gname, actor in self._actors.items():
            name = getattr(actor, "_flyui_name", gname)
            vis = visible_map.get(name, visible_map.get(gname, True))
            if self._clip_frac is not None:
                vis = False        # 剖切中：可见性由剖切状态决定，见 set_clip
            actor.SetVisibility(1 if vis else 0)
            edges = getattr(actor, "_flyui_edges", None)
            if edges is not None:
                edges.SetVisibility(1 if vis else 0)
        self.render()

    def set_part_highlight(self, name):
        """选中态着色。

        用"提亮 + 加强环境光"而不是换颜色：把整块面染成橙黄会和错误提示
        撞色，也盖掉了部件本身的颜色（用户分不清哪块是机身哪块是机翼）。
        这里只把选中件往自己颜色的亮部提，其余件压暗一档。
        """
        self._highlight_name = name
        self._apply_colors()
        self._rebuild_selection_outline(name)

    def _rebuild_selection_outline(self, name):
        """选中件的橙色"描边壳"（2026-11-16）。

        为什么还要一圈边：着色只是"提亮一档"，整机视角下主翼与平尾同色系，
        用户点完并不知道该看哪一块。

        实现用**背面壳体**而不是抽特征边：实测 vtkFeatureEdges 在机身这种光滑
        回转体上只抽出尾端那一圈端盖边（1318 个点里只出 48 个点的线），
        在画面上根本看不出来。改成把原几何整体放大 0.8%、只画背面
        （FrontfaceCulling）——正面的壳被剔掉，露出的一圈就贴在部件轮廓外面，
        这正是主流 3D 软件"选中描边"的做法，也不依赖 VTK 的 silhouette 模块
        （裁剪版 runtime 里没有 vtkFiltersHybrid）。
        """
        old = getattr(self, "_sel_actor", None)
        if old is not None:
            try:
                self._renderer.RemoveActor(old)
            except Exception:            # noqa: BLE001
                pass
            self._sel_actor = None
        if not name or self._renderer is None:
            self.render()
            return
        actor = None
        for a in self._actors.values():
            if getattr(a, "_flyui_name", "") == name:
                actor = a
                break
        src = getattr(actor, "_flyui_src", None) if actor is not None else None
        if src is None or src.GetNumberOfPoints() == 0:
            self.render()
            return
        try:
            mapper = vtkPolyDataMapper()
            mapper.SetInputData(src)
            mapper.ScalarVisibilityOff()
            prop = vtkProperty()
            dark = self._theme == "dark"
            prop.SetColor(*(1.0, 0.66, 0.12) if dark else (0.88, 0.42, 0.02))
            prop.SetLighting(False)
            prop.FrontfaceCullingOn()      # 只画背面 → 露在部件外的一圈壳
            sel = vtkActor()
            sel.SetMapper(mapper)
            sel.SetProperty(prop)
            b = actor.GetBounds()
            sel.SetOrigin((b[0] + b[1]) / 2.0, (b[2] + b[3]) / 2.0,
                          (b[4] + b[5]) / 2.0)
            sel.SetScale(1.008, 1.008, 1.008)
            sel.PickableOff()
            self._renderer.AddActor(sel)
            self._sel_actor = sel
        except Exception:                # noqa: BLE001  轮廓画不出来不影响选中本身
            self._sel_actor = None
        self.render()

    def set_issue_parts(self, names):
        """越界/穿模命中的部件着色（M2-06）。

        入参可以是 set（只标红）或 {name: "error"|"warn"}。
        后者才是现在用的：错误红、提示琥珀。以前一律染红，导致"尾翼力臂偏大"
        这种模板自带的提示和"两个件真的插在一起"看起来一样严重。
        """
        if isinstance(names, dict):
            self._issue_names = dict(names)
        else:
            self._issue_names = {n: "error" for n in (names or ())}
        self._apply_colors()

    def _apply_colors(self):
        pal = PALETTES.get(self._theme, PALETTES["dark"])
        ic = ISSUE_COLORS.get(self._theme, ISSUE_COLORS["dark"])
        dark = self._theme == "dark"
        # 边界线颜色跟主题走：深色主题下部件本身是浅色，边线要更深才看得见；
        # 浅色主题下部件是深色，边线反而要比部件更深一档才有对比。
        edge_color = (0.08, 0.09, 0.11) if dark else (0.20, 0.22, 0.26)
        for gname, actor in self._actors.items():
            name = getattr(actor, "_flyui_name", "")
            base = pal.get(getattr(actor, "_flyui_role", ""), (0.7, 0.7, 0.7))
            prop = actor.GetProperty()
            edges = getattr(actor, "_flyui_edges", None)
            if edges is not None:
                edges.GetProperty().SetColor(*edge_color)
            if name and name in self._issue_names:
                sev = self._issue_names.get(name) or "error"
                c = ic.get(sev, ic["error"])
                if name == self._highlight_name:
                    c = tuple(v + (1.0 - v) * 0.35 for v in c) if dark else \
                        tuple(v * 0.85 for v in c)
                prop.SetColor(*c)
                prop.SetAmbient(0.40 if name == self._highlight_name else 0.28)
                prop.SetDiffuse(0.85)
            elif name == self._highlight_name:
                if dark:
                    # 朝白色插值 45%，保留原色相
                    prop.SetColor(*[c + (1.0 - c) * 0.45 for c in base])
                    prop.SetAmbient(0.42)
                else:
                    # 浅色底上再提亮就跟背景糊在一起了，改成压深一档
                    prop.SetColor(*[c * 0.88 for c in base])
                    prop.SetAmbient(0.34)
                prop.SetDiffuse(0.85)
            else:
                if self._single_part:
                    prop.SetColor(*base)
                    prop.SetAmbient(0.32)
                    prop.SetDiffuse(0.90)
                elif dark:
                    # 0.62 压得太狠：深蓝主翼会糊成一团近黑，后掠角都看不清。
                    # 0.72 仍能区分"选中 / 未选中"，但翼面细节保得住。
                    prop.SetColor(*[c * 0.72 for c in base])
                    prop.SetAmbient(0.18)
                    prop.SetDiffuse(0.65)
                else:
                    # 浅色主题不做淡化：淡化后机身与白底几乎同色
                    prop.SetColor(*base)
                    prop.SetAmbient(0.26)
                    prop.SetDiffuse(0.72)
        self.render()

    def set_clip(self, frac):
        """纵向剖切（沿机身轴线、左右对称面 Y=0 切开）。frac ∈ (0,1)，None 关闭。

        为什么是纵向而不是横切：这里是构型设计，要看的是"机翼装在哪、尾翼
        什么布局、短舱挂在机翼什么位置"，这些都藏在机体内腔。纵向剖开一半，
        内腔直接露出来。横切只能看到一圈截面，对构型判断没有帮助。

        这里做的是"剖切 + 封口"，不是单纯把一半砍掉：
        1) vtkClipPolyData 砍完切口是敞开的，视角一偏就看穿壳体，屏幕上
           只剩几根线；
        2) 轮廓线 actor 没参与剖切，会留下整个部件的外框；
        3) 所以先在剖切面上把截面轮廓封成面，再贴上去——截面有面积，
           一眼能看出剖到了哪里。
        法向随相机走，转到哪一侧都保留靠近相机的那一半。
        """
        if not self._enabled:
            return
        if frac is None:
            self._clear_clip()
            return
        self._clip_frac = frac
        plane = vtkPlane()
        ymin, ymax = self._bbox_y()
        plane.SetOrigin(0, ymin + (ymax - ymin) * frac, 0)
        # 相机在哪一侧就保留哪一侧。默认视角偏 -Y，所以先生成的是左半边；
        # 用户转到右边会自动换成右半边，不会出现"整个部件都不见了"。
        cam = self._renderer.GetActiveCamera()
        py, fy = cam.GetPosition()[1], cam.GetFocalPoint()[1]
        sign = 1.0 if (py - fy) >= 0 else -1.0
        plane.SetNormal(0, sign, 0)

        for gname, actor in self._actors.items():
            src = getattr(actor, "_flyui_src", None)
            if src is None:
                continue
            clipper = vtkClipPolyData()
            clipper.SetInputData(src)
            clipper.SetClipFunction(plane)
            clipper.Update()

            # 截面轮廓 → 封口面。vtkCutter 切出来的是开放折线，必须走
            # ContourLoopExtraction 才能拼成多边形（直接用 vtkStripper
            # 得到 0 个面，切口会一直敞着）。
            cut = vtkCutter()
            cut.SetInputData(src)
            cut.SetCutFunction(plane)
            cut.Update()
            loop = vtkContourLoopExtraction()
            loop.SetInputData(cut.GetOutput())
            loop.Update()
            # 不要再过一遍 vtkTriangleFilter：它会把这里的多边形转成 0 个面
            # （多边形没有三角形联结信息），封口就白做了。直接给 mapper，
            # OpenGL 后端自己会三角化。
            cap = loop.GetOutput()

            app = vtkAppendPolyData()
            app.AddInputData(clipper.GetOutput())
            app.AddInputData(cap)
            app.Update()

            mapper = vtkPolyDataMapper()
            mapper.SetInputData(app.GetOutput())
            mapper.ScalarVisibilityOff()
            actor.SetMapper(mapper)

            prop = actor.GetProperty()
            prop.BackfaceCullingOff()
            prop.FrontfaceCullingOff()
            # 轮廓线是"整个部件"的外框，没跟着剖：留着会画出一条完整外形，
            # 把剖开的半个壳体罩在里面，看起来像模型只剩一根线。
            edges = getattr(actor, "_flyui_edges", None)
            if edges is not None:
                edges.SetVisibility(0)
        self.render()

    def _bbox_y(self):
        ys_min, ys_max = [], []
        for actor in self._actors.values():
            b = actor.GetBounds()
            ys_min.append(b[2])
            ys_max.append(b[3])
        if not ys_min:
            return (-1.0, 1.0)
        return (min(ys_min), max(ys_max))

    def _clear_clip(self):
        """关闭剖切：把原始渲染管线装回去（不重建几何，视角和选中态都不动）。"""
        for actor in self._actors.values():
            normals = getattr(actor, "_flyui_normals", None)
            if normals is None:
                continue
            mapper = vtkPolyDataMapper()
            mapper.SetInputConnection(normals.GetOutputPort())
            mapper.ScalarVisibilityOff()
            actor.SetMapper(mapper)
            prop = actor.GetProperty()
            prop.BackfaceCullingOn()
            prop.FrontfaceCullingOn()
            edges = getattr(actor, "_flyui_edges", None)
            if edges is not None and actor.GetVisibility():
                edges.SetVisibility(1)
        self._clip_frac = None
        self.render()

    def _bbox_x(self):
        xs_min, xs_max = [], []
        for actor in self._actors.values():
            b = actor.GetBounds()
            xs_min.append(b[0])
            xs_max.append(b[1])
        if not xs_min:
            return (0.0, 1.0)
        return (min(xs_min), max(xs_max))

    def scene_bounds(self):
        """所有可见 actor 的合并包围盒 (xmin,xmax,ymin,ymax,zmin,zmax)。"""
        bs = [a.GetBounds() for a in self._actors.values()]
        # 剔除退化包围盒（三个方向都为 0）。原来的条件是
        # `b[1]>b[0] or b[3]>b[2]`，运算符优先级让"只有 Z 方向有厚度"
        # 的件（薄板、单面片）被误删，取景时按不完整包围盒算距离。
        bs = [b for b in bs if b and (b[1] > b[0] or b[3] > b[2] or b[5] > b[4])]
        if not bs:
            return None
        return (min(b[0] for b in bs), max(b[1] for b in bs),
                min(b[2] for b in bs), max(b[3] for b in bs),
                min(b[4] for b in bs), max(b[5] for b in bs))

    def set_view(self, preset):
        """切到预设视角，并按模型实际尺寸把画面填满。

        不用 vtkRenderer.ResetCamera：它按包围球算距离，而机翼这种"又长又薄"
        的物体包围球远大于实际投影面积，结果就是模型缩在画面中间一小条。
        这里改成把包围盒投影到屏幕横竖两个方向，各自算需要的距离取大者。
        """
        if not self._enabled or preset not in VIEW_PRESETS:
            return
        self._sync_size()
        if getattr(self, "_label_overlay", None) is not None:
            self._label_overlay.setGeometry(self.rect())       # 取景前先确认宽高比是真实的
        direction, up = VIEW_PRESETS[preset]
        cam = self._renderer.GetActiveCamera()
        b = self.scene_bounds()
        if b is None:
            cam.SetPosition(*direction)
            cam.SetFocalPoint(0, 0, 0)
            cam.SetViewUp(*up)
            self.render()
            return
        c = ((b[0] + b[1]) / 2, (b[2] + b[3]) / 2, (b[4] + b[5]) / 2)
        n = _norm(direction)
        cam.SetViewUp(*up)
        cam.SetFocalPoint(*c)
        cam.SetPosition(c[0] + n[0] * 10.0, c[1] + n[1] * 10.0, c[2] + n[2] * 10.0)
        self._frame_distance(b, c, n, up)
        self.render()

    def _cloud(self, limit_per_actor=500):
        """取场景里实际顶点的抽样点。

        为什么不用包围盒：飞机是"细长十字"，包围盒是个 9×11×2.5 的大方块，
        按方块角点算距离，模型会缩成画面中间一小团。按真实顶点算才贴合。
        """
        pts = []
        for a in self._actors.values():
            m = a.GetMapper()
            if m is None:
                continue
            pd = m.GetInput()
            if pd is None or pd.GetNumberOfPoints() == 0:
                continue
            n = pd.GetNumberOfPoints()
            step = max(1, n // limit_per_actor)
            for i in range(0, n, step):
                pts.append(pd.GetPoint(i))
        return pts

    def _frame_distance(self, b, c, n, up, margin=1.06):
        """算出能把模型装进画面的相机距离。

        对每个点算"要在画面内至少需要多远"，取最大值。
        用点而不是包围盒角点，是因为机体形状远小于其包围盒。
        """
        cam = self._renderer.GetActiveCamera()
        right = _cross(n, up)
        if abs(sum(v * v for v in right)) < 1e-9:      # up 与视线平行，退化
            right = (0.0, 1.0, 0.0)
        right = _norm(right)
        up2 = _norm(_cross(right, n))
        fov = math.radians(cam.GetViewAngle() or 30.0)
        t = math.tan(fov / 2) or 0.268
        rw = self._render_window.GetSize() if self._render_window else (1, 1)
        aspect = (rw[0] / rw[1]) if rw and rw[1] else 1.0

        pts = self._cloud()
        if not pts:                                    # 拿不到点就退回包围盒角点
            pts = [(x, y, z) for x in (b[0], b[1])
                   for y in (b[2], b[3]) for z in (b[4], b[5])]

        need = 0.0
        for p in pts:
            v = (p[0] - c[0], p[1] - c[1], p[2] - c[2])
            xr = v[0] * right[0] + v[1] * right[1] + v[2] * right[2]
            yu = v[0] * up2[0] + v[1] * up2[1] + v[2] * up2[2]
            zn = v[0] * n[0] + v[1] * n[1] + v[2] * n[2]
            d = max(abs(xr) / (t * aspect), abs(yu) / t) + zn
            if d > need:
                need = d
        dist = max(need, 1e-6) * margin
        cam.SetFocalPoint(*c)
        cam.SetPosition(c[0] + n[0] * dist, c[1] + n[1] * dist, c[2] + n[2] * dist)
        self._renderer.ResetCameraClippingRange()
        cam.SetFocalPoint(*c)
        cam.SetPosition(c[0] + n[0] * dist, c[1] + n[1] * dist, c[2] + n[2] * dist)
        self._renderer.ResetCameraClippingRange()

    # ---------- 截面高亮与拖动（2026-11-07） ----------

    def show_section(self, name, index, length, params, limits=None):
        """在机身第 index 个截面（0 起）处画一圈高亮轮廓。

        **优先用真实网格切一刀**（2026-11-07 改）：视口里的机身就是 OpenVSP
        导出的那几百个三角面，切出来的轮廓与建模结果一致——圆角矩形、超椭圆、
        逐截面混合形状都不会画错。只有拿不到网格时（该部件没加载）才退回
        "按参数画轮廓"的兜底，并在提示里如实说明是示意。
        limits=(xmin, xmax) 限定拖动范围，避免截面越过相邻截面。
        """
        if not self._enabled or self._renderer is None:
            return
        i = int(index) + 1                     # 参数键从 1 起
        def g(k, d=None):
            v = params.get("sec%d_%s" % (i, k))
            return d if v is None else v
        xloc = float(g("xloc", 0.0) or 0.0)
        x = xloc * float(length)
        zoff = float(g("zoff", 0.0) or 0.0)
        shape = params.get("sec%d_shape" % i) or "椭圆"
        cut = self._section_cut(name, x)
        if cut is not None:
            self._draw_section_cut(cut)
            self._section_from_mesh = True
        else:
            pts = self._section_outline(shape, g, x, zoff)
            self._draw_section(pts)
            self._section_from_mesh = False
        self._section_meta = {"name": name, "index": int(index),
                              "length": float(length), "limits": limits,
                              "from_mesh": self._section_from_mesh}
        self.render()

    def show_wing_section(self, name, index, params):
        """在翼面第 index 段的**梢部站位**画一圈真实切片（2026-11-16）。

        翼面的"截面"是沿展向的站（XSec），不是机身那种"沿机身轴线的站位环"，
        所以切片法线是 +Y、位置 = 前面各段展长之和。切的是真实网格，所以
        后掠、上反、翼型、扭转全都体现在轮廓里，比按参数画图靠谱。
        主翼/平尾是镜像件，切 +Y 那一侧即可（两侧同形）。
        """
        if not self._enabled or self._renderer is None:
            return
        try:
            n = int(index)
        except (TypeError, ValueError):
            n = 1
        y = 0.0
        for k in range(1, n + 1):
            y += float(params.get("sec%d_span" % k) or 0.0)
        if y <= 1e-6:
            self.clear_section()
            return
        # 站位不能落在翼尖之外/之上：参数里的分段展长之和可能比实际半展略大
        # （镜像件按半展建，端部还有翼尖小翼），切在模型外面就一条线都切不出来。
        # 所以按该件真实网格的 Y 上界夹一次，再往里收 0.3%。
        ymax = 0.0
        for a in self._actors.values():
            if getattr(a, "_flyui_name", "") == name:
                ymax = abs(a.GetBounds()[3])
                break
        # 一个"翼段"有内外两个站位，两个都画：只有外站位时，梢段那圈往往
        # 又小又贴翼尖，整机视角下基本看不见是谁（2026-11-16 实测）。
        stations = []
        if n > 1:
            inner = y - float(params.get("sec%d_span" % n) or 0.0)
            if inner > 1e-6:
                stations.append(inner)
        stations.append(y)
        if ymax > 1e-6:
            stations = [min(v, ymax * 0.997) for v in stations]
        polys = []
        for yy in stations:
            cut = self._section_cut(name, yy, axis="y")
            if cut is not None:
                polys.append(cut)
        if not polys:
            self.clear_section()
            return
        merged = polys[0]
        if len(polys) > 1:
            app = vtkAppendPolyData()
            for item in polys:
                app.AddInputData(item)
            app.Update()
            merged = app.GetOutput()
        self._draw_section_cut(merged)
        self._section_from_mesh = True
        self._section_meta = {"name": name, "index": int(index),
                              "length": y, "limits": None, "from_mesh": True}
        self.render()

    def _section_cut(self, name, x, axis="x"):
        """在 x（或 axis='y' 的 y）处切目标部件的真实网格，返回切割结果。"""
        actor = None
        for a in self._actors.values():
            if getattr(a, "_flyui_name", "") == name:
                actor = a
                break
        if actor is None:
            return None
        src = getattr(actor, "_flyui_src", None)
        if src is None or src.GetNumberOfPoints() == 0:
            return None
        plane = vtkPlane()
        if axis == "y":
            # 翼面截面是沿展向切的：法线取 +Y，切面对应"某一站的翼型剖面"。
            # 主翼是镜像件，切在 +Y 一侧即可（-Y 是镜像出来的另一半，同形）。
            plane.SetOrigin(0.0, float(x), 0.0)
            plane.SetNormal(0.0, 1.0, 0.0)
        else:
            plane.SetOrigin(float(x), 0.0, 0.0)
            plane.SetNormal(1.0, 0.0, 0.0)
        cutter = vtkCutter()
        cutter.SetInputData(src)
        cutter.SetCutFunction(plane)
        cutter.Update()
        out = cutter.GetOutput()
        if out is None or out.GetNumberOfPoints() < 3:
            return None
        return out

    def _draw_section_cut(self, poly):
        """把切割结果画成高亮轮廓（直接用线段，不必重新排序成闭环）。"""
        self._remove_section_actor()
        mapper = vtkPolyDataMapper()
        mapper.SetInputData(poly)
        mapper.ScalarVisibilityOff()
        # 切出来的线段原本**贴在部件表面上**，深度值与面几乎相等 → z-fighting，
        # 整机视角下只剩零星几段橙色（2026-11-16 实测）。这里把线段整体朝相机
        # 拉近一点（polygon offset），轮廓才会完整浮在表面上。
        mapper.SetResolveCoincidentTopologyToPolygonOffset()
        mapper.SetRelativeCoincidentTopologyLineOffsetParameters(0, -4)
        actor = vtkActor()
        actor.SetMapper(mapper)
        actor.PickableOff()
        prop = actor.GetProperty()
        prop.SetColor(1.0, 0.55, 0.05)
        prop.SetLineWidth(3.2)
        prop.SetLighting(False)
        self._renderer.AddActor(actor)
        self._section_actor = actor
        pts = poly.GetPoints()
        self._section_world = [tuple(pts.GetPoint(i))
                               for i in range(pts.GetNumberOfPoints())]

    def _remove_section_actor(self):
        if self._section_actor is not None:
            self._renderer.RemoveActor(self._section_actor)
        self._section_actor = None

    def _section_outline(self, shape, g, x, zoff, segments=72):
        """按形状生成轮廓点（X 固定，点在 Y-Z 平面内）。"""
        d = float(g("diameter", 0.0) or 0.0)
        w = float(g("width", d or 1.0) or 1.0)
        h = float(g("height", d or 1.0) or 1.0)
        if shape == "点":
            r = 0.06
            return [(x, -r, zoff - r), (x, r, zoff + r),
                    (x, r, zoff - r), (x, -r, zoff + r)]
        if shape == "圆角矩形":
            r = min(float(g("corner_radius", 0.0) or 0.0), min(w, h) / 2.0)
            hw, hh = w / 2.0, h / 2.0
            pts = []
            for cx, cz, a0 in ((hw - r, hh - r, 0.0),
                               (-(hw - r), hh - r, math.pi / 2),
                               (-(hw - r), -(hh - r), math.pi),
                               (hw - r, -(hh - r), 1.5 * math.pi)):
                for k in range(7):
                    a = a0 + (math.pi / 2) * k / 6.0
                    pts.append((x, cx + r * math.cos(a),
                                cz + r * math.sin(a) + zoff))
            return pts
        # 圆 / 椭圆 / 超椭圆：用超椭圆公式，指数 2 就是椭圆
        if shape == "圆":
            w = h = d or min(w, h)
            m = n = 2.0
        else:
            m = float(g("m_exp", 2.0) or 2.0)
            n = float(g("n_exp", 2.0) or 2.0)
        pts = []
        for k in range(segments + 1):
            t = 2.0 * math.pi * k / segments
            c, s_ = math.cos(t), math.sin(t)
            y = (w / 2.0) * math.copysign(abs(c) ** (2.0 / n), c)
            z = (h / 2.0) * math.copysign(abs(s_) ** (2.0 / m), s_)
            pts.append((x, y, z + zoff))
        return pts

    def _draw_section(self, pts):
        if self._section_actor is not None:
            self._renderer.RemoveActor(self._section_actor)
            self._section_actor = None
        self._section_world = list(pts or [])
        if not pts:
            return
        vp = vtkPoints()
        for p in pts:
            vp.InsertNextPoint(*p)
        ca = vtkCellArray()
        ca.InsertNextCell(len(pts))
        for i in range(len(pts)):
            ca.InsertCellPoint(i)
        poly = vtkPolyData()
        poly.SetPoints(vp)
        poly.SetLines(ca)
        mapper = vtkPolyDataMapper()
        mapper.SetInputData(poly)
        mapper.ScalarVisibilityOff()
        actor = vtkActor()
        actor.SetMapper(mapper)
        prop = actor.GetProperty()
        # 琥珀色：深底亮、浅底也认得出；不与"选中高亮（提亮）"和"错误红"撞色
        prop.SetColor(0.98, 0.62, 0.12)
        prop.SetLineWidth(2.5)
        prop.SetLighting(False)
        actor.PickableOff()
        self._renderer.AddActor(actor)
        self._section_actor = actor

    def clear_section(self):
        if self._section_actor is not None and self._renderer is not None:
            self._renderer.RemoveActor(self._section_actor)
        self._section_actor = None
        self._section_world = []
        self._section_meta = None
        self._drag = None
        self.render()

    def _proj(self, p):
        """世界坐标 → 屏幕像素（y 轴与鼠标事件同向，从下往上）。"""
        from vtkmodules.vtkRenderingCore import vtkCoordinate
        c = vtkCoordinate()
        c.SetCoordinateSystemToWorld()
        c.SetValue(*p)
        return c.GetComputedDisplayValue(self._renderer)

    def _section_press(self):
        """按下时若光标贴着截面环，则进入拖动（返回 True 表示已接管）。"""
        if not self._section_world or self._interactor is None:
            return False
        # 只有机身截面能拖（它沿机身轴线移动，limits 限定在相邻两站之间）。
        # 翼面截面是展向站，拖动没有意义——不给 limits 就表示"只看不拖"。
        if (self._section_meta or {}).get("limits") is None:
            return False
        pos = self._interactor.GetEventPosition()
        best = 1e9
        for p in self._section_world[::3]:
            d = self._proj(p)
            best = min(best, ((d[0] - pos[0]) ** 2 + (d[1] - pos[1]) ** 2) ** 0.5)
        if best > 14.0:                     # 14 px 以内才算抓到
            return False
        x = self._section_world[0][0]
        p0 = self._proj((x, 0.0, 0.0))
        p1 = self._proj((x + 1.0, 0.0, 0.0))
        per_m = (p1[0] - p0[0]) or 1.0      # 每米对应多少像素（含方向）
        self._drag = {"px": pos[0], "x": x, "per_m": per_m}
        return True

    def _section_move(self):
        if not self._drag:
            return False
        pos = self._interactor.GetEventPosition()
        dx = pos[0] - self._drag["px"]
        nx = self._drag["x"] + dx / self._drag["per_m"]
        lim = (self._section_meta or {}).get("limits")
        if lim:
            nx = max(lim[0], min(lim[1], nx))
        shift = nx - self._section_world[0][0]
        self._draw_section([(p[0] + shift, p[1], p[2]) for p in self._section_world])
        self.render()
        return True

    def _section_release(self):
        if not self._drag:
            return False
        self._drag = None
        meta = self._section_meta or {}
        length = meta.get("length") or 0.0
        if length > 1e-9 and meta.get("name") and self._section_world:
            # 松手才提交：拖动过程中不重建（一次重建约 0.7 s，拖不动）
            self.sectionDragged.emit(meta["name"], int(meta["index"]),
                                     self._section_world[0][0] / length)
        return True

    def set_grid(self, on):
        if not self._enabled:
            return
        if on and not hasattr(self, "_grid"):
            from vtkmodules.vtkFiltersSources import vtkPlaneSource
            self._grid = _make_grid_actor()
            self._renderer.AddActor(self._grid)
        elif hasattr(self, "_grid"):
            self._grid.SetVisibility(1 if on else 0)
        self.render()

    def set_axes(self, on):
        """坐标轴示意：**只在视口左下角放一块随动三轴**。

        历史（2026-11-08）：
          - 世界原点的大轴整根埋在机身里（原点在机头、机体沿 +X/+Z 展开），
            看不到；后来换成左下角角标，大轴又没删干净、把飞机挡掉了；
          - 现在只保留左下角这一块，并且**跟着视角一起转**。
        """
        self._axes_on = bool(on)
        if not self._enabled:
            return
        if on and self._ensure_axes_overlay():
            self._overlay_axes.SetVisibility(1)
        elif getattr(self, "_overlay_axes", None) is not None:
            self._overlay_axes.SetVisibility(0)
        self.render()

    def _ensure_axes_overlay(self):
        """左下一小块随动三轴（自己搭，不用 vtkOrientationMarkerWidget）。

        **踩过的坑**：裁剪过的 runtime 里**没有 `vtkInteractionWidgets` 模块**
        （整个 vtkmodules 只剩 28 个），`vtkOrientationMarkerWidget` import
        直接抛 ModuleNotFoundError，异常被 try 吞掉 —— 角标一次也没建出来，
        表现就是"预览区缺少随动的坐标轴"。

        所以自己搭：独立 renderer 占视口左下角一小块（layer 1），
        正交投影 + 固定平行尺度 → 大小恒定；相机朝向由主相机的
        ModifiedEvent 实时同步 → **转视角时角标跟着转**。
        """
        if getattr(self, "_overlay", None) is not None:
            return True
        rw = getattr(self, "_render_window", None)
        if rw is None:
            return False
        try:
            from vtkmodules.vtkRenderingAnnotation import vtkAxesActor
            ov = vtkRenderer()
            ov.SetViewport(0.005, 0.005, 0.17, 0.24)
            ov.InteractiveOff()
            ov.SetLayer(1)
            ov.SetBackground(*theme.VIEW_BG)
            ov.SetBackgroundAlpha(0.0)      # 尽量透明，不遮模型
            rw.SetNumberOfLayers(2)
            rw.AddRenderer(ov)

            ax = vtkAxesActor()
            ax.SetTotalLength(1.0, 1.0, 1.0)
            ax.SetNormalizedShaftLength(0.8, 0.8, 0.8)
            ax.SetNormalizedTipLength(0.2, 0.2, 0.2)
            # 只写 X/Y/Z：vtkAxesActor 的标签走 FreeType，中文渲染不出来
            # （实测写"X 纵向"只画出"X"）。方向含义见参数面板的「X 位置（纵向）」。
            ax.SetXAxisLabelText("X")
            ax.SetYAxisLabelText("Y")
            ax.SetZAxisLabelText("Z")
            for cap in (ax.GetXAxisCaptionActor2D(), ax.GetYAxisCaptionActor2D(),
                        ax.GetZAxisCaptionActor2D()):
                try:
                    cap.GetCaptionTextProperty().SetFontSize(14)
                    cap.GetCaptionTextProperty().SetBold(True)
                except Exception:          # noqa: BLE001
                    pass
            ov.AddActor(ax)

            oc = ov.GetActiveCamera()
            oc.ParallelProjectionOn()      # 正交：模型再大，角标也是这个大小
            oc.SetParallelScale(0.72)
            self._overlay = ov
            self._overlay_axes = ax
            self._sync_overlay_camera()

            # 主相机一动 → 角标朝向跟着动（这就是"随动"）
            mc = self._renderer.GetActiveCamera() if self._renderer else None
            if mc is not None:
                mc.AddObserver("ModifiedEvent", self._on_main_cam_modified)
            # 不用再挂 RenderEvent：Render() 本身就会按 layer 渲染所有 renderer
            return True
        except Exception:                  # noqa: BLE001
            self._overlay = None
            return False

    def _on_main_cam_modified(self, *_args):
        self._sync_overlay_camera()

    def _sync_overlay_camera(self):
        """把角标相机摆成与主相机**同一个朝向**（焦点固定、正交、尺度固定）。"""
        ov = getattr(self, "_overlay", None)
        if ov is None or self._renderer is None:
            return
        if getattr(self, "_axes_sync_guard", False):
            return                       # 防重入：这里改相机也会触发 Modified
        mc = self._renderer.GetActiveCamera()
        if mc is None:
            return
        self._axes_sync_guard = True
        try:
            d = mc.GetDirectionOfProjection()     # 相机 → 焦点的单位向量
            up = mc.GetViewUp()
            oc = ov.GetActiveCamera()
            oc.SetFocalPoint(0.0, 0.0, 0.0)
            oc.SetPosition(-d[0] * 6.0, -d[1] * 6.0, -d[2] * 6.0)
            oc.SetViewUp(*up)
            oc.OrthogonalizeViewUp()
            oc.SetParallelScale(0.72)
        finally:
            self._axes_sync_guard = False

    def _fit(self):
        """适配视图：等轴测方向，按实际包围盒填满画面。"""
        if not self._enabled or self._renderer is None:
            return
        self.set_view("iso")

    def reset_camera(self):
        self._fit()

    def _place_placeholder(self):
        """把空状态卡片摆到视口正中（尺寸按内容自适应）。"""
        ph = getattr(self, "_placeholder", None)
        if ph is None:
            return
        hint = ph.sizeHint()
        w = min(hint.width(), max(120, self.width() - 24))
        h = hint.height()
        ph.setGeometry(max(0, (self.width() - w) // 2),
                       max(0, (self.height() - h) // 2), w, h)

    def _show_placeholder(self):
        ph = getattr(self, "_placeholder", None)
        if ph is None:
            return
        self._place_placeholder()
        ph.show()
        ph.raise_()          # 必须压在原生 VTK 窗口之上

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if getattr(self, "_placeholder", None) is not None \
                and self._placeholder.isVisible():
            self._place_placeholder()
        # 把 Qt 控件的真实尺寸同步给 VTK 渲染窗口。
        # 不同步的后果很隐蔽：VTK 一直按初始的 300×300 算出宽高比 1:1，
        # 而控件实际是宽屏，取景算距离时用的 aspect 是错的，模型只会占
        # 画面中间一部分，看起来"怎么调都不铺满"。
        self._sync_size()

    def _sync_size(self):
        """把当前控件尺寸推给 VTK 渲染窗口（只在尺寸真的不一致时才动）。

        注意不要在里面再调用 self._interactor.resize()：那会再次触发
        resizeEvent，形成递归。直接 SetSize 就够了。
        """
        if not self._enabled or self._render_window is None:
            return
        w = max(1, self._interactor.width())
        h = max(1, self._interactor.height())
        # 布局还没跑完时 interactor 停在 100×30 的默认值，按这个算宽高比
        # 会把取景算歪。这种情况下退回用视口控件自身的尺寸。
        if w <= 100 and h <= 30:
            w, h = max(1, self.width()), max(1, self.height())
        if tuple(self._render_window.GetSize()) != (w, h):
            self._render_window.SetSize(w, h)

    def render(self, force=False):
        # 隐藏/零尺寸时不必渲染：两个 QVTK 视口一起刷会抢 OpenGL 上下文
        # （现场日志里成片的 wglMakeCurrent code 2004），重建连发时更明显。
        # 不可见的窗口渲染出来也没人看，直接跳过（2026-11-15）。
        if not force and (not self.isVisible() or self.width() <= 1
                          or self.height() <= 1):
            return
        if self._enabled and self._render_window is not None:
            # Render() 会自动按 layer 顺序渲染所有 renderer（SetNumberOfLayers(2)
            # 之后角标层也会画）。**不能用 RenderAllLayers**：vtkWin32OpenGLRenderWindow
            # 根本没有这个方法，调用直接 AttributeError、整条渲染链断掉
            # —— 这就是"预览区看不到东西"的元凶（2026-11-08 实测）。
            self._render_window.Render()
            if self._labels_on and getattr(self, "_label_overlay", None) is not None:
                # 相机变了，标签的世界→屏幕换算要重算
                self._label_overlay.update()

    def clear(self):
        if not self._enabled:
            return
        for actor in list(self._actors.values()):
            self._renderer.RemoveActor(actor)
            edges = getattr(actor, "_flyui_edges", None)
            if edges is not None:
                self._renderer.RemoveActor(edges)
        for a in list(self._label_actors.values()):
            try:
                self._renderer.RemoveActor(a)
            except Exception:            # noqa: BLE001
                pass
        self._label_actors = {}       # 旧方案（VTK 3D 文字）保留键位兼容
        self._label_overlay = None    # 新的 Qt 覆盖层
        # 选中轮廓挂在旧几何上，几何清空后必须一起摘掉，否则它会在空场景里
        # 留一圈"幽灵线"（actor 本身还在 renderer 里）
        if getattr(self, "_sel_actor", None) is not None:
            try:
                self._renderer.RemoveActor(self._sel_actor)
            except Exception:        # noqa: BLE001
                pass
            self._sel_actor = None
        self._actors.clear()
        self._groups.clear()
        if hasattr(self, "_placeholder"):
            self._show_placeholder()

    def screenshot(self, path):
        if not self._enabled or self._render_window is None:
            return False
        w2i = None
        try:
            from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter
            from vtkmodules.vtkIOImage import vtkPNGWriter
            w2i = vtkWindowToImageFilter()
            w2i.SetInput(self._render_window)
            w2i.ReadFrontBufferOff()
            w2i.Update()
            wr = vtkPNGWriter()
            wr.SetFileName(path)
            wr.SetInputConnection(w2i.GetOutputPort())
            wr.Write()
            return os.path.exists(path)
        except Exception:
            return False


class _PartLabels(QWidget):
    """部件名称覆盖层：用 Qt 在 3D 视口上叠一层文字。

    为什么不用 vtkBillboardTextActor3D：**VTK 的文本只渲染 ASCII**。
    实测把 "机身 Fuselage" 交给 vtkBillboardTextActor3D，只画出 "Fuselage"；
    换成 msyh.ttc / Deng.ttf 指定字体文件也一样 —— 中文字形一律空白。
    所以改成 Qt 覆盖层：QPainter 画字，中文一定正常。

    位置每帧重算（世界坐标 → 显示坐标），随相机一起动。
    """

    def __init__(self, parent, viewport):
        super().__init__(parent)
        self._vp = viewport
        self._items = []            # [(名字, (x, y, z))]
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.hide()

    def set_items(self, items):
        self._items = items or []
        self.update()

    def paintEvent(self, _ev):      # noqa: N802  Qt 命名
        ren = getattr(self._vp, "_renderer", None)
        if ren is None or not self._items:
            return
        dark = getattr(self._vp, "_theme", "dark") == "dark"
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setRenderHint(QPainter.TextAntialiasing, True)
            f = QFont()
            f.setPixelSize(12)
            f.setBold(True)
            p.setFont(f)
            fg = QColor(238, 241, 245) if dark else QColor(24, 30, 40)
            bg = QColor(12, 16, 22, 150) if dark else QColor(255, 255, 255, 190)
            h = max(1, self.height())
            for name, (wx, wy, wz) in self._items:
                ren.SetWorldPoint(wx, wy, wz, 1.0)
                ren.WorldToDisplay()
                dx, dy, _dz = ren.GetDisplayPoint()
                # VTK 显示坐标原点在左下，Qt 在左上
                cx = int(dx)
                cy = int(h - dy)
                w = max(56, 8 * len(name) + 16)
                box = QRect(cx - w // 2, cy - 22, w, 18)
                p.setPen(Qt.NoPen)
                p.setBrush(bg)
                p.drawRoundedRect(box, 4, 4)
                p.setPen(fg)
                p.drawText(box, Qt.AlignCenter, name)
        finally:
            p.end()

    def apply_theme(self):
        self.update()


class _SectionDragStyle(vtkInteractorStyleTrackballCamera):
    """命中截面环时拖动截面，否则保持默认的相机操作。

    用子类覆盖 OnLeftButtonDown/Move/Up 而不是加 observer：
    vtkInteractorStyle 是在 ProcessEvents 里回调这些虚函数的，
    Python 子类覆盖后能直接拦住"按下就开始转相机"的默认行为。
    """

    def __init__(self, host):
        self._host = host
        # 单击拾取：按下记位置，抬起时若没移动过（且不在拖截面）就当作点选。
        # 阈值 4 px：手抖 1~2 px 仍算点击，转视角的拖动一定超过这个量。
        self._press = None
        self._moved = False
        super().__init__()

    def OnLeftButtonDown(self):
        iren = self.GetInteractor()
        self._press = tuple(iren.GetEventPosition()) if iren is not None else None
        self._moved = False
        if self._host._section_press():
            return
        super().OnLeftButtonDown()

    def OnMouseMove(self):
        if self._host._section_move():
            return
        if self._press is not None:
            iren = self.GetInteractor()
            if iren is not None:
                x, y = iren.GetEventPosition()
                if abs(x - self._press[0]) + abs(y - self._press[1]) > 4:
                    self._moved = True
        super().OnMouseMove()

    def OnLeftButtonUp(self):
        if self._host._section_release():
            self._press = None
            return
        super().OnLeftButtonUp()
        click = (self._press is not None and not self._moved)
        pos, self._press = self._press, None
        if click and pos is not None:
            self._host._pick_at(pos)


def _norm(v):
    n = sum(c * c for c in v) ** 0.5 or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _make_grid_actor():
    from vtkmodules.vtkFiltersSources import vtkPlaneSource
    from vtkmodules.vtkFiltersCore import vtkPolyDataNormals
    plane = vtkPlaneSource()
    plane.SetXResolution(20)
    plane.SetYResolution(20)
    plane.SetOrigin(-20, -20, 0)
    plane.SetPoint1(20, -20, 0)
    plane.SetPoint2(-20, 20, 0)
    m = vtkPolyDataMapper()
    m.SetInputConnection(plane.GetOutputPort())
    p = vtkProperty()
    p.SetColor(*getattr(theme, "GRID", (0.22, 0.26, 0.32)))
    p.SetRepresentationToWireframe()
    p.SetLineWidth(0.5)
    a = vtkActor()
    a.SetMapper(m)
    a.SetProperty(p)
    return a


def _read_obj(path):
    """独立的最小 OBJ 读取（视图层不依赖 infra，避免跨层引用）。

    重要：OBJ 的面索引是全文件连续的（第二个 g 之后从上一组末尾继续编号）。
    这里必须维护全局顶点基址并减去它，否则第二组起索引全部越界，
    VTK 会把非法索引写进内部数组，表现为 malloc 崩溃而不是报错。
    """
    out = {}
    cur = None
    vbase = 0            # 当前组第一个顶点在全局 1-based 编号中的偏移
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("g "):
                cur = line[2:].strip()
                out[cur] = ([], [])
                vbase = sum(len(v[0]) // 3 for k, v in out.items() if k != cur)
            elif line.startswith("v ") and cur is not None:
                parts = line.split()
                out[cur][0].extend((float(parts[1]), float(parts[2]), float(parts[3])))
            elif line.startswith("f ") and cur is not None:
                npt = len(out[cur][0]) // 3
                raw = [int(tok.split("/")[0]) for tok in line.split()[1:]]
                # 同时兼容全局编号与"组内从 1 起"两种写法
                idx = [t - 1 for t in raw] if max(raw) > vbase + npt else [t - 1 - vbase for t in raw]
                if min(idx) < 0 or max(idx) >= npt:
                    continue        # 坏面直接丢弃，绝不让越界索引进入 VTK
                for k in range(1, len(idx) - 1):
                    out[cur][1].extend((idx[0], idx[k], idx[k + 1]))
    return {k: v for k, v in out.items()}


# OBJ 解析缓存。主视口与预览带读的是同一个文件，解析一次即可：
# 5 万面的 OBJ 解析要几十毫秒，两个视口各解析一次就是白花的开销，
# 改一个参数重建一次，这个开销乘以防抖次数后就是"卡"的主要来源。
# 缓存以 (路径, mtime, size) 为键：文件换了立刻失效，不会读到旧数据。
_OBJ_CACHE = {}
_OBJ_CACHE_MAX = 4          # 只留最近几份，避免长时间运行后内存膨胀


def read_obj_cached(path):
    """带缓存的 OBJ 读取。文件变了（mtime/size 不同）自动重新解析。"""
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_mtime, st.st_size)
    except OSError:
        return _read_obj(path)
    hit = _OBJ_CACHE.get(key)
    if hit is not None:
        return hit
    data = _read_obj(path)
    if len(_OBJ_CACHE) >= _OBJ_CACHE_MAX:
        # 丢弃最旧的一条（dict 保序）
        _OBJ_CACHE.pop(next(iter(_OBJ_CACHE)))
    _OBJ_CACHE[key] = data
    return data

