"""面板级截图（开发用）。

比整屏截图好用：直接抓控件本身，尺寸紧凑、不会因为窗口跑到屏幕外
就拍到桌面壁纸。VTK 视口抓不到（OpenGL 原生子窗口），但参数面板、
左侧栏这些都是普通 Qt 控件，抓得清清楚楚。

用法：
    QT_QPA_PLATFORM=windows D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_panel_shots.py
"""

from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QCoreApplication, QEvent      # noqa: E402
from PySide6.QtWidgets import QApplication               # noqa: E402

from app.engine import Engine                            # noqa: E402
from host.main_window import MainWindow                  # noqa: E402
from host.theme import init_app                         # noqa: E402

SHOTS = os.path.join(ROOT, "shots")


def pump(app, seconds=0.4):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.01)


def grab(widget, name, app):
    """抓控件并落盘。"""
    pump(app, 0.2)
    pm = widget.grab()
    path = os.path.join(SHOTS, name)
    pm.save(path)
    print("saved %s  %dx%d" % (name, pm.width(), pm.height()))
    return path


def main():
    os.makedirs(SHOTS, exist_ok=True)
    app = init_app([])
    eng = Engine(workdir=os.path.join(SHOTS, "work"))
    win = MainWindow(eng, enable_3d=False)
    win.resize(1600, 980)
    win.show()
    pump(app, 1.2)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    pump(app, 1.6)

    state = win.call_state() or {"components": []}
    fus = next((c["id"] for c in state["components"] if c["role"] == "fuselage"), None)
    if fus:
        win._select_id(fus)
        pump(app, 0.8)
    grab(win.params, "panel_01_参数面板_机身.png", app)

    # 截面编辑区单独抓一张（看清 #0/#1/#2 与滑块）
    sec = getattr(win.params, "_sec_editor", None)
    if sec is not None:
        grab(sec, "panel_02_截面编辑.png", app)

    wing = next((c["id"] for c in state["components"] if c["role"] == "main_wing"), None)
    if wing:
        win._select_id(wing)
        pump(app, 0.8)
        grab(win.params, "panel_03_参数面板_机翼.png", app)
        sec = getattr(win.params, "_sec_editor", None)
        if sec is not None:
            grab(sec, "panel_04_翼段编辑.png", app)

    # 左侧栏（含图标轨）
    grab(win.rail, "panel_05_图标轨.png", app)

    # 浅色主题
    win._switch_theme("light")
    pump(app, 0.8)
    grab(win.params, "panel_06_参数面板_浅色.png", app)
    win._switch_theme("dark")
    pump(app, 0.6)

    print("done")


if __name__ == "__main__":
    main()
