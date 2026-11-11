"""分发器（应用层）：唯一的命令入口。

四件事：校验参数 → 授权判定 → 同步直接执行 / 异步提交任务 → 统一包 ok/error。
前端只认这个协议，不解析异常文本。

授权判定为什么必须在这里（需求书 §4.9.3 铁律 1）：
命令有 40 多条，散在命令里写 `if license` 的那一天，就再也无法审计
"到底哪些功能受限"，也无法保证单测在没有许可的环境下跑得通。
所以命令只声明 `feature`，判定只发生在这一处。
"""

from __future__ import annotations

import traceback

from app.ctx import CommandContext
from app.registry import REGISTRY
from core.errors import CommandError, error_from

ASYNC_HANDLERS = {
    "model.build": "app.commands.core_cmds:_build_worker",
    "check.run": "app.commands.check_cmds:_check_worker",
    "check.massprop": "app.commands.check_cmds:_massprop_worker",
    "export.vsp3": "app.commands.core_cmds:_export_worker",
    "export.stl": "app.commands.core_cmds:_stl_worker",
}


def _resolve_async(name):
    spec = ASYNC_HANDLERS.get(name)
    if not spec:
        raise CommandError(f"异步命令 {name} 未绑定执行体", code="E_INTERNAL",
                           fix="这是装配问题，请重启软件")
    mod_name, fn_name = spec.split(":")
    import importlib
    mod = importlib.import_module(mod_name)
    return getattr(mod, fn_name)


class Dispatcher:
    def __init__(self, ctx_factory, tasks, events=None, license=None, undo=None):
        """ctx_factory() -> CommandContext，每次调用拿最新 case。"""
        self._ctx_factory = ctx_factory
        self.tasks = tasks
        self.events = events
        self.license = license
        self.undo = undo
        self.calls = 0
        self.license_ledger = []      # 许可判定台账（FR-LIC-10）

    # ---------- 授权 ----------

    def license_state(self):
        return self.license.state() if self.license is not None else None

    def _check_license(self, cmd):
        """返回 None 表示放行，否则返回错误 dict。"""
        feature = getattr(cmd, "feature", None)
        if not feature or self.license is None:
            return None
        st = self.license.state()
        allowed = st.allows(feature)
        self.license_ledger.append({
            "command": cmd.name, "feature": feature,
            "allowed": allowed, "status": st.status,
            "note": st.note,
        })
        if len(self.license_ledger) > 200:
            del self.license_ledger[:100]
        if allowed:
            return None
        if self.events is not None:
            self.events.emit("log.append", {
                "level": "warn",
                "text": f"授权拦截：{cmd.name} 需要 {feature}（状态 {st.status}）"})
        e = error_from("E_LICENSE_REQUIRED",
                       detail={"command": cmd.name, "feature": feature,
                               "status": st.status},
                       fix="导入有效许可后重试；已有算例与产物仍可打开与导出")
        return e.to_dict()

    # ---------- 调用 ----------

    def call(self, name, params=None):
        """前端唯一入口。永不抛异常，返回值恒为 {ok, result|error}。"""
        self.calls += 1
        try:
            cmd = REGISTRY.get(name)
            args = cmd.validate(params)
            ctx = self._ctx_factory()

            denied = self._check_license(cmd)
            if denied is not None:
                return {"ok": False, "error": denied}

            if cmd.is_async:
                base_rev = ctx.case.revision if ctx.case else 0
                ctx.base_revision = base_rev
                fn = _resolve_async(name)
                # 参数要带进任务线程：TaskRunner 的执行签名是 fn(ctx, progress)，
                # 用闭包包一层，避免把 args 塞进共享 ctx 造成并发覆盖。
                if args:
                    def _bound(c, p, _fn=fn, _args=dict(args)):
                        return _fn(c, p, **_args)
                    fn = _bound
                task = self.tasks.submit(name, fn, ctx, base_rev, params=args)
                return {"ok": True, "result": {"task_id": task.id, "state": task.state}}

            snapshot = None
            if cmd.mutates and self.undo is not None and ctx.case is not None:
                snapshot = ctx.case.to_dict()      # 修改前快照（撤销用）

            result = cmd.handler(ctx, **args)
            if snapshot is not None:
                self.undo.push(snapshot, cmd.summary or name)
            return {"ok": True, "result": result}
        except CommandError as e:
            return {"ok": False, "error": e.to_dict()}
        except Exception as e:                                  # 兜底
            if self.events is not None:
                self.events.emit("log.append", {
                    "level": "error",
                    "text": f"{name} 内部错误：{type(e).__name__}: {e}"})
            return {"ok": False, "error": {
                "code": "E_INTERNAL", "message": f"内部错误：{type(e).__name__}",
                "fix": "已记录日志，请附带日志联系技术支持",
                "detail": {"trace": traceback.format_exc().splitlines()[-3:]},
                "retriable": False}}

    def schema(self):
        return REGISTRY.schema()
