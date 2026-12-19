"""促销活动 Schema（EC-014）：只读输出，无任何创建、更新或发布入口。

折扣值原样输出，不换算。口径（用户 2026-12-03 确认）：percent_off 按“折”理解，
85 表示 85 折（付原价的 85%）；promotions 表没有币种列，统一按人民币 CNY 处理。
本模块仍不提供最终成交价。data_warnings 只标记异常，不隐藏记录。
"""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models_ecommerce import PromotionDiscountType, PromotionStatus, SourceType

PRICE_NOTE = (
    'discount_value is returned as stored; final transaction price is not computed '
    'and discount stacking rules are not evaluated; '
    'percent_off uses zhe semantics (85 = 85% of price); currency is CNY'
)


class PromotionPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    # 数据库存储的状态；time_state 为按 as_of 派生的时间状态，两者不一致时见 data_warnings
    status: PromotionStatus
    discount_type: PromotionDiscountType
    discount_value: Decimal
    starts_at: datetime
    # None 表示无结束时间
    ends_at: datetime | None
    description: str | None
    source_type: SourceType
    is_demo: bool
    updated_at: datetime
    time_state: str = 'unknown'
    # promotions 表无币种列，统一按人民币处理（用户确认）
    currency: str = 'CNY'
    # 关联商品数；0 表示缺少关联商品
    product_count: int = 0
    data_warnings: list[str] = Field(default_factory=list)


class PromotionDetailPublic(PromotionPublic):
    product_ids: list[uuid.UUID] = Field(default_factory=list)


class PromotionsPublic(BaseModel):
    data: list[PromotionPublic]
    count: int


class ProductPromotionPublic(PromotionPublic):
    # 与本促销在查询窗口内时间重叠的其他促销 ID；只标记，不判断叠加规则
    overlaps_with: list[uuid.UUID] = Field(default_factory=list)


class ProductPromotionsPublic(BaseModel):
    product_id: uuid.UUID
    window_start: datetime
    window_end: datetime
    as_of: datetime
    data: list[ProductPromotionPublic]
    count: int
    has_overlap: bool = False
    # 命中数超过上限时只返回前 MAX_PAGE_LIMIT 条，并标记 truncated
    truncated: bool = False
    note: str = PRICE_NOTE
