"""采集批次 Schema（EC-026）。

只用于只读输出；写入通过 collection_run_service 的业务函数完成。
"""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models_ecommerce import CollectionRunStatus


class CollectionRunPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
    status: CollectionRunStatus
    started_at: datetime
    finished_at: datetime | None
    item_total: int
    item_ok: int
    item_failed: int
    # 脱敏摘要：不含密钥或原始响应体，截断至 1000 字符
    error_summary: str | None
