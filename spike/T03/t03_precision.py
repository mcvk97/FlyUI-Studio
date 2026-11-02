# -*- coding: utf-8 -*-
"""
R12-TV-03（性能/稳定性/精度）+ R12-TV-13（口径裁决）

对 4 个构型各跑 N 次干净 CompGeom：
    AC-GOLD（基准）
    EXT-AR     超大展弦比（AR≈50）
    EXT-NAC    多短舱（1 机身 + 1 机翼 + 4 短舱）
    EXT-SHARP  尖锐头部（细长机身 + 尖头锥）

同时取三种面积口径做差异分析：
    A = CompGeom Total_Wet_Area      （湿表面积）
    B = CompGeom Total_Theo_Area     （理论面积）
    C = STL 网格反算                 （三角形面积和）

用法：python t03_precision.py <outdir> [--n 50]
"""

import os
import sys
import json
import time
import math
import statistics
import argparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "T01"))
import vspcore as core


# ---------------------------------------------------------------- 构型

def build_ac_gold(vsp):
    return core.build_ac_gold(vsp)


def build_ext_ar(vsp):
    """超大展弦比：翼展 30 m，平均弦 0.6 m -> AR = 30/0.6 = 50"""
    vsp.ClearVSPModel()
    f = core.add_geom(vsp, "FUSELAGE", "fuselage")
    core.set_parm(vsp, f, "Design", "Length", 9.0)
    w = core.add_geom(vsp, "WING", "wing")
    core.set_parm(vsp, w, "WingGeom", "TotalSpan", 30.0)
    core.set_parm(vsp, w, "WingGeom", "TotalChord", 0.6)
    core.set_parm(vsp, w, "XSec", "SectTess_U", 8)
    core.set_parm(vsp, w, "XForm", "Abs_Or_Relitive_flag", 0.0)
    core.set_parm(vsp, w, "XForm", "X_Location", 4.0)
    core.set_parm(vsp, w, "XForm", "Z_Location", 0.3)
    vsp.Update()
    return len(vsp.FindGeoms())


def build_ext_nac(vsp):
    """多短舱：1 机身 + 1 机翼 + 4 短舱"""
    vsp.ClearVSPModel()
    f = core.add_geom(vsp, "FUSELAGE", "fuselage")
    core.set_parm(vsp, f, "Design", "Length", 9.0)
    w = core.add_geom(vsp, "WING", "wing")
    core.set_parm(vsp, w, "WingGeom", "TotalSpan", 12.0)
    core.set_parm(vsp, w, "WingGeom", "TotalChord", 1.4)
    core.set_parm(vsp, w, "XForm", "Abs_Or_Relitive_flag", 0.0)
    core.set_parm(vsp, w, "XForm", "X_Location", 4.0)
    for i, y in enumerate((-3.6, -1.8, 1.8, 3.6)):
        p = core.add_geom(vsp, "POD", "nacelle_%d" % (i + 1))
        core.set_parm(vsp, p, "Design", "Length", 1.2)
        core.set_parm(vsp, p, "Design", "FineRatio", 3.0)
        core.set_parm(vsp, p, "XForm", "Abs_Or_Relitive_flag", 0.0)
        core.set_parm(vsp, p, "XForm", "X_Location", 4.3)
        core.set_parm(vsp, p, "XForm", "Y_Location", y)
        core.set_parm(vsp, p, "XForm", "Z_Location", -0.25)
    vsp.Update()
    return len(vsp.FindGeoms())


def build_ext_sharp(vsp):
    """尖锐头部：细长机身（长 14 m / 直径约 0.9 m）+ 尖头"""
    vsp.ClearVSPModel()
    f = core.add_geom(vsp, "FUSELAGE", "fuselage")
    core.set_parm(vsp, f, "Design", "Length", 14.0)
    # 头尾锥拉长（用 XSec 的站位比例参数，若存在）
    try:
        core.set_parm(vsp, f, "XSec", "CapUMinOption", 0)
    except Exception:
        pass
    w = core.add_geom(vsp, "WING", "wing")
    core.set_parm(vsp, w, "WingGeom", "TotalSpan", 8.0)
    core.set_parm(vsp, w, "WingGeom", "TotalChord", 0.9)
    core.set_parm(vsp, w, "XForm", "Abs_Or_Relitive_flag", 0.0)
    core.set_parm(vsp, w, "XForm", "X_Location", 6.0)
    vsp.Update()
    return len(vsp.FindGeoms())


CONFIGS = [
    ("AC-GOLD", build_ac_gold),
    ("EXT-AR", build_ext_ar),
    ("EXT-NAC", build_ext_nac),
    ("EXT-SHARP", build_ext_sharp),
]


# ---------------------------------------------------------------- 网格反算

def stl_area_volume(path):
    """
    STL 网格反算：表面积 = Σ 三角形面积；体积 = Σ 有向四面体体积（散度定理）。
    兼容 ASCII / 二进制。
    """
    tris = []
    with open(path, "rb") as f:
        head = f.read(5)
    if head.lower() == b"solid":
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            cur = []
            for ln in f:
                s = ln.strip()
                if s.startswith("vertex"):
                    p = s.split()
                    cur.append((float(p[1]), float(p[2]), float(p[3])))
                    if len(cur) == 3:
                        tris.append(tuple(cur))
                        cur = []
    else:
        import struct
        with open(path, "rb") as f:
            f.seek(80)
            n = struct.unpack("<I", f.read(4))[0]
            for _ in range(n):
                rec = f.read(50)
                if len(rec) < 50:
                    break
                v = struct.unpack("<3f3f3f3f", rec[:48])
                tris.append(((v[3], v[4], v[5]), (v[6], v[7], v[8]), (v[9], v[10], v[11])))
    area = 0.0
    vol = 0.0
    for a, b, c in tris:
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        cx, cy, cz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        area += 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)
        vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) +
                a[1] * (b[2] * c[0] - b[0] * c[2]) +
                a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return area, abs(vol), len(tris)


def pct(vals, q):
    s = sorted(vals)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def run_config(vsp, name, builder, n, outdir):
    n_geoms = builder(vsp)
    # 预热一次
    r0 = core.clean_compgeom(vsp)
    areas, vols, times, theos, theo_vs = [], [], [], [], []
    fails = 0
    for i in range(n):
        try:
            r = core.clean_compgeom(vsp)
            areas.append(r["wet_area"])
            vols.append(r["wet_vol"])
            times.append(r["t_compgeom"])
            if "theo_area" in r:
                theos.append(r["theo_area"])
            if "theo_vol" in r:
                theo_vs.append(r["theo_vol"])
        except Exception as e:
            fails += 1
            print("   [%s] 第 %d 次失败: %s" % (name, i, e), flush=True)

    # STL 反算（干净状态下导一次）
    core.purge_mesh(vsp)
    stl = os.path.join(outdir, "cfg_%s.stl" % name.replace("-", "_"))
    mid = vsp.ExportFile(stl, vsp.SET_ALL, vsp.EXPORT_STL)
    tri_area, tri_vol, tri_n = stl_area_volume(stl)
    size = os.path.getsize(stl)
    if mid:
        vsp.DeleteGeom(mid)
    core.purge_mesh(vsp)

    uniq = len(set(round(a, 9) for a in areas))
    return {
        "config": name,
        "n_geoms": n_geoms,
        "n_runs": n,
        "fails": fails,
        "t_compgeom": {"p50": pct(times, .5), "p95": pct(times, .95), "max": max(times), "min": min(times)},
        "wet_area": {"p50": pct(areas, .5), "min": min(areas), "max": max(areas),
                     "unique": uniq,
                     "rel_spread": (max(areas) - min(areas)) / max(abs(areas[0]), 1e-12)},
        "wet_vol": {"p50": pct(vols, .5), "min": min(vols), "max": max(vols),
                    "rel_spread": (max(vols) - min(vols)) / max(abs(vols[0]), 1e-12)},
        "theo_area_p50": pct(theos, .5) if theos else None,
        "theo_vol_p50": pct(theo_vs, .5) if theo_vs else None,
        "stl": {"tris": tri_n, "bytes": size, "area": tri_area, "vol": tri_vol},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir")
    ap.add_argument("--n", type=int, default=50)
    args = ap.parse_args()
    outdir = os.path.abspath(args.outdir)
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)

    vsp = core.bootstrap()
    results = []
    for name, builder in CONFIGS:
        print("[%s] 跑 %d 次 ..." % (name, args.n), flush=True)
        r = run_config(vsp, name, builder, args.n, outdir)
        results.append(r)
        print("   CompGeom P50 %.4f s / P95 %.4f s  面积 %.4f（唯一值 %d）  失败 %d"
              % (r["t_compgeom"]["p50"], r["t_compgeom"]["p95"], r["wet_area"]["p50"],
                 r["wet_area"]["unique"], r["fails"]), flush=True)

    with open("t03_result.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print("\n=== 三口径对比 ===")
    print("%-10s %14s %14s %14s %10s %10s" % ("构型", "CompGeom湿面", "Theo面积", "STL反算", "A/B", "C/A"))
    for r in results:
        a = r["wet_area"]["p50"]
        b = r["theo_area_p50"] or 0
        c = r["stl"]["area"]
        print("%-10s %14.4f %14.4f %14.4f %10.4f %10.4f"
              % (r["config"], a, b, c, a / b if b else 0, c / a if a else 0))
    print("\n=== 体积对比 ===")
    print("%-10s %14s %14s %14s" % ("构型", "CompGeom体积", "Theo体积", "STL反算"))
    for r in results:
        print("%-10s %14.4f %14.4f %14.4f"
              % (r["config"], r["wet_vol"]["p50"], r["theo_vol_p50"] or 0, r["stl"]["vol"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
