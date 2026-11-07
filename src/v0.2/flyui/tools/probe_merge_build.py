"""合并构建可行性验证：整机建一次 → 分件导出，替代逐件建模。

## 为什么必须先验

现在 worker.do_build 的流程是：
    整机建一次（拿 CompGeom / MassProp）
    → 清场 → 逐件单独建一次 + 导出 STL   ← 5 个件就是 5 次额外建模

合并构建想改成：
    整机建一次 → 逐件导出 STL（不再单独建模）

但这有一个硬风险：**逐件单独建模时，每个件的坐标原点不同**（机身以自己
的原点建、机翼以自己的原点建）。合并后整机模型里所有件共用一套坐标，
导出的分件网格坐标基准就变了——视图里部件会错位。

所以必须验：
1. 合并后分件导出的网格，与现在逐件建模导出的网格，包围盒是否一致；
2. 分件导出时 Sym（镜像）怎么处理：主翼在整机模型里是镜像的，
   单独导出时会不会带上一半镜像。

## 用法

    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_merge_build.py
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

sys.path.insert(0, os.path.join(ROOT, "infra", "kernel"))


def _boot():
    for p in (os.path.join(OPENVSP_PY, "openvsp"),
              os.path.join(OPENVSP_PY, "openvsp_config")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp
    return vsp


def main():
    import worker as W
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-merge-")
    os.chdir(tmp)

    comps = [
        {"id": "c0", "role": "fuselage", "name": "机身",
         "params": {"length": 8.5, "max_width": 1.15, "max_height": 1.55,
                    "nose_ratio": 0.18, "tail_ratio": 0.30,
                    "xsec_shape": "椭圆"}},
        {"id": "c1", "role": "main_wing", "name": "主翼",
         "params": {"span": 11.0, "root_chord": 1.6, "tip_chord": 0.9,
                    "sweep": 3.0, "dihedral": 5.0, "twist": 0.0,
                    "incidence": 2.0, "airfoil": "NACA 2412",
                    "x_pos": 3.3, "z_pos": -0.35}},
        {"id": "c2", "role": "pod", "name": "右短舱",
         "params": {"length": 1.8, "max_diameter": 0.85,
                    "x_pos": 3.0, "y_pos": -3.2, "z_pos": -0.15}},
    ]

    # ---------- 旧路径：逐件单独建模 ----------
    old = {}
    for c in comps:
        hits = {}
        m = W.mesh_for(vsp, c["role"], c["params"], tmp, hits)
        old[c["role"]] = {"bbox": m["bbox"] if m else None,
                          "tris": m["tri_count"] if m else 0,
                          "points": m["point_count"] if m else 0}

    # ---------- 新路径：整机建一次，逐件导出 ----------
    vsp.ClearVSPModel()
    ref = {}
    for c in comps:
        if c["role"] == "main_wing":
            ref["wing_ac"] = W._wing_ac(c["params"])
    built = []
    for i, c in enumerate(comps):
        hits = {}
        g = W.BUILDERS[c["role"]](vsp, c["params"], hits, ref)
        W._tag_geom(vsp, g, len(built), c["role"])
        built.append((c, g))
    vsp.Update()

    # 逐件导出：把目标件设为 user set，只导出它
    # 注意比较要用 geom id 字符串，不能用 `other_g == g`：
    # geom id 是字符串对象，`==` 比的是值，但 vsp 返回的对象在循环里
    # 可能不是同一实例，用 `is` 判定会全错。
    new = {}
    for c, g in built:
        for other_c, other_g in built:
            vsp.SetSetFlag(other_g, vsp.SET_FIRST_USER, str(other_g) == str(g))
        vsp.Update()
        stl = os.path.join(tmp, "merge_%s.stl" % c["role"])
        try:
            vsp.ExportFile(stl, vsp.SET_FIRST_USER, vsp.EXPORT_STL)
        except Exception as e:      # noqa: BLE001
            new[c["role"]] = {"error": "ExportFile 失败：%s" % e}
            continue
        if not os.path.exists(stl):
            new[c["role"]] = {"error": "未生成 STL"}
            continue
        pts, tris = W.parse_stl(stl)
        new[c["role"]] = {"bbox": W.bbox_of(pts), "tris": len(tris) // 3,
                          "points": len(pts) // 3}
        os.remove(stl)

    # ---------- 对比 ----------
    print("逐件单独建模 vs 整机合并后分件导出")
    print("%-10s %-34s %-34s %s" % ("部件", "旧(单独建模)", "新(合并导出)", "一致"))
    for role in ("fuselage", "main_wing", "pod"):
        o, n = old.get(role) or {}, new.get(role) or {}
        if "error" in n:
            print("%-10s %-34s %-34s ✗ %s" % (role, o.get("bbox"), "-", n["error"]))
            continue
        same = (o.get("bbox") == n.get("bbox"))
        print("%-10s %-34s %-34s %s" % (
            role,
            "%s tris=%s" % (o.get("bbox"), o.get("tris")),
            "%s tris=%s" % (n.get("bbox"), n.get("tris")),
            "✓" if same else "✗ 不一致"))

    out = os.path.join(ROOT, "tools", "probe_merge_result.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"old": old, "new": new}, f, ensure_ascii=False, indent=2)
    print("\n结果已写入", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
