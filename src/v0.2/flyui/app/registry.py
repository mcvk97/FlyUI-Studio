"""命令注册表与参数声明（应用层）。

一处声明，四处受益：运行前校验 / 前端表单 / 文档生成 / Agent 调用。
"""

from __future__ import annotations

import inspect

from core.errors import CommandError

_MISSING = object()


class Param:
    """一个参数声明。"""

    __slots__ = ("type", "required", "default", "unit", "min", "max",
                 "choices", "desc", "cn")

    def __init__(self, type=str, required=False, default=_MISSING, unit=None,
                 min=None, max=None, choices=None, desc="", cn=None):
        self.type = type
        self.required = required
        self.default = default
        self.unit = unit
        self.min = min
        self.max = max
        self.choices = choices
        self.desc = desc
        self.cn = cn or desc

    def to_schema(self):
        return {
            "type": "any" if self.type is None else {
                str: "string", float: "number", int: "integer", bool: "boolean"}.get(
                self.type, "string"),
            "required": bool(self.required),
            "default": None if self.default is _MISSING else self.default,
            "unit": self.unit,
            "min": self.min,
            "max": self.max,
            "choices": list(self.choices) if self.choices else None,
            "description": self.desc,
            "label": self.cn,
        }

    def coerce(self, name, value):
        """类型校验 + 归一。不做范围校验（由命令自身按专业口径做）。

        type=None 表示"原样传递"：同一个参数既可以是数值也可以是选项文本
        （如 model.setParam 的 value），在这里强转会把 "NACA 2412" 打成错误。
        """
        if value is None:
            if self.required:
                raise CommandError(f"参数“{self.cn}”不能为空", code="E_PARAM_MISSING",
                                   detail={"param": name}, fix="填写该参数")
            return None
        if self.type is None:
            return value
        if not self.required and isinstance(value, str) and not value.strip():
            return None
        try:
            if self.type is bool:
                if isinstance(value, str):
                    return value.strip().lower() in ("1", "true", "yes", "是")
                return bool(value)
            if self.type is int:
                f = float(value)
                if f != int(f):
                    raise ValueError
                return int(f)
            if self.type is float:
                return float(value)
            return str(value)
        except (TypeError, ValueError):
            raise CommandError(
                f"参数“{self.cn}”类型不符（期望 {'整数' if self.type is int else '数值' if self.type is float else '文字'}）",
                code="E_PARAM_TYPE", detail={"param": name, "value": value},
                fix="按要求填写参数类型")


class Command:
    """一条命令的完整契约。

    feature : 授权功能位（FR-LIC-02）。空 = 免费可用；判定只在分发器一处。
    mutates : 是否修改算例状态（决定要不要进撤销栈）。
    """

    def __init__(self, name, handler, params=None, summary="", returns=None,
                 errors=None, async_=False, version=1, feature=None, mutates=False):
        self.name = name
        self.handler = handler
        self.params = params or {}
        self.summary = summary
        self.returns = returns or {}
        self.errors = errors or []
        self.is_async = async_
        self.version = version
        self.feature = feature
        self.mutates = mutates

    def validate(self, raw):
        """校验入参，返回可直接 **展开 的 dict。未声明的键 → E_PARAM_UNKNOWN。"""
        raw = dict(raw or {})
        unknown = [k for k in raw if k not in self.params]
        if unknown:
            raise CommandError(
                f"命令 {self.name} 不接受参数：{', '.join(unknown)}",
                code="E_PARAM_UNKNOWN", detail={"unknown": unknown},
                fix="刷新界面以获取最新的参数定义")
        out = {}
        for name, p in self.params.items():
            if name in raw:
                out[name] = p.coerce(name, raw[name])
            elif p.required:
                raise CommandError(
                    f"缺少必填参数“{p.cn}”", code="E_PARAM_MISSING",
                    detail={"param": name}, fix="填写该参数")
            elif p.default is not _MISSING:
                out[name] = p.default
            else:
                out[name] = None
        return out

    def to_schema(self):
        return {
            "name": self.name,
            "version": self.version,
            "summary": self.summary,
            "async": self.is_async,
            "feature": self.feature,
            "mutates": self.mutates,
            "params": {k: p.to_schema() for k, p in self.params.items()},
            "returns": self.returns,
            "errors": self.errors,
        }


class Registry:
    def __init__(self):
        self._cmds = {}

    def register(self, cmd: Command):
        if cmd.name in self._cmds:
            raise RuntimeError(f"命令重复注册：{cmd.name}")
        self._cmds[cmd.name] = cmd
        return cmd

    def get(self, name):
        cmd = self._cmds.get(name)
        if cmd is None:
            raise CommandError(f"未知命令：{name}", code="E_PARAM_UNKNOWN",
                               detail={"command": name},
                               fix="刷新界面，或检查插件版本是否与本版本兼容")
        return cmd

    def all(self):
        return dict(self._cmds)

    def schema(self):
        return [c.to_schema() for c in self._cmds.values()]

    def count(self):
        return len(self._cmds)


# 全局注册表（测试可 reset）
REGISTRY = Registry()


def command(name, summary="", params=None, returns=None, errors=None,
            async_=False, version=1, feature=None, mutates=False):
    """装饰器：把函数注册为命令。签名固定为 def h(ctx, **declared)。"""

    def deco(fn):
        sig = inspect.signature(fn)
        if not sig.parameters:
            raise RuntimeError(f"命令 {name} 必须以 ctx 作为第一个参数")
        REGISTRY.register(Command(
            name=name, handler=fn, params=params, summary=summary,
            returns=returns, errors=errors, async_=async_, version=version,
            feature=feature, mutates=mutates))
        return fn

    return deco
