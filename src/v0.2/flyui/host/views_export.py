"""三视图导出（宿主层）：前 / 俯 / 侧 + 等轴测，A4 版，PNG 300 dpi + PDF。

为什么放在 host 而不是命令层：VTK 渲染必须发生在有 GL 上下文的主线程里。
丢进任务线程既拿不到上下文，还会和主视口抢 `wglMakeCurrent`。
所以这里只做"给我网格文件，我给你图"，由界面在按钮里调。

PDF 说明（已知降级）：runtime 的 VTK 是裁剪版，`vtkIOExport` / GL2PS 都被去掉了，
拿不到矢量 PDF 导出器。这里用 QPdfWriter 输出 **300 dpi 位图版 PDF**——A4 打印
足够清晰，但放大后是马赛克，不是矢量。产物与界面都标注这一点（FR-RPT-12 允许
降级，前提是说出来）。

配色：白底、浅灰面、深灰轮廓。报告是拿去打印的，不跟随界面深色主题。
"""

from __future__ import annotations

import math
import os
import tempfile
import time

from PySide6.QtCore import QMarginsF, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QImage, QPageSize, QPainter,
                           QPdfWriter)

import vtkmodules.vtkRenderingOpenGL2  # noqa: F401  注册 OpenGL2 后端
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkFeatureEdges
from vtkmodules.vtkIOImage import vtkPNGWriter
from vtkmodules.vtkRenderingCore import (vtkActor, vtkPolyDataMapper,
                                         vtkRenderer, vtkRenderWindow,
                                         vtkWindowToImageFilter)

A4_300 = (2480, 3508)                 # A4 @ 300 dpi
CELL = (1160, 1420)                   # 单视图渲染尺寸

# (内部名, 中文名, 视线方向, 上方向)：与 host/viewport.py 的 VIEW_PRESETS 同口径
VIEWS = (
    ("front", "前视", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    ("top", "俯视", (0.0, 0.0, 1.0), (-1.0, 0.0, 0.0)),
    ("side", "侧视", (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)),
    ("iso", "等轴测", (1.0, -1.0, 0.55), (0.0, 0.0, 1.0)),
)

# 部件配色：冷暖交替的浅灰系，打印成黑白也能靠明度区分
_PALETTE = ((0.84, 0.86, 0.90), (0.79, 0.83, 0.89), (0.87, 0.86, 0.83),
            (0.81, 0.84, 0.86), (0.88, 0.85, 0.81), (0.83, 0.81, 0.87))


def _norm(v):
    ln = math.sqrt(sum(c * c for c in v)) or 1.0
    return (v[0] / ln, v[1] / ln, v[2] / ln)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _polydata(points, tris):
    pts = vtkPoints()
    n = len(points) // 3
    for i in range(n):
        pts.InsertNextPoint(points[3 * i], points[3 * i + 1], points[3 * i + 2])
    cells = vtkCellArray()
    for k in range(0, len(tris) - 2, 3):
        a, b, c = tris[k], tris[k + 1], tris[k + 2]
        if max(a, b, c) >= n:
            continue
        cells.InsertNextCell(3)
        cells.InsertCellPoint(a)
        cells.InsertCellPoint(b)
        cells.InsertCellPoint(c)
    poly = vtkPolyData()
    poly.SetPoints(pts)
    poly.SetPolys(cells)
    return poly


def _scene(mesh_path, groups, size):
    """搭一个离屏渲染场景，返回 (render_window, renderer, bounds)。"""
    from infra.meshio import read_obj

    objs = read_obj(mesh_path)
    rw = vtkRenderWindow()
    rw.SetOffScreenRendering(1)
    rw.SetSize(int(size[0]), int(size[1]))
    ren = vtkRenderer()
    ren.SetBackground(1.0, 1.0, 1.0)
    rw.AddRenderer(ren)

    used = 0
    box = [float("inf"), float("-inf"), float("inf"), float("-inf"),
           float("inf"), float("-inf")]
    for g in groups:
        data = objs.get(g["group"])
        if not data or not data["tris"]:
            continue
        poly = _polydata(data["points"], data["tris"])
        b = poly.GetBounds()                 # polydata 自己的 bounds，SetPoints 后即可用
        for i in range(3):
            box[2 * i] = min(box[2 * i], b[2 * i])
            box[2 * i + 1] = max(box[2 * i + 1], b[2 * i + 1])
        mapper = vtkPolyDataMapper()
        mapper.SetInputData(poly)
        mapper.ScalarVisibilityOff()
        actor = vtkActor()
        actor.SetMapper(mapper)
        prop = actor.GetProperty()
        prop.SetColor(*_PALETTE[used % len(_PALETTE)])
        prop.SetAmbient(0.35)
        prop.SetDiffuse(0.62)
        prop.SetSpecular(0.0)
        ren.AddActor(actor)
        # 轮廓线：没有它，浅灰面在一个视角下几乎看不出机身与翼面的分界
        edges = vtkFeatureEdges()
        edges.SetInputData(poly)
        edges.BoundaryEdgesOn()
        edges.FeatureEdgesOn()
        edges.SetFeatureAngle(32.0)
        edges.NonManifoldEdgesOff()
        edges.ManifoldEdgesOff()
        em = vtkPolyDataMapper()
        em.SetInputConnection(edges.GetOutputPort())
        em.ScalarVisibilityOff()
        ea = vtkActor()
        ea.SetMapper(em)
        ea.GetProperty().SetColor(0.24, 0.27, 0.32)
        ea.GetProperty().SetLineWidth(1.1)
        ren.AddActor(ea)
        used += 1

    # bounds 自己累加，不用 `ComputeVisiblePropBounds()`：mapper 没 Update 过时
    # actor 的 bounds 还是空的，那个函数会把除第一个以外的部件全跳过，
    # 相机就按"只有机身"取景——翼展被裁、比例失真（2026-11-11 实测踩到）。
    rw.Render()
    ren.ResetCamera()
    if used == 0 or box[0] > box[1]:
        return rw, ren, None
    return rw, ren, tuple(box)


def _half_extent(bounds, direction, up):
    """包围盒在给定视线下的屏幕半宽/半高。

    用角点投影而不是"取两个轴的长度"：等轴测是斜视，直接取尺寸会把
    图裁掉一角，而裁掉的部分恰恰是最容易看出问题的翼尖。
    """
    cx = (bounds[0] + bounds[1]) / 2.0
    cy = (bounds[2] + bounds[3]) / 2.0
    cz = (bounds[4] + bounds[5]) / 2.0
    d = _norm(direction)
    r = _norm(_cross(d, _norm(up)))
    u = _norm(_cross(r, d))
    hw = hh = 0.0
    for x in (bounds[0], bounds[1]):
        for y in (bounds[2], bounds[3]):
            for z in (bounds[4], bounds[5]):
                v = (x - cx, y - cy, z - cz)
                hw = max(hw, abs(_dot(v, r)))
                hh = max(hh, abs(_dot(v, u)))
    return hw, hh


def render_views(mesh_path, groups, size=CELL, margin=1.06):
    """渲染四个视图，返回 ({view_key: QImage}, 说明)。

    四个视图共用同一个 `ParallelScale`——比例一致是三视图的底线，
    各视图各自 fit 的话，同一架飞机在前视和侧视里会大小不一，读不出真实比例。
    """
    rw, ren, bounds = _scene(mesh_path, groups, size)
    if bounds is None:
        raise RuntimeError("没有可渲染的几何")
    aspect = float(size[0]) / float(size[1])
    # 三个正交视图共用同一比例（三视图的底线：同一架飞机在三张图上大小必须一致）；
    # 等轴测是斜视投影，投出来本来就更大，跟正交视图强行同比例会让它撑满、
    # 正交视图缩成一条线，所以它单独取景。
    need_ortho = need_iso = 0.0
    for key, _label, d, up in VIEWS:
        hw, hh = _half_extent(bounds, d, up)
        need = max(hh, hw / aspect)
        if key == "iso":
            need_iso = need
        else:
            need_ortho = max(need_ortho, need)
    need_ortho = need_ortho or 1.0
    need_iso = need_iso or need_ortho

    cx = (bounds[0] + bounds[1]) / 2.0
    cy = (bounds[2] + bounds[3]) / 2.0
    cz = (bounds[4] + bounds[5]) / 2.0
    diag = max(1e-3, math.dist((bounds[0], bounds[2], bounds[4]),
                               (bounds[1], bounds[3], bounds[5])))
    cam = ren.GetActiveCamera()
    cam.ParallelProjectionOn()
    cam.SetClippingRange(diag * 0.01, diag * 12.0)

    out, tmpdir = {}, tempfile.mkdtemp(prefix="flyui-view-")
    try:
        for key, _label, direction, up in VIEWS:
            cam.SetParallelScale((need_iso if key == "iso" else need_ortho) * margin)
            d = _norm(direction)
            dist = diag * 3.0
            cam.SetFocalPoint(cx, cy, cz)
            cam.SetPosition(cx + d[0] * dist, cy + d[1] * dist, cz + d[2] * dist)
            cam.SetViewUp(*up)
            cam.OrthogonalizeViewUp()
            ren.ResetCameraClippingRange()
            rw.Render()

            f = vtkWindowToImageFilter()
            f.SetInput(rw)
            f.ReadFrontBufferOff()
            f.Modified()
            f.Update()
            tmp = os.path.join(tmpdir, key + ".png")
            w = vtkPNGWriter()
            w.SetFileName(tmp)
            w.SetInputConnection(f.GetOutputPort())
            w.Write()
            img = QImage(tmp)
            if img.isNull():
                raise RuntimeError("视图 %s 抓图失败" % key)
            out[key] = img
    finally:
        try:
            rw.RemoveRenderer(ren)
            rw.Finalize()
        except Exception:            # noqa: BLE001
            pass
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    return out, {"scale": need_ortho * margin, "iso_scale": need_iso * margin,
                 "bounds": list(bounds)}


def _trim_white(img, tol=246):
    """裁掉四周白边（只给等轴测用）。

    等轴测是斜视投影，轴对齐包围盒比真实轮廓大一圈，渲染出来四周空得厉害；
    裁掉再放进格子里，图才不至于小得像缩略图。
    正交三视图不做这个——它们的留白是"同一比例"的结果，裁了比例就乱了。
    """
    w, h = img.width(), img.height()
    x0, y0, x1, y1 = w, h, -1, -1
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            c = img.pixelColor(x, y)
            if c.red() < tol or c.green() < tol or c.blue() < tol:
                if x < x0:
                    x0 = x
                if x > x1:
                    x1 = x
                if y < y0:
                    y0 = y
                if y > y1:
                    y1 = y
    if x1 <= x0 or y1 <= y0:
        return img
    pad = 8
    x0 = max(0, x0 - pad)
    y0 = max(0, y0 - pad)
    x1 = min(w - 1, x1 + pad)
    y1 = min(h - 1, y1 + pad)
    if (x1 - x0) < 32 or (y1 - y0) < 32:
        return img
    return img.copy(x0, y0, x1 - x0 + 1, y1 - y0 + 1)


def _page(painter, W, H, images, title, subtitle, footer):
    """整页版式：标题 → 2×2 视图 → 页脚说明。PNG 与 PDF 共用这一套。"""
    painter.fillRect(QRect(0, 0, W, H), QColor(255, 255, 255))
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    painter.setRenderHint(QPainter.TextAntialiasing, True)

    ink = QColor(32, 36, 42)
    dim = QColor(110, 118, 128)

    f = QFont("Microsoft YaHei")
    f.setPixelSize(int(H * 0.0175))
    f.setBold(True)
    painter.setFont(f)
    painter.setPen(ink)
    painter.drawText(QRect(0, int(H * 0.030), W, int(H * 0.030)),
                     Qt.AlignHCenter | Qt.AlignVCenter, title)

    f2 = QFont("Microsoft YaHei")
    f2.setPixelSize(int(H * 0.0105))
    painter.setFont(f2)
    painter.setPen(dim)
    painter.drawText(QRect(0, int(H * 0.062), W, int(H * 0.018)),
                     Qt.AlignHCenter | Qt.AlignVCenter, subtitle)

    margin_x, margin_y = int(W * 0.075), int(H * 0.028)
    top = int(H * 0.095)
    bottom = int(H * 0.115)
    gap_x, gap_y = int(W * 0.030), int(H * 0.012)
    cell_w = (W - 2 * margin_x - gap_x) // 2
    cell_h = (H - top - bottom - gap_y) // 2
    label_h = int(H * 0.020)

    for i, (key, label, _d, _u) in enumerate(VIEWS):
        col, row = i % 2, i // 2
        x = margin_x + col * (cell_w + gap_x)
        y = top + row * (cell_h + gap_y)
        img = images.get(key)
        if key == "iso" and img is not None:
            img = _trim_white(img)
        box_h = cell_h - label_h
        if img is not None and not img.isNull():
            s = min(float(cell_w) / img.width(), float(box_h) / img.height())
            w, h = max(1, int(img.width() * s)), max(1, int(img.height() * s))
            painter.drawImage(QRect(x + (cell_w - w) // 2, y + (box_h - h) // 2,
                                    w, h), img)
        f3 = QFont("Microsoft YaHei")
        f3.setPixelSize(int(H * 0.0105))
        painter.setFont(f3)
        painter.setPen(ink)
        painter.drawText(QRectF(x, y + box_h, cell_w, label_h),
                         Qt.AlignHCenter | Qt.AlignTop, label)

    f4 = QFont("Microsoft YaHei")
    f4.setPixelSize(int(H * 0.0085))
    painter.setFont(f4)
    painter.setPen(dim)
    painter.drawText(QRect(margin_x, H - bottom + int(H * 0.008),
                           W - 2 * margin_x, bottom - int(H * 0.012)),
                     Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, footer)


def compose(images, png_path, pdf_path, title, subtitle, footer):
    """拼 A4 整页，同时出 PNG（300 dpi）与 PDF（300 dpi 位图版）。"""
    W, H = A4_300
    canvas = QImage(W, H, QImage.Format_RGB32)
    canvas.fill(Qt.white)
    p = QPainter(canvas)
    try:
        _page(p, W, H, images, title, subtitle, footer)
    finally:
        p.end()
    os.makedirs(os.path.dirname(os.path.abspath(png_path)), exist_ok=True)
    if not canvas.save(png_path, "PNG"):
        raise RuntimeError("PNG 写入失败：%s" % png_path)

    if pdf_path:
        writer = QPdfWriter(pdf_path)
        writer.setPageSize(QPageSize(QPageSize.A4))
        writer.setResolution(300)
        writer.setPageMargins(QMarginsF(0, 0, 0, 0))
        writer.setTitle(title)
        writer.setCreator("FlyUI Studio")
        p2 = QPainter(writer)
        try:
            _page(p2, writer.width(), writer.height(), images, title,
                  subtitle, footer)
        finally:
            p2.end()
    return {"png": png_path, "pdf": pdf_path}


def export_views(mesh_path, groups, out_dir, title, subtitle="",
                 quality_note="", save_single=True):
    """一次导出：四张单视图 + A4 拼版 PNG/PDF，返回产物清单。"""
    t0 = time.time()
    images, info = render_views(mesh_path, groups)
    os.makedirs(out_dir, exist_ok=True)
    files = []
    if save_single:
        for key, label, _d, _u in VIEWS:
            fp = os.path.join(out_dir, "%s.png" % key)
            images[key].save(fp, "PNG")
            files.append({"kind": "view", "view": key, "label": label,
                          "path": fp,
                          "bytes": os.path.getsize(fp) if os.path.exists(fp) else 0})
    png = os.path.join(out_dir, "three_view.png")
    pdf = os.path.join(out_dir, "three_view.pdf")
    compose(images, png, pdf, title, subtitle, quality_note)
    files.append({"kind": "sheet", "path": png,
                  "bytes": os.path.getsize(png) if os.path.exists(png) else 0})
    files.append({"kind": "sheet", "path": pdf,
                  "bytes": os.path.getsize(pdf) if os.path.exists(pdf) else 0})
    return {"files": files, "scale": info["scale"],
            "elapsed_ms": round((time.time() - t0) * 1000, 1)}
