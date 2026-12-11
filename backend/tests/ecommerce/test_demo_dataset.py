"""EC-016 演示数据集：确定性、关系完整、指标与订单一致、场景覆盖、reset 保护。

本文件包含纯函数测试和数据库集成测试。
"""

import uuid
from collections import defaultdict
from collections.abc import Generator
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app import crud
from app.domains.sales.demo_dataset import (
    ResetNotAllowedError,
    build_demo_dataset,
    check_reset_allowed,
    reset_demo_dataset,
    seed_demo_dataset,
)
from app.domains.sales.metrics_service import business_date
from app.domains.sales.service import SALES_COUNTED_STATUSES, net_line_amount
from app.models import User, UserCreate
from app.models_ecommerce import (
    InventorySnapshot,
    Order,
    OrderItem,
    Product,
    ProductDailyMetric,
    Promotion,
)


def _dump(items) -> list[dict]:
    return [i.model_dump() for i in items]


def test_build_is_deterministic() -> None:
    a = build_demo_dataset()
    b = build_demo_dataset()
    assert _dump(a.products) == _dump(b.products)
    assert _dump(a.orders) == _dump(b.orders)
    assert _dump(a.metrics) == _dump(b.metrics)
    assert _dump(a.inventory) == _dump(b.inventory)
    assert _dump(a.promotions) == _dump(b.promotions)


def test_volume_is_moderate() -> None:
    ds = build_demo_dataset()
    assert 10 <= len(ds.products) <= 50
    assert 100 <= len(ds.orders) <= 1000
    assert len(ds.metrics) <= 3000
    assert len(ds.inventory) <= 3000


def test_keys_are_unique_and_references_resolve() -> None:
    ds = build_demo_dataset()
    skus = {p.sku: p.platform for p in ds.products}
    assert len(skus) == len(ds.products)
    assert all(s.startswith('DS-') for s in skus)
    order_keys = [(o.platform, o.order_no) for o in ds.orders]
    assert len(set(order_keys)) == len(order_keys)
    assert all(o.order_no.startswith('DSO-') for o in ds.orders)
    for o in ds.orders:
        assert o.items
        assert o.currency == 'CNY'
        assert o.customer_ref is None
        for it in o.items:
            assert skus[it.product_sku] == o.platform
    metric_keys = [(m.product_sku, m.metric_date) for m in ds.metrics]
    assert len(set(metric_keys)) == len(metric_keys)
    inv_keys = [(i.product_sku, i.observed_at) for i in ds.inventory]
    assert len(set(inv_keys)) == len(inv_keys)
    assert {m.product_sku for m in ds.metrics} <= set(skus)
    assert {i.product_sku for i in ds.inventory} <= set(skus)
    for promo in ds.promotions:
        assert promo.product_skus
        assert set(promo.product_skus) <= set(skus)


def test_order_totals_match_item_sums() -> None:
    for o in build_demo_dataset().orders:
        assert o.total_amount == sum((i.line_amount for i in o.items), Decimal('0'))


def test_metrics_match_orders() -> None:
    ds = build_demo_dataset()
    expected: dict = defaultdict(lambda: [0, 0, Decimal('0.00')])
    for o in ds.orders:
        if o.status not in SALES_COUNTED_STATUSES:
            continue
        day = business_date(o.ordered_at)
        for it in o.items:
            row = expected[(it.product_sku, day)]
            row[0] += 1
            row[1] += it.quantity - (it.refund_quantity or 0)
            row[2] += net_line_amount(it.line_amount, it.quantity, it.refund_quantity)
    checked = 0
    for m in ds.metrics:
        if m.orders is None:
            # 刻意缺失的日期：全部指标为 NULL（不是 0），并说明原因
            assert m.units_sold is None and m.revenue is None
            assert m.coverage_note
            continue
        orders, units, revenue = expected.get(
            (m.product_sku, m.metric_date), [0, 0, Decimal('0.00')]
        )
        assert (m.orders, m.units_sold, m.revenue) == (orders, units, revenue), m
        checked += 1
    assert checked > 0
    # 每个有计入订单的 (商品, 业务日) 都必须有对应日指标行或明确缺失行
    present = {(m.product_sku, m.metric_date) for m in ds.metrics}
    assert set(expected) <= present


def _overlap(a, b) -> bool:
    a_end = a.ends_at or a.starts_at + timedelta(days=36500)
    b_end = b.ends_at or b.starts_at + timedelta(days=36500)
    return a.starts_at < b_end and b.starts_at < a_end


def test_scenarios_are_covered() -> None:
    ds = build_demo_dataset()
    assert any(m.visits is None for m in ds.metrics)
    assert any(m.refund_amount is not None and m.refund_amount < 0 for m in ds.metrics)
    assert any(i.quantity_on_hand == 0 for i in ds.inventory)
    assert any(i.quantity_on_hand is None for i in ds.inventory)
    assert any(
        i.collected_at is not None
        and i.collected_at - i.observed_at > timedelta(hours=24)
        for i in ds.inventory
    )
    assert any(
        o.status.value == 'completed' and any(it.refund_quantity for it in o.items)
        for o in ds.orders
    )
    assert {o.status.value for o in ds.orders} >= {'paid', 'completed', 'cancelled', 'refunded'}
    promos = ds.promotions
    assert any(
        _overlap(a, b) and set(a.product_skus) & set(b.product_skus)
        for i, a in enumerate(promos)
        for b in promos[i + 1 :]
    )
    assert any(
        (p.discount_type.value == 'percent_off' and not (0 < p.discount_value <= 100))
        or (p.discount_type.value != 'percent_off' and p.discount_value == 0)
        for p in promos
    )


def test_reset_guard() -> None:
    check_reset_allowed(fastapi_env='development', allow_reset=False)
    check_reset_allowed(fastapi_env=None, allow_reset=True)
    for env in (None, 'production'):
        with pytest.raises(ResetNotAllowedError):
            check_reset_allowed(fastapi_env=env, allow_reset=False)


# --- 数据库集成测试 ---


@pytest.fixture()
def demo_owner(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f'ec016-demo-{uuid.uuid4().hex[:8]}@example.com',
            password='password12345',
        ),
    )
    uid = user.id
    yield user
    db.rollback()
    db.execute(text('DELETE FROM "user" WHERE id = :uid'), {'uid': uid})
    db.commit()


def _count_demo(session: Session, owner_id: uuid.UUID) -> dict[str, int]:
    return {
        'products': session.exec(
            select(Product.id).where(Product.owner_id == owner_id, Product.is_demo == True)  # noqa: E712
        ).all().__len__(),
        'orders': session.exec(
            select(Order.id).where(Order.owner_id == owner_id, Order.is_demo == True)  # noqa: E712
        ).all().__len__(),
        'order_items': session.exec(
            select(OrderItem.id).where(OrderItem.owner_id == owner_id, OrderItem.is_demo == True)  # noqa: E712
        ).all().__len__(),
        'metrics': session.exec(
            select(ProductDailyMetric.id).where(
                ProductDailyMetric.owner_id == owner_id, ProductDailyMetric.is_demo == True  # noqa: E712
            )
        ).all().__len__(),
        'inventory': session.exec(
            select(InventorySnapshot.id).where(
                InventorySnapshot.owner_id == owner_id, InventorySnapshot.is_demo == True  # noqa: E712
            )
        ).all().__len__(),
        'promotions': session.exec(
            select(Promotion.id).where(Promotion.owner_id == owner_id, Promotion.is_demo == True)  # noqa: E712
        ).all().__len__(),
    }


def test_seed_inserts_all_data(db: Session, demo_owner: User) -> None:
    stats = seed_demo_dataset(db, demo_owner.id)
    assert stats['products'] == 20
    assert stats['orders'] == 300
    assert stats['order_items'] == 300
    assert 100 < stats['metrics'] < 200
    assert 300 < stats['inventory'] < 500
    assert stats['promotions'] == 4
    counts = _count_demo(db, demo_owner.id)
    assert counts['products'] == 20
    assert counts['orders'] == 300
    assert counts['order_items'] == 300
    assert counts['promotions'] == 4


def test_seed_is_idempotent(db: Session, demo_owner: User) -> None:
    seed_demo_dataset(db, demo_owner.id)
    counts1 = _count_demo(db, demo_owner.id)
    stats2 = seed_demo_dataset(db, demo_owner.id)
    counts2 = _count_demo(db, demo_owner.id)
    assert stats2['products'] == 0
    assert stats2['orders'] == 0
    assert counts1 == counts2


def test_reset_removes_only_demo(db: Session, demo_owner: User) -> None:
    seed_demo_dataset(db, demo_owner.id)
    # 添加非 demo 商品
    real_product = Product(
        owner_id=demo_owner.id,
        sku='REAL-001',
        platform='taobao',
        title='真实商品',
        status='active',
        source_type='manual',
        is_demo=False,
    )
    db.add(real_product)
    db.commit()
    db.refresh(real_product)
    before = _count_demo(db, demo_owner.id)
    assert before['products'] == 20
    reset_stats = reset_demo_dataset(db, demo_owner.id)
    assert reset_stats['products'] == 20
    assert reset_stats['orders'] == 300
    after = _count_demo(db, demo_owner.id)
    assert after['products'] == 0
    assert after['orders'] == 0
    assert after['order_items'] == 0
    assert after['metrics'] == 0
    assert after['inventory'] == 0
    assert after['promotions'] == 0
    real_check = db.get(Product, real_product.id)
    assert real_check is not None
    assert real_check.sku == 'REAL-001'


def test_reset_then_seed_works(db: Session, demo_owner: User) -> None:
    seed_demo_dataset(db, demo_owner.id)
    reset_demo_dataset(db, demo_owner.id)
    counts_after_reset = _count_demo(db, demo_owner.id)
    assert counts_after_reset['products'] == 0
    stats = seed_demo_dataset(db, demo_owner.id)
    assert stats['products'] == 20
    assert stats['orders'] == 300
    counts = _count_demo(db, demo_owner.id)
    assert counts['products'] == 20
    assert counts['orders'] == 300


# --- demo 标识 ---


def _make_product(db: Session, owner_id: uuid.UUID, sku: str, is_demo: bool) -> Product:
    product = Product(
        owner_id=owner_id,
        sku=sku,
        platform='taobao',
        title='标识测试商品',
        status='active',
        source_type='demo' if is_demo else 'manual',
        is_demo=is_demo,
        list_price=Decimal('100.00'),
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def _make_demo_order(db: Session, owner_id: uuid.UUID, product: Product, order_no: str) -> Order:
    from datetime import UTC, datetime

    ordered_at = datetime(2026, 10, 1, 8, 0, tzinfo=UTC)
    order = Order(
        owner_id=owner_id,
        order_no=order_no,
        platform=product.platform,
        status='completed',
        ordered_at=ordered_at,
        currency='CNY',
        total_amount=Decimal('100.00'),
        source_type='demo',
        is_demo=True,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderItem(
            owner_id=owner_id,
            order_id=order.id,
            product_id=product.id,
            quantity=1,
            unit_price=Decimal('100.0000'),
            line_amount=Decimal('100.00'),
            currency='CNY',
            source_type='demo',
            is_demo=True,
        )
    )
    db.commit()
    return order


def test_aggregate_reports_demo_flag(db: Session, demo_owner: User) -> None:
    from datetime import date

    from app.domains.sales.stats_service import aggregate_sales

    demo_product = _make_product(db, demo_owner.id, 'FLAG-DEMO-1', is_demo=True)
    _make_demo_order(db, demo_owner.id, demo_product, 'FLAG-ORD-1')
    result = aggregate_sales(
        session=db,
        owner_id=demo_owner.id,
        product_id=demo_product.id,
        date_from=date(2026, 10, 1),
        date_to=date(2026, 10, 1),
    )
    assert result.is_demo is True
    assert result.total_revenue == Decimal('100.00')

    real_product = _make_product(db, demo_owner.id, 'FLAG-REAL-1', is_demo=False)
    real_result = aggregate_sales(
        session=db,
        owner_id=demo_owner.id,
        product_id=real_product.id,
        date_from=date(2026, 10, 1),
        date_to=date(2026, 10, 1),
    )
    assert real_result.is_demo is False


def test_product_api_exposes_demo_flag(
    client, db: Session, demo_owner: User
) -> None:
    from tests.utils.user import authentication_token_from_email

    product = _make_product(db, demo_owner.id, 'FLAG-API-1', is_demo=True)
    headers = authentication_token_from_email(
        client=client, email=demo_owner.email, db=db
    )
    resp = client.get(f'/api/v1/products/{product.id}', headers=headers)
    assert resp.status_code == 200
    assert resp.json()['is_demo'] is True
