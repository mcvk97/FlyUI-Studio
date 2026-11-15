"""M2 参数化验收（15 步）。

覆盖 M2 的交付物：三类部件参数面板 + 实时重建 + 部件树 + 质量属性录入
（需求书 §10.3 M2 行），外加本轮一并落地的越界/穿模粗判、撤销重做、
复制、另存为与授权骨架。

运行：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    python tools/accept_m2.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.engine import Engine                      # noqa: E402
from core.model.case import (DEFAULT_MATERIAL, MATERIALS, PARAM_SPECS,  # noqa: E402
                             ROLE_LABELS)


def _by_role(state, role):
    return next(c for c in state["components"] if c["role"] == role)


def run_all():
    tmp = tempfile.mkdtemp(prefix="flyui-m2-")
    results = []

    def step(no, title, ok, detail="", evidence=None):
        results.append({"no": no, "title": title, "ok": bool(ok),
                        "detail": detail, "evidence": evidence or {}})
        print(f"  {'√' if ok else '×'} 第{no}步 {title}  {detail}")

    print("M2 参数化验收")
    eng = Engine(workdir=os.path.join(tmp, "work"), backend="analytic")
    case_dir = os.path.join(tmp, "算例 方案A")
    eng.new_case("M2 验收", "ga", case_dir)
    state = eng.call("model.state")["result"]
    fus = _by_role(state, "fuselage")
    wing = _by_role(state, "main_wing")
    pod = _by_role(state, "pod")

    # ---- 1 参数元信息完整（FR-MDL-04）
    gaps = []
    for role, specs in PARAM_SPECS.items():
        for s in specs:
            if not s.cn:
                gaps.append(f"{role}.{s.key} 缺中文名")
            if not s.desc:
                gaps.append(f"{role}.{s.key} 缺说明")
            if not s.impact:
                gaps.append(f"{role}.{s.key} 缺影响提示")
            if not s.group:
                gaps.append(f"{role}.{s.key} 缺分组")
            if s.is_choice:
                if not s.choices or s.default not in s.choices:
                    gaps.append(f"{role}.{s.key} 枚举候选/默认值不合法")
            else:
                if not (s.lo < s.hi):
                    gaps.append(f"{role}.{s.key} 区间非法")
                if not (s.lo <= s.default <= s.hi):
                    gaps.append(f"{role}.{s.key} 默认值越界")
            if not s.is_choice and s.unit == "" and not s.key.endswith("segments"):
                # 比例类参数确实无量纲，这里只标出"既无单位又非比例"的可疑项
                if s.key not in ("nose_ratio", "tail_ratio"):
                    gaps.append(f"{role}.{s.key} 疑似缺单位")
    total_params = sum(len(v) for v in PARAM_SPECS.values())
    step(1, "参数元信息无空缺（中文名/单位/范围/说明/影响/分组）",
         not gaps, f"{total_params} 个参数，缺口 {len(gaps)}", {"gaps": gaps[:6]})

    # ---- 2 三类部件参数都真的影响几何
    base = eng.build_sync()["task"]["result"]["stats"]
    # 「最大宽度」已删成内部常量（2026-11-07，实测改了整体几何不动），
    # 这里改验**逐截面宽度**：只改中段截面，包围盒/湿面积必须跟着变。
    fus_key = "sec2_width"
    fus_w0 = float(fus.get("params", {}).get(fus_key, 1.15))
    eng.call("model.setParam", {"id": fus["id"], "key": fus_key,
                                "value": round(fus_w0 * 1.6, 3)})
    fus_stats = eng.build_sync()["task"]["result"]["stats"]
    fus_effect = fus_stats["envelope"]["span"] > base["envelope"]["span"] or \
        fus_stats["wet_area_m2"] != base["wet_area_m2"]
    eng.call("model.setParam", {"id": fus["id"], "key": fus_key, "value": fus_w0})

    eng.call("model.setParam", {"id": wing["id"], "key": "sweep", "value": 15.0})
    wing_stats = eng.build_sync()["task"]["result"]["stats"]
    wing_effect = wing_stats["envelope"]["span"] != base["envelope"]["span"] or \
        abs(wing_stats["wet_area_m2"] - base["wet_area_m2"]) > 1e-6
    eng.call("model.setParam", {"id": wing["id"], "key": "sweep", "value": 3.0})

    eng.call("model.setParam", {"id": pod["id"], "key": "max_diameter", "value": 1.4})
    pod_stats = eng.build_sync()["task"]["result"]["stats"]
    pod_effect = abs(pod_stats["wet_area_m2"] - base["wet_area_m2"]) > 1e-6
    eng.call("model.setParam", {"id": pod["id"], "key": "max_diameter", "value": 0.85})
    step(2, "机身 / 翼面 / 短舱参数均改变几何",
         fus_effect and wing_effect and pod_effect,
         f"湿面积 基准{base['wet_area_m2']} 机身{fus_stats['wet_area_m2']} "
         f"机翼{wing_stats['wet_area_m2']} 短舱{pod_stats['wet_area_m2']}")

    # ---- 3 枚举参数（翼型）生效
    a = eng.build_sync()["task"]["result"]["mass"]["total_mass_kg"]
    r = eng.call("model.setParam", {"id": wing["id"], "key": "airfoil", "value": "NACA 4412"})
    b = eng.build_sync()["task"]["result"]["mass"]["total_mass_kg"]
    eng.call("model.setParam", {"id": wing["id"], "key": "airfoil", "value": "NACA 2412"})
    step(3, "翼型下拉可改且改变几何（弯度 2412→4412）",
         r["ok"] and abs(a - b) > 0.5, f"质量 {a:.1f} → {b:.1f} kg")

    # ---- 4 硬联动：机长变化带动位置参数
    before = {c["role"]: c["params"] for c in eng.call("model.state")["result"]["components"]}
    eng.call("model.setParam", {"id": fus["id"], "key": "length", "value": 10.0})
    after = {c["role"]: c["params"] for c in eng.call("model.state")["result"]["components"]}
    k = 10.0 / 8.5
    linked = {
        "wing_x": (before["main_wing"]["x_pos"], after["main_wing"]["x_pos"], 3.3 * k),
        # 2026-11-14：尾翼纵向定位由「力臂」改为绝对 x_pos，联动仍按比例
        "htail_x": (before["htail"]["x_pos"], after["htail"]["x_pos"],
                    before["htail"]["x_pos"] * k),
        "pod_x": (before["pod"]["x_pos"], after["pod"]["x_pos"], 3.0 * k),
    }
    link_ok = all(abs(hi - want) < 0.01 for _lo, hi, want in linked.values())
    step(4, "硬联动：改机长 → 机翼/尾翼/短舱纵向位置按比例跟随", link_ok,
         "、".join(f"{n} {lo}→{hi:.2f}" for n, (lo, hi, _w) in linked.items()),
         {"ratio": round(k, 4)})

    # ---- 5 联动可撤销
    eng.call("edit.undo")
    back = {c["role"]: c["params"] for c in eng.call("model.state")["result"]["components"]}
    step(5, "撤销恢复到联动前", abs(back["main_wing"]["x_pos"] - 3.3) < 1e-6
         and abs(back["fuselage"]["length"] - 8.5) < 1e-6,
         f"机长 {back['fuselage']['length']} 机翼 {back['main_wing']['x_pos']}")
    eng.call("edit.redo")

    # ---- 6 数值越界拦截
    bad = eng.call("model.setParam", {"id": wing["id"], "key": "span", "value": -5})
    step(6, "参数越界就地拦截（E_PARAM_RANGE）",
         (not bad["ok"]) and bad["error"]["code"] == "E_PARAM_RANGE",
         bad.get("error", {}).get("message", "")[:40])

    # ---- 7 组合越界：短舱装到翼展外
    eng.call("model.setParam", {"id": pod["id"], "key": "y_pos", "value": 8.0})
    res7 = eng.build_sync()["task"]["result"]["interference"]
    codes7 = {i["code"] for i in res7["issues"]}
    eng.call("model.setParam", {"id": pod["id"], "key": "y_pos", "value": 3.2})
    step(7, "组合越界提示（短舱超出翼尖 X_POD_OUTSIDE）",
         "X_POD_OUTSIDE" in codes7, f"命中 {sorted(codes7)}")

    # ---- 8 穿模粗判与结构连接白名单
    fresh = eng.call("model.state")["result"]
    wing_id, fus_id = _by_role(fresh, "main_wing")["id"], _by_role(fresh, "fuselage")["id"]
    eng.call("model.removeConnection", {"a": fus_id, "b": wing_id})
    holes = eng.build_sync()["task"]["result"]["interference"]
    has_overlap = any(i["code"] == "X_OVERLAP" for i in holes["issues"])
    eng.call("model.addConnection", {"a": fus_id, "b": wing_id})
    quiet = eng.build_sync()["task"]["result"]["interference"]
    still = any(i["code"] == "X_OVERLAP" for i in quiet["issues"])
    step(8, "穿模粗判：取消连接即报重叠，重新声明后消失",
         has_overlap and not still,
         f"取消后 {len(holes['issues'])} 条 / 声明后 {len(quiet['issues'])} 条",
         {"method": quiet.get("method")})

    # ---- 9 质量属性：默认密度标识 + 材料/密度改变质量与重心
    m = eng.build_sync()["task"]["result"]["mass"]
    defaulted = m["based_on_default_density"] is True
    cg0 = m["cg"][0]
    mass0 = m["total_mass_kg"]
    eng.call("model.setMass", {"id": fus["id"], "material": "钢"})
    m2 = eng.build_sync()["task"]["result"]["mass"]
    cg1, mass1 = m2["cg"][0], m2["total_mass_kg"]
    step(9, "质量属性：未填标默认；改材料后质量与重心变化",
         defaulted and mass1 > mass0 and abs(cg1 - cg0) > 1e-4,
         f"{mass0:.0f} → {mass1:.0f} kg，重心 X {cg0:.2f} → {cg1:.2f} m",
         {"inertia": m2["inertia"]})

    # ---- 10 质量守恒与惯量合理性
    parts_sum = sum(c["mass_kg"] for c in m2["components"])
    inertia_ok = all(v > 0 for v in m2["inertia"].values())
    step(10, "总质量等于各部件之和，惯量为正",
         abs(parts_sum - m2["total_mass_kg"]) < 0.01 and inertia_ok,
         f"Σ部件 {parts_sum:.2f} kg，Ixx={m2['inertia']['Ixx']:.0f}")

    # ---- 11 单位面积质量口径
    wing_id = _by_role(eng.call("model.state")["result"], "main_wing")["id"]
    eng.call("model.setMass", {"id": wing_id, "mass_mode": "areal", "areal_mass": 20.0})
    m3 = eng.build_sync()["task"]["result"]["mass"]
    wrow = next(c for c in m3["components"] if c["id"] == wing_id)
    expect = wrow["area_m2"] * 20.0
    step(11, "单位面积质量口径：质量 = 湿面积 × 面质量",
         abs(wrow["mass_kg"] - expect) / max(expect, 1e-6) < 0.01,
         f"面积 {wrow['area_m2']:.2f} m² × 20 = {expect:.1f}，实得 {wrow['mass_kg']:.1f} kg")
    eng.call("model.setMass", {"id": wing_id, "mass_mode": "volume", "clear_areal": True})

    # ---- 12 撤销/重做深度与顺序
    start_span = _by_role(eng.call("model.state")["result"], "main_wing")["params"]["span"]
    seq = [11.5, 12.0, 12.5, 13.0, 13.5]
    for v in seq:
        eng.call("model.setParam", {"id": wing_id, "key": "span", "value": v})
    for _ in seq:
        eng.call("edit.undo")
    undo_span = _by_role(eng.call("model.state")["result"], "main_wing")["params"]["span"]
    for _ in seq:
        eng.call("edit.redo")
    redo_span = _by_role(eng.call("model.state")["result"], "main_wing")["params"]["span"]
    depth = eng.call("edit.state")["result"]
    step(12, f"撤销/重做 {len(seq)} 步且顺序正确",
         abs(undo_span - start_span) < 1e-6 and abs(redo_span - seq[-1]) < 1e-6,
         f"{start_span} →(改5次)→ 撤销回 {undo_span} → 重做到 {redo_span}",
         {"undo_depth": depth.get("undo_depth")})

    # ---- 13 复制部件参数独立
    src_before = _by_role(eng.call("model.state")["result"], "pod")["params"]["length"]
    pod2 = eng.call("model.duplicate", {"id": pod["id"]})["result"]["id"]
    eng.call("model.setParam", {"id": pod2, "key": "length", "value": 4.0})
    src_len = _by_role(eng.call("model.state")["result"], "pod")["params"]["length"]
    new_len = next(c["params"]["length"] for c in eng.call("model.state")["result"]["components"]
                   if c["id"] == pod2)
    step(13, "复制部件参数独立（改副本原件不变）",
         abs(src_len - src_before) < 1e-6 and abs(new_len - 4.0) < 1e-6,
         f"原件 {src_before} → {src_len}，副本 {new_len}")

    # ---- 14 另存为：目录结构 + 产物复制
    dst = os.path.join(tmp, "另存 方案B")
    os.makedirs(os.path.join(case_dir, "CAD"), exist_ok=True)
    with open(os.path.join(case_dir, "CAD", "probe.txt"), "w", encoding="utf-8") as f:
        f.write("x")
    sa = eng.call("case.saveAs", {"path": dst})
    dirs_ok = all(os.path.isdir(os.path.join(dst, d)) for d in ("CAD", "Check", "Report", "log"))
    copied_ok = os.path.exists(os.path.join(dst, "CAD", "probe.txt"))
    json_ok = os.path.exists(os.path.join(dst, "case.json"))
    step(14, "另存为：建目录结构并复制已有产物", sa["ok"] and dirs_ok and copied_ok and json_ok,
         f"复制 {sa['result'].get('copied', 0)} 个文件")

    # ---- 15 授权三态与判定唯一性
    lic_dir = os.path.join(tmp, "lic")
    os.makedirs(lic_dir, exist_ok=True)
    lic_path = os.path.join(lic_dir, "license.json")
    with open(lic_path, "w", encoding="utf-8") as f:
        json.dump({"payload": {"customer_id": "A", "expires": "2020-01-01",
                               "features": ["model_edit"]}, "signature": "x"}, f)
    eng_ro = Engine(workdir=os.path.join(tmp, "w-ro"), license_path=lic_path)
    eng_ro.new_case("只读", "ga")
    ro_state = eng_ro.license_state()
    denied = eng_ro.call("model.setParam",
                         {"id": _by_role(eng_ro.call("model.state")["result"],
                                         "main_wing")["id"],
                          "key": "span", "value": 12.0})
    readable = eng_ro.call("case.info")["ok"] and eng_ro.call("model.state")["ok"]
    eng_no = Engine(workdir=os.path.join(tmp, "w-no"), license_path=os.path.join(lic_dir, "none.json"))
    eng_no.new_case("无许可", "ga")
    allowed = eng_no.call("model.setParam",
                          {"id": _by_role(eng_no.call("model.state")["result"],
                                          "main_wing")["id"],
                           "key": "span", "value": 12.0})["ok"]
    # 代码走查：core / infra 不含授权判定；业务命令不含 if license
    offenders = []
    for base in ("core", "infra", os.path.join("app", "commands")):
        for dirpath, _dirs, files in os.walk(os.path.join(ROOT, base)):
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                fp = os.path.join(dirpath, fn)
                if os.path.abspath(fp) == os.path.abspath(__file__):
                    continue
                txt = open(fp, encoding="utf-8").read()
                if re.search(r"if\s+.*licen[cs]e", txt, re.I):
                    offenders.append(os.path.relpath(fp, ROOT))
    step(15, "授权：过期转只读并拦截编辑，数据仍可读；无许可全功能；判定只在分发器",
         ro_state.status == "readonly" and (not denied["ok"]) and readable
         and allowed and not offenders,
         f"只读态拦截 {denied.get('error', {}).get('code')}，越界文件 {offenders or '无'}",
         {"ro": ro_state.status, "no_license_allowed": allowed})

    # ---- 16 父子级：设父级 / 子件跟随 / 成环拒绝 / 同级独立
    state = eng.call("model.state")["result"]
    wing_id = next(c for c in state["components"] if c["role"] == "main_wing")["id"]
    fus_id = next(c for c in state["components"] if c["role"] == "fuselage")["id"]
    wing_x0 = next(c for c in state["components"] if c["id"] == wing_id)["params"]["x_pos"]
    kid = eng.call("model.add", {"role": "pod", "parent": wing_id})["result"]["id"]
    state = eng.call("model.state")["result"]
    kid0 = next(c for c in state["components"] if c["id"] == kid)
    # 同级部件（主翼与平尾）互不相关：平尾必须没有父件、也没有相对位置
    htail = next(c for c in state["components"] if c["role"] == "htail")
    wing = next(c for c in state["components"] if c["id"] == wing_id)
    siblings_free = (htail["parent"] != wing_id) and wing["parent"] != htail["id"]
    rel_ok = kid0["rel_pos"] is not None
    # 父件前移 1 m → 子件跟随，且相对位置不变
    eng.call("model.setParam", {"id": wing_id, "key": "x_pos", "value": wing_x0 + 1.0})
    state = eng.call("model.state")["result"]
    kid1 = next(c for c in state["components"] if c["id"] == kid)
    follow = abs(kid1["params"]["x_pos"] - (kid0["params"]["x_pos"] + 1.0)) < 1e-6
    rel_keep = kid1["rel_pos"] == kid0["rel_pos"]
    # 成环必须被拒
    cyc = eng.call("model.setParent", {"id": wing_id, "parent": kid})
    # 解除父级
    eng.call("model.setParent", {"id": kid, "parent": ""})
    state = eng.call("model.state")["result"]
    detached = next(c for c in state["components"] if c["id"] == kid)["rel_pos"] is None
    step(16, "父子级：设父级/子件跟随/相对位置保持/成环拒绝/同级相互独立",
         siblings_free and rel_ok and follow and rel_keep
         and (not cyc["ok"]) and detached,
         f"子件 x {kid0['params']['x_pos']}→{kid1['params']['x_pos']}，"
         f"相对 {kid0['rel_pos']}，成环拒绝={not cyc['ok']}",
         {"rel": kid0["rel_pos"], "siblings_free": siblings_free,
          "cycle": cyc.get("error", {}).get("code")})

    ok_all = all(x["ok"] for x in results)
    out = {"summary": {
        "total": len(results), "passed": sum(1 for x in results if x["ok"]),
        "conclusion": "通过" if ok_all else "存在失败项",
        "note": "界面交互（分组折叠、3D 标红、参数面板聚焦提示）不在此脚本判定范围，"
                "见 docs/M2_参数化_20261104.md 的界面复验记录",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, "steps": results}
    path = os.path.join(os.path.dirname(ROOT), "acceptance_m2_report.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\n结论：{out['summary']['passed']}/{out['summary']['total']} 通过 → "
          f"{out['summary']['conclusion']}\n报告：{path}")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(run_all())
