"""解析几何构建（领域层，零 IO、零第三方依赖）。

本模块是 M1 的"几何替身"：在没有 OpenVSP 的环境下，由参数直接生成三角网格，
用于验证 [参数 → 几何 → 视图 → 摘要] 这条链路是否打通。

**它不产生工程结果**：
- 不替代 OpenVSP 的 CompGeom，湿面积/体积只能算"外形包络近似"；
- 每个结果都带 origin=empirical_estimate 与 verification=unverified；
- M2 接入 OpenVSP 后，本模块降级为"无内核时的预览模式"。

坐标系（DR-01）：原点在机头顶点，X 向后、Y 向右、Z 向上。
"""

from __future__ import annotations

import math

from core.model.case import PARAM_SPECS

# 网格分辨率：视口预览用，约 2~3 万三角面
N_WING_CIRC = 28       # 翼型周向分段
N_FUSE_CIRC = 24       # 机身周向分段
N_POD_CIRC = 20        # 短舱周向分段


class Mesh:
    """三角网格。points/tris 为扁平列表（纯 Python，避免 numpy 依赖）。"""

    def __init__(self, name, origin_xyz):
        self.name = name
        self.origin = origin_xyz      # 部件自身的原点（用于惯量估算）
        self.points = []              # [x0,y0,z0, x1,y1,z1, ...]
        self.tris = []                # [i0,i1,i2, ...]
        self.role = ""

    def add_point(self, x, y, z):
        self.points.extend((x, y, z))
        return len(self.points) // 3 - 1

    def add_tri(self, a, b, c):
        self.tris.extend((a, b, c))

    def add_quad(self, a, b, c, d):
        self.add_tri(a, b, c)
        self.add_tri(a, c, d)

    def bbox(self):
        if not self.points:
            return (0, 0, 0, 0, 0, 0)
        xs, ys, zs = self.points[0::3], self.points[1::3], self.points[2::3]
        return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))

    @property
    def tri_count(self):
        return len(self.tris) // 3

    def area(self):
        """三角面面积求和（近似湿面积）。"""
        total = 0.0
        p, t = self.points, self.tris
        for i in range(0, len(t), 3):
            a, b, c = t[i] * 3, t[i + 1] * 3, t[i + 2] * 3
            ux, uy, uz = p[b] - p[a], p[b + 1] - p[a + 1], p[b + 2] - p[a + 2]
            vx, vy, vz = p[c] - p[a], p[c + 1] - p[a + 1], p[c + 2] - p[a + 2]
            cx = uy * vz - uz * vy
            cy = uz * vx - ux * vz
            cz = ux * vy - uy * vx
            total += 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)
        return total

    def centroid(self):
        """三角面面积加权形心（近似，闭合曲面即体积形心）。"""
        p, t = self.points, self.tris
        sx = sy = sz = sa = 0.0
        for i in range(0, len(t), 3):
            a, b, c = t[i] * 3, t[i + 1] * 3, t[i + 2] * 3
            ux, uy, uz = p[b] - p[a], p[b + 1] - p[a + 1], p[b + 2] - p[a + 2]
            vx, vy, vz = p[c] - p[a], p[c + 1] - p[a + 1], p[c + 2] - p[a + 2]
            cx = uy * vz - uz * vy
            cy = uz * vx - ux * vz
            cz = ux * vy - uy * vx
            ar = 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)
            sa += ar
            sx += ar * (p[a] + p[b] + p[c]) / 3.0
            sy += ar * (p[a + 1] + p[b + 1] + p[c + 1]) / 3.0
            sz += ar * (p[a + 2] + p[b + 2] + p[c + 2]) / 3.0
        if sa <= 1e-12:
            return (0.0, 0.0, 0.0)
        return (sx / sa, sy / sa, sz / sa)


# ---------- 翼型 ----------

def naca4(m, p, t, n=N_WING_CIRC):
    """NACA 四位翼型，返回闭合的 (x, y) 列表（逆时针，含钝尾处闭合）。"""
    m = max(0.0, min(0.09, m))
    p = max(0.05, min(0.95, p)) if m > 0 else 0.4
    t = max(0.04, min(0.20, t))
    half = n // 2
    xs = []
    for i in range(half):
        beta = math.pi * i / (half - 1)          # 0..pi，余弦分布加密前缘
        xs.append(0.5 * (1 - math.cos(beta)))
    upper, lower = [], []
    for x in xs:
        yt = 5 * t * (0.2969 * math.sqrt(x) - 0.1260 * x - 0.3516 * x ** 2
                      + 0.2843 * x ** 3 - 0.1036 * x ** 4)
        if m > 1e-9:
            if x < p:
                yc = m / p ** 2 * (2 * p * x - x * x)
                dyc = 2 * m / p ** 2 * (p - x)
            else:
                yc = m / (1 - p) ** 2 * ((1 - 2 * p) + 2 * p * x - x * x)
                dyc = 2 * m / (1 - p) ** 2 * (p - x)
        else:
            yc, dyc = 0.0, 0.0
        th = math.atan(dyc)
        upper.append((x - yt * math.sin(th), yc + yt * math.cos(th)))
        lower.append((x + yt * math.sin(th), yc - yt * math.cos(th)))
    # 上表面 前缘→后缘，下表面 后缘→前缘（去掉重复的前缘点）
    pts = upper + list(reversed(lower[1:]))
    return pts


# 参数面板里的翼型名 → (弯度 m, 弯度位置 p, 厚度 t)
NACA_FALLBACK = (0.02, 0.40, 0.12)


def parse_airfoil(name, fallback=NACA_FALLBACK):
    """解析"NACA 四位"翼型名。

    写成独立函数是因为这里有个易错点：`NACA 0012` 的弯度为 0，
    弯度位置 p 必须替成 0.4，否则 naca4 里 m/p² 会除零。
    五位翼型（23012）不在此实现——参数面板也没提供，避免"选了但不起作用"。
    """
    txt = (name or "").strip().upper().replace("NACA", "").strip()
    if len(txt) == 4 and txt.isdigit():
        m = int(txt[0]) / 100.0
        p = int(txt[1]) / 10.0
        t = int(txt[2:]) / 100.0
        if 0.04 <= t <= 0.20:
            return m, (p if m > 0 else 0.40), t
    return fallback


# ---------- 基础形体 ----------

def _loft_rings(mesh, rings, closed=True):
    """把若干等长的环（点索引列表）放样成三角网格。"""
    m = len(rings)
    n = len(rings[0])
    for i in range(m - 1):
        a, b = rings[i], rings[i + 1]
        rng = range(n) if closed else range(n - 1)
        for j in rng:
            k = (j + 1) % n
            mesh.add_quad(a[j], a[k], b[k], b[j])
    # 首尾封口（扇形）
    if closed and n >= 3:
        c0 = mesh.add_point(*_ring_center(mesh, rings[0]))
        for j in range(n):
            mesh.add_tri(c0, rings[0][(j + 1) % n], rings[0][j])
        c1 = mesh.add_point(*_ring_center(mesh, rings[-1]))
        for j in range(n):
            mesh.add_tri(c1, rings[-1][j], rings[-1][(j + 1) % n])


def _ring_center(mesh, ring):
    sx = sy = sz = 0.0
    for idx in ring:
        sx += mesh.points[idx * 3]
        sy += mesh.points[idx * 3 + 1]
        sz += mesh.points[idx * 3 + 2]
    n = len(ring)
    return (sx / n, sy / n, sz / n)


def _ulaw(w, h, n, power=2.4):
    """超椭圆截面：[cos,sin]^(2/power)，power=2 为椭圆。"""
    out = []
    for i in range(n):
        a = 2 * math.pi * i / n
        c, s = math.cos(a), math.sin(a)
        x = math.copysign(abs(float(c)) ** (2.0 / power), c)
        y = math.copysign(abs(float(s)) ** (2.0 / power), s)
        out.append((float(x) * w / 2.0, float(y) * h / 2.0))
    return out


def build_fuselage(comp):
    """机身：沿 X 放样的超椭圆截面序列（机头在 x=0）。"""
    p = comp.params
    L = p["length"]
    # 头尾比例参数已删（2026-11-07）：收缩曲线退化为内部常量，
    # 外形完全由逐截面宽高决定。这里仍需要一条基准曲线来放样，
    # 所以用与 OpenVSP 路径同一套常量（默认构型外形不变）。
    from core.model.case import FUSELAGE_TAPER, fuselage_size_fallback
    nose, tail = FUSELAGE_TAPER
    # 「最大宽度/最大高度」已删成内部常量：基准宽高改由逐截面取最宽/最高的一截，
    # 与内核路径同一口径。这样解析后端和 OpenVSP 后端看到的是同一个外形来源。
    W, H = fuselage_size_fallback(p)
    # 截面数与原 OpenVSP 路径同一口径（sec_count）；n_sections 已废弃
    ns = max(3, int(p.get("sec_count", 3) or 3))

    # 站位：0 → 1，前段密、后段稀
    xs = [0.0, nose * 0.55, nose, 0.5, 1 - tail, 1.0]
    xs = sorted(set(round(v, 6) for v in xs))
    # 补充到 sec_count 个
    while len(xs) < ns:
        gaps = [(xs[i + 1] - xs[i], i) for i in range(len(xs) - 1)]
        gap, i = max(gaps)
        xs.insert(i + 1, round(xs[i] + gap / 2, 6))

    def scale(t):
        if t <= 1e-9:
            return 0.06                      # 机头留一个小截面，避免退化
        if t < nose:
            u = max(0.0, min(1.0, t / nose))  # 0..1
            return 0.06 + 0.94 * abs(math.sin(u * math.pi / 2)) ** 0.85
        if t > 1 - tail:
            u = max(0.0, min(1.0, (t - (1 - tail)) / tail))   # 0..1
            return 0.06 + 0.94 * abs(math.cos(u * math.pi / 2)) ** 0.75
        return 1.0

    mesh = Mesh(comp.name, (L / 2.0, 0.0, 0.0))
    mesh.role = comp.role
    rings = []
    # 中间截面的位置/宽高以逐截面参数为准（顺序与界面上的 #0 #1 #2 一致）
    mids = [(i, p.get("sec%d_xloc" % i), p.get("sec%d_width" % i),
             p.get("sec%d_height" % i))
            for i in range(1, max(1, ns) + 1)]
    mids = [(i, x, w_, h_) for (i, x, w_, h_) in mids if x is not None]
    mids.sort(key=lambda r: r[1])
    for t in xs:
        s = scale(t)
        x = t * L
        ws = W * s
        hs = H * s
        # 若该站位正好有逐截面参数，用参数值覆盖基准曲线
        for _i, mx, mw, mh in mids:
            if abs(float(mx) - t) < 1e-3:
                ws = float(mw) if mw is not None else ws
                hs = float(mh) if mh is not None else hs
                break
        # 中段吃水：机腹稍平
        ring = []
        for (dy, dz) in _ulaw(ws, hs, N_FUSE_CIRC):
            ring.append(mesh.add_point(x, dy, dz))
        rings.append(ring)
    _loft_rings(mesh, rings, closed=True)
    return mesh


def build_wing(comp):
    """翼面：沿展向放样的翼型截面。

    主翼/平尾沿 Y 放样（左右各半）；垂尾沿 Z 放样，截面在 XZ 平面内。
    """
    p = comp.params
    is_vtail = comp.role == "vtail"
    root_c = p["root_chord"]
    tip_c = p["tip_chord"]
    inc = math.radians(p.get("incidence", 0.0))
    tw = math.radians(p.get("twist", 0.0))
    sweep = math.radians(p["sweep"])
    # 展向分段数从"部件参数"改成了"显示区→网格密度"档位（2026-11-08）。
    # 解析后端按档位取一个等效值；老算例里残留的 spar_segments 仍然尊重。
    n_span = max(2, int(p.get("spar_segments", _QUALITY_SPAN.get(_QUALITY[0], 12))))
    # 翼型：主翼默认带弯度，尾翼默认对称（对称翼型零升力矩为零）
    fallback = (0.0, 0.40, 0.12) if comp.role != "main_wing" else NACA_FALLBACK
    m_cam, p_cam, t_thick = parse_airfoil(p.get("airfoil"), fallback)
    foil = naca4(m_cam, p_cam, t_thick, N_WING_CIRC)

    if is_vtail:
        span_total = p["height"]
        z0 = p["z_pos"]
        # 2026-11-14 起尾翼用绝对 X（arm 力臂口径已并入 x_pos）
        x0 = p.get("x_pos", 7.8)
        # 弦长方向需换算到机体 X：先用轴向投影求弦向包围盒
        # （后掠角的 tan 影响使实际 X 范围为 x0 ~ x0+root_c+tan(sweep)*height）
        mesh = Mesh(comp.name, (x0 + root_c * 0.5, 0.0, z0 + span_total / 2))
        mesh.role = comp.role
        n = n_span
        rings = []
        for i in range(n):
            f = i / (n - 1)                       # 0=根 1=顶
            z_abs = span_total * f
            chord = root_c + (tip_c - root_c) * f
            xle = x0 + math.tan(sweep) * z_abs
            ang = inc + tw * f
            ring = []
            for (cx, cy) in foil:
                x = xle + chord * (cx * math.cos(ang) - cy * math.sin(ang) * 0.0)
                # 翼型厚度沿 Y 方向（垂尾沿展向的水平偏移为 0，厚度在 Y）
                y = chord * cy
                z = z0 + z_abs
                ring.append(mesh.add_point(x, y, z))
            rings.append(ring)
        _loft_rings(mesh, rings, closed=True)
        return mesh

    span_total = p["span"]
    half = span_total / 2.0
    z0 = p.get("z_pos", 0.0)
    sweep = math.radians(p["sweep"])
    dihedral = math.radians(p.get("dihedral", 0.0))
    x0 = p.get("x_pos", 3.3)
    mesh = Mesh(comp.name, (x0 + root_c * 0.4, 0.0, z0))
    mesh.role = comp.role

    n = n_span
    rings = []
    for i in range(n):
        f = i / (n - 1)
        y_abs = max(half * f, 1e-4)
        chord = root_c + (tip_c - root_c) * f
        xle = x0 + math.tan(sweep) * y_abs
        zle = z0 + math.tan(dihedral) * y_abs
        ang = inc + tw * f
        ring = []
        for (cx, cy) in foil:
            # 先按弦向/厚度构造，再绕展向轴旋转安装角
            dx = chord * cx
            dz = chord * cy
            x = xle + dx * math.cos(ang) - dz * math.sin(ang)
            z = zle + dx * math.sin(ang) + dz * math.cos(ang)
            ring.append(mesh.add_point(x, y_abs, z))
        rings.append(ring)
    # 沿 +Y 放样后镜像到 -Y（左右对称）
    _loft_rings(mesh, rings, closed=False)
    _mirror_y(mesh)
    # 横向位置：镜像之后再整体平移，否则 _mirror_y 的对称面会跟着偏
    y0 = float(p.get("y_pos", 0.0) or 0.0)
    if abs(y0) > 1e-9:
        for i in range(1, len(mesh.points), 3):
            mesh.points[i] += y0
    return mesh


def _mirror_y(mesh):
    """把已建的 +Y 半边镜像到 -Y，并缝合中剖面。"""
    n_pts = len(mesh.points) // 3
    n_tris = len(mesh.tris) // 3
    # 记录中剖面（|y| < eps）的点映射，避免镜像后出现双层面
    eps = 1e-9
    mirror_map = {}
    for i in range(n_pts):
        y = mesh.points[i * 3 + 1]
        if abs(y) < eps:
            mirror_map[i] = i
        else:
            x, z = mesh.points[i * 3], mesh.points[i * 3 + 2]
            mirror_map[i] = mesh.add_point(x, -y, z)
    for t in range(n_tris):
        a, b, c = mesh.tris[t * 3:t * 3 + 3]
        ma, mb, mc = mirror_map[a], mirror_map[b], mirror_map[c]
        if ma == a and mb == b and mc == c:
            continue
        # 翻转绕序以保持外法线朝外
        mesh.add_tri(ma, mc, mb)


def build_pod(comp):
    """短舱：绕 X 轴旋转的轴对称体。"""
    p = comp.params
    L = p["length"]
    D = p["max_diameter"]
    # 头尾收缩比已从界面移除（OpenVSP 的 POD 只有 Length + FineRatio，
    # 这两个参数在内核路径下永远读不到）。解析兜底后端仍用它们塑形，
    # 但按"可选参数"处理：旧算例里可能还留着，新算例则没有。
    nr = p.get("nose_ratio", 0.35)
    tr = p.get("tail_ratio", 0.55)
    x0 = p["x_pos"]
    y0 = p["y_pos"]
    z0 = p["z_pos"]

    xs = [0.0]
    for i in range(1, 7):
        xs.append(nr * i / 6)
    xs.extend([0.45, 0.6, 0.75])
    xs.append(1 - tr)
    for i in range(1, 6):
        xs.append(1 - tr + tr * i / 5)
    xs = sorted(set(round(v, 6) for v in xs))

    def radius(t):
        if t < nr:
            u = t / nr
            return (D / 2) * max(0.05, math.sin(u * math.pi / 2) ** 0.7)
        if t > 1 - tr:
            u = (t - (1 - tr)) / tr
            return (D / 2) * max(0.04, 1 - u ** 1.3)
        return D / 2

    mesh = Mesh(comp.name, (x0 + L / 2, y0, z0))
    mesh.role = comp.role
    rings = []
    for t in xs:
        r = radius(t)
        x = x0 + t * L
        ring = []
        for i in range(N_POD_CIRC):
            a = 2 * math.pi * i / N_POD_CIRC
            ring.append(mesh.add_point(x, y0 + r * math.cos(a), z0 + r * math.sin(a)))
        rings.append(ring)
    _loft_rings(mesh, rings, closed=True)
    return mesh


def build_prop(comp):
    """螺旋桨的**解析预览**：一片扫掠桨盘（薄圆柱），不是真实桨叶。

    为什么不做真桨叶：桨叶是 OpenVSP PROP 的专有曲面（逐站位半径/弦长/扭转曲线
    加上厚度曲线），自研一份就等于另写一套几何内核，违反"OpenVSP 是唯一权威"。
    解析后端本来就是"没有 OpenVSP 时的降级预览"，这里只画扫掠圆，
    让用户至少能看到桨盘的位置与直径；真实桨叶只在 OpenVSP 后端出现。
    """
    p = comp.params
    D = float(p.get("max_diameter", 1.9))
    x0 = float(p.get("x_pos", 3.6))
    y0 = float(p.get("y_pos", 3.2))
    z0 = float(p.get("z_pos", -0.15))
    r = D / 2.0
    thick = max(0.01, D * 0.04)          # 桨盘厚度按直径取，纯为了看得见
    mesh = Mesh(comp.name, (x0, y0, z0))
    mesh.role = comp.role
    n = 48
    rings = []
    for xi in (x0 - thick / 2.0, x0 + thick / 2.0):
        ring = []
        for i in range(n):
            a = 2.0 * math.pi * i / n
            ring.append(mesh.add_point(xi, y0 + r * math.cos(a), z0 + r * math.sin(a)))
        rings.append(ring)
    _loft_rings(mesh, rings, closed=True)
    return mesh


# 解析后端的等效网格密度（与 OpenVSP 侧的 draft/standard/fine 对齐）
_QUALITY = ["standard"]
_QUALITY_SPAN = {"draft": 8, "standard": 12, "fine": 24}


def set_quality(level):
    _QUALITY[0] = level if level in _QUALITY_SPAN else "standard"


# 短舱（nacelle）在解析后端复用"绕 X 轴旋转体"的吊舱实现：这条路径只在
# 没有 OpenVSP 的机器上兜底，界面已标注"几何不可用于工程判断"，不必为它
# 再写一套独立的放样（多截面口径由内核路径负责，见 worker.build_nacelle）。
BUILDERS = {"fuselage": build_fuselage, "wing": build_wing, "pod": build_pod,
            "main_wing": build_wing, "htail": build_wing, "vtail": build_wing,
            "propeller": build_prop, "nacelle": build_pod}


def build_component(comp):
    fn = BUILDERS.get(comp.role)
    if fn is None:
        return None
    return fn(comp)


def build_case(case, quality=None):
    """构建整机。返回 (meshes, stats)。"""
    set_quality(quality or "standard")
    meshes = []
    for c in case.components:
        m = build_component(c)
        if m is not None:
            meshes.append(m)
    return meshes, summarize(meshes)


def summarize(meshes):
    """汇总几何摘要（界面与验收用）。"""
    if not meshes:
        return {"triangles": 0, "bbox": [0, 0, 0, 0, 0, 0], "wet_area_m2": 0.0,
                "envelope": {"length": 0.0, "span": 0.0, "height": 0.0}}
    xmin = ymin = zmin = float("inf")
    xmax = ymax = zmax = float("-inf")
    tris = 0
    area = 0.0
    for m in meshes:
        b = m.bbox()
        xmin, xmax = min(xmin, b[0]), max(xmax, b[1])
        ymin, ymax = min(ymin, b[2]), max(ymax, b[3])
        zmin, zmax = min(zmin, b[4]), max(zmax, b[5])
        tris += m.tri_count
        area += m.area()
    return {
        "triangles": tris,
        "bbox": [round(v, 4) for v in (xmin, xmax, ymin, ymax, zmin, zmax)],
        "wet_area_m2": round(area, 4),
        "envelope": {
            "length": round(xmax - xmin, 4),
            "span": round(ymax - ymin, 4),
            "height": round(zmax - zmin, 4),
        },
    }
