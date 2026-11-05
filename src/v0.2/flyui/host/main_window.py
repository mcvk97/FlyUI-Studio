"""主窗口：外壳、装配与事件路由。

只做"外壳与线程边界"：菜单/工具栏/面板/状态栏。所有业务都经 Bridge 调命令。
"""

from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt, QTimer, QSize
from PySide6.QtGui import QAction, QColor, QKeySequence
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFrame, QHBoxLayout, QSizePolicy,
                               QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox,
                               QProgressBar, QPushButton, QSplitter, QToolBar, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from host.bridge import Bridge
from host.panels.data_panel import DataPanel
from host.panels.param_panel import ParamPanel
from host.part_preview import PartPreview
from host.theme import (ACCENT, Badge, BG1, ERR, LINE, OK, SectionTitle,
                        TEXT_DIM, WARN)
from host.viewport import MeshViewport

ROLE_ICON = {"fuselage": "◍", "main_wing": "⌒", "htail": "⌒", "vtail": "⌇", "pod": "◉"}

# 可添加的部件类型说明（业务文案，容量与数量由 model.modules 命令给出）
ADD_HINTS = {
    "fuselage": "主体，承载有效载荷",
    "main_wing": "产生升力的主要升力面",
    "htail": "纵向配平与俯仰稳定",
    "vtail": "航向稳定性",
    "pod": "动力装置整流罩，可多个",
}



class MainWindow(QMainWindow):
    def __init__(self, engine, enable_3d=True):
        super().__init__()
        self.engine = engine
        self.bridge = Bridge(engine, self)
        self.setWindowTitle("FlyUI Studio · 飞行器构型设计工作台")
        self._fit_to_screen(1560, 980)
        self._build_parts = {}
        self._last_result = None
        self._pending_task = None
        self._errors_in_row = 0
        self._previews = {}          # 部件 id -> PartPreview
        self._view_primed = False    # 是否已出过第一张图（决定要不要自动适配视角）
        self._build_again = False    # 重建期间又改了参数：等这次跑完再补一次
        self._issues_by_cid = {}     # 部件 id -> [问题码]
        self._issues = []            # 最近一次粗判结果

        self._build_ui(enable_3d)
        self._wire()
        self._bootstrap()

    # ---------------------------------------------------------------- UI

    def _fit_to_screen(self, want_w, want_h):
        """按屏幕可用区域决定初始大小并居中。

        固定 1480×900 在小屏（1366×768 笔记本、远程桌面）上会超出屏幕，
        标题栏被顶到屏幕外、拖不动、状态栏看不见；在 4K 上又显得过小。
        这里取"想要的尺寸"和"屏幕可用区域的 92%"中较小者，并保证不小于最小尺寸。
        """
        from PySide6.QtGui import QGuiApplication
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(want_w, want_h)
            return
        avail = screen.availableGeometry()
        w = min(want_w, int(avail.width() * 0.92))
        h = min(want_h, int(avail.height() * 0.92))
        # 三栏布局的最小宽度：左 220 + 中 320 + 右 340 + 边距，低于此值会挤压
        w = max(w, 1080)
        h = max(h, 640)
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2,
                  avail.y() + (avail.height() - h) // 2)

    def _build_ui(self, enable_3d):
        self._build_menu()
        self._build_toolbar()

        split = QSplitter(Qt.Horizontal)
        split.addWidget(self._build_left())
        split.addWidget(self._build_center(enable_3d))
        split.addWidget(self._build_right())
        split.setSizes([260, 760, 380])
        split.setStretchFactor(1, 1)
        self.setCentralWidget(split)

        self.status = self.statusBar()
        self.lbl_status = QLabel("就绪")
        self.lbl_rev = QLabel("revision —")
        self.lbl_rev.setStyleSheet(f"color:{TEXT_DIM}")
        self.status.addWidget(self.lbl_status, 1)
        self.status.addPermanentWidget(self.lbl_rev)

    def _build_menu(self):
        mb = self.menuBar()
        m = mb.addMenu("文件(&F)")
        self.act_new = QAction("新建算例…", self, shortcut=QKeySequence.New)
        self.act_open = QAction("打开算例…", self, shortcut=QKeySequence.Open)
        self.act_save = QAction("保存", self, shortcut=QKeySequence.Save)
        self.act_saveas = QAction("另存为…", self, shortcut=QKeySequence.SaveAs)
        self.act_quit = QAction("退出", self, shortcut=QKeySequence.Quit)
        for a in (self.act_new, self.act_open):
            m.addAction(a)
        m.addSeparator()
        for a in (self.act_save, self.act_saveas):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_quit)

        me = mb.addMenu("编辑(&E)")
        self.act_undo = QAction("撤销", self, shortcut=QKeySequence.Undo)
        self.act_redo = QAction("重做", self)
        self.act_redo.setShortcuts([QKeySequence.Redo, QKeySequence("Ctrl+Shift+Z")])
        self.act_dup = QAction("复制所选部件", self, shortcut="Ctrl+D")
        me.addAction(self.act_undo)
        me.addAction(self.act_redo)
        me.addSeparator()
        me.addAction(self.act_dup)
        self.act_undo.setEnabled(False)
        self.act_redo.setEnabled(False)

        self.m_model = mb.addMenu("建模(&M)")
        self.menu_model_add = self.m_model.addMenu("添加部件")
        self.menu_model_add.aboutToShow.connect(
            lambda: self._populate_add_menu(self.menu_model_add))
        self.m_model.addSeparator()
        self.act_build = QAction("重建模型", self, shortcut="F5")
        self.m_model.addAction(self.act_build)
        self.act_del = QAction("删除所选部件", self, shortcut=QKeySequence.Delete)
        self.m_model.addAction(self.act_del)

        m3 = mb.addMenu("视图(&V)")
        self.act_fit = QAction("适配视图", self, shortcut="Home")
        self.act_shot = QAction("截图保存…", self)
        self.act_grid = QAction("显示地面网格", self, checkable=True)
        self.act_axes = QAction("显示坐标轴", self, checkable=True, checked=True)
        for a in (self.act_fit, self.act_shot):
            m3.addAction(a)
        m3.addSeparator()
        m3.addAction(self.act_grid)
        m3.addAction(self.act_axes)

        m4 = mb.addMenu("帮助(&H)")
        self.act_about = QAction("关于 FlyUI Studio", self)
        self.act_cmds = QAction("命令清单（调试）", self)
        m4.addAction(self.act_about)
        m4.addAction(self.act_cmds)

    def _populate_add_menu(self, menu):
        """往菜单里填「添加某类部件」。

        数据全部来自 model.modules 命令（含容量与当前数量），界面不自带业务规则；
        已达上限的项直接置灰并写明原因，比"点了再报错"友好。
        """
        menu.clear()
        res = self.engine.call("model.modules")
        if not res["ok"]:
            return
        for r in res["result"]["roles"]:
            role, label = r["role"], r["label"]
            cap, used = r["capacity"], r["count"]
            hint = ADD_HINTS.get(role, "")
            act = QAction(label, menu)
            act.setToolTip(hint)
            act.setStatusTip(hint)
            # 用 \t 分两列：左边名称，右边说明右对齐。比空格凑对齐可靠。
            if used >= cap:
                act.setEnabled(False)
                act.setText(f"{label}\t已达上限 {cap} 个")
            elif cap > 1:
                act.setText(f"{label}  {used}/{cap}\t{hint}")
            else:
                act.setText(f"{label}\t{hint}")
            act.triggered.connect(lambda _=False, rl=role: self._add_component(rl))
            menu.addAction(act)
        menu.addSeparator()
        note = menu.addAction("每算例：机身 1 · 主翼 1 · 平尾 1 · 垂尾 1 · 短舱 4")
        note.setEnabled(False)

    def _build_toolbar(self):
        tb = QToolBar("主工具栏")
        tb.setIconSize(QSize(16, 16))
        tb.setMovable(False)
        self.addToolBar(tb)
        tb.addAction(self.act_new)
        tb.addAction(self.act_open)
        tb.addAction(self.act_save)
        tb.addSeparator()
        tb.addAction(self.act_build)
        tb.addSeparator()

        tb.addWidget(QLabel(" 视图 "))
        self.cmb_view = QComboBox()
        for k, label in (("iso", "等轴测"), ("front", "前视"), ("top", "俯视"), ("side", "侧视")):
            self.cmb_view.addItem(label, k)
        self.cmb_view.setFixedWidth(96)
        tb.addWidget(self.cmb_view)

        tb.addWidget(QLabel(" 剖切 "))
        self.btn_clip = QPushButton("关闭")
        self.btn_clip.setCheckable(True)
        self.btn_clip.setFixedWidth(64)
        tb.addWidget(self.btn_clip)
        tb.addSeparator()
        self.badge_backend = Badge("解析几何预览", "warn")
        tb.addWidget(self.badge_backend)
        self.badge_license = Badge("授权：未启用", "dim")
        self.badge_license.setToolTip("首版不收费：无许可文件时按全功能运行（FR-LIC-03）")
        tb.addWidget(self.badge_license)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(180)
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        tb.addWidget(self.progress)

    def _build_left(self):
        w = QWidget(objectName="Sidebar")
        w.setMinimumWidth(220)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 6, 8)
        lay.setSpacing(6)
        lay.addWidget(SectionTitle("部件树"))

        # 「添加部件」：一个按钮 + 下拉菜单。
        # 放在部件树正上方而不是工具栏——添加的对象就在下面这棵树里，
        # 操作位置和结果位置重合，不用来回看两处。
        self.btn_add = QToolButton()
        self.btn_add.setText("＋ 添加部件")
        self.btn_add.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.btn_add.setPopupMode(QToolButton.InstantPopup)
        self.btn_add.setObjectName("addPart")
        self.btn_add.setMinimumHeight(28)
        self.btn_add.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.menu_add = QMenu(self.btn_add)
        self.btn_add.setMenu(self.menu_add)
        self.menu_add.aboutToShow.connect(lambda: self._populate_add_menu(self.menu_add))
        lay.addWidget(self.btn_add)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["部件", "状态"])
        self.tree.setColumnWidth(0, 150)
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setToolTip("双击部件可单独预览")
        lay.addWidget(self.tree, 1)

        lay.addWidget(SectionTitle("显示"))
        self.lst_visible = QTreeWidget()
        self.lst_visible.setHeaderLabels(["部件", "可见"])
        self.lst_visible.setColumnWidth(0, 150)
        self.lst_visible.setMaximumHeight(160)
        lay.addWidget(self.lst_visible)
        return w

    def _build_center(self, enable_3d):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(0)
        self.viewport = MeshViewport(enable=enable_3d)
        lay.addWidget(self.viewport)
        return w

    def _build_right(self):
        w = QWidget(objectName="RightBar")
        w.setMinimumWidth(340)
        split = QSplitter(Qt.Vertical)

        self.params = ParamPanel()
        self.data = DataPanel()
        # 右栏高度有限：参数表单与数据表都要能滚动，谁也别把谁挤没
        self.params.setMinimumHeight(250)
        self.data.setMinimumHeight(300)
        split.addWidget(self.params)
        split.addWidget(self.data)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([390, 380])

        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)
        return w

    # ---------------------------------------------------------------- 接线

    def _wire(self):
        self.act_new.triggered.connect(self._new_case)
        self.act_open.triggered.connect(self._open_case)
        self.act_save.triggered.connect(lambda: self._save_case(False))
        self.act_saveas.triggered.connect(lambda: self._save_case(True))
        self.act_quit.triggered.connect(self.close)
        self.act_build.triggered.connect(self._build)
        self.act_del.triggered.connect(self._delete_selected)
        self.act_fit.triggered.connect(lambda: self.viewport.reset_camera())
        self.act_shot.triggered.connect(self._screenshot)
        self.act_grid.toggled.connect(lambda v: self.viewport.set_grid(v))
        self.act_axes.toggled.connect(lambda v: self.viewport.set_axes(v))
        self.act_about.triggered.connect(self._about)
        self.act_cmds.triggered.connect(self._show_commands)
        self.act_undo.triggered.connect(self._undo)
        self.act_redo.triggered.connect(self._redo)
        self.act_dup.triggered.connect(self._duplicate_selected)

        self.cmb_view.currentIndexChanged.connect(
            lambda i: self.viewport.set_view(self.cmb_view.itemData(i)))
        self.btn_clip.toggled.connect(self._toggle_clip)

        self.tree.currentItemChanged.connect(self._on_tree_select)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self._open_preview(self._cid_of(it)))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        self.lst_visible.itemChanged.connect(self._on_visible_toggle)
        self.params.paramChanged.connect(self._on_param_changed)
        self.params.massChanged.connect(self._on_mass_changed)
        self.data.issueActivated.connect(self._goto_component)
        self.bridge.event.connect(self._on_event)
        self.viewport.failed.connect(lambda m: self._status(m, ERR))

    def _bootstrap(self):
        r = self.engine.call("app.env")
        env = r.get("result", {}) if r["ok"] else {}
        self.badge_backend.set_kind("warn", "解析几何预览 · 未接 OpenVSP")
        self.badge_backend.setToolTip(
            "当前几何由参数直接生成，用于验证参数→几何→视图链路。\n"
            "工程计算（湿面积/体积/质量）须接入 OpenVSP 后才有权威值。")
        if env.get("backend", "").startswith("openvsp"):
            self.badge_backend.set_kind("ok", "OpenVSP 内核")
            self.badge_backend.setToolTip("几何由 OpenVSP 3.42.3 生成（独立进程）")
        if env.get("python"):
            self.lbl_rev.setToolTip(
                f"Python {env['python']} · 后端 {env.get('backend')}")
        self._refresh_license()
        self._new_case(silent=True)

    def _refresh_license(self):
        r = self.engine.call("app.license")
        if not r["ok"]:
            return
        st = r["result"]
        status = st.get("status")
        text = {"full": "授权：有效", "missing": "授权：未启用",
                "readonly": "授权：只读", "invalid": "授权：无效"}.get(status, status)
        kind = {"full": "ok", "missing": "dim", "readonly": "warn",
                "invalid": "err"}.get(status, "dim")
        self.badge_license.set_kind(kind, text)
        self.badge_license.setToolTip(
            f"状态：{status}\n{st.get('note') or ''}\n"
            f"来源：{st.get('source') or '—'}\n"
            "授权判定只在分发器一处，业务代码不含 if license（FR-LIC-02）")
        self._refresh_edit_actions()

    def _refresh_edit_actions(self):
        r = self.engine.call("edit.state")
        st = r.get("result", {}) if r["ok"] else {}
        self.act_undo.setEnabled(bool(st.get("undo_depth")))
        self.act_redo.setEnabled(bool(st.get("redo_depth")))
        if st.get("undo"):
            self.act_undo.setText(f"撤销：{st['undo']}")
        else:
            self.act_undo.setText("撤销")
        if st.get("redo"):
            self.act_redo.setText(f"重做：{st['redo']}")
        else:
            self.act_redo.setText("重做")

    # ---------------------------------------------------------------- 命令封装

    def _call(self, name, params=None, quiet=False):
        res = self.bridge.call(name, params or {})
        if not res["ok"]:
            e = res["error"]
            if not quiet:
                self._show_error(e)
            else:
                self.data.append_log("error", f"{e['code']} {e['message']}")
            return None
        return res["result"]

    def _show_error(self, e):
        """错误提示：先落日志与状态栏，再弹窗。

        连续同类错误不叠加弹窗（避免批量操作刷屏），
        并且弹窗不阻塞事件循环之外的事情（exec 之外不做任何 IO）。
        """
        self._errors_in_row += 1
        self.data.append_log("error", f"{e['code']} {e['message']}")
        self._status(f"{e['message']}", ERR)
        if os.environ.get("FLYUI_NO_MODAL") == "1":
            return
        if self._errors_in_row > 3:
            return
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("操作未完成")
        msg.setText(e["message"])
        if e.get("fix"):
            msg.setInformativeText(f"建议：{e['fix']}")
        msg.setDetailedText(f"错误码：{e['code']}\n"
                            f"上下文：{e.get('detail') or '—'}")
        msg.setStandardButtons(QMessageBox.Ok)
        msg.exec()

    def _status(self, text, color=None):
        self.lbl_status.setText(text)
        self.lbl_status.setStyleSheet(f"color:{color}" if color else "")

    # ---------------------------------------------------------------- 算例

    def _new_case(self, silent=False):
        template, name, path = "ga", "通用飞机 方案A", None
        if not silent:
            labels = ["固定翼通用飞机（机身 + 主翼 + 平尾 + 垂尾 + 双发短舱）",
                      "空白算例（从零搭建）"]
            item, ok = QInputDialog.getItem(self, "新建算例", "模板", labels, 0, False)
            if not ok:
                return
            template = "ga" if item == labels[0] else "blank"
            name = "通用飞机 方案A" if template == "ga" else "空白算例"
            dlg = QFileDialog(self, "选择算例保存目录")
            dlg.setFileMode(QFileDialog.Directory)
            dlg.setOption(QFileDialog.ShowDirsOnly, True)
            if not dlg.exec():
                return
            path = dlg.selectedFiles()[0]
        r = self._call("case.new", {"name": name, "template": template, "path": path},
                       quiet=silent)
        if r:
            self._view_primed = False
            self._refresh_all()
            self._build()
            self._status("已新建算例", OK)

    def _open_case(self):
        path = QFileDialog.getExistingDirectory(self, "选择算例目录")
        if not path:
            return
        r = self._call("case.open", {"path": path})
        if r:
            if r.get("recovered"):
                self._status("算例已从备份恢复", WARN)
            self._view_primed = False
            self._refresh_all()
            self._build()

    def _save_case(self, as_new):
        path = None
        if as_new:
            path = QFileDialog.getExistingDirectory(self, "另存到目录")
            if not path:
                return
            r = self._call("case.saveAs", {"path": path})
            if r:
                self._status(f"已另存为 {r['path']}（复制 {r.get('copied', 0)} 个产物）", OK)
            return
        case = self.engine.case
        if case is None or not case.source_path:
            path = QFileDialog.getExistingDirectory(self, "选择保存目录")
            if not path:
                return
        r = self._call("case.save", {"path": path} if path else {})
        if r:
            self._status(f"已保存到 {r['path']}", OK)

    # ---------------------------------------------------------------- 建模

    def _add_component(self, role):
        r = self._call("model.add", {"role": role})
        if r:
            self._refresh_all()
            self._select_id(r["id"])
            self._build()

    def _delete_selected(self):
        cid = self._current_cid()
        if not cid:
            self._status("先在左侧选择一个部件", WARN)
            return
        r = self._call("model.remove", {"id": cid})
        if r:
            self._refresh_all()
            self._build()

    def _on_param_changed(self, cid, key, value):
        res = self.bridge.call("model.setParam", {"id": cid, "key": key, "value": value})
        if not res["ok"]:
            self.params.mark_invalid(key)
            self._show_error(res["error"])
            self._refresh_params()          # 回滚界面到权威值
            return
        linked = res["result"].get("linked") or []
        if linked:
            # 联动改的是"别的部件"，参数面板当前显示的可能已经不是最新值，
            # 必须整树刷新，否则用户会看到机翼位置没动（其实已经动了）
            self._refresh_all()
            names = "、".join(f"{c['name']}{c['cn']}" for c in linked[:3])
            self._status(f"已联动调整：{names}"
                         + ("…" if len(linked) > 3 else ""), ACCENT)
        self._refresh_edit_actions()
        self._schedule_build()

    def _on_mass_changed(self, cid, payload):
        res = self.bridge.call("model.setMass", dict(payload, id=cid))
        if not res["ok"]:
            self._show_error(res["error"])
            self._refresh_params()
            return
        self._refresh_all()
        self._refresh_edit_actions()
        m = res["result"].get("mass") or {}
        self._status(f"质量属性：{m.get('material_label', '')} · "
                     f"{m.get('density_effective', 0):.0f} kg/m³"
                     + ("（基于默认密度）" if m.get("defaulted") else ""), ACCENT)
        self._schedule_build()

    def _schedule_build(self):
        """防抖重建（FR-MDL-06：300 ms）。

        任务在跑时不能直接丢：用户连改两个参数，第二次的那次重建会被吞掉，
        界面停在"改完但没重算"的状态。这里记一个标记，等本次结束再补一次。
        """
        if self._pending_task is None:
            QTimer.singleShot(300, self._build)
        else:
            self._build_again = True

    # ---------------------------------------------------------------- 撤销 / 复制

    def _undo(self):
        r = self._call("edit.undo", quiet=True)
        if r is None:
            return
        self._after_restore(f"撤销：{r.get('label', '')}")

    def _redo(self):
        r = self._call("edit.redo", quiet=True)
        if r is None:
            return
        self._after_restore(f"重做：{r.get('label', '')}")

    def _after_restore(self, text):
        self._refresh_all()
        self._refresh_edit_actions()
        self._build()
        self._status(f"已{text}", OK)

    def _duplicate_selected(self):
        cid = self._current_cid()
        if not cid:
            self._status("先在左侧选择一个部件", WARN)
            return
        r = self._call("model.duplicate", {"id": cid})
        if r:
            self._refresh_all()
            self._select_id(r["id"])
            self._refresh_edit_actions()
            self._build()
            self._status("已复制部件（参数独立）", OK)

    def _goto_component(self, cid):
        """提示列表点一行 → 选中该部件并高亮（FR-CHK-C4 的入口）。"""
        if not cid:
            return
        self._select_id(cid)
        comp = next((c for c in (self.call_state() or {}).get("components", [])
                     if c["id"] == cid), None)
        if comp:
            self.viewport.set_part_highlight(comp["name"])
            self._status(f"定位到：{comp['name']}", ACCENT)

    def _build(self):
        self.params.clear_invalid()
        r = self._call("model.build", {})
        if not r:
            return
        self._pending_task = r["task_id"]
        self.progress.setVisible(True)
        self.progress.setValue(2)
        self._status("正在重建几何…", ACCENT)

    # ---------------------------------------------------------------- 刷新

    def _refresh_all(self):
        self._refresh_tree()
        self._refresh_params()
        self._refresh_visible()
        self._refresh_edit_actions()
        info = self.engine.call("case.info")
        if info["ok"]:
            self.lbl_rev.setText(f"revision {info['result']['revision']}")

    def _refresh_tree(self):
        state = self.call_state()
        if state is None:
            return
        prev = self._current_cid()
        self.tree.blockSignals(True)
        self.tree.clear()
        comps = state["components"]
        by_parent = {}
        for c in comps:
            by_parent.setdefault(c["parent"], []).append(c)
        self._tree_items = {}

        def add_children(parent_item, pid, depth):
            for c in by_parent.get(pid, []):
                it = QTreeWidgetItem()
                it.setText(0, f"{ROLE_ICON.get(c['role'], '·')} {c['name']}")
                it.setText(1, c["label"])
                it.setData(0, Qt.UserRole, c["id"])
                it.setForeground(1, Qt.gray)
                if depth == 0:
                    parent_item.addTopLevelItem(it)
                else:
                    parent_item.addChild(it)
                self._tree_items[c["id"]] = it
                add_children(it, c["id"], depth + 1)

        add_children(self.tree, None, 0)
        # 越界/穿模命中的部件在树里标红：3D 里可能被挡住，树是第二出口
        for cid, it in getattr(self, "_tree_items", {}).items():
            codes = self._issues_by_cid.get(cid)
            if codes:
                it.setForeground(0, QColor(ERR))
                it.setToolTip(0, "；".join(sorted(set(codes))))
        self.tree.expandAll()
        if prev and prev in self._tree_items:
            self.tree.setCurrentItem(self._tree_items[prev])
        elif not prev and self._tree_items:
            # 启动后默认选中第一个部件：右侧参数面板直接有内容，
            # 而不是给用户一片空白让他猜下一步做什么
            self.tree.setCurrentItem(next(iter(self._tree_items.values())))
        self.tree.blockSignals(False)
        cur = self.tree.currentItem()
        if cur is not None:
            # blockSignals 期间选中不会触发 currentItemChanged，这里手动补一次高亮
            self.viewport.set_part_highlight(cur.text(0).split(" ", 1)[-1])

    def call_state(self):
        res = self.engine.call("model.state")
        if not res["ok"]:
            return None
        return res["result"]

    def _refresh_params(self):
        state = self.call_state()
        if state is None:
            return
        cid = self._current_cid()
        comp = next((c for c in state["components"] if c["id"] == cid), None)
        self.params.show_component(comp)

    def _refresh_visible(self):
        state = self.call_state()
        if state is None:
            return
        self.lst_visible.blockSignals(True)
        self.lst_visible.clear()
        self._visible_items = {}
        for c in state["components"]:
            it = QTreeWidgetItem([c["name"], ""])
            it.setData(0, Qt.UserRole, c["id"])
            it.setCheckState(0, Qt.Checked if c["visible"] else Qt.Unchecked)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            self.lst_visible.addTopLevelItem(it)
            self._visible_items[c["name"]] = c["visible"]
        self.lst_visible.blockSignals(False)
        self.viewport.set_parts_visible(self._visible_items)

    def _current_cid(self):
        it = self.tree.currentItem()
        if it is None:
            return None
        return it.data(0, Qt.UserRole)

    def _select_id(self, cid):
        it = getattr(self, "_tree_items", {}).get(cid)
        if it is not None:
            self.tree.setCurrentItem(it)

    # ---------------------------------------------------------------- 交互

    def _on_tree_select(self, cur, prev):
        self._refresh_params()
        if cur is None:
            self.viewport.set_part_highlight(None)
            return
        self.viewport.set_part_highlight(cur.text(0).split(" ", 1)[-1])

    # ---------------------------------------------------------------- 部件预览

    def _cid_of(self, item):
        return item.data(0, Qt.UserRole) if item is not None else None

    def _tree_menu(self, pos):
        it = self.tree.itemAt(pos)
        cid = self._cid_of(it)
        if not cid:
            return
        m = QMenu(self)
        m.addAction("单独查看这个部件…", lambda: self._open_preview(cid))
        m.addAction("删除部件", lambda: (self._select_id(cid), self._delete_selected()))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def _open_preview(self, cid):
        """打开（或前置）某个部件的单独预览窗口。"""
        if not cid:
            return
        win = self._previews.get(cid)
        if win is not None and win.isVisible():
            win.raise_()
            win.activateWindow()
            return win

        ctx = self._part_ctx(cid)
        if ctx is None:
            self._status("未找到该部件", WARN)
            return
        win = PartPreview(cid, ctx["name"], ctx["label"],
                          ctx["obj"], ctx["groups"], ctx["group"], ctx["stats"],
                          role=ctx["role"])
        win.finished.connect(lambda _=0, k=cid: self._previews.pop(k, None))
        self._previews[cid] = win
        return win

    def _part_ctx(self, cid):
        """把"部件 id"翻译成预览窗口需要的一整套参数（几何路径 + 分组 + 摘要）。"""
        state = self.call_state()
        if state is None:
            return None
        comps = state["components"]
        comp = next((c for c in comps if c["id"] == cid), None)
        if comp is None:
            return None
        res = self._last_result or {}
        idx = next((i for i, c in enumerate(comps) if c["id"] == cid), None)
        groups = [{"group": f"comp_{i}", "name": c["name"], "role": c["role"]}
                  for i, c in enumerate(comps)]
        stats = ""
        parts = res.get("components") or []
        info = parts[idx] if idx is not None and idx < len(parts) else {}
        b = info.get("bbox") or []
        if len(b) == 6:
            stats = (f"三角面 {info.get('triangles', 0):,} · "
                     f"{b[1] - b[0]:.2f} × {b[3] - b[2]:.2f} × {b[5] - b[4]:.2f} m"
                     f"（长×宽×高）")
        return {"name": comp["name"], "label": comp["label"], "role": comp["role"],
                "obj": res.get("mesh_path"), "groups": groups,
                "group": f"comp_{idx}" if idx is not None else None,
                "stats": stats}

    def _reload_previews(self):
        """主窗口几何重建后，同步刷新所有开着的预览窗口。"""
        for cid, win in list(self._previews.items()):
            if not win.isVisible():
                continue
            ctx = self._part_ctx(cid)
            if ctx and ctx["obj"]:
                win.reload(ctx["obj"], ctx["groups"], ctx["group"], ctx["stats"])

    def _on_visible_toggle(self, item, col):
        cid = item.data(0, Qt.UserRole)
        vis = item.checkState(0) == Qt.Checked
        if cid:
            self._call("model.setVisible", {"id": cid, "visible": vis}, quiet=True)
            self._visible_items[item.text(0)] = vis
            self.viewport.set_parts_visible(self._visible_items)

    def _toggle_clip(self, on):
        self.viewport.set_clip(0.5 if on else None)
        self.btn_clip.setText("50%" if on else "关闭")

    def _screenshot(self):
        path, _ = QFileDialog.getSaveFileName(None, "保存视图截图", "视图.png", "PNG 图片 (*.png)")
        if not path:
            return
        ok = self.viewport.screenshot(path)
        self._status("截图已保存" if ok else "截图失败（当前渲染后端不支持）",
                     OK if ok else ERR)

    def _about(self):
        QMessageBox.about(
            self, "关于 FlyUI Studio",
            "<h3>FlyUI Studio 0.2.0（M2 参数化）</h3>"
            "<p>三类部件参数面板 · 实时重建 · 质量属性录入 · 越界与穿模粗判 · "
            "撤销重做 · 授权骨架。</p>"
            "<p style='color:#d29922'>几何后端：解析几何预览（未接 OpenVSP）。<br>"
            "显示的所有几何量均为外形包络近似值，不得作为工程结论。<br>"
            "质量属性默认均质假设，未含内部结构、设备与载荷。</p>")

    def _show_commands(self):
        res = self.engine.call("app.commands")
        if not res["ok"]:
            return
        lines = [f"{c['name']:<22} v{c['version']}  {'异步' if c['async'] else '同步'}  {c['summary']}"
                 for c in res["result"]["commands"]]
        d = QMessageBox(self)
        d.setWindowTitle("命令清单")
        d.setText(f"已注册 {len(lines)} 条命令")
        d.setDetailedText("\n".join(lines))
        d.exec()

    # ---------------------------------------------------------------- 事件

    def _on_event(self, topic, p):
        if topic == "log.append":
            self.data.append_log(p.get("level", "info"), p.get("text", ""))
        elif topic == "task.progress":
            if p["task_id"] == self._pending_task:
                self.progress.setValue(max(2, p.get("percent", 0)))
                if p.get("message"):
                    self._status(f"正在重建几何：{p['message']}…", ACCENT)
        elif topic == "task.started":
            if p["task_id"] == self._pending_task:
                self._status("内核计算中…", ACCENT)
        elif topic == "task.finished":
            if p["task_id"] == self._pending_task:
                self._pending_task = None
                self.progress.setVisible(False)
                res = p.get("result") or {}
                self._last_result = res
                self.data.show_result(res)
                self.data.show_parts(res.get("components"))
                self.data.show_mass(res.get("mass"))
                inter = res.get("interference") or {}
                self.data.show_issues(inter)
                name_by_cid = {c["id"]: c["name"] for c in res.get("components", [])}
                self._issues_by_cid = dict(inter.get("by_component") or {})
                self.viewport.set_issue_parts(
                    {name_by_cid[cid] for cid in self._issues_by_cid
                     if cid in name_by_cid})
                for w in (res.get("warnings") or []):
                    self.data.append_log("warn", w)
                if res.get("mesh_path"):
                    groups = [{"group": f"comp_{i}", "name": c["name"], "role": c["role"]}
                              for i, c in enumerate(res.get("components", []))]
                    # 首次出图才自动适配视角；之后参数微调保留用户当前视角
                    ok = self.viewport.load_obj(res["mesh_path"], groups,
                                                keep_view=self._view_primed)
                    self._view_primed = True
                    if not ok:
                        self._status("几何已生成，但视图加载失败", WARN)
                    self._reload_previews()
                self._refresh_all()
                st = res.get("stats", {}).get("envelope", {})
                mass = res.get("mass") or {}
                it = res.get("interference") or {}
                tail = ""
                if mass.get("total_mass_kg"):
                    tail = f" · 质量 {mass['total_mass_kg']:,.0f} kg"
                if it.get("error_count") or it.get("warn_count"):
                    tail += f" · 提示 {it.get('error_count', 0)} 错误 / {it.get('warn_count', 0)} 警告"
                self._status(
                    f"重建完成 · {res.get('stats', {}).get('triangles', 0):,} 面 · "
                    f"{res.get('elapsed_ms', 0):.0f} ms · "
                    f"长 {st.get('length', 0):.2f} m / 展 {st.get('span', 0):.2f} m"
                    + tail, OK)
                self.lbl_rev.setText(f"revision {res.get('revision')}")
                if self._build_again:
                    self._build_again = False
                    QTimer.singleShot(60, self._build)
        elif topic == "task.failed":
            if p["task_id"] == self._pending_task:
                self._pending_task = None
                self.progress.setVisible(False)
                e = p.get("error") or {}
                self.data.append_log("error", f"{e.get('code')} {e.get('message')}")
                self._status(f"重建失败：{e.get('message', '')}", ERR)
                if self._build_again:
                    self._build_again = False
                    QTimer.singleShot(60, self._build)
        elif topic == "case.opened":
            self.lbl_rev.setText(f"revision {p.get('revision', 0)}")

    def closeEvent(self, ev):
        case = self.engine.case
        if case is not None and case.revision != case.saved_revision and case.source_path:
            r = QMessageBox.question(self, "尚未保存",
                                     "算例有未保存的修改，是否保存后退出？",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                ev.ignore()
                return
            if r == QMessageBox.Save:
                self._save_case(False)
        # 预览窗是独立顶层窗口，主窗口关闭时要一并回收，否则会留下孤儿窗口
        for w in list(self._previews.values()):
            w.close()
        self._previews.clear()
        ev.accept()
