# -*- coding: utf-8 -*-
"""
R12-TV-06 真实路径帧率：Qt(QVTKRenderWindowInteractor) + VTK 9.6 + 原生 OpenGL

关键点：必须调用 WaitForCompletion() 等 GPU 完成，否则 Render() 只是把命令
塞进队列，CPU 侧会测出 4000+ fps 的假象（实测：未同步 4311 fps，同步 130 fps）。

用法：python t06_fps.py <outdir>
"""

import os
import sys
import json
import time
import statistics

from PySide6 import QtWidgets
import vtkmodules.all as vtk
from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor


def measure(size, faces=500000, seconds=8.0, app=None):
    app = app or QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    w = QtWidgets.QWidget()
    w.resize(*size)
    iren = QVTKRenderWindowInteractor(w)
    ren = vtk.vtkRenderer()
    rw = iren.GetRenderWindow()
    rw.AddRenderer(ren)
    ren.SetBackground(0.98, 0.98, 0.98)

    phi = 500
    theta = int(faces / (2 * phi)) + 1
    src = vtk.vtkSphereSource()
    src.SetThetaResolution(theta)
    src.SetPhiResolution(phi)
    src.Update()
    cells = src.GetOutput().GetNumberOfCells()

    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputData(src.GetOutput())
    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetColor(0.75, 0.78, 0.82)
    ren.AddActor(actor)
    ren.ResetCamera()

    iren.Initialize()
    w.show()
    app.processEvents()
    rw.Render()
    rw.WaitForCompletion()

    cap = rw.ReportCapabilities()
    vendor = renderer = version = ""
    for line in cap.splitlines():
        if "OpenGL vendor" in line:
            vendor = line.split(":", 1)[1].strip()
        elif "OpenGL renderer" in line:
            renderer = line.split(":", 1)[1].strip()
        elif "OpenGL version" in line:
            version = line.split(":", 1)[1].strip()

    cam = ren.GetActiveCamera()
    frames = []
    t0 = time.perf_counter()
    n = 0
    while True:
        cam.Azimuth(1.0)
        a = time.perf_counter()
        rw.Render()
        rw.WaitForCompletion()
        b = time.perf_counter()
        frames.append(b - a)
        n += 1
        app.processEvents()
        if b - t0 >= seconds:
            break
    total = time.perf_counter() - t0

    res = {
        "window": list(size),
        "cells": cells,
        "seconds": round(total, 3),
        "frames": n,
        "fps_avg": round(n / total, 2),
        "frame_ms_p50": round(statistics.median(frames) * 1000, 2),
        "frame_ms_p95": round(sorted(frames)[int(len(frames) * 0.95)] * 1000, 2),
        "frame_ms_max": round(max(frames) * 1000, 2),
        "gpu_synced": True,
        "gl_vendor": vendor,
        "gl_renderer": renderer,
        "gl_version": version,
    }
    w.close()
    return res


def main():
    outdir = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "artifacts")
    os.makedirs(outdir, exist_ok=True)
    app = QtWidgets.QApplication(sys.argv)
    out = {"path": "Qt(QVTKRenderWindowInteractor) + VTK 9.6.2 + Windows 原生 OpenGL",
           "platform": app.platformName(), "results": {}}
    for label, size in (("720p", (1280, 720)), ("1080p", (1920, 1080))):
        r = measure(size, app=app)
        out["results"][label] = r
        print("[%s] %d 面  %.2f fps（P50 %.2f ms / P95 %.2f ms）  %s"
              % (label, r["cells"], r["fps_avg"], r["frame_ms_p50"], r["frame_ms_p95"], r["gl_renderer"]))
    out["pass_30fps"] = all(v["fps_avg"] >= 30 for v in out["results"].values())
    with open(os.path.join(outdir, "t06_qvtk_fps.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("判定：%s" % ("通过（≥30 fps）" if out["pass_30fps"] else "未达"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
