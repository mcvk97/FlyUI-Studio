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


# ---------------------------------------------------------------- 预留端口
# 以下三个端口只有定义、没有实现，用于**占住位置**：
# 需求已写清（FR-NL / FR-OPT / FR-AST），但按用户决定暂缓开发。
# 现在把契约固定下来，以后接实现时只写 infra + 命令，不动 core 的调用方。
#
# 约定（不要擅自更改形状，改了就是破坏契约）：
#   * 所有方法只接受/返回纯数据（dict / dataclass），不返回 OpenVSP 对象
#   * 不在这里做任何 IO 或算法，实现一律放 infra/


@dataclass(frozen=True)
class AssetItem:
    """资产条目的元信息。模型库与模板库是同一类（用户 2026-11-06 确认）。"""

    id: str
    name: str
    kind: str = "model"          # model | template | params
    path: str = ""               # 资产包内相对路径（.vsp3 或算例包）
    summary: str = ""
    tags: tuple = ()
    version: str = ""
    source: str = ""             # 来源与编制依据，FR-AST-10 要求可追溯


@runtime_checkable
class AssetPort(Protocol):
    """专业资产层（FR-AST）。**未实现，仅占位。**

    调用方约定：先经 LicensePort.check("professional") 才可调用本端口；
    资产包是否加密由实现决定，界面层不得直接访问资产目录。
    """

    def list_items(self, kind: str = "model") -> list: ...

    def load_case(self, item_id: str, target_path: str): ...

    def query_params(self, scope: str) -> dict: ...


@dataclass(frozen=True)
class NlIntent:
    """自然语言解析结果（FR-NL-05 的预览数据）。"""

    text: str = ""
    changes: tuple = ()          # ((component_id, param_key, old, new, unit), ...)
    ambiguous: tuple = ()        # 歧义候选，非空时必须让用户选，不得猜测
    error: str = ""              # 非空表示解析失败，changes 应为空


@runtime_checkable
class NlPort(Protocol):
    """自然语言驱动（FR-NL）。**未实现，仅占位。**

    调用方约定：解析结果必须先预览、用户确认后才可落到 model.setParam；
    一次解析对应的多条改动要能被一次撤销（FR-NL-07）。
    """

    def parse(self, text: str, case) -> NlIntent: ...


@dataclass(frozen=True)
class OptimizeCandidate:
    """优化候选方案（FR-OPT-06）。只作为结果展示，不自动应用。"""

    params: dict = None
    objective: float = None
    objective_name: str = ""
    violations: tuple = ()
    delta: dict = None


@runtime_checkable
class OptimizerPort(Protocol):
    """参数优化（FR-OPT）。**未实现，仅占位。**

    调用方约定：评估必须复用 GeometryBackend.build，不得另起一套算法；
    结果只给候选表，应用由用户显式触发。
    """

    def optimize(self, case, spec: dict, progress=None, cancel=None) -> list: ...

