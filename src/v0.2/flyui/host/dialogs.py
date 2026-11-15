"""中文按钮的弹窗（宿主层统一入口）。

为什么不用 `QMessageBox.question(...)` 的静态方法：那套按钮文字来自
Qt 自带的翻译文件（`qtbase_zh_CN.qm`），而本机的 runtime 里
`PySide6/translations/` 是空的（打包时裁掉了）——于是界面上出现
「Save / Discard / Cancel」这种英文按钮（2026-11-14 用户截图）。

这里自己建 QMessageBox 并**显式**给按钮中文名，不依赖任何翻译资源。

约定：
- 主操作（保存/继续）用 `AcceptRole`，危险操作（不保存/删除）用
  `DestructiveRole`，取消用 `RejectRole`，Esc 一律等同取消。
- `FLYUI_NO_MODAL=1` 时**不弹窗**，直接返回默认结果——验收脚本靠这条
  避免挂死（无界面模式没人会去点按钮）。
"""

from __future__ import annotations

import os

from PySide6.QtWidgets import QMessageBox


def no_modal():
    return os.environ.get("FLYUI_NO_MODAL") == "1"


def _box(parent, title, text, detail="", icon=QMessageBox.Information):
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(text)
    if detail:
        box.setInformativeText(detail)
    return box


def info(parent, title, text, detail="", ok_text="知道了"):
    """提示（一个按钮）。"""
    if no_modal():
        return
    box = _box(parent, title, text, detail, QMessageBox.Information)
    box.addButton(ok_text, QMessageBox.AcceptRole)
    box.setEscapeButton(box.buttons()[0])
    box.exec()


def warn(parent, title, text, detail="", ok_text="知道了"):
    """警告（一个按钮）。"""
    if no_modal():
        return
    box = _box(parent, title, text, detail, QMessageBox.Warning)
    box.addButton(ok_text, QMessageBox.AcceptRole)
    box.setEscapeButton(box.buttons()[0])
    box.exec()


def ask(parent, title, text, detail="", yes_text="继续", no_text="取消",
        default_yes=True, danger=False):
    """二选一，返回 True = 选了肯定项。

    `danger=True` 时把肯定项标成危险动作（用于"删掉/覆盖"这类）。
    """
    if no_modal():
        return default_yes
    box = _box(parent, title, text, detail,
               QMessageBox.Warning if danger else QMessageBox.Question)
    role = QMessageBox.DestructiveRole if danger else QMessageBox.AcceptRole
    b_yes = box.addButton(yes_text, role)
    b_no = box.addButton(no_text, QMessageBox.RejectRole)
    box.setDefaultButton(b_yes if default_yes else b_no)
    box.setEscapeButton(b_no)
    box.exec()
    return box.clickedButton() is b_yes


def ask_save(parent, title, text, detail=""):
    """保存 / 不保存 / 取消。返回 "save" / "discard" / "cancel"。

    这是"要不要先存一下"的唯一口径：换算例、关窗口都走它，
    保证三处提示的按钮顺序与措辞一致。
    """
    if no_modal():
        return "discard"           # 无人值守：当作不保存，别去弹目录选择
    box = _box(parent, title, text, detail, QMessageBox.Question)
    b_save = box.addButton("保存", QMessageBox.AcceptRole)
    b_discard = box.addButton("不保存", QMessageBox.DestructiveRole)
    b_cancel = box.addButton("取消", QMessageBox.RejectRole)
    box.setDefaultButton(b_save)
    box.setEscapeButton(b_cancel)
    box.exec()
    got = box.clickedButton()
    if got is b_save:
        return "save"
    if got is b_discard:
        return "discard"
    return "cancel"
