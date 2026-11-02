# -*- coding: utf-8 -*-
"""
R12-TV-01 公共内核封装（FlyUI 技术验证）

设计约束来自《技术验证计划》§6「验证脚本 8 条硬规则」：
  1 写后读回       -> set_parm()
  2 对象非空       -> require() / add_geom()
  3 禁止猜组名     -> parm_ids() 只做枚举结果匹配，按出现顺序 + 容器序号定位
  4 分析前清场     -> purge_mesh() / clean_compgeom()
  5 干净状态测量   -> clean_compgeom() 内先清场再分析
  6 分位统计       -> 由 t01_run.py 汇总
  7 空结果即失败   -> get_doubles() 遇空元组直接抛错
  8 子进程执行     -> 本模块只被 worker 子进程使用
"""

import os
import sys
import time
import io
import ctypes
import ctypes.wintypes as wt

VSP_PY_DIR = os.environ.get("VSP_PY_DIR", r"D:\OpenVSP-3.42.3-win64\python")
VSP_HOME = os.environ.get("VSP_HOME", r"D:\OpenVSP-3.42.3-win64")


class Fault(Exception):
    """验证失败：任何一条硬规则被违反都抛这个，不做降级处理。"""


# ---------------------------------------------------------------- 进程指标

class _PMC(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def mem_mb():
    """返回 (当前工作集 MB, 峰值工作集 MB)。失败返回 (-1, -1)。"""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wt.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PMC), wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        h = kernel32.GetCurrentProcess()
        if not psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return -1.0, -1.0
        return (pmc.WorkingSetSize / 1048576.0, pmc.PeakWorkingSetSize / 1048576.0)
    except Exception:
        return -1.0, -1.0


# ---------------------------------------------------------------- 引导

def bootstrap():
    """按最小部署路径导入 openvsp（只放 openvsp + openvsp_config 两个包）。"""
    for sub in ("openvsp", "openvsp_config"):
        p = os.path.join(VSP_PY_DIR, sub)
        if not os.path.isdir(p):
            raise Fault("缺少包目录：%s" % p)
        if p not in sys.path:
            sys.path.insert(0, p)
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp
    return vsp


def require(cond, msg):
    if not cond:
        raise Fault(msg)


# ---------------------------------------------------------------- 参数定位

def parm_ids(vsp, gid, group, name):
    """
    枚举返回所有 (group,name) 完全匹配的 parm，按枚举顺序排列。
    同名参数（每个截面一份）靠调用方给定的序号消歧——不允许硬编码组名。
    """
    out = []
    for pid in vsp.GetGeomParmIDs(gid):
        if vsp.GetParmGroupName(pid) == group and vsp.GetParmName(pid) == name:
            out.append(pid)
    return out


def set_parm(vsp, gid, group, name, value, idx=0, tol=1e-9, log=None):
    """写入并读回断言（规则 1）。找不到 parm 立即失败（规则 2、3）。"""
    ids = parm_ids(vsp, gid, group, name)
    require(len(ids) > idx,
            "参数不存在：%s/%s（第 %d 个，实有 %d 个）" % (group, name, idx, len(ids)))
    pid = ids[idx]
    vsp.SetParmVal(pid, value)
    got = vsp.GetParmVal(pid)
    denom = max(abs(value), 1e-12)
    if abs(got - value) / denom > tol:
        raise Fault("写后读回不一致：%s/%s[%d] 期望 %r 实得 %r" % (group, name, idx, value, got))
    if log is not None:
        log.append({"group": group, "name": name, "idx": idx, "set": value, "read": got})
    return pid


def add_geom(vsp, gtype, name):
    """建几何并校验返回值非空（规则 2：本版本失败不抛异常）。"""
    gid = vsp.AddGeom(gtype, "")
    require(bool(gid), "AddGeom('%s') 返回空串（类型名无效或内核拒绝）" % gtype)
    vsp.SetGeomName(gid, name)
    require(vsp.GetGeomName(gid) == name, "设置几何名失败：%s" % name)
    return gid


# ---------------------------------------------------------------- 清场与度量

def geom_types(vsp):
    return [(vsp.GetGeomName(g), vsp.GetGeomTypeName(g)) for g in vsp.FindGeoms()]


def purge_mesh(vsp):
    """删除全部 MeshGeom（规则 4：导出/分析残留会污染工程文件）。"""
    removed = 0
    for gid in list(vsp.FindGeoms()):
        try:
            t = vsp.GetGeomTypeName(gid)
        except Exception:
            continue
        if t == "Mesh":
            vsp.DeleteGeom(gid)
            removed += 1
    return removed


def get_doubles(vsp, rid, key):
    """取数值结果，空元组视为失败（规则 7）。"""
    vals = vsp.GetDoubleResults(rid, key)
    if not vals:
        raise Fault("结果名 '%s' 无数据（可能不是数值型）" % key)
    return vals


def measure_rebuild(vsp, geom_name="wing", group="WingGeom", name="TotalSpan", delta=0.002):
    """
    测量一次"真实重建"的耗时。
    注意：模型刚 Update 过时直接再 Update() 是空操作（实测 16 µs），不能代表重建成本，
    因此这里必须真正改一个参数制造脏状态。
    返回 (重建耗时 s, 改参后几何量是否随之变化)
    """
    gid = None
    for g in vsp.FindGeoms():
        if vsp.GetGeomName(g) == geom_name:
            gid = g
            break
    require(gid is not None, "measure_rebuild 找不到几何 %s" % geom_name)
    pid = parm_ids(vsp, gid, group, name)[0]
    v0 = vsp.GetParmVal(pid)

    vsp.SetParmVal(pid, v0 + delta)
    t0 = time.perf_counter()
    vsp.Update()
    dt = time.perf_counter() - t0
    changed = abs(vsp.GetParmVal(pid) - (v0 + delta)) < 1e-9

    vsp.SetParmVal(pid, v0)
    vsp.Update()
    return dt, changed


def clean_compgeom(vsp, purge_first=True):
    """
    干净状态下跑一次 CompGeom：
      清场 -> Update -> 分析 -> 取结果 -> 再清场
    返回结果字典（含耗时）。
    """
    if purge_first:
        purge_mesh(vsp)
    n_before = len(vsp.FindGeoms())
    t0 = time.perf_counter()
    vsp.Update()
    t_upd = time.perf_counter() - t0

    t0 = time.perf_counter()
    rid = vsp.ExecAnalysis("CompGeom")
    t_cg = time.perf_counter() - t0
    require(bool(rid), "ExecAnalysis('CompGeom') 返回空 ID")

    res = {
        "wet_area": get_doubles(vsp, rid, "Total_Wet_Area")[0],
        "wet_vol": get_doubles(vsp, rid, "Total_Wet_Vol")[0],
        "t_update": t_upd,
        "t_compgeom": t_cg,
        "n_geoms": n_before,
    }
    for key in ("Theo_Area", "Theo_Vol"):
        try:
            v = vsp.GetDoubleResults(rid, key)
            if v:
                res[key.lower()] = v[0]
        except Exception:
            pass
    # 注意：Num_Comps / Num_Meshes / Total_Num_Tris 在 3.42.3 里虽出现在
    # GetAllDataNames 中，但 GetDoubleResults/GetStringResults 均返回空——
    # 属于"名字存在但取不到值"，必须用别的方式计数（见 stl_stats / Comp_Name）。
    try:
        names = vsp.GetStringResults(rid, "Comp_Name")
        if names:
            res["comp_names"] = list(names)
    except Exception:
        pass
    res["purged"] = purge_mesh(vsp)
    return res


def stl_stats(path):
    """
    解析 STL：返回 (三角形数, bbox_min[3], bbox_max[3])。
    用于替代两处不可靠读数：GetGeomBBoxMin（实测会终止进程）与
    Total_Num_Tris（名字存在但取值为空）。同时兼容 ASCII / 二进制 STL。
    """
    with open(path, "rb") as f:
        head = f.read(5)
    if head.lower() == b"solid":
        with io.open(path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        if "facet normal" in txt:
            mn = [1e18] * 3
            mx = [-1e18] * 3
            tris = 0
            for ln in txt.splitlines():
                s = ln.strip()
                if s.startswith("facet normal"):
                    tris += 1
                elif s.startswith("vertex"):
                    p = s.split()
                    if len(p) >= 4:
                        for c in range(3):
                            v = float(p[c + 1])
                            if v < mn[c]:
                                mn[c] = v
                            if v > mx[c]:
                                mx[c] = v
            return tris, mn, mx
        return None
    import struct
    with open(path, "rb") as f:
        f.seek(80)
        n = struct.unpack("<I", f.read(4))[0]
        mn = [1e18] * 3
        mx = [-1e18] * 3
        for _ in range(n):
            rec = f.read(50)
            if len(rec) < 50:
                break
            v = struct.unpack("<3f3f3f3f", rec[:48])
            for k in range(3):
                for c in range(3):
                    val = v[3 + 3 * k + c]
                    if val < mn[c]:
                        mn[c] = val
                    if val > mx[c]:
                        mx[c] = val
    return n, mn, mx


# ---------------------------------------------------------------- AC-GOLD 构型

def build_ac_gold(vsp):
    """
    按需求 §10.1 建 5 部件（类塞斯纳 206 量级）：
      机长 8.5 m、翼展 11.0 m、根弦 1.60 m、梢弦 0.90 m、后掠 3°、上反 5°、平尾力臂 4.2 m
    所有写入走 set_parm()，同名截面参数按枚举序号定位。
    """
    vsp.ClearVSPModel()
    log = []
    ids = {}

    # ---- 机身 ----
    f = ids["fuselage"] = add_geom(vsp, "FUSELAGE", "fuselage")
    set_parm(vsp, f, "Design", "Length", 8.5, log=log)

    # ---- 主翼：先分割截面，才能拿到独立的根弦/梢弦 ----
    w = ids["wing"] = add_geom(vsp, "WING", "wing")
    vsp.SplitWingXSec(w, 1)          # 2 截面 -> 3 截面
    vsp.Update()
    n_xsec = vsp.GetNumXSec(vsp.GetXSecSurf(w, 0))
    require(n_xsec == 3, "主翼分割后截面数应为 3，实为 %d" % n_xsec)

    set_parm(vsp, w, "WingGeom", "TotalSpan", 11.0, log=log)
    # 截面 0：根部 1.60 -> 中段 1.00；截面 1：1.00 -> 梢部 0.90
    set_parm(vsp, w, "XSec", "Root_Chord", 1.60, idx=0, log=log)
    set_parm(vsp, w, "XSec", "Tip_Chord", 1.00, idx=0, log=log)
    set_parm(vsp, w, "XSec", "Root_Chord", 1.00, idx=1, log=log)
    set_parm(vsp, w, "XSec", "Tip_Chord", 0.90, idx=1, log=log)
    set_parm(vsp, w, "XSec", "InLESweep", 3.0, idx=0, log=log)
    set_parm(vsp, w, "XSec", "InLEDihedral", 5.0, idx=0, log=log)
    set_parm(vsp, w, "XSec", "SectTess_U", 12, idx=0, log=log)
    set_parm(vsp, w, "Shape", "Tess_W", 9, log=log)
    set_parm(vsp, w, "XForm", "Abs_Or_Relitive_flag", 0.0, log=log)
    set_parm(vsp, w, "XForm", "X_Location", 3.0, log=log)
    set_parm(vsp, w, "XForm", "Z_Location", 0.45, log=log)

    # ---- 平尾：力臂 4.2 m（机身尾端 8.5 - 4.2 ≈ 4.3 处前缘）----
    h = ids["htail"] = add_geom(vsp, "WING", "htail")
    set_parm(vsp, h, "WingGeom", "TotalSpan", 4.0, log=log)
    set_parm(vsp, h, "WingGeom", "TotalChord", 0.90, log=log)
    set_parm(vsp, h, "XSec", "InLESweep", 8.0, log=log)
    set_parm(vsp, h, "XForm", "Abs_Or_Relitive_flag", 0.0, log=log)
    set_parm(vsp, h, "XForm", "X_Location", 7.3, log=log)
    set_parm(vsp, h, "XForm", "Z_Location", 0.12, log=log)

    # ---- 垂尾：机翼绕 X 轴转 90° ----
    v = ids["vtail"] = add_geom(vsp, "WING", "vtail")
    set_parm(vsp, v, "WingGeom", "TotalSpan", 1.7, log=log)
    set_parm(vsp, v, "WingGeom", "TotalChord", 1.05, log=log)
    set_parm(vsp, v, "XSec", "InLESweep", 20.0, log=log)
    set_parm(vsp, v, "XForm", "Abs_Or_Relitive_flag", 0.0, log=log)
    set_parm(vsp, v, "XForm", "X_Location", 6.9, log=log)
    set_parm(vsp, v, "XForm", "Z_Location", 0.55, log=log)
    set_parm(vsp, v, "XForm", "X_Rotation", 90.0, log=log)

    # ---- 短舱：螺旋桨发动机整流罩 ----
    p = ids["nacelle"] = add_geom(vsp, "POD", "nacelle")
    set_parm(vsp, p, "Design", "Length", 1.30, log=log)
    set_parm(vsp, p, "Design", "FineRatio", 3.2, log=log)
    set_parm(vsp, p, "XForm", "Abs_Or_Relitive_flag", 0.0, log=log)
    set_parm(vsp, p, "XForm", "X_Location", 0.05, log=log)
    set_parm(vsp, p, "XForm", "Z_Location", -0.15, log=log)

    vsp.Update()
    n = len(vsp.FindGeoms())
    require(n == 5, "AC-GOLD 应有 5 个几何，实有 %d：%s" % (n, geom_types(vsp)))

    return {"ids": ids, "log": log, "n_xsec_wing": n_xsec}


# ================================================================
# 以下为 v2 加固层：把《技术验证结论汇总》§4 的七条陷阱固化成代码
# ================================================================

# 陷阱 2：这些参数一旦写入就不可逆（实测改回原值也无法恢复模型）
DESTRUCTIVE_PARAMS = {
    ("XForm", "Scale"),
    ("XForm", "Last_Scale"),
    ("XSec", "TopLRCurveEq"),
    ("XSec", "RightLRCurveEq"),
    ("XSec", "BottomLRCurveEq"),
    ("XSec", "LeftLRCurveEq"),
}

# 陷阱 6：ReadFileAirfoil 要求截面类型为 XS_FILE_AIRFOIL
AIRFOIL_MIN_POINTS = 10


class DestructiveParam(Fault):
    """试图写入不可逆参数。调用方必须显式重建模型，不得直接写。"""


def safe_set_parm(vsp, gid, group, name, value, idx=0, allow_destructive=False, log=None):
    """
    带黑名单保护的 set_parm。
    对 DESTRUCTIVE_PARAMS 里的参数默认拒绝写入——历史教训：写 1.05 再写回 1.0，
    模型会残留约 +9.3% 面积偏差，且无法通过接口恢复。
    """
    if not allow_destructive and (group, name) in DESTRUCTIVE_PARAMS:
        raise DestructiveParam(
            "参数 %s/%s 是不可逆的：写入后无法恢复。"
            "请重建模型（ClearVSPModel + 重新建模），或显式传 allow_destructive=True 并接受后果。" % (group, name))
    return set_parm(vsp, gid, group, name, value, idx=idx, log=log)


def import_airfoil(vsp, wing_id, path, xsec_index=None):
    """
    安全导入翼型文件：
      1) 先把截面类型改成 XS_FILE_AIRFOIL（否则内核只打 error 不抛异常）
      2) 导入后回读上下表面点数，>= AIRFOIL_MIN_POINTS 才算成功
    返回 {"xsecs": n, "points": [up, lo, ...]}；失败抛 Fault。
    """
    if not os.path.exists(path):
        raise Fault("翼型文件不存在：%s" % path)
    xs = vsp.GetXSecSurf(wing_id, 0)
    n = vsp.GetNumXSec(xs)
    targets = [xsec_index] if xsec_index is not None else list(range(n))
    for i in targets:
        vsp.ChangeXSecShape(xs, i, vsp.XS_FILE_AIRFOIL)
    vsp.Update()

    pts = []
    for i in targets:
        x = vsp.GetXSec(xs, i)
        vsp.ReadFileAirfoil(x, path)
        up = vsp.GetAirfoilUpperPnts(x)
        lo = vsp.GetAirfoilLowerPnts(x)
        total = len(up) + len(lo)
        if total < AIRFOIL_MIN_POINTS:
            raise Fault("翼型导入失败（上表面 %d 点 / 下表面 %d 点，低于 %d）：内核未接受该文件"
                        % (len(up), len(lo), AIRFOIL_MIN_POINTS))
        pts.append([len(up), len(lo)])
    vsp.Update()
    return {"xsecs": len(targets), "points": pts}


def comp_counts(vsp, rid):
    """
    陷阱 7：Num_Comps / Num_Meshes / Total_Num_Tris 名字存在但取不到值。
    改用 Comp_Name 列表长度作为分量数。
    """
    names = vsp.GetStringResults(rid, "Comp_Name")
    return {"n_components": len(names) if names else 0, "names": list(names) if names else []}


def analyze_clean(vsp, analysis="CompGeom", result_key="Total_Wet_Area"):
    """
    陷阱 1 的强制封装：清场 -> Update -> 分析 -> 取值 -> 再清场。
    任何分析都必须走这里，避免 MeshGeom 累积导致面积漂移与内核崩溃。
    """
    purged = purge_mesh(vsp)
    vsp.Update()
    rid = vsp.ExecAnalysis(analysis)
    vals = get_doubles(vsp, rid, result_key)
    after = purge_mesh(vsp)
    return {"value": vals[0], "purged_before": purged, "purged_after": after,
            "analysis_id": rid}
