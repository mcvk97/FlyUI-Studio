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
import shutil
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
    # **安装包结构**（2026-11-23，v1.0）：
    #   <install>/app/flyui/infra/kernel/  ← 本文件
    #   <install>/openvsp/python/          ← 随包分发的 OpenVSP 绑定
    # 不依赖环境变量，用户装完就能用 OpenVSP 内核（"全功能"的前提）。
    for up in (4, 3):
        base = here
        for _ in range(up):
            base = os.path.dirname(base)
        candidates.append(os.path.join(base, "openvsp", "python"))
    # PyInstaller 冻结形态（若将来整体冻结）
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(os.path.join(meipass, "openvsp", "python"))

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
#
# 「点」必须真的切到 XS_POINT（2026-11-07 实测）：此前它不在表里，
# shape_code() 回落到 XS_ELLIPSE —— 界面能选「点」、几何仍是椭圆，
# 是典型的假参数。实测把第 2 个中间截面切成 XS_POINT 后，
# 8 m 机身体积 33.5663 → 19.7197、湿面积 58.7166 → 46.3288，
# 说明内核确实支持（该截面被收成一个点，机身在那里掐腰）。
# 「点」没有尺寸参数，尺寸参数名给 None（_write_fuselage_section 会跳过）。
SHAPE_CODES = {
    # 通用机身截面（OpenVSP XS_GENERAL_FUSE）：宽/高之外还有上下左右的丰满度、
    # 切角与最宽位置。F-16 这类军机机身全用它，按椭圆近似会变成"圆管子"。
    "通用": ("XS_GENERAL_FUSE", "Width", "Height"),
    "椭圆": ("XS_ELLIPSE", "Ellipse_Width", "Ellipse_Height"),
    "圆": ("XS_CIRCLE", "Circle_Diameter", "Circle_Diameter"),
    "圆角矩形": ("XS_ROUNDED_RECTANGLE", "RoundedRect_Width", "RoundedRect_Height"),
    "超椭圆": ("XS_SUPER_ELLIPSE", "Super_Width", "Super_Height"),
    "点": ("XS_POINT", None, None),
}


# 机身截面尺寸的兜底收缩曲线（机头细、中段最宽、尾部收）。
# 与 core/model/case.py 的 FUSELAGE_TAPER 同一组常量：那边负责给**新截面铺初值**，
# 这边只在"参数里缺该截面的宽高"时兜底。内核子进程不 import core，所以本地再写一份。
FUSELAGE_TAPER = (0.18, 0.30)


def _taper_scale(t, nose=FUSELAGE_TAPER[0], tail=FUSELAGE_TAPER[1]):
    """t∈[0,1] 处的尺寸系数（0=机头，1=机尾，中段=1）。"""
    if t <= 0.5:
        head = 0.30 + nose * 1.5
        return head + (1.0 - head) * (t / 0.5)
    tailv = 0.20 + tail * 1.1
    return 1.0 + (tailv - 1.0) * ((t - 0.5) / 0.5)


def shape_code(vsp, label):
    """界面形状名 → OpenVSP 的 XSec 形状常量。"""
    code_name = SHAPE_CODES.get(label, SHAPE_CODES["椭圆"])[0]
    return getattr(vsp, code_name, vsp.XS_ELLIPSE)


# 每个形状的"界面字段 → OpenVSP 参数名"（2026-11-07 逐个探测得到）。
# 注意圆角矩形：OpenVSP 只有 BR/BL/TL 三个单独圆角，**没有 TR**；
# 所以界面不提供"右上圆角"（原来那个 radius_tr 与 corner_radius 写的是同一个
# RoundRectXSec_Radius，等于一个参数两个入口，已删）。
FUSELAGE_SHAPE_PARAMS = {
    "通用": {
        "width": "Width", "height": "Height",
        "top_str": "TopStr", "bot_str": "BotStr",
        "low_str": "LowStr", "up_str": "UpStr",
        "corner_radius": "CornerRad", "max_width_loc": "MaxWidthLoc",
        "top_tan_angle": "TopTanAngle", "bot_tan_angle": "BotTanAngle",
        # 四组曲线（16 个）：不写它们截面会退化成大号超椭圆
        **{f"{k}_{f}": {"top_l": "TopL", "top_r": "TopR",
                        "bot_l": "BottomL", "bot_r": "BottomR"}[k]
           + {"angle": "Angle", "curve": "Curve",
              "slew": "Slew", "strength": "Strength"}[f]
           for k in ("top_l", "top_r", "bot_l", "bot_r")
           for f in ("angle", "curve", "slew", "strength")},
    },
    "圆": {"diameter": "Circle_Diameter"},
    "椭圆": {"width": "Ellipse_Width", "height": "Ellipse_Height"},
    "超椭圆": {
        "width": "Super_Width", "height": "Super_Height",
        "m_exp": "Super_M", "n_exp": "Super_N",
        "m_exp_bot": "Super_M_bot", "n_exp_bot": "Super_N_bot",
        "max_width_loc": "Super_MaxWidthLoc", "top_bot_sym": "Super_TopBotSym",
    },
    "圆角矩形": {
        "width": "RoundedRect_Width", "height": "RoundedRect_Height",
        "corner_radius": "RoundRectXSec_Radius",
        "radius_br": "RoundRectXSec_RadiusBR",
        "radius_bl": "RoundRectXSec_RadiusBL",
        "radius_tl": "RoundRectXSec_RadiusTL",
        "radius_sym": "RoundedRect_RadiusSymmetryType",
        "skew": "RoundRect_Skew", "vskew": "RoundRect_VSkew",
        "keystone": "RoundRect_Keystone",
        "key_corner": "RoundRectXSec_KeyCorner",
    },
}


def _write_fuselage_section(vsp, xsec, p, idx, shape, fallback_w, fallback_h):
    """按该截面的形状写它的尺寸参数。缺参时用收缩曲线给的初值兜底。"""
    mapping = FUSAGE_SECTION_PARAMS_ALIAS.get(shape, FUSELAGE_SHAPE_PARAMS.get(shape, {}))
    if not mapping:
        return                      # "点"截面没有任何尺寸参数
    for field, pname in mapping.items():
        val = p.get("sec%d_%s" % (idx, field))
        if val is None:
            if field == "width":
                val = fallback_w
            elif field == "height":
                val = fallback_h
            elif field == "diameter":
                val = (fallback_w + fallback_h) / 2.0
            else:
                continue            # 指数/圆角这类没有兜底意义，用 OpenVSP 默认
        try:
            vsp.SetParmVal(vsp.GetXSecParm(xsec, pname), float(val))
        except Exception:           # noqa: BLE001
            pass


# 形状名别名（历史写法/前端可能传"超椭圆截面"之类）
FUSAGE_SECTION_PARAMS_ALIAS = {
    "超椭圆截面": FUSELAGE_SHAPE_PARAMS["超椭圆"],
    "圆形": FUSELAGE_SHAPE_PARAMS["圆"],
    "椭圆形": FUSELAGE_SHAPE_PARAMS["椭圆"],
    "矩形": FUSELAGE_SHAPE_PARAMS["圆角矩形"],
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


def build_fuselage(vsp, p, hits, ref=None, quality=None, sect=None):
    g = vsp.AddGeom("FUSELAGE")
    vsp.SetGeomName(g, "fuselage")
    # 网格密度必须在这里写：本函数内部会 Update 十几次，之后再写 Tess 无效。
    apply_quality(vsp, g, quality, "body")
    hits["length"] = setp(vsp, g, "Design", "Length", p.get("length", 8.5))
    # **必须先 Update 再插站位**（2026-11-14 实测）：InsertXSec 会把新站位按
    # "当前"长度换算成绝对位置，而 Length 刚写下去还没生效时，OpenVSP 用的是
    # 加几何时的默认长度（8.5）。结果新站位落在错误的绝对位置，几何长度变成
    # 12.192 → 28.125 这种倍数关系：**只要机身截面数 > 4（需要插站位）且
    # 长度不等于 8.5，机身就会变长 2 倍以上**。
    # 之前没人发现，是因为默认模板的机身正好是 8.5 m 且只有 3 个中间截面。
    vsp.Update()

    # 位置：**必须走相对模式**（2026-11-14 实测）。
    # OpenVSP 的机身对 `X_Location` 只在 `Abs_Or_Relitive_flag=0` 时生效：
    # 默认绝对模式（1）下写 X_Location 包围盒纹丝不动——"机身不能平移"这个
    # 错误结论就是这么来的。改成 0 之后 X_Location=10 → 包围盒 10..14。
    if any(k in p for k in ("x_pos", "y_pos", "z_pos")):
        setp(vsp, g, "XForm", "Abs_Or_Relitive_flag", 0.0)
        hits["x_pos"] = setp(vsp, g, "XForm", "X_Location", p.get("x_pos", 0.0))
        hits["y_pos"] = setp(vsp, g, "XForm", "Y_Location", p.get("y_pos", 0.0))
        hits["z_pos"] = setp(vsp, g, "XForm", "Z_Location", p.get("z_pos", 0.0))
        vsp.Update()

    # 基准宽高：只用于"某个截面的宽高参数缺失"时兜底。
    # 2026-11-07 起 max_width / max_height **不再是用户参数**（实测改了整体几何不动，
    # 只有兜底作用），所以这里读不到就退回常量，通常每截面的宽高都是齐的。
    w = float(p.get("max_width", 1.15))
    h = float(p.get("max_height", 1.55))
    # 形状与尺寸都是**逐截面**的（2026-11-07）：机身形面完全由截面决定，
    # 不再有"整体截面形状"和头尾收缩参数。
    # 首尾两个截面是 OpenVSP 自带的尖头点（XS_POINT），不参与形状切换。
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)

    # **站位数**：OpenVSP 机身默认 3 个中间截面（加首尾两个尖头共 5 个）。
    # sec_count 指定要几个中间站位，多了用 InsertXSec 加，少了用 CutXSec 删。
    #
    # **插入位置很关键**：InsertXSec(g, index) 是"插在 index 之后"。
    # 插在 index 1 会让新站位挤到机头附近、后面所有站位序号后移一位，
    # 界面上的"第2截面"就变成了新插入的那个。所以插在最后一个中间截面之后。
    want_sec = int(p.get("sec_count", 0) or 0)
    have_sec = n - 2
    if want_sec > have_sec:
        for _ in range(want_sec - have_sec):
            try:
                vsp.InsertXSec(g, n - 2, vsp.XS_ELLIPSE)
                vsp.Update()
            except Exception:       # noqa: BLE001
                break
            sid = vsp.GetXSecSurf(g, 0)
            n = vsp.GetNumXSec(sid)
    elif want_sec < have_sec:
        # 减截面：OpenVSP 没有 DeleteXSec，用 CutXSec（切下并移除），从末尾往前删
        for _ in range(have_sec - want_sec):
            try:
                vsp.CutXSec(g, n - 2)
                vsp.Update()
            except Exception:       # noqa: BLE001
                break
            sid = vsp.GetXSecSurf(g, 0)
            n = vsp.GetNumXSec(sid)
    hits["n_sections"] = n - 2
    inner = list(range(1, n - 1))

    # ---- 站位与偏心的写入**放在切形状之前**（2026-11-15 提速）----
    # 写 XLocPercent 必须"写一个 Update 一次"（否则只有第一个落地，见下），
    # 而每次 Update 都会重建整条机身蒙皮。如果等形状都切成「通用」了再写，
    # 11 个站位就是 11 次**复杂**蒙皮重建（实测 F-16 机身 0.88 s）。
    # 挪到切形状之前：这 11 次重建都在简单椭圆截面上做（每次 ~10 ms），
    # 切形状只做一次。几何结果完全一致（位置是截面自身参数，切形状不动它）。
    # 站位（XLocPercent）：实测中间站位可写，首尾两个是派生量。
    #
    # **总是写**（不只写用户改过的）：站位是"这一节在机身哪个位置"的唯一定义，
    # 界面上的读数必须等于内核里的实际值。加站位时 OpenVSP 会把新站位
    # 放在 0.875 这种"贴着上一个"的位置，而不是均分——界面显示均分、
    # 实际却不是，读数就成了假的。均分值 = idx/(count+1)，与 OpenVSP
    # 原生 3 站位的 0.25/0.5/0.75 完全一致，所以默认算例的外形不变。
    # **每写一个站位就要 Update 一次**（2026-11-14 实测）：一口气写 11 个再 Update，
    # 只有第一个生效，其余被 OpenVSP 的站位排序逻辑丢掉——界面上的"截面位置"
    # 因此长期是"只有第 1 个能改"，F-16 这种按真实分布布站的模型会整段挤到前面。
    # 实测：都写后统一 Update → [0, .056, .25, .5, .75, …]；逐个 Update → 全部落地。
    loc_applied = False
    for k, i in enumerate(inner):
        key = "sec%d_xloc" % (k + 1)
        x = p.get(key)
        if x is None:
            continue
        try:
            vsp.SetParmVal(vsp.GetXSecParm(vsp.GetXSec(sid, i), "XLocPercent"),
                           float(x))
            vsp.Update()
            sid = vsp.GetXSecSurf(g, 0)     # Update 后曲面句柄会换，必须重取
            loc_applied = True
        except Exception:       # noqa: BLE001
            pass
    if loc_applied:
        hits["xloc"] = True

    # 垂向偏心（sec{i}_zoff）：此前是**空转参数**——声明了、内核从没读过，
    # 用户改了没有任何反应。实测机身截面有可写的 ZLocPercent，
    # 且只影响该截面（逐站位写、逐站位读，互不串）。
    #
    # **量纲**：ZLocPercent 是"偏移量占机身长度的百分比"，不是米。
    # 实测 8.5 m 机身写 0.10 → 中心偏移 0.85 m = 10% × 8.5 m。
    # 所以这里的 zoff（米）要除以长度换算成百分比。
    length = float(p.get("length", 8.5))
    off_applied = False
    for k, i in enumerate(inner):
        # 横向 + 垂向偏心（2026-11-22 起中间截面也支持 Y）：
        # 两者量纲相同，都是"占机身长的百分比"，所以 yoff/zoff（米）÷ 长度。
        for field, parm in (("yoff", "YLocPercent"), ("zoff", "ZLocPercent")):
            v = p.get("sec%d_%s" % (k + 1, field))
            if v is None:
                continue
            try:
                pct = float(v) / length if length > 1e-6 else 0.0
                vsp.SetParmVal(
                    vsp.GetXSecParm(vsp.GetXSec(sid, i), parm), pct)
                off_applied = True
            except Exception:       # noqa: BLE001
                pass
    if off_applied:
        vsp.Update()
        hits["yoff"] = True
        hits["zoff"] = True

    # 端截面（机头/机尾）的位置（2026-11-22 用户要求"所有截面都要有 x、y、z"）。
    # GOTCHA：端截面的 XLocPercent 是**派生量**——写进去 OpenVSP 立刻抹回 0/1，
    # 几何不动（实测，3.42.3）；YLocPercent / ZLocPercent 则确实生效。
    # 所以这里只写 Y/Z，X 在界面上只读展示。
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    cap_off = False
    for cap_idx, xsec_i in ((0, 0), (n - 1, n - 1)):
        # cap_idx 是**界面键名里的编号**：机头 = 0、机尾 = 中间截面数 + 1
        # = (XSec 总数 - 2) + 1 = n - 1，与 XSec 索引正好相同。
        for field, parm in (("yoff", "YLocPercent"), ("zoff", "ZLocPercent")):
            v = p.get("sec%d_%s" % (cap_idx, field))
            if v is None:
                continue
            try:
                pct = float(v) / length if length > 1e-6 else 0.0
                vsp.SetParmVal(
                    vsp.GetXSecParm(vsp.GetXSec(sid, xsec_i), parm), pct)
                cap_off = True
            except Exception:       # noqa: BLE001
                pass
    if cap_off:
        vsp.Update()
        hits["cap_off"] = True


    # 位置写完后句柄可能已换，后面切形状要重新取
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)

    # 逐截面形状（默认椭圆）
    shapes = [p.get("sec%d_shape" % (k + 1)) or "椭圆" for k in range(len(inner))]

    # ---- 形状切换 ----
    # ChangeXSecShape 每次都会重建整条机身蒙皮（实测单次约 175 ms），所以：
    #   1) 椭圆是默认形状，不用切；
    #   2) 连续相同形状的截面用 CopyXSec/PasteXSec 批量复制，而不是逐个切。
    switched = 0
    k = 0
    while k < len(inner):
        code = shape_code(vsp, shapes[k])
        j = k
        while j + 1 < len(inner) and shape_code(vsp, shapes[j + 1]) == code:
            j += 1
        group = inner[k:j + 1]
        if code != vsp.XS_ELLIPSE:
            try:
                vsp.ChangeXSecShape(sid, group[0], code)
                switched += 1
                if len(group) > 1:
                    vsp.CopyXSec(g, group[0])
                    for i2 in group[1:]:
                        vsp.PasteXSec(g, i2)
                        switched += 1
            except Exception:           # noqa: BLE001  复制失败就逐个切（慢但正确）
                for i2 in group:
                    try:
                        vsp.ChangeXSecShape(sid, i2, code)
                        switched += 1
                    except Exception:   # noqa: BLE001
                        pass
        k = j + 1
    vsp.Update()
    # ChangeXSecShape 会**重建整个 XSecSurf**，之前拿到的 sid 就此失效。
    # 不重新取的话，后面所有 GetXSec(sid, i) 都指向旧曲面——
    # 写尺寸时参数名对不上（圆截面找不到 Ellipse_Width），
    # 更糟的是往失效句柄上写会把形状又拨回椭圆。
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    # 只在真的切过形状时上报。全椭圆（最常见）时不写这个键——
    # 诊断口径是"值为 False 即未落地"，写了 False 会被当成失败，
    # 于是默认算例每次都报一条假告警（2026-11-07 实测：切椭圆时 switched=0）。
    if switched:
        hits["xsec_shape"] = True
    hits["section_shapes"] = shapes or False

    # ---- 尺寸：逐截面、按各自的形状写 ----
    # 每种形状的参数名不同（圆只有 Circle_Diameter、超椭圆还有 M/N…），
    # 以前不分形状一律写宽/高，选圆时等于把宽度值丢掉、选超椭圆时缺指数。
    # 缺参的截面按内部收缩曲线给一个初值，保证老算例/新加截面不会退化。
    sizes = []
    for k, i in enumerate(inner):
        idx = k + 1
        t = k / max(1, len(inner) - 1) if len(inner) > 1 else 0.5
        scale = _taper_scale(t)
        xsec = vsp.GetXSec(sid, i)
        try:
            _write_fuselage_section(vsp, xsec, p, idx,
                                    shapes[k], w * scale, h * scale)
            # 前/后向聚类：OpenVSP 每个 XSec 都有的 FwdCluster / AftCluster，
            # 控制与相邻截面之间的曲面过渡（不是整机收缩比例，那个已删）
            for field, pname in (("fwd_cluster", "FwdCluster"),
                                 ("aft_cluster", "AftCluster")):
                val = p.get("sec%d_%s" % (idx, field))
                if val is not None:
                    try:
                        vsp.SetParmVal(vsp.GetXSecParm(xsec, pname), float(val))
                    except Exception:     # noqa: BLE001
                        pass
            sizes.append(round(scale, 3))
        except Exception:               # noqa: BLE001
            pass
        # 四象限塑形参数（2026-11-17）：反解读出来的"截面处曲面怎么离开这个截面"。
        # 少了它们，机头会从"圆钝雷达罩"变成"尖锥"（实测 x<0.06 m 内半径
        # 0.048 而不是 0.150）。这里只做"有就写回"，没有就用内核默认。
        quad = p.get("sec%d_quad" % idx)
        if isinstance(quad, dict):
            for name, val in quad.items():
                try:
                    vsp.SetParmVal(vsp.GetXSecParm(xsec, name), float(val))
                except Exception:     # noqa: BLE001
                    pass
    vsp.Update()
    hits["section_sizes"] = sizes or False

    # ---- 机头/机尾端截面（2026-11-08）----
    # 键名沿用 sec{n}_ 体系：机头 = sec0_*，机尾 = sec{sec_count+1}_*。
    # 默认「点」= OpenVSP 原生尖头，不切形状，外形与以前完全一致。
    # 实测切形状是**稳定生效**的（8 m 机身：尖头体积 33.566，
    # 首尾切圆 D=0.5 → 34.851，切椭圆 0.6×0.9 → 35.245），
    # 但端盖 CapU*Option 无论首尾是什么形状都量不出差异，所以不做端盖参数。
    cap_hits = {}
    count = int(p.get("sec_count", 0) or 0)
    for cap_idx, pos, tag in ((0, 0, "nose"), (count + 1, n - 1, "tail")):
        shape_name = p.get("sec%d_shape" % cap_idx) or "点"
        code = shape_code(vsp, shape_name)
        # 端截面的四象限塑形参数**必须先写**：机头就是「点」端截面，
        # 形状那一支会 continue，写在后面就永远轮不到它——机头的圆钝弧度
        # 恰恰主要来自端截面这几个值（2026-11-17 实测：漏写时机头仍是尖锥）。
        _quad = p.get("sec%d_quad" % cap_idx)
        if isinstance(_quad, dict):
            try:
                cap_x = vsp.GetXSec(sid, pos)
                for name, val in _quad.items():
                    vsp.SetParmVal(vsp.GetXSecParm(cap_x, name), float(val))
            except Exception:          # noqa: BLE001
                pass
        if code == vsp.XS_POINT:
            continue                       # 已是尖点，OpenVSP 原生就是这样
        try:
            vsp.ChangeXSecShape(sid, pos, code)
            vsp.Update()
            # ChangeXSecShape 会重建整条蒙皮，sid/n 都要重新取
            sid = vsp.GetXSecSurf(g, 0)
            n = vsp.GetNumXSec(sid)
            cap_xsec = vsp.GetXSec(sid, pos)
            _write_fuselage_section(vsp, cap_xsec, p, cap_idx,
                                    shape_name, w * 0.5, h * 0.5)
            quad = p.get("sec%d_quad" % cap_idx)
            if isinstance(quad, dict):
                for name, val in quad.items():
                    try:
                        vsp.SetParmVal(vsp.GetXSecParm(cap_xsec, name), float(val))
                    except Exception:     # noqa: BLE001
                        pass
            cap_hits[tag] = True
        except Exception:                  # noqa: BLE001  切不动就保持尖头
            cap_hits[tag] = False
    if cap_hits:
        vsp.Update()
        hits["cap_shape"] = all(cap_hits.values())

    # ---- 端盖（2026-11-16）----
    # 为什么补这一步：机身首尾若不是「点」，OpenVSP 默认**不给端盖**，导出的
    # 预览网格就是一个开口管子——b737 机尾那个"空洞"就是这么来的（实测机身
    # 784 个三角面里有 16 条开口边，正好是尾端那一圈）。
    # 源文件本身是带盖的：b737 的 Fuselage 写着 CapUMaxOption=1（平盖）、
    # CapUMinOption=0（机头是尖点，不需要盖），照着写就与源模型一致。
    # 2026-11-08 那次"CapU*Option 量不出差异"的探测是拿体积做的对照，而
    # MassProp/CompGeom 本来就会给开口面自动补盖，所以那个实验看不出端盖有没有；
    # 这次拿网格开口边数验，才是对的口径。
    # ---- 逐截面纵向细分（2026-11-17）----
    # 必须放在所有 Update 之后：SectTess_U 是"导出网格时怎么离散"的参数，
    # 不受建件顺序限制（与 Tess_U/Tess_W 不同），晚写也生效。
    # 只在预览档位下写——分析模型（quality=None）保持内核默认，CompGeom 口径不动。
    preset = QUALITY_PRESETS.get(quality) or {}
    sect = sect if sect is not None else preset.get("sect")
    if sect:
        # 细分段数按**长度**折算：38 m 机身用满 20 段，3.7 m 的发动机吊挂只要 6 段。
        # 不折算的话，吊挂/短舱这种小件会被塞进同样多的环（短舱一度涨到 1.5 万面，
        # 占整机面数的三成，纯属浪费）。
        try:
            length_m = float(p.get("length", 0.0) or 0.0)
        except (TypeError, ValueError):
            length_m = 0.0
        if sect is not None and "sect" not in (preset or {}):
            eff = sect
        elif length_m > 0:
            eff = max(6, min(int(sect), int(round(float(sect) * length_m / 25.0))))
        else:
            eff = int(sect)
        sid = vsp.GetXSecSurf(g, 0)
        for i in range(vsp.GetNumXSec(sid)):
            try:
                vsp.SetParmVal(vsp.GetXSecParm(vsp.GetXSec(sid, i), "SectTess_U"),
                               float(eff))
            except Exception:       # noqa: BLE001
                pass

    for cap_idx, parm in ((0, "CapUMinOption"), (count + 1, "CapUMaxOption")):
        shape_name = p.get("sec%d_shape" % cap_idx) or "点"
        if shape_code(vsp, shape_name) == vsp.XS_POINT:
            setp(vsp, g, "EndCap", parm, 0.0)     # 尖点端不需要盖
            continue
        setp(vsp, g, "EndCap", parm, 1.0)         # 1 = 平盖
    # 这里**不 Update**：调用方（mesh_for / do_build）本来就会 Update 一次，
    # 多这一次要重建整条机身蒙皮，实测 737 机身多花 0.3~0.6 s。

    return g


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def set_xsec1(vsp, gid, name, value, group="XSec_1"):
    """按 OpenVSP 的段驱动接口设置某一段的参数。

    `SetParmVal(geom, name, "XSec_1", value)` 直接定位到第 1 段，
    比遍历参数 ID 再猜序号可靠得多（那段组名是 XSec_1，不是显示用的 XSec）。
    多段机翼时把 group 换成 "XSec_2" / "XSec_3"… 即可定位到对应段。
    """
    try:
        vsp.SetParmVal(gid, name, group, float(value))
        got = vsp.GetParmVal(gid, name, group)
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
    # 用户显式改过的逐段键（见 case.set_param 里的 sec_touched 机制）
    touched = set(p.get("sec_touched") or [])

    # 逐段参数：sec_count 段，每段在 OpenVSP 里对应一组 XSec_N。
    # 段数 >1 时必须用 SplitWingXSec 拆段，否则第 2 段的参数无处可写。
    n_sec = int(p.get("sec_count", 1) or 1)
    n_sec = max(1, min(6, n_sec))
    for i in range(1, n_sec):
        try:
            vsp.SplitWingXSec(g, i)
            vsp.Update()
        except Exception as e:       # noqa: BLE001
            hits["split"] = False
            n_sec = i          # 拆不动就退回到能拆的段数
            break

    try:
        vsp.SetDriverGroup(g, 1, vsp.SPAN_WSECT_DRIVER,
                           vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
        vsp.Update()
        hits["driver"] = True
    except Exception:               # noqa: BLE001
        hits["driver"] = False

    if n_sec <= 1:
        # 单段：整体参数直接写到第 1 段（与原逻辑一致）
        hits["span"] = set_xsec1(vsp, g, "Span", span / 2.0)
        hits["root_chord"] = set_xsec1(vsp, g, "Root_Chord", root)
        hits["tip_chord"] = set_xsec1(vsp, g, "Tip_Chord", tip)
        hits["sweep"] = set_xsec1(vsp, g, "Sweep", p.get("sweep", 3.0))
        hits["dihedral"] = set_xsec1(vsp, g, "Dihedral", p.get("dihedral", 5.0))
        if "twist" in p:
            hits["twist"] = set_xsec1(vsp, g, "Twist", p["twist"])
    else:
        # 多段：每段单独切驱动组，然后写该段的参数。
        #
        # **写入顺序很关键**：段 s 的梢弦与段 s+1 的根弦是同一个物理量
        # （都落在 XSec[s].Root_Chord 上）。按 s 递增顺序写会互相覆盖——
        # 段 1 刚写好的梢弦被段 2 的根弦盖掉，表现为"改段参数没反应"。
        # 正确做法：先从前往后写根弦（段 s 的根弦落在 XSec[s-1].Root_Chord），
        # 再从后往前写梢弦（段 s 的梢弦落在 XSec[s].Root_Chord），
        # 这样相邻段共用的那个弦长以"前段的梢弦"为准，符合工程直觉。
        for s in range(1, n_sec + 1):
            try:
                vsp.SetDriverGroup(g, s, vsp.SPAN_WSECT_DRIVER,
                                   vsp.ROOTC_WSECT_DRIVER, vsp.TIPC_WSECT_DRIVER)
            except Exception:       # noqa: BLE001
                pass
        vsp.Update()

        def seg_val(s, field, fallback):
            """取某段的参数值。

            只对"用户显式改过的"逐段键生效（sec_touched 里有记录）；
            没改过的用整体参数推导的默认值。否则界面上的建议值会
            盖掉整体参数的效果——改翼展/根弦却不生效。
            """
            key = "sec%d_%s" % (s, field)
            if key in touched and p.get(key) is not None:
                return float(p[key])
            return float(fallback)

        # 展长、后掠、上反、扭转：各段独立，先写
        for s in range(1, n_sec + 1):
            grp = "XSec_%d" % s
            hits["seg%d_span" % s] = set_xsec1(
                vsp, g, "Span", seg_val(s, "span", span / 2.0 / n_sec), group=grp)
            hits["seg%d_sweep" % s] = set_xsec1(
                vsp, g, "Sweep", seg_val(s, "sweep", p.get("sweep", 3.0)), group=grp)
            hits["seg%d_dihedral" % s] = set_xsec1(
                vsp, g, "Dihedral", seg_val(s, "dihedral", p.get("dihedral", 5.0)),
                group=grp)
            hits["seg%d_twist" % s] = set_xsec1(
                vsp, g, "Twist", seg_val(s, "twist", p.get("twist", 0.0)), group=grp)

        # 根弦：**只有第 1 段有独立根弦**。
        # 段 s 的根弦落在 XSec[s-1]，而段 s-1 的梢弦也落在 XSec[s-1] —— 同一个
        # 物理量（交界截面的弦长）。以前把 2..n 段的根弦也写一遍，结果是
        # 后写的覆盖前写的：实测段2 根弦写 4.0、读回 1.0（= 段1 的梢弦）。
        # 所以这里只写第 1 段，其余交界弦长以"前一段的梢弦"为准。
        hits["seg1_root_chord"] = set_xsec1(
            vsp, g, "Root_Chord", seg_val(1, "root_chord", root), group="XSec_1")
        # 梢弦：从最后一段往前写（落 XSec[s].Root_Chord）
        for s in range(n_sec, 0, -1):
            hits["seg%d_tip_chord" % s] = set_xsec1(
                vsp, g, "Tip_Chord", seg_val(s, "tip_chord", tip),
                group="XSec_%d" % s)

    # 翼型：NACA 四位 = 弯度 / 弯度位置 / 相对厚度 三个连续参数。
    # OpenVSP 的翼面截面默认就是 XS_FOUR_SERIES，直接改这三个即可，不必导入翼型文件。
    camber, camber_loc, thick = parse_naca4(p.get("airfoil", "NACA 2412"))
    hits["thick_chord"] = setp_all(vsp, g, "XSecCurve", "ThickChord", thick)
    hits["camber"] = setp_all(vsp, g, "XSecCurve", "Camber", camber)
    hits["camber_loc"] = setp_all(vsp, g, "XSecCurve", "CamberLoc", camber_loc)

    # **逐段翼型**（sec{s}_airfoil）：每段用各自的翼型。
    #
    # 这里踩过一个坑：按组名 "XSecCurve_1" 写是**假成功**——值能读回，
    # 几何却纹丝不动（实测厚度恒为 0.19984）。原因是组名 "XSecCurve_N"
    # 不是内核里的真实组名（真实组名都叫 "XSecCurve"），它匹配不到东西，
    # 写入落到了别处。
    #
    # 可靠做法：用 `GetXSecParm(xsec, "ThickChord")` 按**站位**取参数 ID。
    # 翼面有 n_sec+1 个站位（站位 k 的翼型属于第 k 段），
    # 实测写站位 0 的 ThickChord 只让根部变厚，其余站位不变。
    _set_segment_airfoils(vsp, g, p, n_sec, touched, hits)

    # 定位一律用绝对坐标，避免相对标志位把 X_Location 吃掉（陷阱 7）
    setp(vsp, g, "XForm", "Abs_Or_Relitive_flag", 0.0)
    hits["x_pos"] = setp(vsp, g, "XForm", "X_Location", p.get("x_pos", 3.3))
    # 横向位置（2026-11-08 用户要求补上）。
    # **坑**：对称件直接平移 Y 会让左右两半分开 —— OpenVSP 是先平移、再按
    # 世界 y=0 镜像，实测 span=11、y_pos=2 时 Y 范围是 -7.5~7.5（中间裂 4 m 的缝）。
    # 所以非 0 的 Y 只在"单侧翼"语义下成立：先关镜像，再平移。
    y_val = float(p.get("y_pos", 0.0) or 0.0)
    hits["y_pos"] = setp(vsp, g, "XForm", "Y_Location", y_val)
    if abs(y_val) > 1e-9 and not p.get("_sym_explicit"):
        setp(vsp, g, "Sym", "Sym_Planar_Flag", 0.0)
        hits["sym_off"] = True
    hits["z_pos"] = setp(vsp, g, "XForm", "Z_Location", p.get("z_pos", 0.45))
    if "incidence" in p:
        # **安装角必须绕 Y 轴**（2026-11-07 实测纠正）：
        # 坐标约定 X 为机身纵轴（顺气流）、Y 为展向、Z 向上。
        # 既有一版写的是 X_Rotation —— 那是绕纵轴横滚，实测
        # incidence=5°/10° 时翼尖 z 分别抬到 0.533/1.008 m
        # （≈ 半展 5.5 m × sin θ），也就是"左翼尖上一片、右翼尖下一片"，
        # 与"抬头安装"完全不是一回事，用户看到的几何和预期不符。
        # 绕 Y 轴才是让弦线绕前缘抬头/低头，即真正的安装角。
        # 垂尾的 X_Rotation=90°（见 build_vtail）是另一件事，不受影响。
        hits["incidence"] = setp(vsp, g, "XForm", "Y_Rotation", p["incidence"])
    return g


def _set_segment_airfoils(vsp, g, p, n_sec, touched, hits):
    """逐段写翼型（sec{s}_airfoil）。

    翼面有 n_sec+1 个站位：站位 0 是根，站位 k（1<=k<n_sec）是第 k 段与
    第 k+1 段的交界，站位 n_sec 是梢。**第 s 段的翼型落在站位 s-1**——
    实测写站位 0 的 ThickChord 只让根部变厚，写站位 1 只影响中段。

    只写用户显式改过的段（sec_touched 里有记录的）；没改过的仍用整体翼型。

    为什么不能用组名 "XSecCurve_N"：那个组名在核心里不存在（真实组名统一
    叫 "XSecCurve"），写进去值能读回但几何不动——是典型的"看起来成功、
    实际没生效"。用 GetXSecParm 按站位取参数 ID 才可靠。
    """
    try:
        sid = vsp.GetXSecSurf(g, 0)
        n_xsec = vsp.GetNumXSec(sid)
    except Exception:           # noqa: BLE001
        return
    applied = []
    for s in range(1, n_sec + 1):
        key = "sec%d_airfoil" % s
        name = p.get(key)
        if key not in touched or not name:
            continue
        camber, camber_loc, thick = parse_naca4(name)
        station = s - 1
        if station < 0 or station >= n_xsec:
            continue
        ok = True
        for parm, val in (("ThickChord", thick), ("Camber", camber),
                          ("CamberLoc", camber_loc)):
            try:
                pid = vsp.GetXSecParm(vsp.GetXSec(sid, station), parm)
                vsp.SetParmVal(pid, val)
            except Exception:   # noqa: BLE001
                ok = False
        if ok:
            applied.append(s)
    if applied:
        vsp.Update()
        hits["segment_airfoil"] = applied


def build_wing(vsp, p, hits, ref=None, quality=None):
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "wing")
    apply_quality(vsp, g, quality, "wing")
    # 主翼是**镜像件**（左右两片由 y=0 镜像生成），Y 位置无意义：
    # 平移 Y 只会把两半拉开、中间裂缝（用户 2026-11-14：「调整主翼 y 轴位置，
    # 会只出现一半机翼」）。模型层已经把 y_pos 从参数表里删了，这里再兜一道，
    # 保证老算例里残留的 y_pos 也不会被写进几何。
    q = dict(p)
    q["y_pos"] = 0.0
    return _wing_core(vsp, g, q, hits)


def _wing_ac(p):
    """机翼气动中心的纵向位置：前缘位置 + 1/4 根弦。"""
    return float(p.get("x_pos", 3.3)) + 0.25 * float(p.get("root_chord", 1.6))


def _tail_x_le(p, ref):
    """尾翼前缘的纵向位置。

    2026-11-14 起尾翼用**绝对 X**（用户要求：改主翼不该带动机尾），
    直接读 `x_pos`。只有老算例还留着力臂 `arm`，这里按老公式折算一次，
    保证打开旧文件几何不变。
    """
    if p.get("x_pos") is not None:
        return float(p["x_pos"])
    wing_ac = (ref or {}).get("wing_ac")
    if wing_ac is None:
        wing_ac = 3.3 + 0.25 * 1.6
    arm = float(p.get("arm", 4.2))
    return wing_ac + arm - 0.25 * float(p.get("root_chord", 1.1))


def build_htail(vsp, p, hits, ref=None, quality=None):
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "htail")
    apply_quality(vsp, g, quality, "wing")
    q = dict(p)
    q["x_pos"] = _tail_x_le(p, ref)
    _wing_core(vsp, g, q, hits)
    return g


def build_vtail(vsp, p, hits, ref=None, quality=None):
    g = vsp.AddGeom("WING")
    vsp.SetGeomName(g, "vtail")
    apply_quality(vsp, g, quality, "wing")
    # 关掉镜像（Sym_Planar_Flag=0）：垂尾只有一片。
    # 镜像平面是**世界 Y=0**，与 geom 是否旋转无关。转 90° 后翼面厚度方向正好也是 Y，
    # 于是镜像出来的那一片与自身重合 → STL 出现成对重复三角形（面积 2 倍、体积 +54.9%），
    # CompGeom 也按两片算（TotalArea 是应有值的 2 倍）。
    # 实测：关镜像后 TotalSpan = XSec_1.Span（不再乘 2），几何高度 = 用户填的 height。
    # 布局（2026-11-14）：默认单片垂尾必须关镜像，否则镜像出的那一片与自身
    # 重合 → 面积/体积翻倍。双垂尾（或 V 尾）才打开镜像。
    sym_on = str(p.get("sym") or "单侧") in ("左右对称", "对称", "双垂尾", "1", "sym")
    hits["sym_off"] = setp(vsp, g, "Sym", "Sym_Planar_Flag",
                           2.0 if sym_on else 0.0)
    vsp.Update()
    # 关镜像后 TotalSpan 等于 Span 本身，仍要按「全展 = 2×Span」的映射给值，
    # 所以这里保留 ×2：_wing_core 内部再除以 2，净效果是 Span = height。
    q = dict(p)
    q["height"] = float(p.get("height", 1.6)) * 2.0
    q["x_pos"] = _tail_x_le(p, ref)
    # 横向位置：垂尾是**单侧件**，y 有意义（双垂尾就是 ±y 两个；左右对称则
    # 由镜像再长出一片）。这里不要学平尾写死 0——之前那行误落到本函数，
    # 结果垂尾的横向位置完全无效（2026-11-15 修）。
    q["y_pos"] = float(p.get("y_pos", 0.0) or 0.0)
    # 布局由上面的 Sym_Planar_Flag 决定，别让 _wing_core 因为 y≠0 又把它关掉
    q["_sym_explicit"] = True
    _wing_core(vsp, g, q, hits)
    # 垂尾 = 机翼绕 X 轴转 90°
    hits["rotate90"] = setp(vsp, g, "XForm", "X_Rotation", 90.0)
    setp(vsp, g, "XForm", "Z_Location", p.get("z_pos", 0.55))
    return g


def build_pod(vsp, p, hits, ref=None, quality=None):
    g = vsp.AddGeom("POD")
    vsp.SetGeomName(g, "pod")
    apply_quality(vsp, g, quality, "body")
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


def build_prop(vsp, p, hits, ref=None, quality=None):
    """螺旋桨（OpenVSP PROP）。

    ⚠ 本部件有一条与别的几何都不同的内核口径（2026-11-07 实测）：
        PROP 的桨叶曲面**只在首次 Update 时按当时的参数生成**，
        之后再改参数、再 Update，几何一动不动。
        实测：Diameter 30→5 读回 5.000，包围盒仍是 15 m 半径；
              存盘重新读入才变成 2.5 m。
        所以写法必须是"AddGeom → 把参数全设完 → 由调用方 Update 一次"。
        do_build / mesh_for 都是建完一次性 Update，天然满足；
        千万不要在本函数里插 Update，否则后面的参数全部失效。
    实测有效参数（每次从零建模型）：
        直径 1/2/4 → 包围盒 0.898/1.795/3.591（半径 = 直径/2）；
        叶片数 2/3/4/6 → 三角面 928/1392/1856/2784（每叶 464 面）；
        预锥角 0→15° 轴向跨度 0.098→0.252；首叶方位 0→45° 周向位置变化。
    """
    g = vsp.AddGeom("PROP")
    vsp.SetGeomName(g, "prop")
    # Tess 只写参数、不触发 Update，可以安全地放在首次 Update 之前
    apply_quality(vsp, g, quality, "prop")
    hits["max_diameter"] = setp(vsp, g, "Design", "Diameter",
                                p.get("max_diameter", 1.9))
    hits["num_blade"] = setp(vsp, g, "Design", "NumBlade", p.get("num_blade", 3))
    hits["beta34"] = setp(vsp, g, "Design", "Beta34", p.get("beta34", 25.0))
    hits["precone"] = setp(vsp, g, "Design", "Precone", p.get("precone", 0.0))
    hits["rotate"] = setp(vsp, g, "Design", "Rotate", p.get("rotate", 0.0))
    # 枚举 → 0/1。接受中文（界面）与数字（旧算例）两种写法
    rev = p.get("reverse", 0)
    rev_flag = 1.0 if rev in (1, "1", True, "反向") else 0.0
    hits["reverse"] = setp(vsp, g, "Design", "ReverseFlag", rev_flag)
    # 布局（2026-11-15）：镜像件的桨要左右各一片。JOBY 的翼尖桨就是这样，
    # 不镜像时整机翼展少了 1.6 m（14.20 → 12.57）。
    sym_on = str(p.get("sym") or "单侧") in ("左右对称", "对称", "双桨", "1", "sym")
    hits["sym"] = setp(vsp, g, "Sym", "Sym_Planar_Flag", 2.0 if sym_on else 0.0)
    # ⚠ 顺序有讲究：必须**先**把 Abs_Or_Relitive_flag 拨到 0（相对模式），
    # 再写旋转/平移。绝对模式下 Y_Rotation 写进去会被内核立刻打回 0
    # （实测：先写旋转再拨 flag，读回恒 0、几何一动不动）。
    setp(vsp, g, "XForm", "Abs_Or_Relitive_flag", 0.0)
    # 桨盘倾角（2026-11-14）：PROP 原生桨盘在 Y-Z 平面（轴线沿 X，螺旋桨朝前）。
    # 绕 Y 转 90° 得到水平桨盘（旋翼）。实测包围盒 (0.22,4.01,4.01)
    # → (4.01,4.01,0.22)，与源文件的 Y_Rotation 一一对应——S-97 两个主旋翼就是 90°。
    # 必须写在**首次 Update 之前**（PROP 的几何只在首次 Update 时生成）。
    hits["disc_tilt"] = setp(vsp, g, "XForm", "Y_Rotation",
                             p.get("disc_tilt", 0.0))
    hits["x_pos"] = setp(vsp, g, "XForm", "X_Location", p.get("x_pos", 3.6))
    hits["y_pos"] = setp(vsp, g, "XForm", "Y_Location", p.get("y_pos", 3.2))
    hits["z_pos"] = setp(vsp, g, "XForm", "Z_Location", p.get("z_pos", -0.15))
    return g


def build_nacelle(vsp, p, hits, ref=None, quality=None):
    """发动机短舱：唇口 → 最大直径 → 尾喷 的回转体。

    为什么是"多截面回转体"而不是 OpenVSP 的 POD：
        POD 只有 Length + FineRatio 两个量，形状被内核锁成椭球状，做不出
        "前缘唇口细、中段最粗、尾喷收口"这三段感。这里复用机身的多截面
        放样器（FUSELAGE），三个截面全是「圆」，就得到一条能调参的回转体。

    为什么不是源文件那种 Duct：
        b737 里的 Duct 是 OpenVSP **脚本自定义几何**（CustomScripts/Duct.vsppart，
        11 个 NACA 四位翼型截面沿环形脊线放样）。内核 API 建不出自定义几何
        （`AddGeom("CUSTOM")` → Can't Find Type Name），所以只能按外形近似。

    参数口径（米）：
        length        唇口前缘 → 尾喷后缘的总长
        max_diameter  中段最大直径
        lip_diameter  唇口直径（默认 0.75×最大直径）
        exit_diameter 尾喷直径（默认 0.55×最大直径）
        sym           单侧 / 左右对称（镜像平面 Y=0，与机翼同一套口径）
    """
    length = float(p.get("length", 3.8) or 3.8)
    dmax = float(p.get("max_diameter", 2.2) or 2.2)
    # 唇口/尾喷不得大于最大直径：大于了放样会先鼓再收，出来的不是短舱
    dlip = min(float(p.get("lip_diameter", dmax * 0.75) or dmax * 0.75), dmax)
    dexit = min(float(p.get("exit_diameter", dmax * 0.55) or dmax * 0.55), dmax)
    # 截面一律用「椭圆 + 宽=高」而不是「圆」：椭圆是 OpenVSP 的默认截面形状，
    # 宽高相等时几何就是一个正圆，但**不必调 ChangeXSecShape**（每次约 175 ms）。
    # 实测：圆截面 5 次切换 → 0.71 s；椭圆 2 次（只有首尾端盖要切）→ 0.4 s。
    def _sec(i, dia, xloc=None):
        d = {"sec%d_shape" % i: "椭圆",
             "sec%d_width" % i: dia, "sec%d_height" % i: dia}
        if xloc is not None:
            d["sec%d_xloc" % i] = xloc
        return d

    synth = {"length": length, "max_width": dmax, "max_height": dmax,
             "sec_count": 3,
             "x_pos": p.get("x_pos", 3.6), "y_pos": p.get("y_pos", 3.2),
             "z_pos": p.get("z_pos", -0.15)}
    synth.update(_sec(0, dlip))
    synth.update(_sec(1, dmax, 0.30))
    synth.update(_sec(2, (dmax + dexit) / 2.0, 0.62))
    synth.update(_sec(3, dexit * 1.04, 0.88))
    synth.update(_sec(4, dexit))
    g = build_fuselage(vsp, synth, hits, ref, quality=quality, sect=12)
    vsp.SetGeomName(g, "nacelle")
    # 布局：源文件的 Duct 就是镜像件（Sym_Planar_Flag=2），一对短舱只存一件
    sym_on = str(p.get("sym") or "单侧") in ("左右对称", "对称", "双侧", "1", "sym")
    hits["sym"] = setp(vsp, g, "Sym", "Sym_Planar_Flag", 2.0 if sym_on else 0.0)
    vsp.Update()
    return g


BUILDERS = {
    "fuselage": build_fuselage,
    "main_wing": build_wing,
    "htail": build_htail,
    "vtail": build_vtail,
    "pod": build_pod,
    "propeller": build_prop,
    "nacelle": build_nacelle,
}


# ---------------------------------------------------------------- 清场与分析

# 网格密度档位（2026-11-08 用户定：**只影响预览**）。
# Tess_U/Tess_W 一旦写进整机模型，CompGeom 的湿面积/体积与 MassProp 的精度
# 也会跟着漂（实测精细档机身质量 +4.3%），而 VSPAERO 用的也是同一份面网格。
# 所以档位只在"逐件导出预览网格"那一步生效，整机分析模型一律用 OpenVSP 原生密度。
#
# **2026-11-16 用户定：取消三档，预览统一按高密度来。** 道理是"标准"太糊：
# 它等于 OpenVSP 新建几何的原生密度（机身 U16/W17），而源 b737 文件自己用的是
# 16/25 —— 用户一眼就看出来"没 OpenVSP 细"，尤其机头那几个大折面。
# 所以"standard"现在就等于高密度（机身/翼面 U24×W48），draft/fine 留作
# 验收与排障用的对照档，界面不再暴露。
# 第三个数 sect = 机身**逐截面的纵向细分**（OpenVSP 的 SectTess_U）。
# 这是 2026-11-17 才查出来的关键量：机身沿长度方向的分段**不受 Tess_U/Tess_W 控制**，
# 而是每个 XSec 各自的 SectTess_U（内核默认只有 6）。6 段意味着"机头那个拱形
# 被拉成 6 段折线"——看起来就是个尖锥，而源文件用的是 10~20 段，所以人家的机头
# 是圆钝的拱形。实测把机身 6 个截面都设成 20：机头半宽 0.204 → 0.385 m
# （源 0.423），折线感消失。
QUALITY_PRESETS = {
    "draft": {"body": (12, 24), "wing": (12, 24), "prop": (10, 14), "sect": 8},
    "standard": {"body": (24, 48), "wing": (24, 48), "prop": (12, 17), "sect": 20},
    "fine": {"body": (32, 64), "wing": (32, 64), "prop": (16, 24), "sect": 32},
}


def apply_quality(vsp, g, quality, kind="body"):
    """按档位给某个 geom 写 Tess_U/Tess_W（**只用于预览网格**）。

    ⚠ 必须在 **该 geom 的首次 Update 之前**调用。2026-11-16 实测：以前是在
    build_* 返回后、mesh_for 里补写，那时 build_fuselage 内部已经 Update 过
    好几次，Tess 参数被内核忽略了——机身在"标准/精细"两档下的截面环位置
    一毫米没变（都是 0/0.192/0.418/0.676/0.964/1.280…），只是周向面数变了。
    所以现在由各 build_* 在 AddGeom 之后立刻调用本函数。

    kind 分三族：机身/短舱(body)、翼面(wing)、螺旋桨(prop)。
    为什么要分开：螺旋桨是 12 片独立曲面，U 从 12 提到 24 会让面数翻四倍
    （单件 3 万面 × 2 台），重建直接多花 3 秒，而桨叶本来就看不出更细。
    所以螺旋桨固定用源文件的密度（12/17），把预算留给机身与翼面。
    """
    preset = QUALITY_PRESETS.get(quality)
    if not preset:
        # quality=None = 整机分析模型：**不碰 Tess**，保持 OpenVSP 原生密度。
        # 这条分支很关键：CompGeom 的湿面积/体积与 MassProp 的质量都吃这份面网格，
        # 加密会让机身质量漂 +4.3%（2026-11-08 实测），工程口径必须钉死。
        return False
    u, w = preset.get(kind) or preset["body"]
    ok = True
    for name, val in (("Tess_U", u), ("Tess_W", w)):
        ok = setp(vsp, g, "Shape", name, val) and ok
    return ok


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


# 哪些部件"理论上必须是闭合壳体"。只有它们才做开口补面：
# 螺旋桨是**开放曲面**（桨叶本来就是一层面），补上就成了帆板。
CLOSED_ROLES = ("fuselage", "pod", "nacelle")


def cap_open_loops(pts, tris):
    """给开放边界补三角面（扇形封口）。

    为什么需要兜底：端盖参数（CapUMinOption / CapUMaxOption）能解决多数情况，
    但如果内核哪一版又不给盖，预览里就是一个"空洞"。这一层是纯网格后处理，
    不依赖内核行为：找出只被一个三角面用到的有向边（边界），串成环，
    用环心做扇形即可（b737 机尾是一圈 16 条边的环 → 补 16 个三角面）。

    极性：边界边在壳体里是 a→b，补面必须反向，所以补出来的是 (b, a, 环心)，
    法线朝向与壳体一致——不然封口面会黑一块。
    """
    if not tris:
        return pts, tris
    seen = {}
    for i in range(0, len(tris), 3):
        a, b, c = tris[i], tris[i + 1], tris[i + 2]
        for u, v in ((a, b), (b, c), (c, a)):
            seen[(u, v)] = seen.get((u, v), 0) + 1
    boundary = [e for e in seen if seen.get((e[1], e[0]), 0) == 0]
    if not boundary:
        return pts, tris

    nxt = {}
    for a, b in boundary:
        # 一个顶点挂了多条出边 → 非流形（两片几何共用边），这种环不碰
        nxt[a] = b if a not in nxt else None
    used = set()
    added = 0
    for a0, b0 in boundary:
        if (a0, b0) in used or nxt.get(a0) != b0:
            continue
        loop, a = [], a0
        while True:
            loop.append(a)
            used.add((a, nxt.get(a)))
            a = nxt.get(a)
            if a is None or a == a0 or len(loop) > 4096:
                break
        if a != a0 or len(loop) < 3 or len(loop) != len({i for i in loop}):
            continue                      # 没闭合 / 有重复点：放弃这一环
        cx = sum(pts[i * 3] for i in loop) / len(loop)
        cy = sum(pts[i * 3 + 1] for i in loop) / len(loop)
        cz = sum(pts[i * 3 + 2] for i in loop) / len(loop)
        center = len(pts) // 3
        pts.extend((cx, cy, cz))
        for k, a in enumerate(loop):
            b = loop[(k + 1) % len(loop)]
            tris.extend((b, a, center))
            added += 1
    return pts, tris


# 逐件网格缓存（2026-11-15 提速）。
#
# 为什么：一次重建要跑两遍 —— 先整机建一遍算面积/体积，再**逐件重新建一遍**
# 导出网格给视图。改一个机翼参数时，机身/尾翼的参数一个字都没变，却要跟着
# 重新建模导出（F-16 机身单独建一次 0.9 s）。这里按"角色 + 参数 + 参照 + 质量"
# 做键缓存网格结果，没变的件直接复用。
#
# 只缓存网格数据（points/tris），不涉及任何工程量：面积/体积/质量仍然每次
# 在整机模型上由 OpenVSP 算，口径不变。
_MESH_CACHE = {}
_MESH_CACHE_MAX = 240


# 只影响"摆在哪"、不影响"长什么样"的参数。它们变了不必重新建模：
# 把上次的网格整体平移即可（改机长时全部件都靠这条提速）。
_POSITION_ONLY_KEYS = ("x_pos", "y_pos", "z_pos")


def _pos_of(params):
    p = params or {}
    return (float(p.get("x_pos") or 0.0), float(p.get("y_pos") or 0.0),
            float(p.get("z_pos") or 0.0))


_MIRROR_WORDS = ("左右对称", "对称", "双垂尾", "双桨", "1", "sym")


def _shape_params(params, drop=()):
    p = params or {}
    skip = set(_POSITION_ONLY_KEYS) | set(drop)
    # 镜像件（垂尾/螺旋桨的「左右对称」）的 y_pos 是**镜像基准**，不是整体平移：
    # 平移它会让"正片"和"镜像片"各走各的，与真实几何不符。所以 y_pos 留在键里，
    # 一变就重建（JOBY 尾桨曾经命中了翼尖桨的缓存，翼展被拉到 17.4 m）。
    if str(p.get("sym") or "") in _MIRROR_WORDS:
        skip.discard("y_pos")
    return {k: v for k, v in p.items() if k not in skip}


def _mesh_key(role, params, ref, quality):
    import json
    try:
        body = json.dumps(_shape_params(params), sort_keys=True, default=str)
    except (TypeError, ValueError):
        return None
    # ref（主翼气动中心）只有"没写绝对 x_pos 的尾翼"会用到——那是老算例的
    # 力臂口径。别的件把它带进键里会出大事：机长一变 wing_ac 就变，所有件的
    # 缓存同时失效（实测改机长仍是 2.7 s，等于没优化）。
    r = ""
    if role in ("htail", "vtail") and (params or {}).get("x_pos") is None:
        try:
            r = json.dumps(ref or {}, sort_keys=True, default=str)
        except (TypeError, ValueError):
            r = ""
    return (role, quality or "", body, r)


def _shift_mesh(m, d):
    """把网格整体平移 (dx,dy,dz)。返回新对象，不动缓存里的那份。"""
    dx, dy, dz = d
    pts = list(m["points"])
    for i in range(0, len(pts), 3):
        pts[i] += dx
        pts[i + 1] += dy
        pts[i + 2] += dz
    bb = list(m["bbox"])
    bb[0] += dx
    bb[1] += dy
    bb[2] += dz
    bb[3] += dx
    bb[4] += dy
    bb[5] += dz
    out = dict(m)
    out["points"] = pts
    out["bbox"] = bb
    return out


def _cache_get(key):
    if key is None:
        return None
    return _MESH_CACHE.get(key)


def _cache_put(key, value):
    if key is None or value is None:
        return
    if len(_MESH_CACHE) >= _MESH_CACHE_MAX:
        _MESH_CACHE.clear()          # 简单粗暴：满了直接清空（比 LRU 省事且够用）
    _MESH_CACHE[key] = value


def _can_log_scale(params):
    """机身能不能用"沿 X 缩放"代替重建。

    能。机长是机身的**唯一**纵向驱动：某个截面的位置用 XLocPercent（占长度
    百分比）、宽高是绝对值、垂向偏心 zoff 存的是米。所以 length 一变，几何
    正好是"X 方向按比例拉伸、Y/Z 不动"。

    唯一要小心的是 zoff：它按"占长度百分比"定义，但模型层改机长时不联动它
    （存的是米），所以长度变了 zoff 数值不变 → 缩放后 Z 位置也正确。
    zoff 本身在缓存键里，用户改它照样触发重建。
    """
    return True


def _scale_x_mesh(m, k):
    """沿 X 拉伸 k 倍（机头在 x=0，所以直接乘）。"""
    pts = list(m["points"])
    for i in range(0, len(pts), 3):
        pts[i] *= k
    bb = list(m["bbox"])
    bb[0] *= k
    bb[3] *= k
    out = dict(m)
    out["points"] = pts
    out["bbox"] = bb
    return out


def mesh_for_cached(vsp, role, params, tmpdir, hits, ref=None, quality=None):
    """mesh_for 的缓存版本：形状没变就直接复用上次的网格。

    两条"白建"的捷径（2026-11-15）：

    1. **只挪位置**：x/y/z_pos 变化时外形一模一样，把上次的顶点整体平移即可。
       改机长会联动主翼/尾翼/短舱的位置，走的是这条。
    2. **机长变化**：机身长度只做沿 X 拉伸（截面位置用百分比、宽高是绝对值），
       所以按比例缩放旧网格即可，不必重新放样（F-16 机身一次 0.7 s）。
       有截面向偏心（zoff）时不做——那种情况下垂向位置也随长度变。
    """
    if role == "fuselage" and _can_log_scale(params):
        key = _mesh_key(role, _shape_params(params, drop=("length",)), ref, quality)
        hit = _cache_get(key)
        cur_len = float((params or {}).get("length") or 0.0)
        if hit is not None and cur_len > 0:
            old_len = hit.get("len") or 0.0
            hits["_cached"] = True
            if old_len <= 0 or abs(cur_len - old_len) < 1e-9:
                return hit["mesh"]
            hits["_scaled"] = True
            return _scale_x_mesh(hit["mesh"], cur_len / old_len)
        m = mesh_for(vsp, role, params, tmpdir, hits, ref, quality)
        _cache_put(key, {"mesh": m, "pos": _pos_of(params), "len": cur_len})
        return m

    key = _mesh_key(role, params, ref, quality)
    hit = _cache_get(key)
    if hit is not None:
        pos = _pos_of(params)
        d = (pos[0] - hit["pos"][0], pos[1] - hit["pos"][1],
             pos[2] - hit["pos"][2])
        hits["_cached"] = True
        if abs(d[0]) + abs(d[1]) + abs(d[2]) < 1e-9:
            return hit["mesh"]
        hits["_shifted"] = True
        return _shift_mesh(hit["mesh"], d)
    m = mesh_for(vsp, role, params, tmpdir, hits, ref, quality)
    _cache_put(key, {"mesh": m, "pos": _pos_of(params)})
    return m


def mesh_for(vsp, role, params, tmpdir, hits, ref=None, quality=None):
    """单独建一个部件并导出网格。分开建是为了让每件的坐标自成体系，
    同时也强制了一次清场（陷阱 1）。"""
    vsp.ClearVSPModel()
    builder = BUILDERS.get(role)
    if builder is None:
        return None
    g = builder(vsp, params, hits, ref, quality=quality)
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
    if role in CLOSED_ROLES:
        pts, tris = cap_open_loops(pts, tris)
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


def _gp(vsp, g, group, name):
    """读一个内核参数值；参数不存在就返回 None（不当成 0）。"""
    try:
        return float(vsp.GetParmVal(g, name, group))
    except Exception:               # noqa: BLE001
        return None


def _wing_chords(p):
    """翼面的根弦/梢弦（界面口径）。多段时根弦取第 1 段、梢弦取最后一段的梢弦。"""
    root = p.get("root_chord")
    if root is None:
        root = p.get("sec1_root_chord")
    n = int(p.get("sec_count") or 1)
    tip = p.get("sec%d_tip_chord" % max(1, n))
    if tip is None:
        tip = p.get("tip_chord")
    return (float(root) if root is not None else None,
            float(tip) if tip is not None else None)


def readback_geom(vsp, g, role, p):
    """读回 OpenVSP 真正算出来的几何量，并给出"按界面参数应当是"的对照值。

    为什么必须在**整机模型**上读、而不是导出网格后量：
        WingGeom.TotalArea / MAC 是内核解析算出的量，和界面里的梯形公式
        不是同一套算法。只有并列摆出来，才能发现"参数改了、几何没跟上"。
    注意：水平翼的 TotalSpan 是**半展**（内核口径），垂尾关镜像后是整片高度。
    """
    items = []
    if role in ("main_wing", "htail", "vtail"):
        vertical = (role == "vtail")
        total_span = _gp(vsp, g, "WingGeom", "TotalSpan")
        area = _gp(vsp, g, "WingGeom", "TotalArea")
        mac = _gp(vsp, g, "WingGeom", "MAC")
        span_user = p.get("height" if vertical else "span")
        span_user = float(span_user) if span_user is not None else None
        # WingGeom.TotalSpan 是**全展**（水平翼实测 span 11 → TotalSpan 11，
        # 而 XSec_n.Span 才是半展 5.5）。这里不能乘 2，否则回读值直接翻倍。
        span_kernel = total_span
        root, tip = _wing_chords(p)
        area_user = mac_user = None
        if span_user and root and tip:
            area_user = span_user * (root + tip) / 2.0
            s = root + tip
            mac_user = (2.0 / 3.0) * (s - root * tip / s) if s > 0 else None
        items.append({"label": "高度" if vertical else "展长", "unit": "m",
                      "user": span_user, "kernel": span_kernel})
        items.append({"label": "投影面积", "unit": "m²",
                      "user": area_user, "kernel": area})
        items.append({"label": "平均气动弦长", "unit": "m",
                      "user": mac_user, "kernel": mac})
    elif role == "fuselage":
        items.append({"label": "机身长度", "unit": "m",
                      "user": _num(p.get("length")),
                      "kernel": _gp(vsp, g, "Design", "Length")})
    elif role == "pod":
        length = _gp(vsp, g, "Design", "Length")
        fr = _gp(vsp, g, "Design", "FineRatio")
        # 短舱直径在 OpenVSP 里是派生量（FineRatio = 2L/D），只能反算
        dia = (2.0 * length / fr) if (length and fr) else None
        items.append({"label": "短舱长度", "unit": "m",
                      "user": _num(p.get("length")), "kernel": length})
        items.append({"label": "最大直径", "unit": "m",
                      "user": _num(p.get("max_diameter")), "kernel": dia})
    elif role == "propeller":
        # 直径与叶片数是内核的 Design 输入，可直接回读对照（孪生量，实测一致）
        items.append({"label": "螺旋桨直径", "unit": "m",
                      "user": _num(p.get("max_diameter")),
                      "kernel": _gp(vsp, g, "Design", "Diameter")})
        items.append({"label": "叶片数", "unit": "片",
                      "user": _num(p.get("num_blade")),
                      "kernel": _gp(vsp, g, "Design", "NumBlade")})
    return items


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _case_components(case):
    """算例的落盘结构是 {model: {components: [...]}}，顶层也可能直接给，
    两种都收——协议不该逼上层改数据模型。"""
    return (case.get("components")
            or (case.get("model") or {}).get("components") or [])


def _build_all(vsp, comps, ref):
    """按算例顺序把整机建出来（**不清场**，调用方负责）。

    建模顺序、命名、Update 时机只有这一处，导出 .vsp3 与重建共用，
    避免"预览是这套几何、导出是另一套几何"。
    """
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
        # **不在这里设 Tess**：整机模型是 CompGeom/MassProp/VSPAERO 的输入，
        # 网格密度只允许影响预览（2026-11-08 用户定），分析一律用 OpenVSP 原生密度。
        _tag_geom(vsp, g, len(built), role)
        hits_all[c.get("id") or role] = hits
        built.append((c, g))
    vsp.Update()
    return built, hits_all


def do_build(vsp, req, tmpdir):
    # 分段计时（2026-11-15）：重建慢的时候要能一眼看出钱花在哪，
    # 不再靠猜。结果里带 `timing`，验收脚本与性能回归都读它。
    import time as _t
    _t0 = _t.perf_counter()
    timing = {}

    def _mark(name):
        nonlocal _t0
        now = _t.perf_counter()
        timing[name] = round((now - _t0) * 1000, 1)
        _t0 = now

    case = req.get("case") or {}
    quality = req.get("quality") or "standard"
    comps = _case_components(case)
    if not comps:
        raise RuntimeError("算例里没有任何部件")

    # 尾翼靠力臂定位，需要主翼的气动中心做基准；先扫一遍取出来。
    # **只认第一片主翼**：反解侧也是按第一片算力臂的（倾斜翼模型有前翼 + 后翼，
    # 取后翼会把垂尾顶到机身后面 5 m 处）。
    ref = {}
    for c in comps:
        if c.get("role") == "main_wing" and "wing_ac" not in ref:
            ref["wing_ac"] = _wing_ac(c.get("params") or {})

    # ---- 第一步：整机一次建完，跑分析拿权威面积/体积 ----
    built, hits_all = _build_all(vsp, comps, ref)
    _mark("build_all")
    stats = analyze(vsp)
    _mark("analyze")
    # 质量属性也一并在整机模型上取：MassProp 只要 50 ms 左右，
    # 而它比自研积分权威（以 OpenVSP 为准）。密度从 req 传，缺省就不跑。
    mass = _mass_for(vsp, built, req.get("densities"), stats.get("per_comp"))
    _mark("mass")
    # ---- 参数落地核对：整机模型还在，顺手把内核算出的几何量读回来 ----
    # 这一步只读不写，成本可忽略（几十个 GetParmVal）。
    readback = {}
    for c, g in built:
        rows = readback_geom(vsp, g, c.get("role"), c.get("params") or {})
        if rows:
            readback[c.get("id") or c.get("role")] = rows
    _mark("readback")
    vsp.ClearVSPModel()

    # ---- 第二步：逐件独立建模导出网格（视图用）----
    meshes = []
    for c, _g in built:
        role = c.get("role")
        hits = {}
        m = mesh_for_cached(vsp, role, c.get("params") or {}, tmpdir, hits, ref,
                            quality=quality)
        if m is None:
            continue
        m.update({"id": c.get("id"), "role": role, "name": c.get("name") or role,
                  "param_hits": hits})
        meshes.append(m)
    _mark("meshes")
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
        "readback": readback,
        "param_hits": hits_all,
        "param_missed": missed,
        "backend": "openvsp",
        "timing": timing,
    }


# ---------------------------------------------------------------- 文件（vsp3）

def _geom_parm_dump(vsp, g):
    """把一个 geom 的全部数值参数按「组 → 名 → 值」摊平。

    反解要靠它：OpenVSP 的参数几百个，硬写白名单等于把映射表钉死在
    内核里，改一次参数就要改两处。这里全量导出，映射规则留给上层
    （core/model/vsp3_map.py），内核只管"原样读出来"。
    同名参数（逐截面重复）取第一个，其余忽略——同组内同名本身就不可区分。
    """
    out = {}
    try:
        ids = vsp.GetGeomParmIDs(g)
    except Exception:                   # noqa: BLE001
        return out
    for pid in ids:
        try:
            grp = vsp.GetParmGroupName(pid)
            nm = vsp.GetParmName(pid)
            val = vsp.GetParmVal(pid)
        except Exception:               # noqa: BLE001
            continue
        if not grp or not nm:
            continue
        slot = out.setdefault(grp, {})
        if nm in slot:                  # 同组同名（多 PID）：保留首个
            continue
        try:
            slot[nm] = float(val)
        except (TypeError, ValueError):
            continue
    return out


def _geom_xsec_dump(vsp, g):
    """逐截面导出：形状码 + 宽高 + 截面曲线参数（翼型厚度/弯度就藏在这里）。"""
    rows = []
    try:
        nsurf = vsp.GetNumXSecSurfs(g)
    except Exception:                   # noqa: BLE001
        return rows
    for s in range(nsurf):
        try:
            surf = vsp.GetXSecSurf(g, s)
            n = vsp.GetNumXSec(surf)
        except Exception:               # noqa: BLE001
            continue
        for i in range(n):
            try:
                xid = vsp.GetXSec(surf, i)
                row = {"surf": s, "i": i,
                       "shape": int(vsp.GetXSecShape(xid)),
                       "width": round(float(vsp.GetXSecWidth(xid)), 6),
                       "height": round(float(vsp.GetXSecHeight(xid)), 6)}
            except Exception:           # noqa: BLE001
                continue
            parms = {}
            try:
                for pid in vsp.GetXSecParmIDs(xid):
                    nm = vsp.GetParmName(pid)
                    if nm in parms:
                        continue
                    parms[nm] = round(float(vsp.GetParmVal(pid)), 6)
            except Exception:           # noqa: BLE001
                pass
            row["parms"] = parms
            rows.append(row)
    return rows


def _show_all(vsp, gids):
    """把 geom 拨回 OpenVSP 的 "Shown" 集。

    为什么必须显式拨：跑一次 CompGeom（`analyze`）就会把**所有源 geom**
    从 Shown 挪进 Not_Shown——OpenVSP 内部把它当成"用 Mesh 代理显示"的副作用。
    于是导出文件在 OpenVSP 里打开时，部件树每行的显示列都是 "No Show"
    （2026-11-10 用户实测反馈）。导出前统一恢复，别指望调用顺序。

    SET_SHOWN=1 / SET_NOT_SHOWN=2（vsp 常量，别写死数字）。
    """
    shown = getattr(vsp, "SET_SHOWN", 1)
    not_shown = getattr(vsp, "SET_NOT_SHOWN", 2)
    for g in gids:
        try:
            vsp.SetSetFlag(g, shown, True)
            vsp.SetSetFlag(g, not_shown, False)
        except Exception:               # noqa: BLE001
            pass


WING_SECTION_PARM = ("Span", "Root_Chord", "Tip_Chord", "Sweep", "Dihedral", "Twist")


def _wing_sections(vsp, g, n_xsec):
    """翼面逐段参数（组名 XSec_1..XSec_n）。

    为什么不能靠 _geom_parm_dump：逐段参数挂在 XSecSurf 上，
    geom 容器的参数列表里同名键只保留第一个（永远只有第 1 段），
    多段机翼反解出来会变成"每段都和根段一样"。
    """
    out = []
    for s in range(1, max(0, n_xsec)):
        grp = "XSec_%d" % s
        row = {"index": s}
        got = False
        for nm in WING_SECTION_PARM:
            try:
                row[nm] = round(float(vsp.GetParmVal(g, nm, grp)), 6)
                got = True
            except Exception:           # noqa: BLE001
                continue
        if not got:
            break
        out.append(row)
    return out


def do_export(vsp, req):
    """整机建模 → 写 .vsp3（写临时文件 → 回读自检 → 原子替换）。

    为什么值得多绕这一圈（2026-11-10 用户报"导出的 vsp3 在 OpenVSP 里打不开"）：
      1. `WriteVSPFile` 是**直接往目标路径流式写**，250 KB 要几十毫秒。
         用户点完导出立刻双击文件，OpenVSP 读到的是半个 XML → 报错打不开。
         先写 `.tmp` 再 `os.replace`，目标路径上永远是**完整文件**（Windows 上
         replace 是原子的，读者要么看到旧文件、要么看到新文件）。
      2. 导出失败时旧文件不会被截断成 0 字节——替换前失败，目标原样保留。
      3. 写完全局自己再 `ReadVSPFile` 读一遍，确认 OpenVSP 真能加载、geom 数对得上。
         自检不过就报错并删掉临时文件，不把坏文件交给用户。

    `.vsp3` 是**算例核心文件**（v2.0 口径），所以"写得能被 OpenVSP 打开"是硬要求。
    """
    path = req.get("path")
    if not path:
        raise RuntimeError("未指定导出路径")
    target = os.path.abspath(path)
    comps = _case_components(req.get("case") or {})
    if not comps:
        raise RuntimeError("算例里没有任何部件")
    ref = {}
    for c in comps:
        if c.get("role") == "main_wing":
            ref["wing_ac"] = _wing_ac(c.get("params") or {})

    built, _hits = _build_all(vsp, comps, ref)
    # 密度也写进 vsp3：不写的话文件里 Density 全是 1.0，
    # 下游在 OpenVSP 里一跑 MassProp 就得到"每立方米一公斤"的假质量，
    # 而且 FlyUI 再导入回来时质量会凭空差 20%（实测 GA 模板 12.9 t → 15.5 t）。
    if req.get("densities"):
        stats = analyze(vsp)
        _mass_for(vsp, built, req.get("densities"), stats.get("per_comp"))
        purge(vsp)                  # 去掉 MassProp/CompGeom 挂上去的 MeshGeom
        vsp.Update()

    geoms = []
    for c, g in built:
        try:
            nm = vsp.GetGeomName(g)
        except Exception:               # noqa: BLE001
            nm = ""
        geoms.append({"name": nm, "role": c.get("role"),
                      "label": c.get("name") or c.get("role")})

    # CompGeom/MassProp 会把源 geom 挪进 Not_Shown，写文件前必须拨回 Shown
    _show_all(vsp, [g for _c, g in built])

    d = os.path.dirname(target)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    # 临时名必须能安全读回：下面要 WriteVSPFile 之后自己 ReadVSPFile 自检，
    # 而中文文件名会让 ReadVSPFile 崩（见 _ascii_staged 说明）。
    # 仍然写在同一目录，保证 os.replace 是同盘原子操作。
    if _is_ascii_name(target):
        tmp = target + ".tmp"
    else:
        tmp = os.path.join(d, ".flyui-%s.vsp3" % os.urandom(4).hex())
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
        vsp.WriteVSPFile(tmp, vsp.SET_ALL)
        size = os.path.getsize(tmp) if os.path.exists(tmp) else 0

        # ---- 自检：把刚写的文件用 OpenVSP 自己读一遍 ----
        verified, detail = False, ""
        if size > 0:
            try:
                vsp.ClearVSPModel()
                vsp.ReadVSPFile(tmp)
                vsp.Update()
                gs = vsp.FindGeoms()
                n_read = len(gs)
                shown = getattr(vsp, "SET_SHOWN", 1)
                hidden = [vsp.GetGeomName(g) for g in gs
                          if not vsp.GetSetFlag(g, shown)]
                verified = n_read == len(built) and not hidden
                detail = "%d/%d geom" % (n_read, len(built))
                if n_read != len(built):
                    detail += "（回读数量与建模不符）"
                if hidden:
                    detail += "（%d 个部件默认不显示：%s）" % (
                        len(hidden), "、".join(hidden[:3]))
            except Exception as e:      # noqa: BLE001
                detail = "回读异常：%s" % e
            finally:
                vsp.ClearVSPModel()
        if not verified:
            raise RuntimeError("vsp3 自检未通过（%s）：%s" % (detail or "文件为空", tmp))
        # 通过自检才替换，读者永远看不到半截文件
        if os.path.exists(target):
            try:
                shutil.copy2(target, target + ".bak")
            except OSError:
                pass
        os.replace(tmp, target)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise

    return {"path": target, "bytes": size, "geoms": geoms,
            "geom_count": len(geoms), "verified": True,
            "verify_detail": detail, "backend": "openvsp"}


def _is_ascii_name(path):
    try:
        os.path.basename(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _ascii_staged(path):
    """返回 (可读路径, 清理函数)。

    2026-11-11 实测：OpenVSP 的 `ReadVSPFile` 对**文件名里的中文**不稳定——
    同一份 250 KB 内容，叫 `旧算例.vsp3` 必崩内核，叫 `算例.vsp3` 正常；
    目录名含中文则完全没问题。看起来是 C 层把 UTF-8 文件名按 ANSI 转换时越界。

    算例名几乎都是中文，所以不能靠"用户别用中文名"绕过去。读之前先复制成
    ASCII 文件名：250 KB 的复制代价可以忽略，换来的是一条不会随字符变化的路径。
    """
    if _is_ascii_name(path):
        return path, None
    import tempfile
    import uuid
    d = tempfile.mkdtemp(prefix="flyui-vsp-")
    p = os.path.join(d, "model-%s%s" % (uuid.uuid4().hex[:8],
                                        os.path.splitext(path)[1] or ".vsp3"))
    shutil.copy2(path, p)
    return p, lambda: shutil.rmtree(d, ignore_errors=True)


def do_import(vsp, req):
    """读 .vsp3 → 中性描述（不含任何 FlyUI 参数语义）。

    反解放在上层做：内核只回答"文件里有什么几何、参数是多少"，
    避免把 FlyUI 的 role/参数命名规则拖进 C++ 进程的脚本里。
    """
    path = req.get("path")
    if not path or not os.path.isfile(path):
        raise RuntimeError("vsp3 文件不存在：%s" % path)
    read_path, cleanup = _ascii_staged(path)
    try:
        vsp.ClearVSPModel()
        # 返回值不要当真值判断：这一版 OpenVSP 的 ReadVSPFile 成功时返回 None，
        # `if not ret` 会把成功当失败。只有明确 False 才算读不回来。
        ret = vsp.ReadVSPFile(read_path)
        if ret is False:
            # 读不回来就到此为止：继续 Update 会在空模型上崩，
            # 报"内核意外退出"对用户毫无信息量
            raise RuntimeError("OpenVSP 无法读取该文件：%s" % os.path.basename(path))
        vsp.Update()
        geoms = []
        for i, g in enumerate(vsp.FindGeoms()):
            try:
                gtype = vsp.GetGeomTypeName(g)
            except Exception:               # noqa: BLE001
                gtype = "Unknown"
            try:
                gname = vsp.GetGeomName(g)
            except Exception:               # noqa: BLE001
                gname = ""
            xsecs = _geom_xsec_dump(vsp, g)
            try:
                shown = bool(vsp.GetSetFlag(g, getattr(vsp, "SET_SHOWN", 1)))
            except Exception:               # noqa: BLE001
                shown = True
            row = {
                "index": i,
                "name": gname,
                "type": gtype,
                "shown": shown,
                "params": _geom_parm_dump(vsp, g),
                "xsecs": xsecs,
            }
            if (gtype or "").lower() == "wing" and xsecs:
                row["sections"] = _wing_sections(vsp, g, len(xsecs))
            geoms.append(row)
        info = {"path": path, "version": vsp.GetVSPVersion(),
                "geoms": geoms, "count": len(geoms)}
    finally:
        vsp.ClearVSPModel()
        if cleanup:
            cleanup()
    return info


def do_measure(vsp, req):
    """读 .vsp3 → 逐件湿体积/湿面积（**CompGeom 口径**）。

    用途只有一个：**给反解定一个基准**。反解是"按参数模型再建一遍"，
    要回答"建得像不像"，必须拿原文件自己的几何量来比。

    为什么用 CompGeom 而不是 MassProp：重建侧的逐件面积/体积就是
    CompGeom 出的（见 analyze），两边同口径才谈得上比较；MassProp 会
    先给开口面补端盖，同一件能差出 10% 以上，那是口径差不是建模差。
    """
    path = req.get("path")
    if not path or not os.path.isfile(path):
        raise RuntimeError("vsp3 文件不存在：%s" % path)
    keep = set(req.get("keep") or [])
    read_path, cleanup = _ascii_staged(path)
    try:
        vsp.ClearVSPModel()
        if vsp.ReadVSPFile(read_path) is False:
            raise RuntimeError("OpenVSP 无法读取该文件：%s" % os.path.basename(path))
        # 这里**不删件、不改显示集**：实测 CompGeom 只按"整套模型"算，
        # 删件会让父子链失效（倾斜翼模型直接崩内核），改显示集又完全不起作用。
        # 所以量出来的是"整个原模型"的逐件几何量；模板只保留了其中一部分，
        # 比较时由上层按件名配对，未保留件造成的相交裁剪记进报告。
        vsp.Update()
        purge(vsp)
        vsp.Update()
        # 保留件的并集包围盒（2026-11-15）。模板只保留原模型的一部分：
        # 进气道/座舱盖/电机整流罩这些未开发类型被跳过，而它们往往正好是
        # 整机包络的极值（737 最低点是短舱、JOBY 最大翼展是翼尖电机舱）。
        # 拿整机 BBox 去比会永远差一截，这里按 geom 名过滤后求并集。
        # 只读 BBox、不动几何——删件会让父子链失效（倾斜翼模型直接崩内核）。
        lo = [1e9, 1e9, 1e9]
        hi = [-1e9, -1e9, -1e9]
        if keep:
            for g in vsp.FindGeoms():
                try:
                    if vsp.GetGeomName(g) not in keep:
                        continue
                    mn, mx = vsp.GetGeomBBoxMin(g), vsp.GetGeomBBoxMax(g)
                    for i, v in enumerate((mn.x(), mn.y(), mn.z())):
                        lo[i] = min(lo[i], v)
                    for i, v in enumerate((mx.x(), mx.y(), mx.z())):
                        hi[i] = max(hi[i], v)
                except Exception:           # noqa: BLE001
                    pass
        bbox = None
        if hi[0] > lo[0]:
            bbox = {"length": hi[0] - lo[0], "span": hi[1] - lo[1],
                    "height": hi[2] - lo[2]}
        rid = vsp.ExecAnalysis("CompGeom")
        names = _all_s(vsp, rid, "Comp_Name")
        vols = _all_d(vsp, rid, "Wet_Vol")
        areas = _all_d(vsp, rid, "Wet_Area")
        rows = []
        for i, nm in enumerate(names):
            rows.append({"name": str(nm).strip(),
                         "volume": vols[i] if i < len(vols) else None,
                         "area": areas[i] if i < len(areas) else None})
        return {"path": path, "components": rows, "envelope": bbox}
    finally:
        vsp.ClearVSPModel()
        if cleanup:
            cleanup()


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

    ⚠ by_name 的键必须是**部件 id**（2026-11-07 修）：
        原来这里写 by_name.get(role)，而 CompGeom 的逐件行是按
        _tag_geom 的唯一名给的（c6_propeller），两边永远对不上，
        于是 areal 模式一直静默失效——螺旋桨这种没有封闭体积的件
        质量算出来是 0。
    """
    out = {}
    for c in case_comps:
        cid = c.get("id")
        role = c.get("role")
        sp = spec.get(cid) or spec.get(role) or {}
        rho = float(sp.get("density") or 1600.0)
        areal = sp.get("areal")
        info = by_name.get(cid) or {}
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
        nm = str(row.get("name"))
        # 同名多 mesh（对称翼拆左右、螺旋桨一叶一行）必须**累加**，不能取第一行：
        # 原来用 setdefault，螺旋桨只能拿到 1 片桨叶的面积，质量少算 2/3。
        d = by_name.setdefault(nm, {"area": 0.0, "vol": 0.0})
        d["area"] += float(row.get("wet_area") or 0.0)
        d["vol"] += float(row.get("wet_vol") or 0.0)

    # CompGeom 的逐件行按 geom 名给（_tag_geom 生成的 c6_propeller），
    # 而 spec 按部件 id 给 —— 在这里按同一套命名规则对上，再交给 _geom_density。
    size_by_id = {}
    for i, (c, _g) in enumerate(built):
        nm = "c%d_%s" % (i, c.get("role"))
        size_by_id[c.get("id")] = (by_name.get(nm)
                                   or by_name.get(c.get("role")) or {})

    rho_by_id = _geom_density([c for c, _g in built], spec, size_by_id)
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

    # 薄壁件（areal 模式）的质量**一律按「单位面积质量 × CompGeom 湿面积」直接算**，
    # 不再靠 MassProp 的"体积 × 等效密度"绕一圈。原因（2026-11-07 实测）：
    #   · 螺旋桨桨叶是开放曲面，MassProp 只给它一行、体积只有单片桨叶的量，
    #     三片桨叶质量被少算 2/3（实测 1.28 kg vs 应有 3.9 kg）；
    #   · 而 CompGeom 的湿面积是逐 mesh 全给（c6_propeller 三行，合计 0.61 m²）。
    # areal 的定义本来就是"面积 × 面密度"，直接用面积算既准又不依赖内核的体网格。
    # 惯量仍然来自 MassProp（口径见 assumptions），只覆盖质量与总面积。
    area_by_id = {cid: float(info.get("area") or 0.0)
                  for cid, info in (size_by_id or {}).items()}
    patched = 0
    for row in per_comp_rows:
        cid = row.get("id")
        sp = (spec or {}).get(cid) or {}
        areal = sp.get("areal")
        if not areal:
            continue
        area = area_by_id.get(cid) or 0.0
        if area <= 1e-9:
            continue
        row["mass_kg"] = float(areal) * area
        row["area_m2"] = area
        row["mass_from"] = "area_x_areal"
        patched += 1
    total_mass = _first_d(vsp, rid, "Total_Mass")
    if patched:
        total_mass = sum(float(r.get("mass_kg") or 0.0) for r in per_comp_rows)

    total_cg = _all_d(vsp, rid, "Total_CG")
    result = {
        "total_mass_kg": total_mass,        "total_volume_m3": _first_d(vsp, rid, "Total_Volume"),
        "cg": ([total_cg[0], total_cg[1], total_cg[2]] if len(total_cg) >= 3 else None),
        "inertia": {k: _first_d(vsp, rid, "Total_" + k) for k in
                    ("Ixx", "Iyy", "Izz", "Ixy", "Ixz", "Iyz")},
        "per_comp": per_comp_rows,
        "densities": used,
        "method": "openvsp-massprop" + ("+area" if patched else ""),
        "patched_by_area": patched,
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
            elif cmd == "export":
                ch.send({"v": 1, "id": rid, "ok": True, "result": do_export(vsp, req)})
            elif cmd == "import":
                ch.send({"v": 1, "id": rid, "ok": True, "result": do_import(vsp, req)})
            elif cmd == "measure":
                ch.send({"v": 1, "id": rid, "ok": True, "result": do_measure(vsp, req)})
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
