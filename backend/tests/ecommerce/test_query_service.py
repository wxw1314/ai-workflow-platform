"""EC-031 只读业务查询 Service 测试。

覆盖统一上下文、分页与时间范围边界、跨租户隔离、空结果显式化、
缺失字段标注、上游异常映射和结果信封稳定性。
"""

import uuid
from collections.abc import Generator
from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app import crud
from app.domains.analysis import query_service
from app.domains.analysis.query_schemas import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    MAX_QUERY_RANGE_DAYS,
    PageParams,
    QueryContext,
    QueryError,
    QueryErrorCode,
)
from app.domains.analysis.query_service import (
    competitor_price_change,
    competitor_price_gap,
    competitor_snapshots,
    competitors,
    daily_metrics,
    daily_traffic,
    get_product_detail,
    inventory_current,
    inventory_history,
    list_products,
    product_rank,
    product_trend,
    promotions,
    sales_aggregate,
    sales_summary,
)
from app.domains.competitors.analysis_service import CompareLimitError
from app.models import User, UserCreate
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorSnapshot,
    CompetitorStatus,
    Platform,
    Product,
    ProductDailyMetric,
    ProductStatus,
    Promotion,
    PromotionDiscountType,
    PromotionStatus,
    SnapshotStatus,
    SourceType,
)

API = None  # 门面直接使用 Session，不走 HTTP
D1 = date(2026, 11, 1)
D2 = date(2026, 11, 2)
D3 = date(2026, 11, 3)
T0 = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
T1 = T0 + timedelta(days=1)


@pytest.fixture()
def two_owners(db: Session) -> Generator[tuple[User, User]]:
    users = [
        crud.create_user(
            session=db,
            user_create=UserCreate(
                email=f"ec031-{i}-{uuid.uuid4().hex[:8]}@example.com",
                password="password12345",
            ),
        )
        for i in range(2)
    ]
    ids = [u.id for u in users]
    yield users[0], users[1]
    db.rollback()
    for uid in ids:
        db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


@pytest.fixture()
def owner(two_owners) -> User:
    return two_owners[0]


def make_product(
    db: Session,
    owner: User,
    sku: str = "SKU-1",
    status: ProductStatus = ProductStatus.active,
    platform: Platform = Platform.taobao,
    category: str | None = None,
    list_price: str | None = None,
) -> Product:
    product = Product(
        owner_id=owner.id,
        sku=sku,
        platform=platform,
        title=f"商品{sku}",
        status=status,
        category=category,
        list_price=Decimal(list_price) if list_price is not None else None,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def make_metric(
    db: Session,
    owner: User,
    product: Product,
    day: date,
    visits: int | None = None,
    revenue: str | None = None,
) -> ProductDailyMetric:
    metric = ProductDailyMetric(
        owner_id=owner.id,
        product_id=product.id,
        metric_date=day,
        visits=visits,
        revenue=Decimal(revenue) if revenue is not None else None,
        currency="CNY",
        source_type=SourceType.manual,
    )
    db.add(metric)
    db.commit()
    db.refresh(metric)
    return metric


def make_promotion(db: Session, owner: User, name: str = "活动") -> Promotion:
    promo = Promotion(
        owner_id=owner.id,
        name=name,
        status=PromotionStatus.active,
        discount_type=PromotionDiscountType.percent_off,
        discount_value=Decimal("85.00"),
        starts_at=T0,
        source_type=SourceType.manual,
    )
    db.add(promo)
    db.commit()
    db.refresh(promo)
    return promo


def make_competitor_product(
    db: Session, owner: User, ext: str = "X1"
) -> CompetitorProduct:
    competitor = Competitor(
        owner_id=owner.id,
        name=f"竞品-{uuid.uuid4().hex[:6]}",
        platform=Platform.tmall,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)
    cp = CompetitorProduct(
        owner_id=owner.id,
        competitor_id=competitor.id,
        external_id=ext,
        display_name="竞品商品",
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(cp)
    db.commit()
    db.refresh(cp)
    return cp


def make_snapshot(
    db: Session,
    owner: User,
    cp: CompetitorProduct,
    observed_at: datetime,
    price: str = "99.00",
) -> CompetitorSnapshot:
    snapshot = CompetitorSnapshot(
        owner_id=owner.id,
        competitor_product_id=cp.id,
        price=Decimal(price),
        currency="CNY",
        status=SnapshotStatus.ok,
        observed_at=observed_at,
        collected_at=observed_at,
        source_type=SourceType.manual,
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)
    return snapshot


def ctx_for(owner: User) -> QueryContext:
    return QueryContext.for_owner(owner.id)


# --- 上下文与参数契约 -------------------------------------------------------


def test_query_context_is_frozen_and_requires_uuid() -> None:
    owner_id = uuid.uuid4()
    context = QueryContext.for_owner(owner_id)
    assert context.owner_id == owner_id
    with pytest.raises(FrozenInstanceError):
        context.owner_id = uuid.uuid4()  # type: ignore[misc]
    with pytest.raises(QueryError) as exc:
        QueryContext(owner_id="not-a-uuid")  # type: ignore[arg-type]
    assert exc.value.code is QueryErrorCode.invalid_argument


def test_page_params_defaults_and_bounds() -> None:
    params = PageParams()
    assert params.skip == 0
    assert params.limit == DEFAULT_PAGE_LIMIT
    assert PageParams(limit=MAX_PAGE_LIMIT).limit == MAX_PAGE_LIMIT
    for bad in ({"limit": 0}, {"limit": MAX_PAGE_LIMIT + 1}, {"skip": -1}):
        with pytest.raises(ValidationError):
            PageParams(**bad)


def test_invalid_page_args_raise_query_error(db: Session, owner: User) -> None:
    with pytest.raises(QueryError) as exc:
        list_products(db, ctx_for(owner), limit=MAX_PAGE_LIMIT + 1)
    assert exc.value.code is QueryErrorCode.invalid_argument
    with pytest.raises(QueryError) as exc:
        list_products(db, ctx_for(owner), skip=-1)
    assert exc.value.code is QueryErrorCode.invalid_argument


# --- 商品查询 ---------------------------------------------------------------


def test_products_envelope_is_stable(db: Session, owner: User) -> None:
    make_product(db, owner, "A")
    make_product(db, owner, "B")
    result = list_products(db, ctx_for(owner))
    assert result.source == "products"
    assert result.total == 2
    assert len(result.items) == 2
    assert result.is_empty is False
    assert result.truncated is False
    assert result.period is None
    dumped = result.model_dump()
    assert set(dumped) >= {
        "source",
        "period",
        "items",
        "total",
        "skip",
        "limit",
        "is_empty",
        "truncated",
        "missing_fields",
        "notes",
    }
    assert dumped["items"][0]["sku"] in {"A", "B"}


def test_products_pagination_and_truncation(db: Session, owner: User) -> None:
    for sku in ("A", "B", "C"):
        make_product(db, owner, sku)
    first = list_products(db, ctx_for(owner), limit=2)
    assert first.total == 3
    assert len(first.items) == 2
    assert first.truncated is True
    second = list_products(db, ctx_for(owner), skip=2, limit=2)
    assert len(second.items) == 1
    assert second.truncated is False


def test_products_isolate_tenants(db: Session, two_owners) -> None:
    user_a, user_b = two_owners
    make_product(db, user_a, "A1")
    make_product(db, user_a, "A2")
    make_product(db, user_b, "B1")
    result = list_products(db, ctx_for(user_b))
    assert result.total == 1
    assert [item.sku for item in result.items] == ["B1"]


def test_products_empty_result_is_explicit(db: Session, owner: User) -> None:
    result = list_products(db, ctx_for(owner))
    assert result.items == []
    assert result.total == 0
    assert result.is_empty is True
    assert result.notes


def test_products_status_filter(db: Session, owner: User) -> None:
    make_product(db, owner, "ACTIVE")
    make_product(db, owner, "ARCHIVED", status=ProductStatus.archived)
    result = list_products(db, ctx_for(owner), status=ProductStatus.archived)
    assert result.total == 1
    assert result.items[0].sku == "ARCHIVED"


def test_products_category_filter(db: Session, owner: User) -> None:
    make_product(db, owner, "CLOTHING-1", category="服装")
    make_product(db, owner, "CLOTHING-2", category="服装")
    make_product(db, owner, "FOOD-1", category="食品")
    result = list_products(db, ctx_for(owner), category="服装")
    assert result.total == 2
    items_categories = {i.category for i in result.items}
    assert items_categories == {"服装"}


def test_products_max_price_filter(db: Session, owner: User) -> None:
    make_product(db, owner, "CHEAP-1", list_price="39.90")
    make_product(db, owner, "CHEAP-2", list_price="49.00")
    make_product(db, owner, "EXPENSIVE-1", list_price="149.00")
    result = list_products(db, ctx_for(owner), max_price=Decimal("50"))
    skus = {i.sku for i in result.items}
    assert skus == {"CHEAP-1", "CHEAP-2"}


def test_products_min_price_filter(db: Session, owner: User) -> None:
    make_product(db, owner, "CHEAP-1", list_price="39.90")
    make_product(db, owner, "EXPENSIVE-1", list_price="149.00")
    make_product(db, owner, "EXPENSIVE-2", list_price="999.00")
    result = list_products(db, ctx_for(owner), min_price=Decimal("100"))
    skus = {i.sku for i in result.items}
    assert skus == {"EXPENSIVE-1", "EXPENSIVE-2"}


def test_products_price_range_filter_combined(db: Session, owner: User) -> None:
    make_product(db, owner, "LOW", list_price="10.00")
    make_product(db, owner, "MID-1", list_price="60.00")
    make_product(db, owner, "MID-2", list_price="89.90")
    make_product(db, owner, "HIGH", list_price="200.00")
    result = list_products(
        db, ctx_for(owner), min_price=Decimal("50"), max_price=Decimal("100")
    )
    skus = {i.sku for i in result.items}
    assert skus == {"MID-1", "MID-2"}


def test_products_price_filter_excludes_null_price(db: Session, owner: User) -> None:
    """list_price 为 null 的商品不参与价格过滤，返回结果不含它们。"""
    make_product(db, owner, "NO-PRICE", list_price=None)
    make_product(db, owner, "CHEAP-1", list_price="30.00")
    result = list_products(db, ctx_for(owner), max_price=Decimal("50"))
    skus = {i.sku for i in result.items}
    assert skus == {"CHEAP-1"}


def test_products_category_filter_no_match_is_explicit(db: Session, owner: User) -> None:
    make_product(db, owner, "FOOD-1", category="食品")
    result = list_products(db, ctx_for(owner), category="电子")
    assert result.total == 0
    assert result.items == []
    assert result.notes, "空品类过滤结果必须带说明"


def test_product_detail_cross_tenant_is_not_found(db: Session, two_owners) -> None:
    user_a, user_b = two_owners
    product = make_product(db, user_a, "A1")
    with pytest.raises(QueryError) as exc:
        get_product_detail(db, ctx_for(user_b), product_id=product.id)
    assert exc.value.code is QueryErrorCode.not_found


# --- 销售查询 ---------------------------------------------------------------


def test_sales_aggregate_matches_own_product(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    result = sales_aggregate(
        db, ctx_for(owner), product_id=product.id, date_from=D1, date_to=D3
    )
    assert result.source == "sales.aggregate"
    assert result.value.product_id == product.id
    assert result.value.total_revenue == Decimal("0")
    assert result.period.granularity == "day"
    assert result.period.start.tzinfo is not None


def test_sales_summary_empty_is_explicit(db: Session, owner: User) -> None:
    result = sales_summary(db, ctx_for(owner), date_from=D1, date_to=D3)
    assert result.source == "sales.summary"
    assert result.value.product_count == 0
    assert result.is_empty is True
    assert result.notes


def test_reversed_date_range_raises_invalid_range(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    with pytest.raises(QueryError) as exc:
        product_trend(
            db, ctx_for(owner), product_id=product.id, date_from=D3, date_to=D1
        )
    assert exc.value.code is QueryErrorCode.invalid_range


def test_date_range_span_limit(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    with pytest.raises(QueryError) as exc:
        product_trend(
            db,
            ctx_for(owner),
            product_id=product.id,
            date_from=D1,
            date_to=D1 + timedelta(days=MAX_QUERY_RANGE_DAYS),
        )
    assert exc.value.code is QueryErrorCode.invalid_range


def test_rank_products_delegates_and_pages(db: Session, owner: User) -> None:
    make_product(db, owner, "A1")
    make_product(db, owner, "A2")
    result = product_rank(db, ctx_for(owner), date_from=D1, date_to=D3, limit=1)
    assert result.source == "sales.rank"
    assert result.limit == 1
    assert len(result.items) <= 1


# --- 日指标与流量 -----------------------------------------------------------


def test_daily_metrics_do_not_fill_missing_days(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    make_metric(db, owner, product, D1, visits=10, revenue="20.00")
    make_metric(db, owner, product, D3, visits=5, revenue="10.00")
    result = daily_metrics(
        db, ctx_for(owner), product_id=product.id, date_from=D1, date_to=D3
    )
    assert result.source == "sales.daily_metrics"
    assert result.total == 2
    assert [item.metric_date for item in result.items] == [D1, D3]
    assert result.is_empty is False


def test_daily_metrics_out_of_range_are_excluded(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    make_metric(db, owner, product, D3, visits=5)
    make_metric(db, owner, product, D1, visits=1)
    make_metric(db, owner, product, date(2026, 12, 1), visits=99)
    result = daily_metrics(
        db, ctx_for(owner), product_id=product.id, date_from=D1, date_to=D3
    )
    assert result.total == 2


def test_daily_traffic_marks_missing_visits(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    make_metric(db, owner, product, D1, visits=None, revenue="20.00")
    result = daily_traffic(
        db, ctx_for(owner), product_id=product.id, date_from=D1, date_to=D3
    )
    assert result.source == "sales.traffic"
    assert "visits" in result.missing_fields
    assert result.notes


def test_daily_traffic_reports_present_visits(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    make_metric(db, owner, product, D1, visits=7)
    result = daily_traffic(
        db, ctx_for(owner), product_id=product.id, date_from=D1, date_to=D3
    )
    assert "visits" not in result.missing_fields
    assert result.items[0].visits == 7


def test_daily_metrics_cross_tenant_is_not_found(db: Session, two_owners) -> None:
    user_a, user_b = two_owners
    product = make_product(db, user_a, "A1")
    with pytest.raises(QueryError) as exc:
        daily_metrics(
            db, ctx_for(user_b), product_id=product.id, date_from=D1, date_to=D3
        )
    assert exc.value.code is QueryErrorCode.not_found


# --- 库存与促销 -------------------------------------------------------------


def test_inventory_current_unknown_is_not_zero(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    result = inventory_current(db, ctx_for(owner), product_id=product.id)
    assert result.source == "inventory.current"
    assert result.value.status == "no_data"
    assert result.value.quantity_on_hand is None
    assert result.is_empty is True


def test_inventory_history_range_is_validated(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    with pytest.raises(QueryError) as exc:
        inventory_history(db, ctx_for(owner), product_id=product.id, start=T1, end=T0)
    assert exc.value.code is QueryErrorCode.invalid_range


def test_inventory_history_window_envelope(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    result = inventory_history(
        db, ctx_for(owner), product_id=product.id, start=T0, end=T1
    )
    assert result.source == "inventory.history"
    assert result.period.granularity == "instant"
    assert result.total == 0
    assert result.is_empty is True


def test_naive_datetime_window_is_rejected(db: Session, owner: User) -> None:
    product = make_product(db, owner, "A1")
    with pytest.raises(QueryError) as exc:
        inventory_history(
            db,
            ctx_for(owner),
            product_id=product.id,
            start=datetime(2026, 11, 1, 8, 0),
            end=datetime(2026, 11, 2, 8, 0),
        )
    assert exc.value.code is QueryErrorCode.invalid_range


def test_skip_beyond_total_returns_empty_page_but_not_empty_data(
    db: Session, owner: User
) -> None:
    make_product(db, owner, "A1")
    result = list_products(db, ctx_for(owner), skip=50, limit=5)
    assert result.items == []
    assert result.total == 1
    assert result.is_empty is False
    assert result.truncated is False


def test_rank_rejects_non_positive_limit(db: Session, owner: User) -> None:
    with pytest.raises(QueryError) as exc:
        product_rank(db, ctx_for(owner), date_from=D1, date_to=D3, limit=0)
    assert exc.value.code is QueryErrorCode.invalid_argument


def test_promotions_require_window_pair(db: Session, owner: User) -> None:
    with pytest.raises(QueryError) as exc:
        promotions(db, ctx_for(owner), start=T0)
    assert exc.value.code is QueryErrorCode.invalid_argument


def test_promotions_are_owner_scoped(db: Session, two_owners) -> None:
    user_a, user_b = two_owners
    make_promotion(db, user_a, "A-活动")
    result = promotions(db, ctx_for(user_b), start=T0, end=T1)
    assert result.source == "promotions"
    assert result.total == 0
    assert result.is_empty is True


# --- 竞品查询 ---------------------------------------------------------------


def test_competitors_unknown_is_empty(db: Session, owner: User) -> None:
    result = competitors(db, ctx_for(owner))
    assert result.source == "competitors"
    assert result.is_empty is True


def test_competitor_snapshots_cross_tenant_is_not_found(
    db: Session, two_owners
) -> None:
    user_a, user_b = two_owners
    cp = make_competitor_product(db, user_a)
    make_snapshot(db, user_a, cp, T0)
    with pytest.raises(QueryError) as exc:
        competitor_snapshots(
            db, ctx_for(user_b), competitor_product_id=cp.id, start=T0, end=T1
        )
    assert exc.value.code is QueryErrorCode.not_found


def test_competitor_snapshots_owner_scoped(db: Session, owner: User) -> None:
    cp = make_competitor_product(db, owner)
    make_snapshot(db, owner, cp, T0)
    result = competitor_snapshots(
        db, ctx_for(owner), competitor_product_id=cp.id, start=T0, end=T1
    )
    assert result.total == 1
    assert result.items[0].price == Decimal("99.00")


def test_price_change_cross_tenant_is_not_found(db: Session, two_owners) -> None:
    user_a, user_b = two_owners
    cp = make_competitor_product(db, user_a)
    with pytest.raises(QueryError) as exc:
        competitor_price_change(db, ctx_for(user_b), competitor_product_id=cp.id)
    assert exc.value.code is QueryErrorCode.not_found


# --- 上游异常映射 -----------------------------------------------------------


def test_compare_limit_maps_to_result_too_large(monkeypatch, owner: User) -> None:
    def boom(**_kwargs):
        raise CompareLimitError("too many")

    monkeypatch.setattr(query_service, "compute_price_gap", boom)
    with pytest.raises(QueryError) as exc:
        competitor_price_gap(None, ctx_for(owner), product_id=uuid.uuid4())
    assert exc.value.code is QueryErrorCode.result_too_large


def test_database_timeout_maps_to_unavailable(monkeypatch, owner: User) -> None:
    def boom(**_kwargs):
        raise OperationalError("SELECT 1", {}, RuntimeError("timeout"))

    monkeypatch.setattr(query_service, "get_products", boom)
    with pytest.raises(QueryError) as exc:
        list_products(None, ctx_for(owner))
    assert exc.value.code is QueryErrorCode.database_unavailable


def test_owner_from_context_is_the_only_identity_source(
    monkeypatch, owner: User
) -> None:
    captured: dict = {}

    def fake(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(query_service, "compute_price_gap", fake)
    competitor_price_gap(None, ctx_for(owner), product_id=uuid.uuid4())
    assert captured["owner_id"] == owner.id


def test_query_service_has_no_raw_sql() -> None:
    source = Path(query_service.__file__).read_text(encoding="utf-8")
    assert "text(" not in source
    assert "execute(" not in source
    assert "import text" not in source
