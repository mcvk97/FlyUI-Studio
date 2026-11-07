"""方案可行性探测：网格密度参数、每段翼型定位、机身偏心。

四项，都是"补完设计能力"要落地就必须先确认的：

1. `Shape.Tess_U / Tess_W` 能不能写 —— 现在界面上"弦向分段数 / 展向分段数"
   两个参数在 OpenVSP 路径下是完全无效的（内核 STL 不吃它们），
   如果这两个参数可写，就能让它们真正起作用。
2. 每段翼型怎么定位：`XSecCurve_N` 的 N 到底对应哪个 XSec。
   上一轮只看到 XSecCurve_1 / XSecCurve_2 可写，编号与段的对应关系要钉死。
3. 机身能不能加站位之外的"上/下偏心"（规格书 §4.2.2 要求每个截面含偏心）。
4. 机翼能不能直接 InsertXSec 加段（与 SplitWingXSec 的区别）。

## 用法

    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_misc.py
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


def try_set(vsp, gid, name, group, val):
    try:
        vsp.SetParmVal(gid, name, group, float(val))
        vsp.Update()
        got = float(vsp.GetParmVal(gid, name, group))
        return {"group": group, "name": name, "written": val,
                "after": round(got, 5),
                "kept": abs(got - float(val)) < 1e-6 * max(1.0, abs(float(val)))}
    except Exception as e:          # noqa: BLE001
        return {"group": group, "name": name, "error": str(e)}


def q1_tess(vsp):
    """网格密度参数：Shape.Tess_U / Tess_W / XSec.SectTess_U。"""
    out = {}
    for kind in ("WING", "FUSELAGE", "POD"):
        vsp.ClearVSPModel()
        g = vsp.AddGeom(kind)
        vsp.Update()
        rows = []
        for grp, nm, val in (("Shape", "Tess_U", 12.0), ("Shape", "Tess_W", 9.0),
                             ("XSec", "SectTess_U", 11.0)):
            rows.append(try_set(vsp, g, nm, grp, val))
        out[kind] = rows
    return out


def q2_curve_map(vsp):
    """每段翼型：XSecCurve_N 的 N 与 XSec 序号的对应。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("WING")
    vsp.Update()
    vsp.SplitWingXSec(g, 1)
    vsp.Update()
    for s in (1, 2):
        vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                           vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)

    # 先把每份 ThickChord 标成不同值（0.11 / 0.12 / 0.13 ...），
    # 再用组名逐个读回来，看 XSecCurve_N 对应第几份
    pids = [pid for pid in vsp.GetGeomParmIDs(g)
            if vsp.GetParmGroupName(pid) == "XSecCurve"
            and vsp.GetParmName(pid) == "ThickChord"]
    tags = []
    for k, pid in enumerate(pids):
        v = 0.10 + 0.01 * (k + 1)
        vsp.SetParmVal(pid, v)
        tags.append((k, round(v, 4)))
    vsp.Update()

    reads = []
    for grp in ("XSecCurve", "XSecCurve_1", "XSecCurve_2", "XSecCurve_3",
                "XSecCurve_4"):
        try:
            got = round(float(vsp.GetParmVal(g, "ThickChord", grp)), 4)
            reads.append({"group": grp, "value": got})
        except Exception as e:      # noqa: BLE001
            reads.append({"group": grp, "error": str(e)})
    return {"num_xsec": n, "tagged_by_id_index": tags, "read_by_group": reads}


def q3_offset(vsp):
    """机身每站位的上/下偏心（YLocPercent / ZLocPercent）。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    rows = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i}
        for nm in ("XLocPercent", "YLocPercent", "ZLocPercent"):
            try:
                row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 5)
            except Exception:      # noqa: BLE001
                pass
        rows.append(row)
    # 试着把中间站位往下偏 0.1，看能不能存活
    writes = []
    try:
        xs = vsp.GetXSec(sid, 2)
        pid = vsp.GetXSecParm(xs, "ZLocPercent")
        before = float(vsp.GetParmVal(pid))
        vsp.SetParmVal(pid, -0.1)
        vsp.Update()
        after = float(vsp.GetParmVal(pid))
        writes.append({"name": "ZLocPercent", "before": round(before, 5),
                       "after": round(after, 5),
                       "kept": abs(after - (-0.1)) < 1e-9})
    except Exception as e:         # noqa: BLE001
        writes.append({"error": str(e)})
    return {"xsecs": rows, "offset_write": writes}


def q4_wing_insert(vsp):
    """机翼加段：InsertXSec 与 SplitWingXSec 的差别。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("WING")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    before = vsp.GetNumXSec(sid)
    rows = []
    for idx in (0, 1, 2):
        try:
            vsp.InsertXSec(g, idx, vsp.XS_FOUR_SERIES)
            vsp.Update()
            rows.append({"index": idx,
                         "num_xsec": vsp.GetNumXSec(sid),
                         "shapes": [vsp.GetXSecShape(vsp.GetXSec(sid, i))
                                    for i in range(vsp.GetNumXSec(sid))]})
        except Exception as e:     # noqa: BLE001
            rows.append({"index": idx, "error": str(e)})
    # 拆段法对比
    vsp.ClearVSPModel()
    g2 = vsp.AddGeom("WING")
    vsp.Update()
    sid2 = vsp.GetXSecSurf(g2, 0)
    vsp.SplitWingXSec(g2, 1)
    vsp.Update()
    split = {"num_xsec": vsp.GetNumXSec(sid2),
             "shapes": [vsp.GetXSecShape(vsp.GetXSec(sid2, i))
                        for i in range(vsp.GetNumXSec(sid2))]}
    return {"insert_before": before, "insert_trials": rows, "split": split}


def main():
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-probe5-")
    os.chdir(tmp)
    out = {"openvsp": vsp.GetVSPVersion()}
    out["q1_tess"] = q1_tess(vsp)
    out["q2_curve_map"] = q2_curve_map(vsp)
    out["q3_offset"] = q3_offset(vsp)
    out["q4_wing_insert"] = q4_wing_insert(vsp)

    print("=== Q1 网格密度参数 ===")
    for k, rows in out["q1_tess"].items():
        print(" ", k)
        for r in rows:
            print("   ", r)

    print("\n=== Q2 每段翼型定位 ===")
    q2 = out["q2_curve_map"]
    print("  num_xsec =", q2["num_xsec"])
    print("  按 ID 序号打标:", q2["tagged_by_id_index"])
    for r in q2["read_by_group"]:
        print("   ", r)

    print("\n=== Q3 机身偏心 ===")
    for r in out["q3_offset"]["xsecs"]:
        print("   ", r)
    print("  写入:", out["q3_offset"]["offset_write"])

    print("\n=== Q4 机翼加段 ===")
    print("  初始 num_xsec =", out["q4_wing_insert"]["insert_before"])
    for r in out["q4_wing_insert"]["insert_trials"]:
        print("   ", r)
    print("  SplitWingXSec:", out["q4_wing_insert"]["split"])

    path = os.path.join(ROOT, "tools", "probe_misc_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\n结果已写入", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
