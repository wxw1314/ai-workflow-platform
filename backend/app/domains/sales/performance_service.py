"""销售商品表现 Service（EC-017）：趋势、Top/Bottom 排名、汇总摘要。

复用 EC-015 聚合口径（SALES_COUNTED_STATUSES、net_line_amount、业务日换算），
不重复实现订单统计 SQL 中的口径规则，只做维度扩展：按天、跨商品、全量。
Service 不依赖 FastAPI；所有查询强制带 owner_id。
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.core.config import settings
from app.domains.products.service import get_product
from app.domains.sales.metrics_service import validate_range
from app.domains.sales.performance_schemas import (
    ProductRankItem,
    ProductRankResult,
    ProductTrend,
    SalesSummary,
    TrendPoint,
)
from app.domains.sales.service import SALES_COUNTED_STATUSES, net_line_amount
from app.domains.sales.stats_service import _range_to_utc
from app.models_ecommerce import Order, OrderItem, Product, ProductStatus

MAX_RANK_LIMIT = 100
MAX_DATE_RANGE_DAYS = 366


def _biz_day(ts: datetime, tz: str) -> date:
    return ts.astimezone(ZoneInfo(tz)).date()


def _fetch_rows(
    *,
    session: Session,
    owner_id: uuid.UUID,
    utc_from: datetime,
    utc_to: datetime,
    product_id: uuid.UUID | None = None,
    view_all: bool = False,
) -> list[tuple[OrderItem, Order]]:
    """拉取区间内计入销售的全部明细（可选限定商品）。"""
    conditions = [
        Order.status.in_(list(SALES_COUNTED_STATUSES)),  # type: ignore[attr-defined]
        Order.ordered_at >= utc_from,
        Order.ordered_at < utc_to,
    ]
    if not view_all:
        conditions = [OrderItem.owner_id == owner_id, Order.owner_id == owner_id, *conditions]
    if product_id is not None:
        conditions.append(OrderItem.product_id == product_id)
    stmt = (
        select(OrderItem, Order)
        .join(Order, OrderItem.order_id == Order.id)  # type: ignore[arg-type]
        .where(*conditions)
    )
    return list(session.exec(stmt).all())


def _validate_rank_params(sort_by: str, sort_order: str) -> None:
    if sort_by not in ("revenue", "units", "orders"):
        raise ValueError("sort_by must be one of revenue, units, orders")
    if sort_order not in ("desc", "asc"):
        raise ValueError("sort_order must be desc or asc")


def product_trend(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
    tz_name: str | None = None,
    view_all: bool = False,
) -> ProductTrend:
    """单商品按业务日展开趋势。

    - 跨租户商品抛 ProductNotFoundError（404）。
    - 日期非法抛 DateRangeError（422）。
    - 无销售的业务日不产生数据点（不补 0）。
    """
    tz = tz_name or settings.SHOP_TIMEZONE
    days_in_range = validate_range(date_from, date_to)
    get_product(session=session, owner_id=owner_id, product_id=product_id, view_all=view_all)

    utc_from, utc_to = _range_to_utc(date_from, date_to, tz)
    rows = _fetch_rows(
        session=session,
        owner_id=owner_id,
        utc_from=utc_from,
        utc_to=utc_to,
        product_id=product_id,
        view_all=view_all,
    )

    by_day: dict[date, dict[str, object]] = {}
    currency = "CNY"
    for item, order in rows:
        biz_day = _biz_day(order.ordered_at, tz)
        bucket = by_day.setdefault(
            biz_day, {"revenue": Decimal("0.00"), "units": 0, "order_ids": set(), "currency": None}
        )
        net_amount = net_line_amount(item.line_amount, item.quantity, item.refund_quantity)
        bucket["revenue"] = bucket["revenue"] + net_amount  # type: ignore[operator]
        bucket["units"] = bucket["units"] + (item.quantity - (item.refund_quantity or 0))  # type: ignore[operator]
        bucket["order_ids"].add(order.id)  # type: ignore[union-attr]
        bucket["currency"] = order.currency  # type: ignore[assignment]

    points: list[TrendPoint] = []
    for biz_day in sorted(by_day):
        bucket = by_day[biz_day]
        points.append(
            TrendPoint(
                business_date=biz_day,
                revenue=bucket["revenue"],  # type: ignore[arg-type]
                units_sold=bucket["units"],  # type: ignore[arg-type]
                order_count=len(bucket["order_ids"]),  # type: ignore[arg-type]
            )
        )
        currency = bucket["currency"] or currency  # type: ignore[operator]

    return ProductTrend(
        product_id=product_id,
        date_from=date_from,
        date_to=date_to,
        days_in_range=days_in_range,
        days_with_orders=len(by_day),
        currency=currency,
        points=points,
    )


def rank_products(
    *,
    session: Session,
    owner_id: uuid.UUID,
    date_from: date,
    date_to: date,
    sort_by: str = "revenue",
    sort_order: str = "desc",
    limit: int = 10,
    offset: int = 0,
    tz_name: str | None = None,
    view_all: bool = False,
) -> ProductRankResult:
    """多商品 Top/Bottom 排名。

    - sort_by: revenue / units / orders；sort_order: desc（Top）/ asc（Bottom）。
    - 数据不足时返回空列表，不编造排名。
    - 同值时按 product_id 升序作第二排序键，保证稳定。
    - 排除 archived 商品。
    """
    _validate_rank_params(sort_by, sort_order)
    if limit < 1 or limit > MAX_RANK_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_RANK_LIMIT}")
    if offset < 0:
        raise ValueError("offset must be >= 0")
    tz = tz_name or settings.SHOP_TIMEZONE
    validate_range(date_from, date_to)

    utc_from, utc_to = _range_to_utc(date_from, date_to, tz)
    rows = _fetch_rows(
        session=session,
        owner_id=owner_id,
        utc_from=utc_from,
        utc_to=utc_to,
        view_all=view_all,
    )

    # 商品元数据（title/sku/platform），排除 archived
    product_stmt = select(Product)
    if not view_all:
        product_stmt = product_stmt.where(Product.owner_id == owner_id)
    products = {
        p.id: p
        for p in session.exec(product_stmt).all()
        if p.status != ProductStatus.archived
    }

    # 按商品聚合
    by_product: dict[uuid.UUID, dict[str, object]] = {}
    for item, order in rows:
        pid = item.product_id
        if pid not in products:
            continue
        bucket = by_product.setdefault(
            pid, {"revenue": Decimal("0.00"), "units": 0, "order_ids": set(), "currency": None}
        )
        net_amount = net_line_amount(item.line_amount, item.quantity, item.refund_quantity)
        bucket["revenue"] = bucket["revenue"] + net_amount  # type: ignore[operator]
        bucket["units"] = bucket["units"] + (item.quantity - (item.refund_quantity or 0))  # type: ignore[operator]
        bucket["order_ids"].add(order.id)  # type: ignore[union-attr]
        bucket["currency"] = order.currency  # type: ignore[assignment]

    # 排序：主键 sort_by，同值按 product_id 稳定
    metric_key = {"revenue": "revenue", "units": "units", "orders": "order_count"}[sort_by]

    def _metric(bucket: dict[str, object]) -> Decimal | int:
        if metric_key == "order_count":
            return len(bucket["order_ids"])  # type: ignore[arg-type]
        return bucket[metric_key]  # type: ignore[index]

    ordered = sorted(
        by_product.keys(),
        key=lambda pid: (
            -_metric(by_product[pid]) if sort_order == "desc" else _metric(by_product[pid]),
            pid,
        ),
    )

    page = ordered[offset : offset + limit]

    items = [
        ProductRankItem(
            product_id=pid,
            sku=products[pid].sku,
            title=products[pid].title,
            platform=str(products[pid].platform.value if hasattr(products[pid].platform, "value") else products[pid].platform),
            currency=by_product[pid]["currency"] or "CNY",  # type: ignore[operator]
            total_revenue=by_product[pid]["revenue"],  # type: ignore[arg-type]
            total_units_sold=by_product[pid]["units"],  # type: ignore[arg-type]
            order_count=len(by_product[pid]["order_ids"]),  # type: ignore[arg-type]
        )
        for pid in page
    ]

    return ProductRankResult(
        date_from=date_from,
        date_to=date_to,
        sort_by=sort_by,  # type: ignore[arg-type]
        sort_order=sort_order,  # type: ignore[arg-type]
        items=items,
    )


def summarize_sales(
    *,
    session: Session,
    owner_id: uuid.UUID,
    date_from: date,
    date_to: date,
    tz_name: str | None = None,
    view_all: bool = False,
) -> SalesSummary:
    """全部商品销售汇总：总销售额、总销量、总订单数、商品数、覆盖天数。

    只汇总该 owner 的有效（计入销售）订单；无数据时指标为 0，不编造。
    """
    tz = tz_name or settings.SHOP_TIMEZONE
    days_in_range = validate_range(date_from, date_to)

    utc_from, utc_to = _range_to_utc(date_from, date_to, tz)
    rows = _fetch_rows(
        session=session,
        owner_id=owner_id,
        utc_from=utc_from,
        utc_to=utc_to,
        view_all=view_all,
    )

    total_revenue = Decimal("0.00")
    total_units = 0
    order_ids: set[uuid.UUID] = set()
    product_ids: set[uuid.UUID] = set()
    days_with_orders_set: set[date] = set()
    currency = "CNY"

    for item, order in rows:
        net_amount = net_line_amount(item.line_amount, item.quantity, item.refund_quantity)
        total_revenue += net_amount
        total_units += item.quantity - (item.refund_quantity or 0)
        order_ids.add(order.id)
        product_ids.add(item.product_id)
        days_with_orders_set.add(_biz_day(order.ordered_at, tz))
        currency = order.currency

    return SalesSummary(
        date_from=date_from,
        date_to=date_to,
        currency=currency,
        total_revenue=total_revenue,
        total_units_sold=total_units,
        order_count=len(order_ids),
        product_count=len(product_ids),
        days_in_range=days_in_range,
        days_with_orders=len(days_with_orders_set),
    )
