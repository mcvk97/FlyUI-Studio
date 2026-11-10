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
"""

from __future__ import annotations

from core.errors import CommandError
from core.model.case import Case, param_spec

# OpenVSP XSec 形状码 → 界面形状名（与 worker.SHAPE_CODES 一一对应）
SHAPE_BY_CODE = {
    0: "点",       # XS_POINT
    1: "圆",       # XS_CIRCLE
    2: "椭圆",     # XS_ELLIPSE
    3: "超椭圆",   # XS_SUPER_ELLIPSE
    4: "圆角矩形",  # XS_ROUNDED_RECTANGLE
}

# 形状 → 描述里的尺寸键（宽/高）。"圆"只有一个直径。
SHAPE_SIZE_KEYS = {
    "圆": (("diameter", ("Circle_Diameter", "Diameter")),),
    "椭圆": (("width", ("Ellipse_Width", "Width")),
             ("height", ("Ellipse_Height", "Height"))),
    "超椭圆": (("width", ("Super_Width", "Width")),
               ("height", ("Super_Height", "Height"))),
    "圆角矩形": (("width", ("RoundedRect_Width", "Width")),
                 ("height", ("RoundedRect_Height", "Height"))),
}

# 角色判定优先级：机身要先落，尾翼的 arm 要靠主翼气动中心反推
ROLE_ORDER = {"fuselage": 0, "main_wing": 1, "htail": 2, "vtail": 3,
              "pod": 4, "propeller": 5}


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
    """
    parms = xsec.get("parms") or {}
    thick = parms.get("ThickChord")
    camber = parms.get("Camber")
    loc = parms.get("CamberLoc")
    if thick is None:
        note("%s 的翼型不是四位系列，按默认 NACA 2412 生成" % where)
        return None
    try:
        t = int(round(float(thick) * 100))
        c = int(round(float(camber or 0.0) * 100))
        p = int(round(float(loc or 0.4) * 10))
    except (TypeError, ValueError):
        note("%s 的翼型参数读不出，按默认 NACA 2412 生成" % where)
        return None
    p = max(0, min(9, p))
    if c == 0:
        p = 0          # 对称翼型（弯度 0）不要拼出 "0412" 这种不存在的型号
    return "NACA %d%d%02d" % (c, p, t)


def _role_of(geom, note):
    """geom → 部件角色。先看名字，再看几何特征，都不行就丢掉。"""
    gtype = (geom.get("type") or "").lower()
    name = (geom.get("name") or "").lower()
    if gtype == "fuselage":
        return "fuselage"
    if gtype in ("pod", "bodyofrevolution"):
        return "pod"
    if gtype.startswith("prop"):
        return "propeller"
    if gtype != "wing":
        return None
    if "vtail" in name or "vertical" in name or "垂尾" in name:
        return "vtail"
    if "htail" in name or "horizontal" in name or "平尾" in name:
        return "htail"
    if "main_wing" in name or "wing" in name:
        return "main_wing"
    # 名字没信息量就看姿态：绕 X 转 90° + 无平面镜像 → 垂尾
    rot = _num(geom, "X_Rotation", 0.0)
    sym = _num(geom, "Sym_Planar_Flag", 2.0)
    if abs(rot - 90.0) < 5.0 and abs(sym) < 0.5:
        return "vtail"
    return "main_wing"


def _clamp(role, key, value, params, note, where):
    """按参数声明的范围夹一次。越界不报错但要记，否则几何会静默变形。"""
    spec = param_spec(role, key, params)
    if spec is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    lo, hi = getattr(spec, "min", None), getattr(spec, "max", None)
    if lo is not None and v < lo:
        note("%s 的 %s=%g 低于下限 %g，已夹到下限量" % (where, spec.key, v, lo))
        v = lo
    if hi is not None and v > hi:
        note("%s 的 %s=%g 高于上限 %g，已夹到上限量" % (where, spec.key, v, hi))
        v = hi
    return v


# ---------------------------------------------------------------- 各类部件

def _map_fuselage(geom, put, note):
    length = _num(geom, "Length", 8.5, group="Design")
    put("length", length, "长度")
    xsecs = geom.get("xsecs") or []
    if len(xsecs) < 3:
        note("机身只有 %d 个截面（至少 3 个），按默认截面铺开" % len(xsecs))
        return
    middle = xsecs[1:-1]
    n = len(middle)
    if n < 3:
        note("机身中间截面 %d 个，少于下限 3，已补齐为 3（按等分插值）" % n)
        n = 3
    elif n > 12:
        note("机身中间截面 %d 个，超过上限 12，只保留前 12 个" % n)
        n = 12
    put("sec_count", n, "截面数")

    for k in range(n):
        src = middle[k] if k < len(middle) else middle[-1]
        # 界面的逐站位键是 **1 起**：sec0 = 机头端点，sec1..secN = 中间截面，
        # sec{N+1} = 机尾端点。按 0 起写会把第一个截面塞进机头里（实测体积 +34%）。
        idx = k + 1
        parms = src.get("parms") or {}
        shape = _shape_name(src.get("shape"), note, "机身截面 #%d" % (k + 1))
        put("sec%d_shape" % idx, shape, "截面形状")
        put("sec%d_xloc" % idx, float(parms.get("XLocPercent", (k + 1) / (n + 1.0))),
            "截面位置")
        put("sec%d_zoff" % idx, float(parms.get("ZLocPercent", 0.0)) * length,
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
                put("sec%d_%s" % (idx, field), float(val), "截面尺寸")
        for key, nm in (("fwd_cluster", "FwdCluster"), ("aft_cluster", "AftCluster")):
            if nm in parms:
                put("sec%d_%s" % (idx, key), float(parms[nm]), "截面聚类")

    # 机头 / 机尾端截面：只接受"形状 + 该形状尺寸"（端盖选项实测无效，不做）
    for tail, src in ((0, xsecs[0]), (n + 1, xsecs[-1])):
        shape = _shape_name(src.get("shape"), note, "机身端截面")
        put("sec%d_shape" % tail, shape, "端截面形状")
        parms = src.get("parms") or {}
        for field, names in SHAPE_SIZE_KEYS.get(shape, ()):
            val = next((parms[nm] for nm in names if nm in parms), None)
            if val is not None:
                put("sec%d_%s" % (tail, field), float(val), "端截面尺寸")


def _map_wing(geom, role, put, ctx, note, where):
    sections = geom.get("sections") or []
    xsecs = geom.get("xsecs") or []
    total_span = _num(geom, "TotalSpan", 0.0, group="WingGeom")
    if total_span <= 0:
        # 有的文件只存半展（XSec_1.Span），补一次
        total_span = 2.0 * (sections[0].get("Span") or 0.0) if sections else 0.0
    if role == "vtail":
        put("height", total_span or _num(geom, "TotalSpan", 1.6), "垂尾高度")
    else:
        put("span", total_span or 11.0, "翼展")

    n = max(1, len(sections) or len(xsecs) - 1)
    put("sec_count", n, "段数")
    if sections:
        first = sections[0]
        put("root_chord", first.get("Root_Chord", 1.0), "根弦")
        put("tip_chord", sections[-1].get("Tip_Chord", 0.6), "梢弦")
        if role != "vtail":
            put("sweep", first.get("Sweep", 0.0), "后掠")
            put("dihedral", first.get("Dihedral", 0.0), "上反")
        else:
            put("sweep", first.get("Sweep", 0.0), "后掠")
        put("twist", first.get("Twist", 0.0), "扭转")
        for s in sections:
            i = int(s.get("index") or 1)
            if i > n:
                break
            # 单段件的逐段展长不写：内核在"该键未被用户改过"时会按整体参数自己算，
            # 而垂尾的逐段展长口径（Span=全高）与界面初值（半高）本来就不一致，
            # 写进去只会让参数表显示和原算例不一样，几何却一模一样。
            if "Span" in s and n > 1:
                put("sec%d_span" % i, s["Span"], "段展长")
            if i == 1 and "Root_Chord" in s:
                put("sec%d_root_chord" % i, s["Root_Chord"], "段根弦")
            if "Tip_Chord" in s:
                put("sec%d_tip_chord" % i, s["Tip_Chord"], "段梢弦")
            fields = [("sweep", "Sweep")]
            if role != "vtail":     # 垂尾没有上反/扭转这两个整体参数
                fields += [("dihedral", "Dihedral"), ("twist", "Twist")]
            for f, nm in fields:
                if nm in s:
                    put("sec%d_%s" % (i, f), s[nm], "段参数")
            if i - 1 < len(xsecs):
                af = _airfoil_of(xsecs[i - 1], note, "%s 第 %d 段" % (where, i))
                if af:
                    put("sec%d_airfoil" % i, af, "段翼型")
    elif xsecs:
        note("%s 读不到逐段参数，按整体参数等比铺开" % where)

    # 位置：翼面/垂尾用 x_pos/z_pos（速度快的路径），尾翼用 arm 反推
    x_le = _num(geom, "X_Location", 0.0)
    put("y_pos", _num(geom, "Y_Location", 0.0), "Y 位置")
    put("z_pos", _num(geom, "Z_Location", 0.0), "Z 位置")
    if role in ("htail", "vtail"):
        wing_ac = ctx.get("wing_ac")
        if wing_ac is None:
            note("%s 没有主翼的气动中心可参照，力臂按机翼默认位置估算" % where)
            wing_ac = 3.3 + 0.25 * 1.6
        rc = (sections[0].get("Root_Chord") if sections else None) or 1.0
        put("arm", x_le - wing_ac + 0.25 * float(rc), "力臂")
    else:
        put("x_pos", x_le, "X 位置")
        put("incidence", _num(geom, "Y_Rotation", 0.0), "安装角")
        # 主翼气动中心供尾翼反解使用（与 worker._wing_ac 同一公式）
        rc = (sections[0].get("Root_Chord") if sections else None) or 1.6
        ctx["wing_ac"] = x_le + 0.25 * float(rc)


def _map_pod(geom, put, note):
    length = _num(geom, "Length", 2.6, group="Design")
    fine = _num(geom, "FineRatio", 0.0, group="Design")
    # FineRatio = 长度 / 半径（实测：L=1.8、D=0.85 时 FineRatio=4.235），
    # 不是长细比 L/D——按 L/FineRatio 算会把直径砍一半。
    diameter = 2.0 * length / fine if fine > 0 else _num(geom, "Diameter", 0.85)
    put("length", length, "长度")
    put("max_diameter", diameter, "最大直径")
    put("x_pos", _num(geom, "X_Location", 3.6), "X 位置")
    put("y_pos", _num(geom, "Y_Location", 3.2), "Y 位置")
    put("z_pos", _num(geom, "Z_Location", -0.15), "Z 位置")


def _map_prop(geom, put, note):
    put("max_diameter", _num(geom, "Diameter", 1.9), "直径")
    blades = _num(geom, "NumBlade", 3.0)
    put("num_blade", int(round(blades)) if blades else 3, "叶片数")
    put("beta34", _num(geom, "Beta34", 25.0), "桨距角")
    put("precone", _num(geom, "Precone", 0.0), "预锥角")
    put("rotate", _num(geom, "Rotate", 0.0), "安装角")
    put("x_pos", _num(geom, "X_Location", 3.6), "X 位置")
    put("y_pos", _num(geom, "Y_Location", 3.2), "Y 位置")
    put("z_pos", _num(geom, "Z_Location", -0.15), "Z 位置")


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

def map_descriptor(info, name=None):
    """中性描述 → (Case, report)。

    report = {"mapped": 落了几件, "dropped": [未识别条目], "notes": [降级说明]}
    """
    geoms = list(info.get("geoms") or [])
    notes, dropped = [], []

    def note(text):
        if text not in notes:
            notes.append(text)

    case = Case(name=name or "导入算例")
    ctx = {}

    # 机身先建（其它件的位置都以它为视觉基准），其余按类型顺序
    def order(g):
        return ROLE_ORDER.get(_role_of(g, note) or "", 9)

    mapped = 0
    for geom in sorted(geoms, key=order):
        role = _role_of(geom, note)
        label = geom.get("name") or ("%s#%d" % (geom.get("type"), geom.get("index") or 0))
        if role is None:
            dropped.append("%s（%s）" % (label, geom.get("type") or "未知类型"))
            continue
        comp = case.add_component(role)
        # OpenVSP 的 "Shown" 集 ↔ 部件的可见性：文件里被隐藏的件，导进来也保持隐藏，
        # 否则用户会以为"这个件丢了"（或反过来以为它本来是显示的）。
        comp.visible = bool(geom.get("shown", True))

        def put(key, value, what=""):
            """落一个参数：选项类按 choices 校验，数值类夹到声明的范围。

            **不走 case.set_param**：那条路径带硬联动（改机长搬尾翼、改翼展搬短舱），
            是"用户编辑"的语义。从文件读进来的绝对位置必须原样落地。
            """
            spec = param_spec(role, key, comp.params)
            if spec is None:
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
                choices = getattr(spec, "choices", None)
                if choices and value not in choices:
                    note("%s 的%s「%s」不在支持选项内，按默认值生成"
                         % (label, what or key, value))
                    return
                comp.params[key] = value
                return
            v = _clamp(role, key, value, comp.params, note, label)
            if v is not None:
                comp.params[key] = v

        if role == "fuselage":
            _map_fuselage(geom, put, note)
        elif role in ("main_wing", "htail", "vtail"):
            _map_wing(geom, role, put, ctx, note, label)
        elif role == "pod":
            _map_pod(geom, put, note)
        elif role == "propeller":
            _map_prop(geom, put, note)
        _map_mass(comp, geom, note, label)
        mapped += 1

    case._drop_deprecated_params()
    return case, {"mapped": mapped, "dropped": dropped, "notes": notes,
                  "geoms": len(geoms)}
