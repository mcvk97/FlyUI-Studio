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


def build_fuselage(vsp, p, hits, ref=None):
    g = vsp.AddGeom("FUSELAGE")
    vsp.SetGeomName(g, "fuselage")
    hits["length"] = setp(vsp, g, "Design", "Length", p.get("length", 8.5))
    # 实测：Ellipse_Width/Height 就是外形的**全宽/全高**（默认 2.5/3.0 对应包围盒 ±1.25/±1.5）
    w = float(p.get("max_width", p.get("xsec_width", 1.15)))
    h = float(p.get("max_height", p.get("xsec_height", 1.55)))
    hits["xsec_width"] = setp_all(vsp, g, "XSecCurve", "Ellipse_Width", w)
    hits["xsec_height"] = setp_all(vsp, g, "XSecCurve", "Ellipse_Height", h)
    return g


def _wing_core(vsp, g, p, hits):
    # 垂尾用「高度」而不是「翼展」，两者落到同一个 TotalSpan
    span = p.get("span", p.get("height", 11.0))
    hits["span"] = setp(vsp, g, "WingGeom", "TotalSpan", span)

    root = float(p.get("root_chord", 1.6))
    tip = float(p.get("tip_chord", 0.9))
    mid = (root + tip) / 2.0
    try:
        vsp.SplitWingXSec(g, 1)     # 2 截面 → 3 截面，才能分别控根梢弦
        vsp.Update()
        hits["_split"] = True
    except Exception:               # noqa: BLE001
        hits["_split"] = False

    if hits["_split"]:
        hits["root_chord"] = setp(vsp, g, "XSec", "Root_Chord", root, idx=0)
        setp(vsp, g, "XSec", "Tip_Chord", mid, idx=0)
        setp(vsp, g, "XSec", "Root_Chord", mid, idx=1)
        hits["tip_chord"] = setp(vsp, g, "XSec", "Tip_Chord", tip, idx=1)
    else:
        hits["root_chord"] = setp(vsp, g, "WingGeom", "TotalChord", root)

    hits["sweep"] = setp(vsp, g, "XSec", "InLESweep", p.get("sweep", 3.0))
    hits["dihedral"] = setp(vsp, g, "XSec", "InLEDihedral", p.get("dihedral", 5.0))
    if "twist" in p:
        hits["twist"] = setp(vsp, g, "XSec", "Twist", p["twist"], idx=1)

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
    # 垂尾给的是「高度」，但机翼的 TotalSpan 是**左右两侧合计**。
    # 转 90° 后只用到上半侧，因此要乘 2 才等于目标高度。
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

    stats = {
        "wet_area": first_d("Total_Wet_Area"),
        "wet_volume": first_d("Total_Wet_Vol"),
        "comp_names": names("Comp_Name"),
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
        builder(vsp, c.get("params") or {}, hits, ref)
        hits_all[c.get("id") or role] = hits
        built.append(c)
    vsp.Update()
    stats = analyze(vsp)
    vsp.ClearVSPModel()

    # ---- 第二步：逐件独立建模导出网格（视图用）----
    meshes = []
    for c in built:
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
        "components": meshes,
        "param_hits": hits_all,
        "param_missed": missed,
        "backend": "openvsp",
    }


# ---------------------------------------------------------------- 主循环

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
