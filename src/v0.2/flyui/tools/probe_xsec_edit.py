"""落地细节探测：三个必须答对才能动手实现的问题。

1. 机身加站位：`InsertXSec` 到底怎么调才有效（上一轮探测 num_xsec 没变）。
2. 多翼段的弦长连续性：段 s 的梢弦被下一段根弦顶掉，还是写入顺序造成的假象？
3. 每段翼型（XSecCurve）能不能用组名定位（"XSecCurve_2"），还是只能用参数 ID 序号。

答错任何一个，截面编辑功能都会写成"看起来能改、实际改了没反应"。

## 用法

    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_xsec_edit.py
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


def q1_insert_xsec(vsp):
    """机身加站位：几种 index 约定逐一试，看哪个能真加出截面。"""
    out = []
    for idx in (0, 1, 2, 3, 4):
        vsp.ClearVSPModel()
        g = vsp.AddGeom("FUSELAGE")
        vsp.Update()
        sid = vsp.GetXSecSurf(g, 0)
        n0 = vsp.GetNumXSec(sid)
        try:
            ret = vsp.InsertXSec(g, idx, vsp.XS_ELLIPSE)
        except Exception as e:     # noqa: BLE001
            out.append({"index": idx, "error": str(e)})
            continue
        vsp.Update()
        n1 = vsp.GetNumXSec(sid)
        shapes = [vsp.GetXSecShape(vsp.GetXSec(sid, i)) for i in range(n1)]
        out.append({"index": idx, "ret": ret, "n_before": n0, "n_after": n1,
                    "added": n1 - n0, "shapes": shapes})
    # 另一个方向：InsertXSec 成功后逐截面设宽高，看新截面是否独立
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    for i in range(1, vsp.GetNumXSec(sid) - 1):
        vsp.InsertXSec(g, 1, vsp.XS_ELLIPSE)
    vsp.Update()
    n = vsp.GetNumXSec(sid)
    rows = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i, "shape": vsp.GetXSecShape(xs)}
        for nm in ("XLocPercent", "Ellipse_Width", "Ellipse_Height"):
            try:
                row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 5)
            except Exception:      # noqa: BLE001
                pass
        rows.append(row)
    return {"insert_trials": out, "insert_3x_at_1": {"n": n, "rows": rows}}


def q2_chord_continuity(vsp):
    """多翼段弦长连续性：写入顺序是否影响结果。"""
    results = {}
    for order in ("forward", "reverse"):
        vsp.ClearVSPModel()
        g = vsp.AddGeom("WING")
        vsp.Update()
        vsp.SplitWingXSec(g, 1)
        vsp.Update()
        for s in (1, 2):
            vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                               vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
        vsp.Update()
        want = {1: (4.0, 1.4), 2: (5.0, 2.2)}
        secs = (1, 2) if order == "forward" else (2, 1)
        for s in secs:
            root, tip = want[s]
            vsp.SetParmVal(g, "Root_Chord", "XSec_%d" % s, root)
            vsp.SetParmVal(g, "Tip_Chord", "XSec_%d" % s, tip)
            vsp.Update()
        sid = vsp.GetXSecSurf(g, 0)
        rows = []
        for i in range(vsp.GetNumXSec(sid)):
            xs = vsp.GetXSec(sid, i)
            row = {"i": i}
            for nm in ("Root_Chord", "Tip_Chord"):
                try:
                    row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 5)
                except Exception:  # noqa: BLE001
                    pass
            rows.append(row)
        results[order] = {"want": {str(k): v for k, v in want.items()},
                          "xsecs": rows}
    return results


def q3_curve_group(vsp):
    """每段翼型：能不能用组名 "XSecCurve_N" 定位，还是只能用参数 ID 序号。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("WING")
    vsp.Update()
    vsp.SplitWingXSec(g, 1)
    vsp.Update()
    for s in (1, 2):
        vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                           vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
    vsp.Update()

    by_name = []
    for grp in ("XSecCurve", "XSecCurve_1", "XSecCurve_2", "XSecCurve_3"):
        try:
            vsp.SetParmVal(g, "ThickChord", grp, 0.22)
            vsp.Update()
            got = float(vsp.GetParmVal(g, "ThickChord", grp))
            by_name.append({"group": grp, "ok": True,
                            "after": round(got, 5),
                            "kept": abs(got - 0.22) < 1e-9})
        except Exception as e:     # noqa: BLE001
            by_name.append({"group": grp, "ok": False, "error": str(e)})

    # 用参数 ID 序号写第 2 份，确认与段 2 对应
    pids = [pid for pid in vsp.GetGeomParmIDs(g)
            if vsp.GetParmGroupName(pid) == "XSecCurve"
            and vsp.GetParmName(pid) == "ThickChord"]
    id_write = []
    if len(pids) >= 2:
        before = [round(float(vsp.GetParmVal(p)), 5) for p in pids]
        vsp.SetParmVal(pids[1], 0.18)
        vsp.Update()
        after = [round(float(vsp.GetParmVal(p)), 5) for p in pids]
        id_write = {"count": len(pids), "before": before, "after": after}

    # 各段翼型是否独立影响几何：改第 2 份，看 TotalArea / MAC 变不变
    derived_before = {}
    for pid in vsp.GetGeomParmIDs(g):
        if vsp.GetParmGroupName(pid) == "WingGeom":
            derived_before[vsp.GetParmName(pid)] = round(float(vsp.GetParmVal(pid)), 5)
    if len(pids) >= 2:
        vsp.SetParmVal(pids[1], 0.25)
        vsp.Update()
    derived_after = {}
    for pid in vsp.GetGeomParmIDs(g):
        if vsp.GetParmGroupName(pid) == "WingGeom":
            derived_after[vsp.GetParmName(pid)] = round(float(vsp.GetParmVal(pid)), 5)
    return {"by_group_name": by_name, "by_id": id_write,
            "derived_before": {k: derived_before.get(k) for k in
                               ("TotalSpan", "TotalArea", "MAC")},
            "derived_after": {k: derived_after.get(k) for k in
                              ("TotalSpan", "TotalArea", "MAC")}}


def main():
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-probe4-")
    os.chdir(tmp)
    out = {"openvsp": vsp.GetVSPVersion()}
    out["q1_insert_xsec"] = q1_insert_xsec(vsp)
    out["q2_chord_continuity"] = q2_chord_continuity(vsp)
    out["q3_curve_group"] = q3_curve_group(vsp)

    print("=== Q1 机身加站位 ===")
    for t in out["q1_insert_xsec"]["insert_trials"]:
        print("  ", t)
    d = out["q1_insert_xsec"]["insert_3x_at_1"]
    print("  连插 3 次后 n =", d["n"])
    for r in d["rows"]:
        print("   ", r)

    print("\n=== Q2 多翼段弦长连续性 ===")
    for k, v in out["q2_chord_continuity"].items():
        print("  ", k, "want", v["want"])
        for r in v["xsecs"]:
            print("     ", r)

    print("\n=== Q3 每段翼型 ===")
    q3 = out["q3_curve_group"]
    for r in q3["by_group_name"]:
        print("  ", r)
    print("  by_id:", q3["by_id"])
    print("  derived:", q3["derived_before"], "->", q3["derived_after"])

    path = os.path.join(ROOT, "tools", "probe_xsec_edit_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\n结果已写入", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
