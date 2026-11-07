"""逐段/逐站位编辑的端到端验证（开发用）。

界面上的每一个控件都必须真的改到几何，否则就是"看起来能改、实际没反应"。
本脚本直接调内核构建函数，量 STL 的实际尺寸来判定：

1. **逐站位形状**：第 2 站位改成圆角矩形 → 该处截面应变方（其余不变）
2. **逐站位尺寸**：每站位不同宽度 → 按 X 位置量出来的宽度要对得上
3. **逐站位站位**：改了站位 → 截面实际位置跟着动
4. **逐站位偏心**（zoff，此前是空转参数）→ 截面实际 Z 位置跟着动
5. **逐段翼型**：第 2 段换厚翼型 → 该段厚度变（其余段不变）
6. **增删站位**：站位数变化 → 截面数对得上，且已有站位的编号含义不漂

用法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\verify_section_edit.py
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

results = []


def check(title, ok, detail=""):
    results.append((title, bool(ok), detail))
    print(f"  {'√' if ok else '×'} {title}  {detail}")


def _boot():
    for p in (os.path.join(OPENVSP_PY, "openvsp"),
              os.path.join(OPENVSP_PY, "openvsp_config")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp
    return vsp


def _stl_verts(vsp, path):
    if os.path.exists(path):
        os.remove(path)
    vsp.ExportFile(path, vsp.SET_ALL, vsp.EXPORT_STL)
    pts = []
    for line in open(path, encoding="utf-8", errors="ignore"):
        parts = line.split()
        if len(parts) == 4 and parts[0] == "vertex":
            try:
                pts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError:
                pass
    return pts


def _slice_at_x(pts, x_target, tol):
    """取 x≈x_target 附近的截面点，算出 y 跨度（宽度）与 z 跨度（高度）。

    取的是**带宽**的最大跨度：机身表面在两站位之间是插值过渡的，
    站位正上方的宽度才是设定值，所以要取该 x 附近的极值。
    """
    band = [p for p in pts if abs(p[0] - x_target) <= tol]
    if not band:
        return None
    ys = [p[1] for p in band]
    zs = [p[2] for p in band]
    return (max(ys) - min(ys), max(zs) - min(zs),
            (max(zs) + min(zs)) / 2.0)


def _station_x(vsp, g, sid, i):
    try:
        return float(vsp.GetParmVal(
            vsp.GetXSecParm(vsp.GetXSec(sid, i), "XLocPercent")))
    except Exception:       # noqa: BLE001
        return None


def _station_x_world(vsp, g, sid, i, length):
    """站位在**世界坐标**里的 X（机身沿 X 放样，XLocPercent × 长度）。"""
    pct = _station_x(vsp, g, sid, i)
    return None if pct is None else pct * length


def _build_fuselage(vsp, params):
    from infra.kernel.worker import build_fuselage
    hits = {}
    g = build_fuselage(vsp, params, hits)
    vsp.Update()
    return g, hits


def _clear(vsp):
    """清场。

    **每个用例前必须清**：ExportFile(SET_ALL) 导出的是模型里的**全部**几何，
    不清场的话前一个用例的机身还在 STL 里，量出来的宽度/高度是几台机身的
    并集——测出来的数全是假的（第一版就栽在这：宽 1.0 量出 1.15，
    1.15 正是另一个用例的 max_width）。
    """
    vsp.ClearVSPModel()


def t1_per_station_shape(vsp, tmp):
    """逐站位形状：只改第 2 站位，其余站位形状不变。"""
    print("\n[1] 逐站位形状")
    params = {"length": 8.5, "max_width": 1.15, "max_height": 1.55,
              "sec_count": 3, "xsec_shape": "椭圆",
              "sec1_width": 1.15, "sec1_height": 1.55,
              "sec2_width": 1.15, "sec2_height": 1.55,
              "sec3_width": 1.15, "sec3_height": 1.55,
              "sec1_xloc": 0.25, "sec2_xloc": 0.5, "sec3_xloc": 0.75,
              "sec2_shape": "圆角矩形",
              "sec_touched": ["sec1_width", "sec1_height", "sec2_width",
                              "sec2_height", "sec3_width", "sec3_height",
                              "sec1_xloc", "sec2_xloc", "sec3_xloc",
                              "sec2_shape"]}
    _clear(vsp)
    g, hits = _build_fuselage(vsp, params)
    sid = vsp.GetXSecSurf(g, 0)
    shapes = [vsp.GetXSecShape(vsp.GetXSec(sid, i))
              for i in range(vsp.GetNumXSec(sid))]
    # 椭圆=2，圆角矩形=4
    check("第2站位形状已改（圆角矩形）", shapes[2] == 4, f"shapes={shapes}")
    check("其他站位形状未受影响", shapes[1] == 2 and shapes[3] == 2,
          f"shapes={shapes}")
    check("命中记录含逐站位形状", hits.get("xsec_shape") is not False,
          f"hits.xsec_shape={hits.get('xsec_shape')}")


def t2_per_station_size(vsp, tmp):
    """逐站位尺寸：每站位不同宽度，在**各自的站位位置**量出来要对得上。"""
    print("\n[2] 逐站位尺寸")
    widths = [1.0, 2.0, 3.0]
    params = {"length": 8.5, "max_width": 1.15, "max_height": 1.55,
              "sec_count": 3, "xsec_shape": "椭圆",
              "sec1_xloc": 0.25, "sec2_xloc": 0.5, "sec3_xloc": 0.75,
              "sec_touched": []}
    for i, w in enumerate(widths, 1):
        params["sec%d_width" % i] = w
        params["sec%d_height" % i] = w
        params["sec_touched"] += ["sec%d_width" % i, "sec%d_height" % i]
    _clear(vsp)
    g, hits = _build_fuselage(vsp, params)
    sid = vsp.GetXSecSurf(g, 0)
    pts = _stl_verts(vsp, os.path.join(tmp, "t2.stl"))
    measured = []
    for i in range(1, 4):
        wx = _station_x_world(vsp, g, sid, i, 8.5)
        s = _slice_at_x(pts, wx, 0.01) if wx is not None else None
        measured.append(None if s is None else round(s[0], 3))
    ok = all(m is not None and abs(m - w) < 0.05
             for m, w in zip(measured, widths))
    check("各站位宽度与设定一致", ok, f"measured={measured} want={widths}")


def t3_per_station_xloc(vsp, tmp):
    """逐站位站位：改了站位，截面实际位置要跟着动。"""
    print("\n[3] 逐站位站位（位置占比）")
    locs = [0.2, 0.45, 0.8]
    params = {"length": 8.5, "max_width": 1.15, "max_height": 1.55,
              "sec_count": 3, "xsec_shape": "椭圆",
              "sec1_width": 1.15, "sec1_height": 1.55,
              "sec2_width": 1.15, "sec2_height": 1.55,
              "sec3_width": 1.15, "sec3_height": 1.55,
              "sec_touched": []}
    for i, lv in enumerate(locs, 1):
        params["sec%d_xloc" % i] = lv
        params["sec_touched"] += ["sec%d_xloc" % i]
    _clear(vsp)
    g, hits = _build_fuselage(vsp, params)
    sid = vsp.GetXSecSurf(g, 0)
    got = [_station_x(vsp, g, sid, i) for i in (1, 2, 3)]
    ok = all(a is not None and abs(a - b) < 1e-3 for a, b in zip(got, locs))
    check("站位与设定一致", ok, f"got={got} want={locs}")


def t4_per_station_zoff(vsp, tmp):
    """逐站位偏心 zoff：此前是空转参数，现在必须真的动。"""
    print("\n[4] 逐站位垂向偏心（此前是空转参数）")
    base = {"length": 8.5, "max_width": 1.15, "max_height": 1.55,
            "sec_count": 3, "xsec_shape": "椭圆",
            "sec1_width": 1.15, "sec1_height": 1.55,
            "sec2_width": 1.15, "sec2_height": 1.55,
            "sec3_width": 1.15, "sec3_height": 1.55,
            "sec1_xloc": 0.25, "sec2_xloc": 0.5, "sec3_xloc": 0.75,
            "sec_touched": ["sec1_width", "sec1_height", "sec2_width",
                            "sec2_height", "sec3_width", "sec3_height",
                            "sec1_xloc", "sec2_xloc", "sec3_xloc"]}
    _clear(vsp)
    g0, _ = _build_fuselage(vsp, dict(base))
    pts0 = _stl_verts(vsp, os.path.join(tmp, "t4a.stl"))
    z0 = _slice_at_x(pts0, 8.5 * 0.5, 0.02)

    p1 = dict(base)
    p1["sec2_zoff"] = 1.0
    p1["sec_touched"] = list(base["sec_touched"]) + ["sec2_zoff"]
    _clear(vsp)
    g1, hits = _build_fuselage(vsp, p1)
    pts1 = _stl_verts(vsp, os.path.join(tmp, "t4b.stl"))
    z1 = _slice_at_x(pts1, 8.5 * 0.5, 0.02)

    moved = (z0 is not None and z1 is not None
             and abs(z1[2] - z0[2]) > 0.2)
    check("第2站位抬高 1 m 后 Z 位置确实变了", moved,
          f"z_center {z0[2] if z0 else None} -> {z1[2] if z1 else None}")
    check("内核记录命中 zoff", hits.get("zoff") is True, f"hits.zoff={hits.get('zoff')}")
    # 其它站位不应受影响
    z0b = _slice_at_x(pts0, 8.5 * 0.25, 0.02)
    z1b = _slice_at_x(pts1, 8.5 * 0.25, 0.02)
    check("未改偏心的站位不受影响",
          z0b is not None and z1b is not None and abs(z1b[2] - z0b[2]) < 0.05,
          f"{z0b[2] if z0b else None} -> {z1b[2] if z1b else None}")


def _local_ratio(pts, y_target, half_width):
    """在展向某位置量"厚度/弦长"比。

    翼面是**连续放样**的：相邻两段共用交界处的那个站位，
    所以改第 2 段的翼型，第 1 段靠交界那一侧的过渡也会跟着变——
    这是内核放样模型决定的，不是映射错误。
    因此不能用"整段厚度都不变"来判定隔离性，要看**各站位处**的
    厚度/弦长比：只有被指定的那个站位变了。
    """
    band = [p for p in pts if abs(abs(p[1]) - y_target) <= half_width]
    if not band:
        return None
    zs = [p[2] for p in band]
    xs = [p[0] for p in band]
    chord = max(xs) - min(xs)
    if chord <= 1e-6:
        return None
    return (max(zs) - min(zs)) / chord


def t5_per_segment_airfoil(vsp, tmp):
    """逐段翼型：第 2 段换厚翼型 → 该段的**站位处**厚度弦长比变了，
    根部站位的不变。

    注意：NACA 2412 与 4412 的**相对厚度都是 12%**，只有弯度不同，
    用它们比厚度是比不出来的。这里用 NACA 2415（15% 厚）对比 NACA 2412（12%）。
    """
    print("\n[5] 逐段翼型")
    from infra.kernel.worker import build_wing
    params = {"span": 11.0, "root_chord": 1.6, "tip_chord": 0.9,
              "sweep": 3.0, "dihedral": 5.0, "twist": 0.0, "airfoil": "NACA 2412",
              "x_pos": 3.3, "z_pos": -0.35, "sec_count": 2,
              "sec1_span": 2.75, "sec2_span": 2.75,
              "sec1_root_chord": 1.6, "sec2_root_chord": 1.6,
              "sec1_tip_chord": 1.25, "sec2_tip_chord": 0.9,
              "sec1_sweep": 3.0, "sec2_sweep": 3.0,
              "sec1_dihedral": 5.0, "sec2_dihedral": 5.0,
              "sec1_twist": 0.0, "sec2_twist": 0.0,
              "sec_touched": ["sec1_span", "sec2_span", "sec1_root_chord",
                              "sec2_root_chord", "sec1_tip_chord",
                              "sec2_tip_chord", "sec1_sweep", "sec2_sweep",
                              "sec1_dihedral", "sec2_dihedral", "sec1_twist",
                              "sec2_twist"]}

    def station_ratios(p, tag):
        _clear(vsp)
        hits = {}
        g = build_wing(vsp, p, hits)
        vsp.Update()
        pts = _stl_verts(vsp, os.path.join(tmp, tag + ".stl"))
        ys = [abs(pp[1]) for pp in pts]
        y_max = max(ys)
        # 站位：根 y=0，交界 y=y_max/2，梢 y=y_max
        return ([_local_ratio(pts, y, 0.05 * y_max) for y in
                 (0.0, y_max / 2.0, y_max)], hits, y_max)

    base_r, _, y_max = station_ratios(dict(params), "t5a")
    p1 = dict(params)
    p1["sec2_airfoil"] = "NACA 2415"
    p1["sec_touched"] = list(params["sec_touched"]) + ["sec2_airfoil"]
    thick_r, hits, _ = station_ratios(p1, "t5b")

    check("第2段翼型已命中", hits.get("segment_airfoil") == [2],
          f"hits.segment_airfoil={hits.get('segment_airfoil')}")
    # 交界站位（= 第2段的翼型所在处）厚度弦长比 12% → 15%
    mid_changed = (base_r[1] is not None and thick_r[1] is not None
                   and abs(thick_r[1] - 0.15) < 0.02)
    check("交界站位厚度弦长比变成 15%（第2段翼型）", mid_changed,
          f"base={base_r[1]} thick={thick_r[1]}")
    # 根部站位仍应是 12%
    root_same = (base_r[0] is not None and thick_r[0] is not None
                 and abs(thick_r[0] - 0.12) < 0.01)
    check("根部站位仍是 12%（未被带偏）", root_same,
          f"base={base_r[0]} thick={thick_r[0]}")


def t6_add_remove_station(vsp, tmp):
    """增删站位：截面数对得上，且已有站位的编号含义不漂。"""
    print("\n[6] 增删站位")
    common = {"length": 8.5, "max_width": 1.15, "max_height": 1.55,
              "xsec_shape": "椭圆", "sec1_width": 1.0, "sec1_height": 1.2,
              "sec2_width": 2.0, "sec2_height": 2.4,
              "sec3_width": 3.0, "sec3_height": 3.6,
              "sec1_xloc": 0.25, "sec2_xloc": 0.5, "sec3_xloc": 0.75,
              "sec_touched": ["sec1_width", "sec1_height", "sec2_width",
                              "sec2_height", "sec3_width", "sec3_height",
                              "sec1_xloc", "sec2_xloc", "sec3_xloc"]}
    _clear(vsp)
    p3 = dict(common, sec_count=3)
    g3, _ = _build_fuselage(vsp, p3)
    sid = vsp.GetXSecSurf(g3, 0)
    n3 = vsp.GetNumXSec(sid)
    check("3 站位 → 5 个截面（首尾各一个尖头）", n3 == 5, f"n={n3}")
    locs3 = [_station_x(vsp, g3, sid, i) for i in (1, 2, 3)]

    _clear(vsp)
    p4 = dict(common, sec_count=4)
    p4["sec4_width"] = 4.0
    p4["sec4_height"] = 4.8
    p4["sec4_xloc"] = 0.875
    g4, _ = _build_fuselage(vsp, p4)
    sid4 = vsp.GetXSecSurf(g4, 0)
    n4 = vsp.GetNumXSec(sid4)
    check("4 站位 → 6 个截面", n4 == 6, f"n={n4}")
    locs4 = [_station_x(vsp, g4, sid4, i) for i in (1, 2, 3, 4)]
    check("加站位后原有 3 个站位的位置不变",
          all(abs(a - b) < 1e-6 for a, b in zip(locs4[:3], locs3)),
          f"{locs3} -> {locs4[:3]}")

    _clear(vsp)
    p2 = dict(common, sec_count=2)
    g2, _ = _build_fuselage(vsp, p2)
    n2 = vsp.GetNumXSec(vsp.GetXSecSurf(g2, 0))
    check("2 站位 → 4 个截面", n2 == 4, f"n={n2}")


def main():
    vsp = _boot()
    tmp = tempfile.mkdtemp(prefix="flyui-verify-sec-")
    os.chdir(tmp)
    print("OpenVSP", vsp.GetVSPVersion())
    t1_per_station_shape(vsp, tmp)
    t2_per_station_size(vsp, tmp)
    t3_per_station_xloc(vsp, tmp)
    t4_per_station_zoff(vsp, tmp)
    t5_per_segment_airfoil(vsp, tmp)
    t6_add_remove_station(vsp, tmp)
    bad = [r for r in results if not r[1]]
    print("\n==== 结论：%d 项，%d 项失败 ====" % (len(results), len(bad)))
    for title, _ok, detail in bad:
        print("  ×", title, detail)
    path = os.path.join(ROOT, "tools", "verify_section_edit_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"title": t, "ok": o, "detail": d} for t, o, d in results],
                  f, ensure_ascii=False, indent=1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
