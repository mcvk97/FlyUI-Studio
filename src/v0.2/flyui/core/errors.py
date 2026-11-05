"""FlyUI Studio 领域层：错误类型与稳定错误码。

零依赖、零 IO。错误码是稳定契约，前端与插件按码分支，不解析文案。
新增码必须同时更新 docs/命令参考.md 与前端映射。
"""

from __future__ import annotations


class CommandError(Exception):
    """全部命令错误的唯一载体。

    code      : 稳定错误码（见 ERRORS），前端按此分支
    message   : 面向用户的中文说明
    fix       : 可执行的修复建议（显示在错误条，可一键记入台账）
    detail    : 结构化上下文（部件 id、参数名等），可为 None
    retriable : 是否允许"重试"（重试会生成新 task_id）
    """

    def __init__(self, message, code="E_INTERNAL", detail=None, fix=None, retriable=False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}
        self.fix = fix
        self.retriable = retriable

    def to_dict(self):
        return {
            "code": self.code,
            "message": self.message,
            "fix": self.fix,
            "detail": self.detail,
            "retriable": self.retriable,
        }

    def __str__(self):
        return f"[{self.code}] {self.message}"


# 错误码 → (中文含义, 默认修复建议, 可重试)
ERRORS = {
    "E_PARAM_MISSING": ("缺少必填参数", "检查命令调用是否漏传字段", False),
    "E_PARAM_TYPE": ("参数类型不符", "检查参数类型（数字/文字/开关）", False),
    "E_PARAM_RANGE": ("参数超出允许范围", "按提示范围修正数值", False),
    "E_PARAM_UNKNOWN": ("未声明的参数或未知命令", "检查命令名与参数名是否为当前版本支持", False),
    "E_UNIT": ("单位不一致或缺失", "统一使用米制（m / kg），或先切换单位制", False),
    "E_STATE_CONFLICT": ("当前状态不允许该操作", "保存或重新打开算例后重试", False),
    "E_NOT_FOUND": ("对象不存在", "刷新部件树，确认对象未被删除", False),
    "E_DEP_MISSING": ("可选依赖缺失，相关功能已降级", "安装 OpenVSP 或对应外部工具后重试", False),
    "E_LICENSE_REQUIRED": ("该功能未授权", "导入有效许可后重试；已有算例与产物仍可打开与导出", False),
    "E_TIMEOUT": ("计算超时已被终止", "减小网格密度或降低精度后重试", True),
    "E_CANCELED": ("操作已被取消", "可重新发起", True),
    "E_WORKER_CRASHED": ("计算进程异常退出，已自动重启", "可直接重试，若反复出现请联系技术支持", True),
    "E_EXTERNAL": ("外部工具返回错误", "查看日志中外部工具的原始输出", True),
    "E_IO": ("磁盘或文件读写失败", "检查路径是否存在、是否只读、磁盘空间是否充足", False),
    "E_INTERNAL": ("内部错误", "已记录到台账，请附带日志联系技术支持", False),
}


def error_from(code, message=None, **kwargs):
    """按错误码造一个 CommandError，文案缺省用 ERRORS 表。"""
    meaning, fix, retriable = ERRORS.get(code, ERRORS["E_INTERNAL"])
    return CommandError(
        message or meaning,
        code=code,
        fix=kwargs.pop("fix", fix),
        retriable=kwargs.pop("retriable", retriable),
        **kwargs,
    )
