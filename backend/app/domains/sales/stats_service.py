"""销售统计 Service（EC-015）：按商品+日期区间聚合，支持双期对比。

口径：
- 聚合源：orders + order_items，仅计入 SALES_COUNTED_STATUSES（paid/shipped/completed）。
- 销售额 = 各明细 net_line_amount 之和（EC-011 口径，ROUND_HALF_UP 到分）。
- 销量 = 各明细净数量 (quantity - refund_quantity) 之和。
- 订单数 = 计入口径的不重复订单数。
- 日期区间为业务日闭区间，按 SHOP_TIMEZONE 转为 UTC 半开区间匹配 ordered_at。
- 除数为 0 或无数据时变化率返回 not_computable，不填 0。
- 区间重叠默认拒绝（DateRangeError），除非 allow_overlap=True。

Service 不依赖 FastAPI；所有查询强制带 owner_id。
"""

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.core.config import settings
from app.domains.products.service import get_product
from app.domains.sales.metrics_service import DateRangeError, validate_range
from app.domains.sales.service import SALES_COUNTED_STATUSES, net_line_amount
from app.domains.sales.stats_schemas import AggregateSales, ChangeRate, CompareSales
from app.models_ecommerce import Order, OrderItem

MAX_DATE_RANGE_DAYS = 366


def _date_to_utc_range(d: date, tz_name: str) -> tuple[datetime, datetime]:
    """把业务日转换为 UTC 半开区间 [day_start, next_day_start)。"""
    tz = ZoneInfo(tz_name)
    day_start = datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(ZoneInfo("UTC"))
    next_start = datetime(
        (d + timedelta(days=1)).year,
        (d + timedelta(days=1)).month,
        (d + timedelta(days=1)).day,
        tzinfo=tz,
    ).astimezone(ZoneInfo("UTC"))
    return day_start, next_start


def _range_to_utc(date_from: date, date_to: date, tz_name: str) -> tuple[datetime, datetime]:
    """把业务日闭区间转换为 UTC 半开区间 [from_start, to_next_start)。"""
    start, _ = _date_to_utc_range(date_from, tz_name)
    _, end = _date_to_utc_range(date_to, tz_name)
    return start, end


def _compute_change(base: Decimal | int, current: Decimal | int) -> ChangeRate:
    """变化率 = (current - base) / base；base 为 0 时返回 not_computable。"""
    if base == 0:
        return ChangeRate(status="not_computable", value=None)
    rate = Decimal(str(current - base)) / Decimal(str(base))
    return ChangeRate(status="computed", value=rate.quantize(Decimal("0.0001")))


def aggregate_sales(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
    tz_name: str | None = None,
    view_all: bool = False,
) -> AggregateSales:
    """按商品 + 业务日区间聚合销售额、销量、订单数。

    - 跨租户商品抛 ProductNotFoundError（返回 404）。
    - 日期颠倒或超过 MAX_DATE_RANGE_DAYS 抛 DateRangeError（返回 422）。
    - 区间内无订单时三项指标均为 0，days_with_orders 为 0。
    """
    tz = tz_name or settings.SHOP_TIMEZONE
    days_in_range = validate_range(date_from, date_to)
    product = get_product(
        session=session, owner_id=owner_id, product_id=product_id, view_all=view_all
    )

    utc_from, utc_to = _range_to_utc(date_from, date_to, tz)

    counted_statuses = list(SALES_COUNTED_STATUSES)
    conditions = [
        OrderItem.product_id == product_id,
        Order.status.in_(counted_statuses),  # type: ignore[attr-defined]
        Order.ordered_at >= utc_from,
        Order.ordered_at < utc_to,
    ]
    if not view_all:
        conditions = [
            OrderItem.owner_id == owner_id,
            Order.owner_id == owner_id,
            *conditions,
        ]

    # 拉取区间内所有计入销售的订单明细（需 JOIN orders 过滤状态和日期）
    stmt = (
        select(OrderItem, Order)
        .join(Order, OrderItem.order_id == Order.id)  # type: ignore[arg-type]
        .where(*conditions)
    )
    rows = session.exec(stmt).all()

    total_revenue = Decimal("0.00")
    total_units = 0
    order_ids: set[uuid.UUID] = set()
    # 记录每天是否有订单（按业务日切分）
    days_with_orders_set: set[date] = set()

    # 获取所有订单的 currency，取第一个明细的货币（已由 EC-011 保证一致）
    # 如无数据则默认 CNY
    currency = "CNY"
    for item, order in rows:
        net_amount = net_line_amount(item.line_amount, item.quantity, item.refund_quantity)
        net_qty = item.quantity - (item.refund_quantity or 0)
        total_revenue += net_amount
        total_units += net_qty
        order_ids.add(order.id)
        currency = order.currency
        # 业务日归属
        biz_day = order.ordered_at.astimezone(ZoneInfo(tz)).date()
        days_with_orders_set.add(biz_day)

    order_count = len(order_ids)
    days_with_orders = len(days_with_orders_set)
    missing_note: str | None = None
    if days_with_orders < days_in_range:
        missing_days = days_in_range - days_with_orders
        missing_note = f"{missing_days} day(s) in range have no sales orders for this product."

    return AggregateSales(
        product_id=product_id,
        date_from=date_from,
        date_to=date_to,
        days_in_range=days_in_range,
        days_with_orders=days_with_orders,
        currency=currency,
        total_revenue=total_revenue,
        total_units_sold=total_units,
        order_count=order_count,
        is_demo=product.is_demo,
        missing_note=missing_note,
    )


def _periods_overlap(
    base_from: date,
    base_to: date,
    current_from: date,
    current_to: date,
) -> bool:
    """判断两个闭区间日期是否重叠。"""
    return base_from <= current_to and current_from <= base_to


def compare_sales(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    base_from: date,
    base_to: date,
    current_from: date,
    current_to: date,
    allow_overlap: bool = False,
    tz_name: str | None = None,
    view_all: bool = False,
) -> CompareSales:
    """双期销售对比；默认拒绝区间重叠，allow_overlap=True 则附说明继续计算。

    变化率 base 为 0 时返回 not_computable。
    """
    # 两个区间分别做范围校验（颠倒或超限抛 DateRangeError）
    validate_range(base_from, base_to)
    validate_range(current_from, current_to)

    if _periods_overlap(base_from, base_to, current_from, current_to) and not allow_overlap:
        raise DateRangeError(
            "base and current periods overlap; pass allow_overlap=True to compare anyway"
        )

    comparison_note: str | None = None
    if _periods_overlap(base_from, base_to, current_from, current_to):
        comparison_note = "Warning: base and current periods overlap; comparison may be misleading."

    base_agg = aggregate_sales(
        session=session,
        owner_id=owner_id,
        product_id=product_id,
        date_from=base_from,
        date_to=base_to,
        tz_name=tz_name,
        view_all=view_all,
    )
    current_agg = aggregate_sales(
        session=session,
        owner_id=owner_id,
        product_id=product_id,
        date_from=current_from,
        date_to=current_to,
        tz_name=tz_name,
        view_all=view_all,
    )

    return CompareSales(
        product_id=product_id,
        base_period=base_agg,
        current_period=current_agg,
        revenue_change=_compute_change(base_agg.total_revenue, current_agg.total_revenue),
        units_change=_compute_change(base_agg.total_units_sold, current_agg.total_units_sold),
        orders_change=_compute_change(base_agg.order_count, current_agg.order_count),
        comparison_note=comparison_note,
    )
