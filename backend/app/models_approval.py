"""EC-041 审批域数据模型：审批请求 + 不可变审批动作（审计）。

状态机与「审批 / 执行分离」依据 ADR-005 与 `plan/architecture/module-boundaries.md` §5。

刻意不复用 `EcommerceBase`：审批记录没有采集来源、币种等电商语义，
`source_type` / `collected_at` 落在这两张表上只会制造空字段和误解，
因此这里用最小基类，只保留 id / owner_id / created_at 三项共用字段。
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models import get_datetime_utc
from app.models_ecommerce import enum_column


class ApprovalStatus(StrEnum):
    """审批请求状态；与 approval_requests.status 的 CHECK 值一致。"""

    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    expired = "expired"
    executing = "executing"
    succeeded = "succeeded"
    failed = "failed"


class ApprovalActionType(StrEnum):
    """被审批的业务动作。"""

    price_adjust = "price_adjust"
    promotion_publish = "promotion_publish"


class ApprovalTargetType(StrEnum):
    """被审批的业务对象类型。"""

    product = "product"
    promotion = "promotion"


class ApprovalActionKind(StrEnum):
    """审批动作日志的事件类型（approval_actions.kind）。"""

    submit = "submit"
    approve = "approve"
    reject = "reject"
    expire = "expire"
    begin_execution = "begin_execution"
    succeed = "succeed"
    fail = "fail"


class ApprovalBase(SQLModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class ApprovalRequest(ApprovalBase, table=True):
    """审批请求。payload 不可修改，内容变化必须提交新请求。

    version 用于乐观锁：每次状态转移 `WHERE id = ? AND version = ?`，
    并发审批只有一个能成功，另一个拿到 0 行更新并报冲突。
    """

    __tablename__ = "approval_requests"
    __table_args__ = (
        # 供 approval_actions 复合外键引用，保证动作行与请求同属一个 owner
        sa.UniqueConstraint("id", "owner_id", name="uq_approval_requests_id_owner"),
        sa.CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'",
            name="ck_approval_requests_payload_hash_format",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired', "
            "'executing', 'succeeded', 'failed')",
            name="ck_approval_requests_status",
        ),
        sa.CheckConstraint(
            "action_type IN ('price_adjust', 'promotion_publish')",
            name="ck_approval_requests_action_type",
        ),
        sa.CheckConstraint(
            "target_type IN ('product', 'promotion')",
            name="ck_approval_requests_target_type",
        ),
        sa.CheckConstraint("version >= 1", name="ck_approval_requests_version_positive"),
        sa.CheckConstraint(
            "expires_at > created_at", name="ck_approval_requests_expires_after_created"
        ),
        sa.CheckConstraint(
            "decided_at IS NULL OR decided_at >= created_at",
            name="ck_approval_requests_decided_after_created",
        ),
        sa.Index(
            "ix_approval_requests_owner_status_created",
            "owner_id",
            "status",
            "created_at",
        ),
        sa.Index(
            "ix_approval_requests_requester_created", "requester_id", "created_at"
        ),
        sa.Index("ix_approval_requests_pending_expiry", "status", "expires_at"),
    )

    requester_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    approver_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="user.id",
        nullable=True,
        ondelete="SET NULL",
    )
    action_type: ApprovalActionType = Field(
        sa_column=enum_column(
            ApprovalActionType,
            "ck_approval_requests_action_type",
            ApprovalActionType.price_adjust,
        )
    )
    target_type: ApprovalTargetType = Field(
        sa_column=enum_column(
            ApprovalTargetType,
            "ck_approval_requests_target_type",
            ApprovalTargetType.product,
        )
    )
    target_id: uuid.UUID = Field(nullable=False)
    # 规范化后的 JSON；金额等小数一律以字符串保存，避免浮点丢精度
    payload: dict[str, Any] = Field(
        sa_column=sa.Column(JSONB, nullable=False)
    )
    payload_hash: str = Field(max_length=64, nullable=False)
    status: ApprovalStatus = Field(
        sa_column=enum_column(
            ApprovalStatus,
            "ck_approval_requests_status",
            ApprovalStatus.pending,
        )
    )
    reason: str | None = Field(default=None, max_length=500)
    expires_at: datetime = Field(nullable=False)
    decided_at: datetime | None = Field(default=None)
    updated_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    version: int = Field(default=1, nullable=False)


class ApprovalAction(ApprovalBase, table=True):
    """审批动作日志，只追加、不更新、不删除。

    每一行就是一次状态转移的审计记录（提交 / 批准 / 拒绝 / 过期 / 开始执行 / 成功 / 失败）。
    `actor_id` 为空表示系统行为（如惰性过期），不是真人操作。
    """

    __tablename__ = "approval_actions"
    __table_args__ = (
        # 请求与动作必须同 owner，防止跨租户拼接审计链
        sa.ForeignKeyConstraint(
            ["request_id", "owner_id"],
            ["approval_requests.id", "approval_requests.owner_id"],
            ondelete="CASCADE",
            name="fk_approval_actions_request_owner",
        ),
        sa.CheckConstraint(
            "kind IN ('submit', 'approve', 'reject', 'expire', "
            "'begin_execution', 'succeed', 'fail')",
            name="ck_approval_actions_kind",
        ),
        sa.CheckConstraint(
            "to_status IN ('pending', 'approved', 'rejected', 'expired', "
            "'executing', 'succeeded', 'failed')",
            name="ck_approval_actions_to_status",
        ),
        sa.CheckConstraint(
            "from_status IS NULL OR from_status IN ('pending', 'approved', "
            "'rejected', 'expired', 'executing', 'succeeded', 'failed')",
            name="ck_approval_actions_from_status",
        ),
        sa.CheckConstraint(
            "kind <> 'reject' OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name="ck_approval_actions_reject_requires_reason",
        ),
        sa.Index(
            "ix_approval_actions_request_created", "request_id", "created_at"
        ),
        sa.Index("ix_approval_actions_owner_created", "owner_id", "created_at"),
    )

    request_id: uuid.UUID = Field(nullable=False, index=True)
    # 单调递增序号：审计链按它排序，避免同一毫秒内多条动作时间戳相同导致顺序不稳
    seq: int | None = Field(
        default=None,
        sa_column=sa.Column(
            sa.BigInteger, sa.Identity(always=True), nullable=False, unique=True
        ),
    )
    actor_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="user.id",
        nullable=True,
        ondelete="SET NULL",
    )
    kind: ApprovalActionKind = Field(
        sa_column=enum_column(
            ApprovalActionKind, "ck_approval_actions_kind", ApprovalActionKind.submit
        )
    )
    from_status: ApprovalStatus | None = Field(
        default=None,
        sa_type=sa.Enum(
            ApprovalStatus,
            native_enum=False,
            create_constraint=False,
            name="ck_approval_actions_from_status",
            values_callable=lambda _: [m.value for m in ApprovalStatus],
            length=16,
        ),
    )
    to_status: ApprovalStatus = Field(
        sa_column=enum_column(
            ApprovalStatus, "ck_approval_actions_to_status", ApprovalStatus.pending
        )
    )
    reason: str | None = Field(default=None, max_length=500)
    # 记录当时被批准的 payload hash，便于事后核对审计链是否被篡改
    payload_hash: str = Field(max_length=64, nullable=False)
    self_approved: bool = Field(
        default=False,
        nullable=False,
        sa_column_kwargs={"server_default": sa.text("false")},
    )
