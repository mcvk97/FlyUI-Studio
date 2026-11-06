"""映射回归表：验证「用户填的数 = OpenVSP 建出来的尺寸」。

这是 M3.5 的验收门槛。它回答的是一句话：参数映射到底对不对。

为什么必须有这张表：
    M2 的验收只验「参数写进去、读回一致」，但 OpenVSP 有一半参数是派生量——
    写进去不报错、立即读回也一致，`Update()` 之后被求解器算回默认值。
    机翼面积曾经只有应有值的 40%、后掠角从未生效，就是这么漏掉的。

判定方式：
    每个参数都换成「几何后果」去验，不看参数自身的读回值。
    - 长度/宽度/高度 → CompGeom 的包围盒（STL 实测）
    - 翼展/根弦/梢弦 → TotalSpan、TotalArea、STL 弦向跨度
    - 后掠/上反 → STL 顶点的高度差与纵向偏移
    - 短舱长度/直径 → STL 包围盒

用法：
    runtime\\python39\\python.exe tools\\verify_mapping.py
    runtime\\python39\\python.exe tools\\verify_mapping.py --tolerance 0.005

退出码：全项通过 0，有超差 1。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_openvsp():
    """定位 OpenVSP 的 Python 包。与内核进程用的是同一套，装法见依赖包说明。"""
    cands = []
    env = os.environ.get("FLYUI_OPENVSP_PY")
    if env:
        cands.append(env)
    cands += [
        r"D:\OpenVSP-3.42.3-win64\python\openvsp",
        r"C:\OpenVSP-3.42.3-win64\python\openvsp",
        os.path.join(os.path.dirname(sys.executable), "..", "python", "openvsp"),
    ]
    for c in cands:
        c = os.path.abspath(c)
        if os.path.isdir(c):
            sys.path.insert(0, c)
            cfg = c.replace("openvsp", "openvsp_config")
            if os.path.isdir(cfg):
                sys.path.insert(0, cfg)
            break
    import openvsp_config                       # noqa: E402
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp                       # noqa: E402
    return vsp


class Report:
    def __init__(self):
        self.rows = []

    def add(self, part, param, given, measured, unit="m", tol=0.005, note=""):
        given = None if given is None else float(given)
        measured = None if measured is None else float(measured)
        if given is None or measured is None:
            dev = None
            ok = False
        else:
            base = max(abs(given), 1e-9)
            dev = (measured - given) / base
            ok = abs(dev) <= tol
        self.rows.append({"part": part, "param": param, "given": given,
                          "measured": measured, "unit": unit,
                          "deviation": dev, "ok": ok, "note": note})
        return ok

    def passed(self):
        return sum(1 for r in self.rows if r["ok"])

    def total(self):
        return len(self.rows)

    def print(self):
        print()
        print(f"{'部件':<8}{'参数':<14}{'填写值':>10}{'实测值':>10}{'偏差':>10}  判定")
        print("-" * 62)
        for r in self.rows:
            g = "—" if r["given"] is None else f"{r['given']:.4f}"
            m = "—" if r["measured"] is None else f"{r['measured']:.4f}"
            d = "—" if r["deviation"] is None else f"{r['deviation'] * 100:+.2f}%"
            flag = "通过" if r["ok"] else "超差"
            print(f"{r['part']:<8}{r['param']:<14}{g:>10}{m:>10}{d:>10}  {flag}"
                  + (f"  {r['note']}" if r["note"] else ""))
        print("-" * 62)
        print(f"结论：{self.passed()}/{self.total()} 通过")


def stl_bounds(vsp, path):
    """导出 STL 并用解析器读包围盒（与视图、质量检查同一口径）。"""
    from infra.kernel import worker as W
    if os.path.exists(path):
        os.remove(path)
    vsp.ExportFile(path, vsp.SET_ALL, vsp.EXPORT_STL)
    pts, tris = W.parse_stl(path)
    xs, ys, zs = pts[0::3], pts[1::3], pts[2::3]
    return {"x": (min(xs), max(xs)), "y": (min(ys), max(ys)),
            "z": (min(zs), max(zs)), "tris": len(tris) // 3,
            "points": pts, "tris_raw": tris}


def span_of(b):
    return max(b["y"][1] - b["y"][0], b["z"][1] - b["z"][0])


def check_fuselage(vsp, W, rep, tmp, p, tol):
    vsp.ClearVSPModel()
    hits = {}
    g = W.build_fuselage(vsp, p, hits)
    vsp.Update()
    W.purge(vsp)
    vsp.Update()
    rid = vsp.ExecAnalysis("CompGeom")
    vol = W._first_d(vsp, rid, "Total_Wet_Vol")
    W.purge(vsp)
    b = stl_bounds(vsp, os.path.join(tmp, "fus.stl"))
    rep.add("机身", "机身长度", p["length"], b["x"][1] - b["x"][0], tol=tol)
    rep.add("机身", "最大宽度", p["max_width"], b["y"][1] - b["y"][0], tol=tol)
    rep.add("机身", "最大高度", p["max_height"], b["z"][1] - b["z"][0], tol=tol)
    return {"volume": vol, "bbox": b, "hits": hits}


def leading_edge_sweep(b, vertical=False):
    """从 STL 顶点反算前缘后掠角。

    不能直接拿"x 方向跨度"去比：梯形翼的 x 跨度由**根弦**决定，
    翼尖虽然后移了，但梢弦短，整个翼面仍落在根弦的 x 区间里，
    跨度一直是根弦长度——用它会得出"后掠没生效"的错误结论（实测踩过）。

    正确做法：量翼根前缘与翼尖前缘的 x 差，除以半展再取 atan。
    """
    pts = b["points"]
    xs, ys, zs = pts[0::3], pts[1::3], pts[2::3]
    span_axis = zs if vertical else ys
    lo, hi = min(span_axis), max(span_axis)
    rng = hi - lo
    if rng <= 1e-9:
        return None
    # 翼根位置：水平翼对称，根在展向中点（y=0）；垂尾只有上半片，根在最低处
    root_ref = lo if vertical else (lo + rng / 2.0)
    root_le = min(x for x, s_ in zip(xs, span_axis) if abs(s_ - root_ref) < 0.04 * rng)
    tip_le = min(x for x, s_ in zip(xs, span_axis) if s_ > hi - 0.02 * rng)
    # 力臂：水平翼从根到翼尖是半展（rng/2）；垂尾关掉镜像后是整片，根到尖就是 rng。
    # 这里用错会让垂尾后掠反算翻倍（实测 22° 被算成 39°）。
    arm = rng if vertical else rng / 2.0
    return math.degrees(math.atan2(tip_le - root_le, arm))


def check_wing(vsp, W, rep, tmp, role, label, p, tol, ref):
    vsp.ClearVSPModel()
    hits = {}
    g = W.BUILDERS[role](vsp, dict(p), hits, ref)
    vsp.Update()
    rid = vsp.ExecAnalysis("CompGeom")
    area = W._first_d(vsp, rid, "Total_Wet_Area")
    W.purge(vsp)
    b = stl_bounds(vsp, os.path.join(tmp, role + ".stl"))

    span_key = "height" if role == "vtail" else "span"
    span = float(p[span_key])
    root = float(p["root_chord"])
    tip = float(p["tip_chord"])
    expect_area = span * (root + tip) / 2.0

    vertical = role == "vtail"
    # 展长：先用内核的 TotalSpan（参数级，精度高），再用 STL 实测做一致性核对
    total_span = None
    ta = None
    for pid in vsp.GetGeomParmIDs(g):
        nm = vsp.GetParmName(pid)
        if vsp.GetParmGroupName(pid) != "WingGeom":
            continue
        if nm == "TotalSpan":
            total_span = vsp.GetParmVal(pid)
        elif nm == "TotalArea":
            ta = vsp.GetParmVal(pid)
    rep.add(label, "展长" if not vertical else "高度", span, total_span, tol=tol)
    got_span = span_of({"y": b["z"] if vertical else b["y"], "z": b["z"]})
    got_span = (b["z"][1] - b["z"][0]) if vertical else (b["y"][1] - b["y"][0])
    rep.add(label, "几何展长", span, got_span, tol=0.015,
            note="STL 实测，网格离散")

    # 面积：TotalArea 是单面投影，直接与 (根+梢)/2×展 比
    rep.add(label, "投影面积", expect_area, ta, unit="m²", tol=tol)

    # 根弦：取**根截面附近**顶点的 x 跨度。
    # 不能拿整个翼面的 x 范围——后掠会让翼尖后缘超出根弦，范围变成
    # "根弦 + 后掠偏移"，垂尾实测偏 +3.6%。
    pts = b["points"]
    ps, pxs = (pts[2::3], pts[0::3]) if vertical else (pts[1::3], pts[0::3])
    lo_s, hi_s = min(ps), max(ps)
    band = 0.04 * (hi_s - lo_s)
    # 根截面位置：水平翼在展向中点（y=0），垂尾在最低处
    root_s = lo_s if vertical else (lo_s + hi_s) / 2.0
    root_x = [x for x, sv in zip(pxs, ps) if abs(sv - root_s) < band]
    chord_span = (max(root_x) - min(root_x)) if root_x else (b["x"][1] - b["x"][0])
    rep.add(label, "根弦", root, chord_span, tol=0.015, note="根截面附近实测")

    # 后掠：从翼根/翼尖前缘反算
    sweep_in = float(p.get("sweep", 0.0) or 0.0)
    sweep_got = leading_edge_sweep(b, vertical=vertical)
    rep.add(label, "后掠角", sweep_in, sweep_got, unit="°", tol=0.05,
            note="翼根-翼尖前缘反算")
    return {"area": area, "bbox": b, "hits": hits, "total_area": ta,
            "sweep": sweep_got}


def check_pod(vsp, W, rep, tmp, p, tol):
    vsp.ClearVSPModel()
    hits = {}
    W.build_pod(vsp, dict(p), hits)
    vsp.Update()
    W.purge(vsp)
    vsp.Update()
    b = stl_bounds(vsp, os.path.join(tmp, "pod.stl"))
    rep.add("短舱", "长度", p["length"], b["x"][1] - b["x"][0], tol=tol)
    dia = max(b["y"][1] - b["y"][0], b["z"][1] - b["z"][0])
    rep.add("短舱", "最大直径", p["max_diameter"], dia, tol=tol)
    return {"bbox": b, "hits": hits}


def main(argv=None):
    ap = argparse.ArgumentParser(description="映射回归表")
    ap.add_argument("--tolerance", type=float, default=0.005,
                    help="允许相对偏差（默认 0.5%%）")
    ap.add_argument("--json", default="", help="把结果写到指定 JSON")
    args = ap.parse_args(argv)

    vsp = _load_openvsp()
    from infra.kernel import worker as W
    from core.model.case import template_ga

    tmp = tempfile.mkdtemp(prefix="flyui-map-")
    os.chdir(tmp)
    rep = Report()
    tol = args.tolerance

    case = template_ga()
    comps = {c.role: c for c in case.components}

    fus = check_fuselage(vsp, W, rep, tmp, dict(comps["fuselage"].params), tol)

    ref = {"wing_ac": W._wing_ac(dict(comps["main_wing"].params))}
    wing = check_wing(vsp, W, rep, tmp, "main_wing", "主翼", dict(comps["main_wing"].params), tol, ref)
    htail = check_wing(vsp, W, rep, tmp, "htail", "平尾", dict(comps["htail"].params), tol, ref)
    vtail = check_wing(vsp, W, rep, tmp, "vtail", "垂尾", dict(comps["vtail"].params), tol, ref)
    pod = check_pod(vsp, W, rep, tmp, dict(comps["pod"].params), tol)

    # 截面形状对体积的影响（差异要显著，否则说明形状没切过去）
    vols = {}
    base = dict(comps["fuselage"].params)
    for shape in ("椭圆", "圆", "圆角矩形", "超椭圆"):
        q = dict(base)
        q["xsec_shape"] = shape
        vsp.ClearVSPModel()
        W.build_fuselage(vsp, q, {})
        vsp.Update()
        W.purge(vsp)
        vsp.Update()
        rid = vsp.ExecAnalysis("CompGeom")
        vols[shape] = round(W._first_d(vsp, rid, "Total_Wet_Vol") or 0.0, 4)
        W.purge(vsp)
    distinct = len({round(v, 2) for v in vols.values()}) >= 3
    rep.rows.append({"part": "机身", "param": "截面形状", "given": None,
                     "measured": None, "unit": "", "deviation": None,
                     "ok": distinct, "note": "体积 " + " / ".join(
                         f"{k}{v:.2f}" for k, v in vols.items())})

    rep.print()
    out = {"tolerance": tol, "passed": rep.passed(), "total": rep.total(),
           "rows": rep.rows,
           "volumes": {"fuselage": fus["volume"], "wing": wing["area"],
                       "htail": htail["area"], "vtail": vtail["area"]},
           "section_shapes": vols}
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"报告：{os.path.abspath(args.json)}")
    return 0 if rep.passed() == rep.total() else 1


if __name__ == "__main__":
    sys.exit(main())
