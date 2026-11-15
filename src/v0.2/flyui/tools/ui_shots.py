"""界面截图（开发用）：抓当前界面的真实像素。

VTK 视口是独立的 OpenGL 原生子窗口，QWidget.grab() 抓不到它，
所以这里走系统级截屏（Windows 用 PowerShell 的 ScreenCapture）。

用法：
    QT_QPA_PLATFORM=windows D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_shots.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt    # noqa: E402
from PySide6.QtWidgets import QApplication                         # noqa: E402

from app.engine import Engine                                      # noqa: E402
from host.main_window import MainWindow                            # noqa: E402
from host.theme import init_app                                    # noqa: E402

SHOTS = os.path.join(ROOT, "shots")


def pump(app, seconds=0.4):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.01)


def screen_capture(path):
    """抓整屏（系统级，含 VTK 视口）。"""
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
        "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
        "$g=[System.Drawing.Graphics]::FromImage($bmp);"
        "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size);"
        "$bmp.Save('%s');" % path.replace("/", "\\")
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   check=False, capture_output=True)
    return os.path.exists(path)


def main():
    os.makedirs(SHOTS, exist_ok=True)
    app = init_app([])
    eng = Engine(workdir=os.path.join(SHOTS, "work"))
    win = MainWindow(eng, enable_3d=True)
    win.resize(1600, 980)
    win.move(20, 20)
    win.show()
    pump(app, 2.5)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    pump(app, 1.6)

    # 选中机身 → 截面编辑区显示站位
    state = win.call_state() or {"components": []}
    fus = next((c["id"] for c in state["components"] if c["role"] == "fuselage"), None)
    if fus:
        win._select_id(fus)
        pump(app, 1.2)
    screen_capture(os.path.join(SHOTS, "ui_01_机身截面编辑.png"))
    print("saved ui_01_机身截面编辑.png")

    # 选中主翼 → 截面编辑区显示翼段
    wing = next((c["id"] for c in state["components"] if c["role"] == "main_wing"), None)
    if wing:
        win._select_id(wing)
        pump(app, 1.2)
    screen_capture(os.path.join(SHOTS, "ui_02_机翼翼段编辑.png"))
    print("saved ui_02_机翼翼段编辑.png")

    # 浅色主题
    win._switch_theme("light")
    pump(app, 1.0)
    screen_capture(os.path.join(SHOTS, "ui_03_浅色主题.png"))
    print("saved ui_03_浅色主题.png")
    win._switch_theme("dark")
    pump(app, 0.8)

    print("done")


if __name__ == "__main__":
    main()
