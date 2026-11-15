"""基础几何量与气动参考量（领域层，零 IO、零第三方依赖）。

对应 FR-CHK-A1~A5 与 FR-CHK-B3~B5。

两类数要分清，否则报告会自相矛盾：
1. 网格累加量（面积、三角面数、包围盒）——折面近似，面积系统性偏小；
2. 内核权威量（CompGeom 的湿面积/湿体积）——工程值，有就覆盖第 1 类。
   两者同时保留，差值就是"几何闭合性"规则的输入（DR-05 最后一条）。

气动参考量一律取主翼的**平面形状**算，不碰网格：
梯形近似下 S = (c_root + c_tip)/2 × b，与后掠角无关（后掠只改形状不改投影面积）；
MAC 用经典梯形公式，展向位置取面积形心所在展向坐标。这是 DR-02 定的口径，
换成网格积分反而会因分段数不同而在版本间漂移，破坏 ACC-02 的可比性。
"""

from __future__ import annotations

import math

from core.geometry.massprop import mesh_volume_props

# 退化面判据：面积小于 1e-12 m²（1 µm²）视为退化。
# 用绝对值而非"相对平均面积"：相对阈值会把本来就小的舵面整体判成退化。
DEGENERATE_AREA_M2 = 1e-12


def _triangle_area(p, ia, ib, ic):
    ax, ay, az = p[ia], p[ia + 1], p[ia + 2]
    ux, uy, uz = p[ib] - ax, p[ib + 1] - ay, p[ib + 2] - az
    vx, vy, vz = p[ic] - ax, p[ic + 1] - ay, p[ic + 2] - az
    cx = uy * vz - uz * vy
    cy = uz * vx - ux * vz
    cz = ux * vy - uy * vx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


def degenerate_faces(mesh, eps=DEGENERATE_AREA_M2, min_edge=1e-6):
    """退化三角面计数（FR-CHK-A4）。

    排除"极点扇"：机头顶点、翼尖收拢处的三角形有一个顶点与相邻顶点重合，
    面积天然是 0，但它是闭合网格的正常产物，不是缺陷。把它算进去的话，
    每个模板一开局就报几十条，用户很快学会忽略这个数字——比不报更糟。
    判据因此多一条：三边中最短的一条必须大于 min_edge（默认 1 µm）。
    """
    p, t = mesh.points, mesh.tris
    n = 0
    for i in range(0, len(t), 3):
        i0, i1, i2 = t[i] * 3, t[i + 1] * 3, t[i + 2] * 3
        ax, ay, az = p[i0], p[i0 + 1], p[i0 + 2]
        bx, by, bz = p[i1], p[i1 + 1], p[i1 + 2]
        cx, cy, cz = p[i2], p[i2 + 1], p[i2 + 2]
        e1 = (bx - ax) ** 2 + (by - ay) ** 2 + (bz - az) ** 2
        e2 = (cx - bx) ** 2 + (cy - by) ** 2 + (cz - bz) ** 2
        e3 = (ax - cx) ** 2 + (ay - cy) ** 2 + (az - cz) ** 2
        if min(e1, e2, e3) <= min_edge * min_edge:
            continue                     # 极点扇，不算退化
        if _triangle_area(p, i0, i1, i2) < eps:
            n += 1
    return n


def component_metrics(mesh):
    """单部件几何量。体积走 massprop 的四面体分解，保证与质量属性同源。"""
    props = mesh_volume_props(mesh)
    return {
        "area_m2": props["area"],
        "volume_m3": props["volume"],
        "triangles": mesh.tri_count,
        "degenerate": degenerate_faces(mesh),
        "closed": props["closed"],
    }


def basic_metrics(pairs, geometry_stats=None):
    """整机基础几何量（FR-CHK-A）。

    pairs: [(Component, Mesh)]，与 case.components 同序。
    geometry_stats: 后端摘要；有 wet_area_m2 / wet_volume_m3 时以它为准并记录来源。
    """
    rows = []
    area_sum = vol_sum = 0.0
    tris = deg = 0
    all_closed = True

    st = geometry_stats or {}

    for comp, mesh in pairs:
        m = component_metrics(mesh)
        area_sum += m["area_m2"]
        vol_sum += m["volume_m3"]
        tris += m["triangles"]
        deg += m["degenerate"]
        all_closed = all_closed and m["closed"]
        rows.append({
            "id": comp.id, "name": comp.name, "role": comp.role,
            "area_m2": round(m["area_m2"], 4),
            "volume_m3": round(m["volume_m3"], 4),
            "triangles": m["triangles"],
            "degenerate": m["degenerate"],
            "closed": m["closed"],
        })

    kernel_area = st.get("wet_area_m2")
    kernel_vol = st.get("wet_volume_m3")

    # 面积/体积取权威值时，偏差率同时留档：它就是"网格是否可信"的证据
    area_dev = _rel_dev(kernel_area, area_sum)
    vol_dev = _rel_dev(kernel_vol, vol_sum)

    bbox = _union_bbox([mesh.bbox() for _, mesh in pairs]) if pairs else (0,) * 6
    return {
        "wetted_area_m2": round(float(kernel_area) if kernel_area else area_sum, 4),
        "volume_m3": round(float(kernel_vol) if kernel_vol else vol_sum, 4),
        "mesh_area_m2": round(area_sum, 4),
        "mesh_volume_m3": round(vol_sum, 4),
        "area_source": "compgeom" if kernel_area else "mesh",
        "volume_source": "compgeom" if kernel_vol else "mesh",
        "area_deviation": area_dev,
        "volume_deviation": vol_dev,
        # 逐件权威值原样透传（comp_name → 多片累加）。**只作诊断数据，不参与判定**：
        # 整机 CompGeom 会按部件相交裁剪逐件体积（实测主翼整机 0.6954 vs
        # 单独建模 0.7674），拿它跟单件网格比会误报 10%。要做逐件闭合性，
        # 得逐件单独建模再跑 CompGeom，成本 5 倍，留到 M4 之后再评估。
        "reference_components": _per_component_refs(st),
        "bbox": {
            "x": [round(bbox[0], 4), round(bbox[1], 4)],
            "y": [round(bbox[2], 4), round(bbox[3], 4)],
            "z": [round(bbox[4], 4), round(bbox[5], 4)],
        },
        "envelope": {
            "length": round(bbox[1] - bbox[0], 4),
            "span": round(bbox[3] - bbox[2], 4),
            "height": round(bbox[5] - bbox[4], 4),
        },
        "triangles": tris,
        "degenerate": deg,
        "all_closed": all_closed,
        # 未闭合部件（M3.5 起规则 R-CLOSE 用它判）：
        # 内核 3.42.3 的 Num_Open_Meshes_* 键存在但结果为空，只能由网格自身判。
        "non_closed_parts": len([r for r in rows if not r["closed"]]),
        "non_closed_names": [r["name"] for r in rows if not r["closed"]],
        "components": rows,
    }


def _per_component_refs(stats):
    """把内核逐件参考值按 geom 名累加。

    CompGeom 会把每个翼面按左右拆成两个 component（同名），
    单件对照必须先合并，否则每个都要和"半个体积"去比。
    """
    out = {}
    for item in stats.get("per_comp") or []:
        nm = item.get("name")
        if not nm:
            continue
        rec = out.setdefault(nm, {"wet_area": 0.0, "wet_vol": 0.0})
        rec["wet_area"] += float(item.get("wet_area") or 0.0)
        rec["wet_vol"] += float(item.get("wet_vol") or 0.0)
    return out


def _union_bbox(boxes):
    if not boxes:
        return (0.0,) * 6
    return (min(b[0] for b in boxes), max(b[1] for b in boxes),
            min(b[2] for b in boxes), max(b[3] for b in boxes),
            min(b[4] for b in boxes), max(b[5] for b in boxes))


def _rel_dev(reference, value):
    """相对偏差；没有参考值就返回 None（界面显示 "—"，不是 0）。"""
    try:
        r = float(reference)
    except (TypeError, ValueError):
        return None
    if r <= 0 or value is None:
        return None
    return (value - r) / r


# ---------------------------------------------------------------- 气动参考量

def main_wing_of(case):
    return next((c for c in case.components if c.role == "main_wing"), None)


def aero_reference(case, mass_kg=None):
    """主翼参考量（FR-CHK-B3/B4/B5）。

    没有主翼就返回 available=False，让上层显示"不适用"，
    而不是拿机身尺寸凑一个看起来合理的数——那种数进报告最危险。
    """
    wing = main_wing_of(case)
    if wing is None:
        return {"available": False,
                "reason": "算例中没有主翼，气动参考量不适用"}

    p = wing.params
    span = float(p.get("span", 0.0) or 0.0)
    root = float(p.get("root_chord", 0.0) or 0.0)
    tip = float(p.get("tip_chord", 0.0) or 0.0)
    if span <= 0 or root <= 0 or tip <= 0:
        return {"available": False,
                "reason": "主翼翼展或弦长无效，无法推导参考量"}

    s_ref = (root + tip) / 2.0 * span
    taper = tip / root
    # 梯形 MAC：c̄ = 2/3 · c_root · (1+λ+λ²)/(1+λ)
    mac = (2.0 / 3.0) * root * (1.0 + taper + taper * taper) / (1.0 + taper)
    # 面积形心所在展向坐标；双翼面按半展长对称，这里给半展坐标
    y_mac = span / 6.0 * (1.0 + 2.0 * taper) / (1.0 + taper)
    ar = span * span / s_ref

    out = {
        "available": True,
        "component_id": wing.id,
        "component_name": wing.name,
        "span_m": round(span, 4),
        "s_ref_m2": round(s_ref, 4),
        "mac_m": round(mac, 4),
        "mac_y_m": round(y_mac, 4),
        "ar": round(ar, 3),
        "taper_ratio": round(taper, 3),
        "mean_chord_m": round(s_ref / span, 4),
        "sweep_deg": float(p.get("sweep", 0.0) or 0.0),
        "dihedral_deg": float(p.get("dihedral", 0.0) or 0.0),
        # 翼载需要设计重量，未输入时给 None —— 界面显示 "—"，不得显示 0
        "wing_loading_n_m2": (round(mass_kg * 9.80665 / s_ref, 2)
                              if mass_kg and s_ref > 0 else None),
        "design_mass_kg": mass_kg,
    }
    out.update(_tail_volume(case, s_ref, mac, span))
    return out


def _tail_volume(case, s_ref, mac, span):
    """尾容量系数：V_H = S_ht·l_ht /(S_w·c̄)，V_V = S_vt·l_vt /(S_w·b)。

    力臂 = 尾翼 1/4 弦位置 − 主翼 1/4 弦位置（由两侧 x_pos 现场算）；
    展向尺寸取 span、height 中非零的那个（垂尾只有 height）。
    没有对应部件就给 None，规则库自动跳过该条。
    """
    def area(c):
        p = c.params
        s = float(p.get("span", 0) or 0) or float(p.get("height", 0) or 0)
        return s * (float(p.get("root_chord", 0) or 0)
                    + float(p.get("tip_chord", 0) or 0)) / 2.0

    # 力臂不再是个参数（2026-11-14 改成绝对 X）：按
    # 「尾翼气动中心 − 主翼气动中心」现场算，与 V_H/V_V 的定义一致。
    wing = next((c for c in case.components if c.role == "main_wing"), None)
    wing_ac = (float(wing.params.get("x_pos", 0) or 0)
               + 0.25 * float(wing.params.get("root_chord", 0) or 0)) if wing else 0.0

    def arm(c):
        p = c.params
        tail_ac = (float(p.get("x_pos", 0) or 0)
                   + 0.25 * float(p.get("root_chord", 0) or 0))
        return tail_ac - wing_ac

    ht = next((c for c in case.components if c.role == "htail"), None)
    vt = next((c for c in case.components if c.role == "vtail"), None)
    vh = (area(ht) * arm(ht)) / (s_ref * mac) if ht and s_ref > 0 and mac > 0 else None
    vv = (area(vt) * arm(vt)) / (s_ref * span) if vt and s_ref > 0 and span > 0 else None
    return {
        "htail_area_m2": round(area(ht), 4) if ht else None,
        "vtail_area_m2": round(area(vt), 4) if vt else None,
        "htail_arm_m": round(arm(ht), 4) if ht else None,
        "vtail_arm_m": round(arm(vt), 4) if vt else None,
        "v_h": round(vh, 4) if vh else None,
        "v_v": round(vv, 4) if vv else None,
    }
