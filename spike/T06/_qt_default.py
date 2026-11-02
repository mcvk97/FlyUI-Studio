import sys
from PySide6 import QtWidgets
app = QtWidgets.QApplication(sys.argv)
print("platformName:", app.platformName())
w = QtWidgets.QWidget(); w.resize(600,400); w.show()
app.processEvents()
print("窗口可见:", w.isVisible(), "size:", w.size().width(), w.size().height())
from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
import vtkmodules.all as vtk
v = QtWidgets.QWidget(); v.resize(800,600)
iren = QVTKRenderWindowInteractor(v)
ren = vtk.vtkRenderer(); iren.GetRenderWindow().AddRenderer(ren)
src = vtk.vtkSphereSource(); src.SetThetaResolution(60); src.SetPhiResolution(60); src.Update()
mp = vtk.vtkPolyDataMapper(); mp.SetInputData(src.GetOutput())
ac = vtk.vtkActor(); ac.SetMapper(mp); ren.AddActor(ac); ren.ResetCamera()
iren.Initialize()
iren.GetRenderWindow().Render()
cap = iren.GetRenderWindow().ReportCapabilities()
print("=== OpenGL 能力 ===")
print("\n".join(cap.splitlines()[:8]))
w.close(); v.close()
