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
    # 「最大宽度/最大高度」已删成内部常量（2026-11-07 实测空转），
    # 改验逐截面宽高：机身最宽处应等于各截面宽度的最大值——
    # 机身形面完全由截面决定，这条一旦不成立就说明有别的参数在偷改外形。
    ws = [float(v) for k, v in p.items()
          if k.endswith("_width") and isinstance(v, (int, float))]
    hs = [float(v) for k, v in p.items()
          if k.endswith("_height") and isinstance(v, (int, float))]
    if ws:
        rep.add("机身", "最宽截面宽度", max(ws), b["y"][1] - b["y"][0], tol=tol)
    if hs:
        rep.add("机身", "最高截面高度", max(hs), b["z"][1] - b["z"][0], tol=tol)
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
    # 横向位置（2026-11-08 新增 y_pos）：整片翼左右平移，展长不变
    y_in = float(p.get("y_pos", 0.0) or 0.0)
    if not vertical:
        # 主翼/平尾是对称件：Y=0 时左右各一半，用 y 下界（= -半展）判 0 没意义，
        # 所以只在该参数为 0 时核对"左右对称分布"，非 0 由下面的专测负责。
        if abs(y_in) < 1e-9:
            rep.add(label, "Y 位置（横向）", 0.0,
                    round((b["y"][0] + b["y"][1]) / 2.0, 4), tol=0.02,
                    note="对称件：左右范围中点应在 0")

    rep.add(label, "展长" if not vertical else "高度", span, total_span, tol=tol)
    got_span = span_of({"y": b["z"] if vertical else b["y"], "z": b["z"]})
    got_span = (b["z"][1] - b["z"][0]) if vertical else (b["y"][1] - b["y"][0])
    rep.add(label, "几何展长", span, got_span, tol=0.015,
            note="STL 实测，网格离散")

    # 内核回读：WingGeom 的展长/面积/MAC 与界面设定值并列核对。
    # 这一组是"界面读数 vs 内核解析量"，不经三角网格，所以容差按参数级给。
    # （TotalSpan 是全展；XSec_n.Span 才是半展，曾把回读值算成 2 倍。）
    for it in W.readback_geom(vsp, g, role, dict(p)):
        if it.get("kernel") is None or it.get("user") is None:
            continue
        rep.add(label, "回读·" + str(it.get("label")), float(it["user"]),
                float(it["kernel"]), unit=it.get("unit", ""), tol=tol,
                note="内核回读（不经网格）")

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
    #
    # 判据要留**绝对误差**余量：小后掠角（主翼默认 3°）时，尖端网格离散
    # 造成的 0.1~0.2° 误差就占了 5%，纯相对容差会把一个正常的 3° 判成超差。
    # 所以取"5% 相对"与"0.6° 绝对"里的宽者。
    sweep_in = float(p.get("sweep", 0.0) or 0.0)
    sweep_got = leading_edge_sweep(b, vertical=vertical)
    sweep_tol = max(0.05, 0.6 / max(abs(sweep_in), 0.1))
    rep.add(label, "后掠角", sweep_in, sweep_got, unit="°", tol=sweep_tol,
            note="翼根-翼尖前缘反算（容差含 0.6° 绝对余量）")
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


def check_prop(vsp, W, rep, tmp, p, tol):
    """螺旋桨：直径/叶片数必须真的改几何，不能只是读回一致。

    内核口径很特殊（2026-11-07 实测）：PROP 只在**首次 Update** 时按参数生成几何，
    之后改参数再 Update 不重建。所以这里每次都从零建模型。
    """
    vsp.ClearVSPModel()
    hits = {}
    g = W.build_prop(vsp, dict(p), hits)
    vsp.Update()
    rb = {it["label"]: it for it in W.readback_geom(vsp, g, "propeller", dict(p))}
    W.purge(vsp)
    b3 = stl_bounds(vsp, os.path.join(tmp, "prop3.stl"))
    rep.add("螺旋桨", "回读·螺旋桨直径", p["max_diameter"],
            rb["螺旋桨直径"]["kernel"], unit="m", tol=tol)
    rep.add("螺旋桨", "回读·叶片数", p["num_blade"],
            rb["叶片数"]["kernel"], unit="片", tol=tol)
    # 桨盘直径是几何后果：周向分布下包围盒略小于直径，但必须随直径线性变化
    dia_bbox = max(b3["y"][1] - b3["y"][0], b3["z"][1] - b3["z"][0])
    rep.add("螺旋桨", "桨盘直径（包络）", float(p["max_diameter"]) * 0.9,
            dia_bbox, unit="m", tol=0.15, note="周向分布使包络略小于直径")

    # 叶片数：每片桨叶是一份独立曲面，面数必须按比例涨
    q = dict(p)
    q["num_blade"] = 5
    vsp.ClearVSPModel()
    W.build_prop(vsp, q, {})
    vsp.Update()
    W.purge(vsp)
    b5 = stl_bounds(vsp, os.path.join(tmp, "prop5.stl"))
    ratio = (b5["tris"] / b3["tris"]) if b3["tris"] else 0.0
    rep.rows.append({"part": "螺旋桨", "param": "叶片数→面数比", "given": 5 / 3.0,
                     "measured": round(ratio, 3), "unit": "", "deviation": None,
                     "ok": abs(ratio - 5 / 3.0) < 0.05,
                     "note": "3 叶 %d 面 / 5 叶 %d 面" % (b3["tris"], b5["tris"])})
    return {"bbox": b3, "hits": hits}


def check_caps(vsp, W, rep, tmp, p, tol):
    """机身机头/机尾端截面：改形状必须真的改几何（2026-11-08 新增）。

    端盖 CapU*Option 实测无论首尾是什么形状都量不出差异，所以只验端截面本身。
    """
    def vol_of(nose_shape, tail_shape):
        q = dict(p)
        q["sec0_shape"] = nose_shape
        q["sec%d_shape" % (int(q.get("sec_count", 3)) + 1)] = tail_shape
        vsp.ClearVSPModel()
        W.build_fuselage(vsp, q, {})
        vsp.Update()
        W.purge(vsp)
        vsp.Update()
        rid = vsp.ExecAnalysis("CompGeom")
        v = W._first_d(vsp, rid, "Total_Wet_Vol") or 0.0
        W.purge(vsp)
        return round(float(v), 4)

    v_point = vol_of("点", "点")
    v_nose = vol_of("椭圆", "点")
    v_tail = vol_of("点", "圆")
    rep.rows.append({"part": "机身", "param": "机头端截面（椭圆）", "given": None,
                     "measured": v_nose, "unit": "m³", "deviation": None,
                     "ok": v_nose > v_point + 1e-3,
                     "note": "尖头 %.3f → 椭圆 %.3f" % (v_point, v_nose)})
    rep.rows.append({"part": "机身", "param": "机尾端截面（圆）", "given": None,
                     "measured": v_tail, "unit": "m³", "deviation": None,
                     # 判据只要求"形状变化确实改变了体积"，不假设方向：
                     # 端面圆比原尖锥细时体积会变小，这同样是"生效"。
                     "ok": abs(v_tail - v_point) > 1e-3,
                     "note": "尖头 %.3f → 圆 %.3f（方向取决于端面尺寸）"
                             % (v_point, v_tail)})
    return {"point": v_point, "nose": v_nose, "tail": v_tail}


def check_quality(vsp, W, rep, tmp, p, tol):
    """网格档位：fine 必须真的加密（面数涨），standard 不碰 Tess。"""
    def tris_of(level):
        vsp.ClearVSPModel()
        # 2026-11-16：密度必须**在构建时**传给 builder。以前是在 build 之后补写
        # Tess，但 builder 内部已经 Update 过，内核会忽略这些参数（机身实测
        # 两个档位的截面环位置一模一样）——这条对照因此变成了假通过。
        g = W.build_wing(vsp, dict(p), {}, quality=level)
        vsp.Update()
        W.purge(vsp)
        b = stl_bounds(vsp, os.path.join(tmp, "q_%s.stl" % (level or "std")))
        return b["tris"]

    n_std = tris_of(None)
    n_fine = tris_of("fine")
    n_draft = tris_of("draft")
    rep.rows.append({"part": "整机", "param": "网格档位→面数倍率", "given": None,
                     "measured": round(n_fine / max(1, n_std), 2), "unit": "倍",
                     "deviation": None, "ok": n_fine > n_std and n_draft < n_std,
                     "note": "草稿 %d / 标准 %d / 精细 %d" % (n_draft, n_std, n_fine)})
    return {"std": n_std, "fine": n_fine, "draft": n_draft}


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
    # 主翼的 Y 位置**不是参数**（2026-11-14 用户确认）：
    # 左右两片由镜像生成，平移 Y 只会裂成两半。这里反过来验：
    # 老算例里残留的 y_pos 必须被内核忽略，几何仍是完整的左右对称翼。
    q_y = dict(comps["main_wing"].params)
    q_y["y_pos"] = 2.0
    vsp.ClearVSPModel()
    W.BUILDERS["main_wing"](vsp, q_y, {}, ref)
    vsp.Update()
    W.purge(vsp)
    by = stl_bounds(vsp, os.path.join(tmp, "wing_y2.stl"))
    span = float(q_y["span"])
    ok_y = abs(by["y"][0] + by["y"][1]) < 0.05 and abs((by["y"][1] - by["y"][0]) - span) < 0.15
    rep.rows.append({"part": "主翼", "param": "Y 位置非参数（残留 y_pos 应被忽略）",
                     "given": 2.0, "measured": round(by["y"][0], 4), "unit": "m",
                     "deviation": None, "ok": ok_y,
                     "note": "y 范围 %.2f~%.2f（应左右对称、总宽≈翼展 %.2f）"
                             % (by["y"][0], by["y"][1], span)})
    htail = check_wing(vsp, W, rep, tmp, "htail", "平尾", dict(comps["htail"].params), tol, ref)
    vtail = check_wing(vsp, W, rep, tmp, "vtail", "垂尾", dict(comps["vtail"].params), tol, ref)
    pod = check_pod(vsp, W, rep, tmp, dict(comps["pod"].params), tol)
    # 螺旋桨不在默认模板里，参数用声明里的默认值
    from core.model.case import default_params
    prop = check_prop(vsp, W, rep, tmp, default_params("propeller"), tol)
    caps = check_caps(vsp, W, rep, tmp, dict(comps["fuselage"].params), tol)
    quality = check_quality(vsp, W, rep, tmp, dict(comps["main_wing"].params), tol)

    # 截面形状对体积的影响（差异要显著，否则说明形状没切过去）
    #
    # 2026-11-07：原来写的是 `q["xsec_shape"]`——那是**整体截面形状**，
    # 已经删掉了（形状改成逐截面属性 sec{n}_shape）。所以这段一直在验一个
    # 不存在的参数，四个形状体积当然一样，白白报了"超差"。
    # 现在按逐截面写入，并把「点」也纳入（它是本轮才真正接上 XS_POINT 的）。
    vols = {}
    base = dict(comps["fuselage"].params)
    for shape in ("椭圆", "圆", "圆角矩形", "超椭圆", "点"):
        q = dict(base)
        for i in (1, 2, 3):
            q["sec%d_shape" % i] = shape
        vsp.ClearVSPModel()
        W.build_fuselage(vsp, q, {})
        vsp.Update()
        W.purge(vsp)
        vsp.Update()
        rid = vsp.ExecAnalysis("CompGeom")
        vols[shape] = round(W._first_d(vsp, rid, "Total_Wet_Vol") or 0.0, 4)
        W.purge(vsp)
    distinct = len({round(v, 2) for v in vols.values()}) >= 4
    rep.rows.append({"part": "机身", "param": "逐截面形状", "given": None,
                     "measured": None, "unit": "", "deviation": None,
                     "ok": distinct, "note": "体积 " + " / ".join(
                         f"{k}{v:.2f}" for k, v in vols.items())})

    # 安装角：必须让弦线抬头，而不是把左右翼尖一上一下地横滚。
    # 判据看几何后果：绕 Y 轴抬头时展向范围（y）不变、z 范围随 sin(θ)×弦长 变大；
    # 绕 X 轴横滚时 z 范围会变成 ±半展×sin(θ)，量级差一个数量级，一眼可分。
    inc_rows = []
    for inc in (0.0, 6.0):
        q = dict(comps["main_wing"].params)
        q["dihedral"] = 0.0
        q["sec_count"] = 1
        q["incidence"] = inc
        vsp.ClearVSPModel()
        W.build_wing(vsp, q, {})
        vsp.Update()
        W.purge(vsp)
        vsp.Update()
        b = stl_bounds(vsp, os.path.join(tmp, "inc%s.stl" % int(inc)))
        inc_rows.append((b["y"][1] - b["y"][0], b["z"][1] - b["z"][0]))
    dy = abs(inc_rows[1][0] - inc_rows[0][0])
    dz = inc_rows[1][1] - inc_rows[0][1]
    # 判据：抬头只能让 z 范围小幅增加（量级 ≤ 弦长），展向范围必须纹丝不动。
    # 若误写成绕 X 轴横滚，z 增量会变成"半展×sin θ"（11 m 翼展、6° 时约 0.58 m），
    # 与抬头差一个数量级，所以用上限 0.3×根弦 就能稳稳区分。
    chord = float(comps["main_wing"].params["root_chord"])
    ok_inc = dy < 0.02 and 0.02 < dz < 0.3 * chord
    rep.rows.append({"part": "主翼", "param": "安装角", "given": 6.0,
                     "measured": round(dz, 4), "unit": "m(z 增量)",
                     "deviation": None, "ok": ok_inc,
                     "note": "展向变化 %.4f m（应≈0，横滚则≈1.15）；"
                             "z 增量应落在 0.02~%.2f（横滚则≈0.58）" % (dy, 0.3 * chord)})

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
