"""3D 交互测试：旋转 / 缩放 / 平移是否真的按预期工作。

为什么需要这个脚本：这些东西"看着能动"不等于"动得对"。常见毛病有
——转着转着模型翻了、缩放后模型跑偏、平移把模型推出画面、
剖切之后旋转错乱。这些必须用相机数值来验证，肉眼看不出来。

用法：
    xvfb-run -a -s "-screen 0 1600x1000x24" python tools/interact_test.py
"""
import math
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("FLYUI_NO_MODAL", "1")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from host.theme import init_app
from app.engine import Engine
from host.main_window import MainWindow

RESULT = []


def check(name, ok, info=""):
    RESULT.append((name, ok, info))
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  {info}" if info else ""), flush=True)
    return ok


def pump(app, sec=0.06):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.005)


def drag(app, widget, x0, y0, x1, y1, steps=24, button=Qt.LeftButton,
         modifier=Qt.NoModifier):
    """模拟一次拖拽。分步移动，否则 VTK 只看到一次跳变。"""
    QTest.mousePress(widget, button, modifier, QPoint(x0, y0))
    pump(app, 0.02)
    for i in range(1, steps + 1):
        x = int(x0 + (x1 - x0) * i / steps)
        y = int(y0 + (y1 - y0) * i / steps)
        QTest.mouseMove(widget, QPoint(x, y))
        pump(app, 0.008)
    QTest.mouseRelease(widget, button, modifier, QPoint(x1, y1))
    pump(app, 0.06)


def angles(st):
    """由相机状态算 (方位角°, 俯仰角°, 距离, up 与视线夹角°)。"""
    p, f, u = st["position"], st["focal"], st["up"]
    d = [p[i] - f[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in d)) or 1.0
    d = [c / n for c in d]
    az = math.degrees(math.atan2(d[1], d[0]))
    el = math.degrees(math.asin(max(-1.0, min(1.0, d[2]))))
    un = math.sqrt(sum(c * c for c in u)) or 1.0
    dot = sum(d[i] * u[i] / un for i in range(3))
    tilt = math.degrees(math.acos(max(-1.0, min(1.0, abs(dot)))))
    return az, el, st["distance"], tilt


def dist3(a, b):
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def test_viewport(app, vp, label, cx, cy):
    """对一个视口跑完整的交互检查。cx,cy 为控件中心坐标。"""
    print(f"\n[{label}]", flush=True)
    vp.set_view("iso")          # 归位：从极点（正上方/正下方）起测方位角是无意义的
    pump(app, 0.1)
    st0 = vp.camera_state()
    if not st0:
        check(f"{label} 视口可用", False, "相机状态为空（可能未启用 3D）")
        return
    az0, el0, d0, tilt0 = angles(st0)
    check(f"{label} 初始相机有效", d0 > 0 and tilt0 > 10,
          f"距离 {d0:.2f} 俯仰 {el0:.1f}° up⊥视线偏差 {90 - tilt0:.1f}°")

    # --- 1. 水平拖拽 = 绕竖直轴旋转
    drag(app, vp._interactor, cx, cy, cx + 220, cy)
    st1 = vp.camera_state()
    az1, el1, d1, tilt1 = angles(st1)
    daz = abs((az1 - az0 + 180) % 360 - 180)
    check(f"{label} 水平拖拽→绕竖轴转", daz > 5 and abs(el1 - el0) < 12 and abs(d1 - d0) / d0 < 0.02,
          f"方位角变 {daz:.1f}°，俯仰变 {abs(el1 - el0):.1f}°，距离变 {abs(d1 - d0) / d0 * 100:.1f}%")

    # --- 2. 垂直拖拽 = 俯仰
    az2b, el2b = az1, el1
    drag(app, vp._interactor, cx, cy, cx, cy - 120)
    st2 = vp.camera_state()
    az2, el2, d2, tilt2 = angles(st2)
    check(f"{label} 垂直拖拽→俯仰变化", abs(el2 - el2b) > 4,
          f"俯仰 {el2b:.1f}° → {el2:.1f}°")

    # --- 3. 大幅上下拖拽不应翻面
    for _ in range(4):
        drag(app, vp._interactor, cx, cy, cx, cy - 300, steps=18)
    st3 = vp.camera_state()
    az3, el3, d3, tilt3 = angles(st3)
    check(f"{label} 连续上拖不翻面", tilt3 > 5 and abs(el3) <= 90.5,
          f"俯仰 {el3:.1f}° up⊥视线偏差 {90 - tilt3:.1f}°")

    # --- 4. 回正 + 转一整圈不应崩
    vp.set_view("iso")
    pump(app, 0.1)
    for _ in range(5):
        drag(app, vp._interactor, cx - 300, cy, cx + 300, cy, steps=14)
    st4 = vp.camera_state()
    az4, el4, d4, tilt4 = angles(st4)
    check(f"{label} 连续旋转一圈不散架", tilt4 > 10 and d4 > 0,
          f"距离 {d4:.2f} up⊥视线偏差 {90 - tilt4:.1f}°")

    # --- 5. 滚轮缩放
    vp.set_view("iso")
    pump(app, 0.1)
    s0 = vp.camera_state()["distance"]
    for _ in range(6):
        QTest.wheelEvent = None      # 防止误用
        vp._interactor.wheelEvent(_Wheel(120))
        pump(app, 0.02)
    s1 = vp.camera_state()["distance"]
    check(f"{label} 滚轮向前→拉近", s1 < s0 * 0.98, f"{s0:.2f} → {s1:.2f}")
    for _ in range(6):
        vp._interactor.wheelEvent(_Wheel(-120))
        pump(app, 0.02)
    s2 = vp.camera_state()["distance"]
    check(f"{label} 滚轮向后→推远", s2 > s1 * 1.01, f"{s1:.2f} → {s2:.2f}")

    # --- 6. 中键平移应移动观察中心
    vp.set_view("iso")
    pump(app, 0.1)
    f0 = vp.camera_state()["focal"]
    drag(app, vp._interactor, cx, cy, cx + 150, cy + 90,
         button=Qt.MiddleButton)
    f1 = vp.camera_state()["focal"]
    moved = dist3(f0, f1)
    check(f"{label} 中键拖拽→平移", moved > 1e-6, f"观察中心移动 {moved:.3f} m")

    # --- 7. 视图预设
    # 注意：dir 是"焦点→相机"的方向，所以俯视（相机在正上方）俯仰是 +90°
    vp.set_view("top")
    pump(app, 0.1)
    azt, elt, dt, tt = angles(vp.camera_state())
    check(f"{label} 俯视预设视线朝下", elt > 70, f"相机仰角 {elt:.1f}°（应接近 +90°）")
    vp.set_view("front")
    pump(app, 0.1)
    azf, elf, df, tf = angles(vp.camera_state())
    check(f"{label} 前视预设视线水平", abs(elf) < 20, f"俯仰 {elf:.1f}°")

    # --- 8. 剖切后仍可旋转
    vp.set_clip(0.5)
    pump(app, 0.15)
    a0 = angles(vp.camera_state())[0]
    drag(app, vp._interactor, cx, cy, cx + 160, cy)
    a1 = angles(vp.camera_state())[0]
    check(f"{label} 剖切状态下仍可旋转",
          abs((a1 - a0 + 180) % 360 - 180) > 3,
          f"方位角变 {abs((a1 - a0 + 180) % 360 - 180):.1f}°")
    vp.set_clip(None)
    pump(app, 0.15)

    vp.set_view("iso")
    pump(app, 0.1)


class _Wheel:
    """最小 QWheelEvent 替身，只喂 VTK 需要的接口。"""

    def __init__(self, delta):
        self._d = delta

    def delta(self):
        return self._d

    def angleDelta(self):
        from PySide6.QtCore import QPoint
        return QPoint(0, self._d)

    def pos(self):
        return QPoint(0, 0)


def main():
    app = init_app([])
    eng = Engine(workdir="/tmp/_flyui_interact")
    win = MainWindow(eng, enable_3d=True)
    win.resize(1600, 950)
    win.move(0, 0)
    win.show()
    win.viewport.start()

    t0 = time.time()
    while time.time() - t0 < 20 and win._last_result is None:
        app.processEvents()
        time.sleep(0.02)
    pump(app, 1.0)

    if win._last_result is None:
        print("几何未生成，测试中止")
        return 1

    vp = win.viewport
    cx, cy = vp._interactor.width() // 2, vp._interactor.height() // 2
    test_viewport(app, vp, "主视口", cx, cy)

    # ---------- 部件单独预览 ----------
    print("\n[部件单独预览]", flush=True)
    state = eng.call("model.state")["result"]["components"]
    wing = next((c for c in state if c["role"] == "main_wing"), None)
    if wing is None:
        check("找到主翼", False)
    else:
        pv = win._open_preview(wing["id"])
        pump(app, 0.8)
        check("预览窗口已打开", pv is not None and pv.isVisible())
        check("预览只加载 1 个部件", len(pv.viewport._actors) == 1,
              f"实际 {len(pv.viewport._actors)} 个")
        b = None
        for a in pv.viewport._actors.values():
            b = a.GetBounds()
        check("预览几何非空", b is not None and (b[1] - b[0]) > 0.1,
              f"X 跨度 {b[1] - b[0]:.2f} m" if b else "")
        pcx = pv.viewport._interactor.width() // 2
        pcy = pv.viewport._interactor.height() // 2
        test_viewport(app, pv.viewport, "预览窗口", pcx, pcy)

        # 预览窗口跟随主窗口重建
        res = eng.call("model.setParam", {"id": wing["id"], "key": "span", "value": 12.0})
        win._build()
        t1 = time.time()
        while time.time() - t1 < 10 and win._pending_task is not None:
            app.processEvents()
            time.sleep(0.02)
        pump(app, 0.5)
        b2 = None
        for a in pv.viewport._actors.values():
            b2 = a.GetBounds()
        check("改参数后预览跟着更新", b2 is not None and (b2[2 + 1] - b2[2]) > 11,
              f"Y 跨度 {b2[3] - b2[2]:.2f} m" if b2 else "")

        # 剖切开/合上必须完全自洽：合上后面数和包围盒要回到原值，
        # 否则用户会看到"剖一次缩一点"，越用越小。
        vp = pv.viewport
        before = {g: (a.GetMapper().GetInput().GetNumberOfPolys(),
                      tuple(round(x, 3) for x in a.GetBounds()))
                  for g, a in vp._actors.items()}
        pv.btn_clip.setChecked(True)
        pump(app, 0.3)
        clipped = {g: (a.GetMapper().GetInput().GetNumberOfPolys(),
                       tuple(round(x, 3) for x in a.GetBounds()))
                   for g, a in vp._actors.items()}
        pv.btn_clip.setChecked(False)
        pump(app, 0.3)
        after = {g: (a.GetMapper().GetInput().GetNumberOfPolys(),
                     tuple(round(x, 3) for x in a.GetBounds()))
                 for g, a in vp._actors.items()}
        check("剖切合上后几何完全复原", after == before,
              "面数与包围盒均一致" if after == before else "与剖切前不一致")
        shrunk = sum(1 for g in clipped if clipped[g][0] < before.get(g, (0,))[0])
        check("剖切确实切掉了实体", shrunk > 0,
              f"{shrunk}/{len(clipped)} 个部件面数减少")

    print("\n" + "=" * 56)
    bad = [r for r in RESULT if not r[1]]
    print(f"合计 {len(RESULT)} 项，通过 {len(RESULT) - len(bad)}，失败 {len(bad)}")
    if bad:
        for n, _, i in bad:
            print(f"  ✗ {n}  {i}")
    print("=" * 56)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
