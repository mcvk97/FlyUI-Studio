"""逐段编辑的前置验证：段号语义会不会漂移（开发用）。

背景：内核侧 `build_fuselage` 加站位用的是 `InsertXSec(g, 1, XS_ELLIPSE)`
——插在**索引 1**（机头后面第一个中间截面之后）。若如此，插入后
OpenVSP 内部 XSec 顺序变成 [点, 新, 原1, 原2, 原3, 点]，
于是「第1站位」对应的就变成了新插入的那个，原第1站位被挤到第2。

这在逐段编辑界面里是致命的：用户改「第3站位」，实际改到的是原来的第1站位。

本探测直接看几何：
1. 建 5 段站位的机身，逐站位设**不同宽度**（1.0/2.0/3.0/4.0/5.0）；
2. 导出 STL，按 X 位置分 5 段，量每段的宽度；
3. 看第 i 段的实际宽度是否等于设定的第 i 个值 —— 不等就是错位。

同时测：
4. `DeleteXSec` 是否可用（删站位）；
5. 追加站位应插在哪个索引（逐个试，看哪个索引能让新站位落在末尾）。

用法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_section_index.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

OPENVSP_PY = os.environ.get("FLYUI_OPENVSP_PY", r"D:\OpenVSP-3.42.3-win64\python")


def _boot():
    for p in (os.path.join(OPENVSP_PY, "openvsp"),
              os.path.join(OPENVSP_PY, "openvsp_config")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp
    return vsp


def _stl_verts(path):
    pts = []
    for line in open(path, encoding="utf-8", errors="ignore"):
        parts = line.split()
        if len(parts) == 4 and parts[0] == "vertex":
            try:
                pts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError:
                pass
    return pts


def _width_by_x(pts, n_bins):
    """按 X 分箱量宽度（机身为椭圆截面，宽度取 z 跨度的近似）。

    机身截面是椭圆，z 方向跨度 = 高度，y 方向跨度 = 宽度。
    这里用 y 方向跨度量宽度（对称 y），按 x 分箱。
    """
    xs = [p[0] for p in pts]
    x0, x1 = min(xs), max(xs)
    out = []
    for i in range(n_bins):
        lo = x0 + (x1 - x0) * i / n_bins
        hi = x0 + (x1 - x0) * (i + 1) / n_bins
        band = [p for p in pts if lo <= p[0] < hi]
        if not band:
            out.append(None)
            continue
        ys = [p[1] for p in band]
        out.append(round(max(ys) - min(ys), 4))
    return out


def q1_index_semantics(vsp):
    """逐站位设不同宽度 → 看第 i 段实际宽度对不对得上。"""
    out = []
    for n_sec in (3, 5):
        vsp.ClearVSPModel()
        g = vsp.AddGeom("FUSELAGE")
        vsp.Update()
        sid = vsp.GetXSecSurf(g, 0)
        # 按现有 worker 的做法补站位
        want = n_sec
        have = vsp.GetNumXSec(sid) - 2
        for _ in range(max(0, want - have)):
            vsp.InsertXSec(g, 1, vsp.XS_ELLIPSE)
            vsp.Update()
            sid = vsp.GetXSecSurf(g, 0)
        n = vsp.GetNumXSec(sid)
        inner = list(range(1, n - 1))
        widths = [1.0 + i for i in range(len(inner))]     # 1.0,2.0,3.0,...
        for k, i in enumerate(inner):
            vsp.SetXSecWidthHeight(vsp.GetXSec(sid, i), widths[k], widths[k] * 1.2)
        vsp.Update()
        stl = os.path.join(tempfile.gettempdir(), "flyui-idx-%d.stl" % n_sec)
        if os.path.exists(stl):
            os.remove(stl)
        vsp.ExportFile(stl, vsp.SET_ALL, vsp.EXPORT_STL)
        pts = _stl_verts(stl)
        measured = _width_by_x(pts, len(inner))
        out.append({
            "n_sec": n_sec, "num_xsec": n, "inner": inner,
            "want_widths": widths,
            "measured_by_x": measured,
            # 判定：按 x 从机头到机尾分箱，宽度应单调递增（1,2,3,...）
            "monotonic_increasing": (all(
                measured[i] is not None and measured[i + 1] is not None
                and measured[i + 1] > measured[i]
                for i in range(len(measured) - 1)) if measured else False),
        })
    return out


def q2_delete_xsec(vsp):
    """DeleteXSec 能不能用？"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n0 = vsp.GetNumXSec(sid)
    res = {"n0": n0, "has_attr": hasattr(vsp, "DeleteXSec")}
    if res["has_attr"]:
        for idx in (1, 2, 3):
            vsp.ClearVSPModel()
            g = vsp.AddGeom("FUSELAGE")
            vsp.Update()
            sid = vsp.GetXSecSurf(g, 0)
            before = vsp.GetNumXSec(sid)
            try:
                vsp.DeleteXSec(g, idx)
                vsp.Update()
                res[f"delete_{idx}"] = {
                    "before": before,
                    "after": vsp.GetNumXSec(vsp.GetXSecSurf(g, 0)),
                }
            except Exception as e:      # noqa: BLE001
                res[f"delete_{idx}"] = {"error": str(e)[:100]}
    return res


def q3_append_index(vsp):
    """追加站位：插在哪个索引，新站位才落在末尾且不打乱已有站位。"""
    res = []
    for idx in (1, 2, 3):
        vsp.ClearVSPModel()
        g = vsp.AddGeom("FUSELAGE")
        vsp.Update()
        sid = vsp.GetXSecSurf(g, 0)
        n0 = vsp.GetNumXSec(sid)
        # 先给 3 个中间站位设 1/2/3 宽
        inner = list(range(1, n0 - 1))
        for k, i in enumerate(inner):
            vsp.SetXSecWidthHeight(vsp.GetXSec(sid, i), 1.0 + k, 1.2 + k)
        vsp.Update()
        # 在 idx 处插入
        try:
            vsp.InsertXSec(g, idx, vsp.XS_ELLIPSE)
            vsp.Update()
        except Exception as e:      # noqa: BLE001
            res.append({"index": idx, "error": str(e)[:100]})
            continue
        sid = vsp.GetXSecSurf(g, 0)
        n1 = vsp.GetNumXSec(sid)
        # 读回每个站位的 XLocPercent 与宽度，看新站位落在哪
        rows = []
        for i in range(n1):
            xs = vsp.GetXSec(sid, i)
            row = {"i": i, "shape": vsp.GetXSecShape(xs)}
            for nm in ("XLocPercent", "Ellipse_Width"):
                try:
                    row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 4)
                except Exception:   # noqa: BLE001
                    row[nm] = None
            rows.append(row)
        res.append({"index": idx, "n0": n0, "n1": n1, "rows": rows})
    return res


def main():
    vsp = _boot()
    os.chdir(tempfile.mkdtemp(prefix="flyui-idx-"))
    out = {"openvsp": vsp.GetVSPVersion()}
    out["q1_index_semantics"] = q1_index_semantics(vsp)
    out["q2_delete_xsec"] = q2_delete_xsec(vsp)
    out["q3_append_index"] = q3_append_index(vsp)
    path = os.path.join(ROOT, "tools", "probe_section_index_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
