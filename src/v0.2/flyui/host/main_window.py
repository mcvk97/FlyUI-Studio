"""主窗口：外壳、装配与事件路由。

只做"外壳与线程边界"：菜单/工具栏/面板/状态栏。所有业务都经 Bridge 调命令。
"""

from __future__ import annotations

import os
import subprocess
import time

from PySide6.QtCore import QSettings, Qt, QTimer, QSize
from PySide6.QtGui import QAction, QActionGroup, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QDialog,
                               QFileDialog, QFrame,
                               QHBoxLayout, QHeaderView, QSizePolicy,
                               QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
                               QProgressBar, QPushButton, QPlainTextEdit, QSplitter, QStackedWidget,
                               QTextEdit, QToolBar, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

# 记录上次用过的目录与最近打开的算例（FR-PRJ-03：最近项目列表 ≤10 条）
SETTINGS_ORG, SETTINGS_APP = "FlyUI", "FlyUI Studio"
RECENT_KEY = "project/recent"
RECENT_MAX = 10
LAST_DIR_KEY = "project/last_dir"
# 上次选中的模型库机型：起草（未保存）状态下退出后，下次"接着上次"用得上
LAST_MODEL_KEY = "project/last_model"
CASE_FILE_NAME = "case.json"

from host import icons
from host import dialogs, theme
from core.model.case import ROLE_LABELS
from host.bridge import Bridge
from host.function_rail import FUNCTIONS, FunctionRail
from host.panels.data_panel import DataPanel
from host.panels.export_panel import ExportPanel
from host.panels.library_panel import LibraryPanel
from host.panels.param_panel import ParamPanel
from host.panels.placeholder_panel import PlaceholderPanel
from host.part_preview import PartPreview
from host.part_preview_band import PartPreviewBand
from host.theme import Badge, SectionTitle
from host.viewport import MeshViewport
from host.widgets import FlowLayout, NoWheelComboBox

ROLE_ICON = {"fuselage": "◍", "main_wing": "⌒", "htail": "⌒", "vtail": "⌇",
             "pod": "◉", "nacelle": "◎", "propeller": "✳"}

# 可添加的部件类型说明（业务文案，容量与数量由 model.modules 命令给出）
ADD_HINTS = {
    "fuselage": "主体，承载有效载荷",
    "main_wing": "产生升力的主要升力面",
    "htail": "纵向配平与俯仰稳定",
    "vtail": "航向稳定性",
    "pod": "动力装置整流罩（椭球体，外形不可细调）",
    "nacelle": "发动机短舱：唇口 / 最大直径 / 尾喷三段可调",
}

# 问题码 → (树上状态列的短标签, 严重度)。
# 短标签必须能独立读懂：树窄，用户不会为了看懂两个字去悬停。
ISSUE_SHORT = {
    "X_OVERLAP": ("穿模", "error"),
    "X_SPACING": ("间距不足", "warn"),
    "X_WING_BEYOND": ("后缘出机身", "error"),
    "X_TAIL_BEYOND": ("尾翼偏后", "warn"),
    "X_POD_OUTSIDE": ("超出翼尖", "warn"),
}

# 问题码 → 该由哪个部件、哪个参数负责。用于把提示落到参数行上。
PARAM_MARKS = {
    ("X_TAIL_BEYOND", "htail"): ("x_pos",),
    ("X_TAIL_BEYOND", "vtail"): ("x_pos",),
    ("X_TAIL_BEYOND", "fuselage"): ("length",),
    ("X_POD_OUTSIDE", "pod"): ("y_pos",),
    ("X_POD_OUTSIDE", "main_wing"): ("span",),
    ("X_WING_BEYOND", "main_wing"): ("x_pos", "root_chord"),
    ("X_WING_BEYOND", "fuselage"): ("length",),
}



_ILLEGAL = '\\/:*?"<>|'


def safe_dirname(name):
    """把算例名变成合法目录名（Windows 禁用字符 → 下划线，去尾点/空格）。"""
    out = "".join("_" if c in _ILLEGAL else c for c in (name or "")).strip()
    out = out.rstrip(". ")
    return out or "未命名算例"


class NewCaseDialog(QDialog):
    """新建算例：名称 + 模板 + 位置，一次填完（FR-PRJ-01）。

    旧流程是「先选模板 → 再选目录」两步，名称写死、用户看不到会落到哪个目录，
    而且选完目录就立刻写盘。这里把三件事放在一张表里，下方实时显示
    **最终算例目录**，点确定才真正创建。
    """

    TEMPLATES = (
        ("ga", "固定翼通用飞机", "机身 + 主翼 + 平尾 + 垂尾 + 双发短舱"),
        ("blank", "空白算例", "从零搭建"),
    )

    def __init__(self, parent=None, base_dir=""):
        super().__init__(parent)
        self.setWindowTitle("新建算例")
        self.setModal(True)
        self.setMinimumWidth(460)
        self._base = base_dir or os.path.expanduser("~")

        self.edit_name = QLineEdit("通用飞机 方案A")
        self.edit_name.setPlaceholderText("算例名称（同时作为目录名）")
        self.cmb_tpl = NoWheelComboBox()
        for key, label, hint in self.TEMPLATES:
            self.cmb_tpl.addItem(f"{label} · {hint}", key)
        self.edit_dir = QLineEdit(self._base)
        self.btn_dir = QPushButton("浏览…")
        self.btn_dir.setFixedWidth(64)
        self.lbl_preview = QLabel()
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.fs_px('MICRO')}px;")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(9)
        lay.addWidget(QLabel("算例名称"))
        lay.addWidget(self.edit_name)
        lay.addWidget(QLabel("模板"))
        lay.addWidget(self.cmb_tpl)
        lay.addWidget(QLabel("位置"))
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.edit_dir, 1)
        row.addWidget(self.btn_dir)
        lay.addLayout(row)
        lay.addWidget(self.lbl_preview)
        lay.addSpacing(4)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_ok = QPushButton("创建")
        self.btn_ok.setDefault(True)
        for b in (self.btn_cancel, self.btn_ok):
            b.setMinimumWidth(76)
            btns.addWidget(b)
        lay.addLayout(btns)

        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self._on_ok)
        self.btn_dir.clicked.connect(self._pick_dir)
        self.edit_name.textChanged.connect(self._sync_preview)
        self.edit_dir.textChanged.connect(self._sync_preview)
        self._sync_preview()

    # ---- 行为 ----

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择存放位置", self.edit_dir.text())
        if d:
            self.edit_dir.setText(d)

    def target_dir(self):
        return os.path.join(self.edit_dir.text().strip() or self._base,
                            safe_dirname(self.edit_name.text()))

    def _sync_preview(self):
        name = self.edit_name.text().strip()
        tgt = self.target_dir()
        tip = f"创建后将写入 {tgt}"
        if not name:
            tip = "请填写算例名称"
        elif os.path.isdir(tgt) and os.listdir(tgt):
            tip += "（目录已存在且非空，会覆盖其中的 case.json）"
        elif os.path.isdir(tgt):
            tip += "（目录已存在，复用）"
        self.lbl_preview.setText(tip)
        self.btn_ok.setEnabled(bool(name))

    def _on_ok(self):
        name = self.edit_name.text().strip()
        if not name:
            dialogs.warn(self, "名称不能为空", "请填写算例名称。")
            return
        base = self.edit_dir.text().strip()
        if not base:
            dialogs.warn(self, "请选择位置", "请选择算例存放的位置。")
            return
        if not os.path.isdir(base):
            dialogs.warn(self, "位置不存在",
                         f"目录不存在：\n{base}\n\n请选择已存在的目录，"
                         "或先创建它。")
            return
        self.accept()

    def values(self):
        key = self.cmb_tpl.currentData()
        return self.edit_name.text().strip(), key, self.target_dir()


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
        # 重建防抖：**一个**定时器反复重启，而不是每次改动都 singleShot 一个新的。
        # 用 singleShot 时连改 5 个参数会挂 5 个定时器，第一个开始重建后
        # 其余陆续到点又各起一次 → 多个构建任务并发、_pending_task 被覆盖，
        # 上一次的结果没人接：进度条卡住、视图加载到旧网格，严重时直接闪退
        # （2026-11-15 用户报"改参数时闪退"）。
        self._build_timer = QTimer(self)
        self._build_timer.setSingleShot(True)
        self._build_timer.setInterval(300)
        self._build_timer.timeout.connect(self._build)
        self._errors_in_row = 0
        self._previews = {}          # 部件 id -> PartPreview
        self._view_primed = False    # 是否已出过第一张图（决定要不要自动适配视角）
        self._build_again = False    # 重建期间又改了参数：等这次跑完再补一次
        self._pending_kind = "build"  # 当前在跑的任务类型：build / export
        self._issues_by_cid = {}     # 部件 id -> [问题码]
        self._issues = []            # 最近一次粗判结果
        # 部件剪贴板：只存 id，粘贴时走 model.duplicate（副本参数独立、同父级）
        self._clip_id = None
        self._display_mode = "surface"      # 与「显示」区的下拉保持一致
        self._sec_clip = None               # 截面设置剪贴板（复制/粘贴用）

        self._build_ui(enable_3d)
        self._wire()
        self._bootstrap()
        # 拖放打开：case.json 直接开，.vsp3 走反解导入
        self.setAcceptDrops(True)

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
        # 四栏布局的最小宽度：功能栏 66 + 部件树 200 + 中间视口 400 + 功能区 340
        # + 分栏把手与边距，低于此值中间视口会被挤到没有可用画面。
        w = max(w, 1140)
        h = max(h, 660)
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2,
                  avail.y() + (avail.height() - h) // 2)

    def _build_ui(self, enable_3d):
        self._build_menu()
        self._build_toolbar()

        # 四栏：功能栏｜部件树｜整机 + 部件预览｜功能区
        # 功能栏与树同属"左"，但功能栏常驻且固定宽，所以放进同一个容器里，
        # 拖动分栏把手时只伸缩树，不会把功能栏挤没。
        split = QSplitter(Qt.Horizontal)
        split.addWidget(self._build_left())
        split.addWidget(self._build_center(enable_3d))
        split.addWidget(self._build_right())
        split.setSizes([300, 780, 360])
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setCollapsible(0, False)
        split.setCollapsible(2, False)
        self.setCentralWidget(split)

        self.status = self.statusBar()
        self.lbl_status = QLabel("就绪")
        self.lbl_rev = QLabel("revision —")
        self.lbl_rev.setStyleSheet(f"color:{theme.TEXT_DIM}")
        self.status.addWidget(self.lbl_status, 1)
        self.status.addPermanentWidget(self.lbl_rev)

    def _build_menu(self):
        mb = self.menuBar()
        m = mb.addMenu("文件(&F)")
        self.act_new = QAction("新建算例…", self, shortcut=QKeySequence.New)
        self.act_open = QAction("打开算例…", self, shortcut=QKeySequence.Open)
        self.act_save = QAction("保存", self, shortcut=QKeySequence.Save)
        self.act_saveas = QAction("另存为…", self, shortcut=QKeySequence.SaveAs)
        self.act_import_vsp = QAction("导入 OpenVSP 工程（.vsp3）…", self)
        self.act_import_vsp.setStatusTip("读取 .vsp3 并反解为参数模型（可再编辑）")
        self.act_export_vsp = QAction("导出 OpenVSP 工程（.vsp3）…", self,
                                      shortcut="Ctrl+E")
        self.act_export_vsp.setStatusTip(
            "按当前参数重建整机并写成 .vsp3（派生物，可在 OpenVSP 内打开）")
        self.act_quit = QAction("退出", self, shortcut=QKeySequence.Quit)
        # 清空模型（2026-11-22）：删全部部件、保留算例，可撤销
        self.act_clear_model = QAction("清空模型", self)
        self.act_clear_model.setStatusTip(
            "删除当前算例里的全部部件（算例名称与路径保留，可撤销）")
        self.act_clear_model.triggered.connect(lambda: self._clear_model())
        for a in (self.act_new, self.act_open):
            m.addAction(a)
        # 最近打开：条目在 aboutToShow 时重建，避免启动时读一堆失效路径
        self.menu_recent = m.addMenu("最近打开")
        self.menu_recent.aboutToShow.connect(self._rebuild_recent_menu)
        m.addSeparator()
        for a in (self.act_save, self.act_saveas):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_import_vsp)
        m.addAction(self.act_export_vsp)
        m.addSeparator()
        m.addAction(self.act_clear_model)
        m.addSeparator()
        m.addAction(self.act_quit)
        self._rebuild_recent_menu()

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
        # 预览显示（2026-11-07）：显示模式 / 部件边界线 / 部件名称标注
        self.act_edges = QAction("显示部件边界线", self, checkable=True)
        self.act_labels = QAction("显示部件名称", self, checkable=True)
        self.act_surface = QAction("实体曲面", self, checkable=True, checked=True)
        self.act_wire = QAction("线框", self, checkable=True)
        self._disp_group = QActionGroup(self)
        self._disp_group.setExclusive(True)
        for a in (self.act_surface, self.act_wire):
            a.setCheckable(True)
            self._disp_group.addAction(a)
        for a in (self.act_fit, self.act_shot):
            m3.addAction(a)
        m3.addSeparator()
        m_disp = m3.addMenu("显示模式")
        m_disp.addAction(self.act_surface)
        m_disp.addAction(self.act_wire)
        m3.addAction(self.act_edges)
        m3.addAction(self.act_labels)
        m3.addSeparator()
        m3.addAction(self.act_grid)
        m3.addAction(self.act_axes)
        m3.addSeparator()
        m_theme = m3.addMenu("界面主题")
        self.act_theme_dark = QAction("深色", self, checkable=True)
        self.act_theme_light = QAction("浅色", self, checkable=True)
        self._theme_group = QActionGroup(self)
        self._theme_group.setExclusive(True)
        for a in (self.act_theme_dark, self.act_theme_light):
            a.setCheckable(True)
            self._theme_group.addAction(a)
            m_theme.addAction(a)
        self.act_theme_dark.setChecked(theme.is_dark())
        self.act_theme_light.setChecked(not theme.is_dark())
        self.act_theme_dark.triggered.connect(lambda: self._switch_theme("dark"))
        self.act_theme_light.triggered.connect(lambda: self._switch_theme("light"))
        self.act_band = QAction("显示部件预览带", self, checkable=True, checked=True)
        self.act_band.toggled.connect(self._toggle_band)
        m3.addAction(self.act_band)

        m4 = mb.addMenu("帮助(&H)")
        self.act_about = QAction("关于 FlyUI Studio", self)
        self.act_cmds = QAction("命令清单（调试）", self)
        m4.addAction(self.act_about)
        m4.addAction(self.act_cmds)

    def _populate_add_menu(self, menu):
        """往菜单里填「添加某类部件」。

        **只写名称**（2026-11-22 用户要求）：原来每项后面挂着"· 已用 N 个"
        再加一列说明，菜单被撑得又宽又乱，扫一眼反而找不到要加的那一项。
        说明仍留在 tooltip 与状态栏里（鼠标停留即可看到），菜单本身只做
        "挑一个名字"这一件事，也不再追加底部那句"数量不限…"的注解。
        数量不设上限：菜单项永远可点。
        """
        menu.clear()
        res = self.engine.call("model.modules")
        if not res["ok"]:
            return
        for r in res["result"]["roles"]:
            role, label = r["role"], r["label"]
            hint = ADD_HINTS.get(role, "")
            act = QAction(label, menu)
            act.setToolTip(hint)
            act.setStatusTip(hint)
            act.triggered.connect(lambda _=False, rl=role: self._add_component(rl))
            menu.addAction(act)

    def _build_toolbar(self):
        tb = QToolBar("主工具栏")
        tb.setIconSize(QSize(16, 16))
        tb.setMovable(False)
        self.addToolBar(tb)
        # 文件类按钮：**文案不带省略号**（2026-11-22 用户要求）。
        # 菜单里仍保留「…」（Windows 惯例，表示点下去会弹对话框）；
        # 工具栏用 iconText 区分——QToolButton 显示 action 时取的是 iconText。
        for _act, _short in ((self.act_new, "新建算例"),
                             (self.act_open, "打开算例"),
                             (self.act_save, "保存"),
                             (self.act_saveas, "另存为")):
            _act.setIconText(_short)
            tb.addAction(_act)
        # 导出：菜单里那句话太长（"导出 OpenVSP 工程（.vsp3）…"），
        # 挂到工具栏上会把后面的重建/视图全推走。工具栏用短文案，
        # 菜单里仍保留完整说法（那里有空间，也要说清楚格式）。
        self.btn_export = QToolButton()
        self.btn_export.setText("导出")
        self.btn_export.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.btn_export.setToolTip("按当前参数重建整机并导出为 OpenVSP 工程（.vsp3）")
        self.btn_export.clicked.connect(self._export_vsp3)
        tb.addWidget(self.btn_export)

        # 清空模型（2026-11-22 用户要求）：只删部件，算例名与路径保留，可撤销
        self.btn_clear = QToolButton()
        self.btn_clear.setText("清空模型")
        self.btn_clear.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.btn_clear.setToolTip("删除当前算例里的全部部件（算例本身保留，可撤销）")
        self.btn_clear.clicked.connect(lambda: self._clear_model())
        tb.addWidget(self.btn_clear)
        tb.addSeparator()
        tb.addAction(self.act_build)
        tb.addSeparator()

        # 撤销/重做：原来在左侧图标轨上。功能栏改成"功能切换"后这里补两个
        # 纯图标按钮——菜单里的 QAction 文字会变成"撤销：改翼展"，
        # 挂到工具栏上会随操作忽宽忽窄，把后面所有东西推来推去。
        self.btn_undo = QToolButton()
        self.btn_undo.setToolTip("撤销（Ctrl+Z）")
        self.btn_undo.setFixedSize(28, 26)
        self.btn_undo.clicked.connect(self._undo)
        self.btn_redo = QToolButton()
        self.btn_redo.setToolTip("重做（Ctrl+Y）")
        self.btn_redo.setFixedSize(28, 26)
        self.btn_redo.clicked.connect(self._redo)
        for b, name in ((self.btn_undo, "undo"), (self.btn_redo, "redo")):
            # 全局 QToolButton 带 padding: 5px 9px，26 px 宽的按钮扣掉边距
            # 只剩 8 px 画 18 px 的图标，结果是两个"空方块"。
            # 这里显式清掉内边距（内联样式，切主题不受影响）。
            b.setStyleSheet("QToolButton{border:none;padding:0;background:transparent;}")
            b.setIcon(icons.icon(name, theme.TEXT_DIM, 18))
            b.setIconSize(QSize(18, 18))
            tb.addWidget(b)
        tb.addSeparator()

        tb.addWidget(QLabel(" 视图 "))
        self.cmb_view = NoWheelComboBox()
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

        # 主题切换：两个互斥分段按钮，放工具栏最右侧——它是全局外观，
        # 不参与建模操作，不该占据中间位置。
        self.btn_dark = QPushButton("深色")
        self.btn_light = QPushButton("浅色")
        for b, name in ((self.btn_dark, "dark"), (self.btn_light, "light")):
            b.setObjectName("themeSeg")
            b.setCheckable(True)
            b.setFixedWidth(48)
            b.setToolTip("切换深色 / 浅色主题（立即生效，不影响模型与视角）")
            b.clicked.connect(lambda _=False, n=name: self._switch_theme(n))
            tb.addWidget(b)
        self._sync_theme_buttons()

        self.progress = QProgressBar()
        self.progress.setFixedWidth(180)
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        tb.addWidget(self.progress)

    def _build_left(self):
        """左侧 = 功能栏 + 部件树。

        功能栏在最左（66 px，六项互斥），部件树紧挨着它。
        部件树是常驻的——它是选中部件的唯一入口，不该折叠进某个功能后面；
        功能栏切换的只是**最右侧**功能区显示哪一页，与树无关。
        """
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self.rail = FunctionRail(current="params")
        row.addWidget(self.rail)

        w = QWidget(objectName="Sidebar")
        w.setMinimumWidth(200)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 6, 8)
        lay.setSpacing(6)

        # 部件树与「显示」区放进**可上下拖动的分栏**（2026-11-18 用户要求）：
        # 左栏只有 218 px，部件一多，树就把下面的显示区挤扁——"网格密度"那行字
        # 直接被裁掉一半。现在用户自己拖分配比例，也能把任一块收起来。
        self.side_split = QSplitter(Qt.Vertical)
        self.side_split.setObjectName("SideSplit")
        self.side_split.setChildrenCollapsible(False)

        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(6)
        tl.addWidget(SectionTitle("部件树"))

        # 「添加部件」：一个按钮 + 下拉菜单。
        # 放在部件树正上方而不是工具栏——添加的对象就在下面这棵树里，
        # 操作位置和结果位置重合，不用来回看两处。
        self.btn_add = QToolButton()
        self.btn_add.setText("＋ 添加部件")
        self.btn_add.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.btn_add.setPopupMode(QToolButton.InstantPopup)
        self.btn_add.setObjectName("addPart")
        self.btn_add.setMinimumHeight(30)
        self.btn_add.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.menu_add = QMenu(self.btn_add)
        self.btn_add.setMenu(self.menu_add)
        self.menu_add.aboutToShow.connect(lambda: self._populate_add_menu(self.menu_add))
        tl.addWidget(self.btn_add)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["部件", "状态"])
        self.tree.setColumnWidth(0, 130)
        # 状态列吃掉剩余宽度：侧栏拖窄时先压缩"机身/平尾"这类角色名，
        # 而不是把"⚠ 力臂过长"截成半句——那才是真正要读的信息。
        self.tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setToolTip("双击把部件钉到下方预览带；右键可放大到独立窗口")
        # 关掉横向滚动条（2026-11-18）：两列本来就是"名称 + 状态"，宽度写死会
        # 撑出一条横条，白占一行高度还显得界面毛糙；超长名字按省略号处理。
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree.setTextElideMode(Qt.ElideRight)
        self.tree.setMinimumHeight(120)
        tl.addWidget(self.tree, 1)

        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)
        bl.addWidget(SectionTitle("显示"))

        self.lst_visible = QTreeWidget()
        self.lst_visible.setHeaderLabels(["部件", "可见"])
        # 列 0 吃掉剩余宽度，列 1 固定：勾选框正好落在「可见」列头下面。
        # 勾选框放在第 0 列会出现"部件"列头下挂复选框、名字挤到第二列的错位。
        self.lst_visible.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.lst_visible.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.lst_visible.setColumnWidth(1, 56)
        # 可伸缩（原来写死 maximumHeight=160）：分栏拖大时这张表跟着长，
        # 只有一两个部件时也不会白占一块空白。
        self.lst_visible.setMinimumHeight(60)
        self.lst_visible.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lst_visible.setTextElideMode(Qt.ElideRight)
        bl.addWidget(self.lst_visible, 1)

        # ---- 显示控制（2026-11-08 用户要求放在部件树下方）----
        # 2026-11-18 用户改了两处：①显示模式改成**并排勾选**（不用下拉，少一次点击、
        # 一眼能看出当前是哪个）；②控件区不再挤成一行——左栏只有 218 px，
        # 标题 + 控件再加固定 56 px 缩进必然压字，现在标题放左边、控件放右边，
        # 复选框改用 FlowLayout 自动换行。
        box = QWidget()
        bl2 = QVBoxLayout(box)
        bl2.setContentsMargins(0, 2, 0, 0)
        bl2.setSpacing(5)

        row1 = QHBoxLayout()
        row1.setSpacing(5)
        cap1 = QLabel("显示模式")
        cap1.setFixedWidth(52)
        row1.addWidget(cap1)
        grp = QButtonGroup(w)
        grp.setExclusive(True)
        self.btn_surface = QPushButton("实体")
        self.btn_wire = QPushButton("线框")
        for b, tip in ((self.btn_surface, "实体曲面（默认）"),
                       (self.btn_wire, "线框：只看面片，方便检查网格")):
            b.setObjectName("segBtn")
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setMinimumHeight(24)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            grp.addButton(b)
            row1.addWidget(b, 1)
        self.btn_surface.setChecked(True)
        self.btn_disp_group = grp
        bl2.addLayout(row1)

        # 复选框用流式布局：218 px 下正好一行，侧栏拖窄时自动换行而不是被裁掉
        flow = FlowLayout(hspacing=10, vspacing=3)
        self.chk_edges = QCheckBox("部件边界线")
        self.chk_edges.setToolTip("显示部件特征边（线框模式下自动不叠）")
        self.chk_labels = QCheckBox("部件名称")
        self.chk_labels.setToolTip("在部件上方标注名称")
        flow.addWidget(self.chk_edges)
        flow.addWidget(self.chk_labels)
        bl2.addLayout(flow)

        # 「网格密度 高精度」这一行已删除（2026-11-22 用户要求）：三档早就取消、
        # 预览固定高密度，这行字既不能点也不会变，纯占地方。
        # 密度口径写在预览带「适配」按钮的 tooltip 与依赖包说明里。

        bl.addWidget(box)

        self.side_split.addWidget(top)
        self.side_split.addWidget(bottom)
        # 默认 3:2：树占大头，显示区够放三行控件
        self.side_split.setStretchFactor(0, 3)
        self.side_split.setStretchFactor(1, 2)
        self.side_split.setSizes([420, 280])
        lay.addWidget(self.side_split, 1)

        row.addWidget(w, 1)
        return holder

    def _build_center(self, enable_3d):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(0)

        # 上下分栏：上面整机、下面部件。原来部件预览是独立弹窗，
        # 开两个以上就把桌面铺满了，而且改参数要在两个窗口之间来回看。
        self.center_split = QSplitter(Qt.Vertical)
        self.viewport = MeshViewport(enable=enable_3d)
        self.preview_band = PartPreviewBand(enable_3d=enable_3d)
        self.preview_band.btn_float.clicked.connect(
            lambda: self._open_preview(self.preview_band.current_id()))
        self.center_split.addWidget(self.viewport)
        self.center_split.addWidget(self.preview_band)
        self.center_split.setChildrenCollapsible(False)
        self.center_split.setStretchFactor(0, 3)
        self.center_split.setStretchFactor(1, 1)
        self.center_split.setSizes([520, 260])
        lay.addWidget(self.center_split)
        return w

    def _build_right(self):
        """右侧 = 功能区。**同一时刻只显示一个功能**。

        原来是"参数面板 + 数据面板"上下叠在一个分栏里，两个功能同时在抢
        垂直空间（250 + 300 的最小高度），1366×768 的笔记本上必然互相挤压。
        现在改成 QStackedWidget：一页一个功能，标题与左侧功能栏一一对应。

        页面对象名都叫 FuncPage，底色跟着 RightBar 走（BG1），
        否则 `* { background: BG0 }` 会让每页比侧栏深一档，切换时整栏忽明忽暗。
        """
        w = QWidget(objectName="RightBar")
        w.setMinimumWidth(340)

        self.params = ParamPanel()
        self.params.setObjectName("FuncPage")
        self.data = DataPanel()
        self.data.setObjectName("FuncPage")
        self.library = LibraryPanel()
        self.library.setObjectName("FuncPage")
        self.export_page = ExportPanel()
        self.export_page.setObjectName("FuncPage")

        self.stack = QStackedWidget()
        self.stack.setObjectName("FuncStack")
        self.pages = {}
        for key, page in (
            ("model", self.library),
            ("params", self.params),
            ("render", PlaceholderPanel(
                "渲染",
                "视图预设、配色、网格与出图。当前通过「视图」菜单和顶部工具栏操作。",
                ("视图预设与相机书签", "配色与材质预览",
                 "网格 / 坐标轴 / 剖切开关", "截图与批量出图"))),
            ("export", self.export_page),
            ("report", self.data),
            ("ai", PlaceholderPanel(
                "AI",
                "用自然语言下达建模指令。本轮只留接口（NlPort），不做实现。",
                ("指令解析与消歧", "指令 → 命令映射",
                 "多轮修改与撤销", "结果复核与差异说明"))),
        ):
            self.stack.addWidget(page)
            self.pages[key] = page

        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.stack)
        return w

    # ---------------------------------------------------------------- 接线

    def _wire(self):
        self.act_new.triggered.connect(self._new_case)
        self.act_open.triggered.connect(lambda: self._open_case())
        self.act_save.triggered.connect(lambda: self._save_case(False))
        self.act_saveas.triggered.connect(lambda: self._save_case(True))
        self.act_import_vsp.triggered.connect(lambda: self._import_vsp3())
        self.act_export_vsp.triggered.connect(self._export_vsp3)
        self.act_quit.triggered.connect(self.close)
        self.act_build.triggered.connect(self._build)
        self.act_del.triggered.connect(self._delete_selected)
        self.act_fit.triggered.connect(lambda: self.viewport.reset_camera())
        self.act_shot.triggered.connect(self._screenshot)
        self.act_grid.toggled.connect(lambda v: self.viewport.set_grid(v))
        self.act_axes.toggled.connect(lambda v: self.viewport.set_axes(v))
        self.act_edges.toggled.connect(lambda v: self.viewport.set_edges_visible(v))
        self.act_labels.toggled.connect(lambda v: self.viewport.set_labels_visible(v))
        # 「视图」菜单与下方分段按钮保持同步：两处都是"设成哪个模式"，
        # 按钮的 toggled 会走 _on_display_mode，菜单只负责按下按钮
        self.act_surface.triggered.connect(lambda: self.btn_surface.setChecked(True))
        self.act_wire.triggered.connect(lambda: self.btn_wire.setChecked(True))
        # 视口里点选部件 → 树上跟着选中（双向联动：树→视口是底色高亮）
        self.viewport.partPicked.connect(self._on_part_picked)
        # 显示区控件（树下方）——与「视图」菜单里的同名动作保持同步
        self.btn_surface.toggled.connect(
            lambda on: on and self._on_display_mode("surface"))
        self.btn_wire.toggled.connect(
            lambda on: on and self._on_display_mode("wireframe"))
        self.chk_edges.toggled.connect(self._on_edges_toggled)
        self.chk_labels.toggled.connect(self._on_labels_toggled)
        self.act_about.triggered.connect(self._about)
        self.act_cmds.triggered.connect(self._show_commands)
        self.act_undo.triggered.connect(self._undo)
        self.act_redo.triggered.connect(self._redo)
        self.act_dup.triggered.connect(self._duplicate_selected)

        self.cmb_view.currentIndexChanged.connect(
            lambda i: self.viewport.set_view(self.cmb_view.itemData(i)))
        self.btn_clip.toggled.connect(self._toggle_clip)

        self.tree.currentItemChanged.connect(self._on_tree_select)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self._pin_preview(self._cid_of(it)))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        # Ctrl+C / Ctrl+V 复制粘贴部件。焦点在输入框里时让输入框自己处理文本复制，
        # 否则在参数框里按 Ctrl+C 会把整个部件复制走，用户会以为复制失效。
        for seq, slot in ((QKeySequence.Copy, self._copy_shortcut),
                          (QKeySequence.Paste, self._paste_shortcut)):
            sc = QShortcut(seq, self)
            sc.activated.connect(slot)
        self.lst_visible.itemChanged.connect(self._on_visible_toggle)
        self.params.paramChanged.connect(self._on_param_changed)
        # 质量属性录入在「报告」页里（2026-11-07 从参数面板搬过去）
        self.data.mass_panel.massChanged.connect(self._on_mass_changed)
        self.params.sectionCommand.connect(self._on_section_command)
        # 截面编辑区切了截面 → 3D 里高亮它；拖动高亮环 → 改位置占比
        self.params.sectionFocus.connect(self._on_section_focus)
        self.viewport.sectionDragged.connect(self._on_section_dragged)
        self.data.issueActivated.connect(self._goto_component)
        self.bridge.event.connect(self._on_event)
        self.viewport.failed.connect(lambda m: self._status(m, theme.ERR))
        # QAction 的 checked 初值不会触发 toggled（Qt 只在状态"变化"时发信号），
        # 所以「显示坐标轴」菜单是勾着的、场景里却一根轴都没有（2026-11-08 实测）。
        # 必须等事件循环起来后主动应用一次。
        QTimer.singleShot(0, self._apply_view_toggles)
        self.rail.changed.connect(self._on_function)
        self.library.askLoadModel.connect(self._lib_load_model)
        self.library.askAddModel.connect(self._lib_add_model)
        self.library.askRemoveModel.connect(self._lib_remove_model)
        self.library.askOpenDir.connect(self._open_model_dir)
        self.library.askLoadModel.connect(self._lib_load_model)
        self.export_page.exportVsp3.connect(lambda: self._export_vsp3())
        self.export_page.exportStl.connect(self._export_stl)
        self.export_page.exportViews.connect(self._export_views)
        self.export_page.exportParams.connect(self._export_params)
        self._set_function(self.rail.current())

    # ---------------------------------------------------------------- 截面高亮

    def _sync_section_highlight(self, comp=None):
        """按当前部件/当前截面刷新 3D 高亮环。

        机身切"沿轴线的站位"，翼面切"沿展向的站"——两者几何口径不同，但用户
        的心理模型是同一个："我点的这一截面，在 3D 里是哪一圈"。所以两种部件
        都要画，不能像以前那样只画机身（2026-11-16 用户反馈：选机翼截面没反应）。
        只在参数功能区可见时显示——切到报告页还挂着一圈线会莫名其妙。
        """
        ed = getattr(self.params, "_sec_editor", None)
        role = (comp or {}).get("role")
        if (comp is None or role not in ("fuselage", "main_wing", "htail", "vtail")
                or ed is None or not ed.isVisible()
                or self.current_function() != "params"):
            self.viewport.clear_section()
            return
        params = comp.get("params") or {}
        if role != "fuselage":
            # 翼面：第 index 段（1 起）的梢部站位 = 前几段展长之和
            self.viewport.show_wing_section(comp["name"], max(1, int(ed._index)), params)
            if not getattr(self.viewport, "_section_from_mesh", False):
                self._status("该部件网格未加载，翼面截面轮廓暂时无法显示", theme.WARN)
            return
        index = max(0, ed._index - 1)
        length = float(params.get("length", 8.5) or 8.5)
        n = max(1, int(params.get("sec_count", 1) or 1))
        prev = float(params.get("sec%d_xloc" % index, 0.0) or 0.0) if index >= 1 else 0.0
        nxt = float(params.get("sec%d_xloc" % (index + 2), 1.0) or 1.0) \
            if index + 1 < n else 1.0
        # 留 2% 的间距，避免拖到与相邻截面重合（机身会自交）
        lo, hi = min(prev + 0.02, nxt - 0.02), max(prev + 0.02, nxt - 0.02)
        self.viewport.show_section(comp["name"], index, length, params,
                                   limits=(lo * length, hi * length))
        # 轮廓来源要如实说明：拿不到该部件网格时只能按参数画示意，
        # 用户不该以为那圈线和真实截面一样准
        if not getattr(self.viewport, "_section_from_mesh", False):
            self._status("该部件网格未加载，截面轮廓为参数示意（非真实切片）",
                         theme.WARN)

    def _on_section_focus(self, cid, index):
        state = self.call_state() or {"components": []}
        comp = next((c for c in state["components"] if c["id"] == cid), None)
        self._sync_section_highlight(comp)

    def _on_section_dragged(self, name, index, xloc):
        """拖动截面环松手 → 改位置占比并重建。"""
        cid = self._current_cid()
        if not cid:
            return
        key = "sec%d_xloc" % (index + 1)
        self._on_param_changed(cid, key, round(float(xloc), 4))

    # ---------------------------------------------------------------- 功能区

    def _on_function(self, key):
        """功能栏点击 → 右栏整页替换。

        只有一页是可见的：`QStackedWidget` 天然保证这点，
        不需要手动 hide/show（手动做的话切回来时尺寸会算错一次）。
        """
        self._set_function(key)
        label = next((f[2] for f in FUNCTIONS if f[0] == key), key)
        # 模型库的状态栏留给"该怎么做"的引导（没有素材目录时要指路），
        # 不能被"功能区：模型"这句覆盖掉
        if key != "model":
            self._status(f"功能区：{label}", theme.ACCENT)

    def _set_function(self, key):
        page = self.pages.get(key)
        if page is None:
            return
        self.stack.setCurrentWidget(page)
        self._function = key
        # 按钮状态始终跟页面走（emit=False 防回环）：这样从代码里切页
        # （快捷键、未来从 AI 区跳转）也不会出现"页面换了、左边还亮着上一项"。
        self.rail.set_current(key, emit=False)
        # 参数页是"读当前选中部件"的，切回来时算例可能已经变了，补一次刷新
        if key == "params":
            self._refresh_params()
        elif key == "model":
            # 模型库：进页面才扫。扫描只读 stat，但仍不该在启动时无谓地读盘
            self._refresh_models()
        elif key == "export":
            self._refresh_export_state()
        else:
            # 截面高亮只在参数页有意义
            self.viewport.clear_section()

    def current_function(self):
        return getattr(self, "_function", None)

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
        # 顺序有讲究：`model.setQuality` 是"需要已打开算例"的命令（内部走 _ensure_ctx），
        # 放在 _restore_startup 之前会直接弹「尚未打开算例」——2026-11-16 实测就是这个
        # 顺序写错，导致一启动就报错。必须先有算例，再写密度配置。
        self._restore_startup()
        self._apply_quality()

    def _restore_startup(self):
        """启动 = 空白画布（2026-11-14 用户定）。

        之前做过"接着上次状态"（草稿 + 最近算例 + 上次机型），用户明确改成：
        **每次打开都是空白画布，不保存就清空**。所以这里不再读任何会话记录，
        顺手把旧版本留下的草稿文件删掉，免得它继续躺在磁盘上误导人。

        空白画布 = 0 个部件的算例：用户在「模型库」里挑一个机型载入，
        或者在部件树点「＋ 添加部件」自己搭。
        """
        self._wipe_session_draft()
        self._new_case(silent=True, template="blank", name="未命名算例")
        # 2026-11-16 用户定：**没打开算例时默认落在模型库**。
        # 空白画布上什么也没有，用户第一个动作必然是"挑一个机型"，把模型库
        # 直接摆在面前，比让他先去左栏找"模型"少一步。
        self._set_function("model")
        return False

    def _wipe_session_draft(self):
        """删掉旧版会话草稿（不再使用；留着只会让人以为"还能恢复"）。"""
        try:
            from infra import session as session_mod
            session_mod.clear_draft()
        except Exception:               # noqa: BLE001
            pass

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
        if hasattr(self, "btn_undo"):
            self.btn_undo.setEnabled(self.act_undo.isEnabled())
            self.btn_redo.setEnabled(self.act_redo.isEnabled())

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
        # 成功一次就把连击计数清零：以前这个计数只加不减，
        # 累计 3 次错误之后本次运行再也不弹窗，用户看到的只是状态栏一行字
        # （表现为"点了没反应"）。
        self._errors_in_row = 0
        return res["result"]

    def _show_error(self, e):
        """错误提示：先落日志与状态栏，再弹窗。

        连续同类错误不叠加弹窗（避免批量操作刷屏）。判"连续"用时间窗：
        距上次错误超过 5 秒就重新计数——只按次数累加的话，
        累计 3 次之后本次运行再也不弹窗，用户只能从状态栏猜发生了什么。
        """
        now = time.time()
        if now - getattr(self, "_last_error_at", 0.0) > 5.0:
            self._errors_in_row = 0
        self._last_error_at = now
        self._errors_in_row += 1
        self.data.append_log("error", f"{e['code']} {e['message']}")
        self._status(f"{e['message']}", theme.ERR)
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
        # 标准按钮的文字来自 Qt 翻译文件，本机 runtime 里被裁掉了 →
        # 会显示成英文「OK」。这里显式给中文（2026-11-14）。
        msg.setStandardButtons(QMessageBox.Ok)
        msg.button(QMessageBox.Ok).setText("知道了")
        msg.exec()

    def _status(self, text, color=None):
        self.lbl_status.setText(text)
        self.lbl_status.setStyleSheet(f"color:{color}" if color else "")

    # ---------------------------------------------------------------- 算例

    # ---- 目录与最近项目（FR-PRJ-03）----

    @staticmethod
    def _settings():
        return QSettings(SETTINGS_ORG, SETTINGS_APP)

    def _last_dir(self):
        d = self._settings().value(LAST_DIR_KEY, "")
        if d and os.path.isdir(d):
            return d
        home = os.path.expanduser("~")
        for sub in ("Documents", "Desktop"):
            cand = os.path.join(home, sub)
            if os.path.isdir(cand):
                return cand
        return home

    def _remember_dir(self, path):
        """记住本次用过的目录，下次对话框从这里开始。"""
        if not path:
            return
        d = path if os.path.isdir(path) else os.path.dirname(path)
        if d:
            self._settings().setValue(LAST_DIR_KEY, d)

    @staticmethod
    def _case_path_of(path):
        """目录 → <dir>/case.json；文件原样返回。"""
        return os.path.join(path, CASE_FILE_NAME) if os.path.isdir(path) else path

    def _recent_paths(self):
        raw = self._settings().value(RECENT_KEY, [])
        if isinstance(raw, str):            # 单条时 QSettings 会退化成 str
            raw = [raw]
        return [p for p in (raw or []) if p][:RECENT_MAX]

    def _push_recent(self, path):
        fp = self._case_path_of(path)
        items = [p for p in self._recent_paths()
                 if os.path.normcase(p) != os.path.normcase(fp)]
        items.insert(0, fp)
        self._settings().setValue(RECENT_KEY, items[:RECENT_MAX])
        self._rebuild_recent_menu()

    def _clear_recent(self):
        self._settings().setValue(RECENT_KEY, [])
        self._rebuild_recent_menu()

    # ---- 上次选中的模型（会话恢复用）----

    def _set_last_model(self, tid):
        self._settings().setValue(LAST_MODEL_KEY, tid or "")

    def _last_model(self):
        return self._settings().value(LAST_MODEL_KEY, "") or ""

    def _rebuild_recent_menu(self):
        menu = getattr(self, "menu_recent", None)
        if menu is None:
            return
        menu.clear()
        items = self._recent_paths()
        if not items:
            empty = menu.addAction("（暂无）")
            empty.setEnabled(False)
            return
        for fp in items:
            case_dir = os.path.dirname(fp)
            label = f"{os.path.basename(case_dir) or case_dir}   ·   {fp}"
            act = QAction(label, self)
            act.setToolTip(fp)
            if not os.path.isfile(fp):
                # 路径失效不静默：条目保留但标明缺失，点开给明确提示（FR-PRJ-03）
                act.setText(label + "   （文件缺失）")
                act.setEnabled(False)
            else:
                act.triggered.connect(lambda _=False, p=fp: self._open_case(p))
            menu.addAction(act)
        menu.addSeparator()
        clr = menu.addAction("清除列表")
        clr.triggered.connect(self._clear_recent)

    # ---- 未保存判定 ----

    def _is_dirty(self):
        """与磁盘不一致（没存过 / 存过又改了）。标题里的"未保存"用它。"""
        case = self.engine.case
        return bool(case is not None and case.revision != case.saved_revision)

    def _has_edits(self):
        """用户自己改过没有（相对载入/打开/保存那一刻）。

        这是"要不要问保存"的唯一口径：载入一架模型但一个参数都没动，
        换下一个机型时不该被问——载入不是修改（2026-11-14 用户反馈）。
        """
        case = self.engine.case
        if case is None:
            return False
        marker = getattr(case, "edited_since_baseline", None)
        if callable(marker):
            return bool(marker())
        base = getattr(case, "baseline_revision", -1)
        if base < 0:
            base = case.saved_revision
        return case.revision != base

    def _mark_baseline(self):
        """把"现在"记成清洁基线：新建 / 打开 / 载入 / 保存成功后调用。"""
        case = self.engine.case
        if case is None:
            return
        if hasattr(case, "mark_baseline"):
            case.mark_baseline()
        else:
            case.baseline_revision = case.revision
        self._update_title()

    def _has_unsaved_work(self):
        """有没有"值得拦一下"的未保存内容。

        空白画布（一个部件都没有）不算：用户刚打开、还没动手，
        关窗口不该先被问"要不要保存"（2026-11-14 启动改空白画布后补的）。
        """
        case = self.engine.case
        return bool(case is not None and case.components and self._has_edits())

    def _update_title(self):
        """标题栏 = 算例名 + 未保存标记 + 目录。

        以前标题是写死的产品名，"*"与路径都没有：同时开两个算例、或者
        改完参数忘了存，用户没有任何视觉依据。
        """
        case = self.engine.case
        if case is None:
            self.setWindowTitle("FlyUI Studio · 飞行器构型设计工作台")
            return
        # "*" 表示"改过还没存"，不是"没落盘"——没落盘在下面的〔未保存〕里已经写了。
        star = " *" if self._has_edits() else ""
        where = case.source_path or "未保存"
        self.setWindowTitle(f"{case.name}{star} — FlyUI Studio〔{where}〕")

    def _confirm_discard(self):
        """切换算例前问一次；返回 False = 用户取消，调用方必须原路返回。"""
        if not self._has_unsaved_work():
            return True
        r = dialogs.ask_save(
            self, "尚未保存",
            f"算例「{self.engine.case.name}」有未保存的修改，是否保存？",
            "选「不保存」＝丢弃这些修改，之后无法找回。")
        if r == "cancel":
            return False
        if r == "save":
            return self._save_case(False) is not False
        return True

    # ---- 新建 / 打开 / 保存 ----

    def _new_case(self, silent=False, template="ga", name=None, path=None):
        # silent=True 是"程序自己起一个算例"（启动、验收），不弹任何窗；
        # 启动走 template="blank" → 空白画布，连默认机型都不给。
        if name is None:
            name = "空白算例" if template == "blank" else "通用飞机 方案A"
        if not silent:
            if not self._confirm_discard():
                return
            dlg = NewCaseDialog(self, base_dir=self._last_dir())
            if not dlg.exec():
                return
            name, template, path = dlg.values()
            if os.path.isdir(path) and os.listdir(path):
                if not dialogs.ask(
                        self, "目录非空",
                        f"目录已存在且不为空：\n{path}",
                        "继续会在其中写入新的 case.json"
                        "（原有同名文件被覆盖，旧文件保留为 case.json.bak）。",
                        yes_text="继续", no_text="取消", default_yes=False,
                        danger=True):
                    return
        r = self._call("case.new", {"name": name, "template": template, "path": path},
                       quiet=silent)
        if r:
            self._view_primed = False
            self._mark_baseline()      # 刚建出来 = 没改过
            if not silent:
                self._remember_dir(path)
                self._push_recent(path)
                v = r.get("vsp3") or {}
                if v.get("written"):
                    self._status(f"已新建算例：{name}（{path}，核心 .vsp3 已生成）",
                                 theme.OK)
                else:
                    self._status(f"已新建算例：{name}（{path}）— 核心 .vsp3 未生成",
                                 theme.WARN)
            self._refresh_all()
            self._build()

    def _clear_model(self, confirm=True):
        """清空模型：删掉当前算例的全部部件，算例本身保留、可撤销。

        2026-11-22 用户要求加在工具栏。和「新建算例」的区别要说清：
        这里算例名与文件路径都不动，用户还站在这份算例里。

        `confirm=False` 只给自动化用——`dialogs.ask` 在无弹窗模式下返回
        default_yes，而清空是危险动作、默认项是「取消」，否则验收点不动它。
        注意别把它直接接到 clicked/triggered 上（信号会带一个 checked=False）。
        """
        st = self.call_state() or {}
        comps = st.get("components") or []
        if not comps:
            self._status("模型已经是空的，没有可清空的部件", theme.TEXT_DIM)
            return
        if confirm and not dialogs.ask(
                self, "清空模型",
                f"将删除当前算例里的全部 {len(comps)} 个部件。",
                "算例名称与文件路径保留；清空后可以用 Ctrl+Z 撤销（50 步以内）。",
                yes_text="清空", no_text="取消", default_yes=False, danger=True):
            return
        r = self._call("model.clear")
        if r is None:
            return
        # 先立刻清视口/预览带：重建是异步的，等它回来之前那一两秒里
        # 用户还会看到旧飞机停在视口里（2026-11-22 反馈的"残留"就是它）
        self._clear_viewport_scene()
        self._refresh_all()
        self._refresh_edit_actions()
        self._status(f"已清空模型（删除 {r.get('removed', len(comps))} 个部件），"
                     "可撤销", theme.ACCENT)
        self._build()

    def _open_case(self, path=None):
        """打开算例：选 case.json（也可选 .vsp3 走反解导入）。"""
        if not self._confirm_discard():
            return
        if not path:
            start = os.path.join(self._last_dir(), CASE_FILE_NAME)
            path, _ = QFileDialog.getOpenFileName(
                self, "打开算例", start,
                "算例文件 (case.json *.json);;OpenVSP 工程 (*.vsp3);;所有文件 (*)")
            if not path:
                return
        if path.lower().endswith(".vsp3"):
            self._import_vsp3(path)
            return
        r = self._call("case.open", {"path": path})
        if not r:
            return
        self._remember_dir(path)
        self._push_recent(path)
        self._view_primed = False
        self._mark_baseline()          # 刚打开 = 没改过
        if r.get("recovered"):
            self._status("算例已从备份恢复（原文件保留为 case.json.corrupt）", theme.WARN)
        elif r.get("legacy_vsp3"):
            self._status("该算例是旧结构（核心 .vsp3 还在 CAD/ 下），建议升级为算例包",
                         theme.WARN)
            self._offer_migrate(r["legacy_vsp3"])
        elif (r.get("vsp3") or {}).get("external_change"):
            self._status("核心 .vsp3 在 FlyUI 之外被修改过，已按文件内容合并参数",
                         theme.WARN)
            self._warn_external_change(r["vsp3"])
        elif r.get("repaired"):
            self._status("已补建缺失目录：" + "、".join(r["repaired"]), theme.WARN)
        elif (r.get("vsp3") or {}).get("missing"):
            self._status("已打开算例；它还没有核心 .vsp3，下次保存时会生成", theme.WARN)
        else:
            self._status(f"已打开 {os.path.dirname(self._case_path_of(path))}", theme.OK)
        self._refresh_all()
        self._build()

    def _save_case(self, as_new):
        """保存 / 另存为。返回 True 表示已落盘（False = 用户取消或失败）。"""
        case = self.engine.case
        if case is None:
            return True
        if as_new:
            path = QFileDialog.getExistingDirectory(
                self, "另存为（选择新目录，将复制整个算例）",
                os.path.dirname(case.source_path) if case.source_path else self._last_dir())
            if not path:
                return False
            path = os.path.abspath(path)
            src = os.path.abspath(case.source_path) if case.source_path else ""
            if src and os.path.normcase(path) == os.path.normcase(src):
                dialogs.info(self, "目录相同",
                             "目标目录与当前算例目录相同，请选择另一个目录。")
                return False
            if os.path.isdir(path) and os.listdir(path):
                if not dialogs.ask(
                        self, "目标目录非空", f"{path}",
                        "该目录已有内容。继续会覆盖同名文件"
                        "（case.json 与产物）。",
                        yes_text="覆盖", no_text="取消", default_yes=False,
                        danger=True):
                    return False
            r = self._call("case.saveAs", {"path": path})
            if not r:
                return False
            self._remember_dir(path)
            self._push_recent(path)
            self._status(f"已另存为 {r['path']}（复制 {r.get('copied', 0)} 个产物）",
                         theme.OK)
            self._mark_baseline()
            self._update_title()
            return True
        path = None
        if not case.source_path:
            # 还没保存过（模型库载入的内存算例）：问**父目录**，算例目录按名称自动建，
            # 这样用户不用先自己新建一个同名文件夹。
            base = QFileDialog.getExistingDirectory(
                self, "选择算例保存位置（将新建以算例名命名的文件夹）", self._last_dir())
            if not base:
                return False
            base = os.path.abspath(base)
            path = os.path.join(base, safe_dirname(case.name))
            if os.path.isdir(path) and os.listdir(path):
                if not dialogs.ask(
                        self, "目录已存在", f"{path}",
                        "该目录已有内容。继续会覆盖同名文件"
                        "（原有 case.json 保留为 .bak）。",
                        yes_text="覆盖", no_text="取消", default_yes=False,
                        danger=True):
                    return False
        r = self._call("case.save", {"path": path} if path else {})
        if not r:
            return False
        if path:
            self._remember_dir(path)
            self._push_recent(path)
        v = r.get("vsp3") or {}
        if v.get("written"):
            self._status(f"已保存到 {r['path']}（核心 .vsp3 已写回）", theme.OK)
        elif v.get("skipped") == "unchanged":
            self._status(f"已保存到 {r['path']}（几何未变，未重写 .vsp3）", theme.OK)
        else:
            self._status(f"已保存到 {r['path']}（核心 .vsp3 未写回）", theme.WARN)
        self._mark_baseline()          # 存完 = 没改过
        self._update_title()
        return True

    # ---- 旧结构迁移与外部修改提示（FR-PRJ-12 / FR-IO-09）----

    def _offer_migrate(self, legacy_path):
        """旧结构升级：提示后迁移，绝不擅自搬用户的文件。"""
        if os.environ.get("FLYUI_NO_MODAL") == "1":
            self.data.append_log("warn", "检测到旧结构，未自动迁移（无弹窗模式）：%s"
                                 % legacy_path)
            return
        if not dialogs.ask(
                self, "旧结构算例",
                "这个算例的核心 .vsp3 还在 CAD/ 目录下（旧结构）。",
                "从 v1.5 起，核心文件与算例同名、放在算例根目录，"
                "报告与交付都以它为准。\n\n原文件会保留为 "
                "CAD\\model.vsp3.bak，不升级也能继续用旧结构。",
                yes_text="现在升级", no_text="暂不升级", default_yes=True):
            self._status("已保留旧结构（核心 .vsp3 仍在 CAD/ 下）", theme.WARN)
            return
        res = self._call("case.migrate", {})
        if res and res.get("migrated"):
            self._status("已升级为算例包：核心 .vsp3 已移到算例根目录", theme.OK)
            self._refresh_all()

    def _warn_external_change(self, state):
        if os.environ.get("FLYUI_NO_MODAL") == "1":
            return
        dialogs.info(
            self, "文件被外部修改",
            "核心 .vsp3 在 FlyUI 之外被改过（例如用 OpenVSP 编辑并保存）。",
            "参数已按文件内容重新合并：你在这个软件里显式改过的值保留，"
            "其余值跟随文件。\n\n文件：%s" % state.get("path"))

    # ---------------------------------------------------------------- 模型库

    def _refresh_models(self):
        """刷新模型库：内置机型 + 用户自定义模型。

        只列目录、不解析：反解一份 vsp3 要起内核，选中并点「载入」时才做。
        """
        from core.model.templates import user_model_dir
        r = self._call("library.templates", quiet=True)
        if r is None:
            return
        self.library.show_models((r.get("items") or []), model_dir=user_model_dir())
        for p in (r.get("problems") or []):
            self.data.append_log("warn", "模型库 %s：%s"
                                 % (p.get("file"), p.get("reason")))

    def _open_model_dir(self):
        """在资源管理器里打开自定义模型目录（不存在就先建）。"""
        from core.model.templates import user_model_dir
        d = user_model_dir()
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)          # noqa: S606
        except OSError as e:
            self._status("打不开模型目录：%s" % e, theme.WARN)

    def _lib_add_model(self):
        """新增模型：选一个 .vsp3 → 复制进用户模型目录 → 刷新列表。"""
        path, _flt = QFileDialog.getOpenFileName(
            self, "新增模型（选择 .vsp3 文件）", self._last_dir(),
            "OpenVSP 工程 (*.vsp3);;所有文件 (*.*)")
        if not path:
            return
        r = self._call("library.addModel", {"path": path})
        if r is None:
            return
        self._remember_dir(os.path.dirname(path))
        self._refresh_models()
        self.library.select_model(r.get("id") or "")
        skipped = len(r.get("skipped") or [])
        self._status(
            "已加入模型库：%s（识别 %d 个部件%s）" % (
                r.get("name") or "", r.get("parts_found") or 0,
                "，跳过 %d 件" % skipped if skipped else ""),
            theme.OK if (r.get("parts_found") or 0) else theme.WARN)
        for line in (r.get("notes") or [])[:3]:
            self.data.append_log("info", "新增模型：%s" % line)
        if not (r.get("parts_found") or 0):
            dialogs.warn(
                self, "模型已加入，但没识别出部件",
                "文件已复制进模型库，但反解没有识别出可用部件。",
                "常见原因：文件里只有自定义放样/叠层几何，或者不是 OpenVSP 工程。")

    def _lib_remove_model(self, mid):
        """移出自定义模型（内置机型不允许删）。"""
        if not dialogs.ask(
                self, "移出模型库",
                "把这一份从模型库删掉（含复制进来的 .vsp3 与配置）。",
                "内置机型不受影响，你原来放 .vsp3 的位置也不会被动。",
                yes_text="移出", no_text="取消", default_yes=False,
                danger=True):
            return
        r = self._call("library.removeModel", {"id": mid})
        if r is None:
            return
        if not r.get("removed"):
            self._status(r.get("reason") or "移出失败", theme.WARN)
            return
        self._refresh_models()
        self._status("已从模型库移出", theme.OK)

    def _lib_load_model(self, tid, name):
        """模型库载入机型：反解进内存，标题显示「未保存」，落盘等保存时再说。"""
        if not self._confirm_discard():
            return
        r = self._call("library.loadModel", {"id": tid, "name": name})
        if r is None:
            return
        self._view_primed = False
        self._mark_baseline()          # 刚载入 = 没改过（切下一个机型不该被问保存）
        self._set_last_model(tid)
        skipped = len(r.get("skipped") or [])
        self._status(
            "已载入模型：%s（%d 个部件%s）· 保存时再选目录" % (
                r["name"], r.get("mapped") or 0,
                "，跳过 %d 件" % skipped if skipped else ""),
            theme.OK)
        self._refresh_all()
        self._build()
        # 载完就该改参数了，不让用户再自己找一遍页面
        self._set_function("params")

    # ---------------------------------------------------------------- 导出页

    def _refresh_export_state(self):
        """FR-EXP-07：导出的可用性只看"算例有没有落盘"。

        参数改过但没重建不算问题——导出自己会重建，所以只提示、不禁用。
        """
        r = self._call("export.ready", quiet=True)
        if r is not None:
            self.export_page.set_state(r)

    def _ensure_mesh(self):
        """取当前参数对应的网格结果；过期就同步重建一次（导出用）。"""
        case = self.engine.case
        if case is None:
            return None
        res = self._last_result or {}
        if (res.get("kind") in (None, "build")
                and res.get("revision") == case.revision
                and res.get("mesh_path") and os.path.isfile(res["mesh_path"])):
            return res
        r = self.engine.build_sync()
        if not r.get("ok"):
            self._status("重建失败，无法导出", theme.ERR)
            return None
        self._last_result = (r.get("task") or {}).get("result") or {}
        return self._last_result

    def _export_stl(self, binary):
        r = self._call("export.stl", {"binary": bool(binary)})
        if not r:
            return
        self._pending_task = r["task_id"]
        self._pending_kind = "stl"
        self.progress.setVisible(True)
        self.progress.setValue(5)
        self._status("正在导出 STL…", theme.ACCENT)

    def _on_stl_done(self, res):
        self.progress.setVisible(False)
        self.export_page.set_result("stl", res)
        self._status("已导出 %s（%s 面 · %.0f KB · %s）" % (
            os.path.basename(res.get("path") or ""), res.get("triangles") or 0,
            (res.get("bytes") or 0) / 1024.0,
            "二进制" if res.get("binary") else "ASCII"), theme.OK)
        self.data.append_log("info", "导出 STL：%s（%s 面 · %.0f KB）" % (
            res.get("path"), res.get("triangles"), (res.get("bytes") or 0) / 1024.0))
        self._refresh_export_state()

    def _export_params(self):
        r = self._call("export.params", {})
        if r is None:
            return
        self.export_page.set_result("params", r)
        self._status("已导出参数表 %s（%d 行）" % (
            os.path.basename(r.get("path") or ""), r.get("rows") or 0), theme.OK)
        self.data.append_log("info", "导出参数表：%s（%d 行）" % (
            r.get("path"), r.get("rows") or 0))
        self._refresh_export_state()

    def _export_views(self):
        """三视图：主线程渲染（VTK 上下文必须在这里），A4 拼版出 PNG+PDF。"""
        case = self.engine.case
        if case is None:
            return
        if not case.source_path:
            self._status("先保存算例，再导出三视图", theme.WARN)
            return
        res = self._ensure_mesh()
        if not res:
            return
        groups = [{"group": "comp_%d" % i,
                   "name": c.get("name") or "",
                   "role": c.get("role") or ""}
                  for i, c in enumerate(res.get("components") or [])]
        out_dir = os.path.join(case.source_path, "CAD", "views")
        from host.views_export import export_views
        self._status("正在渲染三视图…", theme.ACCENT)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            info = export_views(
                res["mesh_path"], groups, out_dir,
                "%s — 三视图" % case.name,
                "前视 / 俯视 / 侧视 / 等轴测（无标注）",
                "单位：m。坐标系：X 向后、Y 向右、Z 向上，原点=机头顶点。"
                "三个正交视图同比例；PDF 为 300 dpi 位图版"
                "（本机 VTK 无矢量导出器，属已知降级）。")
        except Exception as e:                       # noqa: BLE001
            self._status("三视图导出失败：%s" % e, theme.ERR)
            self.data.append_log("error", "三视图导出失败：%s" % e)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.export_page.set_result("views", info)
        self._status("已导出三视图（%d 个文件）→ %s" % (
            len(info.get("files") or []), out_dir), theme.OK)
        self.data.append_log("info", "导出三视图：%s（%d 个文件，%s ms）" % (
            out_dir, len(info.get("files") or []), info.get("elapsed_ms")))

    # ---- 拖放：case.json / vsp3 直接拖进窗口 ----

    def dragEnterEvent(self, ev):
        urls = ev.mimeData().urls() if ev.mimeData().hasUrls() else []
        for u in urls:
            p = u.toLocalFile().lower()
            if p.endswith(".json") or p.endswith(".vsp3"):
                ev.acceptProposedAction()
                return
        ev.ignore()

    def dropEvent(self, ev):
        for u in ev.mimeData().urls():
            p = u.toLocalFile()
            if p.lower().endswith(".vsp3"):
                self._import_vsp3(p)
                ev.acceptProposedAction()
                return
            if os.path.basename(p).lower() == CASE_FILE_NAME or p.lower().endswith(".json"):
                self._open_case(p)
                ev.acceptProposedAction()
                return
        ev.ignore()

    # ---- OpenVSP 工程（.vsp3）：导出是派生物，导入是反解 ----

    def _export_vsp3(self, path=None):
        """导出 .vsp3：每次都按当前参数重建整机，不复用旧文件。"""
        case = self.engine.case
        if case is None:
            return
        if not path:
            # 默认就是算例的核心文件（与算例同名、在根目录），
            # 导到别处等于"另存一份副本"，所以要用户显式改路径
            default = case.core_vsp3_path() or os.path.join(self._last_dir(),
                                                            "model.vsp3")
            path, _ = QFileDialog.getSaveFileName(
                self, "导出 OpenVSP 工程", default,
                "OpenVSP 工程 (*.vsp3)")
            if not path:
                return
        if not path.lower().endswith(".vsp3"):
            path += ".vsp3"
        r = self._call("export.vsp3", {"path": path})
        if not r:
            return
        self._pending_task = r["task_id"]
        self._pending_kind = "export"
        self.progress.setVisible(True)
        self.progress.setValue(5)
        self._status("正在导出 .vsp3…", theme.ACCENT)

    def _on_export_done(self, res):
        path = res.get("path") or ""
        n = res.get("geom_count") or len(res.get("geoms") or [])
        kb = (res.get("bytes") or 0) / 1024.0
        verified = res.get("verified")
        tail = " · 已自检回读" if verified else ""
        self.export_page.set_result("vsp3", res)
        self._status(f"已导出 {os.path.basename(path)}（{n} 个部件 · {kb:,.0f} KB · "
                     f"{res.get('elapsed_ms', 0):.0f} ms{tail}）→ {os.path.dirname(path)}",
                     theme.OK)
        self.data.append_log("info", f"导出 vsp3：{path}（{n} 个部件，{kb:,.0f} KB，"
                                     f"回读自检 {res.get('verify_detail') or '-'}）")
        self._show_export_done(path, res)

    def _openvsp_exe(self):
        """定位 vsp.exe：优先用内核实际加载的那套 OpenVSP，其次环境变量。"""
        try:
            root = (self.engine.geometry.sup.client.boot_info or {}).get("root") or ""
        except Exception:                # noqa: BLE001
            root = ""
        if root:
            cand = os.path.join(os.path.dirname(root.rstrip("\\/")), "vsp.exe")
            if os.path.isfile(cand):
                return cand
        env = os.environ.get("FLYUI_OPENVSP_EXE", "")
        return env if env and os.path.isfile(env) else ""

    def _launch_openvsp(self, path):
        exe = self._openvsp_exe()
        if not exe:
            dialogs.warn(
                self, "找不到 OpenVSP",
                "没有定位到 vsp.exe。可直接在 OpenVSP 里「File → Open」打开：",
                "%s\n\n若希望一键打开，设置环境变量 FLYUI_OPENVSP_EXE "
                "指向 vsp.exe。" % path)
            return
        try:
            subprocess.Popen([exe, path])
        except OSError as e:
            dialogs.warn(self, "启动失败", f"{exe}\n{e}")

    def _reveal(self, path):
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        except OSError:
            pass

    def _show_export_done(self, path, res):
        """导出后给一个"立刻在 OpenVSP 里验一下"的入口。

        用户报过"导出的 vsp3 打不开"，而在开发机上两套 OpenVSP 都能开。
        差异多半在"用什么打开、什么时候打开"——所以这里直接把正确路径的
        vsp.exe 拉起来，并把自检结果写清楚，避免再靠猜。
        """
        if os.environ.get("FLYUI_NO_MODAL") == "1":
            return
        box = QMessageBox(self)
        box.setWindowTitle("导出完成")
        box.setIcon(QMessageBox.Information)
        box.setText(f"已写出 {os.path.basename(path)}\n"
                    f"{res.get('geom_count', 0)} 个部件 · "
                    f"{(res.get('bytes') or 0) / 1024.0:,.0f} KB")
        box.setInformativeText(
            "已用 OpenVSP 内核回读自检：%s\n"
            "文件写在临时文件上、读完确认无误后才替换目标，"
            "所以目标路径上不会是半截文件。" % (res.get("verify_detail") or "通过"))
        b_open = box.addButton("用 OpenVSP 打开", QMessageBox.ActionRole)
        b_dir = box.addButton("打开所在文件夹", QMessageBox.ActionRole)
        box.addButton("关闭", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is b_open:
            self._launch_openvsp(path)
        elif box.clickedButton() is b_dir:
            self._reveal(path)

    def _import_vsp3(self, path=None):
        """导入 .vsp3：反解成可编辑的参数模型，并把保真度如实摊开。"""
        if not self._confirm_discard():
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "导入 OpenVSP 工程", self._last_dir(),
                "OpenVSP 工程 (*.vsp3);;所有文件 (*)")
            if not path:
                return
        r = self._call("import.vsp3", {"path": path})
        if not r:
            return
        self._mark_baseline()          # 刚导入 = 没改过
        self._remember_dir(path)
        self._view_primed = False
        self._refresh_all()
        self._build()
        self._status(f"已导入 {os.path.basename(path)}（{r.get('mapped', 0)} 个部件）",
                     theme.OK)
        self._show_import_report(path, r)

    def _show_import_report(self, path, res):
        """.vsp3 反解的保真度报告。

        反解必然有损：能对上的参数原值照搬，对不上的要当场说清楚，
        否则用户会以为"导进来的就是原样"，拿着一份降级过的模型去做分析。
        """
        notes = res.get("notes") or []
        dropped = res.get("dropped") or []
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Information if not (notes or dropped)
                    else QMessageBox.Warning)
        msg.setWindowTitle("导入 OpenVSP 工程")
        msg.setText(f"已导入 {os.path.basename(path)}\n"
                    f"映射部件 {res.get('mapped', 0)} 个"
                    + (f"，跳过 {len(dropped)} 个" if dropped else "")
                    + (f"，{len(notes)} 条降级说明" if notes else ""))
        blocks = ["说明：.vsp3 是**派生物**。导入后的算例以 case.json 为准，"
                  "下次导出会按当前参数重建，不会保留在原文件里手工改的内容。"]
        if notes:
            blocks.append("降级项：\n" + "\n".join(f"  · {n}" for n in notes))
        if dropped:
            blocks.append("未映射的几何（没有对应部件类型，已跳过）：\n"
                          + "\n".join(f"  · {d}" for d in dropped))
        msg.setInformativeText(blocks[0])
        msg.setDetailedText("\n\n".join(blocks[1:]) if len(blocks) > 1 else "")
        msg.setStandardButtons(QMessageBox.Ok)
        msg.button(QMessageBox.Ok).setText("知道了")
        if os.environ.get("FLYUI_NO_MODAL") == "1":
            return
        msg.exec()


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
            self._status("先在左侧选择一个部件", theme.WARN)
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
        # 换截面形状 / 改截面数会改变"参数集本身"（圆只有直径、超椭圆多 M/N），
        # 必须重读算例再重画面板，否则界面还停在旧形状的字段上。
        # 普通数值参数不走这里——每次键入都重读会把用户正在输入的内容顶掉。
        if not linked and (key == "sec_count" or key.endswith("_shape")):
            self._refresh_all()
        if linked:
            # 联动改的是"别的部件"，参数面板当前显示的可能已经不是最新值，
            # 必须整树刷新，否则用户会看到机翼位置没动（其实已经动了）
            self._refresh_all()
            names = "、".join(f"{c['name']}{c['cn']}" for c in linked[:3])
            self._status(f"已联动调整：{names}"
                         + ("…" if len(linked) > 3 else ""), theme.ACCENT)
        self._refresh_edit_actions()
        self._schedule_build()

    def _on_section_command(self, action, cid, payload):
        """截面编辑区的增删复制。

        这三个动作会改变段数或整段参数，**必须走命令**——
        直接改界面上的控件不会进 Case，下次重建就没了。
        """
        if action == "insert":
            args = {"id": cid}
            if payload.get("after") is not None:
                args["after"] = int(payload["after"])
            r = self._call("model.insertSection", args)
        elif action == "remove":
            r = self._call("model.removeSection",
                           {"id": cid, "index": int(payload["index"])})
        elif action == "copy":
            # 只"取"不"改"：把本截面的设置放进剪贴板，模型一点不动。
            # 原来是 model.copySection（targets 留空 = 应用到其余全部），
            # 点一下整片截面就都被改了 —— 用户明确要求不要这样（2026-11-08）。
            got = self._call("model.sectionSettings",
                             {"id": cid, "index": int(payload["index"])})
            if not got:
                return
            self._sec_clip = {"role": got["role"],
                              "index": got["index"],
                              "fields": got["fields"]}
            if self.params._sec_editor is not None:
                self.params._sec_editor.set_paste_enabled(True)
            self._status("已复制第 %d 个截面的设置 —— 切到目标截面点「粘贴」"
                         % got["index"], theme.ACCENT)
            return
        elif action == "paste":
            clip = self._sec_clip
            if not clip:
                self._status("剪贴板里还没有截面设置，先点「复制」", theme.WARN)
                return
            comp = next((c for c in self.call_state()["components"]
                         if c["id"] == cid), None)
            if comp is not None and comp["role"] != clip["role"]:
                self._status("只能粘贴到同类部件（%s → %s 字段对不上）"
                             % (clip["role"], comp["role"]), theme.WARN)
                return
            r = self._call("model.applySection",
                           {"id": cid, "index": int(payload["index"]),
                            "fields": clip["fields"]})
        else:
            return
        if not r:
            self._refresh_params()
            return
        if action == "paste":
            self._status("设置已粘贴到当前截面（其它截面不受影响）", theme.ACCENT)
        self._refresh_all()
        self._refresh_edit_actions()
        self._build()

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
                     + ("（基于默认密度）" if m.get("defaulted") else ""), theme.ACCENT)
        self._schedule_build()

    def _schedule_build(self):
        """防抖重建（FR-MDL-06：300 ms）。

        任务在跑时不能直接丢：用户连改两个参数，第二次的那次重建会被吞掉，
        界面停在"改完但没重算"的状态。这里记一个标记，等本次结束再补一次。
        """
        if self._pending_task is not None:
            # 正在重建：记一笔，等这次结束再补一次（不并发起第二个任务）
            self._build_again = True
            return
        self._build_timer.start()      # 重新计时：连续改动只重建一次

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
        self._status(f"已{text}", theme.OK)

    def _duplicate_selected(self):
        cid = self._current_cid()
        if not cid:
            self._status("先在左侧选择一个部件", theme.WARN)
            return
        r = self._call("model.duplicate", {"id": cid})
        if r:
            self._refresh_all()
            self._select_id(r["id"])
            self._refresh_edit_actions()
            self._build()
            self._status("已复制部件（参数独立）", theme.OK)

    def _goto_component(self, cid):
        """提示列表点一行 → 选中该部件并高亮（FR-CHK-C4 的入口）。"""
        if not cid:
            return
        self._select_id(cid)
        comp = next((c for c in (self.call_state() or {}).get("components", [])
                     if c["id"] == cid), None)
        if comp:
            self.viewport.set_part_highlight(comp["name"])
            self._status(f"定位到：{comp['name']}", theme.ACCENT)

    def _build(self):
        if self._pending_task is not None:
            # 上一次还在跑：不要并发。并发会覆盖 _pending_task，
            # 上一次的 finished 就没人处理（进度条卡住 / 旧网格）。
            self._build_again = True
            return
        self.params.clear_invalid()
        r = self._call("model.build", {})
        if not r:
            return
        self._pending_task = r["task_id"]
        self._pending_kind = "build"
        self.progress.setVisible(True)
        self.progress.setValue(2)
        self._status("正在重建几何…", theme.ACCENT)

    # ---------------------------------------------------------------- 主题

    def _switch_theme(self, name):
        """即时切换：不动模型、不动相机、不重建窗口。

        QSS 覆盖不到的（内联 styleSheet、VTK 背景、树的 QColor）由
        `_apply_theme` 逐个补，所以切完看到的就是最终形态。
        """
        if name == theme.current_name():
            self._sync_theme_buttons()
            return
        theme.apply_theme(QApplication.instance(), name)
        theme.save_theme_choice(name)
        self._apply_theme()
        self._status(f"已切换到{theme.tokens()['label']}主题", theme.OK)

    def _sync_theme_buttons(self):
        dark = theme.is_dark()
        for b, on in ((getattr(self, "btn_dark", None), dark),
                      (getattr(self, "btn_light", None), not dark)):
            if b is not None:
                b.setChecked(on)
        if hasattr(self, "act_theme_dark"):
            self.act_theme_dark.setChecked(dark)
            self.act_theme_light.setChecked(not dark)

    def _apply_theme(self):
        self._sync_theme_buttons()
        self.lbl_rev.setStyleSheet(f"color:{theme.TEXT_DIM}")
        for b in (self.badge_backend, self.badge_license):
            b.apply_theme()
        self.viewport.set_theme(theme.current_name())
        self.preview_band.apply_theme()
        self.params.apply_theme()
        self.data.apply_theme()
        self.library.apply_theme()
        self.export_page.apply_theme()
        self.rail.apply_theme()
        for b, name in ((self.btn_undo, "undo"), (self.btn_redo, "redo")):
            b.setIcon(icons.icon(name, theme.TEXT_DIM, 18))
        # 占位页的内联样式（虚线卡片、说明文字）QSS 管不到，逐页补一次
        for page in self.pages.values():
            if isinstance(page, PlaceholderPanel):
                page.apply_theme()
        for w in list(self._previews.values()):
            if hasattr(w, "apply_theme"):
                w.apply_theme()
        # 树上的 QColor 是算好烤进 item 的，必须重刷
        self._refresh_tree()
        self._refresh_visible()
        self._refresh_edit_actions()

    # ---------------------------------------------------------------- 刷新

    def _refresh_all(self):
        self._refresh_tree()
        self._refresh_params()
        self._refresh_visible()
        self._refresh_edit_actions()
        info = self.engine.call("case.info")
        if info["ok"]:
            self.lbl_rev.setText(f"revision {info['result']['revision']}")
        self._update_title()

    def _refresh_tree(self):
        state = self.call_state()
        if state is None:
            return
        prev = self._current_cid()
        # 重建前先记住"哪些节点是展开的"与"哪些是已知的"。
        # 之前这里无条件 expandAll()：用户折叠了尾翼那一支，改一次翼展、
        # 触发一次重建，折叠状态就被抹掉——每次调参都得重新收起一遍。
        old_items = getattr(self, "_tree_items", {})
        prev_expanded = {cid for cid, it in old_items.items() if it.isExpanded()}
        known = set(old_items.keys())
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
                # 名字单独存一份：显示文本前面带了角色图标，靠 split 反推名字
                # 一旦部件名本身含空格就会高亮错件
                it.setData(0, Qt.UserRole + 1, c["name"])
                it.setForeground(1, Qt.gray)
                if depth == 0:
                    parent_item.addTopLevelItem(it)
                else:
                    parent_item.addChild(it)
                self._tree_items[c["id"]] = it
                add_children(it, c["id"], depth + 1)

        add_children(self.tree, None, 0)
        self._paint_tree_issues()
        # 已知节点沿用用户的展开/折叠状态；本次新出现的部件默认展开，
        # 否则"刚加了一个短舱却看不见它在哪"。
        for cid, it in self._tree_items.items():
            it.setExpanded(True if (cid not in known or cid in prev_expanded) else False)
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
            self.viewport.set_part_highlight(cur.data(0, Qt.UserRole + 1) or cur.text(0))
            self._sync_preview_band()

    def _paint_tree_issues(self):
        """把校验结果画到树上：错误红、提示琥珀，状态列写短标签。

        以前一律染红，于是"平尾后缘伸出机尾 0.22 m"这种模板就带的提示，
        看起来和"两个部件真的插在一起"一样严重。颜色必须能区分严重度，
        否则用户只能一个个点开提示页去看，红色也就失去了信息量。
        """
        for cid, it in getattr(self, "_tree_items", {}).items():
            issues = self._issues_by_cid.get(cid) or []
            if not issues:
                continue
            # 「模板自带相交」不算问题：b737 载入就把机身↔短舱、短舱↔吊挂这几对标成
            # 琥珀色"穿模"，用户会以为模型坏了（2026-11-16 实测：状态条 0 错误，
            # 树上却挂了 6 个⚠）。这类只在**没有别的真问题**时单独写一行灰色说明。
            real = [i for i in issues
                    if not i.get("known") and i.get("severity") != "info"]
            known = [i for i in issues if i.get("known")]
            if not real:
                if known:
                    it.setText(1, "自带相交 %d" % len(known))
                    color = QColor(theme.TEXT_DIM)
                    it.setForeground(0, color)
                    it.setForeground(1, color)
                    it.setToolTip(0, "\n".join(
                        "［模板自带］" + str(i.get("text") or "") for i in known)
                        + "\n\n原模型里就是这样，不计为穿模")
                continue
            worst = "error" if any(i.get("severity") == "error" for i in real) else "warn"
            color = QColor(theme.ERR if worst == "error" else theme.WARN)
            short = ISSUE_SHORT.get(real[0].get("code"), ("需检查", "warn"))[0]
            extra = f" 等 {len(real)} 项" if len(real) > 1 else ""
            it.setText(1, f"{'✕' if worst == 'error' else '⚠'} {short}{extra}")
            it.setForeground(0, color)
            it.setForeground(1, color)
            it.setToolTip(0, "\n".join(
                f"[{'错误' if i.get('severity') == 'error' else '提示'}] {i.get('text', '')}"
                + (f"\n→ {i['fix']}" if i.get("fix") else "")
                for i in issues) + "\n\n双击可在下方预览带钉住该部件")

    def call_state(self):
        res = self.engine.call("model.state")
        if not res["ok"]:
            return None
        return res["result"]

    def _param_marks_for(self, cid, comp):
        """把组合校验的提示落到具体参数行：{key: (severity, 说明)}。

        只认「这个 code 是哪几个参数引起的」这张表。表里没有的 code
        （例如两个部件纯几何撞在一起）不硬指某个参数——乱指比不指更糟。
        """
        marks = {}
        issues = self._issues_by_cid.get(cid) or []
        for it in issues:
            keys = PARAM_MARKS.get((it.get("code"), (comp or {}).get("role")))
            if not keys:
                continue
            text = it.get("text", "")
            if it.get("fix"):
                text += f"　→ {it['fix']}"
            for k in keys:
                marks.setdefault(k, (it.get("severity", "warn"), text))
        return marks

    def _refresh_params(self):
        """刷新参数面板。

        用 sync_component 而不是 show_component：改一个参数后命令会回填
        权威值，此时若整块面板重建，用户正在编辑的输入框会被销毁——
        焦点丢失、刚输入未提交的内容消失，实测就是"打不进字"。
        sync_component 内部只在结构真的变了（换部件 / 参数集变了）时才重建。
        """
        state = self.call_state()
        if state is None:
            return
        cid = self._current_cid()
        comp = next((c for c in state["components"] if c["id"] == cid), None)
        self.params.sync_component(comp, self._param_marks_for(cid, comp))
        if not state["components"]:
            # 空白画布：别只是"未选择部件"，告诉用户下一步去哪（2026-11-14）
            self.params.show_empty(
                "空白画布",
                "从「模型」页载入机型，或点「＋ 添加部件」自己搭。")
        # 质量属性录入跟着选中部件走（它是"当前部件"的属性，不是整机的）
        self.data.mass_panel.set_component(comp)
        # 截面高亮跟着当前选中的截面走（重建后位置也可能变了）
        self._sync_section_highlight(comp)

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
            # 勾选框画在「可见」列：放在第 0 列会出现列头写"部件"、
            # 底下却挂一个复选框的错位（本次修掉的老问题）
            it.setCheckState(1, Qt.Checked if c["visible"] else Qt.Unchecked)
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
            # 父节点可能收起着：光 setCurrentItem 会把选中行藏在折叠起来的父件里，
            # 用户看不到"选中的到底是哪一件"。所以逐级展开 + 滚动到可见。
            p = it.parent()
            while p is not None:
                p.setExpanded(True)
                p = p.parent()
            self.tree.setCurrentItem(it)
            self.tree.scrollToItem(it)

    # ---------------------------------------------------------------- 交互

    def _on_tree_select(self, cur, prev):
        self._refresh_params()
        if cur is None:
            self.viewport.set_part_highlight(None)
            self.preview_band.show_part(None)
            return
        self.viewport.set_part_highlight(cur.data(0, Qt.UserRole + 1) or cur.text(0))
        self._sync_preview_band()

    # ---------------------------------------------------------------- 部件预览

    def _cid_of(self, item):
        return item.data(0, Qt.UserRole) if item is not None else None

    def _tree_menu(self, pos):
        it = self.tree.itemAt(pos)
        cid = self._cid_of(it)
        if not cid:
            return
        comps = (self.call_state() or {}).get("components", [])
        cur = next((c for c in comps if c["id"] == cid), {})
        m = QMenu(self)
        m.addAction("钉住到预览带", lambda: self._pin_preview(cid))
        m.addAction("放大查看（独立窗口）", lambda: self._open_preview(cid))
        m.addSeparator()

        # ---- 级别管理：父级与子级都在这里改（不动几何位置）----
        lvl = m.addMenu("级别管理")
        if cur.get("parent"):
            lvl.addAction("解除父级（升为顶层，当前父件：%s）"
                          % (cur.get("parent_name") or cur.get("parent")),
                          lambda: self._set_parent(cid, ""))
            lvl.addSeparator()
        pick = lvl.addMenu("设父级为…")
        forbid = {cid} | {c["id"] for c in self._descendants_of(cid, comps)}
        cands = [c for c in comps if c["id"] not in forbid]
        if cands:
            for c in cands:
                pick.addAction("%s  %s" % (ROLE_ICON.get(c["role"], "·"), c["name"]),
                               lambda _=False, p=c["id"]: self._set_parent(cid, p))
        else:
            act = pick.addAction("（无可选父件）")
            act.setEnabled(False)

        kid = m.addMenu("添加子部件")
        for role, label in (("fuselage", "机身"), ("main_wing", "主翼"),
                            ("htail", "平尾"), ("vtail", "垂尾"),
                            ("pod", "发动机短舱"), ("propeller", "螺旋桨")):
            kid.addAction(label, lambda _=False, r=role: self._add_child(r, cid))

        m.addSeparator()
        m.addAction("复制  Ctrl+C", lambda: self._copy_comp(cid))
        act_paste = m.addAction("粘贴为同级副本  Ctrl+V", self._paste_comp)
        act_paste.setEnabled(bool(self._clip_id))
        m.addSeparator()
        m.addAction("删除部件", lambda: (self._select_id(cid), self._delete_selected()))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    # ---------- 父子级 / 复制粘贴 ----------

    @staticmethod
    def _descendants_of(cid, comps):
        """在界面拿到的部件列表上找后代（不查算例，菜单响应才够快）。"""
        out, frontier, seen = [], [cid], {cid}
        while frontier:
            cur = frontier.pop(0)
            for c in comps:
                if c.get("parent") == cur and c["id"] not in seen:
                    seen.add(c["id"])
                    out.append(c)
                    frontier.append(c["id"])
        return out

    def _set_parent(self, cid, parent):
        r = self._call("model.setParent", {"id": cid, "parent": parent or ""})
        if r:
            self._refresh_all()
            self._status("已设为子部件" if parent else "已解除父级", theme.OK)

    def _add_child(self, role, parent):
        r = self._call("model.add", {"role": role, "parent": parent})
        if r:
            self._refresh_all()
            self._select_id(r["id"])
            self._build()
            self._status("已添加子部件", theme.OK)

    def _copy_comp(self, cid=None):
        cid = cid or self._current_cid()
        if not cid:
            self._status("先在左侧选择一个部件", theme.WARN)
            return
        comps = (self.call_state() or {}).get("components", [])
        name = next((c["name"] for c in comps if c["id"] == cid), cid)
        self._clip_id = cid
        self._status(f"已复制：{name}（Ctrl+V 粘贴为同级副本）", theme.ACCENT)

    def _paste_comp(self):
        if not self._clip_id:
            self._status("剪贴板里没有部件（先 Ctrl+C 复制）", theme.WARN)
            return
        r = self._call("model.duplicate", {"id": self._clip_id})
        if r:
            self._refresh_all()
            self._select_id(r["id"])
            self._build()
            self._status("已粘贴为同级副本", theme.OK)

    def _on_part_picked(self, name):
        """视口里点中部件 → 树上跟着选中它，并在状态条点名。

        点空白处不发名字（视口那边发空串），这里直接忽略：用户点空白通常
        是想转视角，不是想取消选中；取消选中用 Esc 或点树上的空白。

        2026-11-16 用户要求"点完要知道自己选的是哪一件"，所以这里除了选中，
        还把「部件名 + 类型」写进状态条——树上那行可能被折叠在展开树里，
        状态条是唯一总会出现在屏幕上的回执。
        """
        if not name:
            return
        comps = (self.call_state() or {}).get("components", [])
        comp = next((c for c in comps if c["name"] == name), None)
        if not comp:
            return
        self._select_id(comp["id"])
        role_cn = ROLE_LABELS.get(comp.get("role"), comp.get("role") or "")
        self._status("已选中：%s（%s）" % (name, role_cn), theme.ACCENT)

    def _apply_view_toggles(self):
        """把菜单里的初始勾选状态真正应用给视口（只做一次）。"""
        self.viewport.set_grid(self.act_grid.isChecked())
        self.viewport.set_axes(self.act_axes.isChecked())
        self.viewport.set_edges_visible(self.act_edges.isChecked())
        self.viewport.set_labels_visible(self.act_labels.isChecked())

    # ---------- 显示控制（部件树下方，2026-11-08） ----------

    def _on_display_mode(self, mode):
        """实体/线框：主视口 + 部件预览带 + 所有已开的独立预览一起切。

        入参是模式名（surface / wireframe），不是下拉框下标——
        2026-11-18 起控件换成两个并排勾选按钮，没有下标这回事了。
        """
        mode = "wireframe" if mode in ("wireframe", 1, True) else "surface"
        self._display_mode = mode
        self.viewport.set_display_mode(mode)
        self.preview_band.set_display_mode(mode)
        for pv in (self._previews or {}).values():
            vp = getattr(pv, "viewport", None)
            if vp is not None:
                vp.set_display_mode(mode)
        # 菜单勾选与按钮状态互相跟随（任意一处改，另一处跟着走）
        wire = mode == "wireframe"
        self.act_wire.setChecked(wire)
        self.act_surface.setChecked(not wire)
        btn = self.btn_wire if wire else self.btn_surface
        if not btn.isChecked():
            btn.setChecked(True)

    def _on_edges_toggled(self, on):
        self.act_edges.setChecked(bool(on))
        self.viewport.set_edges_visible(on)

    def _on_labels_toggled(self, on):
        self.act_labels.setChecked(bool(on))
        self.viewport.set_labels_visible(on)

    def _apply_quality(self):
        """固定按"高精度"预览（2026-11-16 取消三档后只剩这一个值）。

        仍然走 model.setQuality 命令而不是写死在内核里：这条命令管的是
        `ctx.config["render_quality"]`，验收脚本（verify_mapping 的档位对照）
        还要能用 draft/fine 跑差异，命令本身不能删。

        容错：这是"默认值"级别的设置，失败也不该弹「操作未完成」挡住用户
        ——后端默认值本来就是 standard，调用失败的效果与成功完全一样。
        """
        try:
            self.engine.call("model.setQuality", {"level": "standard"})
        except Exception:                # noqa: BLE001
            pass

    def _copy_shortcut(self):
        """Ctrl+C：焦点在输入框里就让输入框自己复制文本。"""
        w = QApplication.focusWidget()
        if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        self._copy_comp()

    def _paste_shortcut(self):
        w = QApplication.focusWidget()
        if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        self._paste_comp()


    def _pin_preview(self, cid):
        """把某个部件固定到预览带（不随树上选中变化）。"""
        self._select_id(cid)
        ctx = self._part_ctx(cid)
        if ctx is None:
            self._status("未找到该部件", theme.WARN)
            return
        self.preview_band.btn_pin.setChecked(True)
        self.preview_band.show_part(ctx)
        self._status(f"已钉住：{ctx['name']}", theme.ACCENT)

    def _sync_preview_band(self):
        """预览带跟随当前选中（钉住时不动）。"""
        cid = self._current_cid()
        if cid is None:
            self.preview_band.show_part(None)
            return
        if self.preview_band.is_pinned() and self.preview_band.current_id() not in (None, cid):
            return
        ctx = self._part_ctx(cid)
        if ctx is None:
            self.preview_band.show_part(None)
            return
        self.preview_band.show_part(ctx)

    def _toggle_band(self, on):
        band = self.preview_band
        if on:
            band.setVisible(True)
            band.set_collapsed(False)
            self.center_split.setSizes([max(360, self.height() - 300), 260])
        else:
            band.setVisible(False)
        if hasattr(self, "act_band"):
            self.act_band.setChecked(on)

    def _open_preview(self, cid):
        """打开（或前置）某个部件的独立预览窗口（细节校对用）。"""
        if not cid:
            return
        win = self._previews.get(cid)
        if win is not None and win.isVisible():
            win.raise_()
            win.activateWindow()
            return win

        ctx = self._part_ctx(cid)
        if ctx is None:
            self._status("未找到该部件", theme.WARN)
            return
        win = PartPreview(cid, ctx["name"], ctx["label"],
                          ctx["obj"], ctx["groups"], ctx["group"], ctx["stats"],
                          role=ctx["role"])
        win.finished.connect(lambda _=0, k=cid: self._previews.pop(k, None))
        self._previews[cid] = win
        # 新开的独立预览也要跟随「显示」区的当前模式，否则主视口是线框、
        # 打开的单件预览却是实体，看着像是"设置没生效"
        pv = getattr(win, "viewport", None)
        if pv is not None and self._display_mode != "surface":
            pv.set_display_mode(self._display_mode)
        return win

    def _part_ctx(self, cid):
        """把"部件 id"翻译成预览需要的一整套参数（几何路径 + 分组 + 摘要）。"""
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
        return {"id": cid, "name": comp["name"], "label": comp["label"],
                "role": comp["role"],
                "obj": res.get("mesh_path"), "groups": groups,
                "group": f"comp_{idx}" if idx is not None else None,
                "stats": stats}

    def _clear_viewport_scene(self):
        """把视口与预览带清成空场景（部件全没了的时候用）。

        为什么需要单独一个方法：空算例时内核直接返回、**没有 mesh_path**，
        `_on_event` 里那条 `load_obj` 分支根本不会执行，视口就留着上一架飞机
        ——用户看到的是"点了清空模型，预览里还是老模型"（2026-11-22 反馈）。
        另外树是在 blockSignals 状态下清空的，`_on_tree_select(None)` 不会自己
        触发，所以预览带也得在这里手动切回空状态。
        """
        self.viewport.clear()
        self.viewport.set_part_highlight(None)
        self.viewport.set_issue_parts({})
        self.viewport.clear_section()
        self._view_primed = False       # 下次出图要重新适配视角
        self._issues_by_cid = {}
        self.preview_band.show_part(None)
        # 独立预览窗看的是已经不存在的部件，留着只会显示旧几何
        for w in list(getattr(self, "_previews", {}).values()):
            w.close()
        if getattr(self, "_previews", None):
            self._previews.clear()

    def _reload_previews(self):
        """几何重建后同步刷新：预览带 + 开着的独立预览窗口。"""
        self._sync_preview_band()
        for cid, win in list(self._previews.items()):
            if not win.isVisible():
                continue
            ctx = self._part_ctx(cid)
            if ctx and ctx["obj"]:
                win.reload(ctx["obj"], ctx["groups"], ctx["group"], ctx["stats"])

    def _on_visible_toggle(self, item, col):
        cid = item.data(0, Qt.UserRole)
        vis = item.checkState(1) == Qt.Checked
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
                     theme.OK if ok else theme.ERR)

    def _about(self):
        be = self.badge_backend.text() if hasattr(self, "badge_backend") else ""
        # 不用 QMessageBox.about：它的按钮同样是英文「OK」（本机无 Qt 翻译文件）
        dialogs.info(
            self, "关于 FlyUI Studio",
            "<h3>FlyUI Studio 0.2.1（M2 参数化 + 文件互通）</h3>"
            "<p>三类部件参数面板 · 实时重建 · 质量属性录入 · 越界与穿模粗判 · "
            "撤销重做 · .vsp3 导入导出 · 授权骨架。</p>"
            "<p style='color:%s'>几何后端：%s。<br>"
            "面积 / 体积 / 质量由 OpenVSP 内核计算，方可作为工程结论；"
            "解析预览后端仅用于链路自检。<br>"
            "质量属性默认均质假设，未含内部结构、设备与载荷。</p>"
            % (theme.WARN, be or "未知"),
            ok_text="关闭")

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
        d.setStandardButtons(QMessageBox.Ok)
        d.button(QMessageBox.Ok).setText("知道了")
        d.exec()

    # ---------------------------------------------------------------- 事件

    def _on_event(self, topic, p):
        if topic == "log.append":
            self.data.append_log(p.get("level", "info"), p.get("text", ""))
        elif topic == "task.progress":
            if p["task_id"] == self._pending_task:
                self.progress.setValue(max(2, p.get("percent", 0)))
                if p.get("message"):
                    head = "正在导出 .vsp3" if self._pending_kind == "export" else "正在重建几何"
                    self._status(f"{head}：{p['message']}…", theme.ACCENT)
        elif topic == "task.started":
            if p["task_id"] == self._pending_task:
                head = "正在导出 .vsp3…" if self._pending_kind == "export" else "内核计算中…"
                self._status(head, theme.ACCENT)
        elif topic == "task.finished":
            if p["task_id"] == self._pending_task:
                self._pending_task = None
                self.progress.setVisible(False)
                res = p.get("result") or {}
                if res.get("kind") == "export.vsp3":
                    self._last_result = res
                    self._on_export_done(res)
                    return
                if res.get("kind") == "export.stl":
                    self._on_stl_done(res)
                    return
                self._last_result = res
                self.data.show_result(res)
                self.data.show_parts(res.get("components"))
                # 几何核对必须排在 show_parts 之后：它要用部件 id → 中文名 的映射
                self.data.show_readback(res.get("readback"),
                                        res.get("param_missed"))
                self.data.show_mass(res.get("mass"))
                inter = res.get("interference") or {}
                self.data.show_issues(inter)
                name_by_cid = {c["id"]: c["name"] for c in res.get("components", [])}
                # 按部件归集完整条目（不只是 code）：树上要写短标签、
                # 参数行要写"超了多少"，都需要原文
                by_cid = {}
                for item in (inter.get("issues") or []):
                    for cid in (item.get("ids") or []):
                        by_cid.setdefault(cid, []).append(item)
                self._issues_by_cid = by_cid
                # 3D 着色同样区分严重度：错误红、提示琥珀
                sev_by_name = {}
                for cid, items in by_cid.items():
                    if cid not in name_by_cid:
                        continue
                    sev_by_name[name_by_cid[cid]] = (
                        "error" if any(i.get("severity") == "error" for i in items)
                        else "warn")
                self.viewport.set_issue_parts(sev_by_name)
                for w in (res.get("warnings") or []):
                    self.data.append_log("warn", w)
                if not res.get("components"):
                    # 空模型：没有 mesh_path，下面的 load_obj 分支不会走，
                    # 视口会留着上一次的几何 —— 这里显式清干净
                    self._clear_viewport_scene()
                if res.get("mesh_path"):
                    groups = [{"group": f"comp_{i}", "name": c["name"], "role": c["role"]}
                              for i, c in enumerate(res.get("components", []))]
                    # 首次出图才自动适配视角；之后参数微调保留用户当前视角
                    ok = self.viewport.load_obj(res["mesh_path"], groups,
                                                keep_view=self._view_primed)
                    # 只有**真的把部件画出来**才算"已经出过图"。
                    # 否则第一次加载失败（或部件为空）后，_view_primed 也会变 True，
                    # 之后每次重建都保留那个"对着原点"的初始相机 ——
                    # 表现就是"视口里只有坐标轴、看不到飞机"（2026-11-08 用户反馈）。
                    self._view_primed = bool(ok and groups)
                    if not ok:
                        self._status("几何已生成，但视图加载失败", theme.WARN)
                    self._reload_previews()
                self._refresh_all()
                if not res.get("components"):
                    # 空白画布：别报"重建完成 · 0 面 · 长 0.00 m"，那看着像出错
                    self._status("空白画布 · 还没有部件（从「模型」页载入机型，"
                                 "或点「＋ 添加部件」）", theme.TEXT_DIM)
                    self.lbl_rev.setText(f"revision {res.get('revision')}")
                    return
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
                    + tail, theme.OK)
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
                self._status(f"重建失败：{e.get('message', '')}", theme.ERR)
                if self._build_again:
                    self._build_again = False
                    QTimer.singleShot(60, self._build)
        elif topic == "case.opened":
            self.lbl_rev.setText(f"revision {p.get('revision', 0)}")

    def closeEvent(self, ev):
        case = self.engine.case
        # 未保存就退出要提醒——**包括还没保存过的新模型**（source_path 为空）。
        # 以前只看 case.source_path，导致"载入模型改了参数直接关"一声不响地丢。
        if self._has_unsaved_work():
            r = dialogs.ask_save(
                self, "尚未保存",
                "「%s」有未保存的修改，是否保存后退出？" % case.name,
                "选「不保存」＝直接丢弃这些修改，下次打开是空白画布"
                "（不会恢复成现在的样子）。")
            if r == "cancel":
                ev.ignore()
                return
            if r == "save" and self._save_case(False) is False:
                ev.ignore()          # 保存失败/用户取消选目录 → 不退出
                return
        # 无论存没存，退出都清掉旧草稿文件：磁盘上不留"上次状态"。
        self._wipe_session_draft()
        # 预览窗是独立顶层窗口，主窗口关闭时要一并回收，否则会留下孤儿窗口
        for w in list(self._previews.values()):
            w.close()
        self._previews.clear()
        ev.accept()
