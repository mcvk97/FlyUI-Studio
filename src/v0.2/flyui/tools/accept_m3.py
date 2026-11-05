"""M3 几何校验验收（18 步 + 可选内核对照）。

覆盖需求书 §10.3 的 M3 行：基础几何量 + 质量/惯量 + 间距检测 + 连接声明 + 规则库，
对应验收判据 AC-04（间距检查有效性）与 AC-11（连接关系闭环）。

运行：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    python tools\\accept_m3.py              # 领域层 + 命令层，任何解释器都能跑
    python tools\\accept_m3.py --kernel     # 追加 MassProp 对照（需 OpenVSP）

纯 Python 与 numpy 两条距离计算路径都会被测到：本脚本若用没有 numpy 的
解释器跑，走的是体素剪枝路径；用 runtime\\python39 跑则走 numpy 矩阵路径。
两条路必须给同一个数，否则 ACC-03 会在不同机器上给出不同报告。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.check import compare_mass, snapshot_hash              # noqa: E402
from core.geometry.build import Mesh                            # noqa: E402
from core.geometry.massprop import mesh_volume_props            # noqa: E402
from core.geometry.metrics import (aero_reference, basic_metrics,  # noqa: E402
                                   degenerate_faces)
from core.geometry.spacing import min_distance, sample_mesh     # noqa: E402
from core.rules.library import evaluate, validate_rule           # noqa: E402
from infra.rules_repo import load_library                        # noqa: E402


def _by_role(state, role):
    return next(c for c in state["components"] if c["role"] == role)


def _box_mesh(a, b, c, name="box"):
    """轴对齐长方体，绕向统一朝外（绕向错会让有符号体积互相抵消）。"""
    m = Mesh(name, (0, 0, 0))
    for z in (-c / 2, c / 2):
        for y in (-b / 2, b / 2):
            for x in (-a / 2, a / 2):
                m.add_point(x, y, z)
    for f in ((0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6),
              (0, 1, 5), (0, 5, 4), (2, 6, 7), (2, 7, 3),
              (0, 4, 6), (0, 6, 2), (1, 3, 7), (1, 7, 5)):
        m.add_tri(*f)
    return m


def _sphere_mesh(r, n=48, rings=32):
    m = Mesh("sphere", (0, 0, 0))
    cache = {}

    def idx(theta, phi):
        key = (round(theta, 9), round(phi, 9))
        if key not in cache:
            cache[key] = m.add_point(r * math.sin(phi) * math.cos(theta),
                                     r * math.sin(phi) * math.sin(theta),
                                     r * math.cos(phi))
        return cache[key]

    for i in range(rings):
        p0, p1 = math.pi * i / rings, math.pi * (i + 1) / rings
        for j in range(n):
            t0, t1 = 2 * math.pi * j / n, 2 * math.pi * (j + 1) / n
            m.add_quad(idx(t0, p0), idx(t1, p0), idx(t1, p1), idx(t0, p1))
    return m


def _plate_mesh(w, h, z, name="plate"):
    m = Mesh(name, (0, 0, 0))
    a = m.add_point(-w / 2, -h / 2, z)
    b = m.add_point(w / 2, -h / 2, z)
    c = m.add_point(w / 2, h / 2, z)
    d = m.add_point(-w / 2, h / 2, z)
    if z >= 0:
        m.add_quad(a, b, c, d)
    else:
        m.add_quad(a, d, c, b)
    return m


def run_all(include_kernel=False):
    from app.engine import Engine

    tmp = tempfile.mkdtemp(prefix="flyui-m3-")
    results = []

    def step(no, title, ok, detail="", evidence=None):
        results.append({"no": no, "title": title, "ok": bool(ok),
                        "detail": detail, "evidence": evidence or {}})
        print(f"  {'√' if ok else '×'} 第{no}步 {title}  {detail}")

    print("M3 几何校验验收")
    print(f"  解释器：{sys.version.split()[0]}　numpy："
          f"{'有' if _has_numpy() else '无（走纯 Python 路径）'}")

    # ---------------- A. 领域层：惯量算法 ----------------

    a, b, c = 6.0, 4.0, 2.0
    p = mesh_volume_props(_box_mesh(a, b, c))
    mass = a * b * c * 1000.0
    exp = [mass * (b * b + c * c) / 12, mass * (a * a + c * c) / 12,
           mass * (a * a + b * b) / 12]
    got = [v * 1000.0 for v in p["inertia"]]
    rels = [abs(g - e) / e for g, e in zip(got, exp)]
    step(1, "惯量算法对解析解：长方体 6×4×2 m",
         max(rels) < 1e-9 and abs(p["volume"] - a * b * c) < 1e-6,
         f"三向偏差 {max(rels) * 100:.6f}%　体积 {p['volume']:.4f} m³",
         {"rel": rels})

    p2 = mesh_volume_props(_sphere_mesh(1.0))
    i2 = 0.4 * (4 / 3 * math.pi) * 1000.0
    dev2 = max(abs(v * 1000.0 - i2) / i2 for v in p2["inertia"])
    step(2, "惯量算法对解析解：球体 r=1 m",
         dev2 < 0.01, f"最大偏差 {dev2 * 100:.3f}%（离散误差，判据 <1%）")

    # ---------------- A. 领域层：几何量与气动参考量 ----------------

    m_deg = _box_mesh(1, 1, 1)
    i0 = m_deg.add_point(0, 0, 0)
    i1 = m_deg.add_point(1, 0, 0)
    i2 = m_deg.add_point(2, 0, 0)
    m_deg.add_tri(i0, i1, i2)                      # 共线三点：真退化
    deg = degenerate_faces(m_deg)
    poles = degenerate_faces(_sphere_mesh(1.0, n=12, rings=8))
    step(3, "退化面计数：共线三角计为退化，极点扇不计",
         deg == 1 and poles == 0,
         f"共线三角 {deg} 个；球极点扇 {poles} 个（按规则应为 0）")

    eng = Engine(workdir=os.path.join(tmp, "work"), backend="analytic")
    case_dir = os.path.join(tmp, "算例 M3")
    eng.new_case("M3 验收", "ga", case_dir)
    state = eng.call("model.state")["result"]
    wing = _by_role(state, "main_wing")
    fus = _by_role(state, "fuselage")
    pod = _by_role(state, "pod")

    aero = aero_reference(eng.ctx.case, mass_kg=1000.0)
    s_ref = (1.60 + 0.90) / 2 * 11.0
    mac = 2 / 3 * 1.60 * (1 + 0.5625 + 0.5625 ** 2) / (1 + 0.5625)
    step(4, "气动参考量：S_ref / MAC / AR / 梢根比 / 翼载",
         abs(aero["s_ref_m2"] - s_ref) < 1e-3
         and abs(aero["mac_m"] - mac) < 1e-3
         and abs(aero["ar"] - 11.0 ** 2 / s_ref) < 1e-3
         and abs(aero["taper_ratio"] - 0.5625) < 1e-3
         and aero["wing_loading_n_m2"] is not None,
         f"S={aero['s_ref_m2']} MAC={aero['mac_m']} AR={aero['ar']} "
         f"λ={aero['taper_ratio']} V_H={aero['v_h']} V_V={aero['v_v']}",
         {"wing_loading": aero["wing_loading_n_m2"]})

    # ---------------- A. 领域层：间距精度 ----------------

    def gap_case(d, w=1.0):
        pa, sa = sample_mesh(_plate_mesh(w, w, 0.0), 2000)
        pb, sb = sample_mesh(_plate_mesh(w, w, -d), 2000)
        return min_distance(pa, pb), max(sa, sb)

    d1, sp1 = gap_case(0.05)
    d2, sp2 = gap_case(0.50)
    err1, err2 = abs(d1 - 0.05), abs(d2 - 0.50)
    step(5, "采样间距精度：已知间距 0.05 / 0.50 m 的两平面",
         err1 <= sp1 * 0.6 + 0.005 and err2 <= sp2 * 0.6 + 0.005,
         f"0.05 → {d1:.4f}（误差 {(err1) * 1000:.1f} mm，采样间距 {sp1 * 1000:.1f} mm）；"
         f"0.50 → {d2:.4f}（误差 {err2 * 1000:.1f} mm）",
         {"spacing": [sp1, sp2]})

    # ---------------- A. 领域层：连接白名单与阈值 ----------------

    b1 = eng.build_sync()
    light = b1["task"]["result"].get("check") or {}
    step(6, "重建后自动轻量校验（level=light，含规则与几何量）",
         light.get("level") == "light" and "basic" in light and "rules" in light,
         f"{len(light.get('rules') or [])} 条规则 · counts={light.get('counts')}",
         {"method": (light.get("method") or {})})

    # 取消主翼-机身连接：必然出现交叠告警
    eng.call("model.removeConnection", {"a": fus["id"], "b": wing["id"]})
    t0 = time.time()
    r = eng.call("check.run")
    full = _wait(eng, r["result"]["task_id"], 120)
    full_cost = time.time() - t0
    codes = {i["code"] for i in (full.get("issues") or [])}
    pair = next((x for x in full.get("interference") or []
                 if {x["a"], x["b"]} == {fus["id"], wing["id"]}), {})
    step(7, "取消结构连接后完整校验报交叠（X_OVERLAP）",
         full.get("level") == "full" and "X_OVERLAP" in codes
         and pair.get("declared") == "none",
         f"命中 {sorted(codes)}；间距 {pair.get('min_distance_m')} m，"
         f"落在对方盒内 {pair.get('inside_points')} 点",
         {"method": full.get("method")})

    eng.call("model.addConnection", {"a": fus["id"], "b": wing["id"]})
    r = eng.call("check.run")
    full2 = _wait(eng, r["result"]["task_id"], 120)
    pair2 = next((x for x in full2.get("interference") or []
                  if {x["a"], x["b"]} == {fus["id"], wing["id"]}), {})
    codes2 = {i["code"] for i in (full2.get("issues") or [])}
    step(8, "重新声明连接后告警消失，但间距仍被记录（AC-11）",
         "X_OVERLAP" not in codes2 and pair2.get("declared") == "structural"
         and pair2.get("min_distance_m") is not None,
         f"已声明对仍记录间距 {pair2.get('min_distance_m')} m",
         {"pairs": len(full2.get("interference") or [])})

    step(9, "完整校验耗时 ≤5 s（PERF：5 部件标准构型）",
         full_cost <= 5.0, f"{full_cost:.2f} s（含几何构建与质量属性）")

    # AC-04：短舱移近机身到约 0.05 m，必须告警并给实测值
    eng.call("model.removeConnection", {"a": wing["id"], "b": pod["id"]})
    eng.call("model.setParam", {"id": pod["id"], "key": "y_pos", "value": 1.05})
    r = eng.call("check.run")
    near = _wait(eng, r["result"]["task_id"], 120)
    npair = next((x for x in near.get("interference") or []
                  if {x["a"], x["b"]} == {pod["id"], fus["id"]}), {})
    d_near = npair.get("min_distance_m")
    warned = any(i["code"] in ("X_SPACING", "X_OVERLAP") and pod["id"] in i["ids"]
                 for i in near.get("issues") or [])
    step(10, "AC-04：短舱移近至约 0.05 m 必须告警并给实测值（误差 ≤±0.02 m）",
         warned and d_near is not None and abs(d_near - 0.05) <= 0.02,
         f"实测 {d_near} m / 阈值 {npair.get('threshold_m')} m，告警 {warned}",
         {"uncertainty": npair.get("uncertainty_m")})

    eng.call("model.setParam", {"id": pod["id"], "key": "y_pos", "value": 3.20})
    eng.call("model.addConnection", {"a": wing["id"], "b": pod["id"]})
    r = eng.call("check.run")
    back = _wait(eng, r["result"]["task_id"], 120)
    back_ok = not any("X_SPACING" in i["code"] for i in (back.get("issues") or [])
                      if pod["id"] in i["ids"])
    step(11, "AC-04：恢复位置并声明连接后告警消失", back_ok,
         f"提示 {len(back.get('issues') or [])} 条，无短舱间距告警")

    # ---------------- B. 规则库 ----------------

    lib = load_library()
    step(12, "规则库加载：8 条规则、零体检问题、每条有依据",
         len(lib["rules"]) == 8 and not lib["problems"]
         and all(r.get("basis") and r.get("source") for r in lib["rules"]),
         f"{len(lib['rules'])} 条 / 问题 {len(lib['problems'])} 条")

    rules = lib["rules"]
    facts_bad = {"ar": 3.0, "taper_ratio": 0.95, "sweep_deg": 60.0,
                 "dihedral_deg": 20.0, "v_h": 2.0, "v_v": 0.2,
                 "pod_gap_ratio": 0.5, "closed_volume_deviation": 0.05}
    rows_bad = evaluate(rules, facts_bad)
    violated = {r["id"] for r in rows_bad if r["status"] == "violate"}
    listed = {r["id"] for r in rows_bad if r["status"] == "violate"
              and r["level_label"] in ("错误", "警告", "提示")}
    step(13, "规则判定：越界值全部判为“超出常用区间”且带级别标签",
         len(violated) >= 7 and listed == violated,
         f"越界 {sorted(violated)}")

    rows_off = evaluate(rules, facts_bad, {"R-AR": {"enabled": False}})
    ar = next(r for r in rows_off if r["id"] == "R-AR")
    step(14, "规则可整体关闭，关闭状态如实记录（FR-CHK-D3）",
         ar["status"] == "disabled" and ar["enabled"] is False,
         f"R-AR → {ar['status_label']}")

    rows_ov = evaluate(rules, {"ar": 13.0}, {"R-AR": {"max": 14.0}})
    ar2 = next(r for r in rows_ov if r["id"] == "R-AR")
    step(15, "用户覆盖阈值生效（AR 13 在放宽到 14 后不再越界）",
         ar2["status"] == "pass", f"判定 {ar2['status_label']}，阈值 {ar2['expected_text']}")

    bad_rule = {"id": "R-X", "name": "缺依据", "target": "ar", "type": "interval",
                "level": "warning", "min": 1, "max": 2}
    ok_bad, why = validate_rule(bad_rule)
    step(16, "缺依据的规则不加载（FR-CHK-D2）",
         (not ok_bad) and ("basis" in why or "source" in why), f"拒绝原因：{why}")

    # ---------------- C. 报告与过期 ----------------

    w = eng.call("check.writeReport", {})
    rep_path = (w.get("result") or {}).get("path")
    data = {}
    if rep_path and os.path.isfile(rep_path):
        with open(rep_path, encoding="utf-8") as f:
            data = json.load(f)
    need = ("schemaVersion", "modelHash", "method", "basic", "massAero",
            "interference", "rules", "assumptions")
    step(17, "check_report.json 落盘且字段齐全（FR-CHK-E2 / §7.3）",
         w["ok"] and all(k in data for k in need),
         f"{os.path.basename(rep_path or '')} {os.path.getsize(rep_path) if rep_path else 0} B，"
         f"method={data.get('method', {}).get('interference')}")

    # 哈希口径（DC-03）：只比参数内容。元数据、备注、结果变化不该让报告失效。
    from core.model.case import template_ga
    tcase = template_ga()
    h_a = snapshot_hash(tcase)
    tcase.updated_at = "2030-01-01T00:00:00"
    tcase.revision = 77
    tcase.results.append({"k": 1})
    if tcase.connections:
        tcase.connections[0]["note"] = "改备注不算改动"
    h_b = snapshot_hash(tcase)
    tcase.components[0].params["length"] = 9.9
    h_c = snapshot_hash(tcase)

    eng.call("model.setParam", {"id": wing["id"], "key": "span", "value": 12.0})
    w3 = eng.call("check.writeReport", {})
    w4 = eng.call("check.writeReport", {"force": True})
    step(18, "过期判定：哈希排除元数据/备注，真改动拦截且可 force 写出（FR-CHK-E3 / DC-03）",
         h_a == h_b and h_c != h_a
         and (not w3["ok"]) and w3["error"]["code"] == "E_STATE_CONFLICT" and w4["ok"],
         f"元数据不敏感={h_a == h_b}；参数敏感={h_c != h_a}；"
         f"改动后拦截={w3.get('error', {}).get('code')}；force 写出={w4['ok']}")

    # ---------------- D. 可选：内核 MassProp 对照 ----------------

    if include_kernel:
        eng.use_backend("openvsp")
        eng.new_case("M3 对照", "ga", os.path.join(tmp, "算例 对照"))
        r = eng.call("check.massprop")
        if not r["ok"]:
            step(19, "MassProp 对照（ACC-01 数值侧）", False,
                 f"调用失败：{r['error']['message']}")
        else:
            cmp = _wait(eng, r["result"]["task_id"], 180)
            items = {x["name"]: x for x in cmp.get("items") or []}
            ok_mass = abs(items["总质量"]["rel"]) <= 0.05
            ok_vol = abs(items["总体积"]["rel"]) <= 0.05
            step(19, "MassProp 对照：质量与体积偏差 ≤5%（ACC-01 数值侧）",
                 ok_mass and ok_vol,
                 f"质量 {items['总质量']['rel'] * 100:+.3f}% · "
                 f"体积 {items['总体积']['rel'] * 100:+.3f}%（判据 ≤5%）",
                 {"items": cmp.get("items"), "verdict": cmp.get("verdict")})
            ixx = items.get("绕重心 Ixx", {})
            step(20, "MassProp 对照：三向惯量偏差 ≤5%",
                 all(abs(items[k]["rel"]) <= 0.05
                     for k in ("绕重心 Ixx", "绕重心 Iyy", "绕重心 Izz")),
                 f"Ixx {ixx.get('rel', 0) * 100:+.2f}% · "
                 f"Iyy {items['绕重心 Iyy']['rel'] * 100:+.2f}% · "
                 f"Izz {items['绕重心 Izz']['rel'] * 100:+.2f}%（判据 ≤5%）")

    ok_all = all(x["ok"] for x in results)
    out = {"summary": {
        "total": len(results), "passed": sum(1 for x in results if x["ok"]),
        "conclusion": "通过" if ok_all else "存在失败项",
        "scope": "领域层算法 + 命令层 + 报告落盘；界面（校验面板、连接编辑）不在本脚本范围",
        "kernel": include_kernel,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, "steps": results}
    path = os.path.join(os.path.dirname(ROOT), "acceptance_m3_report.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\n结论：{out['summary']['passed']}/{out['summary']['total']} 通过 → "
          f"{out['summary']['conclusion']}\n报告：{path}")
    eng.shutdown()
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok_all else 1


def _wait(eng, task_id, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = eng.call("task.status", {"task_id": task_id})["result"]
        if st["state"] in ("succeeded", "failed", "canceled", "rejected"):
            if st["state"] != "succeeded":
                raise SystemExit(f"任务未成功：{st['state']} {st.get('error')}")
            return st.get("result") or {}
        time.sleep(0.02)
    raise SystemExit(f"任务超时：{task_id}")


def _has_numpy():
    try:
        import numpy  # noqa: F401
        return True
    except Exception:               # noqa: BLE001
        return False


if __name__ == "__main__":
    sys.exit(run_all("--kernel" in sys.argv))
