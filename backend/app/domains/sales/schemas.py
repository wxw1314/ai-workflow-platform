"""销售域 Schema（EC-011）。

导入输入限制字符串长度、明细数量与金额下限；输出不含 customer_ref，
导入报告只含订单号与原因，不含客户信息。
"""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models_ecommerce import OrderStatus, Platform

CURRENCY_PATTERN = '^[A-Z]{3}$'
MAX_ITEMS_PER_ORDER = 200


class OrderItemImport(BaseModel):
    product_sku: str = Field(min_length=1, max_length=128)
    quantity: int = Field(gt=0)
    unit_price: Decimal = Field(ge=0, max_digits=12, decimal_places=4)
    line_amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    discount_amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    refund_quantity: int | None = Field(default=None, ge=0)
    # 为空时继承订单币种；显式给出且与订单不一致时整单拒绝
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)


class OrderImport(BaseModel):
    order_no: str = Field(min_length=1, max_length=64)
    platform: Platform
    status: OrderStatus
    ordered_at: datetime
    paid_at: datetime | None = None
    currency: str = Field(default='CNY', pattern=CURRENCY_PATTERN)
    total_amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    discount_amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    refund_amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    customer_ref: str | None = Field(default=None, max_length=64)
    items: list[OrderItemImport] = Field(default_factory=list, max_length=MAX_ITEMS_PER_ORDER)


class ImportWarning(BaseModel):
    order_no: str
    message: str


class ImportRejection(BaseModel):
    order_no: str
    reason: str


class ImportReport(BaseModel):
    inserted: int = 0
    skipped: int = 0
    warnings: list[ImportWarning] = Field(default_factory=list)
    rejected: list[ImportRejection] = Field(default_factory=list)


class OrderItemPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    quantity: int
    unit_price: Decimal
    line_amount: Decimal
    discount_amount: Decimal | None
    refund_quantity: int | None
    currency: str


class OrderPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
    order_no: str
    platform: Platform
    status: OrderStatus
    ordered_at: datetime
    paid_at: datetime | None
    currency: str
    total_amount: Decimal
    discount_amount: Decimal | None
    refund_amount: Decimal | None
    is_demo: bool
    created_at: datetime
    updated_at: datetime


class OrderDetailPublic(OrderPublic):
    items: list[OrderItemPublic]


class OrdersPublic(BaseModel):
    data: list[OrderPublic]
    count: int
