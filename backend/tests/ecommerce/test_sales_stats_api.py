"""EC-015 销售统计 API 测试：认证、跨租户 404、参数校验 422。"""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.domains.sales.schemas import OrderImport, OrderItemImport
from app.domains.sales.service import import_orders
from app.models import User, UserCreate
from app.models_ecommerce import (
    OrderStatus,
    Platform,
    Product,
    ProductStatus,
    SourceType,
)
from tests.utils.user import authentication_token_from_email

BASE = f"{settings.API_V1_STR}/sales/stats"


def _agg_url(product_id) -> str:
    return f"{BASE}/products/{product_id}/aggregate"


def _cmp_url(product_id) -> str:
    return f"{BASE}/products/{product_id}/compare"


def _dt(year: int, month: int, day: int, hour: int = 10) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=UTC)


@pytest.fixture()
def stats_owner(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec015-api-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    uid = user.id
    yield user
    db.rollback()
    db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


@pytest.fixture()
def stats_other(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec015-api-other-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    uid = user.id
    yield user
    db.rollback()
    db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


@pytest.fixture()
def stats_product(db: Session, stats_owner: User) -> Product:
    from decimal import Decimal
    p = Product(
        owner_id=stats_owner.id,
        sku="API-SKU",
        platform=Platform.taobao,
        title="API测试商品",
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    # 插入一条订单方便测试
    item = OrderItemImport(
        product_sku="API-SKU",
        quantity=5,
        unit_price=Decimal("20.0000"),
        line_amount=Decimal("100.00"),
    )
    order = OrderImport(
        order_no="API-O-1",
        platform=Platform.taobao,
        status=OrderStatus.paid,
        ordered_at=_dt(2026, 11, 15),
        total_amount=Decimal("100.00"),
        items=[item],
    )
    import_orders(session=db, owner_id=stats_owner.id, orders=[order])
    return p


def test_aggregate_requires_auth(client: TestClient, stats_product: Product) -> None:
    response = client.get(
        _agg_url(stats_product.id),
        params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
    )
    assert response.status_code == 401


def test_aggregate_cross_tenant_returns_404(
    client: TestClient, db: Session, stats_product: Product, stats_other: User
) -> None:
    headers = authentication_token_from_email(
        client=client, email=stats_other.email, db=db
    )
    response = client.get(
        _agg_url(stats_product.id),
        params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
        headers=headers,
    )
    assert response.status_code == 404


def test_aggregate_invalid_date_range_returns_422(
    client: TestClient, db: Session, stats_product: Product, stats_owner: User
) -> None:
    headers = authentication_token_from_email(
        client=client, email=stats_owner.email, db=db
    )
    response = client.get(
        _agg_url(stats_product.id),
        params={"date_from": "2026-11-30", "date_to": "2026-11-01"},
        headers=headers,
    )
    assert response.status_code == 422


def test_aggregate_success(
    client: TestClient, db: Session, stats_product: Product, stats_owner: User
) -> None:
    headers = authentication_token_from_email(
        client=client, email=stats_owner.email, db=db
    )
    response = client.get(
        _agg_url(stats_product.id),
        params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
        headers=headers,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["product_id"] == str(stats_product.id)
    assert data["total_revenue"] == "100.00"
    assert data["total_units_sold"] == 5
    assert data["order_count"] == 1
    assert data["days_in_range"] == 30
    assert data["days_with_orders"] == 1
    assert "metric_definition" in data


def test_compare_requires_auth(client: TestClient, stats_product: Product) -> None:
    response = client.get(
        _cmp_url(stats_product.id),
        params={
            "base_from": "2026-10-01",
            "base_to": "2026-10-31",
            "current_from": "2026-11-01",
            "current_to": "2026-11-30",
        },
    )
    assert response.status_code == 401


def test_compare_cross_tenant_returns_404(
    client: TestClient, db: Session, stats_product: Product, stats_other: User
) -> None:
    headers = authentication_token_from_email(
        client=client, email=stats_other.email, db=db
    )
    response = client.get(
        _cmp_url(stats_product.id),
        params={
            "base_from": "2026-10-01",
            "base_to": "2026-10-31",
            "current_from": "2026-11-01",
            "current_to": "2026-11-30",
        },
        headers=headers,
    )
    assert response.status_code == 404


def test_compare_overlapping_periods_returns_422(
    client: TestClient, db: Session, stats_product: Product, stats_owner: User
) -> None:
    headers = authentication_token_from_email(
        client=client, email=stats_owner.email, db=db
    )
    response = client.get(
        _cmp_url(stats_product.id),
        params={
            "base_from": "2026-11-01",
            "base_to": "2026-11-20",
            "current_from": "2026-11-15",
            "current_to": "2026-11-30",
        },
        headers=headers,
    )
    assert response.status_code == 422


def test_compare_success(
    client: TestClient, db: Session, stats_product: Product, stats_owner: User
) -> None:
    headers = authentication_token_from_email(
        client=client, email=stats_owner.email, db=db
    )
    response = client.get(
        _cmp_url(stats_product.id),
        params={
            "base_from": "2026-10-01",
            "base_to": "2026-10-31",
            "current_from": "2026-11-01",
            "current_to": "2026-11-30",
        },
        headers=headers,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["product_id"] == str(stats_product.id)
    assert "base_period" in data
    assert "current_period" in data
    assert "revenue_change" in data
    assert data["revenue_change"]["status"] == "not_computable"  # base 期无订单


def test_compare_overlapping_allowed_with_flag(
    client: TestClient, db: Session, stats_product: Product, stats_owner: User
) -> None:
    headers = authentication_token_from_email(
        client=client, email=stats_owner.email, db=db
    )
    response = client.get(
        _cmp_url(stats_product.id),
        params={
            "base_from": "2026-11-01",
            "base_to": "2026-11-20",
            "current_from": "2026-11-15",
            "current_to": "2026-11-30",
            "allow_overlap": "true",
        },
        headers=headers,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["comparison_note"] is not None
    assert "overlap" in data["comparison_note"].lower()
