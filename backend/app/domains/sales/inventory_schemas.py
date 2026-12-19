"""库存快照 Schema（EC-013）。

NULL 表示库存未知，不等于 0；输出不含任何客户信息。
当前库存状态：known（含 0）/ unknown（最新快照数量为 NULL）/ no_data（无快照）。
"""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models_ecommerce import Platform, SourceType


class InventorySnapshotImport(BaseModel):
    product_sku: str = Field(min_length=1, max_length=128)
    platform: Platform
    observed_at: datetime
    # None=未知；0 是已知的零库存。不允许负数
    quantity_on_hand: int | None = Field(default=None, ge=0)
    warehouse: str | None = Field(default=None, max_length=64)
    collected_at: datetime | None = None
    source_ref: str | None = Field(default=None, max_length=512)


class InventoryImportIssue(BaseModel):
    product_sku: str
    observed_at: datetime
    message: str


class InventoryImportReport(BaseModel):
    inserted: int = 0
    skipped: int = 0
    # 同一 (商品, observed_at) 已存在且数量或仓库不同：不覆盖，只标记
    conflicts: list[InventoryImportIssue] = Field(default_factory=list)
    warnings: list[InventoryImportIssue] = Field(default_factory=list)
    rejected: list[InventoryImportIssue] = Field(default_factory=list)


class InventorySnapshotPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    quantity_on_hand: int | None
    observed_at: datetime
    collected_at: datetime | None
    warehouse: str | None
    source_type: SourceType
    source_ref: str | None
    is_demo: bool
    # 采集延迟：collected_at - observed_at（秒）；collected_at 缺失时为 None
    collection_delay_seconds: int | None = None
    # on_time / delayed / unknown（采集时间缺失，不当作 0）
    delay_status: str = 'unknown'


class InventorySnapshotsPublic(BaseModel):
    data: list[InventorySnapshotPublic]
    count: int


class CurrentInventoryPublic(BaseModel):
    product_id: uuid.UUID
    as_of: datetime
    status: str
    quantity_on_hand: int | None = None
    observed_at: datetime | None = None
    collection_delay_seconds: int | None = None
    delay_status: str | None = None
    # 最新快照未知时，附最近一次已知数量供参考；不替代当前库存
    last_known_quantity: int | None = None
    last_known_observed_at: datetime | None = None
