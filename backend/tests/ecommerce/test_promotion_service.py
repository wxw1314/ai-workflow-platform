# EC-014 促销 Service 测试：窗口过滤、默认状态、叠加标记、缺少关联、跨租户与 owner 不一致。
# 数据用 ORM 直接构造；促销与关联随 user 级联删除。

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app import crud
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.promotion_service import (
    PromotionNotFoundError,
    PromotionRangeError,
    get_promotion,
    list_product_promotions,
    list_promotions,
)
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

T0 = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
D = timedelta(days=1)
AS_OF = T0 + 10 * D


def _make_user(db: Session, tag: str) -> User:
    email = f'ec014-svc-{tag}-{uuid.uuid4().hex[:8]}@example.com'
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password='password12345')
    )


def _product(db: Session, user: User) -> Product:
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
    return product


def _promo(
    db: Session,
    user: User,
    start: datetime,
    end: datetime | None,
    status: PromotionStatus = PromotionStatus.active,
    value: str = '85.00',
    name: str = '活动',
) -> Promotion:
    promo = Promotion(
        owner_id=user.id,
        name=name,
        status=status,
        discount_type=PromotionDiscountType.percent_off,
        discount_value=Decimal(value),
        starts_at=start,
        ends_at=end,
        source_type=SourceType.manual,
    )
    db.add(promo)
    db.commit()
    db.refresh(promo)
    return promo


def _link(db: Session, owner: User, promo: Promotion, product: Product) -> None:
    db.add(PromotionProduct(owner_id=owner.id, promotion_id=promo.id, product_id=product.id))
    db.commit()


@pytest.fixture()
def users(db: Session) -> Generator[tuple[User, User]]:
    a, b = _make_user(db, 'a'), _make_user(db, 'b')
    ids = [a.id, b.id]
    yield a, b
    db.rollback()
    for uid in ids:
        db.execute(text('DELETE FROM "user" WHERE id = :u'), {'u': uid})
    db.commit()


def _query(db: Session, user: User, product: Product, start: datetime, end: datetime, **kw):
    return list_product_promotions(
        session=db, owner_id=user.id, product_id=product.id, start=start, end=end, as_of=AS_OF, **kw
    )


def test_window_is_half_open(db: Session, users) -> None:
    a, _ = users
    product = _product(db, a)
    promo = _promo(db, a, T0, T0 + 2 * D)
    _link(db, a, promo, product)
    assert _query(db, a, product, T0 + 2 * D, T0 + 3 * D).count == 0
    assert _query(db, a, product, T0 - D, T0).count == 0
    assert _query(db, a, product, T0 + 2 * D - timedelta(seconds=1), T0 + 3 * D).count == 1
    assert _query(db, a, product, T0 - D, T0 + timedelta(seconds=1)).count == 1


def test_open_ended_promotion_matches_later_window(db: Session, users) -> None:
    a, _ = users
    product = _product(db, a)
    promo = _promo(db, a, T0, None)
    _link(db, a, promo, product)
    result = _query(db, a, product, T0 + 100 * D, T0 + 101 * D)
    assert result.count == 1
    assert result.data[0].ends_at is None
    assert result.data[0].time_state == 'running'


def test_default_statuses_exclude_draft_and_cancelled(db: Session, users) -> None:
    a, _ = users
    product = _product(db, a)
    for status in PromotionStatus:
        _link(db, a, _promo(db, a, T0, T0 + 2 * D, status=status), product)
    default = _query(db, a, product, T0, T0 + 2 * D)
    assert {p.status for p in default.data} == {
        PromotionStatus.scheduled, PromotionStatus.active, PromotionStatus.ended
    }
    explicit = _query(db, a, product, T0, T0 + 2 * D, statuses=[PromotionStatus.draft])
    assert [p.status for p in explicit.data] == [PromotionStatus.draft]


def test_overlap_is_marked_not_priced(db: Session, users) -> None:
    a, _ = users
    product = _product(db, a)
    p1 = _promo(db, a, T0, T0 + 2 * D, name='一')
    p2 = _promo(db, a, T0 + D, T0 + 3 * D, name='二')
    p3 = _promo(db, a, T0 + 5 * D, T0 + 6 * D, name='三')
    for p in (p1, p2, p3):
        _link(db, a, p, product)
    result = _query(db, a, product, T0, T0 + 10 * D)
    by_id = {p.id: p for p in result.data}
    assert result.has_overlap is True
    assert by_id[p1.id].overlaps_with == [p2.id]
    assert by_id[p2.id].overlaps_with == [p1.id]
    assert by_id[p3.id].overlaps_with == []
    assert 'not computed' in result.note


def test_promotion_without_products_is_flagged(db: Session, users) -> None:
    a, _ = users
    product = _product(db, a)
    promo = _promo(db, a, T0, T0 + 2 * D)
    data, total = list_promotions(session=db, owner_id=a.id, as_of=AS_OF)
    assert total == 1
    assert data[0].product_count == 0
    assert 'no associated products' in data[0].data_warnings
    assert _query(db, a, product, T0, T0 + 2 * D).count == 0
    assert get_promotion(session=db, owner_id=a.id, promotion_id=promo.id).product_ids == []


def test_status_mismatch_and_discount_warnings(db: Session, users) -> None:
    a, _ = users
    product = _product(db, a)
    promo = _promo(db, a, T0, T0 + 2 * D, status=PromotionStatus.active, value='150.00')
    _link(db, a, promo, product)
    item = _query(db, a, product, T0, T0 + 2 * D).data[0]
    assert item.time_state == 'expired'
    assert any('active' in w for w in item.data_warnings)
    assert any('percent_off' in w for w in item.data_warnings)
    assert item.discount_value == Decimal('150.00')


def test_cross_tenant_isolation(db: Session, users) -> None:
    a, b = users
    product = _product(db, a)
    promo = _promo(db, a, T0, T0 + 2 * D)
    _link(db, a, promo, product)
    with pytest.raises(ProductNotFoundError):
        _query(db, b, product, T0, T0 + 2 * D)
    with pytest.raises(PromotionNotFoundError):
        get_promotion(session=db, owner_id=b.id, promotion_id=promo.id)
    with pytest.raises(PromotionNotFoundError):
        get_promotion(session=db, owner_id=b.id, promotion_id=uuid.uuid4())
    assert list_promotions(session=db, owner_id=b.id)[1] == 0


def test_inconsistent_owner_rows_rejected_by_database(db: Session, users) -> None:
    # 复合外键 (promotion_id, owner_id) / (product_id, owner_id) 使数据库直接拒绝
    # owner 不一致的关联行；Service 的 owner 双重过滤保留为纵深防御
    a, b = users
    product = _product(db, a)
    foreign_promo = _promo(db, b, T0, T0 + 2 * D)
    # b 的促销关联到 a 的商品：不论关联行 owner 写谁，都违反其中一个复合外键
    for link_owner in (a, b):
        with pytest.raises(IntegrityError):
            _link(db, link_owner, foreign_promo, product)
        db.rollback()
    own_promo = _promo(db, a, T0, T0 + 2 * D)
    # 关联行 owner 写成 b：与促销和商品的 owner 都不一致
    with pytest.raises(IntegrityError):
        _link(db, b, own_promo, product)
    db.rollback()
    assert _query(db, a, product, T0, T0 + 2 * D).count == 0


def test_range_errors(db: Session, users) -> None:
    a, _ = users
    product = _product(db, a)
    with pytest.raises(PromotionRangeError):
        _query(db, a, product, datetime(2026, 11, 1), T0 + D)
    with pytest.raises(PromotionRangeError):
        _query(db, a, product, T0 + D, T0)
    with pytest.raises(PromotionRangeError):
        list_promotions(session=db, owner_id=a.id, start=T0)
    with pytest.raises(PromotionRangeError):
        list_promotions(session=db, owner_id=a.id, start=T0, end=T0 + 400 * D)


def test_list_pagination_and_order(db: Session, users) -> None:
    a, _ = users
    ps = [_promo(db, a, T0 + i * D, T0 + (i + 1) * D, name=f'活动{i}') for i in (2, 0, 1)]
    data, total = list_promotions(session=db, owner_id=a.id, limit=2, as_of=AS_OF)
    assert total == 3
    assert [p.name for p in data] == ['活动0', '活动1']
    rest, _ = list_promotions(session=db, owner_id=a.id, skip=2, limit=2, as_of=AS_OF)
    assert [p.id for p in rest] == [ps[0].id]
    capped, _ = list_promotions(session=db, owner_id=a.id, limit=100000, as_of=AS_OF)
    assert len(capped) == 3
