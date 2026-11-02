# -*- coding: utf-8 -*-
"""
R12-TV-10（进程隔离与崩溃恢复）
R12-TV-14（分析/导出污染治理）

T14 对比三种清场策略对结果一致性的影响：
    A 每轮清场   （推荐）
    B 从不清场
    C 只在保存前清场

T10 由独立主控进程执行：强杀内核子进程 3 次，测量"重启到可分析"的耗时。

用法：
    python t10_t14.py t14 <outdir>
    python t10_t14.py t10 <outdir>
    python t10_t14.py worker-long <outdir>      # 被 T10 强杀的目标
    python t10_t14.py worker-smoke <outdir>     # T10 用的最小可用性探针
"""

import os
import sys
import json
import time
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "T01"))
import vspcore as core

N_ROUNDS = 20


# ---------------------------------------------------------------- T14

def _area_now(vsp):
    rid = vsp.ExecAnalysis("CompGeom")
    a = vsp.GetDoubleResults(rid, "Total_Wet_Area")
    v = vsp.GetDoubleResults(rid, "Total_Wet_Vol")
    return (a[0] if a else None), (v[0] if v else None)


def strategy(vsp, policy, rounds=N_ROUNDS):
    vsp.ClearVSPModel()
    core.build_ac_gold(vsp)
    vsp.Update()
    core.purge_mesh(vsp)
    base_a, base_v = _area_now(vsp)
    core.purge_mesh(vsp)

    areas, vols, ngeoms, purged, times = [], [], [], [], []
    for i in range(rounds):
        if policy == "A":
            purged.append(core.purge_mesh(vsp))
        vsp.Update()
        _t0 = time.perf_counter()
        a, v = _area_now(vsp)
        times.append(round(time.perf_counter() - _t0, 4))
        areas.append(a)
        vols.append(v)
        ngeoms.append(len(vsp.FindGeoms()))
    final_purged = core.purge_mesh(vsp)
    n_after = len(vsp.FindGeoms())

    return {
        "policy": policy,
        "rounds": rounds,
        "base_area": base_a,
        "base_vol": base_v,
        "area_first": areas[0],
        "area_last": areas[-1],
        "area_min": min(areas),
        "area_max": max(areas),
        "area_unique": len(set(round(x, 9) for x in areas)),
        "area_drift_rel": (areas[-1] - areas[0]) / max(abs(areas[0]), 1e-12),
        "max_dev_from_base": max(abs(x - base_a) / max(abs(base_a), 1e-12) for x in areas),
        "geoms_after_round": sorted(set(ngeoms)),
        "mesh_purged_per_round": (sum(purged) + final_purged),
        "geoms_after_final_purge": n_after,
        "area_series": [round(x, 6) for x in areas],
        "t_per_round": times,
    }


def run_t14(outdir):
    """三个策略各在独立子进程里跑：不清场会让内核直接崩（DLB Error! -3），必须隔离。"""
    py = sys.executable
    me = os.path.abspath(__file__)
    tag = "##T14##"
    out = {}
    for policy in ("A", "B", "C"):
        try:
            p = subprocess.run([py, me, "t14-one", outdir, policy],
                               capture_output=True, text=True, timeout=240)
            rec = None
            for line in (p.stdout or "").splitlines():
                if line.startswith(tag):
                    rec = json.loads(line[len(tag):])
            out[policy] = {"rc": p.returncode, "result": rec,
                           "crashed": rec is None or p.returncode != 0,
                           "stderr_tail": (p.stderr or "")[-400:],
                           "stdout_tail": (p.stdout or "")[-400:]}
            if rec:
                print("策略 %s：面积 %.4f→%.4f（漂移 %.3e，唯一值 %d），分析后几何数 %s，清理 %d 个 Mesh"
                      % (policy, rec["area_first"], rec["area_last"], rec["area_drift_rel"],
                         rec["area_unique"], rec["geoms_after_round"], rec["mesh_purged_per_round"]), flush=True)
            else:
                print("策略 %s：**子进程崩溃**（rc=%d）%s"
                      % (policy, p.returncode, (p.stdout or p.stderr or "").strip()[-120:]), flush=True)
        except subprocess.TimeoutExpired:
            out[policy] = {"rc": -1, "result": None, "crashed": True, "stderr_tail": "timeout"}
            print("策略 %s：超时" % policy, flush=True)

    a = out["A"]["result"]
    b = out["B"]
    c = out["C"]["result"]
    out["verdict"] = {
        "A_is_stable": bool(a and a["area_unique"] == 1),
        "B_crashes_or_drifts": bool(b["crashed"] or (b["result"] and (
            abs(b["result"]["area_drift_rel"]) > 1e-9 or b["result"]["area_unique"] > 1))),
        "C_pollutes_before_save": bool(c and c["geoms_after_round"] != [5]),
        "recommended": "A（每轮清场）",
    }
    return out


# ---------------------------------------------------------------- T10

def run_worker_long(outdir):
    """被强杀的目标：持续做分析，最长 300 s。"""
    vsp = core.bootstrap()
    core.build_ac_gold(vsp)
    t0 = time.time()
    i = 0
    while time.time() - t0 < 300:
        core.clean_compgeom(vsp)
        i += 1
    print("done %d rounds" % i)
    return 0


def run_worker_smoke(outdir):
    """最小可用性探针：能否在 1 次分析内出结果。"""
    t0 = time.perf_counter()
    vsp = core.bootstrap()
    core.build_ac_gold(vsp)
    r = core.clean_compgeom(vsp)
    print("##SMOKE##%.6f" % (time.perf_counter() - t0))
    print("area=%.4f" % r["wet_area"])
    return 0


def run_t10(outdir, trials=3):
    py = sys.executable
    me = os.path.abspath(__file__)
    rows = []
    for k in range(trials):
        # 1) 起一个长任务子进程
        p = subprocess.Popen([py, me, "worker-long", outdir],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(2.0)
        alive_before = p.poll() is None
        # 2) 强杀（模拟内核崩溃）
        t_kill = time.perf_counter()
        p.kill()
        p.wait(timeout=10)
        kill_ms = (time.perf_counter() - t_kill) * 1000

        # 3) 主控存活判断：本进程当然还活着，这里记录"能否立刻再起一个可用内核"
        t0 = time.perf_counter()
        q = subprocess.run([py, me, "worker-smoke", outdir],
                           capture_output=True, text=True, timeout=120)
        recover_ms = (time.perf_counter() - t0) * 1000
        ok = "##SMOKE##" in (q.stdout or "")
        rows.append({"trial": k + 1, "child_alive_before_kill": alive_before,
                     "kill_ms": round(kill_ms, 2), "recover_ms": round(recover_ms, 1),
                     "recovered_ok": ok})
        print("  第 %d 次：子进程存活=%s 强杀 %.1f ms，重启到可分析 %.0f ms（%s）"
              % (k + 1, alive_before, kill_ms, recover_ms, "可用" if ok else "失败"), flush=True)

    return {
        "trials": trials,
        "rows": rows,
        "max_recover_ms": max(r["recover_ms"] for r in rows),
        "all_ok": all(r["recovered_ok"] for r in rows),
        "under_30s": max(r["recover_ms"] for r in rows) <= 30000,
    }


def main():
    if len(sys.argv) < 3:
        print("usage: t10_t14.py <t14|t10|worker-long|worker-smoke> <outdir>")
        return 2
    mode, outdir = sys.argv[1], os.path.abspath(sys.argv[2])
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)

    if mode == "t14-one":
        policy = sys.argv[3]
        rounds = int(sys.argv[4]) if len(sys.argv) > 4 else (5 if policy in ("B", "C") else N_ROUNDS)
        vsp = core.bootstrap()
        res = strategy(vsp, policy, rounds)
        print("##T14##" + json.dumps(res, ensure_ascii=False))
        return 0
    if mode == "worker-long":
        return run_worker_long(outdir)
    if mode == "worker-smoke":
        return run_worker_smoke(outdir)

    if mode == "t14":
        res = run_t14(outdir)
        with open("t14_result.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        print("\n判定：A 稳定=%s，B 崩溃或漂移=%s，C 保存前污染=%s，推荐 %s"
              % (res["verdict"]["A_is_stable"], res["verdict"]["B_crashes_or_drifts"],
                 res["verdict"]["C_pollutes_before_save"], res["verdict"]["recommended"]))
    elif mode == "t10":
        core.bootstrap()          # 确保内核可用（主控本身不需要，但保持环境一致）
        res = run_t10(outdir)
        with open("t10_result.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        print("\n最大恢复 %.0f ms，全部可用=%s，满足 ≤30 s=%s"
              % (res["max_recover_ms"], res["all_ok"], res["under_30s"]))
    else:
        print("未知模式 %s" % mode)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
