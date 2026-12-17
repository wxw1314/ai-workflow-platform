"""EC-031 电商只读业务查询 Service。

Agent 与 API 共用的只读门面：统一身份上下文、时间范围、分页和结果结构，
并在此层把上游 Service 的异常映射为 QueryError。门面只委托既有只读能力，
不生成或执行任何 SQL，不承担写操作。
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlmodel import Session

from app.core.config import settings
from app.domains.analysis.query_schemas import (
    DEFAULT_PAGE_LIMIT,
    PageParams,
    QueryContext,
    QueryError,
    QueryErrorCode,
    QueryPage,
    QueryPeriod,
    QueryValue,
    validate_date_range,
    validate_time_window,
)
from app.domains.competitors.analysis_service import (
    CompareLimitError,
    InvalidComparisonError,
    SnapshotNotFoundError,
    compute_price_change,
    compute_price_gap,
)
from app.domains.competitors.schemas import CompetitorProductPublic, CompetitorPublic
from app.domains.competitors.service import (
    CompetitorNotFoundError,
    CompetitorProductNotFoundError,
    get_competitor_products,
    get_competitors,
)
from app.domains.competitors.snapshot_schemas import CompetitorSnapshotPublic
from app.domains.competitors.snapshot_service import (
    SnapshotRangeError,
    list_snapshot_history,
)
from app.domains.products.schemas import ProductPublic
from app.domains.products.service import (
    ProductNotFoundError,
    get_product,
    get_products,
)
from app.domains.sales.inventory_schemas import InventorySnapshotPublic
from app.domains.sales.inventory_service import (
    CurrentInventoryPublic,
    InventoryRangeError,
    get_current_inventory,
    list_inventory_history,
)
from app.domains.sales.inventory_service import to_public as inventory_to_public
from app.domains.sales.metrics_schemas import DailyMetricPublic
from app.domains.sales.metrics_service import DateRangeError, list_daily_metrics
from app.domains.sales.performance_service import (
    ProductRankResult,
    SalesSummary,
    rank_products,
    summarize_sales,
)
from app.domains.sales.performance_service import (
    product_trend as performance_product_trend,
)
from app.domains.sales.promotion_schemas import PromotionPublic
from app.domains.sales.promotion_service import (
    PromotionNotFoundError,
    PromotionRangeError,
    list_product_promotions,
    list_promotions,
)
from app.domains.sales.stats_schemas import AggregateSales, CompareSales
from app.domains.sales.stats_service import aggregate_sales, compare_sales

# 上游异常 → 统一错误码。顺序有意义：_call 按顺序 isinstance 匹配，
# 第一个命中即生效，因此更具体的异常必须排在父类之前
# （各 *RangeError、CompareLimitError、InvalidComparisonError 都是 ValueError 子类）。
_ERROR_MAP: tuple[tuple[type[Exception], QueryErrorCode], ...] = (
    # 不存在与跨租户合并为 not_found（API 映射 404）：跨租户访问对外
    # 一律表现为"不存在"，不泄露对象是否属于其他 owner。
    (ProductNotFoundError, QueryErrorCode.not_found),  # 商品不存在或不属于当前 owner
    (PromotionNotFoundError, QueryErrorCode.not_found),  # 促销不存在或不属于当前 owner
    (SnapshotNotFoundError, QueryErrorCode.not_found),  # 显式指定的竞品快照 ID 不存在
    (CompetitorNotFoundError, QueryErrorCode.not_found),  # 竞品不存在或不属于当前 owner
    (
        CompetitorProductNotFoundError,
        QueryErrorCode.not_found,
    ),  # 竞品商品不存在或不属于当前 owner
    # 时间范围问题统一为 invalid_range（API 映射 422），包括起止颠倒、
    # 跨度超过 MAX_QUERY_RANGE_DAYS、时间戳不带时区。
    (DateRangeError, QueryErrorCode.invalid_range),  # 业务日闭区间非法
    (PromotionRangeError, QueryErrorCode.invalid_range),  # 促销查询窗口非法
    (InventoryRangeError, QueryErrorCode.invalid_range),  # 库存快照窗口非法
    (SnapshotRangeError, QueryErrorCode.invalid_range),  # 竞品快照窗口非法
    # 结果规模超限单独成码：调用方应缩小范围或分批，而不是当作参数写错。
    (
        CompareLimitError,
        QueryErrorCode.result_too_large,
    ),  # 关联竞品数超过 MAX_COMPARE_ITEMS
    # 参数本身合法但无法比较（如币种不同、同一时刻多来源冲突），归为参数错误。
    (InvalidComparisonError, QueryErrorCode.invalid_argument),
    # 数据库超时或连接失败：不是 4xx 语义，调用方/Agent 可按错误类型有限重试。
    (
        OperationalError,
        QueryErrorCode.database_unavailable,
    ),  # DBAPI 操作错误，含语句超时
    (InterfaceError, QueryErrorCode.database_unavailable),  # 连接层错误
    (SQLAlchemyTimeoutError, QueryErrorCode.database_unavailable),  # 连接池等待超时
    (TimeoutError, QueryErrorCode.database_unavailable),  # 上游显式抛出的超时
    (ConnectionError, QueryErrorCode.database_unavailable),  # 网络或连接中断
    # 上游 Pydantic 校验失败：输入不符合既有口径，按参数错误处理。
    (ValidationError, QueryErrorCode.invalid_argument),
)


def _call(fn, /, **kwargs):
    """执行上游只读调用，并把异常映射为 QueryError。"""
    try:
        return fn(**kwargs)
    except QueryError:
        raise
    except Exception as exc:
        for kind, code in _ERROR_MAP:
            if isinstance(exc, kind):
                raise QueryError(code, str(exc) or kind.__name__) from exc
        raise


def _page_params(skip: int, limit: int) -> PageParams:
    try:
        return PageParams(skip=skip, limit=limit)
    except ValidationError as exc:
        raise QueryError(QueryErrorCode.invalid_argument, str(exc)) from exc


def _day_period(
    date_from: date, date_to: date, tz_name: str | None = None
) -> QueryPeriod:
    """业务日闭区间 → UTC 半开区间 [from_start, to_next_start)。"""
    tz = ZoneInfo(tz_name or settings.SHOP_TIMEZONE)
    start = datetime(date_from.year, date_from.month, date_from.day, tzinfo=tz)
    next_day = date_to + timedelta(days=1)
    end = datetime(next_day.year, next_day.month, next_day.day, tzinfo=tz)
    return QueryPeriod(
        start=start.astimezone(UTC),
        end=end.astimezone(UTC),
        granularity="day",
    )


def _instant_period(start: datetime, end: datetime) -> QueryPeriod:
    return QueryPeriod(
        start=start.astimezone(UTC) if start.tzinfo else start,
        end=end.astimezone(UTC) if end.tzinfo else end,
        granularity="instant",
    )


def _page(
    *,
    source: str,
    items: list,
    total: int,
    page: PageParams,
    period: QueryPeriod | None = None,
    missing_fields: tuple[str, ...] = (),
    notes: tuple[str, ...] = (),
    is_empty: bool | None = None,
) -> QueryPage:
    return QueryPage(
        source=source,
        items=items,
        total=total,
        skip=page.skip,
        limit=page.limit,
        period=period,
        missing_fields=missing_fields,
        notes=notes,
        is_empty=total == 0 if is_empty is None else is_empty,
    )


def _value(
    *,
    source: str,
    value,
    period: QueryPeriod | None = None,
    is_empty: bool = False,
    missing_fields: tuple[str, ...] = (),
    notes: tuple[str, ...] = (),
) -> QueryValue:
    return QueryValue(
        source=source,
        value=value,
        period=period,
        is_empty=is_empty,
        missing_fields=missing_fields,
        notes=notes,
    )


# --- 商品 -------------------------------------------------------------------


def list_products(
    session: Session,
    context: QueryContext,
    *,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
    status=None,
    platform: str | None = None,
    category: str | None = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    product_id: uuid.UUID | None = None,
    sku: str | None = None,
) -> QueryPage:
    """当前租户的商品列表；无匹配时返回空结果和说明。"""
    page = _page_params(skip, limit)
    if sku is not None and (not sku.strip() or len(sku) > 128):
        raise QueryError(QueryErrorCode.invalid_argument, "sku must contain 1 to 128 characters")
    products, total = _call(
        get_products,
        session=session,
        owner_id=context.owner_id,
        skip=page.skip,
        limit=page.limit,
        status=status,
        platform=platform,
        category=category,
        min_price=min_price,
        max_price=max_price,
        product_id=product_id,
        sku=sku,
    )
    notes = () if total else ("no products matched the given filters",)
    if sku is not None and total > 1:
        # SKU 仅在同账号同平台内唯一，跨平台候选不能由模型任意选一个。
        notes = ("该 SKU 匹配多个平台的商品，请用户确认平台或商品 ID 后再查询销量等数据；不得任意选择候选。",)
    return _page(
        source="products",
        items=[ProductPublic.model_validate(p) for p in products],
        total=total,
        page=page,
        notes=notes,
    )


def get_product_detail(
    session: Session, context: QueryContext, *, product_id: uuid.UUID
) -> QueryValue:
    """单个商品；跨租户或不存在时抛 not_found。"""
    product = _call(
        get_product,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
    )
    return _value(source="products.detail", value=ProductPublic.model_validate(product))


# --- 销售 -------------------------------------------------------------------


def sales_aggregate(
    session: Session,
    context: QueryContext,
    *,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
) -> QueryValue:
    """单商品按业务日区间的销售聚合。"""
    validate_date_range(date_from, date_to)
    result: AggregateSales = _call(
        aggregate_sales,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
        date_from=date_from,
        date_to=date_to,
    )
    return _value(
        source="sales.aggregate",
        value=result,
        period=_day_period(date_from, date_to),
    )


def sales_summary(
    session: Session,
    context: QueryContext,
    *,
    date_from: date,
    date_to: date,
) -> QueryValue:
    """全部商品销售汇总；无计入销售的订单时标记空结果。"""
    validate_date_range(date_from, date_to)
    summary: SalesSummary = _call(
        summarize_sales,
        session=session,
        owner_id=context.owner_id,
        date_from=date_from,
        date_to=date_to,
    )
    empty = summary.product_count == 0
    return _value(
        source="sales.summary",
        value=summary,
        period=_day_period(date_from, date_to),
        is_empty=empty,
        notes=("no counted orders in the given period",) if empty else (),
    )


def sales_compare(
    session: Session,
    context: QueryContext,
    *,
    product_id: uuid.UUID,
    base_from: date,
    base_to: date,
    current_from: date,
    current_to: date,
    allow_overlap: bool = False,
) -> QueryValue:
    """单商品双期销售对比。

    两个区间分别校验范围；默认拒绝区间重叠（allow_overlap=True 时附警告继续）。
    变化率由上游计算：基期为 0 时返回 not_computable，不输出无穷大。
    """
    validate_date_range(base_from, base_to)
    validate_date_range(current_from, current_to)
    comparison: CompareSales = _call(
        compare_sales,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
        base_from=base_from,
        base_to=base_to,
        current_from=current_from,
        current_to=current_to,
        allow_overlap=allow_overlap,
    )
    # 对比覆盖两个不连续区间，单个 QueryPeriod 无法表达，具体窗口见 data 中的日期字段。
    return _value(
        source="sales.compare",
        value=comparison,
        notes=(
            "comparison covers two periods; see base_period and current_period for exact windows",
        ),
    )


def product_trend(
    session: Session,
    context: QueryContext,
    *,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
) -> QueryValue:
    """单商品按业务日展开的趋势。"""
    validate_date_range(date_from, date_to)
    trend = _call(
        performance_product_trend,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
        date_from=date_from,
        date_to=date_to,
    )
    return _value(
        source="sales.trend",
        value=trend,
        period=_day_period(date_from, date_to),
        is_empty=trend.days_with_orders == 0,
    )


def product_rank(
    session: Session,
    context: QueryContext,
    *,
    date_from: date,
    date_to: date,
    sort_by: str = "revenue",
    sort_order: str = "desc",
    limit: int = 10,
) -> QueryPage:
    """按销售额/销量排名商品；limit 受统一分页上限约束。"""
    validate_date_range(date_from, date_to)
    if limit < 1:
        raise QueryError(QueryErrorCode.invalid_argument, "limit must be at least 1")
    page = _page_params(0, limit)
    rank: ProductRankResult = _call(
        rank_products,
        session=session,
        owner_id=context.owner_id,
        date_from=date_from,
        date_to=date_to,
        sort_by=sort_by,
        sort_order=sort_order,
        limit=page.limit,
        offset=0,
    )
    return _page(
        source="sales.rank",
        items=list(rank.items),
        total=len(rank.items),
        page=page,
        period=_day_period(date_from, date_to),
        notes=() if rank.items else ("no sales in the given period",),
    )


def daily_metrics(
    session: Session,
    context: QueryContext,
    *,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> QueryPage:
    """商品日指标；缺失的日期不补行。"""
    validate_date_range(date_from, date_to)
    page = _page_params(skip, limit)
    rows, total = _call(
        list_daily_metrics,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
        date_from=date_from,
        date_to=date_to,
        skip=page.skip,
        limit=page.limit,
    )
    return _page(
        source="sales.daily_metrics",
        items=[DailyMetricPublic.model_validate(r) for r in rows],
        total=total,
        page=page,
        period=_day_period(date_from, date_to),
        notes=() if total else ("no daily metrics in the given period",),
    )


def daily_traffic(
    session: Session,
    context: QueryContext,
    *,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> QueryPage:
    """流量（访客数）查询，数据来源与日指标相同。

    数据集不含访客数时显式标注 visits 缺失，不补 0。
    """
    validate_date_range(date_from, date_to)
    page = _page_params(skip, limit)
    rows, total = _call(
        list_daily_metrics,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
        date_from=date_from,
        date_to=date_to,
        skip=page.skip,
        limit=page.limit,
    )
    items = [DailyMetricPublic.model_validate(r) for r in rows]
    missing: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    if not items:
        notes = ("no daily metrics in the given period",)
    elif all(item.visits is None for item in items):
        missing = ("visits",)
        notes = ("visits not provided by the current dataset",)
    return _page(
        source="sales.traffic",
        items=items,
        total=total,
        page=page,
        period=_day_period(date_from, date_to),
        missing_fields=missing,
        notes=notes,
    )


# --- 库存与促销 -------------------------------------------------------------


def inventory_current(
    session: Session,
    context: QueryContext,
    *,
    product_id: uuid.UUID,
    as_of: datetime | None = None,
) -> QueryValue:
    """当前库存；无已知快照时 status=unknown 且数量为空。"""
    current: CurrentInventoryPublic = _call(
        get_current_inventory,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
        as_of=as_of,
    )
    return _value(
        source="inventory.current",
        value=current,
        is_empty=current.observed_at is None,
        notes=() if current.observed_at else ("no inventory snapshot observed yet",),
    )


def inventory_history(
    session: Session,
    context: QueryContext,
    *,
    product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> QueryPage:
    """库存快照历史，按 observed_at 升序。"""
    validate_time_window(start, end)
    page = _page_params(skip, limit)
    rows, total = _call(
        list_inventory_history,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
        start=start,
        end=end,
        skip=page.skip,
        limit=page.limit,
    )
    items: list[InventorySnapshotPublic] = [inventory_to_public(r) for r in rows]
    return _page(
        source="inventory.history",
        items=items,
        total=total,
        page=page,
        period=_instant_period(start, end),
        notes=() if total else ("no inventory snapshots in the given window",),
    )


def promotions(
    session: Session,
    context: QueryContext,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    status=None,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
    product_id: uuid.UUID | None = None,
) -> QueryPage:
    """促销列表；时间窗口必须同时给出或同时缺省。"""
    if (start is None) != (end is None):
        raise QueryError(
            QueryErrorCode.invalid_argument, "start and end must be provided together"
        )
    if start is not None and end is not None:
        validate_time_window(start, end)
    page = _page_params(skip, limit)
    if product_id is not None:
        if start is None or end is None:
            raise QueryError(QueryErrorCode.invalid_argument, "product promotions require start and end")
        # 复用商品归属校验和 promotion_products 双重 owner 过滤，不查询其他商品活动。
        result = _call(
            list_product_promotions, session=session, owner_id=context.owner_id,
            product_id=product_id, start=start, end=end,
            statuses=[status] if status is not None else None,
        )
        if result.truncated:
            # 上游结果超过100条时总数未知，不能把已截断的列表当成完整活动背景。
            raise QueryError(QueryErrorCode.result_too_large, "too many product promotions; narrow the time range")
        notes = [result.note, "同期促销仅是分析背景，不能据此证明销量变化的原因。"]
        if result.has_overlap:
            notes.append("商品存在时间重叠的促销，未计算折扣叠加后的实际成交价。")
        return _page(
            source="promotions.product", items=result.data[page.skip:page.skip + page.limit],
            total=len(result.data), page=page, period=_instant_period(start, end),
            notes=tuple(notes),
        )
    records, total = _call(
        list_promotions,
        session=session,
        owner_id=context.owner_id,
        start=start,
        end=end,
        status=status,
        skip=page.skip,
        limit=page.limit,
    )
    items: list[PromotionPublic] = list(records)
    return _page(
        source="promotions",
        items=items,
        total=total,
        page=page,
        period=_instant_period(start, end) if start and end else None,
        notes=() if total else ("no promotions matched the given filters",),
    )


# --- 竞品与快照 -------------------------------------------------------------


def competitors(
    session: Session,
    context: QueryContext,
    *,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> QueryPage:
    """竞品列表；只看当前租户。"""
    page = _page_params(skip, limit)
    records, total = _call(
        get_competitors,
        session=session,
        owner_id=context.owner_id,
        skip=page.skip,
        limit=page.limit,
    )
    return _page(
        source="competitors",
        items=[CompetitorPublic.model_validate(r) for r in records],
        total=total,
        page=page,
        notes=() if total else ("no competitors recorded",),
    )


def competitor_products(
    session: Session,
    context: QueryContext,
    *,
    competitor_id: uuid.UUID | None = None,
    status=None,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> QueryPage:
    """竞品商品列表；可按竞品过滤。

    只按 owner 过滤：传入其他租户的 competitor_id 时返回空列表，
    不暴露该竞品是否存在。
    """
    page = _page_params(skip, limit)
    records, total = _call(
        get_competitor_products,
        session=session,
        owner_id=context.owner_id,
        skip=page.skip,
        limit=page.limit,
        competitor_id=competitor_id,
        status=status,
    )
    return _page(
        source="competitors.products",
        items=[CompetitorProductPublic.model_validate(r) for r in records],
        total=total,
        page=page,
        notes=() if total else ("no competitor products matched the given filters",),
    )


def competitor_snapshots(
    session: Session,
    context: QueryContext,
    *,
    competitor_product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    skip: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
    status=None,
) -> QueryPage:
    """竞品价格快照历史；跨租户抛 not_found。"""
    validate_time_window(start, end)
    page = _page_params(skip, limit)
    snapshots, total = _call(
        list_snapshot_history,
        session=session,
        owner_id=context.owner_id,
        competitor_product_id=competitor_product_id,
        start=start,
        end=end,
        skip=page.skip,
        limit=page.limit,
        status=status,
    )
    items: list[CompetitorSnapshotPublic] = list(snapshots)
    return _page(
        source="competitors.snapshots",
        items=items,
        total=total,
        page=page,
        period=_instant_period(start, end),
        notes=() if total else ("no snapshots observed in the given window",),
    )


def competitor_price_change(
    session: Session,
    context: QueryContext,
    *,
    competitor_product_id: uuid.UUID,
    base_snapshot_id: uuid.UUID | None = None,
    current_snapshot_id: uuid.UUID | None = None,
) -> QueryValue:
    """竞品价格变化；证据不足时由上游返回 not_computable。"""
    change = _call(
        compute_price_change,
        session=session,
        owner_id=context.owner_id,
        competitor_product_id=competitor_product_id,
        base_snapshot_id=base_snapshot_id,
        current_snapshot_id=current_snapshot_id,
    )
    return _value(source="competitors.price_change", value=change)


def competitor_price_gap(
    session: Session, context: QueryContext, *, product_id: uuid.UUID
) -> QueryValue:
    """自有商品与关联竞品的价差；对比数量超限抛 result_too_large。"""
    gap = _call(
        compute_price_gap,
        session=session,
        owner_id=context.owner_id,
        product_id=product_id,
    )
    return _value(source="competitors.price_gap", value=gap)
