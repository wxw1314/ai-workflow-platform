"""商品日指标 Service（EC-012）：业务日归属、范围校验、NULL 汇总、只读查询、幂等导入。

口径：metric_date 为业务日，按 SHOP_TIMEZONE 换算（时间仍存 UTC）。
NULL 表示数据缺失，不等于 0；不跨币种合并；日指标为原始事实，不由订单重算。
Service 不依赖 FastAPI；所有查询先校验商品归属并带 owner_id。
"""

import uuid
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from app.core.config import settings
from app.domains.products.service import get_product
from app.domains.sales.metrics_schemas import (
    AmountTotal,
    CurrencySummary,
    DailyMetricImport,
    IntTotal,
    MetricImportIssue,
    MetricImportReport,
    MetricsSummaryPublic,
)
from app.models_ecommerce import Product, ProductDailyMetric, SourceType

MAX_PAGE_LIMIT = 100
MAX_RANGE_DAYS = 366
MAX_IMPORT_ROWS = 1000


class DateRangeError(ValueError):
    """日期范围非法：起止颠倒或超过最大跨度。"""


def business_date(ts: datetime, tz_name: str | None = None) -> date:
    """把带时区的时间戳换算为业务日；默认使用 SHOP_TIMEZONE。"""
    if ts.tzinfo is None:
        raise ValueError('timestamp must be timezone-aware')
    return ts.astimezone(ZoneInfo(tz_name or settings.SHOP_TIMEZONE)).date()


def sum_known(values: Iterable[Any]) -> tuple[Any, int]:
    """只汇总已知值。全部缺失返回 (None, 0)，不填 0；0 属于已知值。"""
    known = [v for v in values if v is not None]
    if not known:
        return None, 0
    return sum(known[1:], known[0]), len(known)


def validate_range(date_from: date, date_to: date) -> int:
    """闭区间天数；起止颠倒或超过 MAX_RANGE_DAYS 抛 DateRangeError。"""
    if date_to < date_from:
        raise DateRangeError('date_to must not be earlier than date_from')
    days = (date_to - date_from).days + 1
    if days > MAX_RANGE_DAYS:
        raise DateRangeError(f'date range must not exceed {MAX_RANGE_DAYS} days')
    return days


def list_daily_metrics(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
    skip: int = 0,
    limit: int = 31,
    view_all: bool = False,
) -> tuple[list[ProductDailyMetric], int]:
    """按商品和业务日闭区间查询；缺失的日期不补行。跨租户抛 ProductNotFoundError。"""
    validate_range(date_from, date_to)
    get_product(session=session, owner_id=owner_id, product_id=product_id, view_all=view_all)
    limit = min(limit, MAX_PAGE_LIMIT)
    conditions = [
        ProductDailyMetric.product_id == product_id,
        ProductDailyMetric.metric_date >= date_from,
        ProductDailyMetric.metric_date <= date_to,
    ]
    if not view_all:
        conditions.append(ProductDailyMetric.owner_id == owner_id)
    total = session.exec(
        select(func.count()).select_from(ProductDailyMetric).where(*conditions)
    ).one()
    stmt = (
        select(ProductDailyMetric)
        .where(*conditions)
        .order_by(ProductDailyMetric.metric_date)  # type: ignore[arg-type]
        .offset(skip)
        .limit(limit)
    )
    return list(session.exec(stmt).all()), total


def summarize_metrics(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
    view_all: bool = False,
) -> MetricsSummaryPublic:
    """按币种分别汇总区间内的日指标，不跨币种合并。

    每个指标只汇总已知值并返回 known_days；全部缺失时 total 为 None。
    refund_amount 负值（退款调整）原值计入，并统计负值天数。
    不汇总 conversion_rate，口径留给 EC-015。
    """
    days_in_range = validate_range(date_from, date_to)
    get_product(session=session, owner_id=owner_id, product_id=product_id, view_all=view_all)
    conditions = [
        ProductDailyMetric.product_id == product_id,
        ProductDailyMetric.metric_date >= date_from,
        ProductDailyMetric.metric_date <= date_to,
    ]
    if not view_all:
        conditions.append(ProductDailyMetric.owner_id == owner_id)
    rows = list(
        session.exec(
            select(ProductDailyMetric)
            .where(*conditions)
            .order_by(ProductDailyMetric.metric_date)  # type: ignore[arg-type]
        ).all()
    )
    by_currency: dict[str, list[ProductDailyMetric]] = {}
    for row in rows:
        by_currency.setdefault(row.currency, []).append(row)
    groups: list[CurrencySummary] = []
    for currency in sorted(by_currency):
        items = by_currency[currency]
        visits, visits_days = sum_known(r.visits for r in items)
        orders, orders_days = sum_known(r.orders for r in items)
        units, units_days = sum_known(r.units_sold for r in items)
        revenue, revenue_days = sum_known(r.revenue for r in items)
        refund, refund_days = sum_known(r.refund_amount for r in items)
        groups.append(
            CurrencySummary(
                currency=currency,
                days_with_data=len(items),
                visits=IntTotal(total=visits, known_days=visits_days),
                orders=IntTotal(total=orders, known_days=orders_days),
                units_sold=IntTotal(total=units, known_days=units_days),
                revenue=AmountTotal(total=revenue, known_days=revenue_days),
                refund_amount=AmountTotal(total=refund, known_days=refund_days),
                negative_refund_days=sum(
                    1 for r in items if r.refund_amount is not None and r.refund_amount < 0
                ),
            )
        )
    return MetricsSummaryPublic(
        product_id=product_id,
        date_from=date_from,
        date_to=date_to,
        days_in_range=days_in_range,
        groups=groups,
    )


# --- SECTION: summary done ---

def _check_row(row: DailyMetricImport) -> str | None:
    """返回拒绝原因；None 表示通过。"""
    if row.conversion_rate is not None and (row.visits is None or row.visits <= 0):
        return 'conversion_rate requires visits greater than 0'
    return None


def _row_warnings(row: DailyMetricImport) -> list[str]:
    messages: list[str] = []
    if row.refund_amount is not None and row.refund_amount < 0:
        messages.append('negative refund_amount kept as refund adjustment')
    if (
        row.orders is not None
        and row.units_sold is not None
        and row.units_sold < row.orders
    ):
        messages.append('units_sold is lower than orders')
    return messages


def import_daily_metrics(
    *, session: Session, owner_id: uuid.UUID, rows: list[DailyMetricImport]
) -> MetricImportReport:
    """幂等导入。(owner, product, metric_date) 已存在则跳过，不覆盖。

    商品按 (owner_id, platform, sku) 查找，不存在或属于其他租户则拒绝该行。
    单行失败只拒绝该行，不产生部分写入；缺失指标保持 NULL，不填 0。
    """
    if len(rows) > MAX_IMPORT_ROWS:
        raise ValueError(f'at most {MAX_IMPORT_ROWS} rows per import')
    report = MetricImportReport()
    products: dict[tuple[str, str], Product | None] = {}
    for row in rows:
        reason = _check_row(row)
        product: Product | None = None
        if reason is None:
            key = (row.platform.value, row.product_sku)
            if key not in products:
                products[key] = session.exec(
                    select(Product).where(
                        Product.owner_id == owner_id,
                        Product.platform == row.platform,
                        Product.sku == row.product_sku,
                    )
                ).first()
            product = products[key]
            if product is None:
                reason = 'product not found'
        if reason is not None or product is None:
            report.rejected.append(
                MetricImportIssue(
                    product_sku=row.product_sku,
                    metric_date=row.metric_date,
                    message=reason or 'product not found',
                )
            )
            continue
        exists = session.exec(
            select(ProductDailyMetric.id).where(
                ProductDailyMetric.owner_id == owner_id,
                ProductDailyMetric.product_id == product.id,
                ProductDailyMetric.metric_date == row.metric_date,
            )
        ).first()
        if exists is not None:
            report.skipped += 1
            continue
        try:
            with session.begin_nested():
                session.add(
                    ProductDailyMetric(
                        owner_id=owner_id,
                        product_id=product.id,
                        metric_date=row.metric_date,
                        visits=row.visits,
                        orders=row.orders,
                        units_sold=row.units_sold,
                        revenue=row.revenue,
                        refund_amount=row.refund_amount,
                        conversion_rate=row.conversion_rate,
                        currency=row.currency,
                        coverage_note=row.coverage_note,
                        source_type=SourceType.import_,
                    )
                )
                session.flush()
        except IntegrityError:
            report.rejected.append(
                MetricImportIssue(
                    product_sku=row.product_sku,
                    metric_date=row.metric_date,
                    message='database constraint violation',
                )
            )
            continue
        report.inserted += 1
        for message in _row_warnings(row):
            report.warnings.append(
                MetricImportIssue(
                    product_sku=row.product_sku,
                    metric_date=row.metric_date,
                    message=message,
                )
            )
    session.commit()
    return report
