import vtkmodules.all as vtk

def check(theta, phi, tag):
    src = vtk.vtkSphereSource(); src.SetThetaResolution(theta); src.SetPhiResolution(phi); src.Update()
    mp = vtk.vtkPolyDataMapper(); mp.SetInputData(src.GetOutput())
    ac = vtk.vtkActor(); ac.SetMapper(mp)
    ac.GetProperty().SetColor(0.2, 0.4, 0.9)
    ren = vtk.vtkRenderer(); ren.AddActor(ac); ren.SetBackground(1, 1, 1); ren.ResetCamera()
    rw = vtk.vtkRenderWindow(); rw.SetOffScreenRendering(1); rw.AddRenderer(ren); rw.SetSize(400, 300)
    rw.Render()
    w2i = vtk.vtkWindowToImageFilter(); w2i.SetInput(rw); w2i.Update()
    img = w2i.GetOutput()
    sc = img.GetPointData().GetScalars()
    n = sc.GetNumberOfTuples()
    comps = sc.GetNumberOfComponents()
    nonbg = 0
    step = max(1, n // 20000)
    cnt = 0
    for i in range(0, n, step):
        v = sc.GetTuple3(i) if comps >= 3 else (sc.GetTuple1(i),) * 3
        if not (v[0] == 255 and v[1] == 255 and v[2] == 255):
            nonbg += 1
        cnt += 1
    print("%-8s 面片 %6d  pixels %d  colors %d  非背景像素 %.1f%%  scalarRange %s"
          % (tag, src.GetOutput().GetNumberOfCells(), n, comps, 100.0 * nonbg / max(cnt, 1), sc.GetRange()))
    rw.Finalize()

check(10, 10, "低密度")
check(250, 500, "50万面")
