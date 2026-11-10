# -*- coding: utf-8 -*-
"""顶部栏 + 新建对话框 + 文件菜单 出图（存到 shots/，供汇报用）。

跑法：QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 python tools\\ui_file_shots.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QPoint

from app.engine import Engine
from host import theme
from host.main_window import MainWindow, NewCaseDialog

OUT = os.path.join(ROOT, "shots")
if not os.path.isdir(OUT):
    os.makedirs(OUT)

app = QApplication([])
theme.init_app([])
eng = Engine()
win = MainWindow(eng, enable_3d=False)
win.resize(1280, 800)
win.show()
app.processEvents()

win._switch_theme("dark")
app.processEvents()
pm = win.grab()
pm.copy(0, 0, pm.width(), 94).save(os.path.join(OUT, "文件_顶部栏_深色.png"))

win._switch_theme("light")
app.processEvents()
pm = win.grab()
pm.copy(0, 0, pm.width(), 94).save(os.path.join(OUT, "文件_顶部栏_浅色.png"))

dlg = NewCaseDialog(win, base_dir=os.path.expanduser("~\\Documents"))
dlg.show()
app.processEvents()
dlg.grab().save(os.path.join(OUT, "文件_新建算例对话框.png"))
dlg.close()

# 文件菜单本身没有稳定的 QWidget 生命周期（PySide 侧取到的是临时包装），
# 出图只保留顶部栏与新建对话框；菜单内容由 ui_file_e2e 的条目检查覆盖。
print("saved:", OUT)
eng.shutdown()
