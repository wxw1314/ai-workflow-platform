"""EC-043 审计日志模型。

audit_logs 是跨域的通用操作历史，记录关键业务动作的执行者、时间、对象与结果。
与 approval_actions（审批域内不变链）并存，通过 request_id / resource_id 互相印证。

设计约束：
- 只追加，不更新，不删除。
- 业务 API 不提供写入或修改接口。
- 敏感字段（token、password）落库前脱敏。
"""

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models import get_datetime_utc


class AuditLog(SQLModel, table=True):
    """审计日志记录，只追加，不可修改。"""

    __tablename__ = "audit_logs"
    __table_args__ = (
        sa.CheckConstraint(
            "result IN ('success', 'failed', 'unknown')",
            name="ck_audit_logs_result",
        ),
        sa.Index("ix_audit_logs_owner_created", "owner_id", "created_at"),
        sa.Index("ix_audit_logs_actor_created", "actor_id", "created_at"),
        sa.Index("ix_audit_logs_resource", "resource_type", "resource_id"),
        sa.Index("ix_audit_logs_request_id", "request_id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # owner_id: 被审计资源所属用户（隔离查询边界）
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    # actor_id: 实际执行操作的用户；NULL 表示系统行为（如惰性过期）
    actor_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="user.id",
        nullable=True,
        ondelete="SET NULL",
    )
    # HTTP 请求关联 ID，来自 x-request-id 头；内部调用可为空
    request_id: str | None = Field(default=None, max_length=128)
    # 动作描述：approve / reject / begin_execution / succeed / fail / expire …
    action: str = Field(max_length=64, nullable=False)
    # 被操作资源类型
    resource_type: str = Field(max_length=64, nullable=False)
    # 被操作资源 ID
    resource_id: uuid.UUID = Field(nullable=False)
    # 操作结果
    result: str = Field(max_length=16, nullable=False)
    # 错误分类（仅 result=failed/unknown 时有意义）
    error_category: str | None = Field(default=None, max_length=64)
    # 脱敏后的错误消息
    error_message: str | None = Field(default=None, max_length=500)
    # 脱敏后的操作摘要（元数据，不含完整 payload 正文）
    summary: dict[str, Any] | None = Field(
        default=None, sa_column=sa.Column(JSONB, nullable=True)
    )
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
