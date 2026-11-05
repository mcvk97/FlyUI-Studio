"""事件总线（应用层）。允许丢失，状态以 task.status / case.info 为准。"""

from __future__ import annotations


class EventBus:
    def __init__(self):
        self._subs = []

    def subscribe(self, fn):
        self._subs.append(fn)
        return fn

    def emit(self, topic, payload=None):
        payload = payload or {}
        for fn in list(self._subs):
            try:
                fn(topic, payload)
            except Exception:      # 订阅者出错不得影响总线
                pass
