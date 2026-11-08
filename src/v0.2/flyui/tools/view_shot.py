# -*- coding: utf-8 -*-
"""视口出图：把 3D 预览真正渲染成 PNG（用于人工/自动核对画面）。

为什么单独写一个：
    `ui_check.py --no-3d` 看不到画面，`view_check.py` 只验 actor 状态。
    要判断"飞机有没有画出来、坐标轴角标多大、线框和实体差别"，必须真的渲染一帧。
    之前一直以为这台机器没有 GPU（wglMakeCurrent 2004），实际上是测试脚本
    自己漏了 `import vtkmodules.vtkRenderingOpenGL2`、把 `vtkRenderWindow`
    建成了**基类**，`Render()` 假成功、读像素时才段错误。
    `host/viewport.py` 里本来就有这行 import，所以走真实视口路径是能渲染的。

用法：
    FLYUI_NO_MODAL=1 QT_QPA_PLATFORM=windows \\
        D:\\FlyUI\\runtime\\python39\\python.exe tools\\view_shot.py --out shots/a.png
    ... --view top --mode wireframe --edges --labels
    ... --axes off          # 不画左下角坐标轴角标
    ... --single main_wing  # 只画某一个部件

实现要点：
    · 视口用 `vtkWindowToImageFilter` 读回像素（Qt 的 grab() 抓不到 VTK 原生窗口）；
    · 必须 `ReadFrontBufferOff()`，否则在双缓冲下读到空帧；
    · 渲染窗口必须是 `vtkWin32OpenGLRenderWindow`（由 viewport 的 import 保证）。
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("FLYUI_NO_MODAL", "1")


def _pump(app, seconds=1.0):
    import time
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()


def shoot(out, view="iso", mode="surface", edges=False, labels=False,
          axes=True, grid=True, single=None, width=1100, height=760,
          backend=None):
    """渲染一张 PNG，返回 (路径, 部件数, 三角面数)。"""
    from PySide6.QtWidgets import QApplication
    from host.viewport import MeshViewport

    app = QApplication.instance() or QApplication([])
    vp = MeshViewport(enable=True)
    vp.resize(width, height)
    vp.show()
    _pump(app, 0.6)
    if not vp._enabled:
        raise RuntimeError("3D 视图未能启用（GL 上下文创建失败）")

    from app.engine import Engine
    tmp = tempfile.mkdtemp(prefix="viewshot-")
    eng = Engine(workdir=os.path.join(tmp, "work"), backend=backend)
    eng.new_case("出图", "ga", os.path.join(tmp, "case"))
    res = eng.build_sync()["task"]["result"]

    groups = [{"group": f"comp_{i}", "name": c["name"], "role": c["role"]}
              for i, c in enumerate(res.get("components", []))]
    if single:
        groups = [g for g in groups if g["role"] == single]
    ok = vp.load_obj(res["mesh_path"], groups,
                     only=[g["group"] for g in groups] if single else None)
    if not ok:
        raise RuntimeError("OBJ 加载失败：%s" % res.get("mesh_path"))

    vp.set_axes(axes)
    vp.set_grid(grid)
    vp.set_display_mode("wireframe" if mode == "wireframe" else "surface")
    vp.set_edges_visible(edges)
    vp.set_labels_visible(labels)
    vp.set_view(view)
    _pump(app, 0.3)
    vp.render()

    from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter
    from vtkmodules.vtkIOImage import vtkPNGWriter
    f = vtkWindowToImageFilter()
    f.SetInput(vp._render_window)
    f.ReadFrontBufferOff()
    f.Update()
    w = vtkPNGWriter()
    w.SetFileName(out)
    w.SetInputConnection(f.GetOutputPort())
    w.Write()

    tris = sum(int(c.get("triangles") or 0) for c in res.get("components", []))
    vp.close()
    return out, len(groups), tris


def main(argv=None):
    ap = argparse.ArgumentParser(description="把 3D 预览渲染成 PNG")
    ap.add_argument("--out", default=os.path.join(ROOT, "shots", "view.png"))
    ap.add_argument("--view", default="iso",
                    help="iso/top/front/side/wing 等，见 viewport.VIEW_PRESETS")
    ap.add_argument("--mode", default="surface", choices=["surface", "wireframe"])
    ap.add_argument("--edges", action="store_true", help="显示部件边界线")
    ap.add_argument("--labels", action="store_true", help="显示部件名称标注")
    ap.add_argument("--axes", default="on", choices=["on", "off"],
                    help="左下角坐标轴角标")
    ap.add_argument("--grid", default="on", choices=["on", "off"])
    ap.add_argument("--single", default=None, help="只画某个 role，如 main_wing")
    ap.add_argument("--width", type=int, default=1100)
    ap.add_argument("--height", type=int, default=760)
    ap.add_argument("--backend", default=None, help="analytic / openvsp")
    a = ap.parse_args(argv)

    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    out, n, tris = shoot(a.out, a.view, a.mode, a.edges, a.labels,
                         a.axes == "on", a.grid == "on", a.single,
                         a.width, a.height, a.backend)
    print("已出图：%s（%d 个部件 / %d 面 / %d 字节）"
          % (out, n, tris, os.path.getsize(out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
