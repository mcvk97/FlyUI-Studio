"""模型库（宿主层，「模型」功能区）。

职责边界：只展示模型、发出动作请求；反解与落盘都在 app/core 层。
面板不碰磁盘、不猜参数。

布局（用户 2026-11-14 第三版）：
    标题行：模型库  ·  N 个机型        [+ 新增模型…]
    列表  ：机型 · 部件构成（内置 5 型 + 用户自己加的）
    卡片  ：**左边缩略图、右边介绍**（图统一框尺寸，不会因原图比例忽大忽小）
    按钮  ：[移出]（仅自定义模型）              [载入模型]

为什么"载入"要单独的按钮/双击：选中只是看图，真正重建要起内核（0.5~2 s），
而且会顶掉当前算例——不能点错一行就把没保存的改动冲掉。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout, QWidget)

from host import theme
from host.widgets import ElidedLabel

# 缩略图统一框：所有机型的图都"填满再裁中"，视觉尺寸一致。
# 宽度压到 104：右栏只有 ~270 px，图太宽的话右边介绍会被挤成一列碎字。
THUMB_W, THUMB_H = 104, 76


def compact_parts(text):
    """把「机身 1 · 主翼 1 · …」压成「机身1·主翼1·…」，给窄卡片省一行。"""
    return (str(text or "").replace(" · ", "·").replace("　", "")
            .replace(" ", ""))


class LibraryPanel(QWidget):
    """模型库（内置机型 + 用户自定义模型）。"""

    askAddModel = Signal()                # 新增模型（选 .vsp3）
    askLoadModel = Signal(str, str)       # 模型 id, 显示名
    askRemoveModel = Signal(str)          # 模型 id（仅自定义）
    askOpenDir = Signal()                 # 打开自定义模型目录

    def __init__(self, parent=None):
        super().__init__(parent)
        self._models = []
        self._thumb_path = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(8)

        # ---- 标题行
        row = QHBoxLayout()
        row.setSpacing(6)
        self.lbl_title = QLabel("模型库")
        self.lbl_count = QLabel("—")
        row.addWidget(self.lbl_title)
        row.addWidget(self.lbl_count)
        row.addStretch(1)
        self.btn_add = QPushButton("+ 新增模型…")
        self.btn_add.setFixedHeight(26)
        self.btn_add.setStyleSheet("padding:2px 8px;")
        self.btn_add.setToolTip("把本地的 .vsp3 加进模型库（会复制一份到用户模型目录）")
        row.addWidget(self.btn_add)
        lay.addLayout(row)

        # ---- 列表
        self.lst = QListWidget()
        self.lst.setObjectName("ModelList")
        self.lst.setFixedHeight(150)
        self.lst.setAlternatingRowColors(True)
        self.lst.setSelectionMode(QAbstractItemView.SingleSelection)
        lay.addWidget(self.lst)

        # ---- 卡片：左图右文（只放"这是什么"，部件明细在下面的部件区）
        self.card = QFrame()
        self.card.setObjectName("ModelCard")
        h = QHBoxLayout(self.card)
        h.setContentsMargins(8, 8, 8, 8)
        h.setSpacing(10)
        self.lbl_thumb = QLabel("")
        self.lbl_thumb.setObjectName("ModelThumb")
        self.lbl_thumb.setFixedSize(THUMB_W, THUMB_H)
        self.lbl_thumb.setAlignment(Qt.AlignCenter)
        h.addWidget(self.lbl_thumb, 0, Qt.AlignTop)

        info = QVBoxLayout()
        info.setSpacing(2)
        self.lbl_name = QLabel("—")
        self.lbl_cat = QLabel("")
        self.lbl_sum = QLabel("")
        self.lbl_sum.setWordWrap(True)
        self.lbl_sum.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        info.addWidget(self.lbl_name)
        info.addWidget(self.lbl_cat)
        info.addSpacing(2)
        info.addWidget(self.lbl_sum, 1)
        h.addLayout(info, 1)
        lay.addWidget(self.card)

        # ---- 动作
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.btn_remove = QPushButton("移出")
        self.btn_remove.setFixedHeight(28)
        self.btn_remove.setStyleSheet("padding:3px 10px;")
        self.btn_remove.setToolTip("只删模型库里的这一份（自定义模型），不影响内置机型")
        row2.addWidget(self.btn_remove)
        row2.addStretch(1)
        self.btn_load = QPushButton("载入模型")
        self.btn_load.setDefault(True)
        self.btn_load.setFixedHeight(30)
        self.btn_load.setStyleSheet("padding:3px 12px;")
        row2.addWidget(self.btn_load)
        lay.addLayout(row2)

        # ---- 部件构成（用户 2026-11-14：从卡片里挪到下方空白区）
        self.parts_box = QFrame()
        self.parts_box.setObjectName("PartsBox")
        pv = QVBoxLayout(self.parts_box)
        pv.setContentsMargins(8, 8, 8, 8)
        pv.setSpacing(4)
        self.lbl_parts_title = QLabel("部件构成")
        pv.addWidget(self.lbl_parts_title)
        self.lbl_parts = QLabel("选一个机型看它有哪些部件、哪些被跳过。")
        self.lbl_parts.setWordWrap(True)
        self.lbl_parts.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.lbl_parts.setTextInteractionFlags(Qt.TextSelectableByMouse)
        pv.addWidget(self.lbl_parts, 1)
        lay.addWidget(self.parts_box, 1)

        # ---- 页脚：自定义模型存在哪（用户加完模型常问"文件跑哪去了"）
        self.lbl_dir = ElidedLabel("")
        self.lbl_dir.setWordWrap(False)
        row3 = QHBoxLayout()
        row3.setSpacing(6)
        row3.addWidget(self.lbl_dir, 1)
        self.btn_dir = QPushButton("打开模型目录")
        self.btn_dir.setFixedHeight(26)
        self.btn_dir.setStyleSheet("padding:1px 6px;")
        self.btn_dir.setToolTip("在资源管理器里打开自定义模型的存放位置")
        row3.addWidget(self.btn_dir)
        lay.addLayout(row3)

        # ---- 接线
        self.lst.itemSelectionChanged.connect(self._on_select)
        self.lst.itemDoubleClicked.connect(lambda _it: self._emit_load())
        self.btn_load.clicked.connect(self._emit_load)
        self.btn_add.clicked.connect(self.askAddModel.emit)
        self.btn_remove.clicked.connect(self._emit_remove)
        self.btn_dir.clicked.connect(self.askOpenDir.emit)

        self.apply_theme()
        self._sync_buttons()

    # ---------------------------------------------------------------- 数据

    def show_models(self, items, model_dir="", keep_selection=True):
        prev = self.current()
        prev_id = prev.get("id") if prev else None
        self._models = list(items or [])
        self.lst.blockSignals(True)
        self.lst.clear()
        for m in self._models:
            tag = "" if m.get("builtin") else "我的 · "
            name = "%s%s" % (tag, m.get("name") or m.get("id"))
            # 两行：第一行机型名，第二行"类别 · 部件数"。
            # 原来是"名字 · 机身2·主翼1·平尾1·垂尾1·短舱1·桨2"挤一行，
            # 字号调到 14 px 后被列表宽度截成"…·主翼1·平尾1·垂尾1·短舱…"
            # （2026-11-20 用户反馈）。部件清单在右侧卡片里本来就完整显示，
            # 这里只留最关键的概览，详细清单放在 tooltip。
            sub = []
            if m.get("category"):
                sub.append(str(m["category"]))
            if m.get("part_count"):
                sub.append("%d 个部件" % int(m["part_count"]))
            if m.get("skip_count"):
                sub.append("跳过 %d" % int(m["skip_count"]))
            txt = name + "\n" + " · ".join(sub) if sub else name
            it = QListWidgetItem(txt)
            it.setSizeHint(QSize(0, 48))
            it.setData(Qt.UserRole, m)
            tip = [m.get("summary") or "", m.get("notes") or ""]
            if m.get("parts"):
                tip.insert(0, "保留件：" + compact_parts(m["parts"]))
            if m.get("skip_count"):
                tip.append("已跳过 %d 件（未开发类型/附属件）" % m["skip_count"])
            it.setToolTip("\n".join(x for x in tip if x))
            self.lst.addItem(it)
        if self._models:
            row = 0
            if prev_id and keep_selection:
                row = next((i for i, m in enumerate(self._models)
                            if m.get("id") == prev_id), 0)
            self.lst.setCurrentRow(row)
        self.lst.blockSignals(False)
        n = len(self._models)
        mine = sum(1 for m in self._models if not m.get("builtin"))
        self.lbl_count.setText(
            ("%d 个机型" % n + ("（%d 个自定义）" % mine if mine else ""))
            if n else "没有机型")
        self.set_model_dir(model_dir)
        self._on_select()

    def set_model_dir(self, path):
        """页脚显示自定义模型的存放位置（用户可以自己去放/删文件）。"""
        self._model_dir = path or ""
        if not path:
            self.lbl_dir.setText("")
            self.btn_dir.setEnabled(False)
            return
        self.lbl_dir.setText("自定义模型：%s" % path)
        self.lbl_dir.setToolTip(path)
        self.btn_dir.setEnabled(True)

    def current(self):
        row = self.lst.currentRow()
        if row < 0 or row >= len(self._models):
            return None
        return self._models[row]

    def select_model(self, mid):
        for i, m in enumerate(self._models):
            if m.get("id") == mid:
                self.lst.setCurrentRow(i)
                return True
        return False

    # ---------------------------------------------------------------- 选中

    def _on_select(self):
        m = self.current()
        self._sync_buttons()
        if m is None:
            self.lbl_name.setText("—")
            self.lbl_cat.setText("")
            self.lbl_sum.setText("")
            self.lbl_parts.setText("选一个机型看它有哪些部件、哪些被跳过。")
            self._set_thumb(None)
            return
        self._set_thumb(m.get("thumb"))
        self.lbl_name.setText(m.get("name") or m.get("id"))
        self.lbl_cat.setText(
            (m.get("category") or "")
            + ("　·　我的模型" if not m.get("builtin") else ""))
        self.lbl_sum.setText(self._esc(m.get("summary") or ""))
        self.lbl_sum.setToolTip("\n".join(
            x for x in (m.get("summary"), m.get("notes"),
                        "载入后可改参数与部件；保存时才选目录") if x))
        self.lbl_parts.setText(self._parts_html(m))

    @staticmethod
    def _parts_html(m):
        """部件区正文：先列保留件，再列被跳过的件与原因。

        这一段原来挤在卡片右侧，右栏只有 ~140 px 宽，结论是折成一列碎字。
        挪到下方空白区后，宽度够了，可以一次把"有什么、缺什么、为什么缺"说清。
        """
        keep = m.get("keep_names") or []
        skips = m.get("skips") or []
        lines = []
        if keep:
            lines.append("<b>保留 %d 件</b>：%s" % (
                len(keep), " · ".join(keep)))
        elif not m.get("builtin"):
            lines.append("<b>部件按名字自动识别</b>（载入后才确定）")
        if skips:
            items = []
            for s in skips[:8]:
                why = (s.get("why") or "").split("：")[0]
                items.append("%s（%s）" % (s.get("geom"), why) if why
                             else s.get("geom"))
            more = "" if len(skips) <= 8 else "　等 %d 件" % len(skips)
            lines.append("<span style='color:%s'><b>跳过 %d 件</b>：%s%s</span>"
                         % ("#d29922", len(skips), " · ".join(items), more))
        if not lines:
            lines.append("载入后按名字识别部件。")
        return "<br><br>".join(lines)

    def _set_thumb(self, path):
        """统一尺寸缩略图：先等比放大到填满框，再居中裁切。

        直接用 KeepAspectRatio 会让不同比例的图显示成不同大小（用户看到的
        就是这样：有的宽、有的窄）。填满再裁，卡片观感才整齐。
        """
        self._thumb_path = path if path and os.path.isfile(path) else None
        if not self._thumb_path:
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("暂无缩略图")
            return
        pm = QPixmap(self._thumb_path)
        if pm.isNull():
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("图读取失败")
            return
        scaled = pm.scaled(THUMB_W, THUMB_H, Qt.KeepAspectRatioByExpanding,
                           Qt.SmoothTransformation)
        x = max(0, (scaled.width() - THUMB_W) // 2)
        y = max(0, (scaled.height() - THUMB_H) // 2)
        self.lbl_thumb.setText("")
        self.lbl_thumb.setPixmap(scaled.copy(x, y, THUMB_W, THUMB_H))

    def _emit_load(self):
        m = self.current()
        if m:
            self.askLoadModel.emit(m.get("id"), m.get("name") or m.get("id"))

    def _emit_remove(self):
        m = self.current()
        if m and not m.get("builtin"):
            self.askRemoveModel.emit(m.get("id"))

    @staticmethod
    def _esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))

    def _sync_buttons(self):
        m = self.current()
        self.btn_load.setEnabled(m is not None)
        self.btn_remove.setEnabled(bool(m) and not m.get("builtin"))

    # ---------------------------------------------------------------- 主题

    def apply_theme(self):
        self.lbl_title.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['HEAD']}px;"
            "font-weight:600;")
        self.lbl_count.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")
        self.lbl_name.setStyleSheet(
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['HEAD']}px;"
            "font-weight:600;")
        self.lbl_cat.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.lbl_sum.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.parts_box.setStyleSheet(
            f"QFrame#PartsBox{{background:{theme.BG1};"
            f"border:1px solid {theme.LINE};border-radius:6px;}}")
        # 小标题不能比它下面的内容还小（原来 12 < 13，读起来像抄错了）
        self.lbl_parts_title.setStyleSheet(
            f"color:{theme.TEXT_DIM};font-size:{theme.FONT_SIZES['DESC']}px;"
            "font-weight:600;")
        self.lbl_parts.setStyleSheet(
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['DESC']}px;")
        self.lbl_dir.setStyleSheet(
            f"color:{theme.TEXT_MUTE};font-size:{theme.FONT_SIZES['MICRO']}px;")
        self.lst.setStyleSheet(
            f"QListWidget{{background:{theme.BG1};border:1px solid {theme.LINE};"
            f"alternate-background-color:{theme.BG_ALT};"
            f"color:{theme.TEXT};font-size:{theme.FONT_SIZES['BODY']}px;}}"
            f"QListWidget::item{{padding:5px 6px;}}"
            f"QListWidget::item:selected{{background:{theme.BG_HOVER};"
            f"color:{theme.TEXT};}}")
        self.card.setStyleSheet(
            f"QFrame#ModelCard{{background:{theme.BG2};"
            f"border:1px solid {theme.LINE};border-radius:6px;}}")
        self.lbl_thumb.setStyleSheet(
            f"background:{theme.BG1};border:1px solid {theme.LINE};"
            f"border-radius:4px;color:{theme.TEXT_MUTE};"
            f"font-size:{theme.FONT_SIZES['MICRO']}px;")
