"""结构探测器：查清 OpenVSP 里"多翼段 / 多站位截面"到底能不能写。

## 为什么需要它

M3.5 只探过"单段机翼 + 单截面"的参数可写性，结论只覆盖 XSec_1。
用户提出的"机翼/机身缺少单独截面修改"要落地，必须先确认三件事：

1. WING 用 `SplitWingXSec` 拆成 N 段后，第 2 段的根/梢参数组名是什么
   （是不是 XSec_3 / XSec_4？），每段要不要单独 `SetDriverGroup`；
2. 每段的翼型（XSecCurve 里的 Camber/ThickChord）是不是各存一份；
3. FUSELAGE 的站位（XLocPercent）到底是可写输入还是派生量，
   加截面用 `InsertXSec` 后宽高能不能逐截面独立设。

这三件事决定了参数表怎么设计、算例 JSON 怎么存，不能靠猜。

## 用法

    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_sections.py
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


def _xsecs(vsp, gid):
    sid = vsp.GetXSecSurf(gid, 0)
    n = vsp.GetNumXSec(sid)
    out = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i, "shape": vsp.GetXSecShape(xs)}
        for nm in ("Span", "Root_Chord", "Tip_Chord", "Sweep", "Dihedral",
                   "Twist", "XLocPercent", "Area"):
            try:
                row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 5)
            except Exception:      # noqa: BLE001
                pass
        # 该 XSec 上实际存在的参数组名（用来定位 XSec_1 / XSec_2 ...）
        try:
            groups = []
            for pid in vsp.GetXSecParmIDs(xs):
                g = vsp.GetParmGroupName(pid)
                if g not in groups:
                    groups.append(g)
            row["groups"] = groups
        except Exception:          # noqa: BLE001
            row["groups"] = []
        # 每个 XSec 各有一份 XSecCurve：翼型参数是不是分段独立
        curve = {}
        for nm in ("Camber", "CamberLoc", "ThickChord"):
            try:
                curve[nm] = round(float(vsp.GetParmVal(
                    vsp.GetXSecParm(xs, nm))), 5)
            except Exception:      # noqa: BLE001
                pass
        row["curve"] = curve
        out.append(row)
    return out


def probe_wing(vsp, n_sect):
    """建一个 n 段机翼，列出每段参数与可写性。"""
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "wing")
    vsp.Update()
    for i in range(1, n_sect):
        try:
            vsp.SplitWingXSec(g, i)
            vsp.Update()
        except Exception as e:     # noqa: BLE001
            return {"error": "SplitWingXSec 失败：%s" % e}
    # 每段都要切驱动组，否则写进去会被求解器算回
    for s in range(1, n_sect + 1):
        try:
            vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                               vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
        except Exception:          # noqa: BLE001
            pass
    vsp.Update()
    rows = _xsecs(vsp, g)

    # 试写：第 2 段的根弦 / 梢弦 / 后掠，看能不能独立生效
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    probes = []
    if n >= 4:
        # 第 2 段对应 XSec_3（根）/ XSec_4（梢）
        for idx, nm, val in ((2, "Root_Chord", 3.3), (3, "Tip_Chord", 1.7),
                             (2, "Sweep", 12.0), (2, "Twist", -2.5),
                             (2, "Dihedral", 1.5)):
            xs = vsp.GetXSec(sid, idx)
            try:
                pid = vsp.GetXSecParm(xs, nm)
                before = float(vsp.GetParmVal(pid))
                vsp.SetParmVal(pid, val)
                vsp.Update()
                after = float(vsp.GetParmVal(pid))
                probes.append({"xsec_index": idx, "name": nm,
                               "before": round(before, 5),
                               "written": val, "after": round(after, 5),
                               "kept": abs(after - val) < 1e-6 * max(1.0, abs(val))})
                vsp.SetParmVal(pid, before)
                vsp.Update()
            except Exception as e:  # noqa: BLE001
                probes.append({"xsec_index": idx, "name": nm,
                               "error": str(e)})
    # 第 2 段翼型是否独立于第 1 段
    curve_indep = None
    if n >= 4:
        try:
            a = vsp.GetXSec(sid, 0)
            b = vsp.GetXSec(sid, 2)
            pa = vsp.GetXSecParm(a, "ThickChord")
            pb = vsp.GetXSecParm(b, "ThickChord")
            vsp.SetParmVal(pa, 0.18)
            vsp.Update()
            curve_indep = {
                "xsec0_after": round(float(vsp.GetParmVal(pa)), 5),
                "xsec2_after": round(float(vsp.GetParmVal(pb)), 5),
                "independent": abs(float(vsp.GetParmVal(pa))
                                   - float(vsp.GetParmVal(pb))) > 1e-9,
            }
        except Exception as e:     # noqa: BLE001
            curve_indep = {"error": str(e)}

    # 几何量：TotalSpan / TotalArea 是否随之变化
    derived = {}
    for pid in vsp.GetGeomParmIDs(g):
        if vsp.GetParmGroupName(pid) == "WingGeom":
            derived[vsp.GetParmName(pid)] = round(float(vsp.GetParmVal(pid)), 5)
    return {"num_xsec": n, "xsecs": rows, "write_probes": probes,
            "curve_independent": curve_indep, "derived": derived}


def probe_fuselage(vsp, n_add):
    """机身：默认几个站位；插截面后宽高能否逐站位独立设。"""
    g = vsp.AddGeom("FUSELAGE")
    vsp.SetGeomName(g, "fus")
    vsp.Update()
    before = _xsecs(vsp, g)

    # 站位可写性：写 XLocPercent 看会不会被算回
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    loc = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        try:
            pid = vsp.GetXSecParm(xs, "XLocPercent")
            b = float(vsp.GetParmVal(pid))
            vsp.SetParmVal(pid, min(0.99, b + 0.07))
            vsp.Update()
            a = float(vsp.GetParmVal(pid))
            loc.append({"i": i, "before": round(b, 5), "after": round(a, 5),
                        "kept": abs(a - (b + 0.07)) < 1e-6})
            vsp.SetParmVal(pid, b)
            vsp.Update()
        except Exception as e:     # noqa: BLE001
            loc.append({"i": i, "error": str(e)})

    # 加站位
    add_err = None
    for _ in range(n_add):
        try:
            vsp.InsertXSec(g, n - 1, vsp.XS_ELLIPSE)
            vsp.Update()
            n = vsp.GetNumXSec(sid)
        except Exception as e:     # noqa: BLE001
            add_err = str(e)
            break
    after = _xsecs(vsp, g)

    # 逐截面宽高独立设
    width_probe = []
    for i in range(1, max(1, n - 1)):
        xs = vsp.GetXSec(sid, i)
        try:
            vsp.SetXSecWidthHeight(xs, 1.0 + 0.3 * i, 2.0 + 0.2 * i)
        except Exception as e:     # noqa: BLE001
            width_probe.append({"i": i, "error": str(e)})
    vsp.Update()
    for i in range(1, max(1, n - 1)):
        xs = vsp.GetXSec(sid, i)
        try:
            w = vsp.GetXSecParm(xs, "Ellipse_Width")
            h = vsp.GetXSecParm(xs, "Ellipse_Height")
            width_probe.append({
                "i": i,
                "w": round(float(vsp.GetParmVal(w)), 5),
                "h": round(float(vsp.GetParmVal(h)), 5),
                "expect_w": round(1.0 + 0.3 * i, 5),
                "expect_h": round(2.0 + 0.2 * i, 5),
            })
        except Exception as e:     # noqa: BLE001
            width_probe.append({"i": i, "error": str(e)})

    # 每站位形状能否不同（改一个站位为圆，看别的站位是否被带着变）
    shape_probe = []
    try:
        xs = vsp.GetXSec(sid, 1)
        vsp.ChangeXSecShape(sid, 1, vsp.XS_CIRCLE)
        vsp.Update()
        for i in range(n):
            shape_probe.append({"i": i,
                                "shape": vsp.GetXSecShape(vsp.GetXSec(sid, i))})
    except Exception as e:         # noqa: BLE001
        shape_probe.append({"error": str(e)})

    return {"num_xsec_before": len(before), "num_xsec_after": n,
            "xsecs_before": before, "xsecs_after": after,
            "xloc_writable": loc, "insert_error": add_err,
            "width_probe": width_probe, "shape_probe": shape_probe}


def probe_pod(vsp):
    """短舱 POD：到底有没有截面。"""
    g = vsp.AddGeom("POD")
    vsp.SetGeomName(g, "pod")
    vsp.Update()
    groups = {}
    for pid in vsp.GetGeomParmIDs(g):
        groups.setdefault(vsp.GetParmGroupName(pid), []).append(
            vsp.GetParmName(pid))
    return {"groups": {k: sorted(set(v)) for k, v in groups.items()}}


def probe_geom_types(vsp):
    """OpenVSP 支持的几何类型清单。"""
    try:
        return list(vsp.GetGeomTypes())
    except Exception as e:         # noqa: BLE001
        return ["<取不到: %s>" % e]


def main():
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-probe2-")
    os.chdir(tmp)
    out = {"openvsp": vsp.GetVSPVersion(), "geom_types": probe_geom_types(vsp)}

    vsp.ClearVSPModel()
    out["wing_1sect"] = probe_wing(vsp, 1)
    vsp.ClearVSPModel()
    out["wing_2sect"] = probe_wing(vsp, 2)
    vsp.ClearVSPModel()
    out["fuselage"] = probe_fuselage(vsp, 2)
    vsp.ClearVSPModel()
    out["pod"] = probe_pod(vsp)

    path = os.path.join(ROOT, "tools", "probe_sections_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    # 控制台摘要
    print("OpenVSP", out["openvsp"])
    print("几何类型:", out["geom_types"])
    for key in ("wing_1sect", "wing_2sect"):
        w = out[key]
        print("\n===", key, "===")
        if "error" in w:
            print("  ", w["error"])
            continue
        print("  num_xsec =", w["num_xsec"])
        for r in w["xsecs"]:
            print("   XSec[%d] shape=%s groups=%s" % (r["i"], r["shape"],
                                                      r["groups"]))
            print("      ", {k: v for k, v in r.items()
                             if k not in ("i", "shape", "groups")})
        for p in w["write_probes"]:
            print("   write:", p)
        print("   curve_independent:", w["curve_independent"])
        print("   derived:", w["derived"])
    fu = out["fuselage"]
    print("\n=== FUSELAGE ===")
    print("  截面数 %s -> %s (insert_error=%s)"
          % (fu["num_xsec_before"], fu["num_xsec_after"], fu["insert_error"]))
    print("  站位可写性:", fu["xloc_writable"])
    print("  逐截面宽高:", fu["width_probe"])
    print("  形状:", fu["shape_probe"])
    print("\n=== POD ===")
    print("  组:", {k: v for k, v in out["pod"]["groups"].items()})
    print("\n结果已写入", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
