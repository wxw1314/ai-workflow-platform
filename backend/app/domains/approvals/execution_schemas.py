"""EC-042 受控执行契约：Adapter 输入/输出、API 请求响应体、目标字段白名单。

关键约束：
- 执行参数只允许白名单字段（`price_adjust` → `price`，`promotion_publish` → `status`），
  其他字段一律拒绝，防止把未审批的内容夹带执行。
- Adapter 只能返回三种结果：succeeded / failed / unknown；
  `unknown` 表示第三方结果不确定，调用方必须先查询，不得自动重新提交。
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import Field
from sqlmodel import SQLModel

from app.models_approval import (
    ApprovalActionType,
    ApprovalTargetType,
    ExecutionStatus,
)

MAX_IDEMPOTENCY_KEY_LENGTH = 128
MAX_PAGE_LIMIT = 100

# 每种动作允许出现在 payload.before/after 的字段
ALLOWED_TARGET_FIELDS: dict[ApprovalActionType, frozenset[str]] = {
    ApprovalActionType.price_adjust: frozenset({"price"}),
    ApprovalActionType.promotion_publish: frozenset({"status"}),
}


class ExecutionValidationError(ValueError):
    """执行前置校验失败（幂等键非法、参数越界、Adapter 不支持该动作）。"""


class ExecutionTargetChangedError(Exception):
    """目标对象在执行前已变化或不存在，审批内容不再成立。"""


class ExecutionAdapterUnavailableError(Exception):
    """未注册或未启用的 Adapter。"""


class ExecutionConflictError(Exception):
    """同一审批已有执行在进行中，或幂等键与请求不匹配。"""


@dataclass(frozen=True)
class ExecutionRequest:
    """传给 Adapter 的只读参数；不含任何凭据。"""

    request_id: uuid.UUID
    owner_id: uuid.UUID
    action_type: ApprovalActionType
    target_type: ApprovalTargetType
    target_id: uuid.UUID
    payload: dict[str, Any]
    idempotency_key: str


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    external_ref: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    response_summary: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def succeeded(
        cls, *, external_ref: str | None = None, response_summary: dict | None = None
    ) -> ExecutionResult:
        return cls(
            status=ExecutionStatus.succeeded,
            external_ref=external_ref,
            response_summary=response_summary or {},
        )

    @classmethod
    def failed(cls, *, error_code: str, error_message: str) -> ExecutionResult:
        return cls(
            status=ExecutionStatus.failed,
            error_code=error_code,
            error_message=error_message[:500],
        )

    @classmethod
    def unknown(cls, *, error_code: str, error_message: str) -> ExecutionResult:
        return cls(
            status=ExecutionStatus.unknown,
            error_code=error_code,
            error_message=error_message[:500],
        )


class ExecutionCreate(SQLModel):
    """执行请求体；幂等键省略时按审批请求 id 生成。"""

    idempotency_key: str | None = Field(
        default=None, min_length=1, max_length=MAX_IDEMPOTENCY_KEY_LENGTH
    )
    adapter_key: str | None = Field(default=None, max_length=32)


class ExecutionPublic(SQLModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    request_id: uuid.UUID
    idempotency_key: str
    adapter_key: str
    status: ExecutionStatus
    attempt: int
    external_ref: str | None
    request_summary: dict[str, Any]
    response_summary: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    started_at: datetime
    finished_at: datetime | None
    created_at: datetime


class ExecutionsPublic(SQLModel):
    data: list[ExecutionPublic]
    count: int
