"""EC-017 销售商品表现 Service 测试：趋势展开、排名、同值稳定、空数据、汇总。"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlmodel import Session

from app import crud
from app.domains.sales.metrics_service import DateRangeError
from app.domains.sales.performance_service import (
    product_trend,
    rank_products,
    summarize_sales,
)
from app.domains.sales.schemas import OrderImport, OrderItemImport
from app.domains.sales.service import import_orders
from app.models import UserCreate
from app.models_ecommerce import OrderStatus, Platform, Product, ProductStatus, SourceType


def _dt(year: int, month: int, day: int, hour: int = 10) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=UTC)


def _make_user(db: Session, prefix: str = "perf") -> object:
    return crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec017-{prefix}-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )


def _make_product(db: Session, owner_id: uuid.UUID, sku: str, title: str = "商品") -> Product:
    p = Product(
        owner_id=owner_id,
        sku=sku,
        platform=Platform.taobao,
        title=title,
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def _make_order(
    db: Session,
    owner_id: uuid.UUID,
    order_no: str,
    sku: str,
    ordered_at: datetime,
    quantity: int = 2,
    unit_price: str = "50.00",
    line_amount: str = "100.00",
    status: OrderStatus = OrderStatus.paid,
) -> None:
    item = OrderItemImport(
        product_sku=sku,
        quantity=quantity,
        unit_price=Decimal(unit_price),
        line_amount=Decimal(line_amount),
    )
    order = OrderImport(
        order_no=order_no,
        platform=Platform.taobao,
        status=status,
        ordered_at=ordered_at,
        total_amount=Decimal(line_amount),
        items=[item],
    )
    import_orders(session=db, owner_id=owner_id, orders=[order])


# ---------------------------------------------------------------------------
# product_trend
# ---------------------------------------------------------------------------

class TestProductTrend:
    def test_trend_basic(self, db: Session) -> None:
        user = _make_user(db, "trend-basic")
        p = _make_product(db, user.id, "T-BASIC")
        _make_order(db, user.id, "T-B-1", "T-BASIC", _dt(2026, 11, 10))
        _make_order(db, user.id, "T-B-2", "T-BASIC", _dt(2026, 11, 12))

        result = product_trend(
            session=db,
            owner_id=user.id,
            product_id=p.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )

        assert result.product_id == p.id
        assert result.days_in_range == 30
        assert result.days_with_orders == 2
        assert len(result.points) == 2
        # 升序排列
        assert result.points[0].business_date < result.points[1].business_date

    def test_trend_no_orders_returns_empty(self, db: Session) -> None:
        user = _make_user(db, "trend-empty")
        p = _make_product(db, user.id, "T-EMPTY")

        result = product_trend(
            session=db,
            owner_id=user.id,
            product_id=p.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )

        assert result.days_with_orders == 0
        assert result.points == []

    def test_trend_cross_tenant_raises(self, db: Session) -> None:
        user = _make_user(db, "trend-owner")
        other = _make_user(db, "trend-other")
        p = _make_product(db, user.id, "T-OWNER")

        from app.domains.products.service import ProductNotFoundError
        with pytest.raises(ProductNotFoundError):
            product_trend(
                session=db,
                owner_id=other.id,
                product_id=p.id,
                date_from=_dt(2026, 11, 1).date(),
                date_to=_dt(2026, 11, 30).date(),
            )

    def test_trend_invalid_range_raises(self, db: Session) -> None:
        user = _make_user(db, "trend-range")
        p = _make_product(db, user.id, "T-RANGE")

        with pytest.raises(DateRangeError):
            product_trend(
                session=db,
                owner_id=user.id,
                product_id=p.id,
                date_from=_dt(2026, 11, 30).date(),
                date_to=_dt(2026, 11, 1).date(),
            )

    def test_trend_excludes_uncounted_status(self, db: Session) -> None:
        user = _make_user(db, "trend-status")
        p = _make_product(db, user.id, "T-STATUS")
        _make_order(
            db, user.id, "T-S-1", "T-STATUS", _dt(2026, 11, 10),
            status=OrderStatus.cancelled
        )

        result = product_trend(
            session=db,
            owner_id=user.id,
            product_id=p.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )
        assert result.days_with_orders == 0
        assert result.points == []

    def test_trend_point_values(self, db: Session) -> None:
        user = _make_user(db, "trend-vals")
        p = _make_product(db, user.id, "T-VALS")
        _make_order(
            db, user.id, "T-V-1", "T-VALS", _dt(2026, 11, 15),
            quantity=3, line_amount="150.00"
        )

        result = product_trend(
            session=db,
            owner_id=user.id,
            product_id=p.id,
            date_from=_dt(2026, 11, 15).date(),
            date_to=_dt(2026, 11, 15).date(),
        )
        assert len(result.points) == 1
        pt = result.points[0]
        assert pt.revenue == Decimal("150.00")
        assert pt.units_sold == 3
        assert pt.order_count == 1


# ---------------------------------------------------------------------------
# rank_products
# ---------------------------------------------------------------------------

class TestRankProducts:
    def test_rank_top_by_revenue(self, db: Session) -> None:
        user = _make_user(db, "rank-rev")
        p1 = _make_product(db, user.id, "R-P1", "商品A")
        p2 = _make_product(db, user.id, "R-P2", "商品B")
        # p1: 300, p2: 100
        _make_order(db, user.id, "R-R-1", "R-P1", _dt(2026, 11, 10),
                    quantity=3, line_amount="300.00")
        _make_order(db, user.id, "R-R-2", "R-P2", _dt(2026, 11, 10),
                    quantity=1, line_amount="100.00")

        result = rank_products(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
            sort_by="revenue",
            sort_order="desc",
        )

        assert len(result.items) == 2
        assert result.items[0].product_id == p1.id
        assert result.items[0].total_revenue == Decimal("300.00")

    def test_rank_bottom_asc(self, db: Session) -> None:
        user = _make_user(db, "rank-asc")
        p1 = _make_product(db, user.id, "R-A-P1", "商品A2")
        p2 = _make_product(db, user.id, "R-A-P2", "商品B2")
        _make_order(db, user.id, "R-A-1", "R-A-P1", _dt(2026, 11, 10),
                    quantity=1, line_amount="50.00")
        _make_order(db, user.id, "R-A-2", "R-A-P2", _dt(2026, 11, 10),
                    quantity=5, line_amount="500.00")

        result = rank_products(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
            sort_by="revenue",
            sort_order="asc",
        )

        assert result.items[0].product_id == p1.id

    def test_rank_stable_on_equal_revenue(self, db: Session) -> None:
        user = _make_user(db, "rank-stable")
        p1 = _make_product(db, user.id, "R-S-P1")
        p2 = _make_product(db, user.id, "R-S-P2")
        # 相同销售额
        _make_order(db, user.id, "R-S-1", "R-S-P1", _dt(2026, 11, 10),
                    quantity=2, line_amount="100.00")
        _make_order(db, user.id, "R-S-2", "R-S-P2", _dt(2026, 11, 10),
                    quantity=2, line_amount="100.00")

        result1 = rank_products(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
            sort_by="revenue",
            sort_order="desc",
        )
        result2 = rank_products(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
            sort_by="revenue",
            sort_order="desc",
        )
        # 两次结果顺序一致（稳定排序）
        assert [i.product_id for i in result1.items] == [i.product_id for i in result2.items]

    def test_rank_empty_when_no_orders(self, db: Session) -> None:
        user = _make_user(db, "rank-empty")
        _make_product(db, user.id, "R-E-P1")

        result = rank_products(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )

        assert result.items == []

    def test_rank_cross_tenant_isolation(self, db: Session) -> None:
        user = _make_user(db, "rank-iso")
        other = _make_user(db, "rank-iso-other")
        _make_product(db, other.id, "R-ISO-OTHER")
        _make_order(db, other.id, "R-ISO-O-1", "R-ISO-OTHER", _dt(2026, 11, 10),
                    quantity=1, line_amount="999.00")

        result = rank_products(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )

        assert result.items == []

    def test_rank_invalid_sort_by_raises(self, db: Session) -> None:
        user = _make_user(db, "rank-invalid")
        with pytest.raises(ValueError):
            rank_products(
                session=db,
                owner_id=user.id,
                date_from=_dt(2026, 11, 1).date(),
                date_to=_dt(2026, 11, 30).date(),
                sort_by="invalid",
            )

    def test_rank_limit(self, db: Session) -> None:
        user = _make_user(db, "rank-limit")
        for i in range(5):
            _make_product(db, user.id, f"R-L-P{i}", f"商品{i}")
            _make_order(db, user.id, f"R-L-O{i}", f"R-L-P{i}", _dt(2026, 11, 10),
                        quantity=1, line_amount=f"{(i+1)*10}.00")

        result = rank_products(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
            limit=3,
        )
        assert len(result.items) == 3


# ---------------------------------------------------------------------------
# summarize_sales
# ---------------------------------------------------------------------------

class TestSummarizeSales:
    def test_summary_basic(self, db: Session) -> None:
        user = _make_user(db, "sum-basic")
        _make_product(db, user.id, "S-P1")
        _make_product(db, user.id, "S-P2")
        _make_order(db, user.id, "S-O-1", "S-P1", _dt(2026, 11, 10),
                    quantity=2, line_amount="200.00")
        _make_order(db, user.id, "S-O-2", "S-P2", _dt(2026, 11, 15),
                    quantity=3, line_amount="150.00")

        result = summarize_sales(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )

        assert result.total_revenue == Decimal("350.00")
        assert result.total_units_sold == 5
        assert result.order_count == 2
        assert result.product_count == 2
        assert result.days_with_orders == 2
        assert result.days_in_range == 30

    def test_summary_no_orders_returns_zeros(self, db: Session) -> None:
        user = _make_user(db, "sum-empty")

        result = summarize_sales(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )

        assert result.total_revenue == Decimal("0.00")
        assert result.order_count == 0
        assert result.product_count == 0

    def test_summary_cross_tenant_isolation(self, db: Session) -> None:
        user = _make_user(db, "sum-iso")
        other = _make_user(db, "sum-iso-other")
        _make_product(db, other.id, "S-ISO-P")
        _make_order(db, other.id, "S-ISO-O", "S-ISO-P", _dt(2026, 11, 10),
                    quantity=1, line_amount="999.00")

        result = summarize_sales(
            session=db,
            owner_id=user.id,
            date_from=_dt(2026, 11, 1).date(),
            date_to=_dt(2026, 11, 30).date(),
        )
        assert result.total_revenue == Decimal("0.00")

    def test_summary_invalid_range_raises(self, db: Session) -> None:
        user = _make_user(db, "sum-range")
        with pytest.raises(DateRangeError):
            summarize_sales(
                session=db,
                owner_id=user.id,
                date_from=_dt(2026, 11, 30).date(),
                date_to=_dt(2026, 11, 1).date(),
            )
