"""第二节探测：GetXSecParm 的定位到底准不准（开发用）。

上一个探测暴露了一个危险信号：对**尖头点截面**调 `GetXSecParm(xs, "Ellipse_Width")`
居然没报错——说明这个 API 可能是**在整条机身里按名字搜**，
而不是"在指定截面里找"。如果真是这样，`SetXSecWidthHeight` 之外的写法
就会写错截面。

这一节答四个问题：
1. 逐截面写 ZLocPercent，是否只影响目标截面？
2. 逐截面写宽高（SetXSecWidthHeight），是否只影响目标截面？
3. 切了形状之后，宽高参数名变了，读旧的 Ellipse_Width 会读到什么？
4. 首尾尖头截面（XS_POINT）的 XLocPercent 是不是派生量（不可写）？

用法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_section_scope.py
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


def _read(vsp, sid, n, names):
    rows = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i, "shape": vsp.GetXSecShape(xs)}
        for nm in names:
            try:
                row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 5)
            except Exception:   # noqa: BLE001
                row[nm] = None
        rows.append(row)
    return rows


def q1_zloc_scoping(vsp):
    """逐截面写 ZLocPercent，看是否只影响目标截面。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    names = ("XLocPercent", "ZLocPercent", "Ellipse_Width", "Ellipse_Height")
    before = _read(vsp, sid, n, names)

    writes = []
    for i, val in ((1, 0.10), (2, 0.25), (3, 0.40)):
        try:
            xs = vsp.GetXSec(sid, i)
            pid = vsp.GetXSecParm(xs, "ZLocPercent")
            vsp.SetParmVal(pid, val)
            vsp.Update()
            writes.append({"i": i, "want": val, "ok": True})
        except Exception as e:      # noqa: BLE001
            writes.append({"i": i, "want": val, "ok": False, "error": str(e)})
    after = _read(vsp, sid, n, names)

    # 判定：目标截面 ZLocPercent 是否等于写入值，其它截面是否仍为 0
    isolated = True
    for row in after:
        i = row["i"]
        if 1 <= i <= 3:
            want = {1: 0.10, 2: 0.25, 3: 0.40}[i]
            if row["ZLocPercent"] is None or abs(row["ZLocPercent"] - want) > 1e-6:
                isolated = False
        else:
            if row["ZLocPercent"] not in (0.0, None):
                isolated = False
    return {"before": before, "writes": writes, "after": after,
            "isolated": isolated}


def q2_widthheight_scoping(vsp):
    """逐截面 SetXSecWidthHeight，看是否只影响目标截面。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    names = ("Ellipse_Width", "Ellipse_Height")
    before = _read(vsp, sid, n, names)

    for i, (w, h) in ((1, (1.1, 1.4)), (2, (2.2, 2.6)), (3, (0.9, 1.2))):
        try:
            vsp.SetXSecWidthHeight(vsp.GetXSec(sid, i), w, h)
        except Exception:   # noqa: BLE001
            pass
    vsp.Update()
    after = _read(vsp, sid, n, names)

    isolated = True
    for row in after:
        i = row["i"]
        want = {1: (1.1, 1.4), 2: (2.2, 2.6), 3: (0.9, 1.2)}.get(i)
        if want:
            if (row["Ellipse_Width"] is None
                    or abs(row["Ellipse_Width"] - want[0]) > 1e-6
                    or abs(row["Ellipse_Height"] - want[1]) > 1e-6):
                isolated = False
    return {"before": before, "after": after, "isolated": isolated}


def q3_shape_change_parmnames(vsp):
    """切形状后，宽高参数名怎么变？读旧名字会读到什么？"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    names = ("Ellipse_Width", "Ellipse_Height", "RoundedRect_Width",
             "RoundedRect_Height", "Circle_Diameter", "Super_Width",
             "Super_Height")
    before = _read(vsp, sid, n, names)

    vsp.ChangeXSecShape(sid, 2, vsp.XS_ROUNDED_RECTANGLE)
    vsp.Update()
    # 切形状后设一次宽高
    try:
        vsp.SetXSecWidthHeight(vsp.GetXSec(sid, 2), 1.7, 2.1)
        vsp.Update()
        set_ok = True
    except Exception as e:      # noqa: BLE001
        set_ok = False
    after = _read(vsp, sid, n, names)

    # 读回来第 2 截面的两个名字，看哪个是真值
    return {"before": before, "after": after, "set_ok": set_ok,
            "note": "切形状后 RoundedRect_Width 应为 1.7；"
                    "Ellipse_Width 若非空说明 API 跨截面搜名字"}


def q4_end_point_xloc(vsp):
    """首尾尖头截面的 XLocPercent 可写吗？"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    rows = []
    for i in (0, 1, n - 1):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i, "shape": vsp.GetXSecShape(xs)}
        try:
            pid = vsp.GetXSecParm(xs, "XLocPercent")
            row["xloc_before"] = round(float(vsp.GetParmVal(pid)), 5)
            vsp.SetParmVal(pid, 0.3 if i == 0 else 0.7)
            vsp.Update()
            row["xloc_after"] = round(float(vsp.GetParmVal(pid)), 5)
            row["kept"] = abs(row["xloc_after"] - row["xloc_before"]) > 1e-9
        except Exception as e:      # noqa: BLE001
            row["error"] = str(e)
        rows.append(row)
    return {"rows": rows}


def main():
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-probe-scope-")
    os.chdir(tmp)
    out = {"openvsp": vsp.GetVSPVersion()}
    out["q1_zloc_scoping"] = q1_zloc_scoping(vsp)
    out["q2_widthheight_scoping"] = q2_widthheight_scoping(vsp)
    out["q3_shape_change_parmnames"] = q3_shape_change_parmnames(vsp)
    out["q4_end_point_xloc"] = q4_end_point_xloc(vsp)
    path = os.path.join(ROOT, "tools", "probe_section_scope_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
