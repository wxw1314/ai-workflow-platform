# EC-013 库存只读 API 测试：认证、当前库存状态、历史排序、范围与分页上限、跨租户 404。
# 数据通过 Service 导入；库存快照随 user、product 级联删除。

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.domains.sales.inventory_schemas import InventorySnapshotImport
from app.domains.sales.inventory_service import (
    MAX_RANGE_DAYS,
    import_inventory_snapshots,
)
from app.models import User, UserCreate
from app.models_ecommerce import (
    Platform,
    Product,
    ProductStatus,
    SourceType,
)
from tests.utils.user import user_authentication_headers

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
BASE = f'{settings.API_V1_STR}/products'


def _iso(ts: datetime) -> str:
    return ts.isoformat().replace('+00:00', 'Z')


def _make_user(db: Session, tag: str) -> User:
    email = f'ec013-api-{tag}-{uuid.uuid4().hex[:8]}@example.com'
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password='password12345')
    )


def _headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(
        client=client, email=user.email, password='password12345'
    )


def _snap(at: datetime, qty: int | None, **kwargs) -> InventorySnapshotImport:
    return InventorySnapshotImport(
        product_sku='SKU-1',
        platform=Platform.taobao,
        observed_at=at,
        quantity_on_hand=qty,
        **kwargs,
    )


def _seed(db: Session, user: User, snaps: list[InventorySnapshotImport]) -> Product:
    product = Product(
        owner_id=user.id,
        sku='SKU-1',
        platform=Platform.taobao,
        title='测试商品',
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    if snaps:
        import_inventory_snapshots(session=db, owner_id=user.id, rows=snaps)
    return product


def _current(product_id: uuid.UUID) -> str:
    return f'{BASE}/{product_id}/inventory'


def _history(product_id: uuid.UUID) -> str:
    return f'{BASE}/{product_id}/inventory/history'


@pytest.fixture()
def users(db: Session) -> Generator[tuple[User, User]]:
    a, b = _make_user(db, 'a'), _make_user(db, 'b')
    ids = [a.id, b.id]
    yield a, b
    db.rollback()
    for uid in ids:
        db.execute(text('DELETE FROM "user" WHERE id = :u'), {'u': uid})
    db.commit()


def test_unauthenticated_rejected(client: TestClient) -> None:
    pid = uuid.uuid4()
    assert client.get(_current(pid)).status_code == 401
    params = {'start': _iso(T0), 'end': _iso(T0 + timedelta(days=1))}
    assert client.get(_history(pid), params=params).status_code == 401


def test_current_inventory_states(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(
        db,
        a,
        [_snap(T0, 12), _snap(T0 + timedelta(hours=1), 0), _snap(T0 + timedelta(hours=2), None)],
    )
    headers = _headers(client, a)
    url = _current(product.id)

    r = client.get(url, params={'as_of': _iso(T0 + timedelta(minutes=30))}, headers=headers)
    assert r.status_code == 200, r.text
    assert (r.json()['status'], r.json()['quantity_on_hand']) == ('known', 12)

    r = client.get(url, params={'as_of': _iso(T0 + timedelta(hours=1, minutes=30))}, headers=headers)
    assert (r.json()['status'], r.json()['quantity_on_hand']) == ('known', 0)

    r = client.get(url, params={'as_of': _iso(T0 + timedelta(hours=3))}, headers=headers)
    body = r.json()
    assert (body['status'], body['quantity_on_hand']) == ('unknown', None)
    assert body['last_known_quantity'] == 0

    r = client.get(url, params={'as_of': _iso(T0 - timedelta(days=1))}, headers=headers)
    assert r.json()['status'] == 'no_data'


def test_current_inventory_defaults_to_now(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(db, a, [_snap(T0, 5)])
    r = client.get(_current(product.id), headers=_headers(client, a))
    assert r.status_code == 200, r.text
    assert (r.json()['status'], r.json()['quantity_on_hand']) == ('known', 5)


def test_current_inventory_rejects_naive_as_of(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(db, a, [])
    r = client.get(
        _current(product.id), params={'as_of': '2026-11-01T08:00:00'}, headers=_headers(client, a)
    )
    assert r.status_code == 422


def test_history_sorted_with_delay_status(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(
        db,
        a,
        [
            _snap(T0 + timedelta(hours=2), 30),
            _snap(T0, 10, collected_at=T0 + timedelta(minutes=5)),
            _snap(T0 + timedelta(hours=1), 20, collected_at=T0 + timedelta(days=3)),
        ],
    )
    r = client.get(
        _history(product.id),
        params={'start': _iso(T0), 'end': _iso(T0 + timedelta(days=1))},
        headers=_headers(client, a),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['count'] == 3
    assert [d['quantity_on_hand'] for d in body['data']] == [10, 20, 30]
    assert [d['delay_status'] for d in body['data']] == ['on_time', 'delayed', 'unknown']
    assert body['data'][2]['collection_delay_seconds'] is None


def test_history_range_and_pagination_limits(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(db, a, [_snap(T0, 1)])
    headers = _headers(client, a)
    url = _history(product.id)
    ok = client.get(
        url,
        params={'start': _iso(T0), 'end': _iso(T0 + timedelta(days=MAX_RANGE_DAYS))},
        headers=headers,
    )
    assert ok.status_code == 200, ok.text
    too_long = client.get(
        url,
        params={'start': _iso(T0), 'end': _iso(T0 + timedelta(days=MAX_RANGE_DAYS, seconds=1))},
        headers=headers,
    )
    assert too_long.status_code == 422
    base = {'start': _iso(T0), 'end': _iso(T0 + timedelta(days=1))}
    reversed_range = client.get(url, params={'start': base['end'], 'end': base['start']}, headers=headers)
    assert reversed_range.status_code == 422
    empty = client.get(url, params={'start': base['start'], 'end': base['start']}, headers=headers)
    assert empty.status_code == 422
    naive = client.get(
        url, params={'start': '2026-11-01T08:00:00', 'end': '2026-11-02T08:00:00'}, headers=headers
    )
    assert naive.status_code == 422
    assert client.get(url, params={**base, 'limit': 101}, headers=headers).status_code == 422
    assert client.get(url, params={**base, 'skip': -1}, headers=headers).status_code == 422
    assert client.get(url, params={'start': base['start']}, headers=headers).status_code == 422
    assert client.get(url, params={**base, 'end': 'bogus'}, headers=headers).status_code == 422


def test_cross_tenant_and_unknown_product_404(client: TestClient, db: Session, users) -> None:
    a, b = users
    product = _seed(db, a, [_snap(T0, 1)])
    headers_b = _headers(client, b)
    params = {'start': _iso(T0), 'end': _iso(T0 + timedelta(days=1))}
    assert client.get(_current(product.id), headers=headers_b).status_code == 404
    assert client.get(_history(product.id), params=params, headers=headers_b).status_code == 404
    assert client.get(_current(uuid.uuid4()), headers=headers_b).status_code == 404
    assert client.get(_history(uuid.uuid4()), params=params, headers=headers_b).status_code == 404
