# -*- coding: utf-8 -*-
"""内核工作进程（跑在 CPython 3.9 + OpenVSP 3.42.3 里）。

为什么必须是独立进程 + 独立解释器：
    OpenVSP 的 _vsp.pyd 绑死 python39.dll，宿主用的 3.13 根本不进去。
    同时它会在若干 API 上直接让进程终止（GetGeomBBoxMin 等），
    放在宿主里跑，一次意外就是整个界面消失。

协议：stdin 一行一条 JSON 请求 → stdout 一行一条 JSON 响应。
    OpenVSP 的 C++ 层会往 fd 1 打错误码，所以启动后立刻把 fd 1 重定向到 stderr，
    协议走一个 dup 出来的专用句柄。这条如果漏了，协议会被内核噪声撕裂。

纪律（来自 M0 七条陷阱）：
    1. 每次分析前后强制清场——CompGeom 会往模型上挂 MeshGeom，
       不清场面积会漂，5 轮直接崩。
    2. 不写 XForm.Scale 等不可逆参数。
    3. 不用 GetGeomBBoxMin，包围盒从网格自己算。
    4. 翼型导入前必须先切截面类型（本版尚未接翼型，留接口）。
"""

import io
import json
import os
import struct
import sys
import traceback

RESULT_TAG = "##RESULT##"


# ---------------------------------------------------------------- 协议通道

class Channel(object):
    """把真正的 stdout 抢下来，把 printf 噪声赶到 stderr。"""

    def __init__(self):
        self._raw = os.fdopen(os.dup(1), "wb", 0)
        # 之后所有 print / C 层 printf 都进 stderr
        os.dup2(2, 1)
        sys.stdout = sys.stderr

    def send(self, obj):
        data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self._raw.write(data)
        self._raw.flush()

    def recv(self):
        line = sys.stdin.readline()
        if not line:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return {"__bad__": line[:200]}


# ---------------------------------------------------------------- 内核引导

def boot():
    """导入 openvsp。路径按安装位置与项目 runtime 两种来源依次尝试。"""
    candidates = []
    env = os.environ.get("FLYUI_OPENVSP_PY")
    if env:
        candidates.append(env)
    candidates.append(r"D:\OpenVSP-3.42.3-win64\python")
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "openvsp_py"))

    last = None
    for base in candidates:
        pkgs = [os.path.join(base, "openvsp"), os.path.join(base, "openvsp_config")]
        if not all(os.path.isdir(p) for p in pkgs):
            continue
        for p in pkgs:
            if p not in sys.path:
                sys.path.insert(0, p)
        try:
            import openvsp_config
            openvsp_config._IGNORE_IMPORTS = True
            import openvsp as vsp
            return vsp, base
        except Exception as e:      # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
    raise RuntimeError("找不到可用的 OpenVSP Python 包（%s）" % (last or "路径均不存在"))


# ---------------------------------------------------------------- 参数写入

DESTRUCTIVE = {
    ("XForm", "Scale"),
    ("XForm", "Last_Scale"),
    ("XSec", "TopLRCurveEq"),
    ("XSec", "RightLRCurveEq"),
    ("XSec", "BottomLRCurveEq"),
    ("XSec", "LeftLRCurveEq"),
}


def parm_ids(vsp, gid, group, name):
    """枚举返回所有 (group, name) 完全匹配的参数，按枚举顺序排列。

    同名参数（每个截面一份）靠序号消歧——绝不能按组名硬编码（陷阱 7）。
    """
    out = []
    try:
        ids = vsp.GetGeomParmIDs(gid)
    except Exception:               # noqa: BLE001
        return out
    for pid in ids:
        try:
            if vsp.GetParmGroupName(pid) == group and vsp.GetParmName(pid) == name:
                out.append(pid)
        except Exception:           # noqa: BLE001
            continue
    return out


def setp(vsp, gid, group, name, value, idx=0):
    """写参数并读回校验。找不到就返回 False 由调用方统计（用于诊断报告）。"""
    if (group, name) in DESTRUCTIVE:
        raise RuntimeError("拒绝写入不可逆参数 %s/%s" % (group, name))
    ids = parm_ids(vsp, gid, group, name)
    if len(ids) <= idx:
        return False
    pid = ids[idx]
    vsp.SetParmVal(pid, float(value))
    got = vsp.GetParmVal(pid)
    denom = max(abs(float(value)), 1e-12)
    # 写后读回不一致不抛错：Shape.Tess_W 这类参数本来就会被内核自动调整，
    # 记为 False 进入诊断清单即可（陷阱 6）。
    return abs(got - float(value)) / denom <= 1e-6


# ---------------------------------------------------------------- 建模式

def setp_all(vsp, gid, group, name, value):
    """把所有同名参数都设成同一个值。

    机身宽高存在这个问题：5 个截面里有 3 个椭圆截面，每个截面各存一份
    Ellipse_Width/Height。只改第一份，其余两份仍是默认值，包围盒就不会变。
    """
    ids = parm_ids(vsp, gid, group, name)
    if not ids:
        return False
    for pid in ids:
        vsp.SetParmVal(pid, float(value))
    return True


def set_xsec(vsp, gid, index, name, value):
    """按**截面序号**精确设置截面参数（index=-1 表示末截面）。

    不能用 parm_ids() 的全局顺序 + idx 猜：同名参数在不同截面之间是交错的，
    `Root_Chord` 的 idx=1 未必是第 2 个截面的那一个。M3.5 实测，靠顺序猜会让
    机翼面积在 5.2 / 13.75 / 27.5 之间乱跳——因为改中的是别的截面。
    """
    try:
        sid = vsp.GetXSecSurf(gid, 0)
        n = vsp.GetNumXSec(sid)
        i = n + index if index < 0 else index
        xs = vsp.GetXSec(sid, i)
        pid = vsp.GetXSecParm(xs, name)
        vsp.SetParmVal(pid, float(value))
        got = vsp.GetParmVal(pid)
        return abs(got - float(value)) <= 1e-6 * max(abs(float(value)), 1e-12)
    except Exception:               # noqa: BLE001
        return False


def get_xsec(vsp, gid, index, name):
    try:
        sid = vsp.GetXSecSurf(gid, 0)
        xs = vsp.GetXSec(sid, index)
        return float(vsp.GetParmVal(vsp.GetXSecParm(xs, name)))
    except Exception:               # noqa: BLE001
        return None


# 机身截面形状：中文选项 → OpenVSP 枚举 + 对应的尺寸参数名
SHAPE_CODES = {
    "椭圆": ("XS_ELLIPSE", "Ellipse_Width", "Ellipse_Height"),
    "圆": ("XS_CIRCLE", "Circle_Diameter", "Circle_Diameter"),
    "圆角矩形": ("XS_ROUNDED_RECTANGLE", "RoundedRect_Width", "RoundedRect_Height"),
    "超椭圆": ("XS_SUPER_ELLIPSE", "Super_Width", "Super_Height"),
}


def parse_naca4(name):
    """把 'NACA 2412' 解析成 (相对弯度, 弯度位置, 相对厚度)，都是小数。

    四位翼型的三个数就是全部设计变量，OpenVSP 的 XSecCurve 正好有
    Camber / CamberLoc / ThickChord 三个连续参数对应，不需要导入翼型文件。
    """
    digits = "".join(ch for ch in str(name or "") if ch.isdigit())
    if len(digits) >= 4:
        m, p, t = int(digits[0]), int(digits[1]), int(digits[2:4])
        return m / 100.0, (p / 10.0 if p else 0.4), t / 100.0
    return 0.02, 0.4, 0.12


def build_fuselage(vsp, p, hits, ref=None):
    g = vsp.AddGeom("FUSELAGE")
    vsp.SetGeomName(g, "fuselage")
    hits["length"] = setp(vsp, g, "Design", "Length", p.get("length", 8.5))

    w = float(p.get("max_width", p.get("xsec_width", 1.15)))
    h = float(p.get("max_height", p.get("xsec_height", 1.55)))
    label = p.get("xsec_shape", "椭圆")
    code_name, wname, hname = SHAPE_CODES.get(label, SHAPE_CODES["椭圆"])
    code = getattr(vsp, code_name, vsp.XS_ELLIPSE)

    # 只切换**中间截面**：首尾两个是 XS_POINT（尖头），一起切会把机头机尾压平，
    # 整机长度对得上但外形完全变了。
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    switched = 0
    for i in range(1, n - 1):
        try:
            vsp.ChangeXSecShape(sid, i, code)
            switched += 1
        except Exception:               # noqa: BLE001
            pass
    vsp.Update()
    hits["xsec_shape"] = switched > 0 and label

    # 尺寸按**逐截面**设（SetXSecWidthHeight），不是全机一个值：
    # 机身的设计截面是一串站位截面，头锥收得多快、尾锥收得多快，
    # 是由每个截面的尺寸曲线决定的。OpenVSP 的 XLocPercent 是派生量
    # （站位由截面均分），所以"头/尾锥长度比例"只能通过尺寸收敛来表达。
    nose = _clamp(0.30 + float(p.get("nose_ratio", 0.18)) * 1.5, 0.20, 0.95)
    tail = _clamp(0.20 + float(p.get("tail_ratio", 0.30)) * 1.1, 0.15, 0.90)
    inner = list(range(1, n - 1))
    sizes = []
    for i in inner:
        t = (i - 1) / max(1, len(inner) - 1) if len(inner) > 1 else 0.5
        if t <= 0.5:
            scale = nose + (1.0 - nose) * (t / 0.5)
        else:
            scale = 1.0 + (tail - 1.0) * ((t - 0.5) / 0.5)
        try:
            vsp.SetXSecWidthHeight(vsp.GetXSec(sid, i), w * scale, h * scale)
            sizes.append(round(scale, 3))
        except Exception:           # noqa: BLE001
            pass
    vsp.Update()
    hits["xsec_width"] = bool(sizes)
    hits["xsec_height"] = bool(sizes)
    hits["section_scale"] = sizes or False
    if code_name == "XS_ROUNDED_RECTANGLE":
        hits["fillet"] = setp_all(vsp, g, "XSecCurve",
                                  "RoundRectXSec_Radius", float(p.get("fillet", 0.18)))
    return g


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def set_xsec1(vsp, gid, name, value):
    """按 OpenVSP 的段驱动接口设置第 1 段参数。

    `SetParmVal(geom, name, "XSec_1", value)` 直接定位到第 1 段，
    比遍历参数 ID 再猜序号可靠得多（那段组名是 XSec_1，不是显示用的 XSec）。
    """
    try:
        vsp.SetParmVal(gid, name, "XSec_1", float(value))
        got = vsp.GetParmVal(gid, name, "XSec_1")
        return abs(got - float(value)) <= 1e-6 * max(abs(float(value)), 1e-12)
    except Exception:               # noqa: BLE001
        return False


def _wing_core(vsp, g, p, hits):
    """机翼/尾翼参数映射。

    **必须先切驱动组**（OpenVSP 官方示例的写法）：
        SetDriverGroup(wing, 1, SPAN_WSECT_DRIVER, ROOTC_WSECT_DRIVER, TIPC_WSECT_DRIVER)
    默认的翅段由 Area / Taper 驱动，此时 Root_Chord / Tip_Chord / Sweep / Dihedral
    都只是显示值——写进去 Update 后被算回默认（根弦跳回 4.0、后掠一直 30°）。
    M3.5 之前机翼面积只剩 40%、后掠从未生效，根因就在这里。

    另注意：`Span` 是**半展**（OpenVSP 的 Wing 左右对称），全展 = 2×Span。
    """
    span = p.get("span", p.get("height", 11.0))
    root = float(p.get("root_chord", 1.6))
    tip = float(p.get("tip_chord", 0.9))

    try:
        vsp.SetDriverGroup(g, 1, vsp.SPAN_WSECT_DRIVER,
                           vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
        vsp.Update()
        hits["driver"] = True
    except Exception:               # noqa: BLE001
        hits["driver"] = False

    hits["span"] = set_xsec1(vsp, g, "Span", span / 2.0)
    hits["root_chord"] = set_xsec1(vsp, g, "Root_Chord", root)
    hits["tip_chord"] = set_xsec1(vsp, g, "Tip_Chord", tip)
    hits["sweep"] = set_xsec1(vsp, g, "Sweep", p.get("sweep", 3.0))
    hits["dihedral"] = set_xsec1(vsp, g, "Dihedral", p.get("dihedral", 5.0))
    if "twist" in p:
        hits["twist"] = set_xsec1(vsp, g, "Twist", p["twist"])

    # 翼型：NACA 四位 = 弯度 / 弯度位置 / 相对厚度 三个连续参数。
    # OpenVSP 的翼面截面默认就是 XS_FOUR_SERIES，直接改这三个即可，不必导入翼型文件。
    camber, camber_loc, thick = parse_naca4(p.get("airfoil", "NACA 2412"))
    hits["thick_chord"] = setp_all(vsp, g, "XSecCurve", "ThickChord", thick)
    hits["camber"] = setp_all(vsp, g, "XSecCurve", "Camber", camber)
    hits["camber_loc"] = setp_all(vsp, g, "XSecCurve", "CamberLoc", camber_loc)

    # 定位一律用绝对坐标，避免相对标志位把 X_Location 吃掉（陷阱 7）
    setp(vsp, g, "XForm", "Abs_Or_Relitive_flag", 0.0)
    hits["x_pos"] = setp(vsp, g, "XForm", "X_Location", p.get("x_pos", 3.3))
    hits["z_pos"] = setp(vsp, g, "XForm", "Z_Location", p.get("z_pos", 0.45))
    if "incidence" in p:
        hits["incidence"] = setp(vsp, g, "XForm", "X_Rotation", p["incidence"])
    return g


def build_wing(vsp, p, hits, ref=None):
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "wing")
    return _wing_core(vsp, g, p, hits)


def _wing_ac(p):
    """机翼气动中心的纵向位置：前缘位置 + 1/4 根弦。"""
    return float(p.get("x_pos", 3.3)) + 0.25 * float(p.get("root_chord", 1.6))


def _tail_x_le(p, ref):
    """尾翼前缘的纵向位置，由「力臂」反推。

    尾翼参数表里没有绝对坐标，只有 arm（气动中心到机翼气动中心的距离）。
    早先按默认 3.3 放，结果平尾直接长在机翼下面——这里必须算。
    """
    wing_ac = (ref or {}).get("wing_ac")
    if wing_ac is None:
        wing_ac = 3.3 + 0.25 * 1.6
    arm = float(p.get("arm", 4.2))
    return wing_ac + arm - 0.25 * float(p.get("root_chord", 1.1))


def build_htail(vsp, p, hits, ref=None):
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "htail")
    q = dict(p)
    q["x_pos"] = _tail_x_le(p, ref)
    _wing_core(vsp, g, q, hits)
    return g


def build_vtail(vsp, p, hits, ref=None):
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "vtail")
    # 关掉镜像（Sym_Planar_Flag=0）：垂尾只有一片。
    # 镜像平面是**世界 Y=0**，与 geom 是否旋转无关。转 90° 后翼面厚度方向正好也是 Y，
    # 于是镜像出来的那一片与自身重合 → STL 出现成对重复三角形（面积 2 倍、体积 +54.9%），
    # CompGeom 也按两片算（TotalArea 是应有值的 2 倍）。
    # 实测：关镜像后 TotalSpan = XSec_1.Span（不再乘 2），几何高度 = 用户填的 height。
    hits["sym_off"] = setp(vsp, g, "Sym", "Sym_Planar_Flag", 0.0)
    vsp.Update()
    # 关镜像后 TotalSpan 等于 Span 本身，仍要按「全展 = 2×Span」的映射给值，
    # 所以这里保留 ×2：_wing_core 内部再除以 2，净效果是 Span = height。
    q = dict(p)
    q["height"] = float(p.get("height", 1.6)) * 2.0
    q["x_pos"] = _tail_x_le(p, ref)
    _wing_core(vsp, g, q, hits)
    # 垂尾 = 机翼绕 X 轴转 90°
    hits["rotate90"] = setp(vsp, g, "XForm", "X_Rotation", 90.0)
    setp(vsp, g, "XForm", "Z_Location", p.get("z_pos", 0.55))
    return g


def build_pod(vsp, p, hits, ref=None):
    g = vsp.AddGeom("POD")
    vsp.SetGeomName(g, "pod")
    length = float(p.get("length", 2.6))
    dia = float(p.get("max_diameter", 0.85))
    hits["length"] = setp(vsp, g, "Design", "Length", length)
    # 陷阱：POD 没有 Diameter 参数，只有 Length + FineRatio，实测 直径 ≈ 2×Length/FineRatio
    if dia > 1e-6:
        hits["diameter"] = setp(vsp, g, "Design", "FineRatio", 2.0 * length / dia)
    setp(vsp, g, "XForm", "Abs_Or_Relitive_flag", 0.0)
    hits["x_pos"] = setp(vsp, g, "XForm", "X_Location", p.get("x_pos", 3.6))
    hits["y_pos"] = setp(vsp, g, "XForm", "Y_Location", p.get("y_pos", 3.2))
    hits["z_pos"] = setp(vsp, g, "XForm", "Z_Location", p.get("z_pos", -0.15))
    return g


BUILDERS = {
    "fuselage": build_fuselage,
    "main_wing": build_wing,
    "htail": build_htail,
    "vtail": build_vtail,
    "pod": build_pod,
}


# ---------------------------------------------------------------- 清场与分析

def purge(vsp):
    """删掉所有 MeshGeom（CompGeom/导出都会挂上去）。这是面积不漂的唯一前提。"""
    removed = 0
    try:
        for gid in list(vsp.FindGeoms()):
            try:
                if vsp.GetGeomTypeName(gid) == "Mesh":
                    vsp.DeleteGeom(gid)
                    removed += 1
            except Exception:       # noqa: BLE001
                pass
    except Exception:               # noqa: BLE001
        pass
    return removed


def analyze(vsp):
    """跑一次干净的分析：清场 → CompGeom → 取值 → 清场。"""
    purge(vsp)
    vsp.Update()
    rid = vsp.ExecAnalysis("CompGeom")

    def first_d(key):
        try:
            vals = vsp.GetDoubleResults(rid, key)
            return float(vals[0]) if len(vals) else None
        except Exception:           # noqa: BLE001
            return None

    def names(key):
        try:
            return list(vsp.GetStringResults(rid, key))
        except Exception:           # noqa: BLE001
            return []

    # 逐件取值：整机合计会掩盖单件异常（实测垂尾单件体积偏差 55%，
    # 摊到整机只有 1.5%，闭合性规则就永远不会响）。
    per_comp = []
    try:
        comp_names = names("Comp_Name")
        comp_area = vsp.GetDoubleResults(rid, "Wet_Area")
        comp_vol = vsp.GetDoubleResults(rid, "Wet_Vol")
        for i, nm in enumerate(comp_names):
            per_comp.append({
                "name": str(nm),
                "wet_area": float(comp_area[i]) if i < len(comp_area) else None,
                "wet_vol": float(comp_vol[i]) if i < len(comp_vol) else None,
            })
    except Exception:               # noqa: BLE001
        per_comp = []

    stats = {
        "wet_area": first_d("Total_Wet_Area"),
        "wet_volume": first_d("Total_Wet_Vol"),
        "comp_names": names("Comp_Name"),
        "per_comp": per_comp,
    }
    purge(vsp)
    return stats


# ---------------------------------------------------------------- 网格

def parse_stl(path):
    """读 STL，自动判别 ASCII / 二进制，按坐标去重顶点。

    OpenVSP 3.42.3 的 EXPORT_STL 实际输出 ASCII 格式（开头 "solid"），
    按二进制读会得到一堆垃圾浮点——这是本轮实测踩到的。
    """
    size = os.path.getsize(path)
    if size < 84:
        return [], []
    with open(path, "rb") as f:
        head = f.read(84)
        if len(head) < 84:
            return [], []
        n_tri = struct.unpack("<I", head[80:84])[0]
        is_binary = size == 84 + 50 * n_tri

    pts, tris, index = [], [], {}

    def push(x, y, z):
        key = (round(x, 5), round(y, 5), round(z, 5))
        i = index.get(key)
        if i is None:
            i = len(pts) // 3
            index[key] = i
            pts.extend((x, y, z))
        return i

    if is_binary:
        with open(path, "rb") as f:
            f.read(84)
            for _ in range(n_tri):
                rec = f.read(50)
                if len(rec) < 50:
                    break
                v = struct.unpack("<12fH", rec)
                for k in range(3):
                    tris.append(push(v[3 + 3 * k], v[4 + 3 * k], v[5 + 3 * k]))
    else:
        with open(path, "r", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s.startswith("vertex"):
                    continue
                parts = s.split()
                if len(parts) >= 4:
                    tris.append(push(float(parts[1]), float(parts[2]), float(parts[3])))
        # 三角形数不是 3 的倍数说明文件被截断，按整三角截齐
        del tris[len(tris) - len(tris) % 3:]
    return pts, tris


def bbox_of(points):
    if not points:
        return [0.0] * 6
    xs, ys, zs = points[0::3], points[1::3], points[2::3]
    return [min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)]


def mesh_for(vsp, role, params, tmpdir, hits, ref=None):
    """单独建一个部件并导出网格。分开建是为了让每件的坐标自成体系，
    同时也强制了一次清场（陷阱 1）。"""
    vsp.ClearVSPModel()
    builder = BUILDERS.get(role)
    if builder is None:
        return None
    builder(vsp, params, hits, ref)
    vsp.Update()

    stl = os.path.join(tmpdir, "%s.stl" % role)
    if os.path.exists(stl):
        try:
            os.remove(stl)
        except OSError:
            pass
    vsp.ExportFile(stl, vsp.SET_ALL, vsp.EXPORT_STL)
    purge(vsp)
    if not os.path.exists(stl):
        return None
    pts, tris = parse_stl(stl)
    try:
        os.remove(stl)
    except OSError:
        pass
    return {
        "points": [round(v, 6) for v in pts],
        "tris": tris,
        "bbox": bbox_of(pts),
        "tri_count": len(tris) // 3,
        "point_count": len(pts) // 3,
    }


# ---------------------------------------------------------------- 命令

def do_ping(vsp, req):
    return {
        "version": getattr(vsp, "GetVSPVersion", lambda: "unknown")(),
        "python": "%d.%d.%d" % sys.version_info[:3],
        "protocol": 1,
    }


def do_build(vsp, req, tmpdir):
    case = req.get("case") or {}
    # 算例的落盘结构是 {model: {components: [...]}}，顶层也可能直接给，
    # 两种都收——协议不该逼上层改数据模型。
    comps = case.get("components") or (case.get("model") or {}).get("components") or []
    if not comps:
        raise RuntimeError("算例里没有任何部件")

    # 尾翼靠力臂定位，需要主翼的气动中心做基准；先扫一遍取出来
    ref = {}
    for c in comps:
        if c.get("role") == "main_wing":
            ref["wing_ac"] = _wing_ac(c.get("params") or {})

    # ---- 第一步：整机一次建完，跑分析拿权威面积/体积 ----
    vsp.ClearVSPModel()
    hits_all = {}
    built = []
    for c in comps:
        role = c.get("role")
        builder = BUILDERS.get(role)
        if builder is None:
            continue
        hits = {}
        g = builder(vsp, c.get("params") or {}, hits, ref)
        _tag_geom(vsp, g, len(built), role)
        hits_all[c.get("id") or role] = hits
        built.append((c, g))
    vsp.Update()
    stats = analyze(vsp)
    # 质量属性也一并在整机模型上取：MassProp 只要 50 ms 左右，
    # 而它比自研积分权威（以 OpenVSP 为准）。密度从 req 传，缺省就不跑。
    mass = _mass_for(vsp, built, req.get("densities"), stats.get("per_comp"))
    vsp.ClearVSPModel()

    # ---- 第二步：逐件独立建模导出网格（视图用）----
    meshes = []
    for c, _g in built:
        role = c.get("role")
        hits = {}
        m = mesh_for(vsp, role, c.get("params") or {}, tmpdir, hits, ref)
        if m is None:
            continue
        m.update({"id": c.get("id"), "role": role, "name": c.get("name") or role,
                  "param_hits": hits})
        meshes.append(m)
    vsp.ClearVSPModel()

    # ---- 诊断：哪些参数没落到底 ----
    missed = {}
    for cid, hits in hits_all.items():
        miss = [k for k, v in hits.items() if v is False and not k.startswith("_")]
        if miss:
            missed[cid] = miss

    return {
        "stats": stats,
        "mass": mass,
        "components": meshes,
        "param_hits": hits_all,
        "param_missed": missed,
        "backend": "openvsp",
    }


# ---------------------------------------------------------------- 主循环

def _first_d(vsp, rid, key, idx=0):
    try:
        vals = vsp.GetDoubleResults(rid, key)
        return float(vals[idx]) if len(vals) > idx else None
    except Exception:               # noqa: BLE001
        return None


def _all_d(vsp, rid, key):
    try:
        return [float(v) for v in vsp.GetDoubleResults(rid, key)]
    except Exception:               # noqa: BLE001
        return []


def _geom_density(case_comps, spec, by_name):
    """算每个部件实际写进 MassProp 的密度。

    薄壁件（areal 模式）在 MassProp 里没有"单位面积质量"这个口径，
    用 CompGeom 的湿面积/湿体积折算等效密度：质量仍等于 areal × 面积，
    只有惯量分布是近似——与自研侧同一处理，两侧才可比。
    密度按**部件 id**查，不按角色：两个短舱各自的材料可以不同。
    """
    out = {}
    for c in case_comps:
        cid = c.get("id")
        role = c.get("role")
        sp = spec.get(cid) or spec.get(role) or {}
        rho = float(sp.get("density") or 1600.0)
        areal = sp.get("areal")
        info = by_name.get(role) or {}
        if areal and float(info.get("vol") or 0.0) > 1e-12:
            rho = float(areal) * float(info.get("area") or 0.0) / float(info["vol"])
        out[cid] = rho
    return out


def _tag_geom(vsp, g, idx, role):
    """给 geom 起一个唯一名字，例如 c0_fuselage。

    MassProp 的 Comp_Name 是唯一能稳定对回算例部件的字段：
    Comp_ID 的数量是 Comp_Name 的两倍（一个 geom 多个 mesh 时 ID 不重复展开），
    Comp_CG / Comp_Ivy 之类的逐件键则整片为空。两个短舱同名 'pod'，
    不给唯一名就只能靠顺序猜，猜错了质量会记到另一个部件头上。
    """
    try:
        vsp.SetGeomName(g, "c%d_%s" % (idx, role))
    except Exception:               # noqa: BLE001
        pass


def _mass_for(vsp, built, spec, per_comp):
    """给已建好的整机设密度并跑 MassProp，返回统一的质量属性结构。

    built: [(case_dict, geom_id)]；spec: {component_id: {density, areal, role}}
    per_comp: CompGeom 的逐件 {name, wet_area, wet_vol}，用于把薄壁件的面质量
              折算成等效密度（OpenVSP 只认体积密度）。

    返回 None 表示上层没给密度——宁可不给数，也不要拿 OpenVSP 的默认 1.0
    算出一个"每立方米一公斤"的假质量。
    """
    if not spec or not built:
        return None

    by_name = {}
    for row in per_comp or []:
        by_name.setdefault(str(row.get("name")),
                           {"area": row.get("wet_area") or 0.0,
                            "vol": row.get("wet_vol") or 0.0})

    rho_by_id = _geom_density([c for c, _g in built], spec, by_name)
    used = []
    for c, g in built:
        role = c.get("role")
        rho = rho_by_id.get(c.get("id"), 1600.0)
        setp(vsp, g, "Mass_Props", "Density", rho)
        try:
            nm = vsp.GetGeomName(g)
        except Exception:           # noqa: BLE001
            nm = role
        used.append({"id": c.get("id"), "role": role, "name": nm,
                     "density": round(rho, 3)})
    vsp.Update()

    purge(vsp)
    vsp.Update()
    rid = vsp.ExecAnalysis("MassProp")

    comp_names = _all_s(vsp, rid, "Comp_Name")
    comp_ids = [str(x) for x in _all_s(vsp, rid, "Comp_ID")]
    comp_mass = _all_d(vsp, rid, "Comp_Mass")
    comp_vol = _all_d(vsp, rid, "Comp_Vol")

    # 对称翼面会被拆成左右两个 mesh，MassProp 每个 mesh 出一行，
    # 直接照抄会让"主翼"在界面上出现两次、各占一半质量。
    # 靠 _tag_geom 给的唯一名（c0_fuselage）把同一 geom 的多片合成一件。
    idx_by_name = {}
    for k, (c, _g) in enumerate(built):
        idx_by_name["c%d_%s" % (k, c.get("role"))] = k
    groups = []
    for i, nm in enumerate(comp_names):
        k = idx_by_name.get(str(nm))
        if groups and groups[-1][0] == k and k is not None:
            groups[-1][1].append(i)
        else:
            groups.append((k, [i]))

    per_comp_rows = []
    for k, (_cid, idxs) in enumerate(groups):
        comp = built[k][0] if k < len(built) else None
        mass = sum(comp_mass[i] for i in idxs if i < len(comp_mass))
        vol = sum(comp_vol[i] for i in idxs if i < len(comp_vol))
        nm = str(comp_names[idxs[0]]) if idxs and idxs[0] < len(comp_names) else None
        per_comp_rows.append({
            "id": comp.get("id") if comp else None,
            "name": nm,
            "role": comp.get("role") if comp else None,
            "mesh_count": len(idxs),
            "mass_kg": mass,
            "volume_m3": vol,
            # 逐件重心与惯量：OpenVSP 3.42.3 的 Comp_CG 键存在但为空，
            # 分片惯量直接相加又缺平行轴修正，所以宁可给 None 也不给错数。
            "cg": None,
            "inertia": None,
        })

    total_cg = _all_d(vsp, rid, "Total_CG")
    result = {
        "total_mass_kg": _first_d(vsp, rid, "Total_Mass"),
        "total_volume_m3": _first_d(vsp, rid, "Total_Volume"),
        "cg": ([total_cg[0], total_cg[1], total_cg[2]] if len(total_cg) >= 3 else None),
        "inertia": {k: _first_d(vsp, rid, "Total_" + k) for k in
                    ("Ixx", "Iyy", "Izz", "Ixy", "Ixz", "Iyz")},
        "per_comp": per_comp_rows,
        "densities": used,
        "method": "openvsp-massprop",
    }
    purge(vsp)
    return result


def do_clearance(vsp, req):
    """逐对计算最小间距（OpenVSP 原生 ComputeMinClearanceDistance）。

    为什么要一对一对来：这个 API 只能算"某个 geom 到一组 geom 的最小距离"，
    所以先把目标件放进 user set（其余全部清掉），再算 A 到该 set 的距离，
    这样得到的才是这一对的真实间距，而不是"到全机所有件的最小值"。

    相交时 OpenVSP 返回 0.0（不给负值、也不给重叠体积），
    所以上层只能判"是否接触/交叠"，判不了深浅——与 DR-03 的口径一致。
    """
    case = req.get("case") or {}
    comps = case.get("components") or (case.get("model") or {}).get("components") or []
    want = req.get("pairs") or []
    if not comps:
        raise RuntimeError("算例里没有任何部件")

    ref = {}
    for c in comps:
        if c.get("role") == "main_wing":
            ref["wing_ac"] = _wing_ac(c.get("params") or {})

    vsp.ClearVSPModel()
    geoms = []
    for idx, c in enumerate(comps):
        builder = BUILDERS.get(c.get("role"))
        if builder is None:
            continue
        g = builder(vsp, c.get("params") or {}, {}, ref)
        _tag_geom(vsp, g, idx, c.get("role"))
        geoms.append((c, g))
    vsp.Update()
    purge(vsp)
    vsp.Update()

    by_id = {c.get("id"): g for c, g in geoms}

    def clear_set():
        for _c, g in geoms:
            try:
                vsp.SetSetFlag(g, vsp.SET_FIRST_USER, False)
            except Exception:       # noqa: BLE001
                pass

    rows = []
    for item in want:
        a, b = item[0], item[1]
        ga, gb = by_id.get(a), by_id.get(b)
        if ga is None or gb is None:
            continue
        clear_set()
        vsp.SetSetFlag(gb, vsp.SET_FIRST_USER, True)
        vsp.Update()
        purge(vsp)
        vsp.Update()
        try:
            d = float(vsp.ComputeMinClearanceDistance(ga, vsp.SET_FIRST_USER))
        except Exception:           # noqa: BLE001
            d = None
        rows.append({"a": a, "b": b, "min_distance_m": d})
    clear_set()
    vsp.ClearVSPModel()
    return {"pairs": rows, "method": "openvsp-clearance", "backend": "openvsp"}


def do_massprop(vsp, req):
    """单独跑一次 MassProp。

    正常重建（do_build）已经包含质量属性，这个命令留给对照与诊断用：
    改一个参数、单独看质量怎么变，不必等整套网格导出。
    """
    case = req.get("case") or {}
    comps = case.get("components") or (case.get("model") or {}).get("components") or []
    spec = req.get("densities") or {}
    if not comps:
        raise RuntimeError("算例里没有任何部件")
    if not spec:
        raise RuntimeError("缺少密度信息：MassProp 默认密度 1.0，算出来没有工程意义")

    ref = {}
    for c in comps:
        if c.get("role") == "main_wing":
            ref["wing_ac"] = _wing_ac(c.get("params") or {})

    vsp.ClearVSPModel()
    built = []
    for c in comps:
        builder = BUILDERS.get(c.get("role"))
        if builder is None:
            continue
        g = builder(vsp, c.get("params") or {}, {}, ref)
        _tag_geom(vsp, g, len(built), c.get("role"))
        built.append((c, g))
    vsp.Update()
    stats = analyze(vsp)
    result = _mass_for(vsp, built, spec, stats.get("per_comp"))
    vsp.ClearVSPModel()
    if result is None:
        raise RuntimeError("质量属性计算失败：没有可用部件")
    result["backend"] = "openvsp"
    return result

def _all_s(vsp, rid, key):
    try:
        return list(vsp.GetStringResults(rid, key))
    except Exception:               # noqa: BLE001
        return []


def main():
    ch = Channel()
    try:
        vsp, base = boot()
    except Exception as e:          # noqa: BLE001
        ch.send({"v": 1, "id": 0, "ok": False,
                 "error": {"code": "E_BACKEND_UNAVAILABLE", "message": str(e),
                           "fix": "确认 OpenVSP 3.42.3 已安装，或设置 FLYUI_OPENVSP_PY 指向其 python 目录",
                           "detail": {"trace": traceback.format_exc().splitlines()[-4:]}}})
        return 2

    import tempfile
    tmpdir = tempfile.mkdtemp(prefix="flyui-kernel-")
    os.chdir(tmpdir)               # CompGeom 的 CSV 写在 CWD，必须固定在临时目录

    # 握手消息里带版本，界面上要显示「OpenVSP 3.42.3 / Python 3.9.13」
    try:
        vsp_ver = vsp.GetVSPVersion()
    except Exception:               # noqa: BLE001
        vsp_ver = "unknown"
    ch.send({"v": 1, "id": 0, "ok": True,
             "result": {"ready": True, "root": base,
                        "version": vsp_ver,
                        "python": "%d.%d.%d" % sys.version_info[:3],
                        "protocol": 1}})

    while True:
        req = ch.recv()
        if req is None:
            break
        if "__bad__" in req:
            ch.send({"v": 1, "id": 0, "ok": False,
                     "error": {"code": "E_KERNEL_PROTOCOL", "message": "请求不是合法 JSON",
                               "fix": "宿主侧协议实现有误", "detail": {}}})
            continue

        rid = req.get("id")
        cmd = req.get("cmd")
        try:
            if cmd == "ping":
                ch.send({"v": 1, "id": rid, "ok": True, "result": do_ping(vsp, req)})
            elif cmd == "build":
                ch.send({"v": 1, "id": rid, "ok": True, "result": do_build(vsp, req, tmpdir)})
            elif cmd == "massprop":
                ch.send({"v": 1, "id": rid, "ok": True, "result": do_massprop(vsp, req)})
            elif cmd == "clearance":
                ch.send({"v": 1, "id": rid, "ok": True, "result": do_clearance(vsp, req)})
            elif cmd == "shutdown":
                ch.send({"v": 1, "id": rid, "ok": True, "result": {"bye": True}})
                break
            else:
                ch.send({"v": 1, "id": rid, "ok": False,
                         "error": {"code": "E_KERNEL_PROTOCOL",
                                   "message": "未知命令：%s" % cmd,
                                   "fix": "检查宿主侧命令字", "detail": {}}})
        except Exception as e:      # noqa: BLE001
            ch.send({"v": 1, "id": rid, "ok": False,
                     "error": {"code": "E_KERNEL_GEOM",
                               "message": "%s: %s" % (type(e).__name__, e),
                               "fix": "检查该部件的参数是否落在合理范围",
                               "detail": {"trace": traceback.format_exc().splitlines()[-5:]}}})
            try:
                vsp.ClearVSPModel()
            except Exception:       # noqa: BLE001
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
