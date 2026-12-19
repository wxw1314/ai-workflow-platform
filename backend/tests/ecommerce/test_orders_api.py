# EC-011 订单只读 API 测试：认证、分页上限、过滤、详情含明细、跨租户 404。
# 数据通过 Service 导入；清理时先删订单再删用户，避免 product RESTRICT 与级联删除顺序冲突。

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
from app.models_ecommerce import (
    OrderStatus,
    Platform,
    Product,
    ProductStatus,
    SourceType,
)
from tests.utils.user import user_authentication_headers

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
URL = f'{settings.API_V1_STR}/orders/'


def _make_user(db: Session, tag: str) -> User:
    email = f'ec011-api-{tag}-{uuid.uuid4().hex[:8]}@example.com'
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password='password12345')
    )


def _headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(
        client=client, email=user.email, password='password12345'
    )


def _seed(db: Session, user: User, order_nos: list[str], status: OrderStatus = OrderStatus.paid) -> None:
    existing = db.execute(
        text("SELECT 1 FROM products WHERE owner_id = :u AND sku = 'SKU-1'"),
        {'u': user.id},
    ).first()
    if existing is None:
        db.add(
            Product(
                owner_id=user.id,
                sku='SKU-1',
                platform=Platform.taobao,
                title='测试商品',
                status=ProductStatus.active,
                source_type=SourceType.manual,
            )
        )
        db.commit()
    orders = [
        OrderImport(
            order_no=no,
            platform=Platform.taobao,
            status=status,
            ordered_at=T0,
            total_amount=Decimal('100.00'),
            items=[
                OrderItemImport(
                    product_sku='SKU-1',
                    quantity=2,
                    unit_price=Decimal('50.0000'),
                    line_amount=Decimal('100.00'),
                )
            ],
        )
        for no in order_nos
    ]
    import_orders(session=db, owner_id=user.id, orders=orders)


@pytest.fixture()
def users(db: Session) -> Generator[tuple[User, User]]:
    a, b = _make_user(db, 'a'), _make_user(db, 'b')
    ids = [a.id, b.id]
    yield a, b
    db.rollback()
    for uid in ids:
        db.execute(text('DELETE FROM orders WHERE owner_id = :u'), {'u': uid})
        db.execute(text('DELETE FROM "user" WHERE id = :u'), {'u': uid})
    db.commit()


def test_unauthenticated_rejected(client: TestClient) -> None:
    assert client.get(URL).status_code == 401


def test_list_and_detail_with_items(client: TestClient, db: Session, users) -> None:
    a, _ = users
    _seed(db, a, ['O-1', 'O-2'])
    headers = _headers(client, a)
    r = client.get(URL, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['count'] == 2 and len(body['data']) == 2
    assert body['data'][0]['owner_id'] == str(a.id)
    assert 'customer_ref' not in body['data'][0]

    oid = body['data'][0]['id']
    r = client.get(f'{URL}{oid}', headers=headers)
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail['total_amount'] == '100.00'
    assert len(detail['items']) == 1
    assert detail['items'][0]['quantity'] == 2
    assert detail['items'][0]['line_amount'] == '100.00'


def test_pagination_cap_and_filters(client: TestClient, db: Session, users) -> None:
    a, _ = users
    _seed(db, a, ['O-1', 'O-2', 'O-3'])
    _seed(db, a, ['O-C'], status=OrderStatus.cancelled)
    headers = _headers(client, a)
    r = client.get(URL, params={'skip': 0, 'limit': 2}, headers=headers)
    assert len(r.json()['data']) == 2 and r.json()['count'] == 4
    assert client.get(URL, params={'limit': 101}, headers=headers).status_code == 422
    assert client.get(URL, params={'skip': -1}, headers=headers).status_code == 422
    r = client.get(URL, params={'status': 'cancelled'}, headers=headers)
    assert r.json()['count'] == 1 and r.json()['data'][0]['order_no'] == 'O-C'
    r = client.get(URL, params={'platform': 'jd'}, headers=headers)
    assert r.json()['count'] == 0
    r = client.get(
        URL, params={'ordered_from': '2026-12-01T00:00:00Z'}, headers=headers
    )
    assert r.json()['count'] == 0
    assert client.get(URL, params={'status': 'bogus'}, headers=headers).status_code == 422


def test_cross_tenant_idor_denied(client: TestClient, db: Session, users) -> None:
    a, b = users
    _seed(db, a, ['O-1'])
    oid = client.get(URL, headers=_headers(client, a)).json()['data'][0]['id']
    headers_b = _headers(client, b)
    assert client.get(f'{URL}{oid}', headers=headers_b).status_code == 404
    assert client.get(URL, headers=headers_b).json()['count'] == 0
    assert client.get(f'{URL}{uuid.uuid4()}', headers=headers_b).status_code == 404
