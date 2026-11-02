# -*- coding: utf-8 -*-
"""
R12-TV-04（vsp3 保存回读一致性）
R12-TV-11（质量属性：MassProp vs 体积×密度自研）
R12-TV-12（自定义翼型导入鲁棒性）

用法：python t04_11_12.py <outdir> [all|t04|t11|t12]
"""

import os
import sys
import json
import math
import argparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "T01"))
import vspcore as core


# ================================================================ T04

def snapshot_parms(vsp):
    """抓取全部几何的全部参数（key=geom|group|name|occ）。"""
    snap = {}
    for gid in vsp.FindGeoms():
        gname = vsp.GetGeomName(gid)
        seen = {}
        for pid in vsp.GetGeomParmIDs(gid):
            try:
                g = vsp.GetParmGroupName(pid)
                n = vsp.GetParmName(pid)
                v = vsp.GetParmVal(pid)
            except Exception:
                continue
            base = "%s|%s" % (g, n)
            occ = seen.get(base, 0)
            seen[base] = occ + 1
            snap["%s|%s|%d" % (gname, base, occ)] = v
    return snap


def run_t04(vsp, outdir):
    vsp.ClearVSPModel()
    core.build_ac_gold(vsp)
    vsp.Update()

    before = core.clean_compgeom(vsp)
    snap_before = snapshot_parms(vsp)

    path = os.path.join(outdir, "t04_model.vsp3")
    vsp.WriteVSPFile(path, vsp.SET_ALL)
    size = os.path.getsize(path)

    # 关闭再开（同进程内清空重载，最接近"换一个进程打开"）
    vsp.ClearVSPModel()
    vsp.ReadVSPFile(path)
    vsp.Update()

    after = core.clean_compgeom(vsp)
    snap_after = snapshot_parms(vsp)

    keys = set(snap_before) | set(snap_after)
    missing = sorted(set(snap_before) - set(snap_after))
    extra = sorted(set(snap_after) - set(snap_before))
    mismatch = []
    for k in sorted(set(snap_before) & set(snap_after)):
        a, b = snap_before[k], snap_after[k]
        if abs(a - b) > max(1e-9, abs(a) * 1e-9):
            mismatch.append({"key": k, "before": a, "after": b, "abs": abs(a - b)})

    da = abs(after["wet_area"] - before["wet_area"]) / max(abs(before["wet_area"]), 1e-12)
    dv = abs(after["wet_vol"] - before["wet_vol"]) / max(abs(before["wet_vol"]), 1e-12)

    return {
        "case": "T04",
        "vsp3_bytes": size,
        "n_parms_before": len(snap_before),
        "n_parms_after": len(snap_after),
        "n_missing": len(missing),
        "n_extra": len(extra),
        "n_mismatch": len(mismatch),
        "missing": missing[:20],
        "extra": extra[:20],
        "mismatch": mismatch[:20],
        "area_before": before["wet_area"],
        "area_after": after["wet_area"],
        "vol_before": before["wet_vol"],
        "vol_after": after["wet_vol"],
        "rel_diff_area": da,
        "rel_diff_vol": dv,
        "geoms_before": before["n_geoms"],
        "geoms_after": after["n_geoms"],
        "pass": (len(missing) == 0 and len(extra) == 0 and len(mismatch) == 0
                 and da <= 1e-3 and dv <= 1e-3),
    }


# ================================================================ T11

def run_t11(vsp, outdir):
    vsp.ClearVSPModel()
    core.build_ac_gold(vsp)
    vsp.Update()

    # 统一密度（AC-GOLD：机身/主翼/尾翼 1600，短舱 2700 kg/m³）
    densities = {"fuselage": 1600.0, "wing": 1600.0, "htail": 1600.0,
                 "vtail": 1600.0, "nacelle": 2700.0}
    for gid in vsp.FindGeoms():
        name = vsp.GetGeomName(gid)
        d = densities.get(name, 1600.0)
        core.set_parm(vsp, gid, "Mass_Props", "Density", d)
    vsp.Update()

    core.purge_mesh(vsp)
    rid = vsp.ExecAnalysis("MassProp")
    names = list(vsp.GetAllDataNames(rid))
    res = {}
    for n in names:
        d = vsp.GetDoubleResults(rid, n)
        s = vsp.GetStringResults(rid, n)
        if d:
            res[n] = list(d)
        elif s:
            res[n] = list(s)

    # 自研：CompGeom 湿体积 × 密度
    vsp.Update()
    cg = core.clean_compgeom(vsp)
    rid2 = vsp.ExecAnalysis("CompGeom")
    per_vol = vsp.GetDoubleResults(rid2, "Wet_Vol")
    comp_names = vsp.GetStringResults(rid2, "Comp_Name")
    self_mass = 0.0
    per_comp = []
    for i, nm in enumerate(comp_names):
        v = per_vol[i] if i < len(per_vol) else 0.0
        d = densities.get(nm, 1600.0)
        m = v * d
        self_mass += m
        per_comp.append({"name": nm, "vol": v, "density": d, "mass": m})

    mass_prop = res.get("Total_Mass", [None])[0]
    rel = abs(self_mass - mass_prop) / max(abs(mass_prop), 1e-12) if mass_prop else None

    return {
        "case": "T11",
        "massprop_keys": sorted(res.keys()),
        "massprop_total_mass": mass_prop,
        "massprop_total_cg": res.get("Total_CG"),
        "massprop_inertia": {k: res.get(k) for k in ("Total_Ixx", "Total_Iyy", "Total_Izz")},
        "massprop_total_vol": res.get("Total_Volume", [None])[0],
        "compgeom_total_wet_vol": cg["wet_vol"],
        "self_mass": self_mass,
        "rel_diff_mass": rel,
        "per_comp": per_comp,
        "pass": (rel is not None and rel <= 0.05),
    }


# ================================================================ T12

NACA = {
    "2412": (0.02, 0.4, 0.12),
    "0012": (0.0, 0.0, 0.12),
    "4415": (0.04, 0.4, 0.15),
    "23012": None,   # 五位数，用近似
}


def naca4_points(m, p, t, n=80):
    """生成 NACA 四位翼型上下表面点（Selig 顺序：TE->LE->TE）。"""
    xs = []
    for i in range(n // 2 + 1):
        beta = math.pi * i / (n // 2)
        xs.append(0.5 * (1 - math.cos(beta)))
    up, lo = [], []
    for x in reversed(xs):       # 从后缘到前缘
        yt = 5 * t * (0.2969 * math.sqrt(x) - 0.1260 * x - 0.3516 * x ** 2
                      + 0.2843 * x ** 3 - 0.1015 * x ** 4)
        if m == 0 or p == 0:
            yc, dyc = 0.0, 0.0
        elif x < p:
            yc = m / p ** 2 * (2 * p * x - x ** 2)
            dyc = 2 * m / p ** 2 * (p - x)
        else:
            yc = m / (1 - p) ** 2 * ((1 - 2 * p) + 2 * p * x - x ** 2)
            dyc = 2 * m / (1 - p) ** 2 * (p - x)
        th = math.atan(dyc)
        xu, yu = x - yt * math.sin(th), yc + yt * math.cos(th)
        xl, yl = x + yt * math.sin(th), yc - yt * math.cos(th)
        up.append((xu, yu))
        lo.append((xl, yl))
    return up, lo


def write_dat(path, name, up, lo, nl="\n"):
    with open(path, "w", encoding="ascii", newline=nl) as f:
        f.write("%s\n" % name)
        for x, y in up:
            f.write("%.6f %.6f\n" % (x, y))
        for x, y in reversed(lo):
            f.write("%.6f %.6f\n" % (x, y))


def make_airfoil_set(d):
    os.makedirs(d, exist_ok=True)
    up, lo = naca4_points(0.02, 0.4, 0.12, 80)
    cases = []

    p = os.path.join(d, "c01_normal_2412.dat")
    write_dat(p, "NACA2412 normal", up, lo)
    cases.append(("C-01 标准 NACA 2412（80 点，首尾闭合）", p, True))

    p = os.path.join(d, "c02_unclosed.dat")
    write_dat(p, "open", up[:-1], lo[:-1])
    cases.append(("C-02 未闭合（去掉首尾各一点）", p, None))   # 看引擎是否自动闭合

    p = os.path.join(d, "c03_reversed.dat")
    write_dat(p, "reversed", list(reversed(up)), list(reversed(lo)))
    cases.append(("C-03 点序颠倒", p, None))

    p = os.path.join(d, "c04_duplicate.dat")
    up_dup = up[:20] + [up[19]] * 3 + up[20:]
    write_dat(p, "dup", up_dup, lo)
    cases.append(("C-04 含重复点", p, None))

    up5, lo5 = naca4_points(0.02, 0.4, 0.12, 500)
    p = os.path.join(d, "c05_large.dat")
    write_dat(p, "large500", up5, lo5)
    cases.append(("C-05 超 400 点（约 502 点）", p, True))

    p = os.path.join(d, "c06_toofew.dat")
    write_dat(p, "few", up[-3:], lo[-3:])
    cases.append(("C-06 点数过少（6 点）", p, False))

    p = os.path.join(d, "c07_badchars.dat")
    with open(p, "w", encoding="ascii") as f:
        f.write("bad\n")
        for x, y in up:
            f.write("%.6f %.6f\n" % (x, y))
        f.write("this_is_not_a_number yes\n")
    cases.append(("C-07 含非法字符行", p, False))

    p = os.path.join(d, "c08_two.dat")
    with open(p, "w", encoding="ascii") as f:
        f.write("two\n0.0 0.0\n1.0 0.0\n")
    cases.append(("C-08 只有 2 点", p, False))

    up_z, lo_z = naca4_points(0.0, 0.0, 0.0, 80)
    p = os.path.join(d, "c09_zero_thick.dat")
    write_dat(p, "zerothick", up_z, lo_z)
    cases.append(("C-09 零厚度（退化翼型）", p, None))

    up_t, lo_t = naca4_points(0.0, 0.0, 0.30, 80)
    p = os.path.join(d, "c10_thick.dat")
    write_dat(p, "thick30", up_t, lo_t)
    cases.append(("C-10 超大厚度 t=30%", p, None))

    return cases


def run_t12(vsp, outdir):
    adir = os.path.join(outdir, "airfoils")
    cases = make_airfoil_set(adir)

    vsp.ClearVSPModel()
    w = core.add_geom(vsp, "WING", "wing")
    vsp.Update()
    xs = vsp.GetXSecSurf(w, 0)
    n_sec = vsp.GetNumXSec(xs)
    # 关键：默认机翼截面是 NACA 四位（XS_FOUR_SERIES），
    # 必须先改成文件翼型类型，ReadFileAirfoil 才生效（否则只打 C++ error 不抛异常）
    for i in range(n_sec):
        vsp.ChangeXSecShape(xs, i, vsp.XS_FILE_AIRFOIL)
    vsp.Update()
    base_area = core.clean_compgeom(vsp)["wet_area"]

    results = []
    for title, path, expect_ok in cases:
        rec = {"title": title, "file": os.path.basename(path), "expect_ok": expect_ok}
        try:
            for i in range(n_sec):
                xsec = vsp.GetXSec(xs, i)
                vsp.ReadFileAirfoil(xsec, path)
            vsp.Update()
            rec["raised"] = False
            # 判定"是否真的换上了翼型"：读回截面上的翼型点数最可靠。
            # 面积不可靠——导入失败后截面变空，面积反而大幅变化。
            x0 = vsp.GetXSec(vsp.GetXSecSurf(w, 0), 0)
            up = vsp.GetAirfoilUpperPnts(x0)
            lo = vsp.GetAirfoilLowerPnts(x0)
            rec["npts_up"] = len(up)
            rec["npts_lo"] = len(lo)
            a = core.clean_compgeom(vsp)["wet_area"]
            rec["wet_area"] = a
            rec["ok"] = (len(up) + len(lo)) >= 10
            if not rec["ok"]:
                rec["exc"] = "未生成有效翼型（上表面 %d 点 / 下表面 %d 点）" % (len(up), len(lo))
        except Exception as e:
            rec["raised"] = True
            rec["exc"] = "%s: %s" % (type(e).__name__, e)
            rec["ok"] = False
        results.append(rec)
        print("  %-38s ok=%-5s pts=%s %s" % (title, rec["ok"],
              "%d/%d" % (rec.get("npts_up", -1), rec.get("npts_lo", -1)), rec.get("exc", "")), flush=True)

    n_ok = sum(1 for r in results if r["ok"])
    n_silent = sum(1 for r in results if r["ok"] and r["expect_ok"] is False)
    return {
        "case": "T12",
        "n_cases": len(results),
        "n_accepted": n_ok,
        "n_should_reject_but_accepted": n_silent,
        "results": results,
        "pass": n_silent == 0 and all(r["ok"] for r in results if r["expect_ok"] is True),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir")
    ap.add_argument("which", nargs="?", default="all")
    args = ap.parse_args()
    outdir = os.path.abspath(args.outdir)
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)

    vsp = core.bootstrap()
    out = {}
    if args.which in ("all", "t04"):
        out["t04"] = run_t04(vsp, outdir)
        print("[T04] 参数 %d→%d，缺失 %d，多出 %d，不一致 %d，ΔArea %.2e → %s"
              % (out["t04"]["n_parms_before"], out["t04"]["n_parms_after"],
                 out["t04"]["n_missing"], out["t04"]["n_extra"], out["t04"]["n_mismatch"],
                 out["t04"]["rel_diff_area"], "PASS" if out["t04"]["pass"] else "FAIL"))
    if args.which in ("all", "t11"):
        out["t11"] = run_t11(vsp, outdir)
        print("[T11] MassProp 质量 %r vs 自研 %.3f，相对差 %s → %s"
              % (out["t11"]["massprop_total_mass"], out["t11"]["self_mass"],
                 out["t11"]["rel_diff_mass"], "PASS" if out["t11"]["pass"] else "FAIL"))
    if args.which in ("all", "t12"):
        out["t12"] = run_t12(vsp, outdir)
        print("[T12] %d 个用例，接受 %d，应拒却接受 %d → %s"
              % (out["t12"]["n_cases"], out["t12"]["n_accepted"],
                 out["t12"]["n_should_reject_but_accepted"],
                 "PASS" if out["t12"]["pass"] else "FAIL"))

    with open("t04_11_12_result.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\n结果已写入 t04_11_12_result.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
