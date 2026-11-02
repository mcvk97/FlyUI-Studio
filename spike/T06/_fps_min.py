import sys, time
from PySide6 import QtWidgets
import vtkmodules.all as vtk
from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor

app = QtWidgets.QApplication(sys.argv)
print("step1 app", app.platformName(), flush=True)
w = QtWidgets.QWidget(); w.resize(1280,720)
iren = QVTKRenderWindowInteractor(w)
ren = vtk.vtkRenderer(); rw = iren.GetRenderWindow(); rw.AddRenderer(ren)
ren.SetBackground(0.98,0.98,0.98)
src = vtk.vtkSphereSource(); src.SetThetaResolution(250); src.SetPhiResolution(500); src.Update()
print("step2 cells", src.GetOutput().GetNumberOfCells(), flush=True)
mp = vtk.vtkPolyDataMapper(); mp.SetInputData(src.GetOutput())
ac = vtk.vtkActor(); ac.SetMapper(mp); ren.AddActor(ac); ren.ResetCamera()
iren.Initialize()
print("step3 initialized", flush=True)
w.show(); app.processEvents()
rw.Render()
print("step4 first render", flush=True)
print("has WaitForCompletion:", hasattr(rw, "WaitForCompletion"), flush=True)
cam = ren.GetActiveCamera()
n=0; times=[]
t0=time.perf_counter()
while time.perf_counter()-t0 < 3.0:
    cam.Azimuth(1.0)
    ta=time.perf_counter(); rw.Render()
    try: rw.WaitForCompletion()
    except Exception as e: pass
    times.append(time.perf_counter()-ta); n+=1
    app.processEvents()
dt = time.perf_counter()-t0
import statistics
print("  同步后帧时间 P50 %.2f ms / P95 %.2f ms" % (statistics.median(times)*1000, sorted(times)[int(len(times)*0.95)]*1000), flush=True)
print("step5 %.1f fps (%d frames in %.2fs)" % (n/dt, n, dt), flush=True)
w.close()
