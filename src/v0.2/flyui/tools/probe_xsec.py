"""截面参数探测器（M3.5 工具，仅供开发期使用）。

## 为什么需要它

OpenVSP 的同一组参数之间有强联动：`Taper` / `Root_Chord` / `Tip_Chord` / `Area`
互为约束，单独写一个会被 `Update()` 时的求解器算回去。靠"写进去读一次"来判断
映射是否生效是不够的——写后立即读回是一致的，Update 之后才被覆盖。

M3.5 之前机翼面积只剩应有值的 40%，根因就是这个：用派生量 `Root_Chord` 当输入，
外加 `SplitWingXSec` 用错。M2 验收没抓到，因为它只验"写进去读回一致"。

## 方法

对每个候选参数：读原值 → 写一个增量 → `Update()` → 再读。
- 保留 = 输入参数，可以映射
- 被覆盖 = 派生量，只能读不能写
- 异常 = 该参数名在本版本不存在

## 用法

    cd D:\\FlyUI\\src\\v0.2\\flyui
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_xsec.py
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_xsec.py --geom FUSELAGE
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

CANDIDATES = {
    "WING": {
        "WingGeom": ["TotalSpan", "TotalChord", "TotalArea", "TotalAR", "MAC",
                     "CurvedArea", "TotalProjectedSpan"],
        "XSec": ["Span", "Root_Chord", "Tip_Chord", "Avg_Chord", "Taper", "Area",
                 "InLESweep", "InLEDihedral", "InTESweep", "Twist", "Sweep",
                 "Dihedral", "Sec_Sweep", "SectTess_U"],
        "XSecCurve": ["Chord", "ThickChord", "Camber", "CamberLoc", "IdealCl"],
        "Mass_Props": ["Density", "Shell_Flag"],
    },
    "FUSELAGE": {
        "Design": ["Length"],
        "XSec": ["XLocPercent", "YLocPercent", "ZLocPercent"],
        "XSecCurve": ["Ellipse_Width", "Ellipse_Height", "Circle_Diameter",
                      "RoundedRect_Width", "RoundedRect_Height", "Super_Width",
                      "Super_Height"],
        "Mass_Props": ["Density"],
    },
    "POD": {
        "Design": ["Length", "FineRatio"],
        "XSec": ["XLocPercent"],
        "Mass_Props": ["Density"],
    },
}

DELTA = 1.1          # 写入增量：原值 × 1.1（原值为 0 时改用绝对值）
KEEP_EPS = 1e-6      # 相对差小于此值视为"被算回去了"


def _boot():
    for p in (os.path.join(OPENVSP_PY, "openvsp"),
              os.path.join(OPENVSP_PY, "openvsp_config")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp
    return vsp


def _parm_ids(vsp, gid, group, name):
    out = []
    for pid in vsp.GetGeomParmIDs(gid):
        if vsp.GetParmGroupName(pid) == group and vsp.GetParmName(pid) == name:
            out.append(pid)
    return out


def probe_geom(vsp, geom_type):
    """返回该类型的探测结果。"""
    g = vsp.AddGeom(geom_type)
    vsp.SetGeomName(g, "probe")
    vsp.Update()

    sid = vsp.GetXSecSurf(g, 0) if geom_type in ("WING", "FUSELAGE") else None
    num_xsec = vsp.GetNumXSec(sid) if sid else 0

    # 段结构：各段 Span 与 TotalSpan 的关系（机翼才有）
    seg = []
    if sid:
        for i in range(num_xsec):
            xs = vsp.GetXSec(sid, i)
            row = {"index": i, "shape": vsp.GetXSecShape(xs)}
            for nm in ("Span", "Root_Chord", "Tip_Chord", "Area", "Taper"):
                try:
                    row[nm] = round(vsp.GetParmVal(vsp.GetXSecParm(xs, nm)), 5)
                except Exception:      # noqa: BLE001
                    pass
            seg.append(row)

    def derived():
        out = {}
        for pid in vsp.GetGeomParmIDs(g):
            if vsp.GetParmGroupName(pid) == "WingGeom":
                out[vsp.GetParmName(pid)] = round(vsp.GetParmVal(pid), 5)
        return out

    rows = []
    for group, names in CANDIDATES[geom_type].items():
        for nm in names:
            ids = _parm_ids(vsp, g, group, nm)
            if not ids:
                rows.append({"group": group, "name": nm, "status": "不存在"})
                continue
            pid = ids[0]
            before = vsp.GetParmVal(pid)
            target = before * DELTA if abs(before) > 1e-9 else 1.0
            try:
                vsp.SetParmVal(pid, target)
                vsp.Update()
                after = vsp.GetParmVal(pid)
            except Exception as e:     # noqa: BLE001
                rows.append({"group": group, "name": nm, "status": f"异常 {e}"})
                continue
            kept = abs(after - before) > max(KEEP_EPS, abs(before) * KEEP_EPS)
            rows.append({
                "group": group, "name": nm, "occurrences": len(ids),
                "before": round(before, 5), "written": round(target, 5),
                "after": round(after, 5),
                "status": "可写（输入参数）" if kept else "被算回（派生量）",
            })
            # 复原，避免影响后续探测
            try:
                vsp.SetParmVal(pid, before)
                vsp.Update()
            except Exception:          # noqa: BLE001
                pass

    return {
        "geom": geom_type,
        "num_xsec": num_xsec,
        "segments": seg,
        "derived_after_probe": derived(),
        "params": rows,
    }


def main(argv):
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-probe-")
    os.chdir(tmp)

    kinds = [a for a in argv[1:] if not a.startswith("--")] or ["WING"]
    if "--geom" in argv:
        kinds = [argv[argv.index("--geom") + 1]]

    results = []
    for kind in kinds:
        kind = kind.upper()
        if kind not in CANDIDATES:
            print(f"跳过未知类型 {kind}")
            continue
        vsp.ClearVSPModel()
        res = probe_geom(vsp, kind)
        results.append(res)
        print(f"\n=== {kind} ===")
        print(f"截面数 {res['num_xsec']}")
        for s in res["segments"]:
            print(f"  XSec[{s['index']}] {s}")
        print(f"  {'组':<12}{'参数':<20}{'原值':>10}{'写入':>10}{'Update后':>10}  判定")
        for r in res["params"]:
            if "before" not in r:
                print(f"  {r['group']:<12}{r['name']:<20}{'':>10}{'':>10}{'':>10}  {r['status']}")
                continue
            print(f"  {r['group']:<12}{r['name']:<20}{r['before']:>10}{r['written']:>10}"
                  f"{r['after']:>10}  {r['status']}")

    out = os.path.join(ROOT, "tools", "probe_result.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"openvsp": vsp.GetVSPVersion(), "results": results},
                  f, ensure_ascii=False, indent=2)
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
