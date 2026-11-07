"""翼段翼型参数索引 → 几何位置的权威映射（开发用）。

背景：翼面有 N 个 ThickChord 参数（都在组 "XSecCurve" 里），但**参数索引
与几何上的段不是一回事**——先前用组名 "XSecCurve_1" 写，值能读回，
几何却纹丝不动（厚度恒为 0.19984 = 弦长 2.0 × 默认 10%）。
说明组名索引写到的不是驱动几何的那一份。

这里用最硬的办法定映射：对每个 pid 索引 k 单独写一个极端厚度
（30% 极厚），导出 STL，量**翼根**（|y| 小）与**翼尖**（|y| 大）两处的
弦向厚度，看哪一端变厚。

    根变厚 → pids[k] 对应靠近翼根的段
    尖变厚 → pids[k] 对应靠近翼尖的段

跑完得到一张明确的对照表，实现时直接按表写。

用法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_wing_curve_map.py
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


def _band_thickness(pts, y_lo, y_hi):
    band = [p for p in pts if y_lo <= p[1] <= y_hi]
    if not band:
        return None
    zs = [p[2] for p in band]
    return max(zs) - min(zs)


def _measure(vsp, tag):
    stl = os.path.join(tempfile.gettempdir(), "flyui-cmap-%s.stl" % tag)
    if os.path.exists(stl):
        os.remove(stl)
    vsp.ExportFile(stl, vsp.SET_ALL, vsp.EXPORT_STL)
    pts = _stl_verts(stl)
    if not pts:
        return {"error": "STL 无顶点"}
    ys = [abs(p[1]) for p in pts]
    y_max = max(ys)
    # 分 6 段量厚度分布
    prof = []
    for i in range(6):
        lo = y_max * i / 6.0
        hi = y_max * (i + 1) / 6.0
        t = _band_thickness(pts, lo, hi)
        prof.append({"y": [round(lo, 3), round(hi, 3)],
                     "t": None if t is None else round(t, 5)})
    t_root = _band_thickness(pts, 0.0, y_max * 0.06)
    t_tip = _band_thickness(pts, y_max * 0.94, y_max)
    return {"y_max": round(y_max, 4),
            "t_root": None if t_root is None else round(t_root, 5),
            "t_tip": None if t_tip is None else round(t_tip, 5),
            "profile": prof}


def _build(vsp, n_split):
    vsp.ClearVSPModel()
    g = vsp.AddGeom("WING")
    vsp.Update()
    for i in range(1, n_split + 1):
        vsp.SplitWingXSec(g, i)
        vsp.Update()
    for s in range(1, n_split + 2):
        vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                           vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
    vsp.Update()
    for s in range(1, n_split + 2):
        vsp.SetParmVal(g, "Root_Chord", "XSec_%d" % s, 2.0)
        vsp.SetParmVal(g, "Tip_Chord", "XSec_%d" % s, 2.0)
    vsp.Update()
    return g


def _thick_pids(vsp, g):
    return [pid for pid in vsp.GetGeomParmIDs(g)
            if vsp.GetParmGroupName(pid) == "XSecCurve"
            and vsp.GetParmName(pid) == "ThickChord"]


def map_indices(vsp, n_split, thick=0.30):
    """逐个 pid 索引单独写极端厚度，测根/尖厚度变化。"""
    g = _build(vsp, n_split)
    pids = _thick_pids(vsp, g)
    base = _measure(vsp, "base%d" % n_split)
    rows = []
    for k in range(len(pids)):
        g = _build(vsp, n_split)
        pids = _thick_pids(vsp, g)
        vsp.SetParmVal(pids[k], thick)
        vsp.Update()
        m = _measure(vsp, "k%d_s%d" % (k, n_split))
        rows.append({
            "pid_index": k,
            "thickness_root": m.get("t_root"),
            "thickness_tip": m.get("t_tip"),
            "profile": m.get("profile"),
            "root_changed": (m.get("t_root") is not None
                             and base.get("t_root") is not None
                             and abs(m["t_root"] - base["t_root"]) > 1e-3),
            "tip_changed": (m.get("t_tip") is not None
                            and base.get("t_tip") is not None
                            and abs(m["t_tip"] - base["t_tip"]) > 1e-3),
        })
    return {"n_split": n_split, "n_pids": len(pids), "base": base, "rows": rows}


def group_name_write_effect(vsp, n_split):
    """再验一次：按组名 XSecCurve_N 写，几何到底动不动。"""
    g = _build(vsp, n_split)
    base = _measure(vsp, "gnbase%d" % n_split)
    writes = []
    for s in range(1, n_split + 3):
        grp = "XSecCurve_%d" % s
        try:
            vsp.SetParmVal(g, "ThickChord", grp, 0.30)
            vsp.Update()
            got = round(float(vsp.GetParmVal(g, "ThickChord", grp)), 5)
            writes.append({"group": grp, "readback": got, "ok": True})
        except Exception as e:      # noqa: BLE001
            writes.append({"group": grp, "ok": False, "error": str(e)[:80]})
    after = _measure(vsp, "gnafter%d" % n_split)
    return {"base": base, "writes": writes, "after": after,
            "geometry_changed": (after.get("t_root") != base.get("t_root")
                                  or after.get("t_tip") != base.get("t_tip"))}


def main():
    vsp = _boot()
    os.chdir(tempfile.mkdtemp(prefix="flyui-cmap-"))
    out = {"openvsp": vsp.GetVSPVersion()}
    out["map_1split"] = map_indices(vsp, 1)
    out["map_2split"] = map_indices(vsp, 2)
    out["groupname_effect_1split"] = group_name_write_effect(vsp, 1)
    path = os.path.join(ROOT, "tools", "probe_wing_curve_map_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
