"""商品日指标 Schema（EC-012）。

输出不含客户信息；NULL 表示数据缺失，不等于 0。
汇总按币种分组，不跨币种合并。
"""

import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models_ecommerce import Platform

CURRENCY_PATTERN = '^[A-Z]{3}$'


class DailyMetricImport(BaseModel):
    product_sku: str = Field(min_length=1, max_length=128)
    platform: Platform
    metric_date: date
    visits: int | None = Field(default=None, ge=0)
    orders: int | None = Field(default=None, ge=0)
    units_sold: int | None = Field(default=None, ge=0)
    revenue: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    # 允许负值：表示退款调整（冲回），原样保存，不取绝对值
    refund_amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    conversion_rate: Decimal | None = Field(
        default=None, ge=0, le=1, max_digits=6, decimal_places=4
    )
    currency: str = Field(default='CNY', pattern=CURRENCY_PATTERN)
    coverage_note: str | None = Field(default=None, max_length=255)


class MetricImportIssue(BaseModel):
    product_sku: str
    metric_date: date
    message: str


class MetricImportReport(BaseModel):
    inserted: int = 0
    skipped: int = 0
    warnings: list[MetricImportIssue] = Field(default_factory=list)
    rejected: list[MetricImportIssue] = Field(default_factory=list)


class DailyMetricPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    metric_date: date
    visits: int | None
    orders: int | None
    units_sold: int | None
    revenue: Decimal | None
    refund_amount: Decimal | None
    conversion_rate: Decimal | None
    currency: str
    coverage_note: str | None
    is_demo: bool


class DailyMetricsPublic(BaseModel):
    data: list[DailyMetricPublic]
    count: int


class IntTotal(BaseModel):
    """total 为 None 表示区间内该指标全部缺失；known_days 为有值的天数。"""

    total: int | None
    known_days: int


class AmountTotal(BaseModel):
    total: Decimal | None
    known_days: int


class CurrencySummary(BaseModel):
    currency: str
    days_with_data: int
    visits: IntTotal
    orders: IntTotal
    units_sold: IntTotal
    revenue: AmountTotal
    refund_amount: AmountTotal
    # refund_amount 为负（退款调整）的天数，原值已计入合计
    negative_refund_days: int


class MetricsSummaryPublic(BaseModel):
    product_id: uuid.UUID
    date_from: date
    date_to: date
    days_in_range: int
    groups: list[CurrencySummary]
