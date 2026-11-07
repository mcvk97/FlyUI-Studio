"""截面编辑功能的前置探测（开发用，不随产品发布）。

要答对四个问题，否则「截面编辑」会做成"看起来能改、实际改了没反应"：

1. **逐站位形状**：ChangeXSecShape 能不能只改某一个中间截面，
   而不动其它截面？（能力清单 A2）
2. **逐站位 Z 偏心**：机身截面有没有可写的 Z 位置参数？
   现有 `sec{n}_zoff` 参数在 worker 里根本没被读——是空转参数。
3. **逐段翼型**：XSecCurve_1 / XSecCurve_2 组名能否各写各的？
   （能力清单 A3）
4. **翼段翼型的外形影响**：改第 2 段的翼型，会不会把第 1 段也带偏？

用法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_section_edit.py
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


def q1_per_station_shape(vsp):
    """逐站位切形状：只改第 2 个中间截面，其它截面保持不变。"""
    out = []
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    before = [vsp.GetXSecShape(vsp.GetXSec(sid, i)) for i in range(n)]

    # 只把第 2 个中间截面（索引 2）切成圆角矩形
    try:
        vsp.ChangeXSecShape(sid, 2, vsp.XS_ROUNDED_RECTANGLE)
        vsp.Update()
        ok = True
        err = ""
    except Exception as e:      # noqa: BLE001
        ok = False
        err = str(e)
    after = [vsp.GetXSecShape(vsp.GetXSec(sid, i)) for i in range(n)]

    # 切形状后宽高参数名变了吗
    parm_names = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        for nm in ("Ellipse_Width", "Ellipse_Height", "RoundedRect_Width",
                   "RoundedRect_Height", "XLocPercent", "ZLocPercent",
                   "ZLocation", "YLocPercent"):
            try:
                vsp.GetXSecParm(xs, nm)
                parm_names.append({"i": i, "name": nm})
            except Exception:   # noqa: BLE001
                pass
    return {"n_xsec": n, "before": before, "after": after,
            "changed_only_2": ok and after[2] != before[2]
            and after[0] == before[0] and after[1] == before[1]
            and after[-1] == before[-1],
            "error": err, "writable_parms": parm_names}


def q2_station_z(vsp):
    """机身截面能不能逐站位设 Z 偏心（对应参数 sec{n}_zoff）。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    rows = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i, "shape": vsp.GetXSecShape(xs)}
        for nm in ("XLocPercent", "ZLocPercent", "ZLocation", "YLocPercent",
                   "Ellipse_Width", "Ellipse_Height"):
            try:
                pid = vsp.GetXSecParm(xs, nm)
                row[nm] = round(float(vsp.GetParmVal(pid)), 5)
            except Exception:   # noqa: BLE001
                row[nm] = None
        rows.append(row)
    # 试着写 ZLocPercent（若存在）
    write = None
    try:
        xs = vsp.GetXSec(sid, 2)
        pid = vsp.GetXSecParm(xs, "ZLocPercent")
        vsp.SetParmVal(pid, 0.3)
        vsp.Update()
        write = {"ok": True, "after": round(float(vsp.GetParmVal(pid)), 5)}
    except Exception as e:      # noqa: BLE001
        write = {"ok": False, "error": str(e)}
    return {"rows": rows, "write_ZLocPercent": write}


def q3_per_segment_airfoil(vsp):
    """逐段翼型：XSecCurve_N 各写各的，互不影响。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("WING")
    vsp.Update()
    vsp.SplitWingXSec(g, 1)
    vsp.Update()
    for s in (1, 2):
        vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                           vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
    vsp.Update()

    rows = []
    for grp in ("XSecCurve_1", "XSecCurve_2"):
        for nm, val in (("ThickChord", 0.11), ("Camber", 0.03),
                        ("CamberLoc", 0.45)):
            try:
                vsp.SetParmVal(g, nm, grp, val)
                ok = True
                err = ""
            except Exception as e:  # noqa: BLE001
                ok = False
                err = str(e)
            vsp.Update()
            got = None
            try:
                got = round(float(vsp.GetParmVal(g, nm, grp)), 5)
            except Exception:   # noqa: BLE001
                pass
            rows.append({"group": grp, "name": nm, "ok": ok, "after": got,
                         "error": err})

    # 读回两段的厚弦，确认互不串
    state = {}
    for grp in ("XSecCurve_1", "XSecCurve_2"):
        for nm in ("ThickChord", "Camber", "CamberLoc"):
            try:
                state[f"{grp}.{nm}"] = round(float(vsp.GetParmVal(g, nm, grp)), 5)
            except Exception:   # noqa: BLE001
                state[f"{grp}.{nm}"] = None

    # 外形派生量
    derived = {}
    for pid in vsp.GetGeomParmIDs(g):
        if vsp.GetParmGroupName(pid) == "WingGeom":
            derived[vsp.GetParmName(pid)] = round(float(vsp.GetParmVal(pid)), 5)
    return {"writes": rows, "state": state,
            "derived": {k: derived.get(k) for k in
                        ("TotalSpan", "TotalArea", "MAC", "TotalAR")}}


def q4_wing_split_and_curve(vsp):
    """翼段数 >2 时，XSecCurve_N 的 N 到几为止？"""
    out = []
    for n_split in (1, 2, 3):
        vsp.ClearVSPModel()
        g = vsp.AddGeom("WING")
        vsp.Update()
        for i in range(1, n_split + 1):
            try:
                vsp.SplitWingXSec(g, i)
                vsp.Update()
            except Exception as e:  # noqa: BLE001
                out.append({"n_split": n_split, "error": str(e)})
                break
        sid = vsp.GetXSecSurf(g, 0)
        n = vsp.GetNumXSec(sid)
        groups = []
        for s in range(1, n_split + 2):
            grp = "XSecCurve_%d" % s
            try:
                vsp.SetParmVal(g, "ThickChord", grp, 0.15)
                vsp.Update()
                groups.append({"group": grp, "ok": True,
                               "after": round(float(vsp.GetParmVal(g, "ThickChord", grp)), 5)})
            except Exception as e:  # noqa: BLE001
                groups.append({"group": grp, "ok": False, "error": str(e)})
        out.append({"n_split": n_split, "num_xsec": n, "curve_groups": groups})
    return out


def main():
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-probe-sec-")
    os.chdir(tmp)
    out = {"openvsp": vsp.GetVSPVersion()}
    out["q1_per_station_shape"] = q1_per_station_shape(vsp)
    out["q2_station_z"] = q2_station_z(vsp)
    out["q3_per_segment_airfoil"] = q3_per_segment_airfoil(vsp)
    out["q4_wing_split_and_curve"] = q4_wing_split_and_curve(vsp)
    path = os.path.join(ROOT, "tools", "probe_section_edit_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
