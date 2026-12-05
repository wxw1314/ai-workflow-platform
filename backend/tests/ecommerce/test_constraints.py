"""EC-003 数据库约束测试：直接对库验证唯一键、CHECK、排他约束、精度与级联。

测试数据使用临时用户，全部随 user 级联删除，不污染既有数据。
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app import crud
from app.models import User, UserCreate
from app.models_ecommerce import (
    CollectionRun,
    CollectionRunStatus,
    Competitor,
    CompetitorProduct,
    CompetitorProductLink,
    CompetitorSnapshot,
    InventorySnapshot,
    Order,
    OrderItem,
    OrderStatus,
    Platform,
    Product,
    ProductCost,
    ProductDailyMetric,
    ProductStatus,
    Promotion,
    PromotionDiscountType,
    PromotionProduct,
    PromotionStatus,
    SnapshotStatus,
    SourceType,
)

BASE_TIME = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)


@pytest.fixture()
def owner(db: Session) -> User:
    email = f"ec003-{datetime.now(UTC).timestamp()}@example.com"
    user = crud.create_user(
        session=db, user_create=UserCreate(email=email, password="password12345")
    )
    user_id = user.id
    yield user
    db.rollback()
    db.execute(text("DELETE FROM \"user\" WHERE id = :uid"), {"uid": user_id})
    db.commit()


def make_product(db: Session, owner: User, *, sku: str = "SKU-1") -> Product:
    product = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title="测试商品",
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def test_product_unique_per_tenant_platform_sku(db: Session, owner: User) -> None:
    make_product(db, owner)
    dup = Product(
        owner_id=owner.id,
        sku="SKU-1",
        platform=Platform.taobao,
        title="重复",
        source_type=SourceType.manual,
    )
    db.add(dup)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_enum_value_rejected_by_check(db: Session, owner: User) -> None:
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO products (id, owner_id, created_at, updated_at, is_demo,"
                " source_type, sku, platform, title, status, currency)"
                " VALUES (gen_random_uuid(), :oid, now(), now(), false, 'manual',"
                " 'X', 'taobao', 't', 'bogus', 'CNY')"
            ),
            {"oid": owner.id},
        )
        db.commit()
    db.rollback()


def test_currency_format_check(db: Session, owner: User) -> None:
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO products (id, owner_id, created_at, updated_at, is_demo,"
                " source_type, sku, platform, title, status, currency)"
                " VALUES (gen_random_uuid(), :oid, now(), now(), false, 'manual',"
                " 'X2', 'taobao', 't', 'active', 'cny')"
            ),
            {"oid": owner.id},
        )
        db.commit()
    db.rollback()


def test_money_precision_rounds_to_scale(db: Session, owner: User) -> None:
    product = make_product(db, owner)
    metric = ProductDailyMetric(
        owner_id=owner.id,
        product_id=product.id,
        metric_date=date(2026, 11, 1),
        revenue=Decimal("1234.567"),
        conversion_rate=Decimal("0.12345"),
        visits=10,
        source_type=SourceType.import_,
    )
    db.add(metric)
    db.commit()
    db.refresh(metric)
    assert metric.revenue == Decimal("1234.57")
    assert metric.conversion_rate == Decimal("0.1235")


def test_conversion_rate_requires_visits(db: Session, owner: User) -> None:
    product = make_product(db, owner, sku="SKU-CV")
    bad = ProductDailyMetric(
        owner_id=owner.id,
        product_id=product.id,
        metric_date=date(2026, 11, 2),
        conversion_rate=Decimal("0.1"),
        visits=None,
        source_type=SourceType.import_,
    )
    db.add(bad)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_product_daily_metric_unique_per_day(db: Session, owner: User) -> None:
    product = make_product(db, owner, sku="SKU-DAY")
    db.add(
        ProductDailyMetric(
            owner_id=owner.id,
            product_id=product.id,
            metric_date=date(2026, 11, 3),
            source_type=SourceType.import_,
        )
    )
    db.commit()
    db.add(
        ProductDailyMetric(
            owner_id=owner.id,
            product_id=product.id,
            metric_date=date(2026, 11, 3),
            source_type=SourceType.import_,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_product_cost_range_must_not_overlap(db: Session, owner: User) -> None:
    product = make_product(db, owner, sku="SKU-COST")
    first = ProductCost(
        owner_id=owner.id,
        product_id=product.id,
        unit_cost=Decimal("10.0000"),
        effective_from=BASE_TIME,
        effective_to=BASE_TIME + timedelta(days=10),
        source_type=SourceType.manual,
    )
    db.add(first)
    db.commit()

    overlap = ProductCost(
        owner_id=owner.id,
        product_id=product.id,
        unit_cost=Decimal("12.0000"),
        effective_from=BASE_TIME + timedelta(days=5),
        effective_to=None,
        source_type=SourceType.manual,
    )
    db.add(overlap)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_product_cost_open_ended_allows_next_period(db: Session, owner: User) -> None:
    product = make_product(db, owner, sku="SKU-COST2")
    db.add(
        ProductCost(
            owner_id=owner.id,
            product_id=product.id,
            unit_cost=Decimal("10.0000"),
            effective_from=BASE_TIME,
            effective_to=BASE_TIME + timedelta(days=10),
            source_type=SourceType.manual,
        )
    )
    db.commit()
    db.add(
        ProductCost(
            owner_id=owner.id,
            product_id=product.id,
            unit_cost=Decimal("11.0000"),
            effective_from=BASE_TIME + timedelta(days=10),
            effective_to=None,
            source_type=SourceType.manual,
        )
    )
    db.commit()


def test_order_item_quantity_and_refund_bounds(db: Session, owner: User) -> None:
    product = make_product(db, owner, sku="SKU-ITEM")
    order = Order(
        owner_id=owner.id,
        order_no="ORDER-1",
        platform=Platform.taobao,
        status=OrderStatus.paid,
        ordered_at=BASE_TIME,
        total_amount=Decimal("10.00"),
        source_type=SourceType.import_,
    )
    db.add(order)
    db.commit()

    def add_item(**kwargs):
        item = OrderItem(
            owner_id=owner.id,
            order_id=order.id,
            product_id=product.id,
            quantity=kwargs.get("quantity", 1),
            unit_price=Decimal("10.0000"),
            line_amount=Decimal("10.00"),
            refund_quantity=kwargs.get("refund_quantity"),
            source_type=SourceType.import_,
        )
        db.add(item)
        db.commit()

    with pytest.raises(IntegrityError):
        add_item(quantity=0)
    db.rollback()

    with pytest.raises(IntegrityError):
        add_item(quantity=2, refund_quantity=3)
    db.rollback()


def test_order_unique_per_tenant_platform_no(db: Session, owner: User) -> None:
    for _ in range(2):
        db.add(
            Order(
                owner_id=owner.id,
                order_no="ORDER-DUP",
                platform=Platform.jd,
                status=OrderStatus.paid,
                ordered_at=BASE_TIME,
                total_amount=Decimal("1.00"),
                source_type=SourceType.import_,
            )
        )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_inventory_null_vs_zero_distinct(db: Session, owner: User) -> None:
    product = make_product(db, owner, sku="SKU-INV")
    db.add(
        InventorySnapshot(
            owner_id=owner.id,
            product_id=product.id,
            quantity_on_hand=None,
            observed_at=BASE_TIME,
            source_type=SourceType.manual,
        )
    )
    db.add(
        InventorySnapshot(
            owner_id=owner.id,
            product_id=product.id,
            quantity_on_hand=0,
            observed_at=BASE_TIME + timedelta(hours=1),
            source_type=SourceType.manual,
        )
    )
    db.commit()
    rows = db.execute(
        text(
            "SELECT quantity_on_hand FROM inventory_snapshots WHERE product_id = :pid"
        ),
        {"pid": product.id},
    ).all()
    values = {row[0] for row in rows}
    assert values == {None, 0}


def test_competitor_snapshot_idempotency_with_null_source_ref(
    db: Session, owner: User
) -> None:
    competitor = Competitor(
        owner_id=owner.id, name="竞品A", platform=Platform.tmall,
        source_type=SourceType.provider,
    )
    db.add(competitor)
    db.commit()
    product = CompetitorProduct(
        owner_id=owner.id,
        competitor_id=competitor.id,
        external_id="ext-1",
        display_name="竞品商品",
        source_type=SourceType.provider,
    )
    db.add(product)
    db.commit()

    def snap():
        db.add(
            CompetitorSnapshot(
                owner_id=owner.id,
                competitor_product_id=product.id,
                price=Decimal("99.00"),
                status=SnapshotStatus.ok,
                observed_at=BASE_TIME,
                source_type=SourceType.provider,
                source_ref=None,
            )
        )

    snap()
    db.commit()
    snap()
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_collection_run_count_check(db: Session, owner: User) -> None:
    db.add(
        CollectionRun(
            owner_id=owner.id,
            status=CollectionRunStatus.succeeded,
            started_at=BASE_TIME,
            item_total=2,
            item_ok=2,
            item_failed=1,
            source_type=SourceType.provider,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_promotion_product_unique_pair(db: Session, owner: User) -> None:
    product = make_product(db, owner, sku="SKU-PROMO")
    promo = Promotion(
        owner_id=owner.id,
        name="双十一",
        status=PromotionStatus.active,
        discount_type=PromotionDiscountType.percent_off,
        discount_value=Decimal("85.00"),
        starts_at=BASE_TIME,
        source_type=SourceType.manual,
    )
    db.add(promo)
    db.commit()
    for _ in range(2):
        db.add(
            PromotionProduct(
                owner_id=owner.id, promotion_id=promo.id, product_id=product.id
            )
        )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def make_promotion(db: Session, owner: User, *, name: str = "活动") -> Promotion:
    promo = Promotion(
        owner_id=owner.id,
        name=name,
        status=PromotionStatus.active,
        discount_type=PromotionDiscountType.percent_off,
        discount_value=Decimal("85.00"),
        starts_at=BASE_TIME,
        source_type=SourceType.manual,
    )
    db.add(promo)
    db.commit()
    db.refresh(promo)
    return promo


def test_promotion_product_owner_must_match(db: Session, owner: User) -> None:
    """EC-014 补充：复合外键使关联行 owner 必须与促销、商品的 owner 一致。"""
    other = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec014-owner-{datetime.now(UTC).timestamp()}@example.com",
            password="password12345",
        ),
    )
    other_id = other.id
    try:
        product = make_product(db, owner, sku="SKU-OWNER-CHECK")
        own_promo = make_promotion(db, owner, name="自有促销")
        foreign_promo = make_promotion(db, other, name="他人促销")
        product_id, own_promo_id, foreign_promo_id = (
            product.id, own_promo.id, foreign_promo.id
        )
        owner_id = owner.id
        cases = [
            # (关联行 owner, 促销, 商品)：每种组合都应违反某个复合外键
            (owner_id, foreign_promo_id, product_id),
            (other_id, foreign_promo_id, product_id),
            (other_id, own_promo_id, product_id),
        ]
        for link_owner, promo_id, prod_id in cases:
            db.add(
                PromotionProduct(
                    owner_id=link_owner, promotion_id=promo_id, product_id=prod_id
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
        # 三者 owner 一致时可以正常写入
        db.add(
            PromotionProduct(
                owner_id=owner_id, promotion_id=own_promo_id, product_id=product_id
            )
        )
        db.commit()
    finally:
        db.rollback()
        db.execute(text("DELETE FROM \"user\" WHERE id = :uid"), {"uid": other_id})
        db.commit()


def test_promotion_products_product_id_index_exists(db: Session) -> None:
    row = db.execute(
        text(
            "SELECT indexdef FROM pg_indexes"
            " WHERE tablename = 'promotion_products'"
            " AND indexname = 'ix_promotion_products_product_id'"
        )
    ).first()
    assert row is not None
    assert "(product_id)" in row[0]


def test_promotion_product_cascades_on_product_and_promotion_delete(
    db: Session, owner: User
) -> None:
    product_a = make_product(db, owner, sku="SKU-CASCADE-A")
    product_b = make_product(db, owner, sku="SKU-CASCADE-B")
    promo_a = make_promotion(db, owner, name="级联A")
    promo_b = make_promotion(db, owner, name="级联B")
    ids = (product_a.id, product_b.id, promo_a.id, promo_b.id)
    product_a_id, product_b_id, promo_a_id, promo_b_id = ids
    db.add(
        PromotionProduct(
            owner_id=owner.id, promotion_id=promo_a_id, product_id=product_a_id
        )
    )
    db.add(
        PromotionProduct(
            owner_id=owner.id, promotion_id=promo_b_id, product_id=product_b_id
        )
    )
    db.commit()

    def link_count(column: str, value: object) -> int:
        return db.execute(
            text(f"SELECT count(*) FROM promotion_products WHERE {column} = :v"),
            {"v": value},
        ).scalar_one()

    db.execute(text("DELETE FROM products WHERE id = :pid"), {"pid": product_a_id})
    db.commit()
    assert link_count("product_id", product_a_id) == 0
    assert link_count("promotion_id", promo_b_id) == 1
    db.execute(text("DELETE FROM promotions WHERE id = :pid"), {"pid": promo_b_id})
    db.commit()
    assert link_count("promotion_id", promo_b_id) == 0


def test_user_delete_cascades_all_ecommerce_rows(db: Session, owner: User) -> None:
    make_product(db, owner, sku="SKU-CASCADE")
    user_id = owner.id
    db.execute(text("DELETE FROM \"user\" WHERE id = :uid"), {"uid": user_id})
    db.commit()
    remaining = db.execute(
        text("SELECT count(*) FROM products WHERE owner_id = :uid"), {"uid": user_id}
    ).one()
    assert remaining[0] == 0


def test_same_sku_allowed_across_tenants(db: Session, owner: User) -> None:
    other = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec003-other-{datetime.now(UTC).timestamp()}@example.com",
            password="password12345",
        ),
    )
    try:
        make_product(db, owner, sku="SKU-SHARED")
        make_product(db, other, sku="SKU-SHARED")
    finally:
        db.rollback()
        db.execute(text("DELETE FROM \"user\" WHERE id = :uid"), {"uid": owner.id})
        db.execute(text("DELETE FROM \"user\" WHERE id = :uid"), {"uid": other.id})
        db.commit()


def test_enum_members_match_data_dictionary() -> None:
    from app.models_ecommerce import EvidenceType, MetricName

    assert {m.value for m in MetricName} == {
        "revenue", "units_sold", "orders", "visits", "conversion_rate", "refund_amount"
    }
    assert {e.value for e in EvidenceType} == {"fact", "inference", "assumption"}
    assert {p.value for p in Platform} == {
        "taobao", "tmall", "jd", "pdd", "douyin", "xiaohongshu", "shopify", "other"
    }
    assert {s.value for s in SourceType} == {"manual", "import", "provider", "demo"}


# ---------- EC-020 竞品与关联约束 ----------


def _make_competitor(db: Session, owner_id, name: str = "竞品约束") -> Competitor:
    competitor = Competitor(
        owner_id=owner_id, name=name, platform=Platform.tmall, source_type=SourceType.manual
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)
    return competitor


def _make_competitor_product(
    db: Session, owner_id, competitor_id, external_id: str = "EXT-1"
) -> CompetitorProduct:
    item = CompetitorProduct(
        owner_id=owner_id,
        competitor_id=competitor_id,
        external_id=external_id,
        display_name="竞品商品",
        source_type=SourceType.manual,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def test_competitor_name_unique_per_tenant_platform(db: Session, owner: User) -> None:
    owner_id = owner.id
    _make_competitor(db, owner_id, "同名竞品")
    db.add(
        Competitor(
            owner_id=owner_id, name="同名竞品", platform=Platform.tmall,
            source_type=SourceType.manual,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    # 不同平台允许同名
    db.add(
        Competitor(
            owner_id=owner_id, name="同名竞品", platform=Platform.jd,
            source_type=SourceType.manual,
        )
    )
    db.commit()


def test_competitor_status_check_rejects_invalid_value(db: Session, owner: User) -> None:
    competitor = _make_competitor(db, owner.id, "状态检查")
    competitor_id = competitor.id
    item = _make_competitor_product(db, owner.id, competitor_id)
    item_id, owner_id = item.id, owner.id
    for table, row_id in (
        ("competitors", competitor_id),
        ("competitor_products", item_id),
    ):
        with pytest.raises(IntegrityError):
            db.execute(
                text(f"UPDATE {table} SET status = 'bogus' WHERE id = :i"), {"i": row_id}
            )
        db.rollback()
    product = make_product(db, owner, sku="SKU-EC020-STATUS")
    link = CompetitorProductLink(
        owner_id=owner_id, competitor_product_id=item_id, product_id=product.id
    )
    db.add(link)
    db.commit()
    # 关联状态只允许 active / inactive，archived 不合法
    with pytest.raises(IntegrityError):
        db.execute(
            text("UPDATE competitor_product_links SET status = 'archived' WHERE id = :i"),
            {"i": link.id},
        )
    db.rollback()


def test_competitor_owner_must_match_across_tables(db: Session, owner: User) -> None:
    """复合外键：竞品商品、关联行的 owner 必须与父行一致。"""
    other = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec020-owner-{datetime.now(UTC).timestamp()}@example.com",
            password="password12345",
        ),
    )
    other_id = other.id
    try:
        owner_id = owner.id
        own_competitor = _make_competitor(db, owner_id, "自有竞品")
        foreign_competitor = _make_competitor(db, other_id, "他人竞品")
        own_item = _make_competitor_product(db, owner_id, own_competitor.id, "OWN")
        foreign_item = _make_competitor_product(db, other_id, foreign_competitor.id, "FOR")
        own_product = make_product(db, owner, sku="SKU-EC020-OWN")
        foreign_product = make_product(db, other, sku="SKU-EC020-FOR")
        foreign_competitor_id = foreign_competitor.id
        own_item_id, foreign_item_id = own_item.id, foreign_item.id
        own_product_id, foreign_product_id = own_product.id, foreign_product.id

        # 竞品商品：owner 与竞品 owner 不一致
        db.add(
            CompetitorProduct(
                owner_id=owner_id, competitor_id=foreign_competitor_id,
                external_id="BAD", display_name="x", source_type=SourceType.manual,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # 关联行：每种跨 owner 组合都应违反某个复合外键
        cases = [
            (owner_id, foreign_item_id, own_product_id),
            (owner_id, own_item_id, foreign_product_id),
            (other_id, own_item_id, foreign_product_id),
            (other_id, foreign_item_id, own_product_id),
        ]
        for link_owner, item_id, prod_id in cases:
            db.add(
                CompetitorProductLink(
                    owner_id=link_owner, competitor_product_id=item_id, product_id=prod_id
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        # owner 一致时可写入，且同一对不能重复
        db.add(
            CompetitorProductLink(
                owner_id=owner_id, competitor_product_id=own_item_id,
                product_id=own_product_id,
            )
        )
        db.commit()
        db.add(
            CompetitorProductLink(
                owner_id=owner_id, competitor_product_id=own_item_id,
                product_id=own_product_id,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    finally:
        db.rollback()
        db.execute(text("DELETE FROM \"user\" WHERE id = :uid"), {"uid": other_id})
        db.commit()


def test_competitor_links_product_id_index_exists(db: Session) -> None:
    row = db.execute(
        text(
            "SELECT 1 FROM pg_indexes WHERE tablename = 'competitor_product_links'"
            " AND indexname = 'ix_competitor_product_links_product_id'"
        )
    ).first()
    assert row is not None


def test_competitor_links_cascade_on_product_and_competitor_product_delete(
    db: Session, owner: User
) -> None:
    owner_id = owner.id
    competitor = _make_competitor(db, owner_id, "级联竞品")
    competitor_id = competitor.id
    item_a = _make_competitor_product(db, owner_id, competitor_id, "CA")
    item_b = _make_competitor_product(db, owner_id, competitor_id, "CB")
    product_a = make_product(db, owner, sku="SKU-EC020-CA")
    product_b = make_product(db, owner, sku="SKU-EC020-CB")
    item_a_id, item_b_id = item_a.id, item_b.id
    product_a_id, product_b_id = product_a.id, product_b.id
    db.add(
        CompetitorProductLink(
            owner_id=owner_id, competitor_product_id=item_a_id, product_id=product_a_id
        )
    )
    db.add(
        CompetitorProductLink(
            owner_id=owner_id, competitor_product_id=item_b_id, product_id=product_b_id
        )
    )
    db.commit()

    def count(column: str, value) -> int:
        return db.execute(
            text(f"SELECT count(*) FROM competitor_product_links WHERE {column} = :v"),
            {"v": value},
        ).scalar_one()

    db.execute(text("DELETE FROM products WHERE id = :i"), {"i": product_a_id})
    db.commit()
    assert count("product_id", product_a_id) == 0
    db.execute(text("DELETE FROM competitor_products WHERE id = :i"), {"i": item_b_id})
    db.commit()
    assert count("competitor_product_id", item_b_id) == 0
    # 删除竞品级联删除其竞品商品
    db.execute(text("DELETE FROM competitors WHERE id = :i"), {"i": competitor_id})
    db.commit()
    remaining = db.execute(
        text("SELECT count(*) FROM competitor_products WHERE competitor_id = :i"),
        {"i": competitor_id},
    ).scalar_one()
    assert remaining == 0


# ---------- EC-021 竞品价格快照 ----------


def _make_cp_for(db: Session, owner: User, tag: str) -> CompetitorProduct:
    competitor = _make_competitor(db, owner.id, f"快照竞品-{tag}")
    return _make_competitor_product(db, owner.id, competitor.id, f"SNAP-{tag}")


def test_competitor_snapshot_owner_must_match_competitor_product(
    db: Session, owner: User
) -> None:
    other_email = f"ec021-other-{datetime.now(UTC).timestamp()}@example.com"
    other = crud.create_user(
        session=db, user_create=UserCreate(email=other_email, password="password12345")
    )
    other_id = other.id
    try:
        item = _make_cp_for(db, owner, "owner-fk")
        db.add(
            CompetitorSnapshot(
                owner_id=other_id,
                competitor_product_id=item.id,
                price=Decimal("10.00"),
                status=SnapshotStatus.ok,
                observed_at=BASE_TIME,
                source_type=SourceType.provider,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    finally:
        db.rollback()
        db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": other_id})
        db.commit()


def test_competitor_snapshot_source_updated_at_nullable_and_preserved(
    db: Session, owner: User
) -> None:
    item = _make_cp_for(db, owner, "src-upd")
    src_updated = BASE_TIME - timedelta(hours=2)
    db.add(
        CompetitorSnapshot(
            owner_id=owner.id,
            competitor_product_id=item.id,
            price=Decimal("10.00"),
            status=SnapshotStatus.ok,
            observed_at=BASE_TIME,
            source_updated_at=src_updated,
            source_type=SourceType.provider,
            source_ref="with",
        )
    )
    db.add(
        CompetitorSnapshot(
            owner_id=owner.id,
            competitor_product_id=item.id,
            price=Decimal("10.00"),
            status=SnapshotStatus.ok,
            observed_at=BASE_TIME,
            source_type=SourceType.provider,
            source_ref="without",
        )
    )
    db.commit()
    rows = dict(
        db.execute(
            text(
                "SELECT source_ref, source_updated_at FROM competitor_snapshots "
                "WHERE competitor_product_id = :cid"
            ),
            {"cid": item.id},
        ).all()
    )
    assert rows["with"] == src_updated
    assert rows["without"] is None


def test_competitor_snapshot_different_sources_coexist_at_same_time(
    db: Session, owner: User
) -> None:
    item = _make_cp_for(db, owner, "multi-src")
    for ref, price in (("src-a", "10.00"), ("src-b", "12.00")):
        db.add(
            CompetitorSnapshot(
                owner_id=owner.id,
                competitor_product_id=item.id,
                price=Decimal(price),
                status=SnapshotStatus.ok,
                observed_at=BASE_TIME,
                source_type=SourceType.provider,
                source_ref=ref,
            )
        )
    db.commit()
    count = db.execute(
        text("SELECT count(*) FROM competitor_snapshots WHERE competitor_product_id = :cid"),
        {"cid": item.id},
    ).scalar_one()
    assert count == 2


def test_competitor_snapshot_cascades_with_competitor_product(
    db: Session, owner: User
) -> None:
    item = _make_cp_for(db, owner, "cascade")
    item_id = item.id
    db.add(
        CompetitorSnapshot(
            owner_id=owner.id,
            competitor_product_id=item_id,
            price=Decimal("10.00"),
            status=SnapshotStatus.ok,
            observed_at=BASE_TIME,
            source_type=SourceType.provider,
        )
    )
    db.commit()
    db.execute(text("DELETE FROM competitor_products WHERE id = :i"), {"i": item_id})
    db.commit()
    remaining = db.execute(
        text("SELECT count(*) FROM competitor_snapshots WHERE competitor_product_id = :i"),
        {"i": item_id},
    ).scalar_one()
    assert remaining == 0
