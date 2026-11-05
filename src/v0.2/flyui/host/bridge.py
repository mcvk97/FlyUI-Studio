"""桥接层：宿主与界面之间的唯一通道（架构 §5.1）。

纪律：槽函数内禁止 wait / join / sleep / 同步读大文件。
异步命令只投递，结果通过信号回推。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class Bridge(QObject):
    """把 Engine 的命令接口包装成 Qt 信号槽。"""

    event = Signal(str, dict)          # 所有内核事件

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        engine.events.subscribe(lambda topic, payload: self.event.emit(topic, payload))

    def call(self, name, params=None):
        """返回 {ok, result|error}。纯内存/微秒级命令直接返回结果；
        异步命令返回 task_id，进度通过 event 信号推送。"""
        return self.engine.call(name, params or {})
