import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "T01"))
import vspcore as core
vsp = core.bootstrap()
vsp.ClearVSPModel()
g = core.add_geom(vsp, "POD", "p"); vsp.Update()

def area(tag):
    core.purge_mesh(vsp)
    rid = vsp.ExecAnalysis("CompGeom")
    a = vsp.GetDoubleResults(rid, "Total_Wet_Area")[0]
    v = vsp.GetDoubleResults(rid, "Total_Wet_Vol")[0]
    core.purge_mesh(vsp)
    print("  %-22s A=%.9f V=%.9f" % (tag, a, v))
    return a, v

a0 = area("baseline")
# 找一个确定不影响几何的参数：Mass_Props.Density
pid = core.parm_ids(vsp, g, "Mass_Props", "Density")[0]
d0 = vsp.GetParmVal(pid)
print("Density 原值", d0)
vsp.SetParmVal(pid, d0*1.05); vsp.Update()
a1 = area("density x1.05")
vsp.SetParmVal(pid, d0); vsp.Update()
a2 = area("restored")
print("Δ1=%.3e  Δ2=%.3e" % (a1[0]-a0[0], a2[0]-a0[0]))

# 再测一个显示类：BBox.X_Len
try:
    pid2 = core.parm_ids(vsp, g, "BBox", "X_Len")[0]
    b0 = vsp.GetParmVal(pid2)
    vsp.SetParmVal(pid2, b0*1.05); vsp.Update()
    area("bbox X_Len x1.05")
    vsp.SetParmVal(pid2, b0); vsp.Update()
    area("restored2")
except Exception as e:
    print("BBox 测试失败", e)

# 连续两次 CompGeom 同一状态
area("same state #1")
area("same state #2")
