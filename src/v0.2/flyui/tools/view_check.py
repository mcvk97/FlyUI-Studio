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
    from vtkmodules.vtkRenderingCore import vtkRenderer
    from host.viewport import MeshViewport
    from host import theme

    QApplication.instance() or QApplication([])
    vp = MeshViewport.__new__(MeshViewport)     # 跳过 __init__，不建 GL 上下文
    vp._enabled = True
    vp._renderer = vtkRenderer()
    vp._render_window = None
    vp._actors, vp._label_actors = {}, {}
    vp._display_mode, vp._edges_on, vp._labels_on = "surface", False, False
    vp._theme = theme.current_name()
    vp._section_actor, vp._section_world, vp._section_meta = None, [], None
    vp._section_from_mesh = False
    vp._single_part = False
    vp._issue_names, vp._highlight_name = {}, None
    vp.render = lambda: None                    # 不触发 GL
    return vp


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

    # ---- 3 名称标注 ----
    vp.set_labels_visible(True)
    labels = list(vp._label_actors.values())
    b = a.GetBounds()
    pos = labels[0].GetPosition() if labels else None
    text_ok = bool(labels) and labels[0].GetInput() == "机身"
    cx = (b[0] + b[1]) / 2.0
    pos_ok = bool(pos) and abs(pos[0] - cx) < 1e-6 and pos[2] > b[5]
    vp.set_labels_visible(False)
    cleared = len(vp._label_actors) == 0
    check("名称标注：生成/文字/位置在包围盒顶部/可清除",
          text_ok and pos_ok and cleared,
          f"数量={len(labels)} 文字={labels[0].GetInput() if labels else None} "
          f"x={round(pos[0], 2) if pos else None}（盒中心 {cx:.2f}）")

    # ---- 4 截面轮廓来自真实网格 ----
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

    passed = sum(1 for r in _results if r["ok"])
    total = len(_results)
    print(f"\n==== 结论：{total} 项，{total - passed} 项失败 ====")
    print("注：3D 画面本身（光照/颜色/相机）需要 GPU，本脚本不作判定；\n"
          "    在无显卡会话里 VTK 渲染会 wglMakeCurrent 失败，只能验逻辑。")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(run())
