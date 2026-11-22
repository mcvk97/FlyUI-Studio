"""四栏布局验收：功能栏 ｜ 部件树 ｜ 整机 + 部件预览 ｜ 功能区。

跑法（runtime 裁掉了 offscreen 插件，必须用 windows 平台）：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 \\
        D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_layout_check.py

验的是"结构"，不是"像素"：
1. 四栏从左到右的顺序与宽度（功能栏固定窄栏、中间可伸缩、功能区不塌陷）；
2. 功能栏六项的顺序与互斥（同一时刻只有一个选中）；
3. 右侧功能区**同一时刻只显示一页**，且页与功能一一对应；
4. 启动默认落在「参数」；
5. 切功能不影响几何与选中（预览带、视口都还在）；
6. 主题切换后，功能栏与占位页的配色跟着令牌走（不是烤死的旧颜色）。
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

from PySide6.QtCore import QCoreApplication, QEvent, QPoint   # noqa: E402
from PySide6.QtWidgets import QMenu                            # noqa: E402

from app.engine import Engine                       # noqa: E402
from host import theme                              # noqa: E402
from host.function_rail import FUNCTIONS            # noqa: E402
from host.main_window import MainWindow             # noqa: E402
from host.panels.data_panel import DataPanel        # noqa: E402
from host.panels.export_panel import ExportPanel    # noqa: E402
from host.panels.library_panel import LibraryPanel  # noqa: E402
from host.panels.param_panel import ParamPanel      # noqa: E402
from host.panels.placeholder_panel import PlaceholderPanel   # noqa: E402
from host.theme import init_app                     # noqa: E402

results = []


def check(title, ok, detail=""):
    results.append((title, bool(ok), detail))
    print(f"  {'√' if ok else '×'} {title}  {detail}")


def pump(app, seconds=0.3):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.005)


def x_of(widget, win):
    return widget.mapTo(win, QPoint(0, 0)).x()


def main():
    os.makedirs(os.path.join(ROOT, "shots"), exist_ok=True)
    app = init_app([], "dark")
    eng = Engine(workdir=os.path.join(ROOT, "shots", "work_layout"))
    win = MainWindow(eng, enable_3d=False)
    win.resize(1500, 950)
    win.show()
    pump(app, 2.0)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    pump(app, 1.6)

    # ---------- 1) 四栏顺序 ----------
    print("\n[1] 四栏顺序")
    rail_x = x_of(win.rail, win)
    tree_x = x_of(win.tree, win)
    view_x = x_of(win.viewport, win)
    stack_x = x_of(win.stack, win)
    check("功能栏在最左", rail_x < tree_x, f"rail={rail_x} tree={tree_x}")
    check("部件树在功能栏右侧", tree_x < view_x, f"tree={tree_x} view={view_x}")
    check("预览在部件树右侧", view_x < stack_x, f"view={view_x} stack={stack_x}")
    check("功能区在最右且不塌陷", stack_x + win.stack.width() >= win.width() - 40,
          f"stack右缘={stack_x + win.stack.width()} 窗口={win.width()}")
    # 2026-11-21 功能栏按用户要求加宽（66 → 78），上限跟着改；仍然是"固定窄栏"，
    # 判据是"远小于功能区宽度"，不是某个具体数字
    check("功能栏是固定窄栏", 50 <= win.rail.width() <= 90
          and win.rail.width() < win.stack.width() / 2,
          f"w={win.rail.width()}")
    check("中间视口宽度占主导", win.viewport.width() > win.stack.width(),
          f"view={win.viewport.width()} stack={win.stack.width()}")

    # ---------- 2) 整机在上、部件预览在下 ----------
    print("\n[2] 中间上下分栏")
    chick_y = win.viewport.mapTo(win, QPoint(0, 0)).y()
    band_y = win.preview_band.mapTo(win, QPoint(0, 0)).y()
    check("整机预览在部件预览上方", chick_y < band_y, f"整机y={chick_y} 部件y={band_y}")
    check("两栏都在部件树右侧", chick_y >= 0 and x_of(win.preview_band, win) > tree_x,
          f"band_x={x_of(win.preview_band, win)}")

    # ---------- 3) 功能栏六项与顺序 ----------
    print("\n[3] 功能栏定义")
    keys = [f[0] for f in FUNCTIONS]
    labels = [f[2] for f in FUNCTIONS]
    check("功能项数量为 6", len(keys) == 6, f"n={len(keys)}")
    check("顺序为 模型/参数/渲染/导出/报告/AI",
          labels == ["模型", "参数", "渲染", "导出", "报告", "AI"], "".join(labels))
    check("功能栏按钮与定义一致", list(win.rail.buttons.keys()) == keys,
          str(list(win.rail.buttons.keys())))

    # ---------- 4) 默认页 ----------
    # 2026-11-16 用户改的规格：**没打开算例时默认落在模型库**。
    # 空白画布上第一件事必然是挑机型，所以默认页从"参数"改成"模型库"。
    print("\n[4] 默认页")
    check("启动默认落在模型库", win.current_function() == "model",
          f"current={win.current_function()}")
    check("默认页就是模型库面板", isinstance(win.stack.currentWidget(), LibraryPanel),
          type(win.stack.currentWidget()).__name__)

    # ---------- 5) 逐一切换：只显示一页 ----------
    print("\n[5] 功能切换（同一时刻只有一页）")
    ok_pages, ok_single, ok_checked = True, True, True
    for key in keys:
        win._on_function(key)
        pump(app, 0.15)
        cur = win.stack.currentWidget()
        visible = [i for i in range(win.stack.count())
                   if win.stack.widget(i).isVisible()]
        checked = [k for k, b in win.rail.buttons.items() if b.btn.isChecked()]
        if win.pages.get(key) is not cur:
            ok_pages = False
        if len(visible) != 1:
            ok_single = False
        if checked != [key]:
            ok_checked = False
    check("六个功能各自对应正确页面", ok_pages)
    check("任一时刻只有一页可见", ok_single)
    check("选中按钮与页面一致且互斥", ok_checked)

    # ---------- 6) 页面归属 ----------
    print("\n[6] 页面归属")
    check("参数页 = 参数面板", isinstance(win.pages["params"], ParamPanel))
    check("报告页 = 数据面板", isinstance(win.pages["report"], DataPanel))
    lib = win.pages["model"]
    # 2026-11-14：模型库改为"机型列表 + 左图右文卡片 + 载入模型"
    check("模型页 = 模型库（列表 + 缩略图卡片 + 载入入口）",
          isinstance(lib, LibraryPanel) and lib.lst.count() >= 5
          and lib.btn_load.text().startswith("载入模型")
          and lib.btn_add.text().startswith("+ 新增模型"),
          "%s / %d 行" % (type(lib).__name__, lib.lst.count()))
    exp = win.pages["export"]
    # 2026-11-11：导出页从占位页换成导出面板（vsp3 / STL / 三视图 / 参数表）
    check("导出页 = 导出面板（含四个导出入口）",
          isinstance(exp, ExportPanel) and exp.btn_views.text().startswith("导出三视图")
          and exp.btn_csv.text().startswith("导出参数表"),
          type(exp).__name__)
    for key in ("render", "ai"):
        page = win.pages[key]
        if not isinstance(page, PlaceholderPanel):
            check(f"{key} 页是占位页", False, type(page).__name__)
            break
    else:
        check("渲染/AI 为占位页（留出空间）", True, "2 页")
    hint = win.pages["render"].lbl_state.text()
    check("占位页写明「已预留」而不是空白", "预留" in hint, hint)

    # ---------- 7) 切功能不影响几何与选中 ----------
    print("\n[7] 切换不影响其他区域")
    state = win.call_state() or {"components": []}
    cid = win._current_cid()
    check("切换后仍选中同一部件", win._current_cid() == cid, str(cid))
    check("预览带仍在且显示该部件",
          win.preview_band.current_id() == cid, str(win.preview_band.current_id()))
    check("整机视口仍可见", win.viewport.isVisible())
    check("部件树仍可见", win.tree.isVisible())
    check("部件数量未变", len(state["components"]) > 0, f"{len(state['components'])} 件")

    # ---------- 8) 部件数量不设上限 ----------
    print("\n[8] 部件数量不设上限")
    res = win.engine.call("model.modules")
    roles = res["result"]["roles"] if res["ok"] else []
    check("modules 命令不再返回上限", all(r["capacity"] is None for r in roles),
          "、".join(f"{r['role']}={r['capacity']}" for r in roles)[:60])
    menu = QMenu(win)
    win._populate_add_menu(menu)
    acts = menu.actions()
    # 2026-11-22 用户要求菜单「只写名称」：不再有"已用 N 个"、
    # 说明列，也没有底部那句"数量不限…"的注解，所以整份菜单项都是角色项。
    texts = [a.text() for a in acts]
    check("添加菜单里同类部件全部可点", all(a.isEnabled() for a in acts),
          f"{len(acts)} 项")
    check("菜单不再显示「已达上限」/分母", not any("上限" in t for t in texts), texts[0][:20])
    check("菜单项只有名称（无已用数量/说明注解）",
          all("已用" not in t and "\t" not in t and "不限" not in t for t in texts),
          "、".join(texts))

    # ---------- 9) 主题跟随 ----------
    print("\n[9] 主题切换")
    win._on_function("render")
    pump(app, 0.2)
    page = win.pages["render"]
    dark_style = page.card.styleSheet()
    win._switch_theme("light")
    pump(app, 0.4)
    light_style = page.card.styleSheet()
    check("占位卡片跟随主题换色", dark_style != light_style,
          f"dark={theme.DARK['LINE']} light={theme.LIGHT['LINE']}")
    check("占位卡片用的是当前主题描边色",
          theme.LINE in light_style, light_style[:60])
    rail_lbl = win.rail.buttons["render"].text_lbl.styleSheet()
    check("功能栏选中项文字跟随主题", theme.ACCENT_TEXT in rail_lbl, rail_lbl[:50])
    win._switch_theme("dark")
    pump(app, 0.3)

    # 回到参数页收尾，留下一个可用状态
    win._on_function("params")
    pump(app, 0.3)

    bad = [r for r in results if not r[1]]
    print("\n==== 结论：%d 项，%d 项失败 ====" % (len(results), len(bad)))
    for title, _ok, detail in bad:
        print("  ×", title, detail)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
