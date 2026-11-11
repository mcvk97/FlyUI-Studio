"""基础设施层：导出物落盘（CSV / STL）。

为什么 STL 自己写、不用 `vtkSTLWriter`：
runtime 的 VTK 是裁剪版，`vtkIOGeometry`（vtkSTLWriter 所在模块）被去掉了
（2026-11-11 实测 import 失败）。二进制 STL 的格式只有 84 字节头 + 每面 50 字节，
自己写比往依赖里加模块更稳，也顺手把"退化面"这类脏数据处理掉。
"""

from __future__ import annotations

import csv
import os
import struct


def write_csv(rows, path, columns):
    """写 CSV：UTF-8 BOM + CRLF。

    BOM 是给 Excel 的——没有它，双击打开中文全是乱码；
    CRLF 是给记事本/Excel 的换行习惯，Windows 上不接受纯 LF 的场合不少。
    """
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(columns), extrasaction="ignore",
                           lineterminator="\r\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return path


def _triangles(meshes):
    """把各部件网格摊成三角面列表：[(法向, v0, v1, v2)]。

    法向按右手定则现算而不是信任上游：内核网格里同一部件的三角形绕序是
    一致的，但退化面（面积≈0）会让归一化炸成 NaN，那会写出一份
    连 Meshlab 都打不开的 STL。
    """
    out = []
    for m in meshes:
        p = getattr(m, "points", None) or []
        t = getattr(m, "tris", None) or []
        nv = len(p) // 3
        for k in range(0, len(t) - 2, 3):
            i0, i1, i2 = t[k], t[k + 1], t[k + 2]
            if not (0 <= i0 < nv and 0 <= i1 < nv and 0 <= i2 < nv):
                continue                       # 索引越界：宁可少一个面也不要坏文件
            a = (p[3 * i0], p[3 * i0 + 1], p[3 * i0 + 2])
            b = (p[3 * i1], p[3 * i1 + 1], p[3 * i1 + 2])
            c = (p[3 * i2], p[3 * i2 + 1], p[3 * i2 + 2])
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            nx = uy * vz - uz * vy
            ny = uz * vx - ux * vz
            nz = ux * vy - uy * vx
            ln = (nx * nx + ny * ny + nz * nz) ** 0.5
            if ln < 1e-12:
                nrm = (0.0, 0.0, 0.0)
            else:
                nrm = (nx / ln, ny / ln, nz / ln)
            out.append((nrm, a, b, c))
    return out


def write_stl(meshes, path, binary=True):
    """整机 STL。单位与坐标系与算例一致（m，X 向后 / Y 向右 / Z 向上）。

    二进制是默认：同一份 GA 模型 ASCII 约 4 MB、二进制约 250 KB，
    而两者精度都是 float32，ASCII 只是"人眼可读"，对下游没有收益。
    """
    tris = _triangles(meshes)
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    if binary:
        head = b"FlyUI Studio export (binary STL, unit=m)"
        with open(path, "wb") as f:
            f.write(head.ljust(80, b" ")[:80])
            f.write(struct.pack("<I", len(tris)))
            for nrm, a, b, c in tris:
                f.write(struct.pack("<12fH", nrm[0], nrm[1], nrm[2],
                                    a[0], a[1], a[2], b[0], b[1], b[2],
                                    c[0], c[1], c[2], 0))
    else:
        with open(path, "w", encoding="ascii", newline="\n") as f:
            f.write("solid flyui\n")
            for nrm, a, b, c in tris:
                f.write("  facet normal %.6e %.6e %.6e\n" % nrm)
                f.write("    outer loop\n")
                for v in (a, b, c):
                    f.write("      vertex %.6e %.6e %.6e\n" % v)
                f.write("    endloop\n  endfacet\n")
            f.write("endsolid flyui\n")
    return {"path": path, "triangles": len(tris),
            "bytes": os.path.getsize(path) if os.path.exists(path) else 0,
            "binary": bool(binary)}
