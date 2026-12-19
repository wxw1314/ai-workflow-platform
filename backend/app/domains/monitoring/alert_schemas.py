"""EC-045 告警与通知公开 Schema。"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class AlertSeverity(StrEnum):
    info = "info"
    warning = "warning"
    critical = "critical"


class AlertStatus(StrEnum):
    open = "open"
    acknowledged = "acknowledged"
    resolved = "resolved"


class NotificationChannel(StrEnum):
    in_app = "in_app"
    simulated = "simulated"


class NotificationStatus(StrEnum):
    pending = "pending"
    sent = "sent"
    failed = "failed"
    skipped = "skipped"


# ---------------------------------------------------------------------------
# Alert schemas
# ---------------------------------------------------------------------------


class AlertCreate(BaseModel):
    task_id: uuid.UUID
    rule_key: str = Field(min_length=1, max_length=64)
    severity: AlertSeverity
    evidence: dict[str, Any] | None = None


class AlertPublic(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    task_id: uuid.UUID
    rule_key: str
    severity: AlertSeverity
    status: AlertStatus
    evidence: dict[str, Any] | None
    occurrence_count: int
    last_seen_at: datetime
    acknowledged_at: datetime | None
    resolved_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class AlertsPublic(BaseModel):
    data: list[AlertPublic]
    count: int


# ---------------------------------------------------------------------------
# Notification recipient schemas
# ---------------------------------------------------------------------------


class RecipientCreate(BaseModel):
    channel: NotificationChannel
    address: str = Field(min_length=1, max_length=320)


class RecipientPublic(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    channel: NotificationChannel
    address: str
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Notification log schemas
# ---------------------------------------------------------------------------


class NotificationLogPublic(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    alert_id: uuid.UUID
    recipient_id: uuid.UUID
    channel: NotificationChannel
    template_key: str
    rendered_subject: str | None
    status: NotificationStatus
    error_message: str | None
    sent_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}
