"""EC-017 销售商品表现 API 测试：认证、跨租户 404、参数校验 422、排序正确性。"""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.domains.sales.schemas import OrderImport, OrderItemImport
from app.domains.sales.service import import_orders
from app.models import User, UserCreate
from app.models_ecommerce import OrderStatus, Platform, Product, ProductStatus, SourceType
from tests.utils.user import authentication_token_from_email

BASE = f"{settings.API_V1_STR}/sales/performance"


def _trend_url(product_id: object) -> str:
    return f"{BASE}/products/{product_id}/trend"


def _top_url() -> str:
    return f"{BASE}/products/top"


def _summary_url() -> str:
    return f"{BASE}/summary"


def _dt(year: int, month: int, day: int, hour: int = 10) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=UTC)


@pytest.fixture()
def perf_owner(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec017-owner-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    uid = user.id
    yield user
    db.rollback()
    db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


@pytest.fixture()
def perf_other(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec017-other-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    uid = user.id
    yield user
    db.rollback()
    db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


@pytest.fixture()
def perf_product(db: Session, perf_owner: User) -> Product:
    p = Product(
        owner_id=perf_owner.id,
        sku="PERF-SKU",
        platform=Platform.taobao,
        title="表现测试商品",
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    item = OrderItemImport(
        product_sku="PERF-SKU",
        quantity=4,
        unit_price=Decimal("25.00"),
        line_amount=Decimal("100.00"),
    )
    order = OrderImport(
        order_no="PERF-O-1",
        platform=Platform.taobao,
        status=OrderStatus.paid,
        ordered_at=_dt(2026, 11, 15),
        total_amount=Decimal("100.00"),
        items=[item],
    )
    import_orders(session=db, owner_id=perf_owner.id, orders=[order])
    return p


# ---------------------------------------------------------------------------
# trend
# ---------------------------------------------------------------------------

class TestTrendEndpoint:
    def test_requires_auth(self, client: TestClient, perf_product: Product) -> None:
        resp = client.get(
            _trend_url(perf_product.id),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
        )
        assert resp.status_code == 401

    def test_cross_tenant_returns_404(
        self, client: TestClient, db: Session, perf_product: Product, perf_other: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_other.email, db=db)
        resp = client.get(
            _trend_url(perf_product.id),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
            headers=headers,
        )
        assert resp.status_code == 404

    def test_invalid_range_returns_422(
        self, client: TestClient, db: Session, perf_product: Product, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _trend_url(perf_product.id),
            params={"date_from": "2026-11-30", "date_to": "2026-11-01"},
            headers=headers,
        )
        assert resp.status_code == 422

    def test_success_returns_trend(
        self, client: TestClient, db: Session, perf_product: Product, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _trend_url(perf_product.id),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["product_id"] == str(perf_product.id)
        assert data["days_in_range"] == 30
        assert data["days_with_orders"] == 1
        assert len(data["points"]) == 1
        assert data["points"][0]["business_date"] == "2026-11-15"
        assert data["points"][0]["revenue"] == "100.00"
        assert data["points"][0]["units_sold"] == 4
        assert "metric_definition" in data

    def test_no_orders_returns_empty_points(
        self, client: TestClient, db: Session, perf_product: Product, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _trend_url(perf_product.id),
            params={"date_from": "2026-10-01", "date_to": "2026-10-31"},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["points"] == []
        assert data["days_with_orders"] == 0


# ---------------------------------------------------------------------------
# top
# ---------------------------------------------------------------------------

class TestTopEndpoint:
    def test_requires_auth(self, client: TestClient) -> None:
        resp = client.get(
            _top_url(),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
        )
        assert resp.status_code == 401

    def test_invalid_range_returns_422(
        self, client: TestClient, db: Session, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _top_url(),
            params={"date_from": "2026-11-30", "date_to": "2026-11-01"},
            headers=headers,
        )
        assert resp.status_code == 422

    def test_invalid_sort_by_returns_422(
        self, client: TestClient, db: Session, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _top_url(),
            params={
                "date_from": "2026-11-01",
                "date_to": "2026-11-30",
                "sort_by": "invalid",
            },
            headers=headers,
        )
        assert resp.status_code == 422

    def test_success_returns_ranked_items(
        self, client: TestClient, db: Session, perf_product: Product, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _top_url(),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "items" in data
        assert data["sort_by"] == "revenue"
        assert data["sort_order"] == "desc"
        assert len(data["items"]) >= 1
        assert data["items"][0]["product_id"] == str(perf_product.id)
        assert data["items"][0]["total_revenue"] == "100.00"

    def test_cross_tenant_items_excluded(
        self, client: TestClient, db: Session, perf_other: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_other.email, db=db)
        resp = client.get(
            _top_url(),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
            headers=headers,
        )
        assert resp.status_code == 200
        # perf_other 没有自己的订单
        assert resp.json()["items"] == []


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

class TestSummaryEndpoint:
    def test_requires_auth(self, client: TestClient) -> None:
        resp = client.get(
            _summary_url(),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
        )
        assert resp.status_code == 401

    def test_invalid_range_returns_422(
        self, client: TestClient, db: Session, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _summary_url(),
            params={"date_from": "2026-11-30", "date_to": "2026-11-01"},
            headers=headers,
        )
        assert resp.status_code == 422

    def test_success_returns_summary(
        self, client: TestClient, db: Session, perf_product: Product, perf_owner: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_owner.email, db=db)
        resp = client.get(
            _summary_url(),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_revenue"] == "100.00"
        assert data["total_units_sold"] == 4
        assert data["order_count"] == 1
        assert data["product_count"] == 1
        assert data["days_in_range"] == 30
        assert data["days_with_orders"] == 1
        assert "metric_definition" in data

    def test_no_orders_returns_zero_summary(
        self, client: TestClient, db: Session, perf_other: User
    ) -> None:
        headers = authentication_token_from_email(client=client, email=perf_other.email, db=db)
        resp = client.get(
            _summary_url(),
            params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_revenue"] == "0.00"
        assert data["order_count"] == 0
        assert data["product_count"] == 0
