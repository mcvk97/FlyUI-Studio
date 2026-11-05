"""引擎装配（应用层，无 Qt）。

CI、--headless-demo、验收脚本都走这里；宿主进程复用同一套装配逻辑，
只是在其上再叠视图层。这样"界面里能跑"和"命令行能跑"永远是同一套行为。
"""

from __future__ import annotations

import os
import tempfile

from app.ctx import CommandContext
from app.dispatch import Dispatcher
from app.events import EventBus
from app.tasks import TaskRunner
from app.undo import UndoStack
from infra.case_repo import JsonCaseRepository
from infra.clock import SystemClock
from infra.license.local import make_license
from infra.meshio import ObjMeshIO
import app.commands.core_cmds  # noqa: F401  注册命令


class Engine:
    """一次会话的完整内核。"""

    def __init__(self, workdir=None, clock=None, backend=None, license_path=None):
        self.clock = clock or SystemClock()
        self.events = EventBus()
        self.repo = JsonCaseRepository(clock=self.clock)
        self._workdir = workdir or os.path.join(tempfile.gettempdir(), "flyui-work")
        os.makedirs(self._workdir, exist_ok=True)
        self.mesh_io = ObjMeshIO(self._workdir)
        self.tasks = TaskRunner(events=self.events, clock=self.clock)
        self.log_lines = []
        self.case = None
        self.geometry = self._make_backend(backend)
        self.undo = UndoStack()
        self.license = make_license(license_path, clock=self.clock)
        # 会话级 ctx：所有命令共用，命令内替换 case 即刻生效
        self.ctx = CommandContext(
            case=None,
            tasks=self.tasks,
            events=self.events,
            clock=self.clock,
            config={"repo": self.repo, "mesh_io": self.mesh_io,
                    "log_lines": self.log_lines,
                    "geometry_backend": self.geometry,
                    "backend_name": self.geometry.name,
                    "undo": self.undo,
                    "license": self.license},
        )
        self.events.subscribe(self._on_event)
        self.dispatcher = Dispatcher(self._make_ctx, self.tasks, self.events,
                                     license=self.license, undo=self.undo)
        # 命令里要查台账（app.license），装配完成后回填，避免循环引用
        self.ctx.config["dispatcher"] = self.dispatcher

    # ---------- 装配 ----------

    def _make_backend(self, kind):
        """几何后端选择。默认解析预览，显式指定 openvsp 才走内核。

        默认值保持解析预览，是为了让「没有 OpenVSP 的机器」也能开软件——
        内核起不来时降级，而不是启动失败。
        """
        if kind == "openvsp":
            from infra.geometry.vsp_backend import VspGeometryBackend
            return VspGeometryBackend(on_event=self.events.emit)
        from infra.geometry.analytic_backend import AnalyticGeometryBackend
        return AnalyticGeometryBackend(on_event=self.events.emit)

    def use_backend(self, kind):
        """切换后端（界面菜单与验收脚本用）。切换时把旧内核关掉，不留孤儿进程。"""
        if self.geometry.name == kind:
            return self.geometry.name
        old = self.geometry
        self.geometry = self._make_backend(kind)
        self.ctx.config["geometry_backend"] = self.geometry
        self.ctx.config["backend_name"] = self.geometry.name
        shutdown = getattr(old, "shutdown", None)
        if callable(shutdown):
            shutdown()
        self.events.emit("backend.changed", {"name": self.geometry.name})
        return self.geometry.name

    def shutdown(self):
        shutdown = getattr(self.geometry, "shutdown", None)
        if callable(shutdown):
            shutdown()

    def _make_ctx(self):
        return self.ctx

    def _on_event(self, topic, payload):
        if topic == "log.append":
            line = f"[{payload.get('level', 'info')}] {payload.get('text', '')}"
            self.log_lines.append(line)
            if len(self.log_lines) > 500:
                del self.log_lines[:100]
        if topic == "case.opened":
            self.case = self.ctx.case

    def call(self, name, params=None):
        res = self.dispatcher.call(name, params)
        self.case = self.ctx.case
        return res

    def license_state(self):
        return self.dispatcher.license_state()

    # ---------- 便捷方法 ----------

    def new_case(self, name="未命名算例", template="ga", path=None):
        p = {"name": name, "template": template}
        if path:
            p["path"] = path
        return self.call("case.new", p)

    def build_sync(self, timeout=30.0):
        """同步跑一次重建，返回任务终态（验收脚本用）。"""
        r = self.call("model.build", {})
        if not r["ok"]:
            return r
        tid = r["result"]["task_id"]
        import time
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = self.call("task.status", {"task_id": tid})["result"]
            if st["state"] in ("succeeded", "failed", "canceled", "rejected"):
                return {"ok": st["state"] == "succeeded", "task": st}
            time.sleep(0.01)
        return {"ok": False, "task": {"state": "timeout"}}

    def last_log(self, n=20):
        return self.log_lines[-n:]
