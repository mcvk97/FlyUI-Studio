# -*- coding: utf-8 -*-
"""视口显示逻辑验收（不需要 GPU / 不打开 3D 窗口）。

为什么单独一个脚本：
    VTK 的渲染需要 OpenGL。远程桌面、无显卡会话里 wglMakeCurrent 会失败
    （error 2004），ui_check.py 只能用 --no-3d 跑，看不出"线框/边界线/标注/
    截面切片"这些显示逻辑到底对不对。
    这里绕开渲染窗口：手工造一个 MeshViewport 实例，只塞一个裸 vtkRenderer，
    把 render() 换成空函数，然后直接验 actor 状态与几何——不碰 GL 也能判断
    逻辑是否成立。

覆盖：
    1. 实体/线框切换（property representation）
    2. 部件边界线的显隐，以及线框模式下不叠边线
    3. 部件名称标注的生成/清除/位置
    4. 截面轮廓来自**真实网格切片**（vtkCutter），而不是按参数画
       —— 这一条是"预览与建模结果一致"的核心证据

跑法：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    FLYUI_NO_MODAL=1 QT_QPA_PLATFORM=windows \\
        D:\\FlyUI\\runtime\\python39\\python.exe tools\\view_check.py
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("FLYUI_NO_MODAL", "1")

_results = []


def check(title, ok, detail=""):
    _results.append({"title": title, "ok": bool(ok), "detail": detail})
    print(f"  {'√' if ok else '×'} {title}  {detail}")
    return ok


def _bare_viewport():
    """一个没有渲染窗口的视口实例：只保留逻辑所需的成员。"""
    from PySide6.QtWidgets import QApplication
    from vtkmodules.vtkRenderingCore import vtkRenderer, vtkRenderWindow
    from host.viewport import MeshViewport
    from host import theme

    QApplication.instance() or QApplication([])
    vp = MeshViewport.__new__(MeshViewport)     # 跳过 __init__，不建 GL 上下文
    vp._enabled = True
    vp._renderer = vtkRenderer()
    # 真的 render window：AddRenderer / SetNumberOfLayers 不需要 GL 上下文，
    # 只有 Render() 才需要 —— 而 render() 已经被替换成空函数。
    vp._render_window = vtkRenderWindow()
    vp._render_window.AddRenderer(vp._renderer)
    vp._actors, vp._label_actors = {}, {}
    vp._display_mode, vp._edges_on, vp._labels_on = "surface", False, False
    vp._theme = theme.current_name()
    vp._section_actor, vp._section_world, vp._section_meta = None, [], None
    vp._section_from_mesh = False
    vp._single_part = False
    vp._issue_names, vp._highlight_name = {}, None
    vp._label_overlay = _Recorder()
    vp._overlay, vp._overlay_axes, vp._axes_on = None, None, False
    vp.render = lambda: None                    # 不触发 GL
    return vp


class _Recorder:
    """假的名称覆盖层：只记录调用，不依赖 GL（覆盖层本身是 Qt 画的）。"""

    def __init__(self):
        self.items, self.geo, self.shown = [], None, False

    def set_items(self, items):
        self.items = list(items or [])

    def setGeometry(self, geo):        # noqa: N802  Qt 命名
        self.geo = geo

    def show(self):
        self.shown = True

    def hide(self):
        self.shown = False

    def raise_(self):
        pass

    def update(self):
        pass


def _box_actor(vp, name="机身", role="fuselage"):
    """2×1×1 的长方体，用来验显示逻辑（形状本身不重要）。"""
    pts = [0, 0, 0, 2, 0, 0, 2, 1, 0, 0, 1, 0,
           0, 0, 1, 2, 0, 1, 2, 1, 1, 0, 1, 1]
    tris = [0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6,
            0, 4, 5, 0, 5, 1, 2, 6, 7, 2, 7, 3,
            0, 3, 7, 0, 7, 4, 1, 5, 6, 1, 6, 2]
    a = vp._make_actor(pts, tris, (0.5, 0.5, 0.5))
    a._flyui_name, a._flyui_role = name, role
    vp._renderer.AddActor(a)
    vp._renderer.AddActor(a._flyui_edges)
    vp._actors["g0"] = a
    vp._apply_display(a)
    return a


def run():
    print("视口显示逻辑验收（无 GPU 模式）\n")
    vp = _bare_viewport()
    a = _box_actor(vp)

    # ---- 1 显示模式 ----
    surface0 = a.GetProperty().GetRepresentation() == 2
    edges0 = a._flyui_edges.GetVisibility() == 0
    vp.set_display_mode("wireframe")
    wire = a.GetProperty().GetRepresentation() == 1
    edges_wire = a._flyui_edges.GetVisibility() == 0
    vp.set_display_mode("surface")
    back = a.GetProperty().GetRepresentation() == 2
    check("实体/线框可切换，且切回实体正常", surface0 and wire and back,
          f"默认实体={surface0} 线框={wire} 切回={back}")

    # ---- 2 部件边界线 ----
    vp.set_edges_visible(True)
    on = a._flyui_edges.GetVisibility() == 1
    vp.set_display_mode("wireframe")
    hidden_in_wire = a._flyui_edges.GetVisibility() == 0
    vp.set_display_mode("surface")
    vp.set_edges_visible(False)
    off = a._flyui_edges.GetVisibility() == 0
    check("边界线可显隐；线框模式下不叠边线",
          edges0 and on and hidden_in_wire and off,
          f"默认隐藏={edges0} 打开={on} 线框下隐藏={hidden_in_wire} 关闭={off}")

    # ---- 3 名称标注（Qt 覆盖层） ----
    # vtkBillboardTextActor3D 只画 ASCII，中文一律空白，所以改成 Qt 覆盖层。
    # 这里验"标签数据对不对、位置在包围盒顶部、关掉会清空"；
    # 中文实际能不能画出来由 Qt 负责（不依赖 GL）。
    vp.set_labels_visible(True)
    ov = vp._label_overlay
    items = dict(ov.items)
    b = a.GetBounds()
    ok_name = items.get("机身") is not None and ov.shown
    pos = items.get("机身")
    # 标签应放在包围盒顶部中心附近（x 取中点、z 在顶面上方）
    at_top = (pos is not None
              and abs(pos[0] - (b[0] + b[1]) / 2.0) < 1e-6
              and pos[2] >= b[5])
    check("部件名称标注：标签集合正确、位置在包围盒顶部（Qt 覆盖层，支持中文）",
          ok_name and at_top,
          f"标签={list(items)} 位置={pos} 显示={ov.shown}")

    vp.set_labels_visible(False)
    check("关掉名称标注后覆盖层清空并隐藏",
          ov.items == [] and not ov.shown, f"items={ov.items} shown={ov.shown}")

    # ---- 4    # ---- 4 截面轮廓来自真实网格 ----
    cut = vp._section_cut("机身", 1.0)
    n_pts = cut.GetNumberOfPoints() if cut is not None else 0
    vp._draw_section_cut(cut) if cut is not None else None
    xs = {round(p[0], 4) for p in vp._section_world}
    coplanar = xs == {1.0}
    check("截面轮廓取自真实网格切片（vtkCutter），且严格共面",
          cut is not None and n_pts >= 3 and coplanar,
          f"切片点数={n_pts} 共面 x={sorted(xs)}")

    # 兜底路径：拿不到网格时仍能按参数画（不能因为没网格就不显示）
    vp._section_world = []
    pts = vp._section_outline("椭圆", lambda k, d=None: {"width": 1.0, "height": 1.2}.get(k, d),
                              1.0, 0.0)
    check("无网格时按参数兜底画轮廓（不至于什么都不显示）",
          len(pts) > 8, f"兜底点数={len(pts)}")

    # ---- 6 坐标轴角标（左下角、随动） ----
    # 角标用独立 renderer（layer 1）。这里能真验：AddRenderer/SetNumberOfLayers
    # 都不需要 GL，只有 Render() 需要，而 render() 已被替换成空函数。
    vp.set_axes(True)
    ov = getattr(vp, "_overlay", None)
    built = ov is not None
    n_rend = vp._render_window.GetRenderers().GetNumberOfItems()
    check("左下角坐标轴角标能建出来（独立渲染层 layer 1）",
          built and ov.GetLayer() == 1 and n_rend >= 2,
          f"角标={built} layer={ov.GetLayer() if built else '-'} 渲染器数={n_rend}")

    if built:
        mc = vp._renderer.GetActiveCamera()
        oc = ov.GetActiveCamera()
        mc.SetFocalPoint(0, 0, 0)
        mc.SetViewUp(0, 0, 1)
        mc.SetPosition(10, 0, 0)
        vp._sync_overlay_camera()
        p1 = tuple(round(v, 2) for v in oc.GetPosition())
        mc.SetPosition(0, 10, 0)
        vp._sync_overlay_camera()
        p2 = tuple(round(v, 2) for v in oc.GetPosition())
        moved = sum(abs(a - b) for a, b in zip(p1, p2)) > 5.0
        # 正交投影 + 固定平行尺度：模型再大，角标大小不变
        scale_ok = abs(oc.GetParallelScale() - 0.72) < 1e-6
        check("转视角时角标跟着转（朝向同步、大小不变）",
              moved and scale_ok,
              f"角标相机 {p1} → {p2}，平行尺度={oc.GetParallelScale()}")

        vp.set_axes(False)
        check("关掉后角标隐藏", vp._overlay_axes.GetVisibility() == 0, "")

    # 世界原点那套大轴必须**不存在**：它会挡住模型（用户截图：屏幕中央全是轴）
    check("主场景里没有世界原点大轴（只保留左下角角标）",
          not hasattr(vp, "_axes") and not hasattr(vp, "_origin_ball")
          and not hasattr(vp, "_scale_axes"),
          f"主场景 actor 数={len(vp._actors)}")

    passed = sum(1 for r in _results if r["ok"])
    total = len(_results)
    print(f"\n==== 结论：{total} 项，{total - passed} 项失败 ====")
    print("注：3D 画面本身（光照/颜色/相机）需要 GPU，本脚本不作判定；\n"
          "    在无显卡会话里 VTK 渲染会 wglMakeCurrent 失败，只能验逻辑。")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(run())
