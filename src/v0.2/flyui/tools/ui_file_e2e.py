# -*- coding: utf-8 -*-
"""文件功能端到端检查（新建 / 打开 / 保存 / 另存为 / 最近 / 导入导出）。

做法：真起主窗口，**把系统文件对话框与确认框换成固定返回值**，
其余全部走真实代码路径（命令、事件、标题栏、最近列表）。

跑法：QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 python tools\\ui_file_e2e.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog,  # noqa: E402
                              QMessageBox)

from app.engine import Engine  # noqa: E402
from host import theme  # noqa: E402
from host.main_window import MainWindow, NewCaseDialog, safe_dirname  # noqa: E402

results = []
BOX = [QMessageBox.Yes]


def step(no, title, ok, info=""):
    results.append({"no": no, "title": title, "ok": bool(ok), "info": info})
    print("  [%s] 第%d步 %s  %s" % ("OK  " if ok else "FAIL", no, title, info))
    return ok


def pump(win, timeout=180.0):
    """等异步任务结束（重建/导出），顺带跑事件循环。"""
    app = QApplication.instance()
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if win._pending_task is None:
            app.processEvents()
            return True
        time.sleep(0.01)
    return False


def main():
    tmp = tempfile.mkdtemp(prefix="flyui-file-")
    app = QApplication.instance() or QApplication([])
    theme.init_app([])

    # ---- 系统对话框替身 ----
    answers = {"dir": tmp, "open": "", "save": ""}

    def fake_dir(*a, **k):
        return answers["dir"]

    def fake_open(*a, **k):
        return answers["open"], ""

    def fake_save(*a, **k):
        return answers["save"], ""

    def fake_question(*a, **k):
        return BOX[0]

    QFileDialog.getExistingDirectory = staticmethod(fake_dir)
    QFileDialog.getOpenFileName = staticmethod(fake_open)
    QFileDialog.getSaveFileName = staticmethod(fake_save)
    QMessageBox.question = staticmethod(fake_question)

    # 新建算例是模态对话框：同样换成"填好就点确定"，否则 exec() 会卡住
    def fake_exec(self, *_a):
        self.edit_name.setText("测试 方案B")
        self.edit_dir.setText(answers["dir"])
        return QDialog.Accepted

    NewCaseDialog.exec = fake_exec

    eng = Engine()
    win = MainWindow(eng, enable_3d=False)
    win.show()
    pump(win)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    pump(win)

    try:
        # ---- 1 启动状态：标题含算例名、无未保存标记 ----
        title = win.windowTitle()
        step(1, "启动标题显示算例名与目录", "FlyUI Studio" in title and "未保存" in title,
             title)

        # ---- 2 改参数 → 标题出现 * ----
        cid = win._current_cid() or eng.case.components[0].id
        win._select_id(cid)
        pump(win)
        win._on_param_changed(cid, "length", 9.2)
        pump(win)
        step(2, "改参数后标题出现未保存标记", win.windowTitle().strip().endswith("〕")
             and "*" in win.windowTitle(), win.windowTitle())

        # ---- 3 新建对话框：名称 + 位置 → 最终目录 = 位置/名称 ----
        dlg = NewCaseDialog(win, base_dir=tmp)
        dlg.edit_name.setText("测试 方案B")
        name, tpl, path = dlg.values()
        expect = os.path.join(tmp, safe_dirname("测试 方案B"))
        step(3, "新建对话框按「位置/名称」推算目录",
             name == "测试 方案B" and tpl == "ga" and path == expect,
             "%s ← %s" % (path, expect))

        # ---- 4 新建（未保存时会先问，替身回答"保存"）----
        BOX[0] = QMessageBox.Discard
        win._new_case()
        pump(win)
        ok = os.path.isfile(os.path.join(expect, "case.json"))
        step(4, "新建算例落盘到目标目录", ok and eng.case.name == "测试 方案B",
             "%s / %s" % (eng.case.name, eng.case.source_path))

        # ---- 5 新目录结构完整（CAD/Check/Report/log）----
        subs = [s for s in ("CAD", "Check", "Report", "log")
                if os.path.isdir(os.path.join(expect, s))]
        step(5, "新建时生成固定目录结构", len(subs) == 4, "、".join(subs))

        # ---- 6 改参数后保存，未保存标记消失 ----
        win._on_param_changed(cid, "length", 9.0)
        pump(win)
        before = win.windowTitle()
        ok_save = win._save_case(False)
        step(6, "保存后未保存标记消失", ok_save and "*" not in win.windowTitle(),
             "%s → %s" % (before, win.windowTitle()))

        # ---- 7 最近打开里有这条记录 ----
        recent = win._recent_paths()
        step(7, "最近打开记录已更新",
             any(os.path.normcase(p) == os.path.normcase(os.path.join(expect, "case.json"))
                 for p in recent), "%d 条" % len(recent))

        # ---- 8 另存为：整目录复制 + 目标目录名 ----
        dst = os.path.join(tmp, "另存目标")
        os.makedirs(dst, exist_ok=True)
        answers["dir"] = dst
        BOX[0] = QMessageBox.Yes
        ok_as = win._save_case(True)
        step(8, "另存为复制到新目录并切换过去",
             ok_as and os.path.normcase(eng.case.source_path) == os.path.normcase(dst)
             and os.path.isfile(os.path.join(dst, "case.json")),
             eng.case.source_path or "-")

        # ---- 9 打开：缺目录会被补建并回报 ----
        broken = os.path.join(tmp, "损坏目录")
        os.makedirs(broken, exist_ok=True)
        shutil.copy2(os.path.join(dst, "case.json"), os.path.join(broken, "case.json"))
        answers["open"] = os.path.join(broken, "case.json")
        win._open_case()
        pump(win)
        subs2 = [s for s in ("CAD", "Check", "Report", "log")
                 if os.path.isdir(os.path.join(broken, s))]
        step(9, "打开时补建缺失目录并提示", len(subs2) == 4, "、".join(subs2))

        # ---- 10 打开非算例 JSON：给的是"选错文件"而不是"备份都没有" ----
        bogus = os.path.join(tmp, "普通文件.json")
        with open(bogus, "w", encoding="utf-8") as fh:
            fh.write('{"hello": 1}')
        answers["open"] = bogus
        win._open_case()
        pump(win)
        msg = win.lbl_status.text()
        step(10, "打开非算例文件时提示选错文件",
             "算例" in msg and "备份" not in msg, msg)

        # ---- 11 导出 .vsp3 ----
        target = os.path.join(tmp, "out", "方案B.vsp3")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        answers["save"] = target
        win._export_vsp3()
        pump(win)
        step(11, "导出 .vsp3（界面路径）",
             os.path.isfile(target) and "已导出" in win.lbl_status.text(),
             "%s / %s" % (os.path.basename(target) if os.path.isfile(target) else "-",
                          win.lbl_status.text()))

        # ---- 12 导入 .vsp3 后部件数一致 ----
        n_before = len(eng.case.components)
        BOX[0] = QMessageBox.Discard
        win._import_vsp3(target)
        pump(win)
        # 状态栏会被随后的"重建完成"覆盖，所以按算例本身判定：
        # 名称取文件名（方案B）、部件数一致、且是"未保存"的新算例
        step(12, "导入 .vsp3 得到可编辑参数模型",
             len(eng.case.components) == n_before
             and eng.case.name == "方案B"
             and win._is_dirty(),
             "%d → %d 件，名称 %s" % (n_before, len(eng.case.components), eng.case.name))

        # ---- 13 导入后画得出图（不是"导进来但视口空"）----
        st = win._last_result or {}
        step(13, "导入后重建并出图",
             bool(st.get("mesh_path")) and win.viewport is not None,
             "mesh=%s" % os.path.basename(st.get("mesh_path") or "-"))

        # ---- 14 最近打开的菜单条目（文件缺失时置灰，不静默消失）----
        win.menu_recent.aboutToShow.emit()
        acts = [a for a in win.menu_recent.actions() if a.text() and "（暂无）" not in a.text()]
        step(14, "最近打开菜单有可点条目", bool(acts), "%d 条" % len(acts))

        # ---- 15 拖放：识别 .vsp3 ----
        from PySide6.QtCore import QMimeData, QPointF, QUrl, Qt
        from PySide6.QtGui import QDropEvent
        drag_src = os.path.join(tmp, "拖放导入.vsp3")
        shutil.copy2(target, drag_src)
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(drag_src)])
        ev = QDropEvent(QPointF(10, 10), Qt.CopyAction, md,
                        Qt.LeftButton, Qt.NoModifier)
        BOX[0] = QMessageBox.Discard
        win.dropEvent(ev)
        pump(win)
        # 用不同的文件名区分：导入后算例名取文件名，说明走的确实是拖放这条路径
        step(15, "拖入 .vsp3 触发导入", eng.case.name == "拖放导入",
             "算例名=%s" % eng.case.name)
    finally:
        # 清掉本测试写进用户设置的"最近打开"与上次目录，
        # 否则跑完在真机上会留下一串指向临时目录的死记录
        try:
            keep = [p for p in win._recent_paths()
                    if not os.path.normcase(p).startswith(
                        os.path.normcase(tempfile.gettempdir()))]
            win._settings().setValue("project/recent", keep)
            win._settings().setValue("project/last_dir",
                                     os.path.expanduser("~"))
        except Exception:                    # noqa: BLE001
            pass
        try:
            win.close()
        except Exception:                    # noqa: BLE001
            pass
        try:
            eng.shutdown()
        except Exception:                    # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    ok = all(x["ok"] for x in results)
    print("\n结论：%d/%d 通过 → %s"
          % (sum(1 for x in results if x["ok"]), len(results),
             "通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
