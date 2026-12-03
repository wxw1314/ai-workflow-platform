"""销售统计 Schema（EC-015）：单期聚合、双期对比、变化率、口径说明。

聚合数据源：orders + order_items，过滤 SALES_COUNTED_STATUSES；
变化率：base 为 0 或 null 时返回 not_computable；
区间重叠：双期对比默认拒绝重叠，除非显式允许。
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class ChangeRate(BaseModel):
    """变化率：(current - base) / base；base 为 0 或缺失时不可计算。"""

    status: Literal["computed", "not_computable"]
    value: Decimal | None = Field(
        default=None, max_digits=8, decimal_places=4, description="变化率，如 0.15 表示增长 15%"
    )


class AggregateSales(BaseModel):
    """单期销售聚合结果（按商品维度）。"""

    product_id: uuid.UUID
    date_from: date
    date_to: date
    days_in_range: int = Field(description="闭区间天数")
    days_with_orders: int = Field(description="有计入销售订单的天数")
    currency: str
    total_revenue: Decimal = Field(max_digits=12, decimal_places=2, description="销售额（净额）")
    total_units_sold: int = Field(description="销量（净数量）")
    order_count: int = Field(description="计入销售的订单数")
    is_demo: bool = Field(default=False, description="是否为演示/模拟商品数据")
    missing_note: str | None = Field(default=None, description="数据缺失说明")
    metric_definition: str = Field(
        default="Aggregated from orders with status in {paid, shipped, completed}. "
        "Revenue = sum of net line amounts after refunds. "
        "Units sold = sum of net quantities (quantity - refund_quantity).",
        description="指标口径说明",
    )


class CompareSales(BaseModel):
    """双期销售对比结果。"""

    product_id: uuid.UUID
    base_period: AggregateSales
    current_period: AggregateSales
    revenue_change: ChangeRate
    units_change: ChangeRate
    orders_change: ChangeRate
    comparison_note: str | None = Field(default=None, description="对比说明（如重叠警告）")
