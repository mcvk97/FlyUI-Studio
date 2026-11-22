"""vsp3 → 参数模型（反解）。

**口径先说清楚**，否则下一个人会把它当"格式转换器"用：

1. 只映射 FlyUI 自己能表达的参数。表达不了的（自定义截面曲线、非 NACA 四位翼型、
   叠层几何、机身以外带 BOR 的件）逐条记进 report，**绝不静默丢件**。
2. `.vsp3` 仍是**派生物**（LIM-10）：导入后 case.json 才是事实源，
   下次导出按参数重建。在 OpenVSP 里手改原文件、再期望 FlyUI 跟着变，是不成立的。
3. 反解只做一次"落参"，**不走 set_param**：set_param 会触发硬联动
   （改机长搬尾翼、改翼展搬短舱），那是"用户编辑"的语义；
   从文件读进来的绝对位置必须原样落到参数里，否则每导一次件就漂一次。

实现上分两步：内核把 vsp3 读成"中性描述"（infra/kernel/worker.py:do_import），
这里把描述翻译成 Case。内核不认识 FlyUI 的 role，本模块不认识 OpenVSP 的 API。

2026-11-14 模板化改造（用户给的 5 份真实模型逼出来的 5 个坑）：

- **单位**：vsp3 不存模型单位（`LenUnit` 只是导出设置），737/F-16 等按英尺建模，
  S-97 按米。库内混用 → 必须以模板声明 `unit` 换算，否则差 3.28 倍。
- **基准归一化**：FlyUI 的机身没有位置参数（机身在核心里固定 0..L），
  所以必须把**主机身的 X/Y/Z** 当作偏移量，把整机平移到"机头在 x=0"。
  不这么做，F-16 的机身会留在 -25、机翼留在 -10，整机错位。
- **逐段值必须登记 `sec_touched`**：内核只写白名单里的逐段键，
  只往 params 里塞值等于没写（737 的翼尖小翼、F-16 的垂尾后掠都会静默丢失）。
- **件名要保留**：`VerticalTail`/`Inlet`/`Canopy` 反解成"垂尾/进气道/座舱"，
  自动编号的"主翼3"用户根本看不出是什么。
- **角色判定**：`Vert`/`Horz`/`V-tail`/`WingFin` 这些缩写必须认，
  原来只匹配 "vertical"/"horizontal"，737 的垂尾被当成主翼、平尾被当成垂尾。
"""

from __future__ import annotations

from core.errors import CommandError          # noqa: F401  （保持既有导入面）
from core.model.case import NACA4_RE, Case, param_spec

# OpenVSP XSec 形状码 → 界面形状名（与 worker.SHAPE_CODES 一一对应）
SHAPE_BY_CODE = {
    0: "点",       # XS_POINT
    1: "圆",       # XS_CIRCLE
    2: "椭圆",     # XS_ELLIPSE
    3: "超椭圆",   # XS_SUPER_ELLIPSE
    4: "圆角矩形",  # XS_ROUNDED_RECTANGLE
    5: "通用",     # XS_GENERAL_FUSE —— 2026-11-14 起支持（F-16 机身就是它）
}

# 形状 → 描述里的尺寸键（宽/高）。"圆"只有一个直径。
SHAPE_SIZE_KEYS = {
    "圆": (("diameter", ("Circle_Diameter", "Diameter")),),
    "通用": (("width", ("Width",)),
             ("height", ("Height",)),
             ("top_str", ("TopStr",)),
             ("bot_str", ("BotStr",)),
             ("low_str", ("LowStr",)),
             ("up_str", ("UpStr",)),
             ("corner_radius", ("CornerRad",)),
             ("max_width_loc", ("MaxWidthLoc",)),
             ("top_tan_angle", ("TopTanAngle",)),
             ("bot_tan_angle", ("BotTanAngle",)))
             + tuple((f"{k}_{f}", ("%s%s" % ({"top_l": "TopL", "top_r": "TopR",
                                              "bot_l": "BottomL", "bot_r": "BottomR"}[k],
                                             {"angle": "Angle", "curve": "Curve",
                                              "slew": "Slew",
                                              "strength": "Strength"}[f]),))
                    for k in ("top_l", "top_r", "bot_l", "bot_r")
                    for f in ("angle", "curve", "slew", "strength")),
    "椭圆": (("width", ("Ellipse_Width", "Width")),
             ("height", ("Ellipse_Height", "Height"))),
    # 超椭圆的方度指数以前没反解 → 截面退化成椭圆（m=n=2），
    # S-97 机身体积因此少了 17%（2026-11-15 修）。
    "超椭圆": (("width", ("Super_Width", "Width")),
               ("height", ("Super_Height", "Height")),
               ("m_exp", ("Super_M",)),
               ("n_exp", ("Super_N",)),
               ("m_exp_bot", ("Super_M_bot",)),
               ("n_exp_bot", ("Super_N_bot",)),
               ("max_width_loc", ("Super_MaxWidthLoc",)),
               ("top_bot_sym", ("Super_TopBotSym",))),
    # 圆角矩形的圆角/斜切以前没反解（默认圆角 0）→ 截面比源文件"方"，
    # 细长件体积偏大（737 发动机吊挂 29%，2026-11-15）。
    "圆角矩形": (("width", ("RoundedRect_Width", "Width")),
                 ("height", ("RoundedRect_Height", "Height")),
                 ("corner_radius", ("RoundRectXSec_Radius",)),
                 ("radius_br", ("RoundRectXSec_RadiusBR",)),
                 ("radius_bl", ("RoundRectXSec_RadiusBL",)),
                 ("radius_tl", ("RoundRectXSec_RadiusTL",)),
                 ("radius_sym", ("RoundedRect_RadiusSymmetryType",)),
                 ("skew", ("RoundRect_Skew",)),
                 ("vskew", ("RoundRect_VSkew",))),
}

# 机身截面里**无量纲**的字段：换算单位时不能乘缩放系数
# （否则丰满度 0.83 会变成 0.253，机身当场瘦一圈——2026-11-14 实测踩过）。
DIMLESS_SECTION_FIELDS = {"top_str", "bot_str", "low_str", "up_str",
                          "max_width_loc", "top_tan_angle", "bot_tan_angle",
                          "m_exp", "n_exp", "m_exp_bot", "n_exp_bot",
                          "top_bot_sym", "radius_sym", "skew", "vskew",
                          "keystone", "key_corner",
                          "top_l_angle", "top_l_curve", "top_l_slew", "top_l_strength",
                          "top_r_angle", "top_r_curve", "top_r_slew", "top_r_strength",
                          "bot_l_angle", "bot_l_curve", "bot_l_slew", "bot_l_strength",
                          "bot_r_angle", "bot_r_curve", "bot_r_slew", "bot_r_strength"}


# 角色判定优先级：机身要先落，尾翼的 arm 要靠主翼气动中心反推
ROLE_ORDER = {"fuselage": 0, "main_wing": 1, "htail": 2, "vtail": 3,
              "pod": 4, "nacelle": 5, "propeller": 6}

# 文件单位 → 米。vsp3 里没有单位字段，只能由模板声明。
UNIT_SCALES = {"m": 1.0, "ft": 0.3048, "in": 0.0254, "mm": 0.001}

# 名字关键词 → 翼面角色。**按顺序匹配**：先认垂尾，再认平尾，剩下的算主翼。
# "vert"/"horz" 这类缩写必须收：737 就叫他俩 Vert / Horz。
_VTAIL_WORDS = ("vertical", "vtail", "v-tail", "v tail", "vert", "fin",
                "rudder", "垂尾")
_HTAIL_WORDS = ("horizontal", "htail", "h-tail", "h tail", "horz", "stab",
                "elevator", "平尾")
# 这些名字听起来像翼面，其实是别的件的整流罩（S-97 的 Rotor_fair、起落架整流罩）
_FAIRING_WORDS = ("fair", "fairing", "strut", "support", "hub", "boom",
                  "pivot", "tank", "systems", "human", "cg", "aero", "ref_",
                  "gear", "tire", "origin")

# 未开发/不可定位的几何类型（用户 2026-11-14 确认：跳过并在报告里列明）
UNSUPPORTED_TYPES = ("stack", "custom", "blank", "human", "ellipsoid", "null",
                     "bodyofrevolution", "sphere", "prop")


# ---------------------------------------------------------------- 小工具

def _pv(geom, group, name, default=None):
    """读某个参数组里的一个值。"""
    return (geom.get("params") or {}).get(group, {}).get(name, default)


def _any(geom, name, default=None):
    """跨组找同名参数（OpenVSP 的组名不稳定，反解不能写死组）。"""
    for vals in (geom.get("params") or {}).values():
        if name in vals:
            return vals[name]
    return default


def _num(geom, name, default=0.0, group=None):
    v = _pv(geom, group, name) if group else _any(geom, name)
    if v is None:
        v = _any(geom, name)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def _shape_name(code, note, where):
    name = SHAPE_BY_CODE.get(int(code))
    if name is None:
        note("断面形状码 %s（%s）不在支持范围，按椭圆处理" % (code, where))
        return "椭圆"
    return name


def _airfoil_of(xsec, note, where):
    """截面曲线 → NACA 四位字符串。

    只认 XS_FOUR_SERIES（7）：厚度/弯度/弯度位置三个参数能一一对回
    NACA abcd。别的（六系列、CST、文件翼型）只能降级，且必须说明。

    2026-11-14 起界面支持任意 NACA 四位（`ParamSpec.free`），所以这里
    **原样带出** 0005/0010/0015/0018 这些原来被替换掉的翼型。
    """
    parms = xsec.get("parms") or {}
    thick = parms.get("ThickChord")
    camber = parms.get("Camber")
    loc = parms.get("CamberLoc")
    if thick is None:
        note("%s 的翼型不是四位系列，按默认 NACA 2412 生成" % where)
        return None
    try:
        if float(thick) < 0.005:
            # 厚度≈0 的是源文件的"翼尖收尾截面"（几何上退化成一条线），
            # 不是翼型。以前被下限夹成 NACA 0001 当真翼型写进去，
            # 737 主翼面板上显示的 0001 就是这么来的（2026-11-15 修）。
            return None
        t = int(round(float(thick) * 100))
        c = int(round(float(camber or 0.0) * 100))
        p = int(round(float(loc or 0.4) * 10))
    except (TypeError, ValueError):
        note("%s 的翼型参数读不出，按默认 NACA 2412 生成" % where)
        return None
    t = max(1, min(40, t))
    c = max(0, min(9, c))
    p = 0 if c == 0 else max(0, min(9, p))
    name = "NACA %d%d%02d" % (c, p, t)
    if not NACA4_RE.match(name):
        return None
    return name


def _name_role(name):
    """按件名判翼面角色；判不出来返回 None。"""
    low = (name or "").lower()
    if any(w in low for w in _VTAIL_WORDS):
        return "vtail"
    if any(w in low for w in _HTAIL_WORDS):
        return "htail"
    if any(w in low for w in _FAIRING_WORDS):
        return None                # 整流罩/支撑件，不算翼面
    return None


def _role_of(geom, note):
    """geom → 部件角色。先看名字，再看几何特征，都不行就丢掉。"""
    gtype = (geom.get("type") or "").lower()
    name = geom.get("name") or ""
    if gtype == "fuselage":
        return "fuselage"
    if gtype in ("pod", "bodyofrevolution"):
        return "pod"
    if gtype.startswith("prop"):
        return "propeller"
    # 自定义脚本几何（CustomGeom）：短舱/涵道/进气道这类件在 OpenVSP 里
    # 基本都是脚本做的（Duct.vsppart）。名字能认出来就按短舱收，认不出来丢掉。
    if gtype in ("custom", "customgeom") or gtype.startswith("custom"):
        low = name.lower()
        if any(w in low for w in ("duct", "nacelle", "engine", "inlet", "inletduct")):
            return "nacelle"
        return None
    if gtype != "wing":
        return None
    by_name = _name_role(name)
    if by_name:
        return by_name
    if any(w in name.lower() for w in _FAIRING_WORDS):
        return None
    # 名字没信息量就看姿态：绕 X 转 90° + 无平面镜像 → 垂尾
    rot = _num(geom, "X_Rotation", 0.0)
    sym = _num(geom, "Sym_Planar_Flag", 2.0)
    if abs(rot - 90.0) < 5.0 and abs(sym) < 0.5:
        return "vtail"
    return "main_wing"


def _clamp(role, key, value, params, note, where):
    """按参数声明的范围**检查**一次：越界只记，不改值。

    2026-11-14 改为不夹：机翼后掠 40°、垂尾 73°、V 尾上反 34.6°、风扇 24 叶
    这些真实模型里的量，一夹就变成"看起来反解成功、几何却不对"。
    界面范围（PARAM_SPECS.lo/hi）仍然只保护**手工输入**——
    文件里带进来的值属于既有事实，要原样保留，否则模板就不忠实了。
    """
    spec = param_spec(role, key, params)
    if spec is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    lo, hi = getattr(spec, "lo", None), getattr(spec, "hi", None)
    if lo is not None and v < lo:
        note("%s 的%s=%g 小于界面范围下限 %g，已按原值保留（界面范围只约束手工输入）"
             % (where, spec.cn, v, lo))
    elif hi is not None and v > hi:
        note("%s 的%s=%g 大于界面范围上限 %g，已按原值保留（界面范围只约束手工输入）"
             % (where, spec.cn, v, hi))
    return v


def _primary_fuselage(geoms, keep):
    """挑主机身：优先 spec 里声明成 fuselage 的第一件，否则取最长的机身。"""
    for g in geoms:
        if keep and keep.get(g.get("name")) == "fuselage":
            return g
    fus = [g for g in geoms if (g.get("type") or "").lower() == "fuselage"]
    if not fus:
        return None
    return max(fus, key=lambda g: _num(g, "Length", 0.0, group="Design"))


# ---------------------------------------------------------------- 各类部件

# 机身截面的「四象限塑形参数」（2026-11-17）。
#
# 为什么必须带上这一组：OpenVSP 的机身截面除了宽/高，还有每侧（上/下/左/右，
# 每侧分 L/R）的 角度 / 强度 / 曲率 三个量，共 24 个。它们控制的是**截面处曲面
# 怎么"离开"这个截面**，也就是机头那种"陡然鼓起来"的弧度。
# 不带的后果实测：737 机头在 x=0.06 m 内的半径只有 0.048 m（源文件 0.150），
# 整架飞机的机头被拉成一个尖锥——用户 2026-11-17 反馈"机头还是尖的"就是这个。
# 写回这 24 个值以后，同一段半径 0.149 m，与源文件一致。
#
# 它们不作为界面参数暴露（24×N 个数字没法调，也没人有调的需求），只作为
# "保真附加参数"跟着算例走：反解读出来 → 存进 params → 重建时原样写回。
_QUAD_SIDES = ("Top", "Bottom", "Left", "Right")
_QUAD_FIELDS = ("Angle", "Strength", "Curve", "Slew")


def _is_quad_key(name):
    """是不是"截面处曲面怎么走"的塑形参数。

    按名字认，不按白名单：每侧（上/下/左/右）各有 L/R 的 角度·强度·曲率·转折，
    外加一堆 "Set / *AngleEq" 开关和 Continuity——一共六十多个，而且 OpenVSP
    改版时会加新项，硬编码清单必然漏（2026-11-17 第一版只抄了 24 个值、没抄
    "LRAngleEq" 这类开关，结果 F-16 的通用机身截面被改坏，体积偏差 4%→17%）。
    """
    if name.startswith("Continuity"):
        return True
    for side in _QUAD_SIDES:
        if name.startswith(side) and any(f in name for f in _QUAD_FIELDS):
            return True
    return False


def _capture_quad(comp, idx, parms):
    """把一个截面的四象限塑形参数存进 params（键名 sec{idx}_quad）。"""
    if comp is None or not parms:
        return
    d = {}
    for k, v in parms.items():
        if not _is_quad_key(k):
            continue
        try:
            d[k] = round(float(v), 6)
        except (TypeError, ValueError):
            continue
    if d:
        comp.params["sec%d_quad" % idx] = d


def _map_fuselage(geom, put, note, sc, off, comp=None):
    length = _num(geom, "Length", 8.5, group="Design")
    put("length", length * sc, "长度")
    # 机身位置（2026-11-14）：主机身被归一化到 0，其余机身件（进气道/座舱盖/
    # 吊挂）保留相对主机的偏移。内核写这两个值时用相对模式，实测有效。
    put("x_pos", (_num(geom, "X_Location", 0.0) - off[0]) * sc, "X 位置")
    put("y_pos", (_num(geom, "Y_Location", 0.0) - off[1]) * sc, "Y 位置")
    put("z_pos", (_num(geom, "Z_Location", 0.0) - off[2]) * sc, "Z 位置")
    xsecs = geom.get("xsecs") or []
    if len(xsecs) < 3:
        note("机身只有 %d 个截面（至少 3 个），按默认截面铺开" % len(xsecs))
        return
    middle = xsecs[1:-1]
    n = len(middle)
    if n < 3:
        # 实测：源模型只有 1~2 个中间截面时，按 3 个重建更贴近原形
        # （三点放样会外鼓，1 个中间截面的座舱盖体积反而差 17%）。
        note("机身中间截面 %d 个（少于 3），按 3 个补齐放样" % n)
        n = 3
    elif n > 24:
        note("机身中间截面 %d 个，超过上限 24，只保留前 24 个" % n)
        n = 24
    put("sec_count", n, "截面数")

    for k in range(n):
        src = middle[k] if k < len(middle) else middle[-1]
        # 界面的逐站位键是 **1 起**：sec0 = 机头端点，sec1..secN = 中间截面，
        # sec{N+1} = 机尾端点。按 0 起写会把第一个截面塞进机头里（实测体积 +34%）。
        idx = k + 1
        parms = src.get("parms") or {}
        shape = _shape_name(src.get("shape"), note, "机身截面 #%d" % (k + 1))
        # 宽或高为 0 的截面是源文件里的"退化截面"（吊挂两端就是 0.396×0 的扁片）。
        # 按椭圆/矩形建会被参数下限夹成 5 cm 厚，细长件的体积因此偏大近三成
        # （737 发动机吊挂 28.7%，2026-11-15 修）。
        if shape in ("椭圆", "圆角矩形", "超椭圆", "通用"):
            w0 = float(src.get("width") or 0.0)
            h0 = float(src.get("height") or 0.0)
            if w0 <= 1e-6 or h0 <= 1e-6:
                shape = "点"
        put("sec%d_shape" % idx, shape, "截面形状")
        put("sec%d_xloc" % idx, float(parms.get("XLocPercent", (k + 1) / (n + 1.0))),
            "截面位置")
        # ZLocPercent / YLocPercent 的量纲都是"占机身长度的百分比"，换米要乘 length
        put("sec%d_yoff" % idx, float(parms.get("YLocPercent", 0.0)) * length * sc,
            "截面横向偏心")
        put("sec%d_zoff" % idx, float(parms.get("ZLocPercent", 0.0)) * length * sc,
            "截面垂向偏心")
        for field, names in SHAPE_SIZE_KEYS.get(shape, ()):
            val = None
            for nm in names:
                if nm in parms:
                    val = parms[nm]
                    break
            if val is None and field in ("width", "height"):
                val = src.get(field)
            if val is not None:
                k_sc = 1.0 if field in DIMLESS_SECTION_FIELDS else sc
                put("sec%d_%s" % (idx, field), float(val) * k_sc, "截面尺寸")
        for key, nm in (("fwd_cluster", "FwdCluster"), ("aft_cluster", "AftCluster")):
            if nm in parms:
                put("sec%d_%s" % (idx, key), float(parms[nm]), "截面聚类")
        # 四象限塑形（见 _QUAD_PARM_KEYS）：不暴露给界面，但要跟着算例走
        _capture_quad(comp, idx, parms)

    # 机头 / 机尾端截面：只接受"形状 + 该形状尺寸"（端盖选项实测无效，不做）
    for tail, src in ((0, xsecs[0]), (n + 1, xsecs[-1])):
        shape = _shape_name(src.get("shape"), note, "机身端截面")
        # 端截面同理：宽或高为 0 是"退化截面"，按形状建会被下限夹厚
        # （737 吊挂两端是 0.12×0 / 1.22×0 的扁片，夹成 5 cm 后体积多 29%）。
        if shape in ("椭圆", "圆角矩形", "超椭圆", "通用"):
            w0 = float(src.get("width") or 0.0)
            h0 = float(src.get("height") or 0.0)
            if w0 <= 1e-6 or h0 <= 1e-6:
                shape = "点"
        put("sec%d_shape" % tail, shape, "端截面形状")
        parms = src.get("parms") or {}
        for field, names in SHAPE_SIZE_KEYS.get(shape, ()):
            val = next((parms[nm] for nm in names if nm in parms), None)
            if val is not None:
                k_sc = 1.0 if field in DIMLESS_SECTION_FIELDS else sc
                put("sec%d_%s" % (tail, field), float(val) * k_sc, "端截面尺寸")
        if "XLocPercent" in parms:
            put("sec%d_xloc" % tail, float(parms["XLocPercent"]), "端截面位置")
        # 端截面的 Y/Z 位置（2026-11-22）：与中间截面同口径，百分比 × 机身长。
        # 不读回来，机头下垂 / 偏置这类特征一改参数就丢了。
        for _f, _nm in (("yoff", "YLocPercent"), ("zoff", "ZLocPercent")):
            if _nm in parms:
                put("sec%d_%s" % (tail, _f),
                    float(parms[_nm]) * length * sc, "端截面位置")
        _capture_quad(comp, tail, parms)


def _map_wing(geom, role, put, ctx, note, where, sc, off):
    sections = geom.get("sections") or []
    xsecs = geom.get("xsecs") or []
    total_span = _num(geom, "TotalSpan", 0.0, group="WingGeom")
    if total_span <= 0:
        # 有的文件只存半展（XSec_1.Span），补一次
        total_span = 2.0 * (sections[0].get("Span") or 0.0) if sections else 0.0
    if role == "vtail":
        put("height", total_span * sc or 1.6, "垂尾高度")
    else:
        put("span", total_span * sc or 11.0, "翼展")

    n = max(1, len(sections) or len(xsecs) - 1)
    put("sec_count", n, "段数")
    if sections:
        first = sections[0]
        put("root_chord", (first.get("Root_Chord") or 1.0) * sc, "根弦")
        put("tip_chord", (sections[-1].get("Tip_Chord") or 0.6) * sc, "梢弦")
        put("sweep", first.get("Sweep") or 0.0, "后掠")
        if role != "vtail":
            put("dihedral", first.get("Dihedral") or 0.0, "上反")
        put("twist", first.get("Twist") or 0.0, "扭转")
        # 翼面有 n+1 个站位（0 = 根，n = 梢）。界面的键只能写到站位 0..n-1
        # （`sec{s}_airfoil` = 第 s 段，落在站位 s-1），**梢部站位只能靠整体翼型**。
        # 所以：整体翼型取梢部站位的值，再逐段覆盖前面的站位——
        # 这样 n+1 个站位全都能对上（F-16 翼根 5%、翼尖 10% 因此才不失真）。
        afs = [_airfoil_of(x, note, "%s 第 %d 站位" % (where, i))
               for i, x in enumerate(xsecs)]
        if len(afs) > n + 1:
            afs = afs[:n + 1]
        if any(afs):
            # 整体翼型 = **梢部**（最后一个有翼型的站位），与内核的覆盖规则
            # 一致（整体先铺、逐段再盖）。收尾薄截面已在 _airfoil_of 里排除，
            # 所以这里拿到的是真正的梢部翼型，不是 0001。
            put("airfoil", next((a for a in reversed(afs) if a), ""), "翼型")
        for s in sections:
            i = int(s.get("index") or 1)
            if i > n:
                break
            # 单段件的逐段展长不写：内核在"该键未被用户改过"时会按整体参数自己算，
            # 而垂尾的逐段展长口径（Span=全高）与界面初值（半高）本来就不一致，
            # 写进去只会让参数表显示和原算例不一样，几何却一模一样。
            if "Span" in s and n > 1:
                put("sec%d_span" % i, s["Span"] * sc, "段展长")
            if i == 1 and "Root_Chord" in s:
                put("sec%d_root_chord" % i, s["Root_Chord"] * sc, "段根弦")
            if "Tip_Chord" in s:
                put("sec%d_tip_chord" % i, s["Tip_Chord"] * sc, "段梢弦")
            fields = [("sweep", "Sweep")]
            if role != "vtail":     # 垂尾没有上反/扭转这两个整体参数
                fields += [("dihedral", "Dihedral"), ("twist", "Twist")]
            for f, nm in fields:
                if nm in s:
                    put("sec%d_%s" % (i, f), s[nm], "段参数")
            if i - 1 < len(afs) and afs[i - 1]:
                put("sec%d_airfoil" % i, afs[i - 1], "段翼型")
    elif xsecs:
        note("%s 读不到逐段参数，按整体参数等比铺开" % where)

    # 位置：翼面/垂尾用 x_pos/z_pos（速度快的路径），尾翼用 arm 反推
    x_le = _num(geom, "X_Location", 0.0)
    # 横向偏移只有**单侧件**（垂尾）才有意义；主翼/平尾是镜像件，
    # 模型层已无 y_pos 参数，写进去只会成为无效键。
    if role == "vtail":
        put("y_pos", (_num(geom, "Y_Location", 0.0) - off[1]) * sc, "Y 位置")
    elif abs(_num(geom, "Y_Location", 0.0) - off[1]) > 1e-6:
        note("%s 在原模型里横向偏移 %.3f（镜像件不保留横向偏移，已归零）"
             % (where, (_num(geom, "Y_Location", 0.0) - off[1]) * sc))
    put("z_pos", (_num(geom, "Z_Location", 0.0) - off[2]) * sc, "Z 位置")
    if role in ("htail", "vtail"):
        # 尾翼用**绝对 X**（2026-11-14 起，与主翼同一口径）。
        put("x_pos", (x_le - off[0]) * sc, "X 位置")
        if role == "vtail":
            # 布局：**默认单侧**（2026-11-15 校正）。
            # 源文件里 Sym_Planar_Flag=2 的垂尾（S-97 就是）在原模型里仍然只画出
            # 一片（实测源 bbox y 2.35~2.45 只有一片；CompGeom 的两行是同一片
            # 被对称面拆成的左右两半）。照抄 flag 会让我们建出**第二片**，
            # 体积直接 +87%。真正双垂尾的模型，源文件就是**两个独立 geometric**，
            # 会各自映射成一个「垂尾」部件，不需要靠镜像。
            flag = _num(geom, "Sym_Planar_Flag", 0.0)
            put("sym", "单侧", "布局")
            if abs(flag) >= 1.0:
                note("%s 在源文件里开着镜像，但按单侧垂尾重建"
                     "（镜像会在对侧再长一片，与源模型不符）" % where)
    else:
        put("x_pos", (x_le - off[0]) * sc, "X 位置")
        put("incidence", _num(geom, "Y_Rotation", 0.0), "安装角")
        # 主翼气动中心供尾翼反解使用（与 worker._wing_ac 同一公式）。
        # **只认第一片主翼**：多片主翼的模型（倾斜翼的前翼 + 后翼）里，
        # 后翼会把基准顶掉，尾翼力臂就变成负数、被夹到下限。
        if ctx.get("wing_ac") is None:
            rc = (sections[0].get("Root_Chord") if sections else None) or 1.6
            ctx["wing_ac"] = (x_le - off[0]) * sc + 0.25 * float(rc) * sc


def _map_pod(geom, put, note, sc, off):
    length = _num(geom, "Length", 2.6, group="Design")
    fine = _num(geom, "FineRatio", 0.0, group="Design")
    # FineRatio = 长度 / 半径（实测：L=1.8、D=0.85 时 FineRatio=4.235），
    # 不是长细比 L/D——按 L/FineRatio 算会把直径砍一半。
    diameter = 2.0 * length / fine if fine > 0 else _num(geom, "Diameter", 0.85)
    put("length", length * sc, "长度")
    put("max_diameter", diameter * sc, "最大直径")
    put("x_pos", (_num(geom, "X_Location", 3.6) - off[0]) * sc, "X 位置")
    put("y_pos", (_num(geom, "Y_Location", 3.2) - off[1]) * sc, "Y 位置")
    put("z_pos", (_num(geom, "Z_Location", -0.15) - off[2]) * sc, "Z 位置")


def _map_nacelle(geom, put, note, sc, off):
    """脚本自定义几何（Duct 这类）→ 短舱参数（2026-11-16）。

    为什么要单独一条：源 b737 的发动机短舱是 OpenVSP 的 CustomGeom
    （CustomScripts/Duct.vsppart，11 个 NACA 四位翼型截面沿环形脊线放样）。
    它的参数是 Width/Height/Chord/ThickChord 这一套"脊线 + 翼型"口径，
    跟我们"唇口/最大直径/尾喷"三尺寸不是同一种描述，逐参数对照没有意义。
    所以只能按包围盒反推外形：

        长度        ← BBox.X_Len
        最大直径    ← BBox.Z_Len（短舱是回转体，垂向跨度就是最大直径）
        唇口直径    ← 0.75 × 最大直径（脚本没暴露唇口，按真实涡扇的比例给初值）
        尾喷直径    ← 0.55 × 最大直径（同上）
        位置        ← BBox.X_Min 是唇口前缘，比 XForm.X_Location 可靠
                      （自定义几何的 XForm 常是 0，实际位置由脚本算出来）

    镜像件只给"正的一侧"：源文件的 Duct 是 Sym_Planar_Flag=2，一个件管左右两个，
    这里取外侧边缘减去半径得到轴线位置。
    """
    bb = (geom.get("params") or {}).get("BBox") or {}
    x_len = float(bb.get("X_Len") or 0.0)
    z_len = float(bb.get("Z_Len") or 0.0)
    dmax = z_len * sc if z_len > 0 else 2.2
    length = x_len * sc if x_len > 0 else 3.8
    if x_len <= 0 or z_len <= 0:
        note("%s 的包围盒缺失，短舱尺寸按默认值（长 3.8 / 直径 2.2）" % (
            geom.get("name") or "?"))
    put("length", length, "长度")
    put("max_diameter", dmax, "最大直径")
    put("lip_diameter", dmax * 0.75, "唇口直径")
    put("exit_diameter", dmax * 0.55, "尾喷直径")
    note("%s 是脚本自定义几何，按包围盒反推成短舱：长 %.2f m、直径 %.2f m，"
         "唇口/尾喷按最大直径的 0.75/0.55 推算" % (
             geom.get("name") or "?", length, dmax))

    x_min = float(bb.get("X_Min") or 0.0)
    put("x_pos", (x_min - off[0]) * sc, "X 位置")
    sym = abs(_num(geom, "Sym_Planar_Flag", 0.0)) >= 1.0
    y_min = float(bb.get("Y_Min") or 0.0)
    y_max = float(bb.get("Y_Max", (bb.get("Y_Min") or 0.0) + (bb.get("Y_Len") or 0.0)))
    if sym:
        # 镜像件：Y 跨度是"左右两件"的总跨度，轴线在"外缘 − 半径"处
        outer = max(abs(y_min), abs(y_max)) * sc
        put("y_pos", outer - dmax / 2.0, "Y 位置")
    else:
        put("y_pos", ((y_min + y_max) / 2.0 - off[1]) * sc, "Y 位置")
    z_min = float(bb.get("Z_Min") or 0.0)
    # Z_Min 是短舱最低点，轴线在"最低点 + 半径"处（回转体）
    put("z_pos", (z_min - off[2]) * sc + dmax / 2.0, "Z 位置")
    put("sym", "左右对称" if sym else "单侧", "布局")


def _map_prop(geom, put, note, sc, off):
    put("max_diameter", _num(geom, "Diameter", 1.9) * sc, "直径")
    blades = int(round(_num(geom, "NumBlade", 3.0))) or 3
    if blades > 12:
        # 12 叶是参数表的上限（再多几何面数爆）。源文件 24 叶的风扇按 12 叶建，
        # 参数表里也存 12——存 24 会让面板显示越界值、而几何是 12，读数就成了假的。
        note("螺旋桨原为 %d 叶，按 12 叶上限重建" % blades)
        blades = 12
    put("num_blade", max(2, blades), "叶片数")
    put("beta34", _num(geom, "Beta34", 25.0), "桨距角")
    put("precone", _num(geom, "Precone", 0.0), "预锥角")
    # 桨盘朝向：源文件用 Y_Rotation 表达（0=竖直桨盘，90=水平桨盘）。
    # 不带上这个值，旋翼会被建成"两片竖立的大风扇"（S-97 高度差 200%）。
    put("disc_tilt", _num(geom, "Y_Rotation", 0.0), "桨盘倾角")
    # 桨的镜像状态：源文件用 Sym_Planar_Flag 表达（JOBY 三个桨都是 2）。
    # 与垂尾不同，桨的镜像**确实**会画出左右两片（源翼展 14.20 就是这么来的），
    # 所以这里如实带上。
    put("sym", "左右对称" if abs(_num(geom, "Sym_Planar_Flag", 0.0)) >= 1.0
        else "单侧", "布局")
    put("rotate", _num(geom, "Rotate", 0.0), "安装角")
    put("x_pos", (_num(geom, "X_Location", 3.6) - off[0]) * sc, "X 位置")
    put("y_pos", (_num(geom, "Y_Location", 3.2) - off[1]) * sc, "Y 位置")
    put("z_pos", (_num(geom, "Z_Location", -0.15) - off[2]) * sc, "Z 位置")


def _map_mass(comp, geom, note, where):
    """密度 → 材料 / 手工密度。

    vsp3 里的 Density 是**等效体积密度**（薄壁件在导出时已按"面质量÷体积"折算过），
    所以这里只能按体积密度落，无法还原"单位面积质量"这个口径。
    能对上材料库的密度就顺手填材料名，方便用户在界面上看懂。
    """
    rho = _num(geom, "Density", 0.0, group="Mass_Props")
    if rho <= 0 or abs(rho - 1.0) < 1e-9:
        note("%s 的密度未随文件带入（Density=1.0），按默认材料计算" % where)
        return
    from core.model.case import MATERIALS
    for name, m in MATERIALS.items():
        if abs(float(m.get("rho", 0)) - rho) < 0.5:
            comp.material = name
            return
    comp.density = float(rho)
    note("%s 的密度 %.0f kg/m³ 未匹配到材料库，已按手工密度带入" % (where, rho))


# ---------------------------------------------------------------- 入口

def map_descriptor(info, name=None, spec=None):
    """中性描述 → (Case, report)。

    spec（模板声明，可空）:
        {"unit": "ft",                # 文件单位，默认 m
         "parts": [{"geom": "Wing", "role": "main_wing", "name": "主翼"}, ...],
         "skip": ["Inlet", "Canopy"]}

    report = {"mapped": 落了几件, "dropped": [未识别条目],
              "notes": [降级说明], "skipped": [模板声明跳过的件],
              "unit": "ft", "scale": 0.3048, "offset": [x, y, z]}
    """
    geoms = list(info.get("geoms") or [])
    notes, dropped, skipped = [], [], []
    spec = spec or {}
    unit = (spec.get("unit") or "m").lower()
    sc = float(spec.get("scale") or UNIT_SCALES.get(unit, 1.0))
    parts = spec.get("parts") or []
    keep = {}
    for p in parts:
        if p.get("geom"):
            keep[p["geom"]] = p

    # 跳过清单允许两种写法："Inlet" 或 {"geom": "Inlet", "why": "..."}。
    # 带 why 的会原样进报告，界面上就能写清"为什么这件没进来"。
    declared_skip = {}
    for s in spec.get("skip") or []:
        if isinstance(s, dict):
            declared_skip[s.get("geom")] = s.get("why") or ""
        else:
            declared_skip[str(s)] = ""

    def note(text):
        if text not in notes:
            notes.append(text)

    # **同名件必须按出现顺序配对**：倾斜翼模型里八个旋翼全叫
    # Optimum_Hovering_Rotor_Nb_5，按名字查表会让"旋翼1..8"全落到第一件上，
    # 其余七件被当"模板未纳入"丢掉。这里给每件预先分配一个声明条目。
    from collections import defaultdict, deque
    queues = defaultdict(deque)
    for i, p in enumerate(parts):
        queues[p.get("geom")].append((i, p))
    assigned = {}
    for idx, g in enumerate(geoms):
        q = queues.get(g.get("name"))
        if q:
            assigned[idx] = q.popleft()

    case = Case(name=name or "导入算例")
    ctx = {}

    # 基准偏移：主机身的位置。机身没有位置参数，只能把整机平移到机头原点。
    primary = _primary_fuselage(geoms, keep)
    if primary is None:
        off = (0.0, 0.0, 0.0)
    else:
        off = (_num(primary, "X_Location", 0.0),
               _num(primary, "Y_Location", 0.0),
               _num(primary, "Z_Location", 0.0))
        if abs(off[0]) + abs(off[1]) + abs(off[2]) > 1e-9:
            note("以主机身「%s」为基准，整机平移到机头原点（原偏移 %s）"
                 % (primary.get("name") or "?", "%.3f/%.3f/%.3f" % off))
    if abs(sc - 1.0) > 1e-12:
        note("按 %s 建模，尺寸已换算为米（×%g）" % (unit, sc))

    def order_key(pair):
        idx, g = pair
        hit = assigned.get(idx)
        if hit is not None:
            return hit[0]
        if keep:
            return 1000                  # 模板没纳入的排最后（它们反正会被跳过）
        return 100 + ROLE_ORDER.get(_role_of(g, note) or "", 9)

    # 引擎会把件按"机身先、翼面后"排；模板则按声明顺序，用户看到的树才符合预期
    for idx, geom in sorted(list(enumerate(geoms)), key=order_key):
        gname = geom.get("name") or ""
        gtype = geom.get("type") or "未知类型"
        label = gname or ("%s#%d" % (gtype, geom.get("index") or 0))
        want = assigned.get(idx)
        want = want[1] if want else None

        if gname in declared_skip and want is None:
            why = declared_skip[gname]
            skipped.append("%s（%s）%s" % (label, gtype, "：" + why if why else ""))
            continue

        if keep:
            if want is None:
                skipped.append("%s（%s，模板未纳入）" % (label, gtype))
                continue
            role = want.get("role")
            if role not in ROLE_ORDER:
                dropped.append("%s（%s，角色 %s 不支持）" % (label, gtype, role))
                continue
        else:
            role = _role_of(geom, note)
            if role is None:
                dropped.append("%s（%s）" % (label, gtype))
                continue

        comp = case.add_component(role)
        if want is not None and want.get("name"):
            comp.name = want["name"]
        elif gname:
            comp.name = gname
        # OpenVSP 的 "Shown" 集 ↔ 部件的可见性：文件里被隐藏的件，导进来也保持隐藏，
        # 否则用户会以为"这个件丢了"（或反过来以为它本来是显示的）。
        comp.visible = bool(geom.get("shown", True))

        def put(key, value, what=""):
            """落一个参数：选项类按 choices 校验，数值类夹到声明的范围。

            **不走 case.set_param**：那条路径带硬联动（改机长搬尾翼、改翼展搬短舱），
            是"用户编辑"的语义。从文件读进来的绝对位置必须原样落地。
            """
            spec_i = param_spec(role, key, comp.params)
            if spec_i is None:
                # 该角色没有这个参数（如平尾/垂尾的整体扭转只存在于逐段里）：
                # 值为 0 时说明本来就是默认状态，不必打扰用户
                try:
                    if abs(float(value)) > 1e-9:
                        note("%s 的 %s=%g 无法映射（该部件没有对应参数）"
                             % (label, key, float(value)))
                except (TypeError, ValueError):
                    if value:
                        note("%s 的 %s 无法映射（该部件没有对应参数）" % (label, key))
                return
            if isinstance(value, str):
                choices = getattr(spec_i, "choices", None)
                if choices and value not in choices and not getattr(spec_i, "free", False):
                    note("%s 的%s「%s」不在支持选项内，按默认值生成"
                         % (label, what or key, value))
                    return
                comp.params[key] = value
                return
            v = _clamp(role, key, value, comp.params, note, label)
            if v is not None:
                comp.params[key] = v

        if role == "fuselage":
            # 只有**主机身**才抄四象限塑形参数：座舱盖/吊挂/进气道这些件在
            # FlyUI 里是按尺寸近似的（截面数、端部处理都对不上原件），把原件的
            # 塑形参数硬套上去反而更歪（F-16 座舱盖体积 4%→17.5%，2026-11-17 实测）。
            _map_fuselage(geom, put, note, sc, off,
                          comp if geom is primary else None)
        elif role in ("main_wing", "htail", "vtail"):
            _map_wing(geom, role, put, ctx, note, label, sc, off)
        elif role == "pod":
            _map_pod(geom, put, note, sc, off)
        elif role == "nacelle":
            _map_nacelle(geom, put, note, sc, off)
        elif role == "propeller":
            _map_prop(geom, put, note, sc, off)
        _map_mass(comp, geom, note, label)

        # 逐段值必须登记白名单，否则内核按"整体参数"重建，翼尖小翼/后掠静默丢失
        if role in ("main_wing", "htail", "vtail"):
            keys = sorted(k for k in comp.params
                          if k.startswith("sec") and k[3:4].isdigit()
                          and "_" in k)
            if keys:
                comp.params["sec_touched"] = keys

    # 模板声明的「自带相交」：geom 名对 → 部件名对。
    # 说明为什么要在反解这里做：几何相交是模板的固有属性（机舱盖压在机身
    # 背脊上、进气道贴机身侧下方），得跟着模板进来；用户自己搭的算例没有
    # 这个声明，报了就是真问题。
    pairs = spec.get("intersections") or []
    if pairs:
        by_geom, all_names = {}, set()
        for idx, item in assigned.items():
            nm = item[1].get("name") if isinstance(item, tuple) else None
            geom_name = (geoms[idx].get("name") or "") if idx < len(geoms) else ""
            if not nm:
                continue
            all_names.add(nm)
            if geom_name:
                by_geom.setdefault(geom_name, []).append(nm)

        def _expand(tag):
            """声明里可以写部件名（精确）也可以写 geom 名（展开成同名全部件）。"""
            if tag in all_names:
                return [tag]
            return by_geom.get(tag) or []

        for a, b in pairs:
            for na in _expand(a):
                for nb in _expand(b):
                    if na != nb and [na, nb] not in case.known_pairs:
                        case.known_pairs.append([na, nb])

    case._drop_deprecated_params()
    return case, {"mapped": len(case.components), "dropped": dropped,
                  "notes": notes, "skipped": skipped,
                  "unit": unit, "scale": sc, "offset": list(off),
                  "geoms": len(geoms)}
