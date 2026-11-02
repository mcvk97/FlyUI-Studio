# -*- coding: utf-8 -*-
"""
R12-TV-06 VTK 渲染帧率（离屏渲染路径）

说明：本机没有 Qt 环境，无法验证"Qt+VTK 同进程 + OpenGL 上下文共享"的真实场景。
本脚本用 VTK 9.2 的**离屏渲染**测量 50 万面模型在连续旋转下的帧率，
作为"渲染层性能下界参考"——离屏路径少了窗口合成，通常会比真实 GUI 略快。

用法：
    <有 VTK 的 python> t06_vtk.py <outdir>
（本机 VTK 9.2 位于 VibeFlow 自带 Python：D:\\VibeFlowStudio\\bin\\python.exe）
"""

import os
import sys
import json
import time
import statistics

ROTATE_SECONDS = 10.0
TARGET_FACES = 500000


def build_sphere(faces):
    import vtkmodules.all as vtk
    src = vtk.vtkSphereSource()
    # vtkSphereSource 生成 2*theta*phi 个三角形面
    phi = 500
    theta = int(faces / (2 * phi)) + 1
    src.SetThetaResolution(theta)
    src.SetPhiResolution(phi)
    src.Update()
    return src.GetOutput()


def make_window(faces, size=(1280, 720)):
    import vtkmodules.all as vtk
    poly = build_sphere(faces)
    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputData(poly)
    mapper.ScalarVisibilityOff()

    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetColor(0.75, 0.78, 0.82)
    actor.GetProperty().SetInterpolationToPhong()

    ren = vtk.vtkRenderer()
    ren.AddActor(actor)
    ren.SetBackground(0.98, 0.98, 0.98)
    ren.ResetCamera()
    ren.GetActiveCamera().Zoom(1.6)

    rw = vtk.vtkRenderWindow()
    rw.SetOffScreenRendering(1)
    rw.AddRenderer(ren)
    rw.SetSize(*size)
    rw.Render()

    return rw, ren, poly.GetNumberOfCells()


def measure(rw, ren, seconds):
    cam = ren.GetActiveCamera()
    rw.Render()
    frames = []
    t0 = time.perf_counter()
    last = t0
    while True:
        cam.Azimuth(1.0)
        t_a = time.perf_counter()
        rw.Render()
        t_b = time.perf_counter()
        frames.append(t_b - t_a)
        last = t_b
        if last - t0 >= seconds:
            break
    total = last - t0
    return {
        "seconds": round(total, 3),
        "frames": len(frames),
        "fps_avg": round(len(frames) / total, 2),
        "frame_ms_p50": round(statistics.median(frames) * 1000, 2),
        "frame_ms_p95": round(sorted(frames)[int(len(frames) * 0.95)] * 1000, 2),
        "frame_ms_max": round(max(frames) * 1000, 2),
    }


def main():
    outdir = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "artifacts")
    os.makedirs(outdir, exist_ok=True)

    import vtkmodules.all as vtk
    ver = vtk.vtkVersion.GetVTKVersion()
    print("VTK %s / Python %s" % (ver, sys.version.split()[0]))

    res = {"vtk_version": ver, "python": sys.version.split()[0],
           "mode": "offscreen", "sizes": {}}

    for label, faces, size in (("720p", TARGET_FACES, (1280, 720)),
                               ("1080p", TARGET_FACES, (1920, 1080))):
        rw, ren, cells = make_window(faces, size)
        print("[%s] 实际面片 %d，窗口 %s，旋转 %.0f s ..." % (label, cells, size, ROTATE_SECONDS), flush=True)
        m = measure(rw, ren, ROTATE_SECONDS)
        m["cells"] = cells
        m["window"] = list(size)
        res["sizes"][label] = m
        print("    %.2f fps（帧时间 P50 %.2f ms / P95 %.2f ms，共 %d 帧）"
              % (m["fps_avg"], m["frame_ms_p50"], m["frame_ms_p95"], m["frames"]), flush=True)
        rw.Finalize()

    # 判据来自需求 PERF-03：基线硬件 ≥30 fps
    res["pass_30fps"] = all(v["fps_avg"] >= 30 for v in res["sizes"].values())
    res["note"] = ("离屏渲染路径，缺少 Qt 窗口合成，结果偏乐观；"
                   "真实 GUI（Qt+VTK 同进程）帧率需在有 GUI 环境复测。")
    with open(os.path.join(outdir, "t06_result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print("\n判定：%s（≥30 fps）" % ("通过" if res["pass_30fps"] else "**未达**"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
