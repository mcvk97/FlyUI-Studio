# -*- coding: utf-8 -*-
"""
R12-TV-02 / R12-TV-15 参数扫描器（v2）

v1 的教训：`XForm.Scale` 这类参数一旦写入就**不可逆**（改 1.05 再改回 1.0，
模型并未回到原尺寸，实测残留 +9.3% 面积），会把后续所有测量带偏。
因此 v2 在每个参数测完后**复核基线**，偏离即判定该参数为「破坏性」并重建模型。

对每个 parm：
    读原值 -> 写测试值 -> 读回断言 -> Update -> CompGeom -> STL 包络（必要时）
    -> 恢复原值 -> Update -> 复核基线 -> 若偏离则标记 destructive 并重建

结果追加写 JSONL；参数用 `group|name|序号` 作为跨重建稳定的 key，支持断点续跑。

用法：python t02_scan.py --part wing --out artifacts/scan_wing.jsonl
"""

import os
import sys
import json
import time
import argparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "T01"))
import vspcore as core

REL_TOL = 1e-6          # 几何量"发生变化"的相对阈值
BASELINE_TOL = 1e-9     # 恢复后与基线的容许偏差（超过即判破坏性）

_VSP = None


def set_vsp(vsp):
    global _VSP
    _VSP = vsp


def build_part(vsp, part):
    vsp.ClearVSPModel()
    if part == "fuselage":
        gid = core.add_geom(vsp, "FUSELAGE", "p_fuselage")
    elif part == "wing":
        gid = core.add_geom(vsp, "WING", "p_wing")
        vsp.SplitWingXSec(gid, 1)
    elif part == "pod":
        gid = core.add_geom(vsp, "POD", "p_pod")
    else:
        raise core.Fault("未知部件：%s" % part)
    vsp.Update()
    return gid


def measure(vsp):
    core.purge_mesh(vsp)
    rid = vsp.ExecAnalysis("CompGeom")
    a = vsp.GetDoubleResults(rid, "Total_Wet_Area")
    v = vsp.GetDoubleResults(rid, "Total_Wet_Vol")
    core.purge_mesh(vsp)
    if not a or not v:
        return None
    return a[0], v[0]


def stl_bbox(vsp, path):
    core.purge_mesh(vsp)
    mid = vsp.ExportFile(path, vsp.SET_ALL, vsp.EXPORT_STL)
    st = core.stl_stats(path)
    if mid:
        vsp.DeleteGeom(mid)
    core.purge_mesh(vsp)
    return (st[1], st[2]) if st else None


def enumerate_parms(vsp, gid):
    """稳定 key：group|name|同组同名出现序号"""
    seen = {}
    out = []
    for i, pid in enumerate(vsp.GetGeomParmIDs(gid)):
        try:
            group = vsp.GetParmGroupName(pid)
            name = vsp.GetParmName(pid)
            typ = int(vsp.GetParmType(pid))
            v0 = float(vsp.GetParmVal(pid))
            lo = float(vsp.GetParmLowerLimit(pid))
            hi = float(vsp.GetParmUpperLimit(pid))
        except Exception:
            continue
        base = "%s|%s" % (group, name)
        occ = seen.get(base, 0)
        seen[base] = occ + 1
        out.append({"idx": i, "key": "%s|%d" % (base, occ), "group": group, "name": name,
                    "occ": occ, "type": typ, "v0": v0, "lo": lo, "hi": hi})
    return out


def pick_test_value(info):
    typ, v0, lo, hi = info["type"], info["v0"], info["lo"], info["hi"]
    if typ == int(_VSP.PARM_BOOL_TYPE):
        cand = 0.0 if abs(v0) > 0.5 else 1.0
    elif typ in (int(_VSP.PARM_INT_TYPE), int(_VSP.PARM_LIMITED_INT_TYPE)):
        cand = round(v0) + 1.0
    else:
        cand = v0 * 1.05 if abs(v0) > 1e-6 else 0.5
    if hi > lo:
        cand = min(max(cand, lo), hi)
    return cand


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", required=True, choices=["fuselage", "wing", "pod"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp_stl = os.path.join(os.path.dirname(out), "_bbox_probe.stl")

    done = set()
    if os.path.exists(out):
        with open(out, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        done.add(json.loads(line)["key"])
                    except Exception:
                        pass
        print("[resume] 已完成 %d 条" % len(done), flush=True)

    vsp = core.bootstrap()
    set_vsp(vsp)
    gid = build_part(vsp, args.part)
    parms = enumerate_parms(vsp, gid)
    if args.limit:
        parms = parms[: args.limit]
    base = measure(vsp)
    base_bb = stl_bbox(vsp, tmp_stl)
    vsp.Update()
    print("[%s] 参数 %d 个，基线 面积=%.6f 体积=%.6f" % (args.part, len(parms), base[0], base[1]), flush=True)

    n_new, n_rebuild = 0, 0
    with open(out, "a", encoding="utf-8") as f:
        for info in parms:
            if info["key"] in done:
                continue
            ids = vsp.GetGeomParmIDs(gid)
            pid = ids[info["idx"]]
            rec = dict(info)
            rec["part"] = args.part
            rec["changed"] = False
            rec["readback_ok"] = False
            rec["destructive"] = False
            rec["error"] = ""
            cand = pick_test_value(info)
            rec["v_test"] = cand

            try:
                vsp.SetParmVal(pid, cand)
                got = vsp.GetParmVal(pid)
                rec["v_read"] = float(got)
                rec["readback_ok"] = abs(got - cand) <= max(1e-9, abs(cand) * 1e-9)

                core.purge_mesh(vsp)
                t0 = time.perf_counter()
                vsp.Update()
                rec["t_update"] = time.perf_counter() - t0

                t0 = time.perf_counter()
                rid = vsp.ExecAnalysis("CompGeom")
                rec["t_compgeom"] = time.perf_counter() - t0
                a = vsp.GetDoubleResults(rid, "Total_Wet_Area")
                v = vsp.GetDoubleResults(rid, "Total_Wet_Vol")
                core.purge_mesh(vsp)
                if not a or not v:
                    rec["error"] = "结果为空"
                else:
                    rec["wet_area"] = float(a[0])
                    rec["wet_vol"] = float(v[0])
                    ra = abs(rec["wet_area"] - base[0]) / max(abs(base[0]), 1e-12)
                    rv = abs(rec["wet_vol"] - base[1]) / max(abs(base[1]), 1e-12)
                    rec["rel_area"] = ra
                    rec["rel_vol"] = rv
                    rec["changed"] = (ra > REL_TOL) or (rv > REL_TOL)
                    if not rec["changed"] and base_bb:
                        bb = stl_bbox(vsp, tmp_stl)
                        if bb:
                            d = max(max(abs(bb[0][k] - base_bb[0][k]) for k in range(3)),
                                    max(abs(bb[1][k] - base_bb[1][k]) for k in range(3)))
                            rec["bbox_delta"] = d
                            rec["changed"] = d > 1e-6
            except Exception as e:
                rec["error"] = "%s: %s" % (type(e).__name__, e)
            finally:
                try:
                    vsp.SetParmVal(pid, info["v0"])
                    core.purge_mesh(vsp)
                    vsp.Update()
                except Exception as e:
                    rec["error"] = (rec["error"] + " | 恢复异常: %s" % e).strip(" |")

            # ---- 复核基线：偏离即判破坏性并重建 ----
            post = measure(vsp)
            dev = 0.0
            if post is None:
                dev = 1.0
            else:
                dev = max(abs(post[0] - base[0]) / max(abs(base[0]), 1e-12),
                          abs(post[1] - base[1]) / max(abs(base[1]), 1e-12))
            if dev > BASELINE_TOL:
                rec["destructive"] = True
                rec["post_area"] = post[0] if post else None
                rec["post_dev"] = dev
                gid = build_part(vsp, args.part)
                base = measure(vsp)
                base_bb = stl_bbox(vsp, tmp_stl)
                vsp.Update()
                n_rebuild += 1

            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            n_new += 1
            if n_new % 50 == 0:
                print("   ... %d/%d（重建 %d 次）" % (len(done) + n_new, len(parms), n_rebuild), flush=True)

    print("[%s] 新增 %d 条，共 %d 条，重建 %d 次" % (args.part, n_new, len(done) + n_new, n_rebuild), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
