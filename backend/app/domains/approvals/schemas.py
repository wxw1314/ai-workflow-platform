"""EC-041 审批域契约：请求体、响应体与 payload 规范化。

payload 规范化规则（决定 hash，进而决定「内容是否被改过」）：

1. 顶层固定 `before` / `after` 两个字典，分别代表变更前值与变更后值。
2. 只允许 JSON 原生类型：str、int、bool、None、list、dict。
   **不接受 float**——金额必须以字符串保存（`"110.00"`），否则二进制浮点
   往返后可能改变文本表示，导致同一笔金额算出不同 hash。
3. 键顺序不参与 hash：规范化时按键排序、无多余空白。
4. 深度 ≤ 4、序列化后 ≤ 16 KiB，防止用超大 payload 拖垮审批界面或审计表。
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator
from sqlmodel import SQLModel

from app.models_approval import (
    ApprovalActionKind,
    ApprovalActionType,
    ApprovalStatus,
    ApprovalTargetType,
)

# 金额/文本上限与 payload 结构上限
MAX_PAYLOAD_BYTES = 16 * 1024
MAX_PAYLOAD_DEPTH = 4
MAX_REASON_LENGTH = 500
MAX_PAGE_LIMIT = 100

# 动作类型与目标类型的合法配对，避免「调价却指向促销」这类脏数据
ALLOWED_TARGETS: dict[ApprovalActionType, frozenset[ApprovalTargetType]] = {
    ApprovalActionType.price_adjust: frozenset({ApprovalTargetType.product}),
    ApprovalActionType.promotion_publish: frozenset({ApprovalTargetType.promotion}),
}


class ApprovalPayloadError(ValueError):
    """payload 结构非法（含 float、超深、超长）。"""


def _check_json_value(value: Any, *, path: str, depth: int) -> None:
    if depth > MAX_PAYLOAD_DEPTH:
        raise ApprovalPayloadError(f"{path} 嵌套层数超过 {MAX_PAYLOAD_DEPTH}")
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        raise ApprovalPayloadError(
            f"{path} 不允许浮点数，金额请用字符串（如 \"110.00\"）"
        )
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ApprovalPayloadError(f"{path} 的键必须是字符串")
            _check_json_value(item, path=f"{path}.{key}", depth=depth + 1)
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_json_value(item, path=f"{path}[{index}]", depth=depth + 1)
        return
    raise ApprovalPayloadError(f"{path} 含不支持的 JSON 值类型 {type(value).__name__}")


class ApprovalPayload(BaseModel):
    """变更前后值。规范化由 service 层完成，这里只做结构校验。"""

    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)
    note: str | None = Field(default=None, max_length=MAX_REASON_LENGTH)
    data_timestamp: AwareDatetime | None = None
    impact: str | None = Field(default=None, max_length=MAX_REASON_LENGTH)
    risk: str | None = Field(default=None, max_length=MAX_REASON_LENGTH)

    @field_validator("data_timestamp")
    @classmethod
    def _normalize_data_timestamp(cls, value: datetime | None) -> datetime | None:
        # 相同的数据时间统一用 UTC 落库并参与 payload hash。
        return value.astimezone(UTC) if value is not None else None

    def storage_payload(self) -> dict[str, Any]:
        # 审批上下文与变更值一起参与 hash；兼容缺少上下文的旧请求形态。
        payload = self.model_dump(mode="json")
        for name in ("data_timestamp", "impact", "risk"):
            if payload[name] is None:
                del payload[name]
        return payload

    @model_validator(mode="after")
    def _validate_payload(self) -> ApprovalPayload:
        _check_json_value(self.before, path="before", depth=1)
        _check_json_value(self.after, path="after", depth=1)
        if self.before == self.after:
            raise ValueError("before 与 after 不能完全相同，无需审批")
        encoded = json.dumps(
            self.storage_payload(),
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
        if len(encoded) > MAX_PAYLOAD_BYTES:
            raise ValueError(f"payload 超过 {MAX_PAYLOAD_BYTES} 字节上限")
        return self


class ApprovalRequestCreate(BaseModel):
    """创建审批请求。payload 一旦落库不可修改，变更需新建请求。"""

    action_type: ApprovalActionType
    target_type: ApprovalTargetType
    target_id: uuid.UUID
    payload: ApprovalPayload
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def _validate_pairing(self) -> ApprovalRequestCreate:
        allowed = ALLOWED_TARGETS[self.action_type]
        if self.target_type not in allowed:
            raise ValueError(
                f"{self.action_type.value} 只能审批目标类型 "
                f"{sorted(t.value for t in allowed)}"
            )
        if self.expires_at is not None and self.expires_at.tzinfo is None:
            raise ValueError("expires_at 必须带时区")
        return self


class ApprovalApproveRequest(SQLModel):
    reason: str | None = Field(default=None, max_length=MAX_REASON_LENGTH)


class ApprovalRejectRequest(SQLModel):
    reason: str = Field(min_length=1, max_length=MAX_REASON_LENGTH)


class ApprovalActionPublic(SQLModel):
    id: uuid.UUID
    request_id: uuid.UUID
    actor_id: uuid.UUID | None
    kind: ApprovalActionKind
    from_status: ApprovalStatus | None
    to_status: ApprovalStatus
    reason: str | None
    payload_hash: str
    self_approved: bool
    created_at: datetime


class ApprovalActionsPublic(SQLModel):
    data: list[ApprovalActionPublic]
    count: int


class ApprovalRequestPublic(SQLModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    requester_id: uuid.UUID
    approver_id: uuid.UUID | None
    action_type: ApprovalActionType
    target_type: ApprovalTargetType
    target_id: uuid.UUID
    payload: dict[str, Any]
    payload_hash: str
    status: ApprovalStatus
    reason: str | None
    expires_at: datetime
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime
    version: int


class ApprovalRequestDetail(ApprovalRequestPublic):
    can_review: bool
    can_execute: bool
    deadline_passed: bool


class ApprovalRequestsPublic(SQLModel):
    data: list[ApprovalRequestPublic]
    count: int


def as_utc(ts: datetime) -> datetime:
    """数据库读出的 naive 时间戳按 UTC 处理（与促销 Service 口径一致）。"""
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts
