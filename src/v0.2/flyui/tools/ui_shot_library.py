"""模型库页面截图（开发/评审用）：内置机型 + 一份"我的模型"，抓整窗。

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
    # 用户模型目录指到临时目录：截图里那份"我的模型"不能留在真实模型库里
    os.environ["FLYUI_MODELS"] = os.path.join(tmp, "models")

    app = init_app([], "dark")
    eng = Engine(workdir=os.path.join(SHOTS, "work_pages"))

    # 造一份"用户自己上传"的模型：拿内置的 f16 复制成一个新名字
    src = os.path.join(ROOT, "assets", "templates", "f16.vsp3")
    if os.path.isfile(src):
        os.makedirs(os.environ["FLYUI_MODELS"], exist_ok=True)
        dst = os.path.join(os.environ["FLYUI_MODELS"], "我的验证机.vsp3")
        shutil.copy2(src, dst)
        with open(os.path.join(os.environ["FLYUI_MODELS"], "我的验证机.json"),
                  "w", encoding="utf-8") as f:
            json.dump({"id": "我的验证机", "name": "我的验证机", "unit": "ft",
                       "category": "我的模型",
                       "summary": "从 f16.vsp3 复制过来的一份，用来验证自定义模型入口。"},
                      f, ensure_ascii=False, indent=2)

    win = MainWindow(eng, enable_3d=False)
    win.resize(1500, 950)
    win.move(10, 10)
    win.show()
    pump(app, 2.0)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    pump(app, 1.6)

    win._on_function("model")
    win.library.show_models(win.library._models,
                            model_dir=os.environ["FLYUI_MODELS"])
    pump(app, 0.8)
    win.library.lst.setCurrentRow(0)
    pump(app, 0.8)
    win.grab().save(os.path.join(SHOTS, "layout_model.png"))
    print("saved layout_model.png")

    # 再来一张"选中自定义模型"的样子
    n = win.library.lst.count()
    if n:
        win.library.lst.setCurrentRow(n - 1)
        pump(app, 0.8)
        win.grab().save(os.path.join(SHOTS, "layout_model_custom.png"))
        print("saved layout_model_custom.png")
    print("done")


if __name__ == "__main__":
    main()
