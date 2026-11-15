"""功能区整窗截图（开发/评审用，不依赖 GPU）。

与 ui_shots.py 的区别：那个走系统级截屏，能抓到 VTK 的原生 OpenGL 画面，
但在远程桌面 / 无 GPU 会话里会失败（wglMakeCurrent error 2004）。
这里用 QWidget.grab() 直接渲染控件树——抓不到 3D 画面，
但四栏结构、功能栏选中态、右侧每个功能页都是真实像素，够做版式评审。

跑法：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 \\
        D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_shot_pages.py
"""

from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("FLYUI_NO_MODAL", "1")

from PySide6.QtCore import QCoreApplication, QEvent   # noqa: E402

from app.engine import Engine                        # noqa: E402
from host.function_rail import FUNCTIONS             # noqa: E402
from host.main_window import MainWindow              # noqa: E402
from host.theme import init_app                      # noqa: E402

SHOTS = os.path.join(ROOT, "shots")


def pump(app, seconds=0.4):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.01)


def main():
    os.makedirs(SHOTS, exist_ok=True)
    app = init_app([], "dark")
    eng = Engine(workdir=os.path.join(SHOTS, "work_pages"))
    # 3D 关掉：这个脚本只评审版式，开着 VTK 反而会因无 GPU 报错刷屏
    win = MainWindow(eng, enable_3d=False)
    win.resize(1500, 950)
    win.move(10, 10)
    win.show()
    pump(app, 2.5)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    pump(app, 1.6)

    for key, _icon, label, _tip in FUNCTIONS:
        win._on_function(key)
        pump(app, 0.5)
        path = os.path.join(SHOTS, f"layout_{key}.png")
        win.grab().save(path)
        print("saved", os.path.basename(path), label)

    # 报告 → 质量属性：结论表在上、录入区在下（2026-11-07 从参数面板搬来）
    win._on_function("report")
    win.data.setCurrentIndex(2)
    pump(app, 0.6)
    win.grab().save(os.path.join(SHOTS, "layout_report_mass.png"))
    print("saved layout_report_mass.png")

    win._switch_theme("light")
    win._on_function("params")
    pump(app, 0.8)
    win.grab().save(os.path.join(SHOTS, "layout_params_light.png"))
    print("saved layout_params_light.png")
    print("done")


if __name__ == "__main__":
    main()
