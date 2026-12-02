"""EC-012 日指标 Service 数据库测试：手算比对、NULL、幂等导入、跨租户、币种分组。

测试用户在 fixture 结束时删除，商品与日指标随 user 级联清理。
"""

import uuid
from collections.abc import Generator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app import crud
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.metrics_schemas import DailyMetricImport
from app.domains.sales.metrics_service import (
    DateRangeError,
    import_daily_metrics,
    list_daily_metrics,
    summarize_metrics,
)
from app.models import User, UserCreate
from app.models_ecommerce import (
    Platform,
    Product,
    ProductDailyMetric,
    ProductStatus,
    SourceType,
)

D1 = date(2026, 11, 1)
D2 = date(2026, 11, 2)
D3 = date(2026, 11, 3)


@pytest.fixture()
def two_owners(db: Session) -> Generator[tuple[User, User]]:
    users = [
        crud.create_user(
            session=db,
            user_create=UserCreate(
                email=f'ec012-{i}-{uuid.uuid4().hex[:8]}@example.com',
                password='password12345',
            ),
        )
        for i in range(2)
    ]
    ids = [u.id for u in users]
    yield users[0], users[1]
    db.rollback()
    for uid in ids:
        db.execute(text('DELETE FROM "user" WHERE id = :uid'), {'uid': uid})
    db.commit()


def make_product(db: Session, owner: User, sku: str = 'SKU-1') -> Product:
    product = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title='测试商品',
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def row(day: date, sku: str = 'SKU-1', **kwargs) -> DailyMetricImport:
    return DailyMetricImport(
        product_sku=sku, platform=Platform.taobao, metric_date=day, **kwargs
    )


def test_summary_matches_hand_calculation(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    report = import_daily_metrics(
        session=db,
        owner_id=owner.id,
        rows=[
            row(D1, visits=100, orders=5, units_sold=7, revenue=Decimal('350.50')),
            row(D2, visits=200, orders=10, units_sold=12, revenue=Decimal('600.00')),
            row(D3, visits=50, orders=1, units_sold=1, revenue=Decimal('49.99')),
        ],
    )
    assert report.inserted == 3
    summary = summarize_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D3
    )
    assert summary.days_in_range == 3
    assert len(summary.groups) == 1
    g = summary.groups[0]
    assert g.currency == 'CNY'
    assert (g.visits.total, g.orders.total, g.units_sold.total) == (350, 16, 20)
    assert g.revenue.total == Decimal('1000.49')
    assert g.days_with_data == 3


def test_missing_traffic_is_none_not_zero(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_daily_metrics(
        session=db,
        owner_id=owner.id,
        rows=[
            row(D1, orders=2, revenue=Decimal('10.00')),
            row(D2, visits=0, orders=1, revenue=Decimal('5.00')),
        ],
    )
    stored = db.exec(
        select(ProductDailyMetric).where(ProductDailyMetric.metric_date == D1)
    ).one()
    assert stored.visits is None
    g = summarize_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D2
    ).groups[0]
    # D1 缺失 visits，D2 的 0 是已知值
    assert (g.visits.total, g.visits.known_days) == (0, 1)
    assert (g.orders.total, g.orders.known_days) == (3, 2)


def test_all_missing_metric_total_is_none(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_daily_metrics(session=db, owner_id=owner.id, rows=[row(D1, orders=1)])
    g = summarize_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D2
    ).groups[0]
    assert g.visits.total is None and g.visits.known_days == 0
    assert g.revenue.total is None


def test_no_rows_returns_no_groups(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    summary = summarize_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D3
    )
    assert summary.groups == []
    assert summary.days_in_range == 3


def test_import_is_idempotent_and_does_not_overwrite(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    first = import_daily_metrics(
        session=db, owner_id=owner.id, rows=[row(D1, orders=1, revenue=Decimal('10.00'))]
    )
    second = import_daily_metrics(
        session=db, owner_id=owner.id, rows=[row(D1, orders=99, revenue=Decimal('999.00'))]
    )
    assert (first.inserted, first.skipped) == (1, 0)
    assert (second.inserted, second.skipped) == (0, 1)
    stored = db.exec(select(ProductDailyMetric)).all()
    mine = [m for m in stored if m.owner_id == owner.id]
    assert len(mine) == 1 and mine[0].orders == 1


def test_duplicate_day_within_one_batch_inserts_once(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    report = import_daily_metrics(
        session=db, owner_id=owner.id, rows=[row(D1, orders=1), row(D1, orders=2)]
    )
    assert (report.inserted, report.skipped) == (1, 1)


def test_import_rejects_unknown_and_cross_tenant_product(db: Session, two_owners) -> None:
    owner, other = two_owners
    make_product(db, other, sku='OTHER-SKU')
    report = import_daily_metrics(
        session=db,
        owner_id=owner.id,
        rows=[row(D1, sku='OTHER-SKU', orders=1), row(D1, sku='NOPE', orders=1)],
    )
    assert report.inserted == 0
    assert [r.message for r in report.rejected] == ['product not found'] * 2


def test_import_rejects_conversion_without_visits_only_that_row(
    db: Session, two_owners
) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    report = import_daily_metrics(
        session=db,
        owner_id=owner.id,
        rows=[
            row(D1, conversion_rate=Decimal('0.1')),
            row(D2, visits=10, conversion_rate=Decimal('0.1')),
        ],
    )
    assert (report.inserted, len(report.rejected)) == (1, 1)
    assert report.rejected[0].metric_date == D1


def test_negative_refund_kept_and_flagged(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    report = import_daily_metrics(
        session=db,
        owner_id=owner.id,
        rows=[
            row(D1, refund_amount=Decimal('30.00')),
            row(D2, refund_amount=Decimal('-10.00')),
        ],
    )
    assert len(report.warnings) == 1
    g = summarize_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D2
    ).groups[0]
    assert g.refund_amount.total == Decimal('20.00')
    assert g.negative_refund_days == 1


def test_summary_groups_by_currency(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_daily_metrics(
        session=db,
        owner_id=owner.id,
        rows=[
            row(D1, revenue=Decimal('100.00')),
            row(D2, revenue=Decimal('50.00'), currency='USD'),
        ],
    )
    groups = summarize_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D2
    ).groups
    assert [(g.currency, g.revenue.total) for g in groups] == [
        ('CNY', Decimal('100.00')),
        ('USD', Decimal('50.00')),
    ]


def test_cross_tenant_query_raises_not_found(db: Session, two_owners) -> None:
    owner, other = two_owners
    product = make_product(db, other)
    with pytest.raises(ProductNotFoundError):
        list_daily_metrics(
            session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D2
        )
    with pytest.raises(ProductNotFoundError):
        summarize_metrics(
            session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D2
        )


def test_list_range_is_inclusive_ordered_and_skips_missing_days(
    db: Session, two_owners
) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_daily_metrics(
        session=db, owner_id=owner.id, rows=[row(D3, orders=3), row(D1, orders=1)]
    )
    rows, total = list_daily_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D1, date_to=D3
    )
    assert total == 2
    assert [r.metric_date for r in rows] == [D1, D3]
    rows, total = list_daily_metrics(
        session=db, owner_id=owner.id, product_id=product.id, date_from=D2, date_to=D2
    )
    assert (rows, total) == ([], 0)


def test_list_limit_is_capped_and_range_validated(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    with pytest.raises(DateRangeError):
        list_daily_metrics(
            session=db, owner_id=owner.id, product_id=product.id, date_from=D2, date_to=D1
        )
    rows, _ = list_daily_metrics(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        date_from=D1,
        date_to=D3,
        limit=100000,
    )
    assert rows == []
