"""FlyUI Studio 领域层：端口定义（抽象）。

依赖铁律：core 不认识任何上层，只在这里"声明"外部能力。
实现放在 infra/，由 app/engine.py 在装配时注入（本仓库没有 host/bootstrap.py）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@runtime_checkable
class CaseRepository(Protocol):
    """算例持久化：原子写 + 备份 + 迁移。"""

    def load(self, path: str): ...

    def save(self, case, path: str) -> None: ...

    def recover(self, path: str): ...


@runtime_checkable
class GeometryBackend(Protocol):
    """几何构建后端。解析几何与 OpenVSP 后端都实现它。"""

    name: str

    def available(self) -> bool: ...

    def build(self, case): ...


@runtime_checkable
class Clock(Protocol):
    def now_iso(self) -> str: ...


@runtime_checkable
class TaskRunner(Protocol):
    def submit(self, fn, *args, **kwargs): ...


@runtime_checkable
class EventBusPort(Protocol):
    def emit(self, topic: str, payload: dict) -> None: ...


@dataclass(frozen=True)
class LicenseState:
    """许可状态的只读快照（FR-LIC-01 的 state）。

    status:
      full      有效许可（或未启用授权体系）
      missing   没有许可文件 —— 按 FR-LIC-03 以全功能启动
      readonly  许可无效/过期/验签失败 —— 只读（可开、可看、可导出已有产物）
    unrestricted=True 表示不做功能限制（features 无意义）。
    """

    status: str = "missing"
    unrestricted: bool = True
    features: frozenset = frozenset()
    expires: str = None
    source: str = ""
    note: str = ""

    def allows(self, feature: str) -> bool:
        """功能是否放行。

        只读态一律拒绝：FR-LIC-06 规定超期转只读后"可开、可看、可导出已有产物，
        不可改模型、不可出新报告"。这里不能因为 features 里还写着 model_edit
        就放行——features 是"买了哪些功能"，readonly 是"现在还能不能用"。
        """
        if not feature:
            return True
        if self.status == "readonly":
            return False
        return self.unrestricted or feature in self.features


@runtime_checkable
class LicensePort(Protocol):
    """许可端口。core 只声明，infra 实现，host/app 装配。

    铁律（需求书 §4.9.3）：core 与 infra 的**业务代码**不得直接读许可文件；
    判定只允许出现在 app/dispatch.py 一处。
    """

    def state(self) -> LicenseState: ...

    def check(self, feature: str) -> bool: ...

    def explain(self, feature: str) -> str: ...
