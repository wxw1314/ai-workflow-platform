"""销售商品表现 Schema（EC-017）：趋势、排名、汇总。

聚合口径与 EC-015 一致：SALES_COUNTED_STATUSES、净额、SHOP_TIMEZONE 业务日。
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

SortBy = Literal["revenue", "units", "orders"]
SortOrder = Literal["desc", "asc"]


class TrendPoint(BaseModel):
    """单个业务日的销售指标点。"""

    business_date: date
    revenue: Decimal = Field(max_digits=12, decimal_places=2)
    units_sold: int
    order_count: int


class ProductTrend(BaseModel):
    """单商品按业务日展开的销售趋势；无销售的日期不补 0 点。"""

    product_id: uuid.UUID
    date_from: date
    date_to: date
    days_in_range: int = Field(description="闭区间天数")
    days_with_orders: int = Field(description="有销售记录的业务日数")
    currency: str
    points: list[TrendPoint] = Field(description="按业务日升序排列的趋势点")
    metric_definition: str = Field(
        default=(
            "Daily trend from orders with status in {paid, shipped, completed}. "
            "Revenue = sum of net line amounts after refunds per business day."
        ),
        description="指标口径说明",
    )


class ProductRankItem(BaseModel):
    """单个商品的排名条目。"""

    product_id: uuid.UUID
    sku: str
    title: str
    platform: str
    currency: str
    total_revenue: Decimal = Field(max_digits=12, decimal_places=2)
    total_units_sold: int
    order_count: int


class ProductRankResult(BaseModel):
    """多商品排名结果。"""

    date_from: date
    date_to: date
    sort_by: SortBy
    sort_order: SortOrder
    items: list[ProductRankItem]


class SalesSummary(BaseModel):
    """全部商品销售汇总摘要。"""

    date_from: date
    date_to: date
    currency: str
    total_revenue: Decimal = Field(max_digits=14, decimal_places=2)
    total_units_sold: int
    order_count: int
    product_count: int = Field(description="有销售记录的商品数")
    days_in_range: int = Field(description="闭区间天数")
    days_with_orders: int = Field(description="有销售记录的业务日数")
    metric_definition: str = Field(
        default=(
            "Summary across all products from orders with status in "
            "{paid, shipped, completed}. Revenue = sum of net line amounts."
        ),
        description="指标口径说明",
    )
