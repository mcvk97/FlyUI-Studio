# -*- coding: utf-8 -*-
"""
R12-TV-01 子进程工作单元（规则 8：所有内核调用都在独立进程内）

用法：
    python t01_worker.py single   <outdir>
    python t01_worker.py stress   <outdir> [--n 100]
    python t01_worker.py cold     <outdir> [--n 10]

约定：stdout 中除最后一行 `##RESULT##{json}` 外，其余内容视为内核噪声，
      由主控进程原样归档（OpenVSP 的 C++ 层会往 stdout/stderr 打 Error Code）。
"""

import io
import os
import sys
import json
import time
import contextlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vspcore as core

RESULT_TAG = "##RESULT##"


def emit(payload):
    sys.stdout.write("\n" + RESULT_TAG + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def percentile(values, q):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def stats(values):
    if not values:
        return {}
    return {
        "n": len(values),
        "min": min(values),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
        "max": max(values),
        "mean": sum(values) / len(values),
    }


# ------------------------------------------------------------------ single

def run_single(outdir):
    t_start = time.perf_counter()
    mem0 = core.mem_mb()

    t0 = time.perf_counter()
    vsp = core.bootstrap()
    t_import = time.perf_counter() - t0

    built = core.build_ac_gold(vsp)
    t_rebuild, rebuild_ok = core.measure_rebuild(vsp)   # 真实重建（不是空 Update）
    res = core.clean_compgeom(vsp)
    res["t_rebuild"] = t_rebuild
    res["rebuild_effective"] = rebuild_ok
    res["n_parm_writes"] = len(built["log"])
    res["n_xsec_wing"] = built["n_xsec_wing"]

    # ---- 几何包络（用 STL 反算，不用 GetGeomBBoxMin：实测会终止进程）----
    exports = {}
    stl_path = os.path.join(outdir, "ac_gold.stl")
    t0 = time.perf_counter()
    mid = vsp.ExportFile(stl_path, vsp.SET_ALL, vsp.EXPORT_STL)
    exports["STL"] = {"sec": time.perf_counter() - t0,
                      "bytes": os.path.getsize(stl_path) if os.path.exists(stl_path) else -1,
                      "mesh_id": mid}
    st = core.stl_stats(stl_path)
    if st:
        exports["STL"]["tris"] = st[0]
        exports["STL"]["bbox_min"] = [round(v, 4) for v in st[1]]
        exports["STL"]["bbox_max"] = [round(v, 4) for v in st[2]]
    if mid:
        vsp.DeleteGeom(mid)
    exports["geoms_after_stl"] = len(vsp.FindGeoms())

    step_path = os.path.join(outdir, "ac_gold.stp")
    t0 = time.perf_counter()
    vsp.ExportFile(step_path, vsp.SET_ALL, vsp.EXPORT_STEP)
    exports["STEP"] = {"sec": time.perf_counter() - t0,
                       "bytes": os.path.getsize(step_path) if os.path.exists(step_path) else -1}

    v3 = os.path.join(outdir, "ac_gold.vsp3")
    t0 = time.perf_counter()
    vsp.WriteVSPFile(v3, vsp.SET_ALL)
    exports["VSP3"] = {"sec": time.perf_counter() - t0,
                       "bytes": os.path.getsize(v3) if os.path.exists(v3) else -1,
                       "geoms": len(vsp.FindGeoms())}

    # ---- 回读一致性（R12-TV-04 的预热，不作结论）----
    reload_info = {}
    try:
        vsp.ClearVSPModel()
        t0 = time.perf_counter()
        vsp.ReadVSPFile(v3)
        reload_info["load_sec"] = time.perf_counter() - t0
        reload_info["geoms"] = [n for n, _ in core.geom_types(vsp)]
        r2 = core.clean_compgeom(vsp)
        reload_info["wet_area"] = r2["wet_area"]
        reload_info["wet_vol"] = r2["wet_vol"]
        da = abs(r2["wet_area"] - res["wet_area"]) / max(abs(res["wet_area"]), 1e-12)
        dv = abs(r2["wet_vol"] - res["wet_vol"]) / max(abs(res["wet_vol"]), 1e-12)
        reload_info["rel_diff_area"] = da
        reload_info["rel_diff_vol"] = dv
        reload_info["geoms_match"] = len(reload_info["geoms"]) == 5
    except Exception as e:
        reload_info["error"] = "%s: %s" % (type(e).__name__, e)

    mem_used, mem_peak = core.mem_mb()
    return {
        "mode": "single",
        "ok": True,
        "version": vsp.GetVSPVersion(),
        "python": sys.version.split()[0],
        "vsp_py_dir": core.VSP_PY_DIR,
        "t_import": t_import,
        "compgeom": res,
        "exports": exports,
        "reload": reload_info,
        "mem_mb_start": mem0[0],
        "mem_mb_end": mem_used,
        "mem_mb_peak": mem_peak,
        "t_total": time.perf_counter() - t_start,
    }


# ------------------------------------------------------------------ stress

def run_stress(outdir, n=100):
    """
    分两段测，避免把"改参"与"重复分析"混在一起：
      A 段（前半）：改参 -> Update，测真实重建成本
      B 段（后半）：参数固定 -> 重复 CompGeom，测分析成本 + 结果一致性
    每轮都记录 purge 掉多少 MeshGeom、清理后几何数（验证 CompGeom 是否污染模型）。
    """
    vsp = core.bootstrap()
    core.build_ac_gold(vsp)
    base = core.clean_compgeom(vsp)          # 基线（干净状态）
    n_a = max(1, n // 2)
    n_b = n - n_a

    gid_wing = _wing_id(vsp)
    span_id = core.parm_ids(vsp, gid_wing, "WingGeom", "TotalSpan")[0]
    span0 = vsp.GetParmVal(span_id)

    # ---- A 段：重建成本 ----
    recs_a = []
    for i in range(n_a):
        val = span0 + (0.001 if i % 2 == 0 else 0.0)
        vsp.SetParmVal(span_id, val)
        got = vsp.GetParmVal(span_id)
        if abs(got - val) > 1e-12:
            raise core.Fault("A 段第 %d 次写后读回不一致：%s != %s" % (i, got, val))
        core.purge_mesh(vsp)
        t0 = time.perf_counter()
        vsp.Update()
        recs_a.append(time.perf_counter() - t0)
    vsp.SetParmVal(span_id, span0)
    vsp.Update()

    # ---- B 段：重复分析一致性与污染 ----
    recs_b, areas, purged_counts, geoms_after = [], [], [], []
    for i in range(n_b):
        purged = core.purge_mesh(vsp)
        purged_counts.append(purged)
        t0 = time.perf_counter()
        rid = vsp.ExecAnalysis("CompGeom")
        dt = time.perf_counter() - t0
        vals = vsp.GetDoubleResults(rid, "Total_Wet_Area")
        if not vals:
            raise core.Fault("B 段第 %d 次 Wet_Area 为空" % i)
        areas.append(vals[0])
        geoms_after.append(len(vsp.FindGeoms()))
        recs_b.append(dt)
        used, peak = core.mem_mb()
        if i == 0:
            rss_start = used
        rss_last, rss_peak = used, peak

    uniq = sorted(set(round(a, 12) for a in areas))
    spread = (max(areas) - min(areas)) / max(abs(areas[0]), 1e-12)
    return {
        "mode": "stress",
        "ok": True,
        "n_a": n_a,
        "n_b": n_b,
        "baseline": {"wet_area": base["wet_area"], "wet_vol": base["wet_vol"]},
        "rebuild": stats(recs_a),
        "compgeom": stats(recs_b),
        "rss": {"start": rss_start, "end": rss_last, "peak": rss_peak,
                "growth_pct": (rss_last - rss_start) / max(rss_start, 1e-9) * 100.0},
        "area_unique_values": len(uniq),
        "area_min": min(areas),
        "area_max": max(areas),
        "area_rel_spread": spread,
        "mesh_purged_per_round": purged_counts[:5] + purged_counts[-3:],
        "mesh_purged_total": sum(purged_counts),
        "geoms_after_analysis": sorted(set(geoms_after)),
        "geoms_after_final_purge": (core.purge_mesh(vsp), len(vsp.FindGeoms()))[1],
        "t_loop_total": sum(recs_a) + sum(recs_b),
    }


def _wing_id(vsp):
    for gid in vsp.FindGeoms():
        if vsp.GetGeomName(gid) == "wing":
            return gid
    raise core.Fault("找不到 wing 几何")


# ------------------------------------------------------------------ cold

def run_cold(outdir, n=10):
    """单个冷进程内只做一次建模+分析，主要用于测量"进程启动到出结果"的端到端冷耗时。"""
    t_start = time.perf_counter()
    vsp = core.bootstrap()
    t_import = time.perf_counter() - t_start
    core.build_ac_gold(vsp)
    t_build = time.perf_counter() - t_start - t_import
    t_rebuild, rebuild_ok = core.measure_rebuild(vsp)
    res = core.clean_compgeom(vsp)
    used, peak = core.mem_mb()
    return {
        "mode": "cold",
        "ok": True,
        "t_import": t_import,
        "t_build": t_build,
        "t_rebuild": t_rebuild,
        "rebuild_effective": rebuild_ok,
        "t_update": res["t_update"],
        "t_compgeom": res["t_compgeom"],
        "wet_area": res["wet_area"],
        "wet_vol": res["wet_vol"],
        "rss": used,
        "peak": peak,
        "t_total": time.perf_counter() - t_start,
    }


def main():
    if len(sys.argv) < 3:
        print("usage: t01_worker.py <single|stress|cold> <outdir> [--n N]")
        return 2
    mode, outdir = sys.argv[1], sys.argv[2]
    n = 100
    if "--n" in sys.argv:
        n = int(sys.argv[sys.argv.index("--n") + 1])
    outdir = os.path.abspath(outdir)
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)      # CompGeom/DegenGeom 会把 CSV 写到当前工作目录，必须固定

    try:
        if mode == "single":
            payload = run_single(outdir)
        elif mode == "stress":
            payload = run_stress(outdir, n)
        elif mode == "cold":
            payload = run_cold(outdir, n)
        else:
            raise core.Fault("未知模式：%s" % mode)
    except core.Fault as e:
        emit({"mode": mode, "ok": False, "fault": str(e)})
        return 1
    except Exception as e:
        import traceback
        emit({"mode": mode, "ok": False, "error": "%s: %s" % (type(e).__name__, e),
              "traceback": traceback.format_exc()})
        return 1
    emit(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
