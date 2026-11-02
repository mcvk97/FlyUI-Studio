# -*- coding: utf-8 -*-
"""
R12-TV-06（真实路径）+ R12-TV-07（端到端延迟）Qt + VTK 同进程验证

与 T06 的离屏版不同，这里走真实的 Qt 窗口 + QVTKRenderWindowInteractor 路径：
    QApplication -> QVTKRenderWindowInteractor -> vtkRenderer -> 连续旋转

用法：
    python t06_qvtk.py probe <outdir>     # 环境自检（能否创建 QApplication / OpenGL 上下文）
    python t06_qvtk.py fps   <outdir>     # 50 万面帧率
    python t06_qvtk.py latency <outdir>   # 参数提交 -> 重建 -> 渲染 的端到端延迟
"""

import os
import sys
import json
import time
import statistics

QT_ENV = None


def setup_qt(offscreen=False):
    """默认走 Windows 原生平台（有真实 OpenGL）；offscreen 平台下 VTK 拿不到像素格式。"""
    """创建 QApplication；优先试 offscreen 平台（无显示器环境）。"""
    from PySide6 import QtWidgets
    args = [sys.argv[0]]
    if offscreen:
        args += ["-platform", "offscreen"]
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(args)
    return app


def probe(outdir):
    info = {"steps": []}

    def step(name, fn):
        try:
            v = fn()
            info["steps"].append({"step": name, "ok": True, "detail": v})
            print("[OK]   %-32s %s" % (name, v))
            return v
        except Exception as e:
            info["steps"].append({"step": name, "ok": False, "detail": "%s: %s" % (type(e).__name__, e)})
            print("[FAIL] %-32s %s: %s" % (name, type(e).__name__, e))
            return None

    def _qt():
        from PySide6 import QtCore
        return QtCore.__version__

    def _app():
        app = setup_qt(offscreen=False)
        return "QApplication 创建成功（platform=%s）" % app.platformName()

    def _app_default():
        from PySide6 import QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([sys.argv[0]])
        return "QApplication 创建成功（默认平台 %s）" % app.platformName()

    def _vtk():
        import vtkmodules.all as vtk
        return vtk.vtkVersion.GetVTKVersion()

    def _qvtk():
        from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
        return "QVTKRenderWindowInteractor 可用"

    def _widget():
        from PySide6 import QtWidgets
        from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
        import vtkmodules.all as vtk
        w = QtWidgets.QWidget()
        w.resize(800, 600)
        iren = QVTKRenderWindowInteractor(w)
        ren = vtk.vtkRenderer()
        iren.GetRenderWindow().AddRenderer(ren)
        src = vtk.vtkSphereSource(); src.SetThetaResolution(50); src.SetPhiResolution(50); src.Update()
        mp = vtk.vtkPolyDataMapper(); mp.SetInputData(src.GetOutput())
        ac = vtk.vtkActor(); ac.SetMapper(mp); ren.AddActor(ac); ren.ResetCamera()
        iren.Initialize()
        iren.GetRenderWindow().Render()
        gl = iren.GetRenderWindow().ReportCapabilities()
        info["gl_info"] = gl[:400]
        return "QVTK widget 渲染成功；OpenGL 能力：\n" + "\n".join(gl.splitlines()[:6])

    step("PySide6 版本", _qt)
    step("QApplication(offscreen)", _app)
    step("QApplication(默认平台)", _app_default)
    step("VTK 版本", _vtk)
    step("QVTKRenderWindowInteractor", _qvtk)
    step("QVTK 窗口真实渲染", _widget)

    with open(os.path.join(outdir, "t06_probe.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    return info


def build_actor(faces):
    import vtkmodules.all as vtk
    src = vtk.vtkSphereSource()
    phi = 500
    theta = int(faces / (2 * phi)) + 1
    src.SetThetaResolution(theta)
    src.SetPhiResolution(phi)
    src.Update()
    mp = vtk.vtkPolyDataMapper()
    mp.SetInputData(src.GetOutput())
    ac = vtk.vtkActor()
    ac.SetMapper(mp)
    ac.GetProperty().SetColor(0.75, 0.78, 0.82)
    return ac, src.GetOutput().GetNumberOfCells()


def fps(outdir, faces=500000, seconds=10.0, size=(1280, 720)):
    """单分辨率帧率测量（GPU 同步后计时）。"""
    from PySide6 import QtWidgets
    from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
    app = setup_qt(offscreen=False)

    w = QtWidgets.QWidget()
    w.resize(*size)
    iren = QVTKRenderWindowInteractor(w)
    ren = __import__("vtkmodules.all", fromlist=["x"]).vtkRenderer()
    rw = iren.GetRenderWindow()
    rw.AddRenderer(ren)
    ren.SetBackground(0.98, 0.98, 0.98)
    ac, cells = build_actor(faces)
    ren.AddActor(ac)
    ren.ResetCamera()
    iren.Initialize()
    w.show()
    app.processEvents()

    # 预热
    for _ in range(5):
        ren.GetActiveCamera().Azimuth(1)
        rw.Render()

    cam = ren.GetActiveCamera()
    frames = []
    # 关键：必须等 GPU 完成，否则 Render() 只是把命令塞进队列，
    # CPU 侧计时会得到 4000+ fps 的假象（实测未同步 4311 fps vs 同步 130 fps）
    sync = hasattr(rw, "WaitForCompletion")
    t0 = time.perf_counter()
    while True:
        cam.Azimuth(1.0)
        a = time.perf_counter()
        rw.Render()
        if sync:
            rw.WaitForCompletion()
        b = time.perf_counter()
        frames.append(b - a)
        if b - t0 >= seconds:
            break
    total = time.perf_counter() - t0
    res = {
        "path": "Qt(QVTKRenderWindowInteractor, Windows 原生平台) + VTK",
        "cells": cells,
        "window": list(size),
        "seconds": round(total, 3),
        "frames": len(frames),
        "fps_avg": round(len(frames) / total, 2),
        "frame_ms_p50": round(statistics.median(frames) * 1000, 2),
        "frame_ms_p95": round(sorted(frames)[int(len(frames) * 0.95)] * 1000, 2),
        "frame_ms_max": round(max(frames) * 1000, 2),
        "gpu_synced": sync,
    }
    res["pass_30fps"] = res["fps_avg"] >= 30
    print("[Qt+VTK 720p] %d 面  %.2f fps（P50 %.2f ms / P95 %.2f ms）"
          % (cells, res["fps_avg"], res["frame_ms_p50"], res["frame_ms_p95"]))
    with open(os.path.join(outdir, "t06_qvtk_fps.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    return res


def latency(outdir, rounds=20):
    """
    端到端延迟：改参数 -> OpenVSP Update -> 取网格 -> 更新 VTK 管线 -> Render 完成。
    防抖按需求 FR-MDL-06 取 300 ms，这里测的是"防抖之后"的纯计算+渲染耗时。
    """
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "T01"))
    import vspcore as core
    import vtkmodules.all as vtk
    from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
    from PySide6 import QtWidgets

    app = setup_qt(offscreen=False)
    vsp = core.bootstrap()
    vsp.ClearVSPModel()
    core.build_ac_gold(vsp)
    vsp.Update()

    # 首次导出 STL 作为渲染数据源
    stl = os.path.join(outdir, "t07_model.stl")
    mid = vsp.ExportFile(stl, vsp.SET_ALL, vsp.EXPORT_STL)
    if mid:
        vsp.DeleteGeom(mid)
    core.purge_mesh(vsp)

    w = QtWidgets.QWidget(); w.resize(1280, 720)
    iren = QVTKRenderWindowInteractor(w)
    ren = vtk.vtkRenderer()
    rw = iren.GetRenderWindow()
    rw.AddRenderer(ren)
    ren.SetBackground(0.98, 0.98, 0.98)

    reader = vtk.vtkSTLReader(); reader.SetFileName(stl)
    mapper = vtk.vtkPolyDataMapper(); mapper.SetInputConnection(reader.GetOutputPort())
    actor = vtk.vtkActor(); actor.SetMapper(mapper)
    ren.AddActor(actor); ren.ResetCamera()
    iren.Initialize(); w.show(); app.processEvents()
    rw.Render()

    span_pid = core.parm_ids(
        vsp, [g for g in vsp.FindGeoms() if vsp.GetGeomName(g) == "wing"][0],
        "WingGeom", "TotalSpan")[0]

    recs = []
    for i in range(rounds):
        val = 11.0 + 0.01 * (i + 1)
        t0 = time.perf_counter()
        vsp.SetParmVal(span_pid, val)
        core.purge_mesh(vsp)
        t1 = time.perf_counter()
        vsp.Update()
        t2 = time.perf_counter()
        mid = vsp.ExportFile(stl, vsp.SET_ALL, vsp.EXPORT_STL)
        if mid:
            vsp.DeleteGeom(mid)
        core.purge_mesh(vsp)
        t3 = time.perf_counter()
        reader.Modified(); reader.Update()
        mapper.Modified()
        t4 = time.perf_counter()
        rw.Render()
        t5 = time.perf_counter()
        app.processEvents()
        t6 = time.perf_counter()
        recs.append({"update": t2 - t1, "export": t3 - t2, "mesh_to_pipeline": t4 - t3,
                     "render": t5 - t4, "event_loop": t6 - t5, "total": t6 - t0})

    def stat(key):
        vals = sorted(r[key] for r in recs)
        return {"p50": round(statistics.median(vals) * 1000, 1),
                "p95": round(vals[int(len(vals) * 0.95)] * 1000, 1),
                "max": round(max(vals) * 1000, 1)}

    res = {
        "path": "Qt+VTK 同进程（Windows 原生 OpenGL）",
        "rounds": rounds,
        "stages_ms": {k: stat(k) for k in ("update", "export", "mesh_to_pipeline", "render", "event_loop", "total")},
        "note": "不含 300 ms 防抖等待，也不含真实用户输入事件；是防抖触发后的纯计算+渲染耗时",
    }
    print("\n[端到端延迟] 改参 -> Update -> 导网格 -> 更新管线 -> 渲染 -> 事件循环")
    for k, v in res["stages_ms"].items():
        print("    %-18s P50 %7.1f ms   P95 %7.1f ms   max %7.1f ms" % (k, v["p50"], v["p95"], v["max"]))
    with open(os.path.join(outdir, "t07_latency.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    return res


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    mode, outdir = sys.argv[1], os.path.abspath(sys.argv[2])
    os.makedirs(outdir, exist_ok=True)
    if mode == "probe":
        probe(outdir)
    elif mode == "fps":
        allres = {}
        for label, size in (("720p", (1280, 720)), ("1080p", (1920, 1080))):
            r = fps(outdir, faces=500000, seconds=8.0, size=size)
            allres[label] = r
        payload = {"path": "Qt(QVTKRenderWindowInteractor, Windows 原生 OpenGL) + VTK",
                   "results": allres,
                   "pass_30fps": all(v["fps_avg"] >= 30 for v in allres.values())}
        with open(os.path.join(outdir, "t06_qvtk_fps.json"), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print("\n判定：%s" % ("通过（≥30 fps）" if payload["pass_30fps"] else "未达"))
    elif mode == "latency":
        latency(outdir)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
