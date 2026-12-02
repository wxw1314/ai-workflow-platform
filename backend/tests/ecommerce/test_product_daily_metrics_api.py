# EC-012 日指标只读 API 测试：认证、列表与汇总、跨度上限、分页上限、跨租户 404。
# 数据通过 Service 导入；日指标随 user、product 级联删除。

import uuid
from collections.abc import Generator
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.domains.sales.metrics_schemas import DailyMetricImport
from app.domains.sales.metrics_service import MAX_RANGE_DAYS, import_daily_metrics
from app.models import User, UserCreate
from app.models_ecommerce import (
    Platform,
    Product,
    ProductStatus,
    SourceType,
)
from tests.utils.user import user_authentication_headers

D1 = date(2026, 11, 1)
D3 = date(2026, 11, 3)
BASE = f'{settings.API_V1_STR}/products'


def _make_user(db: Session, tag: str) -> User:
    email = f'ec012-api-{tag}-{uuid.uuid4().hex[:8]}@example.com'
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password='password12345')
    )


def _headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(
        client=client, email=user.email, password='password12345'
    )


def _seed(db: Session, user: User) -> Product:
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
    rows = [
        DailyMetricImport(
            product_sku='SKU-1',
            platform=Platform.taobao,
            metric_date=D1 + timedelta(days=i),
            orders=i + 1,
            revenue=Decimal('10.00') * (i + 1),
        )
        for i in range(3)
    ]
    import_daily_metrics(session=db, owner_id=user.id, rows=rows)
    return product


def _url(product_id: uuid.UUID, suffix: str = '') -> str:
    return f'{BASE}/{product_id}/daily-metrics{suffix}'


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
    params = {'date_from': '2026-11-01', 'date_to': '2026-11-03'}
    assert client.get(_url(uuid.uuid4()), params=params).status_code == 401
    assert client.get(_url(uuid.uuid4(), '/summary'), params=params).status_code == 401


def test_list_returns_rows_in_range(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(db, a)
    headers = _headers(client, a)
    r = client.get(
        _url(product.id),
        params={'date_from': '2026-11-01', 'date_to': '2026-11-02'},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['count'] == 2
    assert [d['metric_date'] for d in body['data']] == ['2026-11-01', '2026-11-02']
    assert body['data'][0]['visits'] is None
    assert body['data'][0]['revenue'] == '10.00'


def test_summary_matches_hand_calculation(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(db, a)
    r = client.get(
        _url(product.id, '/summary'),
        params={'date_from': '2026-11-01', 'date_to': '2026-11-05'},
        headers=_headers(client, a),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['days_in_range'] == 5
    g = body['groups'][0]
    assert g['currency'] == 'CNY'
    assert g['orders'] == {'total': 6, 'known_days': 3}
    assert g['revenue'] == {'total': '60.00', 'known_days': 3}
    assert g['visits'] == {'total': None, 'known_days': 0}
    assert g['days_with_data'] == 3


def test_range_and_pagination_limits(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product = _seed(db, a)
    headers = _headers(client, a)
    url = _url(product.id)
    too_long = (D1 + timedelta(days=MAX_RANGE_DAYS)).isoformat()
    ok_end = (D1 + timedelta(days=MAX_RANGE_DAYS - 1)).isoformat()
    bad = client.get(url, params={'date_from': '2026-11-01', 'date_to': too_long}, headers=headers)
    assert bad.status_code == 422
    ok = client.get(url, params={'date_from': '2026-11-01', 'date_to': ok_end}, headers=headers)
    assert ok.status_code == 200
    reversed_range = client.get(
        url, params={'date_from': '2026-11-03', 'date_to': '2026-11-01'}, headers=headers
    )
    assert reversed_range.status_code == 422
    base = {'date_from': '2026-11-01', 'date_to': '2026-11-03'}
    assert client.get(url, params={**base, 'limit': 101}, headers=headers).status_code == 422
    assert client.get(url, params={**base, 'skip': -1}, headers=headers).status_code == 422
    assert client.get(url, params={'date_from': '2026-11-01'}, headers=headers).status_code == 422
    assert client.get(url, params={**base, 'date_to': 'bogus'}, headers=headers).status_code == 422
    summary_bad = client.get(
        _url(product.id, '/summary'),
        params={'date_from': '2026-11-03', 'date_to': '2026-11-01'},
        headers=headers,
    )
    assert summary_bad.status_code == 422


def test_cross_tenant_and_unknown_product_404(client: TestClient, db: Session, users) -> None:
    a, b = users
    product = _seed(db, a)
    headers_b = _headers(client, b)
    params = {'date_from': '2026-11-01', 'date_to': '2026-11-03'}
    assert client.get(_url(product.id), params=params, headers=headers_b).status_code == 404
    assert (
        client.get(_url(product.id, '/summary'), params=params, headers=headers_b).status_code
        == 404
    )
    assert client.get(_url(uuid.uuid4()), params=params, headers=headers_b).status_code == 404
