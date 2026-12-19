"""EC-004-C owner 隔离验证：证明 Service 层必须主动过滤 owner_id。

反面测试：无 owner_id 过滤时，可读到跨用户数据。
正面测试：按 owner_id 过滤后，只返回当前用户数据。
"""

from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from sqlmodel import Session, select

from app import crud
from app.models import User, UserCreate
from app.models_ecommerce import Platform, Product, ProductStatus, SourceType


@pytest.fixture()
def two_owners(db: Session) -> Generator[tuple[User, User]]:
    ts = datetime.now(UTC).timestamp()
    u1 = crud.create_user(
        session=db,
        user_create=UserCreate(email=f"ec004c-u1-{ts}@example.com", password="password12345"),
    )
    u2 = crud.create_user(
        session=db,
        user_create=UserCreate(email=f"ec004c-u2-{ts}@example.com", password="password12345"),
    )
    yield u1, u2
    db.rollback()
    db.delete(u1)
    db.delete(u2)
    db.commit()


def _add_product(db: Session, owner: User, sku: str) -> Product:
    p = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title=f"商品-{sku}",
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def test_unfiltered_query_returns_all_owners(db: Session, two_owners: tuple[User, User]) -> None:
    """无 owner_id 过滤时，两个用户的数据都可见——反面证明调用方必须过滤。"""
    u1, u2 = two_owners
    _add_product(db, u1, "ISO-SKU-1")
    _add_product(db, u2, "ISO-SKU-2")

    stmt = select(Product.owner_id).where(Product.sku.in_(["ISO-SKU-1", "ISO-SKU-2"]))
    owner_ids = {str(oid) for oid in db.exec(stmt).all()}
    assert str(u1.id) in owner_ids
    assert str(u2.id) in owner_ids


def test_filtered_query_returns_only_current_owner(db: Session, two_owners: tuple[User, User]) -> None:
    """按 owner_id 过滤后，只返回当前用户数据。"""
    u1, u2 = two_owners
    _add_product(db, u1, "ISO-SKU-3")
    _add_product(db, u2, "ISO-SKU-4")

    stmt = select(Product.sku).where(
        Product.owner_id == u1.id,
        Product.sku.in_(["ISO-SKU-3", "ISO-SKU-4"]),
    )
    skus = set(db.exec(stmt).all())
    assert "ISO-SKU-3" in skus
    assert "ISO-SKU-4" not in skus
