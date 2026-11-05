"""3D 视口（宿主层，VTK 原生渲染）。

设计约定：
- 视口只认"数据"：set_mesh(path) 读 OBJ，不参与任何建模逻辑；
- 剖切、着色、显隐都是显示状态，不回写 Case；
- 无 GPU / 无显示环境时优雅降级（提供 --no-3d），不得让主窗口启动失败。
"""

from __future__ import annotations

import os
import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QSizePolicy

# 只 import 用到的 VTK 子模块（体积红线：禁止 import vtkmodules.all）
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkRenderingCore import (
    vtkActor, vtkPolyDataMapper, vtkRenderer, vtkRenderWindow, vtkRenderWindowInteractor,
    vtkProperty,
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

# 部件配色（按 role），保持整个界面一致
ROLE_COLORS = {
    "fuselage": (0.86, 0.88, 0.92),
    "main_wing": (0.29, 0.56, 0.85),
    "htail": (0.36, 0.72, 0.66),
    "vtail": (0.36, 0.72, 0.66),
    "pod": (0.85, 0.55, 0.30),
}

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

    def __init__(self, parent=None, enable=True):
        super().__init__(parent)
        self.setMinimumSize(320, 240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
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
        self._build_ui()

    # ---------- 初始化 ----------

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        if not self._enabled:
            lb = QLabel("3D 视图已禁用（--no-3d）")
            lb.setAlignment(Qt.AlignCenter)
            lb.setStyleSheet("color:#8b93a1;background:#12161d;border-radius:6px")
            lay.addWidget(lb)
            (self._renderer, self._render_window) = (None, None)
            return

        from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
        self._interactor = QVTKRenderWindowInteractor(self)
        lay.addWidget(self._interactor)
        self._render_window = self._interactor.GetRenderWindow()
        self._renderer = vtkRenderer()
        self._renderer.SetBackground(0.070, 0.086, 0.114)
        self._renderer.SetBackground2(0.16, 0.19, 0.25)
        self._renderer.GradientBackgroundOn()
        self._render_window.AddRenderer(self._renderer)
        style = vtkInteractorStyleTrackballCamera()
        self._interactor.SetInteractorStyle(style)
        self._placeholder = QLabel(self)
        self._placeholder.setText("尚无几何 —— 点“重建模型”生成预览")
        self._placeholder.setAlignment(Qt.AlignCenter)
        self._placeholder.setStyleSheet(
            "color:#8b95a1;font-size:14px;background:transparent;")
        self._placeholder.setGeometry(0, 0, 400, 30)
        self._placeholder.hide()

    def start(self):
        if self._enabled and self._render_window is not None:
            self._interactor.Initialize()
            self._renderer.ResetCamera()
            self._render_window.Render()
            self.ready.emit()

    # ---------- 数据 ----------

    def load_obj(self, path, groups=None, only=None, keep_view=False):
        """从 OBJ 重建场景。

        groups 为 [{group,name,role}]，来自构建结果的部件元数据；
        only 限定只加载哪些 group（部件单独预览用），None=全部；
        keep_view=True 时保留当前相机（参数微调后重载不至于跳回默认视角）。
        """
        if not self._enabled or path is None or not os.path.exists(path):
            return False
        try:
            data = _read_obj(path)
        except OSError as e:
            self.failed.emit(f"读取网格失败：{e}")
            return False

        meta = {g["group"]: g for g in (groups or [])}
        self._last_obj, self._last_groups = path, list(groups or [])
        self._only = set(only) if only else None
        self.clear()
        loaded = 0
        for gname, (points, tris) in data.items():
            if self._only is not None and gname not in self._only:
                continue
            if not tris:
                continue
            info = meta.get(gname, {})
            role = info.get("role", "")
            actor = self._make_actor(points, tris, ROLE_COLORS.get(role, (0.7, 0.7, 0.7)))
            actor._flyui_role = role
            actor._flyui_name = info.get("name", gname)
            self._renderer.AddActor(actor)
            self._actors[gname] = actor
            self._groups.append(info)
            loaded += 1

        self._placeholder.setVisible(loaded == 0)
        if not keep_view:
            self._fit()
        else:
            self.render()
        # 重建几何换了新 actor：选中态与问题标红要重新贴上去，
        # 否则改一次参数、红色提示就没了（看起来像"问题被修好了"）。
        self._apply_colors()
        # 重建几何会换成未剖切的新 actor：剖切状态要保持住，
        # 否则改一次参数剖切就悄悄失效了。
        if self._clip_frac is not None and loaded:
            self.set_clip(self._clip_frac)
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

    def set_issue_parts(self, names):
        """越界/穿模粗判命中的部件染红（M2-06）。

        红色只在这里用：它是"这有问题"的唯一视觉语言，
        选中态继续用提亮，两者同时命中时红色提亮，不冲突。
        """
        self._issue_names = set(names or ())
        self._apply_colors()

    def _apply_colors(self):
        for gname, actor in self._actors.items():
            name = getattr(actor, "_flyui_name", "")
            base = ROLE_COLORS.get(getattr(actor, "_flyui_role", ""), (0.7, 0.7, 0.7))
            prop = actor.GetProperty()
            if name and name in self._issue_names:
                c = (0.92, 0.27, 0.25)
                if name == self._highlight_name:
                    c = tuple(v + (1.0 - v) * 0.35 for v in c)
                prop.SetColor(*c)
                prop.SetAmbient(0.40 if name == self._highlight_name else 0.28)
                prop.SetDiffuse(0.85)
            elif name == self._highlight_name:
                # 朝白色插值 45%，保留原色相
                prop.SetColor(*[c + (1.0 - c) * 0.45 for c in base])
                prop.SetAmbient(0.42)
                prop.SetDiffuse(0.85)
            else:
                prop.SetColor(*[c * 0.62 for c in base])
                prop.SetAmbient(0.18)
                prop.SetDiffuse(0.65)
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
        bs = [b for b in bs if b and b[1] > b[0] or (b and b[3] > b[2])]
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
        self._sync_size()       # 取景前先确认宽高比是真实的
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
        if not self._enabled:
            return
        if not hasattr(self, "_axes"):
            from vtkmodules.vtkRenderingAnnotation import vtkAxesActor
            self._axes = vtkAxesActor()
            self._axes.SetTotalLength(1.2, 1.2, 1.2)
            self._renderer.AddActor(self._axes)
        self._axes.SetVisibility(1 if on else 0)
        self.render()

    def _fit(self):
        """适配视图：等轴测方向，按实际包围盒填满画面。"""
        if not self._enabled or self._renderer is None:
            return
        self.set_view("iso")

    def reset_camera(self):
        self._fit()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "_placeholder") and self._placeholder.isVisible():
            self._placeholder.setGeometry(0, self.height() // 2 - 15,
                                          self.width(), 30)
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

    def render(self):
        if self._enabled and self._render_window is not None:
            self._render_window.Render()

    def clear(self):
        if not self._enabled:
            return
        for actor in list(self._actors.values()):
            self._renderer.RemoveActor(actor)
        self._actors.clear()
        self._groups.clear()
        if hasattr(self, "_placeholder"):
            self._placeholder.show()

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
    p.SetColor(0.22, 0.26, 0.32)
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

