"""命令上下文与任务对象（应用层）。"""

from __future__ import annotations

import threading
import time
import uuid


class CancelToken:
    def __init__(self):
        self._flag = threading.Event()

    def cancel(self):
        self._flag.set()

    @property
    def canceled(self):
        return self._flag.is_set()


class Task:
    """一次异步任务。终态不可变（架构 §5.2）。"""

    PENDING, RUNNING, SUCCEEDED, FAILED, CANCELED, REJECTED = (
        "pending", "running", "succeeded", "failed", "canceled", "rejected")
    TERMINAL = (SUCCEEDED, FAILED, CANCELED, REJECTED)

    def __init__(self, command, params, base_revision, fn=None):
        self.id = "t-" + uuid.uuid4().hex[:8]
        self.command = command
        self.params = params
        self.base_revision = base_revision
        self.state = Task.PENDING
        self.percent = 0
        self.message = ""
        self.result = None
        self.error = None
        self.created_at = time.time()
        self.finished_at = None
        self._fn = fn
        self.cancel_token = CancelToken()

    def to_dict(self):
        return {
            "task_id": self.id,
            "command": self.command,
            "state": self.state,
            "percent": self.percent,
            "message": self.message,
            "base_revision": self.base_revision,
            "error": self.error,
            "result": self.result,
        }


class CommandContext:
    """注入而非全局（架构 §6.1）。"""

    def __init__(self, case, tasks=None, events=None, clock=None, config=None,
                 revision_cb=None):
        self.case = case
        self.tasks = tasks
        self.events = events
        self.clock = clock
        self.config = config or {}
        self._revision_cb = revision_cb
        self.cancel = CancelToken()

    @property
    def revision(self):
        return self.case.revision if self.case else 0

    def bump_revision(self):
        """唯一允许递增 revision 的入口。"""
        if self.case is None:
            return 0
        self.case.revision += 1
        if self.clock is not None and hasattr(self.clock, "now_iso"):
            self.case.updated_at = self.clock.now_iso()
        if self._revision_cb:
            self._revision_cb(self.case.revision)
        return self.case.revision

    def emit(self, topic, payload=None):
        if self.events is not None:
            self.events.emit(topic, payload or {})

    def log(self, level, text):
        if self.events is not None:
            self.events.emit("log.append", {"level": level, "text": text})
