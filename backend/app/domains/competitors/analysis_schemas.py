"""竞品价格变化与价差分析 Schema（EC-027）。

口径：
- 每条证据保留快照 ID、来源类型、来源引用、观测时间与采集时间，可独立复算。
- 计算不可行时用 status + reason 显式表达，不以 0 或 None 冒充结论。
- limitations 记录口径限制（新鲜度、冲突、关联性质、因果边界）。
"""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel

from app.models_ecommerce import SnapshotStatus, SourceType


class SnapshotPoint(BaseModel):
    """一条被引用的 ok 快照证据；age 以采集时间 collected_at 计算。"""

    snapshot_id: uuid.UUID
    price: Decimal | None
    list_price: Decimal | None
    currency: str
    status: SnapshotStatus
    observed_at: datetime
    collected_at: datetime
    source_type: SourceType
    source_ref: str | None
    # 同一观测时刻存在多个来源且价格口径不一致
    conflict: bool
    age_seconds: int
    is_stale: bool


class PriceChange(BaseModel):
    competitor_product_id: uuid.UUID
    # computed：可计算；not_computable：缺数据、除零、币种不同或同刻来源差异
    status: str
    reason: str | None = None
    base: SnapshotPoint | None = None
    current: SnapshotPoint | None = None
    # current.price - base.price，保留 2 位；不可计算时为 None
    absolute_change: Decimal | None = None
    # (current.price - base.price) / base.price，保留 4 位；基期为 0 时为 None
    pct_change: Decimal | None = None
    # 两条快照的观测间隔（秒）；同刻为 0
    interval_seconds: int | None = None
    # 当前快照的采集时间超过新鲜度阈值
    is_stale: bool
    freshness_threshold_seconds: int
    limitations: list[str]


class PriceGapItem(BaseModel):
    link_id: uuid.UUID
    competitor_product_id: uuid.UUID
    competitor_id: uuid.UUID
    competitor_name: str
    competitor_product_name: str
    latest: SnapshotPoint | None = None
    status: str
    reason: str | None = None
    # own_price - competitor_price，保留 2 位；正数表示自有价更高
    gap_amount: Decimal | None = None
    gap_pct: Decimal | None = None
    limitations: list[str]


class ProductPriceGap(BaseModel):
    product_id: uuid.UUID
    sku: str
    own_price: Decimal | None
    currency: str
    # 自有商品行更新时间；不是采集时间，仅作“当前值”的近似时间戳
    own_price_as_of: datetime
    freshness_threshold_seconds: int
    items: list[PriceGapItem]
    count: int
    limitations: list[str]
