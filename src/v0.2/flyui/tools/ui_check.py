"""界面层冒烟检查（M2-R1）：真窗口 + 真控件，不靠人眼点。

跑法（用 runtime 里的 PySide6/VTK，不用系统 Python）：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    QT_QPA_PLATFORM=offscreen D:\\FlyUI\\runtime\\python39\\python.exe tools/ui_check.py

检查的不是"能不能启动"，而是三件只有界面才有的行为：
1. 参数面板真的按分组渲染了全部参数（不是空壳）；
2. 面板改值 → 命令 → 重建 → 数据面板/树的闭环；
3. 越界与穿模命中后，树与 3D 的标红状态真的设上了；撤销后能回去。
每一步顺带截图，产物在 shots/ 下。
"""

from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 默认离屏跑（无 3D，VTK 在离屏平台拿不到像素格式）；
# FLYUI_UI_REAL=1 时开真窗口，连 3D 一起验。
REAL = os.environ.get("FLYUI_UI_REAL") == "1"
if not REAL:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtGui import QColor, QFocusEvent       # noqa: E402

from host.main_window import MainWindow             # noqa: E402
from host.theme import ERR, init_app                # noqa: E402
from app.engine import Engine                       # noqa: E402

SHOTS = os.path.join(ROOT, "shots")
results = []


def check(title, ok, detail=""):
    results.append((title, bool(ok), detail))
    print(f"  {'√' if ok else '×'} {title}  {detail}")


def pump(app, seconds=0.25):
    """processEvents 不处理 DeferredDelete：deleteLater 掉的旧控件会一直留在屏幕上，
    截图里就会出现"新旧两套面板叠在一起"的假象。这里显式清一次。"""
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.005)


def wait_build(app, win, timeout=25.0):
    """等重建完成。

    先等任务真的被提交，再等它结束：界面有防抖，改完参数不是立刻起任务，
    而内核后端一次重建 0.5–1 s（解析后端只要几毫秒）。少了前半段等待，
    会在"任务还没提交"的瞬间直接返回，读到上一次的结果——看起来像几何没跟随。
    """
    t0 = time.time()
    while time.time() - t0 < 3.0:
        app.processEvents()
        if win._pending_task is not None:
            break
        time.sleep(0.01)
    while time.time() - t0 < timeout:
        app.processEvents()
        if win._pending_task is None:
            pump(app, 0.2)
            return True
        time.sleep(0.01)
    return False


def shot(win, name):
    os.makedirs(SHOTS, exist_ok=True)
    path = os.path.join(SHOTS, name)
    win.grab().save(path)
    return path


def main():
    app = init_app([])
    eng = Engine(workdir=os.path.join(ROOT, "shots", "work"))
    win = MainWindow(eng, enable_3d=REAL)
    win.resize(1560, 960)
    win.show()
    pump(app, 0.6)

    # ---------- 1 启动与首屏 ----------
    wait_build(app, win)
    check("窗口启动并完成首次重建", win._last_result is not None,
          f"面数 {win._last_result and win._last_result['stats']['triangles']}")
    shot(win, "m2_01_首屏.png")

    # ---------- 2 参数面板：分组与控件数量 ----------
    params = win.params
    groups = [g for g in params._groups.keys()]
    editors = len(params._editors)
    expect = len(params._comp["params_cn"]) if params._comp else 0
    check("参数面板按分组渲染且控件齐全",
          editors == expect and "质量属性" in groups and len(groups) >= 3,
          f"{len(groups)} 组 / {editors} 个控件（应 {expect}）")

    # ---------- 3 面板改数值 → 命令 → 重建闭环 ----------
    wing_item = next(it for cid, it in win._tree_items.items()
                     if cid == next(c["id"] for c in win.call_state()["components"]
                                    if c["role"] == "main_wing"))
    win.tree.setCurrentItem(wing_item)
    pump(app, 0.2)
    rev0 = eng.case.revision
    span_ed = win.params._editors.get("span")
    span_ed.setValue(12.5)
    pump(app, 0.2)
    wait_build(app, win)
    rev1 = eng.case.revision
    state = win.call_state()
    span = next(c["params"]["span"] for c in state["components"] if c["role"] == "main_wing")
    env = (win._last_result or {}).get("stats", {}).get("envelope", {})
    check("面板改翼展 → 命令生效并重建",
          rev1 > rev0 and abs(span - 12.5) < 1e-6 and abs(env.get("span", 0) - 12.5) < 0.15,
          f"rev {rev0}→{rev1}，翼展 {span}，视图包围盒 {env.get('span')}")

    # ---------- 4 枚举参数（翼型下拉） ----------
    airfoil = win.params._editors.get("airfoil")
    has_combo = airfoil is not None and hasattr(airfoil, "currentText")
    if has_combo:
        airfoil.setCurrentText("NACA 4412")
        pump(app, 0.2)
        wait_build(app, win)
    val = next(c["params"]["airfoil"] for c in win.call_state()["components"]
               if c["role"] == "main_wing")
    check("翼型下拉可改并写回算例", has_combo and val == "NACA 4412", f"当前 {val}")

    # ---------- 5 质量属性区 ----------
    mass_before = (win._last_result or {}).get("mass", {}).get("total_mass_kg", 0)
    mat = win.params._mass_widgets.get("material")
    mat.setCurrentIndex(mat.findData("钢"))
    pump(app, 0.3)
    wait_build(app, win)
    mass_after = (win._last_result or {}).get("mass", {}).get("total_mass_kg", 0)
    rows = win.data.tbl_mass.rowCount()
    check("质量属性：换材料 → 质量变化 → 数据面板出表",
          mass_after > mass_before and rows >= 6,
          f"{mass_before:.0f} → {mass_after:.0f} kg，表格 {rows} 行")
    win.data.setCurrentIndex(2)          # 质量属性页
    pump(app, 0.2)
    shot(win, "m2_02_质量属性.png")

    # ---------- 6 越界 → 三处标红 ----------
    win.data.setCurrentIndex(3)          # 提示页
    pod_item = next(it for cid, it in win._tree_items.items()
                    if cid == next(c["id"] for c in win.call_state()["components"]
                                   if c["role"] == "pod"))
    win.tree.setCurrentItem(pod_item)
    pump(app, 0.2)
    y_before = next(c["params"]["y_pos"] for c in win.call_state()["components"]
                    if c["role"] == "pod")
    win.params._editors["y_pos"].setValue(8.0)
    pump(app, 0.2)
    wait_build(app, win)
    pod_cid = next(c["id"] for c in win.call_state()["components"] if c["role"] == "pod")
    tree_item = win._tree_items[pod_cid]
    red = tree_item.foreground(0).color() == QColor(ERR)
    issue_rows = win.data.tbl_issues.rowCount()
    vp_red = len(win.viewport._issue_names)
    check("越界后树标红 / 提示列表有行" + ("/ 3D 标红集合非空" if REAL else ""),
          red and issue_rows > 0 and (vp_red > 0 if REAL else True),
          f"树红 {red}，提示 {issue_rows} 行，3D 标红 {vp_red} 个部件")
    pump(app, 0.3)
    shot(win, "m2_03_越界标红.png")
    if REAL:
        vp_shot = os.path.join(SHOTS, "m2_05_三维标红.png")
        ok3d = win.viewport.screenshot(vp_shot)
        check("3D 渲染截图可导出（含标红）", ok3d and os.path.exists(vp_shot),
              "viewport.screenshot")

    # ---------- 7 提示行点击定位 ----------
    win.data.tbl_issues.cellClicked.emit(0, 1)
    pump(app, 0.2)
    check("点击提示行可定位到部件", win._current_cid() in
          [c["id"] for c in win.call_state()["components"]],
          f"当前选中 {win._current_cid()}")

    # ---------- 8 撤销回到越界前 ----------
    win._undo()
    pump(app, 0.3)
    wait_build(app, win)
    y = next(c["params"]["y_pos"] for c in win.call_state()["components"]
             if c["role"] == "pod")
    check("撤销后参数回退到改动前", abs(y - y_before) < 1e-6,
          f"y_pos {y_before} →(改 8.0)→ 撤销回 {y}")

    # ---------- 9 菜单启用态 ----------
    act_undo, act_redo = win.act_undo, win.act_redo
    rev_ok = act_undo.isEnabled()
    win._redo()
    pump(app, 0.3)
    wait_build(app, win)
    y2 = next(c["params"]["y_pos"] for c in win.call_state()["components"]
              if c["role"] == "pod")
    check("撤销/重做菜单可用且重做生效",
          rev_ok and abs(y2 - 8.0) < 1e-6, f"重做后 y_pos={y2}")

    # ---------- 10 分组折叠 ----------
    grp = win.params._groups.get("平面形状")
    grp.btn.click()
    pump(app, 0.1)
    collapsed = not grp.body.isVisible()
    grp.btn.click()
    pump(app, 0.1)
    check("参数分组可折叠/展开", collapsed, f"折叠后可见={not collapsed}")

    # ---------- 11 影响提示 ----------
    ed = win.params._editors["span"]
    app.sendEvent(ed, QFocusEvent(QEvent.FocusIn))
    pump(app, 0.15)
    hint = win.params.impact.text()
    check("聚焦参数显示影响提示", bool(hint.strip()), hint[:28])

    shot(win, "m2_04_参数面板.png")

    ok = all(r[1] for r in results)
    print(f"\n结论：{sum(1 for r in results if r[1])}/{len(results)} 通过 → "
          f"{'通过' if ok else '存在失败项'}")
    print(f"截图：{SHOTS}")
    win.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
