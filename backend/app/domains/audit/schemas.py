"""EC-043 审计日志查询 Schema。"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel

MAX_PAGE_LIMIT = 100


class AuditLogPublic(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    actor_id: uuid.UUID | None
    request_id: str | None
    action: str
    resource_type: str
    resource_id: uuid.UUID
    result: str
    error_category: str | None
    error_message: str | None
    summary: dict[str, Any] | None
    created_at: datetime

    model_config = {"from_attributes": True}


class AuditLogsPublic(BaseModel):
    data: list[AuditLogPublic]
    count: int
