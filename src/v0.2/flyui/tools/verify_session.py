# -*- coding: utf-8 -*-
"""模型库 / 启动行为验收（用户 2026-11-14 的两轮要求）。

验的是行为，不是代码：
    1. **启动 = 空白画布**：一个部件都没有，不恢复上次的算例；
    2. **载入模型不落盘**：模型库里选中机型 → 内存算例，一个文件都不写；
    3. **保存时才选目录**：`case.save` 带目标目录时建包（case.json + 核心 vsp3）；
    4. **不保存就清空**：退出时不写草稿，磁盘上不留"上次状态"，
       再打开仍是空白画布（不会退回上次那架 737）。

跑法：
    QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 \
      D:\\FlyUI\\runtime\\python39\\python.exe tools\\verify_session.py

    草稿路径与用户模型目录都指到临时目录，不碰 %APPDATA%。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("FLYUI_NO_MODAL", "1")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QCoreApplication, QEvent                # noqa: E402

from app.engine import Engine                                      # noqa: E402
from host.main_window import MainWindow                            # noqa: E402
from host.theme import init_app                                    # noqa: E402

results = []


def check(title, ok, detail=""):
    results.append({"title": title, "ok": bool(ok), "detail": detail})
    print("  [%s] %s  %s" % ("OK  " if ok else "FAIL", title, detail))
    return ok


def pump(app, seconds=0.3):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.005)


def wait_idle(win, app, timeout=40.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        pump(app, 0.1)
        if not getattr(win, "_build_again", False):
            break
    pump(app, 0.3)


def main():
    tmp = tempfile.mkdtemp(prefix="flyui-session-")
    os.environ["FLYUI_SESSION"] = os.path.join(tmp, "session.json")
    # 用户模型目录也指到临时目录：验收会往里塞一份自定义模型
    os.environ["FLYUI_MODELS"] = os.path.join(tmp, "models")
    app = init_app(sys.argv)
    try:
        # ---------- 阶段一：启动 = 空白画布 ----------
        eng = Engine()
        win = MainWindow(eng, enable_3d=False)
        win.resize(1400, 900)
        win.show()
        pump(app, 0.5)
        wait_idle(win, app)
        case = eng.case
        check("启动即空白画布（0 个部件）",
              case is not None and not case.components,
              "算例=%s，部件 %d" % (case.name if case else "—",
                                   len(case.components) if case else -1))
        check("空白画布没有落盘路径",
              case is not None and not case.source_path,
              "source_path=%r" % (case.source_path if case else None))
        check("部件树为空但可用",
              win.tree.topLevelItemCount() == 0 and win.tree.isEnabled(),
              "顶层行 0 个")
        check("右侧参数区给出空白画布提示",
              "空白画布" in win.params.title.text(), win.params.title.text())

        # ---------- 模型库：列表 + 缩略图 ----------
        tpl = eng.call("library.templates")
        items = (tpl.get("result") or {}).get("items") or []
        thumbs = [t for t in items if t.get("thumb") and os.path.isfile(t["thumb"])]
        check("模型库列出 5 个机型且都有缩略图",
              len(items) >= 5 and len(thumbs) == len(items),
              "%d 个机型 / %d 张缩略图" % (len(items), len(thumbs)))

        # ---------- 新增 / 移出 自定义模型 ----------
        cand = os.path.join(ROOT, "assets", "templates", "f16.vsp3")
        added = eng.call("library.addModel", {"path": cand, "name": "我的验证机"})
        ok_add = added["ok"] and os.path.isfile(
            os.path.join(os.environ["FLYUI_MODELS"], "f16.vsp3"))
        items2 = (eng.call("library.templates").get("result") or {}).get("items") or []
        mine = [x for x in items2 if not x.get("builtin")]
        check("新增自定义模型（复制进用户模型目录）",
              ok_add and len(items2) == len(items) + 1 and len(mine) == 1,
              "共 %d 个机型，其中自定义 %d 个；识别 %d 个部件"
              % (len(items2), len(mine), added["result"].get("parts_found") or 0))
        rm = (eng.call("library.removeModel", {"id": mine[0]["id"]})
              if mine else {"ok": False})
        items3 = (eng.call("library.templates").get("result") or {}).get("items") or []
        check("移出自定义模型（内置机型不可删）",
              rm["ok"] and rm["result"].get("removed") and len(items3) == len(items),
              "剩余 %d 个机型" % len(items3))
        builtin_rm = eng.call("library.removeModel", {"id": items[0]["id"]})
        check("内置机型拒绝删除",
              builtin_rm["ok"] and not builtin_rm["result"].get("removed"),
              builtin_rm["result"].get("reason") or "")

        # ---------- 阶段二：载入模型（不落盘） ----------
        before = set(os.listdir(tmp))
        r = eng.call("library.loadModel", {"id": "b737"})
        case = eng.case
        check("载入模型（不落盘）", r["ok"] and case.source_path is None,
              "source_path=%r，部件 %d" % (case.source_path, len(case.components)))
        after = set(os.listdir(tmp))
        check("载入过程没有写任何文件", before == after, "目录变化：%r" % (after - before))
        check("载入后处于未保存状态", case.revision != case.saved_revision,
              "revision=%d saved=%d" % (case.revision, case.saved_revision))
        win._update_title()
        check("载入未改动时标题不带 *（没落盘才写〔未保存〕）",
              "*" not in win.windowTitle() and "未保存" in win.windowTitle(),
              win.windowTitle())
        check("载入未改动 → 不算有未保存改动（切下一个机型不会被拦）",
              not win._has_unsaved_work(), "has_unsaved_work=%r"
              % win._has_unsaved_work())

        # ---------- 阶段三：改参数 → 保存到指定目录 ----------
        wing = next(c for c in case.components if c.role == "main_wing")
        eng.call("model.setParam", {"id": wing.id, "key": "span",
                                    "value": float(wing.params["span"]) * 1.05})
        win._update_title()
        check("改过参数后才出现 * 与保存提示",
              "*" in win.windowTitle() and win._has_unsaved_work(),
              win.windowTitle())
        target = os.path.join(tmp, "波音 737 方案A")
        s = eng.call("case.save", {"path": target})
        ok = s["ok"] and os.path.isfile(os.path.join(target, "case.json"))
        # 核心 vsp3 按**算例名**命名（不是目录名）：报告与导出都以它为准
        core = os.path.join(target, "%s.vsp3" % case.name) if ok else ""
        check("保存时才建算例包（case.json + 核心 vsp3）",
              ok and os.path.isfile(core), os.path.basename(target))
        win._update_title()
        check("保存后不再是未保存状态",
              eng.case.revision == eng.case.saved_revision
              and "*" not in win.windowTitle(), win.windowTitle())

        # ---------- 阶段四：再改一处（不保存）→ 退出 → 磁盘不留状态 ----------
        eng.call("model.setParam", {"id": wing.id, "key": "span",
                                    "value": float(eng.case.get(wing.id).params["span"]) * 1.02})
        win.close()                     # 免弹窗模式：ask_save 视作「不保存」
        pump(app, 0.4)
        check("不保存退出时不写会话草稿",
              not os.path.isfile(os.environ["FLYUI_SESSION"]), "session.json 不存在")

        # ---------- 阶段五：重启仍是空白画布（不恢复上次） ----------
        eng2 = Engine()
        win2 = MainWindow(eng2, enable_3d=False)
        win2.resize(1400, 900)
        win2.show()
        pump(app, 0.5)
        wait_idle(win2, app)
        case2 = eng2.case
        check("重启后是空白画布（不是上次那架 737）",
              case2 is not None and not case2.components
              and not str(case2.name).startswith("波音"),
              "%s（%d 个部件）" % (case2.name, len(case2.components) if case2 else -1))

        # ---------- 阶段六：旧版草稿文件会被清掉 ----------
        from infra import session as session_mod
        session_mod.save_draft(case2)            # 假装旧版本留下的草稿
        existed = os.path.isfile(session_mod.draft_path())
        win2._wipe_session_draft()
        check("旧版草稿文件会被清掉（不再有「接着上次」）",
              existed and not os.path.isfile(session_mod.draft_path()),
              session_mod.draft_path())
        win2.close()
        pump(app, 0.2)
    finally:
        try:
            win.close()                     # noqa: F821
        except Exception:                   # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    ok = all(r["ok"] for r in results)
    print("\n结论：%d/%d 通过 → %s" % (sum(1 for r in results if r["ok"]),
                                    len(results), "通过" if ok else "存在失败项"))
    dst = os.path.join(ROOT, "tools", "verify_session_result.json")
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump({"results": results}, fh, ensure_ascii=False, indent=1)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
