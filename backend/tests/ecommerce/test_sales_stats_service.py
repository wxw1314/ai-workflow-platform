"""EC-015 销售统计 Service 数据库测试：聚合结果与手算一致、边界条件。"""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.domains.sales.metrics_service import DateRangeError
from app.domains.sales.schemas import OrderImport, OrderItemImport
from app.domains.sales.service import import_orders
from app.domains.sales.stats_service import aggregate_sales, compare_sales
from app.models import User, UserCreate
from app.models_ecommerce import (
    OrderStatus,
    Platform,
    Product,
    ProductStatus,
    SourceType,
)


def _dt(year: int, month: int, day: int, hour: int = 10) -> datetime:
    """UTC 时间戳辅助函数（上海业务日切 UTC 16:00，10:00 在同一天）。"""
    return datetime(year, month, day, hour, 0, tzinfo=UTC)


@pytest.fixture()
def owner(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec015-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    uid = user.id
    yield user
    db.rollback()
    db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


@pytest.fixture()
def other_owner(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec015-other-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    uid = user.id
    yield user
    db.rollback()
    db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


def make_product(db: Session, owner: User, sku: str = "SKU-A") -> Product:
    p = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title="测试商品",
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def import_one_order(
    db: Session,
    owner: User,
    order_no: str,
    ordered_at: datetime,
    status: OrderStatus,
    sku: str,
    quantity: int,
    unit_price: str,
    line_amount: str,
    refund_quantity: int | None = None,
    total_amount: str | None = None,
) -> None:
    item = OrderItemImport(
        product_sku=sku,
        quantity=quantity,
        unit_price=Decimal(unit_price),
        line_amount=Decimal(line_amount),
        refund_quantity=refund_quantity,
    )
    order = OrderImport(
        order_no=order_no,
        platform=Platform.taobao,
        status=status,
        ordered_at=ordered_at,
        total_amount=Decimal(total_amount or line_amount),
        items=[item],
    )
    import_orders(session=db, owner_id=owner.id, orders=[order])


# --- 聚合基础测试 ---

def test_aggregate_no_orders_returns_zeros(db: Session, owner: User) -> None:
    p = make_product(db, owner)
    result = aggregate_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        date_from=__import__("datetime").date(2026, 11, 1),
        date_to=__import__("datetime").date(2026, 11, 30),
    )
    assert result.order_count == 0
    assert result.total_revenue == Decimal("0.00")
    assert result.total_units_sold == 0
    assert result.days_with_orders == 0


def test_aggregate_single_order_matches_manual(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner)
    # 2026-11-05 10:00 UTC = 2026-11-05 上海业务日
    import_one_order(
        db, owner, "O-AGG-1", _dt(2026, 11, 5), OrderStatus.paid,
        "SKU-A", quantity=3, unit_price="50.0000", line_amount="150.00",
    )
    result = aggregate_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        date_from=_date(2026, 11, 1),
        date_to=_date(2026, 11, 30),
    )
    assert result.order_count == 1
    assert result.total_revenue == Decimal("150.00")
    assert result.total_units_sold == 3
    assert result.days_with_orders == 1
    assert result.days_in_range == 30


def test_aggregate_excluded_status_not_counted(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner)
    import_one_order(
        db, owner, "O-CANCEL", _dt(2026, 11, 5), OrderStatus.cancelled,
        "SKU-A", quantity=2, unit_price="50.0000", line_amount="100.00",
    )
    result = aggregate_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        date_from=_date(2026, 11, 1),
        date_to=_date(2026, 11, 30),
    )
    assert result.order_count == 0
    assert result.total_revenue == Decimal("0.00")
    assert result.total_units_sold == 0


def test_aggregate_partial_refund_uses_net_amount(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner)
    # 4件，退1件，净额=150 * 3/4 = 112.50
    import_one_order(
        db, owner, "O-REFUND", _dt(2026, 11, 5), OrderStatus.completed,
        "SKU-A", quantity=4, unit_price="37.5000", line_amount="150.00",
        refund_quantity=1,
    )
    result = aggregate_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        date_from=_date(2026, 11, 1),
        date_to=_date(2026, 11, 30),
    )
    assert result.total_revenue == Decimal("112.50")
    assert result.total_units_sold == 3  # 4 - 1


def test_aggregate_multiple_orders_sum_correctly(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner)
    import_one_order(
        db, owner, "O-M1", _dt(2026, 11, 5), OrderStatus.paid,
        "SKU-A", quantity=2, unit_price="50.0000", line_amount="100.00",
    )
    import_one_order(
        db, owner, "O-M2", _dt(2026, 11, 10), OrderStatus.shipped,
        "SKU-A", quantity=3, unit_price="50.0000", line_amount="150.00",
    )
    result = aggregate_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        date_from=_date(2026, 11, 1),
        date_to=_date(2026, 11, 30),
    )
    assert result.order_count == 2
    assert result.total_revenue == Decimal("250.00")
    assert result.total_units_sold == 5
    assert result.days_with_orders == 2


def test_aggregate_outside_range_not_counted(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner)
    # 在区间外下单
    import_one_order(
        db, owner, "O-OUT", _dt(2026, 10, 31), OrderStatus.paid,
        "SKU-A", quantity=2, unit_price="50.0000", line_amount="100.00",
    )
    result = aggregate_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        date_from=_date(2026, 11, 1),
        date_to=_date(2026, 11, 30),
    )
    assert result.order_count == 0


def test_aggregate_missing_note_present_when_days_missing(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner)
    import_one_order(
        db, owner, "O-MISS", _dt(2026, 11, 15), OrderStatus.paid,
        "SKU-A", quantity=1, unit_price="10.0000", line_amount="10.00",
    )
    result = aggregate_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        date_from=_date(2026, 11, 1),
        date_to=_date(2026, 11, 30),
    )
    assert result.missing_note is not None
    assert "29" in result.missing_note  # 30 天只有 1 天有订单


def test_aggregate_cross_tenant_raises(db: Session, owner: User, other_owner: User) -> None:
    from datetime import date as _date

    from app.domains.products.service import ProductNotFoundError
    p = make_product(db, owner)
    with pytest.raises(ProductNotFoundError):
        aggregate_sales(
            session=db,
            owner_id=other_owner.id,
            product_id=p.id,
            date_from=_date(2026, 11, 1),
            date_to=_date(2026, 11, 30),
        )


def test_aggregate_invalid_date_range_raises(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner)
    with pytest.raises(DateRangeError):
        aggregate_sales(
            session=db,
            owner_id=owner.id,
            product_id=p.id,
            date_from=_date(2026, 11, 30),
            date_to=_date(2026, 11, 1),
        )


# --- 双期对比测试 ---

def test_compare_sales_basic(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner, sku="SKU-CMP")
    import_one_order(
        db, owner, "O-CMP-BASE", _dt(2026, 10, 15), OrderStatus.paid,
        "SKU-CMP", quantity=2, unit_price="50.0000", line_amount="100.00",
    )
    import_one_order(
        db, owner, "O-CMP-CUR", _dt(2026, 11, 15), OrderStatus.paid,
        "SKU-CMP", quantity=3, unit_price="50.0000", line_amount="150.00",
    )
    result = compare_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        base_from=_date(2026, 10, 1),
        base_to=_date(2026, 10, 31),
        current_from=_date(2026, 11, 1),
        current_to=_date(2026, 11, 30),
    )
    assert result.revenue_change.status == "computed"
    assert result.revenue_change.value == Decimal("0.5000")  # (150-100)/100
    assert result.units_change.status == "computed"
    assert result.units_change.value == Decimal("0.5000")  # (3-2)/2


def test_compare_zero_base_not_computable(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner, sku="SKU-ZERO")
    import_one_order(
        db, owner, "O-ZERO-CUR", _dt(2026, 11, 15), OrderStatus.paid,
        "SKU-ZERO", quantity=1, unit_price="10.0000", line_amount="10.00",
    )
    result = compare_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        base_from=_date(2026, 10, 1),
        base_to=_date(2026, 10, 31),
        current_from=_date(2026, 11, 1),
        current_to=_date(2026, 11, 30),
    )
    assert result.revenue_change.status == "not_computable"
    assert result.units_change.status == "not_computable"
    assert result.orders_change.status == "not_computable"


def test_compare_overlapping_periods_raises(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner, sku="SKU-OVR")
    with pytest.raises(DateRangeError):
        compare_sales(
            session=db,
            owner_id=owner.id,
            product_id=p.id,
            base_from=_date(2026, 11, 1),
            base_to=_date(2026, 11, 20),
            current_from=_date(2026, 11, 15),
            current_to=_date(2026, 11, 30),
        )


def test_compare_overlapping_allowed_with_note(db: Session, owner: User) -> None:
    from datetime import date as _date
    p = make_product(db, owner, sku="SKU-OVR2")
    result = compare_sales(
        session=db,
        owner_id=owner.id,
        product_id=p.id,
        base_from=_date(2026, 11, 1),
        base_to=_date(2026, 11, 20),
        current_from=_date(2026, 11, 15),
        current_to=_date(2026, 11, 30),
        allow_overlap=True,
    )
    assert result.comparison_note is not None
    assert "overlap" in result.comparison_note.lower()
