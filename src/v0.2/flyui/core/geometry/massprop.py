"""质量属性（领域层，零 IO、零第三方依赖）。

FR-MDL-09 的录入在 Case 里，这里负责把"密度 + 网格"算成工程量：
每部件质量、体积形心、绕重心的 Ixx/Iyy/Izz，以及全机汇总。

口径（DR-02，首版）：
- 每部件均匀密度，质心即体积形心；
- 质量 = 体积 × 密度；薄壁件可选"单位面积质量 × 湿面积"；
- 惯量 = 均质体绕自身形心张量 + 平行轴定理平移到全机重心；
- 不含内部结构、设备、燃油、载荷、舵面（报告须声明）。

实现要点：用"以原点为顶点的四面体分解"而非面积加权平均。
面积加权形心只在球面上等于体积形心，机翼这类薄扁体会偏出几十厘米，
重心算错会导致后续配平结论整体失真。
"""

from __future__ import annotations

import math

from core.model.case import DEFAULT_MATERIAL


def _tetra_volume(a, b, c):
    """o=原点, a, b, c 三个点构成的四面体有符号体积。"""
    ax, ay, az = a
    bx, by, bz = b
    cx, cy, cz = c
    return (ax * (by * cz - bz * cy)
            - ay * (bx * cz - bz * cx)
            + az * (bx * cy - by * cx)) / 6.0


def mesh_volume_props(mesh):
    """返回 {volume, centroid, inertia_about_centroid, area, closed}。

    网格不闭合时体积无意义（开放壳体的散度积分不收敛），
    这里用"体积相对包围盒的比例"做粗判并打 closed=False，
    让上层在报告里标"体积不可靠"，而不是给一个看似正常的小数。
    """
    p, t = mesh.points, mesh.tris
    if not t:
        return {"volume": 0.0, "centroid": (0.0, 0.0, 0.0),
                "inertia": (0.0, 0.0, 0.0), "area": 0.0, "closed": False}

    vol = 0.0
    cx = cy = cz = 0.0
    # 关于原点的二阶矩
    mxx = myy = mzz = mxy = mxz = myz = 0.0
    area = 0.0

    for i in range(0, len(t), 3):
        ia, ib, ic = t[i] * 3, t[i + 1] * 3, t[i + 2] * 3
        a = (p[ia], p[ia + 1], p[ia + 2])
        b = (p[ib], p[ib + 1], p[ib + 2])
        c = (p[ic], p[ic + 1], p[ic + 2])

        v = _tetra_volume(a, b, c)
        vol += v
        cx += (a[0] + b[0] + c[0]) * 0.25 * v
        cy += (a[1] + b[1] + c[1]) * 0.25 * v
        cz += (a[2] + b[2] + c[2]) * 0.25 * v

        # 四面体(0,a,b,c)的二阶矩：V/20 * (Σ v_ki v_kj + S_i S_j)
        sx, sy, sz = a[0] + b[0] + c[0], a[1] + b[1] + c[1], a[2] + b[2] + c[2]
        qxx = a[0] * a[0] + b[0] * b[0] + c[0] * c[0] + sx * sx
        qyy = a[1] * a[1] + b[1] * b[1] + c[1] * c[1] + sy * sy
        qzz = a[2] * a[2] + b[2] * b[2] + c[2] * c[2] + sz * sz
        qxy = a[0] * a[1] + b[0] * b[1] + c[0] * c[1] + sx * sy
        qxz = a[0] * a[2] + b[0] * b[2] + c[0] * c[2] + sx * sz
        qyz = a[1] * a[2] + b[1] * b[2] + c[1] * c[2] + sy * sz
        f = v / 20.0
        mxx += f * qxx
        myy += f * qyy
        mzz += f * qzz
        mxy += f * qxy
        mxz += f * qxz
        myz += f * qyz

        # 面积
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        wx, wy, wz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx = uy * wz - uz * wy
        ny = uz * wx - ux * wz
        nz = ux * wy - uy * wx
        area += 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)

    bbox = mesh.bbox()
    bb_vol = max(1e-12, (bbox[1] - bbox[0]) * (bbox[3] - bbox[2]) * (bbox[5] - bbox[4]))
    closed = abs(vol) > 1e-4 * bb_vol

    if abs(vol) < 1e-12:
        return {"volume": 0.0, "centroid": (0.0, 0.0, 0.0),
                "inertia": (0.0, 0.0, 0.0), "area": area, "closed": closed}

    centroid = (cx / vol, cy / vol, cz / vol)
    # 惯量张量绕原点，平移到形心
    ixx0 = myy + mzz
    iyy0 = mxx + mzz
    izz0 = mxx + myy
    d = centroid
    ixx = ixx0 - vol * (d[1] ** 2 + d[2] ** 2)
    iyy = iyy0 - vol * (d[0] ** 2 + d[2] ** 2)
    izz = izz0 - vol * (d[0] ** 2 + d[1] ** 2)
    return {"volume": abs(vol), "centroid": centroid,
            "inertia": (abs(ixx), abs(iyy), abs(izz)),
            "area": area, "closed": closed}


def mass_properties(case, meshes):
    """汇总整机质量属性。

    meshes: [(Component, Mesh), ...]（与 case.components 同序，缺网格的部件跳过）
    返回结构与 model.build 的 result 兼容，界面与报告共用同一份口径。
    """
    rows, total_mass = [], 0.0
    mx = my = mz = 0.0
    inertia_items = []
    any_default = False
    unreliable = []

    for comp, mesh in meshes:
        props = mesh_volume_props(mesh)
        rho, rho_src = comp.effective_density()
        areal, areal_src = comp.effective_areal_mass()
        if comp.mass_mode == "areal":
            mass = props["area"] * areal
            used_value, used_src = areal, areal_src
            unit = "kg/m²"
            # 薄壁件按"等效密度"折算惯量：质量对，分布是近似
            rho_eff = mass / props["volume"] if props["volume"] > 1e-12 else 0.0
        else:
            mass = props["volume"] * rho
            used_value, used_src = rho, rho_src
            unit = "kg/m³"
            rho_eff = rho

        if used_src == "default":
            any_default = True
        if not props["closed"]:
            unreliable.append(comp.name)

        i_local = tuple(v * rho_eff for v in props["inertia"])
        inertia_items.append((mass, props["centroid"], i_local))

        c = props["centroid"]
        total_mass += mass
        mx += mass * c[0]
        my += mass * c[1]
        mz += mass * c[2]
        rows.append({
            "id": comp.id, "name": comp.name, "role": comp.role,
            "material": comp.material or DEFAULT_MATERIAL[comp.module],
            "material_default": not bool(comp.material),
            "density": used_value, "density_unit": unit,
            "density_source": used_src,
            "mass_mode": comp.mass_mode,
            "volume_m3": round(props["volume"], 4),
            "area_m2": round(props["area"], 4),
            "mass_kg": round(mass, 3),
            "cg": [round(v, 4) for v in c],
            "share": 0.0,
        })

    cg = (mx / total_mass, my / total_mass, mz / total_mass) if total_mass > 0 else (0.0, 0.0, 0.0)

    ixx = iyy = izz = 0.0
    for mass, c, i_local in inertia_items:
        dx, dy, dz = c[0] - cg[0], c[1] - cg[1], c[2] - cg[2]
        ixx += i_local[0] + mass * (dy * dy + dz * dz)
        iyy += i_local[1] + mass * (dx * dx + dz * dz)
        izz += i_local[2] + mass * (dx * dx + dy * dy)

    for r in rows:
        r["share"] = round(r["mass_kg"] / total_mass * 100.0, 1) if total_mass > 0 else 0.0

    return {
        "total_mass_kg": round(total_mass, 3),
        "cg": [round(v, 4) for v in cg],
        "inertia": {"Ixx": round(ixx, 3), "Iyy": round(iyy, 3), "Izz": round(izz, 3)},
        "based_on_default_density": any_default,
        "unreliable_volume": unreliable,
        "components": rows,
        "assumptions": ["均质假设", "不含内部结构、设备、燃油与载荷", "薄壁件按等效密度折算惯量"],
    }
