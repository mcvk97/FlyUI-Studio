"""模型库页面截图（开发/评审用）：造两份素材，选一行，抓整窗。

跑法：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 \\
        D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_shot_library.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("FLYUI_NO_MODAL", "1")

from PySide6.QtCore import QCoreApplication, QEvent   # noqa: E402

from app.engine import Engine                        # noqa: E402
from host.main_window import MainWindow              # noqa: E402
from host.theme import init_app                      # noqa: E402

SHOTS = os.path.join(ROOT, "shots")


def pump(app, seconds=0.5):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.01)


def main():
    os.makedirs(SHOTS, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="flyui-libshot-")
    lib_path = os.path.join(tmp, "library.json")
    os.environ["FLYUI_LIBRARY"] = lib_path          # 不碰用户真实模型库

    app = init_app([], "dark")
    eng = Engine(workdir=os.path.join(SHOTS, "work_pages"))

    # 造素材：一份真 vsp3，复制成两个机型名
    src = os.path.join(tmp, "源算例")
    eng.call("case.new", {"name": "源算例", "template": "ga", "path": src})
    mats = os.path.join(tmp, "素材库", "通用飞机")
    os.makedirs(mats, exist_ok=True)
    for name in ("单发上单翼 四座", "双发通用机 六座"):
        shutil.copy2(os.path.join(src, "源算例.vsp3"),
                     os.path.join(mats, name + ".vsp3"))
    with open(lib_path, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "dirs": [os.path.join(tmp, "素材库")], "index": {}},
                  f, ensure_ascii=False, indent=2)
    eng.library._data = None
    eng.ctx.config["library"] = eng.library

    win = MainWindow(eng, enable_3d=False)
    win.resize(1500, 950)
    win.move(10, 10)
    win.show()
    pump(app, 2.0)

    win._on_function("model")
    pump(app, 0.8)
    win.grab().save(os.path.join(SHOTS, "layout_model_empty.png"))

    win.library.table.selectRow(0)
    pump(app, 2.5)                       # 等反解 + 详情回填
    win.grab().save(os.path.join(SHOTS, "layout_model.png"))
    print("saved layout_model.png")
    print("done")


if __name__ == "__main__":
    main()
