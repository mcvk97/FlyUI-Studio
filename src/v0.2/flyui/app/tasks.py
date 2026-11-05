"""任务调度器（应用层）。

M1 形态：单工作线程串行执行（OpenVSP 非线程安全，天然串行）。
进程隔离（infra/worker）在 M2 接入，接口保持不变。
"""

from __future__ import annotations

import queue
import threading
import traceback

from app.ctx import Task
from core.errors import CommandError


class TaskRunner:
    def __init__(self, events=None, max_queue=8, clock=None):
        self.events = events
        self.max_queue = max_queue
        self.clock = clock
        self._q = queue.Queue()
        self._tasks = {}
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._loop, name="task-runner", daemon=True)
        self._thread.start()

    # ---------- 对外 ----------

    def submit(self, command_name, fn, ctx, base_revision, params=None):
        """提交任务。队列满 → 立即 rejected（不入队、无副作用）。"""
        task = Task(command_name, params or {}, base_revision, fn=fn)
        with self._lock:
            if self._q.qsize() >= self.max_queue:
                task.state = Task.REJECTED
                task.error = {"code": "E_STATE_CONFLICT",
                              "message": f"已有 {self._q.qsize()} 个任务在跑，稍后再试",
                              "fix": "等待当前任务完成", "detail": {}, "retriable": True}
                self._tasks[task.id] = task
                self._emit("task.failed", task)
                return task
            self._tasks[task.id] = task

        def progress(percent, message=""):
            task.percent = int(percent)
            task.message = message
            self._emit("task.progress", task)

        self._q.put((task, fn, ctx, progress))
        self._emit("task.queued", task)
        return task

    def get(self, task_id):
        t = self._tasks.get(task_id)
        if t is None:
            raise CommandError("任务不存在", code="E_NOT_FOUND",
                               detail={"task_id": task_id}, fix="刷新任务列表")
        return t

    def cancel(self, task_id):
        t = self.get(task_id)
        if t.state in Task.TERMINAL:
            return t
        t.cancel_token.cancel()
        if t.state == Task.PENDING:
            t.state = Task.CANCELED
            self._emit("task.failed", t)
        return t

    def list(self):
        return [t.to_dict() for t in list(self._tasks.values())]

    def busy(self):
        with self._lock:
            return any(t.state == Task.RUNNING for t in self._tasks.values())

    # ---------- 内部 ----------

    def _emit(self, topic, task):
        if self.events is not None:
            self.events.emit(topic, task.to_dict())

    def _loop(self):
        while True:
            task, fn, ctx, progress = self._q.get()
            if task.state == Task.CANCELED:
                continue
            task.state = Task.RUNNING
            ctx.cancel = task.cancel_token
            self._emit("task.started", task)
            try:
                result = fn(ctx, progress)
                if task.cancel_token.canceled:
                    task.state = Task.CANCELED
                    self._emit("task.failed", task)
                else:
                    task.result = result
                    task.state = Task.SUCCEEDED
                    task.percent = 100
                    self._emit("task.finished", task)
            except CommandError as e:
                task.error = e.to_dict()
                task.state = Task.FAILED
                self._emit("task.failed", task)
            except Exception as e:                     # 兜底：不得让线程死掉
                task.error = {
                    "code": "E_INTERNAL",
                    "message": f"内部错误：{type(e).__name__}",
                    "fix": "已记录日志，请附带日志联系技术支持",
                    "detail": {"trace": traceback.format_exc().splitlines()[-3:]},
                    "retriable": False,
                }
                task.state = Task.FAILED
                self._emit("task.failed", task)
            finally:
                task.finished_at = self.clock.now_ts() if hasattr(self.clock, "now_ts") else None
