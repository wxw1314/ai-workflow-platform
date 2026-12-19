"""商品域 API Schema（EC-010）。

不包含成本字段的 Create/Update——成本由独立子资源管理。
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlmodel import SQLModel

from app.models_ecommerce import Platform, ProductStatus


class ProductCreate(SQLModel):
    sku: str
    platform: Platform
    title: str
    category: str | None = None
    list_price: Decimal | None = None
    currency: str = "CNY"
    sku_code_note: str | None = None


class ProductUpdate(SQLModel):
    title: str | None = None
    category: str | None = None
    status: ProductStatus | None = None
    list_price: Decimal | None = None
    currency: str | None = None
    sku_code_note: str | None = None


class ProductPublic(SQLModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    sku: str
    platform: Platform
    title: str
    category: str | None
    status: ProductStatus
    list_price: Decimal | None
    currency: str
    sku_code_note: str | None
    is_demo: bool = False
    created_at: datetime
    updated_at: datetime


class ProductsPublic(SQLModel):
    data: list[ProductPublic]
    count: int
