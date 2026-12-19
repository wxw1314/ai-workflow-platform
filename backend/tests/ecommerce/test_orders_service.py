"""EC-011 订单域 Service 数据库测试：幂等导入、金额差异、FK、跨租户、只读查询。

测试用户在 fixture 结束时删除，订单、明细、商品随 user 级联清理。
"""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import crud
from app.domains.sales.schemas import OrderImport, OrderItemImport
from app.domains.sales.service import (
    OrderNotFoundError,
    get_order,
    import_orders,
    list_order_items,
    list_orders,
)
from app.models import User, UserCreate
from app.models_ecommerce import (
    Order,
    OrderItem,
    OrderStatus,
    Platform,
    Product,
    ProductStatus,
    SourceType,
)

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)


@pytest.fixture()
def two_owners(db: Session) -> Generator[tuple[User, User]]:
    users = [
        crud.create_user(
            session=db,
            user_create=UserCreate(
                email=f'ec011-{i}-{uuid.uuid4().hex[:8]}@example.com',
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


def make_product(
    db: Session, owner: User, sku: str = 'SKU-1', platform: Platform = Platform.taobao
) -> Product:
    product = Product(
        owner_id=owner.id,
        sku=sku,
        platform=platform,
        title='测试商品',
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def make_order(
    order_no: str = 'O-1',
    platform: Platform = Platform.taobao,
    status: OrderStatus = OrderStatus.paid,
    total: str = '100.00',
    items: list[OrderItemImport] | None = None,
    **kwargs,
) -> OrderImport:
    if items is None:
        items = [
            OrderItemImport(
                product_sku='SKU-1',
                quantity=2,
                unit_price=Decimal('50.0000'),
                line_amount=Decimal('100.00'),
            )
        ]
    return OrderImport(
        order_no=order_no,
        platform=platform,
        status=status,
        ordered_at=T0,
        total_amount=Decimal(total),
        items=items,
        **kwargs,
    )


def test_import_saves_order_and_items(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    report = import_orders(session=db, owner_id=owner.id, orders=[make_order()])
    assert (report.inserted, report.skipped) == (1, 0)
    assert report.rejected == []

    order = db.exec(select(Order).where(Order.owner_id == owner.id)).one()
    assert order.total_amount == Decimal('100.00')
    assert order.currency == 'CNY'
    assert order.source_type == SourceType.import_
    items = db.exec(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    assert len(items) == 1
    assert items[0].product_id == product.id
    assert items[0].owner_id == owner.id


def test_reimport_is_idempotent(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    import_orders(session=db, owner_id=owner.id, orders=[make_order()])
    report = import_orders(session=db, owner_id=owner.id, orders=[make_order()])
    assert (report.inserted, report.skipped) == (0, 1)
    orders, total = list_orders(session=db, owner_id=owner.id)
    assert total == 1
    assert len(list_order_items(session=db, owner_id=owner.id, order_id=orders[0].id)) == 1


def test_same_order_no_on_other_platform_allowed(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner, platform=Platform.taobao)
    make_product(db, owner, platform=Platform.jd)
    report = import_orders(
        session=db,
        owner_id=owner.id,
        orders=[make_order(), make_order(platform=Platform.jd)],
    )
    assert report.inserted == 2


def test_amount_mismatch_is_warning_not_rejection(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    report = import_orders(
        session=db, owner_id=owner.id, orders=[make_order(total='95.00')]
    )
    assert report.inserted == 1
    assert len(report.warnings) == 1
    assert report.warnings[0].order_no == 'O-1'
    assert 'customer' not in report.warnings[0].message.lower()


def test_consistent_amounts_produce_no_warning(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    report = import_orders(session=db, owner_id=owner.id, orders=[make_order()])
    assert report.warnings == []


def test_unknown_product_rejected_without_partial_write(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    bad = make_order(
        order_no='O-BAD',
        items=[
            OrderItemImport(
                product_sku='NO-SUCH',
                quantity=1,
                unit_price=Decimal('10'),
                line_amount=Decimal('10.00'),
            )
        ],
        total='10.00',
    )
    report = import_orders(session=db, owner_id=owner.id, orders=[bad, make_order()])
    assert (report.inserted, len(report.rejected)) == (1, 1)
    assert report.rejected[0].order_no == 'O-BAD'
    nos = {o.order_no for o in list_orders(session=db, owner_id=owner.id)[0]}
    assert nos == {'O-1'}


def test_other_owner_product_cannot_be_referenced(db: Session, two_owners) -> None:
    owner_a, owner_b = two_owners
    make_product(db, owner_b)
    report = import_orders(session=db, owner_id=owner_a.id, orders=[make_order()])
    assert report.inserted == 0
    assert len(report.rejected) == 1
    assert list_orders(session=db, owner_id=owner_a.id)[1] == 0


def test_item_currency_must_match_order(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    item = OrderItemImport(
        product_sku='SKU-1',
        quantity=1,
        unit_price=Decimal('10'),
        line_amount=Decimal('10.00'),
        currency='USD',
    )
    report = import_orders(
        session=db, owner_id=owner.id, orders=[make_order(items=[item], total='10.00')]
    )
    assert report.inserted == 0
    assert len(report.rejected) == 1


def test_order_without_items_allowed(db: Session, two_owners) -> None:
    owner, _ = two_owners
    report = import_orders(
        session=db, owner_id=owner.id, orders=[make_order(items=[])]
    )
    assert report.inserted == 1


def test_get_order_cross_tenant_not_found(db: Session, two_owners) -> None:
    owner_a, owner_b = two_owners
    make_product(db, owner_a)
    import_orders(session=db, owner_id=owner_a.id, orders=[make_order()])
    order = list_orders(session=db, owner_id=owner_a.id)[0][0]
    assert get_order(session=db, owner_id=owner_a.id, order_id=order.id).id == order.id
    with pytest.raises(OrderNotFoundError):
        get_order(session=db, owner_id=owner_b.id, order_id=order.id)
    with pytest.raises(OrderNotFoundError):
        list_order_items(session=db, owner_id=owner_b.id, order_id=order.id)
    assert list_orders(session=db, owner_id=owner_b.id) == ([], 0)


def test_list_orders_filters_and_page_cap(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    import_orders(
        session=db,
        owner_id=owner.id,
        orders=[
            make_order(order_no='O-1'),
            make_order(order_no='O-2', status=OrderStatus.cancelled),
        ],
    )
    rows, total = list_orders(session=db, owner_id=owner.id, status=OrderStatus.cancelled)
    assert total == 1 and rows[0].order_no == 'O-2'
    rows, total = list_orders(session=db, owner_id=owner.id, limit=10_000)
    assert total == 2 and len(rows) == 2


def test_fk_delete_order_cascades_and_product_restricted(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_orders(session=db, owner_id=owner.id, orders=[make_order()])
    # 先取成普通 UUID：commit/rollback 后 ORM 对象会过期，原生 SQL 删除后再刷新会报 ObjectDeletedError
    order_id = list_orders(session=db, owner_id=owner.id)[0][0].id
    product_id = product.id

    with pytest.raises(IntegrityError):
        db.execute(text('DELETE FROM products WHERE id = :pid'), {'pid': product_id})
        db.commit()
    db.rollback()

    db.execute(text('DELETE FROM orders WHERE id = :oid'), {'oid': order_id})
    db.commit()
    left = db.execute(
        text('SELECT count(*) FROM order_items WHERE order_id = :oid'), {'oid': order_id}
    ).one()
    assert left[0] == 0
