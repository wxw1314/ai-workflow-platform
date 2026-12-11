"""EC-013 库存 Service 数据库测试：幂等、乱序、未知与 0、跨租户、延迟标识。

测试用户在 fixture 结束时删除，商品与库存快照随 user 级联清理。
"""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlmodel import Session, select

from app import crud
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.inventory_schemas import InventorySnapshotImport
from app.domains.sales.inventory_service import (
    MAX_IMPORT_ROWS,
    InventoryRangeError,
    get_current_inventory,
    import_inventory_snapshots,
    list_inventory_history,
    to_public,
)
from app.models import User, UserCreate
from app.models_ecommerce import (
    InventorySnapshot,
    Platform,
    Product,
    ProductStatus,
    SourceType,
)

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
END = T0 + timedelta(days=30)


@pytest.fixture()
def two_owners(db: Session) -> Generator[tuple[User, User]]:
    users = [
        crud.create_user(
            session=db,
            user_create=UserCreate(
                email=f'ec013-{i}-{uuid.uuid4().hex[:8]}@example.com',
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


def row(
    at: datetime, qty: int | None = 10, sku: str = 'SKU-1', **kwargs
) -> InventorySnapshotImport:
    return InventorySnapshotImport(
        product_sku=sku,
        platform=Platform.taobao,
        observed_at=at,
        quantity_on_hand=qty,
        **kwargs,
    )


def test_import_saves_snapshot(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    report = import_inventory_snapshots(
        session=db, owner_id=owner.id, rows=[row(T0, 7, collected_at=T0)]
    )
    assert (report.inserted, report.skipped) == (1, 0)
    stored = db.exec(
        select(InventorySnapshot).where(InventorySnapshot.owner_id == owner.id)
    ).one()
    assert stored.product_id == product.id
    assert stored.quantity_on_hand == 7
    assert stored.source_type == SourceType.import_


def test_import_is_idempotent_and_marks_conflict(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    import_inventory_snapshots(
        session=db, owner_id=owner.id, rows=[row(T0, 10, warehouse='A')]
    )
    same = import_inventory_snapshots(
        session=db, owner_id=owner.id, rows=[row(T0, 10, warehouse='A')]
    )
    assert (same.inserted, same.skipped, same.conflicts) == (0, 1, [])
    diff = import_inventory_snapshots(
        session=db, owner_id=owner.id, rows=[row(T0, 99, warehouse='B')]
    )
    assert (diff.inserted, diff.skipped, len(diff.conflicts)) == (0, 1, 1)
    stored = db.exec(
        select(InventorySnapshot).where(InventorySnapshot.owner_id == owner.id)
    ).all()
    assert len(stored) == 1
    assert (stored[0].quantity_on_hand, stored[0].warehouse) == (10, 'A')


def test_duplicate_instant_within_one_batch_inserts_once(db: Session, two_owners) -> None:
    owner, _ = two_owners
    make_product(db, owner)
    report = import_inventory_snapshots(
        session=db, owner_id=owner.id, rows=[row(T0, 1), row(T0, 2)]
    )
    assert (report.inserted, report.skipped, len(report.conflicts)) == (1, 1, 1)


def test_out_of_order_arrival_sorted_by_observed_at(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_inventory_snapshots(
        session=db,
        owner_id=owner.id,
        rows=[row(T0 + timedelta(hours=2), 30), row(T0, 10)],
    )
    import_inventory_snapshots(
        session=db, owner_id=owner.id, rows=[row(T0 + timedelta(hours=1), 20)]
    )
    rows, total = list_inventory_history(
        session=db, owner_id=owner.id, product_id=product.id, start=T0, end=END
    )
    assert total == 3
    assert [r.quantity_on_hand for r in rows] == [10, 20, 30]


def test_late_arriving_old_snapshot_does_not_change_current(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_inventory_snapshots(
        session=db, owner_id=owner.id, rows=[row(T0 + timedelta(hours=2), 30)]
    )
    import_inventory_snapshots(session=db, owner_id=owner.id, rows=[row(T0, 10)])
    cur = get_current_inventory(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        as_of=T0 + timedelta(hours=5),
    )
    assert (cur.status, cur.quantity_on_hand) == ('known', 30)
    earlier = get_current_inventory(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        as_of=T0 + timedelta(hours=1),
    )
    assert earlier.quantity_on_hand == 10


def test_zero_stock_is_known_not_unknown(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_inventory_snapshots(session=db, owner_id=owner.id, rows=[row(T0, 0)])
    cur = get_current_inventory(
        session=db, owner_id=owner.id, product_id=product.id, as_of=T0 + timedelta(hours=1)
    )
    assert (cur.status, cur.quantity_on_hand) == ('known', 0)


def test_latest_null_is_unknown_with_last_known(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_inventory_snapshots(
        session=db,
        owner_id=owner.id,
        rows=[row(T0, 12), row(T0 + timedelta(hours=1), None)],
    )
    cur = get_current_inventory(
        session=db, owner_id=owner.id, product_id=product.id, as_of=T0 + timedelta(hours=2)
    )
    assert cur.status == 'unknown'
    assert cur.quantity_on_hand is None
    assert cur.last_known_quantity == 12
    assert cur.last_known_observed_at == T0
    stored = db.exec(
        select(InventorySnapshot).where(InventorySnapshot.quantity_on_hand.is_(None))  # type: ignore[union-attr]
    ).all()
    assert len(stored) >= 1


def test_no_snapshot_returns_no_data(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    cur = get_current_inventory(
        session=db, owner_id=owner.id, product_id=product.id, as_of=T0
    )
    assert cur.status == 'no_data'
    assert cur.quantity_on_hand is None and cur.last_known_quantity is None


def test_only_null_snapshots_have_no_last_known(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_inventory_snapshots(session=db, owner_id=owner.id, rows=[row(T0, None)])
    cur = get_current_inventory(
        session=db, owner_id=owner.id, product_id=product.id, as_of=T0 + timedelta(hours=1)
    )
    assert cur.status == 'unknown' and cur.last_known_quantity is None


def test_import_rejects_invalid_rows_only_that_row(db: Session, two_owners) -> None:
    owner, other = two_owners
    make_product(db, owner)
    make_product(db, other, sku='OTHER-SKU')
    naive = InventorySnapshotImport(
        product_sku='SKU-1',
        platform=Platform.taobao,
        observed_at=datetime(2026, 11, 1, 9, 0),
        quantity_on_hand=1,
    )
    future = row(datetime.now(UTC) + timedelta(hours=1), 5)
    report = import_inventory_snapshots(
        session=db,
        owner_id=owner.id,
        rows=[
            naive,
            future,
            row(T0, 1, sku='OTHER-SKU'),
            row(T0, 1, sku='NOPE'),
            row(T0, 8),
        ],
    )
    assert report.inserted == 1
    assert [r.message for r in report.rejected] == [
        'observed_at must be timezone-aware',
        'observed_at is in the future',
        'product not found',
        'product not found',
    ]


def test_negative_quantity_rejected_by_schema() -> None:
    with pytest.raises(ValidationError):
        row(T0, -1)


def test_import_row_limit(db: Session, two_owners) -> None:
    owner, _ = two_owners
    rows = [row(T0 + timedelta(seconds=i)) for i in range(MAX_IMPORT_ROWS + 1)]
    with pytest.raises(ValueError):
        import_inventory_snapshots(session=db, owner_id=owner.id, rows=rows)


def test_delay_marked_in_report_and_output(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    report = import_inventory_snapshots(
        session=db,
        owner_id=owner.id,
        rows=[
            row(T0, 1, collected_at=T0 + timedelta(hours=1)),
            row(T0 + timedelta(hours=1), 2, collected_at=T0 + timedelta(days=3)),
            row(T0 + timedelta(hours=2), 3),
        ],
    )
    assert report.inserted == 3
    messages = sorted(w.message for w in report.warnings)
    assert messages == ['collected_at missing; delay unknown', 'snapshot collected with delay']
    rows, _ = list_inventory_history(
        session=db, owner_id=owner.id, product_id=product.id, start=T0, end=END
    )
    assert [to_public(r).delay_status for r in rows] == ['on_time', 'delayed', 'unknown']
    assert to_public(rows[2]).collection_delay_seconds is None


def test_cross_tenant_access_raises_not_found(db: Session, two_owners) -> None:
    owner, other = two_owners
    product = make_product(db, other)
    with pytest.raises(ProductNotFoundError):
        get_current_inventory(session=db, owner_id=owner.id, product_id=product.id)
    with pytest.raises(ProductNotFoundError):
        list_inventory_history(
            session=db, owner_id=owner.id, product_id=product.id, start=T0, end=END
        )


def test_history_range_is_half_open_and_validated(db: Session, two_owners) -> None:
    owner, _ = two_owners
    product = make_product(db, owner)
    import_inventory_snapshots(
        session=db,
        owner_id=owner.id,
        rows=[row(T0, 1), row(T0 + timedelta(hours=1), 2)],
    )
    rows, total = list_inventory_history(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        start=T0,
        end=T0 + timedelta(hours=1),
    )
    assert total == 1 and rows[0].quantity_on_hand == 1
    with pytest.raises(InventoryRangeError):
        list_inventory_history(
            session=db, owner_id=owner.id, product_id=product.id, start=END, end=T0
        )
    capped, _ = list_inventory_history(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        start=T0,
        end=END,
        limit=100000,
    )
    assert len(capped) == 2
