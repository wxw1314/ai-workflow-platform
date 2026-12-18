"""商品域 Service（EC-010）。

职责：owner 校验、分页筛选、SKU 唯一性、停用语义。
Router 负责 HTTP 边界；Service 不依赖 FastAPI。
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from app.domains.products.schemas import ProductCreate, ProductUpdate
from app.models_ecommerce import Product, ProductStatus, SourceType


class DuplicateSKUError(Exception):
    """同 owner + platform + SKU 已存在。"""


class ProductNotFoundError(Exception):
    """商品不存在或不属于该 owner。"""


class ProductHasActiveLinksError(Exception):
    """商品已有关联数据，不可归档（预留，当前不触发）。"""


MAX_PAGE_LIMIT = 100


def _escape_like(value: str) -> str:
    """转义 LIKE 通配符，让标题里的 % 和 _ 按字面量匹配。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def create_product(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_in: ProductCreate,
) -> Product:
    product = Product(
        owner_id=owner_id,
        sku=product_in.sku,
        platform=product_in.platform,
        title=product_in.title,
        category=product_in.category,
        list_price=product_in.list_price,
        currency=product_in.currency,
        sku_code_note=product_in.sku_code_note,
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    session.add(product)
    try:
        session.commit()
    except IntegrityError as e:
        session.rollback()
        if "uq_products_owner_platform_sku" in str(e.orig):
            raise DuplicateSKUError(
                f"SKU '{product_in.sku}' already exists on platform '{product_in.platform}'"
            ) from e
        raise
    session.refresh(product)
    return product


def get_products(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 20,
    status: ProductStatus | None = None,
    platform: str | None = None,
    category: str | None = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    product_id: uuid.UUID | None = None,
    sku: str | None = None,
    title: str | None = None,
    view_all: bool = False,
) -> tuple[list[Product], int]:
    if limit > MAX_PAGE_LIMIT:
        limit = MAX_PAGE_LIMIT

    stmt = select(Product)
    count_stmt = select(func.count()).select_from(Product)
    if not view_all:
        stmt = stmt.where(Product.owner_id == owner_id)
        count_stmt = count_stmt.where(Product.owner_id == owner_id)

    # 精确定位在数据库侧完成，列表和计数使用同一筛选；owner 条件始终保留。
    if product_id is not None:
        stmt = stmt.where(Product.id == product_id)
        count_stmt = count_stmt.where(Product.id == product_id)

    if sku is not None:
        stmt = stmt.where(Product.sku == sku)
        count_stmt = count_stmt.where(Product.sku == sku)

    if title is not None:
        # 标题按字面量子串匹配：转义 LIKE 通配符，大小写不敏感。
        pattern = (
            f"%{_escape_like(title.strip())}%"
        )
        stmt = stmt.where(Product.title.ilike(pattern, escape="\\"))
        count_stmt = count_stmt.where(Product.title.ilike(pattern, escape="\\"))

    if status is not None:
        stmt = stmt.where(Product.status == status)
        count_stmt = count_stmt.where(Product.status == status)

    if platform is not None:
        stmt = stmt.where(Product.platform == platform)
        count_stmt = count_stmt.where(Product.platform == platform)

    if category is not None:
        stmt = stmt.where(Product.category == category)
        count_stmt = count_stmt.where(Product.category == category)

    if min_price is not None:
        stmt = stmt.where(Product.list_price >= min_price)
        count_stmt = count_stmt.where(Product.list_price >= min_price)

    if max_price is not None:
        stmt = stmt.where(Product.list_price <= max_price)
        count_stmt = count_stmt.where(Product.list_price <= max_price)

    total = session.exec(count_stmt).one()
    products = session.exec(stmt.offset(skip).limit(limit)).all()
    return list(products), total


def get_product(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    view_all: bool = False,
) -> Product:
    product = session.get(Product, product_id)
    if not product or (not view_all and product.owner_id != owner_id):
        raise ProductNotFoundError(product_id)
    return product


def update_product(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    product_in: ProductUpdate,
) -> Product:
    product = get_product(session=session, owner_id=owner_id, product_id=product_id)

    update_data = product_in.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(product, field, value)
    product.updated_at = datetime.now(UTC)

    session.add(product)
    session.commit()
    session.refresh(product)
    return product


def archive_product(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
) -> Product:
    """软删除：status → archived。保留历史关联。"""
    product = get_product(session=session, owner_id=owner_id, product_id=product_id)
    product.status = ProductStatus.archived
    product.updated_at = datetime.now(UTC)
    session.add(product)
    session.commit()
    session.refresh(product)
    return product
