"""多翼段写探：确认 OpenVSP 里第 2 段及以后的参数怎么写。

## 为什么单独写一个脚本

probe_sections.py 只回答了"机身逐站位能不能独立设"，
但机翼侧的关键问题没答上来：

- `SplitWingXSec` 拆段后，段 2 的参数组名到底是什么（XSec_2？还是别的）；
- 段 2 的 Root_Chord / Tip_Chord / Sweep / Twist 写进去能不能存活
  （不被求解器算回）；
- 每段翼型（Camber / ThickChord）是各存一份还是全机共用一份。

这三点直接决定参数表怎么设计、算例 JSON 怎么存。
现有代码只覆盖段 1（`SetParmVal(g,"Root_Chord","XSec_1",v)`），
段 2 以后完全没验证过。

## 用法

    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_wingsect.py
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


def geom_groups(vsp, gid):
    """geom 级参数组 -> 该组里的参数名（去重，保持顺序）。"""
    out = {}
    for pid in vsp.GetGeomParmIDs(gid):
        g = vsp.GetParmGroupName(pid)
        n = vsp.GetParmName(pid)
        out.setdefault(g, [])
        if n not in out[g]:
            out[g].append(n)
    return out


def probe(vsp, n_sect):
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "wing")
    vsp.Update()
    for i in range(1, n_sect):
        vsp.SplitWingXSec(g, i)
        vsp.Update()
    # 每段切驱动组（段 2 起必须单独切，否则写进去被算回）
    for s in range(1, n_sect + 1):
        vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                           vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
    vsp.Update()

    groups = geom_groups(vsp, g)
    xsec_groups = sorted([k for k in groups if k.startswith("XSec")],
                         key=lambda s: (len(s), s))

    # 逐段写：段 s 的参数组是 XSec_s 吗？
    writes = []
    for s in range(1, n_sect + 1):
        gname = "XSec_%d" % s
        for nm, val in (("Root_Chord", 3.0 + s), ("Tip_Chord", 1.4),
                        ("Sweep", 8.0 * s), ("Twist", -1.5 * s),
                        ("Dihedral", 1.0 * s), ("Span", 4.0 * s)):
            try:
                vsp.SetParmVal(g, nm, gname, float(val))
                vsp.Update()
                got = float(vsp.GetParmVal(g, nm, gname))
                writes.append({"section": s, "group": gname, "name": nm,
                               "written": val, "after": round(got, 5),
                               "kept": abs(got - val) < 1e-6 * max(1.0, abs(val))})
            except Exception as e:   # noqa: BLE001
                writes.append({"section": s, "group": gname, "name": nm,
                               "error": str(e)})

    derived = {}
    for pid in vsp.GetGeomParmIDs(g):
        if vsp.GetParmGroupName(pid) == "WingGeom":
            derived[vsp.GetParmName(pid)] = round(float(vsp.GetParmVal(pid)), 5)

    # 每段翼型是否独立：XSecCurve 组里同名参数有几份
    curve_occ = {}
    for pid in vsp.GetGeomParmIDs(g):
        if vsp.GetParmGroupName(pid) == "XSecCurve":
            n = vsp.GetParmName(pid)
            curve_occ[n] = curve_occ.get(n, 0) + 1
    # 逐份写入验证：第 2 份 ThickChord 改了，第 1 份动不动
    curve_probe = []
    try:
        pids = [pid for pid in vsp.GetGeomParmIDs(g)
                if vsp.GetParmGroupName(pid) == "XSecCurve"
                and vsp.GetParmName(pid) == "ThickChord"]
        before = [round(float(vsp.GetParmVal(p)), 5) for p in pids]
        if len(pids) >= 2:
            vsp.SetParmVal(pids[1], 0.2)
            vsp.Update()
        after = [round(float(vsp.GetParmVal(p)), 5) for p in pids]
        curve_probe = {"count": len(pids), "before": before, "after": after}
    except Exception as e:       # noqa: BLE001
        curve_probe = {"error": str(e)}

    # 段与 XSec 序号的对应：拆段后 XSec 列表
    sid = vsp.GetXSecSurf(g, 0)
    n_x = vsp.GetNumXSec(sid)
    xsecs = []
    for i in range(n_x):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i}
        for nm in ("Span", "Root_Chord", "Tip_Chord", "Sweep", "Twist", "Dihedral"):
            try:
                row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 5)
            except Exception:      # noqa: BLE001
                pass
        xsecs.append(row)

    return {"n_sect": n_sect, "num_xsec": n_x,
            "xsec_group_names": xsec_groups,
            "geom_groups_sample": {k: groups[k][:12] for k in xsec_groups},
            "writes": writes, "derived": derived,
            "curve_probe": curve_probe, "xsecs": xsecs}


def main():
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-probe3-")
    os.chdir(tmp)
    out = {"openvsp": vsp.GetVSPVersion()}
    for n in (1, 2, 3):
        vsp.ClearVSPModel()
        out["sect%d" % n] = probe(vsp, n)

    for n in (1, 2, 3):
        r = out["sect%d" % n]
        print("\n=== %d 段机翼 ===" % n)
        print("  num_xsec =", r["num_xsec"])
        print("  段参数组名:", r["xsec_group_names"])
        bad = [w for w in r["writes"] if not w.get("kept")]
        ok = [w for w in r["writes"] if w.get("kept")]
        print("  可写 %d / %d" % (len(ok), len(r["writes"])))
        for w in bad:
            print("   ✗", w)
        print("  derived:", {k: r["derived"].get(k) for k in
                              ("TotalSpan", "TotalArea", "TotalAR", "MAC",
                               "TotalChord", "TotalProjectedSpan")})
        print("  curve:", r["curve_probe"])
        for x in r["xsecs"]:
            print("   ", x)

    path = os.path.join(ROOT, "tools", "probe_wingsect_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\n结果已写入", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
