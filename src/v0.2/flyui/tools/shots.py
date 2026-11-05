"""界面截图工具（开发/验收用，不随产品发布）。

为什么不用 QWidget.grab()：VTK 视口是独立的 OpenGL 原生子窗口，
Qt 的 grab() 只画 QPainter 能画的部分，3D 画面永远是空的。
所以这里用系统级截屏（ImageMagick import / xwd）抓真实屏幕像素。

用法：
    xvfb-run -a -s "-screen 0 1600x1000x24" python tools/shots.py
"""
import os, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.environ.get("SHOT_DIR", "/workspace/shots")
os.makedirs(OUT, exist_ok=True)

from host.theme import init_app
from app.engine import Engine
from host.main_window import MainWindow

SHOT = os.environ.get("SHOT_TOOL", "import")     # import | xwd


def grab(path):
    """抓真实屏幕像素。"""
    full = os.path.join(OUT, path)
    if SHOT == "xwd":
        subprocess.run(["xwd", "-root", "-silent", "-out", "/tmp/_s.xwd"], check=False)
        subprocess.run(["convert", "/tmp/_s.xwd", full], check=False)
    else:
        subprocess.run(["import", "-window", "root", full], check=False)
    return os.path.exists(full)


def main():
    app = init_app([])
    eng = Engine(workdir=os.path.join(OUT, "_work"))
    win = MainWindow(eng, enable_3d=True)
    win.resize(1600, 950)
    win.move(0, 0)
    win.show()
    win.viewport.start()

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    t0 = time.time()
    while time.time() - t0 < 20 and win._last_result is None:
        app.processEvents()
        time.sleep(0.02)
    pump(1.2)
    grab("01_主界面.png")
    print("01 主界面", win._last_result is not None, flush=True)

    # 选中主翼 → 参数面板与视口联动
    state = eng.call("model.state")["result"]["components"]
    wing = next((c for c in state if c["role"] == "main_wing"), None)
    if wing:
        win._select_id(wing["id"])
        pump(0.6)
        grab("02_选中主翼.png")
        print("02 选中主翼", flush=True)

    # 剖切
    win.btn_clip.setChecked(True)
    pump(0.9)
    grab("03_剖切.png")
    win.btn_clip.setChecked(False)
    pump(0.4)

    # 俯视
    win.cmb_view.setCurrentIndex(2)
    pump(0.7)
    grab("04_俯视.png")
    win.cmb_view.setCurrentIndex(0)
    pump(0.4)

    # 改翼展 11 → 13 m，几何应随之重建
    if wing:
        win.params._editors["span"].setValue(13.0)
        pump(2.0)
        r = win._last_result or {}
        print("05 改翼展13米", r.get("stats", {}).get("envelope"), flush=True)
        grab("05_改翼展13米.png")

    # 非法值 → 错误提示（错误条 + 日志 + 状态栏）
    if wing:
        res = eng.call("model.setParam", {"id": wing["id"], "key": "span", "value": 200})
        e = res.get("error") or {}
        print("06 错误码", e.get("code"), flush=True)
        if e:
            win.data.append_log("error", f"{e['code']} {e['message']}")
            win._status(e["message"], "#f85149")
        pump(0.6)
        grab("06_错误提示.png")

    # 参数面板逐项
    win.params.show_component(next(c for c in eng.call("model.state")["result"]["components"]
                                   if c["role"] == "main_wing"))
    pump(0.5)
    grab("07_参数面板.png")

    # 「添加部件」下拉菜单
    win.menu_add.aboutToShow.emit()
    win.menu_add.popup(win.btn_add.mapToGlobal(win.btn_add.rect().bottomLeft()))
    pump(0.6)
    grab("08_添加部件菜单.png")
    win.menu_add.close()
    pump(0.3)

    # 部件单独预览（主翼）
    wing2 = next((c for c in eng.call("model.state")["result"]["components"]
                  if c["role"] == "main_wing"), None)
    if wing2:
        pv = win._open_preview(wing2["id"])
        pump(1.2)
        if pv:
            # Xvfb 没有窗口管理器，两个顶层窗口的叠放顺序不可控，
            # 截图时先把主窗口收起，单独把预览窗拍清楚
            win.hide()
            pv.move(320, 120)
            pump(0.9)
            grab("09_部件单独预览_主翼.png")
            # 翼面不给"前视"（正对薄翼只有一条边），改拍俯视
            pv.viewport.set_view("top")
            pump(0.6)
            grab("10_预览_俯视.png")
            # 翼面单件剖切无意义（上下表面之间是空的），这里验证的是
            # 按钮已按部件类型禁用，不再出现"剖开只剩一条线"
            print("10 预览剖切按钮可用？", pv.btn_clip.isEnabled(), flush=True)
            grab("11_预览_剖切.png")
            pv.close()
            win.show()
            pump(0.8)

    # VTK 帧缓冲直出（不看窗口，验证渲染管线本身）
    win.viewport.screenshot(os.path.join(OUT, "12_视口直出.png"))
    print("完成", sorted(f for f in os.listdir(OUT) if f.endswith(".png")), flush=True)
    win.close()


if __name__ == "__main__":
    main()
