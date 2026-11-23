"""浅色主题的「深色块」审计（开发/验收用）。

为什么需要它：项目里反复出现同一类缺陷——某块区域在深色主题下正常，
切到浅色主题后仍然是一块深色（原生 3D 子窗口的透明叠加、写死的底色、
没有 apply_theme 的内联样式…）。肉眼一次只能看一屏，靠人翻很容易漏。

做法：把窗口 grab 成图，按 16×16 分块算平均亮度，找出"整块都很暗"的区域，
再用 childAt 反查那个像素属于哪个控件，直接报出「控件类名 + objectName」。
VTK 视口在 grab 里本来就是黑的（抓不到 OpenGL 内容），按区域排除。

跑法：
    QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 \\
        D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_theme_audit.py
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

from PySide6.QtCore import QCoreApplication, QEvent, QRect   # noqa: E402

from app.engine import Engine                                 # noqa: E402
from host.main_window import MainWindow                       # noqa: E402
from host.theme import init_app                               # noqa: E402

BLOCK = 16
DARK = 60          # 平均亮度低于这个值算"深色块"（浅色主题下不该出现）


def pump(app, seconds=0.4):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.01)


def audit(win, label):
    img = win.grab().toImage()
    w, h = img.width(), img.height()
    vp = win.viewport.geometry()
    bad = {}
    for y in range(0, h - BLOCK, BLOCK):
        for x in range(0, w - BLOCK, BLOCK):
            # VTK 原生窗口抓不到内容，必然全黑，跳过
            if vp.contains(x + BLOCK // 2, y + BLOCK // 2):
                continue
            total = 0
            for dy in range(0, BLOCK, 4):
                for dx in range(0, BLOCK, 4):
                    c = img.pixelColor(x + dx, y + dy)
                    total += (c.red() * 299 + c.green() * 587
                              + c.blue() * 114) // 1000
            if total / 16.0 >= DARK:
                continue
            child = win.childAt(x + BLOCK // 2, y + BLOCK // 2)
            key = "-"
            if child is not None:
                key = "%s#%s" % (type(child).__name__,
                                 child.objectName() or "-")
            rect = bad.setdefault(key, QRect(x, y, 0, 0))
            bad[key] = rect.united(QRect(x, y, BLOCK, BLOCK))
    print("\n[%s] %d×%d，可疑深色块：" % (label, w, h))
    if not bad:
        print("  （无）")
    for key, rect in sorted(bad.items(), key=lambda kv: -kv[1].width()
                            * kv[1].height())[:12]:
        print("  %-42s %4d×%-4d @ (%d,%d)"
              % (key, rect.width(), rect.height(), rect.x(), rect.y()))
    return bad


def main():
    app = init_app([], "light")
    eng = Engine(workdir=os.path.join(ROOT, "tools", "_theme_audit"))
    win = MainWindow(eng, enable_3d=False)
    win.resize(1500, 950)
    win.move(10, 10)
    win.show()
    pump(app, 1.5)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)
    pump(app, 1.5)

    total = {}
    for key, _icon, label, _tip in (("library", "", "模型库", ""),
                                    ("params", "", "参数", ""),
                                    ("data", "", "数据", ""),
                                    ("check", "", "校验", ""),
                                    ("export", "", "导出", ""),
                                    ("report", "", "报告", "")):
        win._on_function(key)
        pump(app, 0.5)
        for k, r in audit(win, label).items():
            prev = total.get(k)
            total[k] = r if prev is None else prev.united(r)

    print("\n==== 汇总（浅色主题下仍为深色的区域）====")
    if not total:
        print("  全部干净：没有发现残留的深色块")
    else:
        for key, rect in sorted(total.items(),
                                key=lambda kv: -kv[1].width() * kv[1].height()):
            print("  %-42s 合计约 %d×%d" % (key, rect.width(), rect.height()))
    win.close()
    return 0 if not total else 1


if __name__ == "__main__":
    sys.exit(main())
