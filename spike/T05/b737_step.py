import sys, os, time
base = r"D:/OpenVSP-3.42.3-win64/python"
sys.path.insert(0, base + r"\openvsp"); sys.path.insert(0, base + r"\openvsp_config")
import openvsp_config; openvsp_config._IGNORE_IMPORTS = True
import openvsp as vsp
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artifacts"); os.chdir(OUT)
vsp.ClearVSPModel()
t0=time.perf_counter(); vsp.ReadVSPFile(r"D:/boeing737800withwinglets.vsp3"); t1=time.perf_counter()
print("load %.3fs geoms=%d" % (t1-t0, len(vsp.FindGeoms())), flush=True)
vsp.Update()
p = os.path.join(OUT,"b737_full.stp")
t0=time.perf_counter(); mid = vsp.ExportFile(p, vsp.SET_ALL, vsp.EXPORT_STEP); dt=time.perf_counter()-t0
print("STEP %.3fs size=%d mesh=%r" % (dt, os.path.getsize(p), mid), flush=True)
if mid: vsp.DeleteGeom(mid)
