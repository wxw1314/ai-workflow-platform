# EC-014 促销只读 API 测试：认证、列表与详情、商品促销背景、422/404、无写入入口。

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.domains.sales.promotion_service import MAX_RANGE_DAYS
from app.models import User, UserCreate
from app.models_ecommerce import (
    Platform,
    Product,
    ProductStatus,
    Promotion,
    PromotionDiscountType,
    PromotionProduct,
    PromotionStatus,
    SourceType,
)
from tests.utils.user import user_authentication_headers

T0 = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
D = timedelta(days=1)
API = settings.API_V1_STR


def _iso(ts: datetime) -> str:
    return ts.isoformat().replace('+00:00', 'Z')


def _make_user(db: Session, tag: str) -> User:
    email = f'ec014-api-{tag}-{uuid.uuid4().hex[:8]}@example.com'
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password='password12345')
    )


def _headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(
        client=client, email=user.email, password='password12345'
    )


def _seed(db: Session, user: User) -> tuple[Product, Promotion]:
    product = Product(
        owner_id=user.id,
        sku=f'SKU-{uuid.uuid4().hex[:8]}',
        platform=Platform.taobao,
        title='测试商品',
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    promo = Promotion(
        owner_id=user.id,
        name='双十一',
        status=PromotionStatus.active,
        discount_type=PromotionDiscountType.percent_off,
        discount_value=Decimal('85.00'),
        starts_at=T0,
        ends_at=T0 + 2 * D,
        source_type=SourceType.manual,
    )
    db.add(promo)
    db.commit()
    db.refresh(promo)
    db.add(PromotionProduct(owner_id=user.id, promotion_id=promo.id, product_id=product.id))
    db.commit()
    return product, promo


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
    params = {'start': _iso(T0), 'end': _iso(T0 + D)}
    assert client.get(f'{API}/promotions').status_code == 401
    assert client.get(f'{API}/promotions/{pid}').status_code == 401
    assert client.get(f'{API}/products/{pid}/promotions', params=params).status_code == 401


def test_list_and_detail(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product, promo = _seed(db, a)
    headers = _headers(client, a)
    r = client.get(f'{API}/promotions', headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['count'] == 1
    assert body['data'][0]['product_count'] == 1
    assert Decimal(body['data'][0]['discount_value']) == Decimal('85.00')
    assert body['data'][0]['currency'] == 'CNY'
    d = client.get(f'{API}/promotions/{promo.id}', headers=headers)
    assert d.status_code == 200, d.text
    assert d.json()['product_ids'] == [str(product.id)]
    window = {'start': _iso(T0 + 2 * D), 'end': _iso(T0 + 3 * D)}
    assert client.get(f'{API}/promotions', params=window, headers=headers).json()['count'] == 0


def test_product_promotions_background(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product, promo = _seed(db, a)
    r = client.get(
        f'{API}/products/{product.id}/promotions',
        params={'start': _iso(T0), 'end': _iso(T0 + 5 * D)},
        headers=_headers(client, a),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['count'] == 1
    assert body['data'][0]['id'] == str(promo.id)
    assert body['has_overlap'] is False
    assert 'not computed' in body['note']


def test_invalid_inputs_422(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product, _promo = _seed(db, a)
    headers = _headers(client, a)
    url = f'{API}/products/{product.id}/promotions'
    good = {'start': _iso(T0), 'end': _iso(T0 + D)}
    too_long = {'start': _iso(T0), 'end': _iso(T0 + timedelta(days=MAX_RANGE_DAYS, seconds=1))}
    assert client.get(url, params=too_long, headers=headers).status_code == 422
    assert client.get(url, params={'start': good['end'], 'end': good['start']}, headers=headers).status_code == 422
    naive = {'start': '2026-11-01T00:00:00', 'end': '2026-11-02T00:00:00'}
    assert client.get(url, params=naive, headers=headers).status_code == 422
    assert client.get(url, params={'start': good['start']}, headers=headers).status_code == 422
    assert client.get(url, params={**good, 'status': 'bogus'}, headers=headers).status_code == 422
    lst = f'{API}/promotions'
    assert client.get(lst, params={'start': good['start']}, headers=headers).status_code == 422
    assert client.get(lst, params={'limit': 101}, headers=headers).status_code == 422
    assert client.get(lst, params={'skip': -1}, headers=headers).status_code == 422
    assert client.get(f'{API}/promotions/not-a-uuid', headers=headers).status_code == 422


def test_cross_tenant_and_unknown_404(client: TestClient, db: Session, users) -> None:
    a, b = users
    product, promo = _seed(db, a)
    headers_b = _headers(client, b)
    params = {'start': _iso(T0), 'end': _iso(T0 + D)}
    assert client.get(f'{API}/promotions/{promo.id}', headers=headers_b).status_code == 404
    assert client.get(f'{API}/promotions/{uuid.uuid4()}', headers=headers_b).status_code == 404
    assert client.get(f'{API}/products/{product.id}/promotions', params=params, headers=headers_b).status_code == 404
    assert client.get(f'{API}/products/{uuid.uuid4()}/promotions', params=params, headers=headers_b).status_code == 404
    assert client.get(f'{API}/promotions', headers=headers_b).json()['count'] == 0


def test_no_write_endpoints(client: TestClient, db: Session, users) -> None:
    a, _ = users
    product, promo = _seed(db, a)
    headers = _headers(client, a)
    body = {'name': 'x'}
    assert client.post(f'{API}/promotions', json=body, headers=headers).status_code == 405
    assert client.put(f'{API}/promotions/{promo.id}', json=body, headers=headers).status_code == 405
    assert client.patch(f'{API}/promotions/{promo.id}', json=body, headers=headers).status_code == 405
    assert client.delete(f'{API}/promotions/{promo.id}', headers=headers).status_code == 405
    assert client.post(f'{API}/products/{product.id}/promotions', json=body, headers=headers).status_code == 405
