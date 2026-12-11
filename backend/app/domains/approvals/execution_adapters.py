"""EC-042 执行 Adapter 协议、注册表与 Demo 实现。

边界：
- Adapter 只接收已校验的 `ExecutionRequest`，不持有 Session、不直接读写数据库；
- 不生成或执行任意 SQL / Shell，不绕过审批；
- 真实平台适配器必须显式注册，并通过 `settings.EXECUTION_ADAPTER` 单独启用与验收；
- 默认只注册 Demo Adapter，它不产生任何外部副作用。
"""

import uuid
from typing import Protocol, runtime_checkable

from app.domains.approvals.execution_schemas import (
    ExecutionAdapterUnavailableError,
    ExecutionRequest,
    ExecutionResult,
)
from app.models_approval import ApprovalActionType


@runtime_checkable
class ExecutionAdapter(Protocol):
    """执行适配器契约。"""

    key: str

    def supports(self, action_type: ApprovalActionType) -> bool: ...

    def execute(self, request: ExecutionRequest) -> ExecutionResult: ...


class ExecutionAdapterRegistry:
    """按 key 注册与查找 Adapter；重复 key 直接拒绝。"""

    def __init__(self) -> None:
        self._adapters: dict[str, ExecutionAdapter] = {}

    def register(self, adapter: ExecutionAdapter) -> None:
        if adapter.key in self._adapters:
            raise ValueError(f"adapter already registered: {adapter.key}")
        self._adapters[adapter.key] = adapter

    def get(self, key: str) -> ExecutionAdapter:
        adapter = self._adapters.get(key)
        if adapter is None:
            raise ExecutionAdapterUnavailableError(f"执行适配器未启用: {key}")
        return adapter

    def keys(self) -> list[str]:
        return sorted(self._adapters)


class DemoExecutionAdapter:
    """Demo 适配器：不触碰任何真实平台，只返回可回放的确定性结果。"""

    key = "demo"

    def supports(self, action_type: ApprovalActionType) -> bool:
        return action_type in {
            ApprovalActionType.price_adjust,
            ApprovalActionType.promotion_publish,
        }

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        external_ref = f"demo-{request.action_type.value}-{uuid.uuid4().hex[:12]}"
        return ExecutionResult.succeeded(
            external_ref=external_ref,
            response_summary={
                "adapter": self.key,
                "action_type": request.action_type.value,
                "target_type": request.target_type.value,
                "target_id": str(request.target_id),
                # 只回显期望变更，不代表任何平台真实已生效
                "applied": request.payload.get("after", {}),
                "note": "Demo Adapter 未对接真实平台，记录的是期望变更而非平台回执",
            },
        )


registry = ExecutionAdapterRegistry()
registry.register(DemoExecutionAdapter())
