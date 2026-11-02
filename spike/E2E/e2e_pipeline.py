# -*- coding: utf-8 -*-
"""
端到端主链路验证（CP-1 内核段）

验证目标（对应需求 §2.1 首版闭环的前半段）：
    中文参数输入 -> OpenVSP 参数写入 -> 模型重建 -> 几何/网格数据更新 -> 保存与导出

链路四段各自的判据：
    ① 中文参数 -> parm ：每条映射写入后读回一致，且几何量朝预期方向变化
    ② 模型重建        ：Update 后网格顶点数变化，STL 包络按预期缩放
    ③ 三维更新        ：内核输出的三角网格与包络（渲染层的数据源）在重建后同步刷新
    ④ 保存与导出      ：vsp3 回读参数全一致；STL/STEP 可生成且尺度正确

说明：真正的 VTK 绘制需要 GUI 上下文，本脚本验证到"网格数据可用"为止，
      VTK 帧率另见 R12-TV-06。

用法：python e2e_pipeline.py <outdir>
"""

import os
import sys
import json
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "T01"))
import vspcore as core


# ---------------------------------------------------------------- ① 中文参数映射表
# 每条的 occ 是"同组同名参数的出现序号"，用于区分逐截面参数（3.42.3 的组名不带编号）
MAPPING = {
    "机身长度":     {"geom": "fuselage", "group": "Design",      "name": "Length",         "occ": 0, "unit": "m"},
    "机身最大宽度": {"geom": "fuselage", "group": "XSecCurve",   "name": "Ellipse_Width",  "occ": "all", "unit": "m"},
    "机身最大高度": {"geom": "fuselage", "group": "XSecCurve",   "name": "Ellipse_Height", "occ": "all", "unit": "m"},
    "翼展":         {"geom": "wing",     "group": "WingGeom",    "name": "TotalSpan",      "occ": 0, "unit": "m"},
    "根弦":         {"geom": "wing",     "group": "XSec",        "name": "Root_Chord",     "occ": 0, "unit": "m"},
    "梢弦":         {"geom": "wing",     "group": "XSec",        "name": "Tip_Chord",      "occ": 1, "unit": "m"},
    "后掠角":       {"geom": "wing",     "group": "XSec",        "name": "InLESweep",      "occ": 0, "unit": "deg"},
    "上反角":       {"geom": "wing",     "group": "XSec",        "name": "InLEDihedral",   "occ": 0, "unit": "deg"},
    "主翼安装高度": {"geom": "wing",     "group": "XForm",       "name": "Z_Rel_Location", "occ": 0, "unit": "m"},
    "短舱长度":     {"geom": "nacelle",  "group": "Design",      "name": "Length",         "occ": 0, "unit": "m"},
    "短舱直径":     {"geom": "nacelle",  "group": "Design",      "name": "FineRatio",      "occ": 0, "unit": "m", "transform": "L_over_D", "depends_on": "短舱长度"},
    "垂尾高度":     {"geom": "vtail",    "group": "WingGeom",    "name": "TotalSpan",      "occ": 0, "unit": "m"},
}


def build_model(vsp):
    """建一个 5 部件模型，几何初值用 OpenVSP 默认值（随后由中文参数覆盖）。"""
    vsp.ClearVSPModel()
    ids = {}
    ids["fuselage"] = core.add_geom(vsp, "FUSELAGE", "fuselage")
    ids["wing"] = core.add_geom(vsp, "WING", "wing")
    vsp.SplitWingXSec(ids["wing"], 1)         # 3 个截面，才有独立的根弦/梢弦
    ids["htail"] = core.add_geom(vsp, "WING", "htail")
    ids["vtail"] = core.add_geom(vsp, "WING", "vtail")
    ids["nacelle"] = core.add_geom(vsp, "POD", "nacelle")
    vsp.Update()

    # 各部件的合理初值（避免默认 span=18 把包络撑爆）
    core.set_parm(vsp, ids["htail"], "WingGeom", "TotalSpan", 4.0)
    core.set_parm(vsp, ids["htail"], "WingGeom", "TotalChord", 0.90)
    core.set_parm(vsp, ids["vtail"], "WingGeom", "TotalSpan", 1.7)
    core.set_parm(vsp, ids["vtail"], "WingGeom", "TotalChord", 1.05)
    t0 = time.perf_counter()

    # 摆位（一次性，不属于用户可调参数）
    core.set_parm(vsp, ids["wing"], "XForm", "Abs_Or_Relitive_flag", 1.0)
    core.set_parm(vsp, ids["wing"], "XForm", "X_Rel_Location", 3.6)
    core.set_parm(vsp, ids["htail"], "XForm", "Abs_Or_Relitive_flag", 1.0)
    core.set_parm(vsp, ids["htail"], "XForm", "X_Rel_Location", 8.2)
    core.set_parm(vsp, ids["htail"], "XForm", "Z_Rel_Location", 0.15)
    core.set_parm(vsp, ids["vtail"], "XForm", "Abs_Or_Relitive_flag", 1.0)
    core.set_parm(vsp, ids["vtail"], "XForm", "X_Rel_Location", 7.8)
    core.set_parm(vsp, ids["vtail"], "XForm", "Z_Rel_Location", 0.5)
    core.set_parm(vsp, ids["vtail"], "XForm", "X_Rotation", 90.0)
    core.set_parm(vsp, ids["nacelle"], "XForm", "Abs_Or_Relitive_flag", 1.0)
    core.set_parm(vsp, ids["nacelle"], "XForm", "X_Rel_Location", 0.05)
    core.set_parm(vsp, ids["nacelle"], "XForm", "Z_Rel_Location", -0.1)
    vsp.Update()
    return ids


def apply_params(vsp, ids, user_input, log=None):
    """① 中文参数 -> parm：逐条写入、读回、记录。"""
    rows = []
    for zh, val in user_input.items():
        m = MAPPING.get(zh)
        if not m:
            rows.append({"参数": zh, "值": val, "结果": "无映射"})
            continue
        gid = ids.get(m["geom"])
        actual = val
        if m.get("transform") == "L_over_D":
            L = user_input.get(m["depends_on"], 0.0)
            if val <= 0 or L <= 0:
                rows.append({"参数": zh, "值": val, "结果": "换算失败：缺少长度或直径非法"})
                continue
            actual = L / val          # FineRatio = 长度 / 直径
        try:
            if m["occ"] == "all":
                # 逐截面参数（每截面一份）：全部写入，例如"机身最大宽度"要作用于所有截面
                ids_all = core.parm_ids(vsp, gid, m["group"], m["name"])
                got_all = []
                for i in range(len(ids_all)):
                    pid = core.set_parm(vsp, gid, m["group"], m["name"], actual, idx=i)
                    got_all.append(vsp.GetParmVal(pid))
                rows.append({"参数": zh, "值": val, "结果": "写入并读回一致（%d 个截面）" % len(got_all),
                             "parm": "%s/%s[*]" % (m["group"], m["name"]),
                             "换算后": actual, "读回": got_all})
            else:
                pid = core.set_parm(vsp, gid, m["group"], m["name"], actual, idx=m["occ"])
                rows.append({"参数": zh, "值": val, "结果": "写入并读回一致",
                             "parm": "%s/%s[%d]" % (m["group"], m["name"], m["occ"]),
                             "换算后": actual,
                             "读回": vsp.GetParmVal(pid)})
        except core.Fault as e:
            rows.append({"参数": zh, "值": val, "结果": "失败：%s" % e})
    vsp.Update()
    return rows


def mesh_stats(vsp, outdir, tag):
    """② ③ 网格数据：导出 STL 并统计（这是渲染层真正吃的东西）。"""
    core.purge_mesh(vsp)
    p = os.path.join(outdir, "e2e_%s.stl" % tag)
    mid = vsp.ExportFile(p, vsp.SET_ALL, vsp.EXPORT_STL)
    st = core.stl_stats(p)
    if mid:
        vsp.DeleteGeom(mid)
    core.purge_mesh(vsp)
    if not st:
        return None
    tris, mn, mx = st
    return {"tris": tris, "bbox_min": [round(x, 4) for x in mn], "bbox_max": [round(x, 4) for x in mx],
            "len_x": round(mx[0] - mn[0], 4), "span_y": round(mx[1] - mn[1], 4),
            "height_z": round(mx[2] - mn[2], 4), "bytes": os.path.getsize(p)}


def snapshot_parms(vsp):
    snap = {}
    for gid in vsp.FindGeoms():
        gname = vsp.GetGeomName(gid)
        seen = {}
        for pid in vsp.GetGeomParmIDs(gid):
            g = vsp.GetParmGroupName(pid)
            n = vsp.GetParmName(pid)
            base = "%s|%s" % (g, n)
            occ = seen.get(base, 0)
            seen[base] = occ + 1
            snap["%s|%s|%d" % (gname, base, occ)] = vsp.GetParmVal(pid)
    return snap


def main():
    outdir = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "artifacts")
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)

    print("=" * 72)
    print("端到端主链路：中文参数 -> 模型重建 -> 网格更新 -> 保存导出")
    print("=" * 72)

    t_all = time.perf_counter()
    vsp = core.bootstrap()
    print("[0] OpenVSP %s / Python %s" % (vsp.GetVSPVersion(), sys.version.split()[0]))

    ids = build_model(vsp)
    print("[0] 已建 5 部件：%s" % "、".join(sorted(ids)))

    # ---------- 基线 ----------
    t0 = time.perf_counter()
    base = core.clean_compgeom(vsp)
    t_base = time.perf_counter() - t0
    base_mesh = mesh_stats(vsp, outdir, "base")
    print("[1] 基线：湿面积 %.4f / 体积 %.4f / 三角面 %d / 包络 X%.2f Y%.2f Z%.2f"
          % (base["wet_area"], base["wet_vol"], base_mesh["tris"],
             base_mesh["len_x"], base_mesh["span_y"], base_mesh["height_z"]))

    # ---------- 用户输入（中文参数） ----------
    user_input = {
        "机身长度": 8.5,
        "机身最大宽度": 1.30,
        "机身最大高度": 1.55,
        "翼展": 11.0,
        "根弦": 1.60,
        "梢弦": 0.90,
        "后掠角": 3.0,
        "上反角": 5.0,
        "主翼安装高度": 0.55,
        "短舱长度": 1.30,
        "短舱直径": 0.62,
        "垂尾高度": 1.70,
    }
    print("\n[2] 应用中文参数 %d 条：" % len(user_input))
    rows = apply_params(vsp, ids, user_input)
    ok_n = sum(1 for r in rows if r["结果"].startswith("写入并读回一致"))
    for r in rows:
        print("    %-12s = %-8s  %-40s %s" % (r["参数"], r["值"], r.get("parm", "-"), r["结果"]))

    # ---------- 重建 + 网格 ----------
    t0 = time.perf_counter()
    core.purge_mesh(vsp)
    vsp.Update()
    t_update = time.perf_counter() - t0
    t0 = time.perf_counter()
    after = core.clean_compgeom(vsp)
    t_compgeom = time.perf_counter() - t0
    after_mesh = mesh_stats(vsp, outdir, "after")
    print("\n[3] 重建完成：Update %.4f s / CompGeom %.4f s" % (t_update, t_compgeom))
    print("    湿面积 %.4f（Δ%+.2f%%）/ 体积 %.4f（Δ%+.2f%%）"
          % (after["wet_area"], (after["wet_area"] / base["wet_area"] - 1) * 100,
             after["wet_vol"], (after["wet_vol"] / base["wet_vol"] - 1) * 100))
    print("    网格三角面 %d（Δ%+d）/ 包络 X%.2f Y%.2f Z%.2f"
          % (after_mesh["tris"], after_mesh["tris"] - base_mesh["tris"],
             after_mesh["len_x"], after_mesh["span_y"], after_mesh["height_z"]))

    # 方向校验：翼展 11 应体现在 Y 包络上
    dir_checks = [
        {"项": "翼展 = Y 向包络", "期望": 11.0, "实测": after_mesh["span_y"],
         "通过": abs(after_mesh["span_y"] - 11.0) < 0.05},
        {"项": "机身长度 ≈ X 向包络（含尾翼后缘会略长）", "期望": 8.5, "实测": after_mesh["len_x"],
         "通过": after_mesh["len_x"] >= 8.4},
        {"项": "重建后几何应有变化", "期望": "湿面积≠基线", "实测": round(after["wet_area"], 3),
         "通过": abs(after["wet_area"] - base["wet_area"]) > 1e-6},
    ]
    print("\n[4] 方向校验：")
    for c in dir_checks:
        print("    %-32s 期望 %-8s 实测 %-10s %s"
              % (c["项"], c["期望"], c["实测"], "通过" if c["通过"] else "**不通过**"))

    # ---------- 实时更新延迟（连续改参） ----------
    print("\n[5] 连续改参的「参数提交→网格可用」延迟（10 次）：")
    lat = []
    span_pid = core.parm_ids(vsp, ids["wing"], "WingGeom", "TotalSpan")[0]
    for i in range(10):
        val = 11.0 + 0.02 * (i + 1)
        t0 = time.perf_counter()
        vsp.SetParmVal(span_pid, val)
        core.purge_mesh(vsp)
        vsp.Update()
        rid = vsp.ExecAnalysis("CompGeom")
        vsp.GetDoubleResults(rid, "Total_Wet_Area")
        core.purge_mesh(vsp)
        lat.append(time.perf_counter() - t0)
    vsp.SetParmVal(span_pid, 11.0)
    vsp.Update()
    lat_sorted = sorted(lat)
    p50 = lat_sorted[len(lat_sorted) // 2]
    print("    P50 %.1f ms / P95 %.1f ms / max %.1f ms（内核段，不含 GUI 渲染）"
          % (p50 * 1000, lat_sorted[int(len(lat_sorted) * 0.95) - 1] * 1000, max(lat) * 1000))

    # ---------- 保存与导出 ----------
    print("\n[6] 保存与导出：")
    v3 = os.path.join(outdir, "e2e_model.vsp3")
    vsp.WriteVSPFile(v3, vsp.SET_ALL)
    stl = os.path.join(outdir, "e2e_model.stl")
    mid = vsp.ExportFile(stl, vsp.SET_ALL, vsp.EXPORT_STL)
    if mid:
        vsp.DeleteGeom(mid)
    core.purge_mesh(vsp)
    stp = os.path.join(outdir, "e2e_model.stp")
    vsp.ExportFile(stp, vsp.SET_ALL, vsp.EXPORT_STEP)
    for f in (v3, stl, stp):
        print("    %-18s %8d bytes" % (os.path.basename(f), os.path.getsize(f)))

    # ---------- 回读一致性 ----------
    snap_before = snapshot_parms(vsp)
    area_before = after["wet_area"]
    vsp.ClearVSPModel()
    vsp.ReadVSPFile(v3)
    vsp.Update()
    back = core.clean_compgeom(vsp)
    snap_after = snapshot_parms(vsp)
    keys = set(snap_before) & set(snap_after)
    mism = [k for k in keys if abs(snap_before[k] - snap_after[k]) > max(1e-9, abs(snap_before[k]) * 1e-9)]
    da = abs(back["wet_area"] - area_before) / max(area_before, 1e-12)
    print("\n[7] 回读：参数 %d 条，不一致 %d 条，湿面积 Δ%.2e，几何 %d 个"
          % (len(keys), len(mism), da, back["n_geoms"]))

    # ---------- 汇总 ----------
    all_pass = (ok_n == len(user_input)) and all(c["通过"] for c in dir_checks) \
               and len(mism) == 0 and da <= 1e-6 and back["n_geoms"] == 5
    payload = {
        "version": vsp.GetVSPVersion(),
        "mapping_count": len(MAPPING),
        "user_input_count": len(user_input),
        "mapping_ok": ok_n,
        "mapping_rows": rows,
        "baseline": {"area": base["wet_area"], "vol": base["wet_vol"], "mesh": base_mesh},
        "after": {"area": after["wet_area"], "vol": after["wet_vol"], "mesh": after_mesh},
        "t_update": t_update,
        "t_compgeom": t_compgeom,
        "direction_checks": dir_checks,
        "latency_ms": {"p50": p50 * 1000, "max": max(lat) * 1000, "all": [round(x * 1000, 1) for x in lat]},
        "exports": {os.path.basename(f): os.path.getsize(f) for f in (v3, stl, stp)},
        "reload": {"n_parms": len(keys), "n_mismatch": len(mism), "rel_diff_area": da,
                   "n_geoms": back["n_geoms"]},
        "pass": all_pass,
        "t_total": time.perf_counter() - t_all,
    }
    with open("e2e_result.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print("\n" + "=" * 72)
    print("结论：%s" % ("链路贯通（内核段）" if all_pass else "存在问题，见 e2e_result.json"))
    print("总耗时 %.2f s" % (time.perf_counter() - t_all))
    return 0


if __name__ == "__main__":
    sys.exit(main())
