# -*- coding: utf-8 -*-
"""五模块演示样机 -> STEP/STL/vsp3（B4 验证用，几何演示，非气动校核模型）"""
import sys, os, time
base = r"D:/OpenVSP-3.42.3-win64/python"
sys.path.insert(0, base + r"\openvsp"); sys.path.insert(0, base + r"\openvsp_config")
import openvsp_config; openvsp_config._IGNORE_IMPORTS = True
import openvsp as vsp

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artifacts")
os.makedirs(OUT, exist_ok=True)
os.chdir(OUT)

def parm(gid, name, group=None):
    for p in vsp.GetGeomParmIDs(gid):
        if vsp.GetParmName(p) == name and (group is None or vsp.GetParmGroupName(p) == group):
            return p
    return ""

def S(gid, name, val, group=None, tag=""):
    p = parm(gid, name, group)
    if not p:
        print("  [MISS] %-8s %s/%s" % (tag, group or "-", name), flush=True); return False
    vsp.SetParmVal(p, val)
    got = vsp.GetParmVal(p)
    ok = abs(got - val) < 1e-6
    if not ok: print("  [DIFF] %-8s %s/%s set=%.4f got=%.4f" % (tag, group, name, val, got))
    return ok

def xform(gid, tag, x=0.0, y=0.0, z=0.0, xr=0.0):
    S(gid, "Abs_Or_Relitive_flag", 0.0, "XForm", tag)   # 0=绝对坐标
    S(gid, "X_Location", x, "XForm", tag)
    S(gid, "Y_Location", y, "XForm", tag)
    S(gid, "Z_Location", z, "XForm", tag)
    if xr: S(gid, "X_Rotation", xr, "XForm", tag)

t_all = time.perf_counter()
vsp.ClearVSPModel()

# --- 1 机身 ---
f = vsp.AddGeom("FUSELAGE", ""); vsp.SetGeomName(f, "fuselage")
S(f, "Length", 37.6, "Design", "fuselage")
xs = vsp.GetXSecSurf(f, 0)
n = vsp.GetNumXSec(xs)
print("[fuselage] xsec count = %d (直径由 Length 自动决定，不直接改截面宽高)" % n, flush=True)
xform(f, "fuselage", 0, 0, 0)

# --- 2 机翼 ---
w = vsp.AddGeom("WING", ""); vsp.SetGeomName(w, "wing")
S(w, "TotalSpan", 35.8, "WingGeom", "wing")
S(w, "TotalChord", 4.50, "WingGeom", "wing")
S(w, "InLESweep", 25.0, "XSec", "wing")
S(w, "InLEDihedral", 5.0, "XSec", "wing")
S(w, "SectTess_U", 12, "XSec", "wing")
xform(w, "wing", 15.0, 0.0, -1.85)

# --- 3 平尾 ---
h = vsp.AddGeom("WING", ""); vsp.SetGeomName(h, "htail")
S(h, "TotalSpan", 14.35, "WingGeom", "htail")
S(h, "TotalChord", 2.30, "WingGeom", "htail")
S(h, "InLESweep", 30.0, "XSec", "htail")
xform(h, "htail", 33.0, 0.0, 0.35)

# --- 4 垂尾（机翼绕 X 轴转 90°）---
v = vsp.AddGeom("WING", ""); vsp.SetGeomName(v, "vtail")
S(v, "TotalSpan", 7.20, "WingGeom", "vtail")
S(v, "TotalChord", 3.10, "WingGeom", "vtail")
S(v, "InLESweep", 35.0, "XSec", "vtail")
xform(v, "vtail", 31.0, 0.0, 1.20, xr=90.0)

# --- 5/6 发动机短舱 ---
for side, y in (("L", -5.60), ("R", 5.60)):
    p = vsp.AddGeom("POD", ""); vsp.SetGeomName(p, "nacelle_" + side)
    S(p, "Length", 4.50, "Design", "nacelle")
    S(p, "FineRatio", 4.50/1.10, "Design", "nacelle")
    xform(p, "nacelle", 12.0, y, -1.90)

t0 = time.perf_counter(); vsp.Update(); upd = time.perf_counter() - t0
print("[time] Update = %.3f s" % upd)

rid = vsp.ExecAnalysis("CompGeom")
area = vsp.GetDoubleResults(rid, "Total_Wet_Area")[0]
vol  = vsp.GetDoubleResults(rid, "Total_Wet_Vol")[0]
print("[CompGeom] Total_Wet_Area = %.3f m2   Total_Wet_Vol = %.3f m3" % (area, vol))

print("\n[bbox]", flush=True)
for gid in (vsp.FindGeoms() if os.environ.get("DO_BBOX") else []):
    try:
        a, b = vsp.GetGeomBBoxMin(gid), vsp.GetGeomBBoxMax(gid)
        print("  %-10s X[%7.2f %7.2f] Y[%7.2f %7.2f] Z[%7.2f %7.2f]" %
              (vsp.GetGeomName(gid), a.x(), b.x(), a.y(), b.y(), a.z(), b.z()))
    except Exception as e:
        print("  %-10s bbox n/a %s" % (vsp.GetGeomName(gid), type(e).__name__))

exports = [
    ("STL",  vsp.EXPORT_STL,  "demo_aircraft.stl"),
    ("STEP", vsp.EXPORT_STEP, "demo_aircraft.stp"),
    ("IGES", vsp.EXPORT_IGES, "demo_aircraft.igs"),
    ("OBJ",  vsp.EXPORT_OBJ,  "demo_aircraft.obj"),
]
print("\n[export]")
want = os.environ.get("FMT","STL,STEP,IGES,OBJ").split(",")
for name, code, fn in [e for e in exports if e[0] in want]:
    path = os.path.join(OUT, fn)
    print("  ... %s start" % name, flush=True)
    t0 = time.perf_counter()
    try:
        mid = vsp.ExportFile(path, vsp.SET_ALL, code)
        dt = time.perf_counter() - t0
        sz = os.path.getsize(path) if os.path.exists(path) else -1
        print("  %-5s %.3f s  %9d bytes  %s  meshid=%r" % (name, dt, sz, fn, mid), flush=True)
        if mid:
            vsp.DeleteGeom(mid)
            print("        mesh 已清理，剩余几何 = %d" % len(vsp.FindGeoms()), flush=True)
    except Exception as e:
        print("  %-5s FAIL %s: %s" % (name, type(e).__name__, e), flush=True)

v3 = os.path.join(OUT, "demo_aircraft.vsp3")
vsp.WriteVSPFile(v3, vsp.SET_ALL)
print("  VSP3  %d bytes  (geoms=%d)" % (os.path.getsize(v3), len(vsp.FindGeoms())))
print("\n[total] %.2f s" % (time.perf_counter() - t_all))
