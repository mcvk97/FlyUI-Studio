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

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt   # noqa: E402
from PySide6.QtGui import QColor, QFocusEvent, QWheelEvent                 # noqa: E402
from PySide6.QtWidgets import QToolBar                                     # noqa: E402

from core.model.case import is_section_group
from host.main_window import MainWindow             # noqa: E402
from host import theme                              # noqa: E402
from host.theme import init_app                     # noqa: E402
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
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    wait_build(app, win)
    check("窗口启动并完成首次重建", win._last_result is not None,
          f"面数 {win._last_result and win._last_result['stats']['triangles']}")
    shot(win, "m2_01_首屏.png")

    # ---------- 2 参数面板：分组与控件数量 ----------
    params = win.params
    groups = [g for g in params._groups.keys()]
    editors = len(params._editors)
    # 逐站位/逐段的参数搬到了「截面编辑」分区（一次只看一个截面），
    # 所以这里的控件数 = 整体参数数，不再包含逐段参数。
    expect = 0
    if params._comp:
        for spec in params._comp["params_cn"]:
            g = spec.get("group") or "基本"
            # 逐截面/逐段的行由「截面编辑」区呈现，不计入整体参数。
            # 判定必须与实现同一套（术语已从"第1站位"改为"第1截面"）。
            if is_section_group(g):
                continue
            # 截面数也画在「截面编辑」区标题行上，不是参数分组里的一行
            if spec.get("key") == "sec_count":
                continue
            expect += 1
    sec_editors = 0
    if getattr(params, "_sec_editor", None):
        sec_editors = len(params._sec_editor._editors)
    # 质量属性已搬到「报告」页（2026-11-07），参数面板里不该再出现这个分组；
    # 同时报告页必须有录入区，否则等于功能丢了。
    mass_in_report = hasattr(win.data, "mass_panel") and \
        bool(getattr(win.data.mass_panel, "_widgets", None))
    # 机身的分组从"总体/截面/质量属性"精简为"总体 + 截面编辑"两段
    # （截面数与形状都搬进截面编辑区，质量属性搬到报告页）
    check("参数面板按分组渲染且控件齐全",
          editors == expect and "质量属性" not in groups and len(groups) >= 2
          and mass_in_report,
          f"{len(groups)} 组 / {editors} 个控件（应 {expect}）+ 截面区 {sec_editors} 个"
          f"；质量属性在报告页={mass_in_report}")

    # ---------- 3 面板改数值 → 命令 → 重建闭环 ----------
    def cid_of_role(role):
        return next(c["id"] for c in win.call_state()["components"] if c["role"] == role)

    def select(cid):
        # 按 id 选取，不缓存 QTreeWidgetItem：每次重建树都会 clear()，
        # 旧 item 指向已删除的 C++ 对象，再用就 RuntimeError。
        win._select_id(cid)
        pump(app, 0.2)

    wing_cid = cid_of_role("main_wing")
    select(wing_cid)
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

    # ---------- 5 质量属性区（报告 → 质量属性） ----------
    mass_before = (win._last_result or {}).get("mass", {}).get("total_mass_kg", 0)
    mat = win.data.mass_panel._widgets.get("material")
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
    select(cid_of_role("pod"))
    y_before = next(c["params"]["y_pos"] for c in win.call_state()["components"]
                    if c["role"] == "pod")
    win.params._editors["y_pos"].setValue(8.0)
    pump(app, 0.2)
    wait_build(app, win)
    pod_cid = next(c["id"] for c in win.call_state()["components"] if c["role"] == "pod")
    tree_item = win._tree_items[pod_cid]
    # 越界（X_POD_OUTSIDE）是提示级：应当琥珀，不是红。只有错误级才用红。
    color = tree_item.foreground(0).color()
    marked = color in (QColor(theme.ERR), QColor(theme.WARN))
    amber = color == QColor(theme.WARN)
    issue_rows = win.data.tbl_issues.rowCount()
    vp_red = len(win.viewport._issue_names)
    check("越界后树标色（提示=琥珀）/ 提示列表有行"
          + ("/ 3D 标记集合非空" if REAL else ""),
          marked and amber and issue_rows > 0 and (vp_red > 0 if REAL else True),
          f"树色 {color.name()} amber={amber}，提示 {issue_rows} 行，3D 标记 {vp_red} 个")
    pump(app, 0.3)
    shot(win, "m2_03_越界标色.png")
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
    # 分组已统一为「位置 / 总体参数」两类（2026-11-08），取第一个存在的组
    grp = (win.params._groups.get("总体参数")
           or win.params._groups.get("位置"))
    grp.btn.click()
    pump(app, 0.1)
    collapsed = not grp.body.isVisible()
    grp.btn.click()
    pump(app, 0.1)
    check("参数分组可折叠/展开", collapsed, f"折叠后可见={not collapsed}")

    # ---------- 11 影响提示 ----------
    # 先选回主翼：此时若还停在尾翼上，底部那行显示的是尾翼的校验提示，
    # 断言"非空"会假通过。必须比对的是"被聚焦参数自己的说明"。
    select(wing_cid)
    ed = win.params._editors["span"]
    app.sendEvent(ed, QFocusEvent(QEvent.FocusIn))
    pump(app, 0.15)
    hint = win.params.impact.text()
    spec = next(s for s in win.params._comp["params_cn"] if s["key"] == "span")
    want = (spec.get("impact") or spec["desc"])[:8]
    check("聚焦参数显示该参数的影响提示", bool(want) and want in hint,
          f"期望含“{want}”，实际“{hint[:26]}”")

    # ---------- 12 树下方显示区（2026-11-08） ----------
    # 2026-11-18：显示模式从下拉菜单改成两个并排勾选按钮
    win.btn_wire.setChecked(True)
    pump(app, 0.25)
    wire = win.viewport.display_mode() == "wireframe"
    band_wire = getattr(win.preview_band, "_display_mode", None) == "wireframe"
    win.btn_surface.setChecked(True)
    pump(app, 0.2)
    back = win.viewport.display_mode() == "surface"
    # 2026-11-16 用户定：取消"草稿/标准/精细"三档，预览固定高精度。
    # 2026-11-22 用户又要求把左下角那行"网格密度 高精度"整个删掉——
    # 档位下拉与文案标签现在都应该不存在，这里验"都撤干净了"。
    quality_gone = not hasattr(win, "cmb_quality")
    quality_label = getattr(win, "lbl_quality", None)
    check("部件树下方显示区：实体/线框切换（含预览带），网格密度行已删除",
          wire and band_wire and back and quality_gone and quality_label is None,
          f"线框={wire} 预览带跟随={band_wire} 切回={back} "
          f"档位已撤={quality_gone} 密度行已删={quality_label is None}")

    shot(win, "m2_04_参数面板.png")

    # ---------- 12 滚轮不改值 ----------
    # 数值控件是「滑块 + 数字框」（SliderField）：**两半都必须不吃滚轮**。
    # 滑块这半原来会吃——滚页面时鼠标扫过就改值，改完直接触发重建。
    fld = win.params._editors["span"]
    num = getattr(fld, "field", fld)      # SliderField → 内部 NumericField
    sld = getattr(fld, "slider", None)
    v0 = num.value()
    pos0 = sld.value() if sld is not None else None
    wheel = QWheelEvent(QPointF(6, 6), QPointF(6, 6), QPoint(0, 0), QPoint(0, 120),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    app.sendEvent(fld, wheel)
    app.sendEvent(num, wheel)
    app.sendEvent(num.edit, wheel)
    if sld is not None:
        app.sendEvent(sld, wheel)
    pump(app, 0.1)
    check("滚轮不改参数（滑块与数字框都不动）",
          abs(num.value() - v0) < 1e-9 and not win._pending_task
          and (sld is None or sld.value() == pos0),
          f"值 {v0} → {num.value()}")

    # ---------- 13 ◀ ▶ 步进 ----------
    # 三次点击之间不 pump：点一次就会排一次重建，事件循环一转面板就重建了，
    # 手里的控件引用会变成已删除的 C++ 对象。读值本身是同步的，不需要 pump。
    fld = win.params._editors["span"]
    num = getattr(fld, "field", fld)
    step = num.singleStep()
    v0 = num.value()
    num.btn_next.click()
    up = num.value()
    num.btn_prev.click()
    num.btn_prev.click()
    down = num.value()
    check("◀ ▶ 单次步进等于步长",
          abs(up - (v0 + step)) < 1e-6 and abs(down - (v0 - step)) < 1e-6,
          f"步长 {step}：{v0} →+ {up} →- {down}")
    wait_build(app, win)

    # ---------- 14 部件预览带 ----------
    cid_now = win._current_cid()
    band_ok = win.preview_band.current_id() == cid_now
    win.preview_band.btn_pin.setChecked(True)
    other = next(c["id"] for c in win.call_state()["components"] if c["id"] != cid_now)
    select(other)
    pinned_ok = win.preview_band.current_id() == cid_now
    win.preview_band.btn_pin.setChecked(False)
    select(cid_now)
    check("部件预览带跟随选中，钉住后不跟随",
          band_ok and pinned_ok,
          f"跟随 {band_ok}，钉住后仍为原部件 {pinned_ok}")

    win.preview_band.set_collapsed(True)
    pump(app, 0.1)
    # 阈值跟着常量走：2026-11-20 字号上调后标题条从 30 抬到 34，
    # 写死 32 会变成"改字号就红"的假失败。这里只要求收成一条标题条。
    from host.part_preview_band import COLLAPSED_H
    collapsed_band = (win.preview_band.is_collapsed()
                      and win.preview_band.height() <= COLLAPSED_H + 4)
    win.preview_band.set_collapsed(False)
    pump(app, 0.1)
    check("预览带可最小化并还原",
          collapsed_band and not win.preview_band.is_collapsed(),
          f"最小化 {collapsed_band}")

    # ---------- 15 深浅主题即时切换 ----------
    win._switch_theme("light")
    pump(app, 0.3)
    light_ok = (not theme.is_dark()) and theme.BG0 == "#f4f6f9" \
        and "f4f6f9" in app.styleSheet()
    shot(win, "m2_06_浅色主题.png")
    win._switch_theme("dark")
    pump(app, 0.3)
    back_ok = theme.is_dark() and theme.BG0 == "#0e1218" and "0e1218" in app.styleSheet()
    check("深浅主题即时切换（QSS 与令牌同步）", light_ok and back_ok,
          f"切浅色 {light_ok}，切回深色 {back_ok}")
    # 3D 视口的空状态卡片**必须自带不透明底色**：它叠在 VTK 原生窗口上，
    # 原生窗口区域不参与 Qt 的透明合成，透明底会露出黑像素
    # （2026-11-23 用户截图里的"视口中间一条黑带"）。
    qss = app.styleSheet()
    busy = ""
    if "QFrame#ViewEmpty" in qss:
        busy = qss.split("QFrame#ViewEmpty", 1)[1][:160]
    check("视口空状态卡片有不透明底色（不叠黑块）",
          "background:" in busy, busy.replace("\n", " ")[:80])

    # ---------- 16 工具栏前半段 + 清空模型 ----------
    # 2026-11-22 用户定：新建算例 / 打开算例（不带省略号）、保存、另存为、
    # 导出、清空模型；之后才是重建、撤销重做、视图这些。
    tb = win.findChild(QToolBar)
    labels = []
    for a in (tb.actions() if tb is not None else []):
        w = tb.widgetForAction(a)
        if w is not None and hasattr(w, "text") and w.text():
            labels.append(w.text())
    head = labels[:6]
    check("工具栏前半段依次为 新建算例/打开算例/保存/另存为/导出/清空模型",
          head == ["新建算例", "打开算例", "保存", "另存为", "导出", "清空模型"],
          f"{labels}")
    check("工具栏文件类按钮不带省略号",
          all("…" not in x for x in head), f"{head}")

    n_before = len(win.call_state()["components"])
    win._clear_model(confirm=False)
    pump(app, 1.6)
    n_after = len(win.call_state()["components"])
    check("清空模型删掉全部部件（算例保留）", n_after == 0,
          f"{n_before} -> {n_after}，算例名仍为「{win.engine.case.name}」")
    # 2026-11-22 用户反馈"清空后预览还有残留"：空模型没有 mesh_path，
    # load_obj 那条路不走，视口与预览带必须显式清空。
    check("清空后部件预览回到空状态", win.preview_band.current_ctx() is None,
          f"ctx={win.preview_band.current_ctx()}")
    check("清空后视口准备重新适配视角", win._view_primed is False,
          f"_view_primed={win._view_primed}")
    if getattr(win.viewport, "_enabled", False):
        # 3D 关掉时 _actors 恒为空，这条会变成假绿，所以只在开 3D 时判
        check("清空后主视口没有残留几何",
              not (getattr(win.viewport, "_actors", None) or {}),
              f"actors={len(getattr(win.viewport, '_actors', {}) or {})}")
    win._undo()
    pump(app, 1.6)
    check("清空模型可撤销（Ctrl+Z 回得来）",
          len(win.call_state()["components"]) == n_before,
          f"撤销后 {len(win.call_state()['components'])} 个部件")

    ok = all(r[1] for r in results)
    print(f"\n结论：{sum(1 for r in results if r[1])}/{len(results)} 通过 → "
          f"{'通过' if ok else '存在失败项'}")
    print(f"截图：{SHOTS}")
    win.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
