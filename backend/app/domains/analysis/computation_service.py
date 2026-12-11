"""EC-033 经营分析确定性计算 Service。

职责：
- 把销量变化、转化变化、价差和异常检测放在纯 Python 代码里计算，避免 LLM 做关键算术。
- 只消费既有只读查询结果的规范化快照，不访问数据库、不访问网络、不写库。
- 缺失数据不视为 0；基期为 0 不输出无穷大；异常只是统计候选，不是因果结论。
- 所有阈值、口径和限制说明随结果返回，保证关键数字稳定可复算。

本模块不依赖 FastAPI，也不依赖 Agent；API、Agent Tools 和单元测试可直接复用。
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.domains.analysis.computation_schemas import (
    MAX_ANOMALY_POINTS,
    MAX_PRICE_COMPARISONS,
    AnomalyPoint,
    AnomalyReport,
    AnomalyThresholds,
    ChangeMetric,
    ComputationError,
    ConversionChange,
    DailySalesPoint,
    DateGap,
    PeriodView,
    PriceGapDetail,
    PriceGapResult,
    PriceGapSummary,
    SalesChange,
    SalesPeriodInput,
)
from app.domains.analysis.evidence_schemas import (
    CompetitorEvidenceSource,
    EvidenceBundle,
    EvidenceItem,
    EvidencePeriod,
    SalesEvidenceSource,
)
from app.domains.analysis.query_schemas import QueryPeriod

# --- 计算精度与阈值 ---------------------------------------------------------
# 金额保留到分，比率保留 4 位小数，数量保留整数；全部四舍五入。
CENT = Decimal("0.01")
RATE = Decimal("0.0001")
QUANTITY = Decimal("1")
# 修正 z 分数的固定系数：使 MAD 在正态分布下与标准差可比。
MODIFIED_Z_FACTOR = Decimal("0.6745")
# 单期订单数低于该值时提示小样本，避免把波动大的变化率当作稳定结论。
MIN_RELIABLE_ORDERS = 30
# 证据包中最多展开的异常候选数，避免单个包超过证据条数上限。
MAX_EVIDENCE_ANOMALIES = 50

# --- 指标口径 ---------------------------------------------------------------
REVENUE_DEFINITION = (
    "net revenue after refunds, summed from counted orders (paid/shipped/completed)"
)
UNITS_DEFINITION = "net units sold (quantity - refund_quantity)"
ORDERS_DEFINITION = "distinct orders counted as sales"
CHANGE_RATE_NOTE = "rate = (current - base) / base"
CONVERSION_DEFINITION = (
    "conversion rate = counted orders / visits; visits must be present in the dataset"
)
CONVERSION_CHANGE_NOTE = "rate change = (current rate - base rate) / base rate"
PRICE_GAP_DEFINITION = (
    "price gap = own list price - competitor observed price; "
    "positive means the own price is higher"
)
PRICE_GAP_LIMITATION = (
    "price gap is a price fact only; it is not evidence of a causal sales impact"
)
OWN_PRICE_LIMITATION = "own price is the current products.list_price; the platform stores no own price history"
ANOMALY_CANDIDATE_LIMITATION = (
    "anomalies are statistical candidates, not causal conclusions; "
    "they require human review before any business action"
)
BUNDLE_LIMITATION = (
    "computed by deterministic code from the current account's authorized data; "
    "no causal conclusions are drawn"
)


# --- 通用工具 ---------------------------------------------------------------


def _quantize(value: Decimal, unit: str) -> Decimal:
    """按单位统一精度：money 到分，items 到整数，其余按比率保留 4 位。"""
    if unit == "money":
        return value.quantize(CENT, rounding=ROUND_HALF_UP)
    if unit == "items":
        return value.quantize(QUANTITY, rounding=ROUND_HALF_UP)
    return value.quantize(RATE, rounding=ROUND_HALF_UP)


def _median(values: Sequence[Decimal]) -> Decimal:
    """计算中位数；偶数个取中间两数的平均值，返回 Decimal。"""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal(2)


def _period_view(period: SalesPeriodInput) -> PeriodView:
    """把输入裁剪成结果里可复算的期信息，不携带原始明细。"""
    return PeriodView(
        date_from=period.date_from,
        date_to=period.date_to,
        days_in_range=period.days_in_range,
        days_with_orders=period.days_with_orders,
        is_demo=period.is_demo,
    )


def _change_metric(
    *,
    metric: str,
    unit: str,
    currency: str | None,
    base: Decimal | int | None,
    current: Decimal | int | None,
    definition: str,
) -> ChangeMetric:
    """计算单项指标的绝对变化与变化率。

    规则：
    - 任一期的值为 None 时不按 0 计算，直接标记 not_computable。
    - 基期为 0 时不输出无穷大：保留绝对变化，变化率为空并标记 zero_base。
    """
    base_value = None if base is None else Decimal(base)
    current_value = None if current is None else Decimal(current)

    if base_value is None:
        return ChangeMetric(
            metric=metric,
            unit=unit,
            currency=currency,
            status="not_computable",
            reason="missing_base",
            base=None,
            current=current_value,
            absolute_change=None,
            rate=None,
            definition=definition,
        )
    if current_value is None:
        return ChangeMetric(
            metric=metric,
            unit=unit,
            currency=currency,
            status="not_computable",
            reason="missing_current",
            base=base_value,
            current=None,
            absolute_change=None,
            rate=None,
            definition=definition,
        )

    absolute_change = _quantize(current_value - base_value, unit)
    if base_value == 0:
        # 除数为 0 时只给绝对变化，不输出无穷大或任意放大的比率。
        return ChangeMetric(
            metric=metric,
            unit=unit,
            currency=currency,
            status="not_computable",
            reason="zero_base",
            base=base_value,
            current=current_value,
            absolute_change=absolute_change,
            rate=None,
            definition=definition,
        )

    return ChangeMetric(
        metric=metric,
        unit=unit,
        currency=currency,
        status="computed",
        reason=None,
        base=base_value,
        current=current_value,
        absolute_change=absolute_change,
        rate=_quantize((current_value - base_value) / base_value, "ratio"),
        definition=definition,
    )


def _not_computable_metric(
    *,
    metric: str,
    unit: str,
    currency: str | None,
    base: Decimal | int | None,
    current: Decimal | int | None,
    reason: str,
    definition: str,
) -> ChangeMetric:
    """构造显式不可计算的指标结果，避免用 0 或空值掩盖问题。"""
    return ChangeMetric(
        metric=metric,
        unit=unit,
        currency=currency,
        status="not_computable",
        reason=reason,
        base=None if base is None else Decimal(base),
        current=None if current is None else Decimal(current),
        absolute_change=None,
        rate=None,
        definition=definition,
    )


def _overall_status(metrics: Sequence[ChangeMetric]) -> str:
    """三项指标全部可计算为 computed，部分可计算为 partial，否则 not_computable。"""
    statuses = [metric.status for metric in metrics]
    if all(status == "computed" for status in statuses):
        return "computed"
    if any(status == "computed" for status in statuses):
        return "partial"
    return "not_computable"


# --- 销量变化 ---------------------------------------------------------------


def calculate_sales_change(
    *,
    base: SalesPeriodInput,
    current: SalesPeriodInput,
) -> SalesChange:
    """计算销售额、销量、订单数三项双期变化。

    - 两期必须属于同一商品；币种不一致时只把金额类指标标记为不可计算，
      数量类指标仍可比较，并在 limitations 中说明原因。
    - 缺失值保持缺失，不补 0；基期为 0 时变化率为空。
    - 订单数过少时标记小样本，提醒调用方变化率波动较大。
    """
    if base.product_id != current.product_id:
        raise ComputationError(
            "base and current periods must belong to the same product"
        )

    limitations: list[str] = []
    currency_matched = base.currency == current.currency

    if currency_matched:
        revenue_change = _change_metric(
            metric="revenue",
            unit="money",
            currency=base.currency,
            base=base.revenue,
            current=current.revenue,
            definition=f"{REVENUE_DEFINITION}; {CHANGE_RATE_NOTE}",
        )
    else:
        # 不同币种之间没有汇率口径，禁止直接相减。
        revenue_change = _not_computable_metric(
            metric="revenue",
            unit="money",
            currency=None,
            base=base.revenue,
            current=current.revenue,
            reason="currency_mismatch",
            definition=f"{REVENUE_DEFINITION}; {CHANGE_RATE_NOTE}",
        )
        limitations.append(
            f"currencies differ ({base.currency} vs {current.currency}); "
            "no conversion rule is defined, so revenue change was not computed"
        )

    units_change = _change_metric(
        metric="units_sold",
        unit="items",
        currency=None,
        base=base.units_sold,
        current=current.units_sold,
        definition=f"{UNITS_DEFINITION}; {CHANGE_RATE_NOTE}",
    )
    orders_change = _change_metric(
        metric="order_count",
        unit="items",
        currency=None,
        base=base.order_count,
        current=current.order_count,
        definition=f"{ORDERS_DEFINITION}; {CHANGE_RATE_NOTE}",
    )

    # 小样本提示：订单数过少时变化率容易被单笔订单放大。
    order_samples = [
        value for value in (base.order_count, current.order_count) if value is not None
    ]
    if order_samples and min(order_samples) < MIN_RELIABLE_ORDERS:
        limitations.append(
            f"small sample: fewer than {MIN_RELIABLE_ORDERS} orders in at least one "
            "period; change rates may be volatile"
        )
    if base.is_demo or current.is_demo:
        limitations.append("at least one period contains demo or simulated data")

    metrics = (revenue_change, units_change, orders_change)
    return SalesChange(
        product_id=base.product_id,
        currency=base.currency if currency_matched else None,
        base=_period_view(base),
        current=_period_view(current),
        revenue_change=revenue_change,
        units_change=units_change,
        orders_change=orders_change,
        status=_overall_status(metrics),
        limitations=tuple(limitations),
    )


# --- 转化变化 ---------------------------------------------------------------


def _conversion_rate(period: SalesPeriodInput) -> tuple[Decimal | None, str | None]:
    """单期转化率 = 订单数 / 访客数；缺数据或除数为 0 时返回原因。"""
    if period.visits is None:
        return None, "missing_visits"
    if period.visits == 0:
        # 访客为 0 时不能把转化率定义为无穷大或 100%。
        return None, "zero_visits"
    if period.order_count is None:
        return None, "missing_orders"
    return (
        _quantize(Decimal(period.order_count) / Decimal(period.visits), "ratio"),
        None,
    )


def calculate_conversion_change(
    *,
    base: SalesPeriodInput,
    current: SalesPeriodInput,
) -> ConversionChange:
    """计算转化率双期变化。

    当前数据集不保证包含访客数；缺少 visits 时显式返回 not_computable，
    不使用平台上报的 conversion_rate 字段替代，也不把缺失当作 0。
    """
    if base.product_id != current.product_id:
        raise ComputationError(
            "base and current periods must belong to the same product"
        )

    base_rate, base_reason = _conversion_rate(base)
    current_rate, current_reason = _conversion_rate(current)
    limitations: list[str] = [
        "conversion is recomputed from orders / visits; "
        "platform-reported conversion_rate is intentionally ignored"
    ]

    if base_rate is None or current_rate is None:
        reason = base_reason or current_reason or "insufficient_data"
        if base_reason and current_reason and base_reason != current_reason:
            reason = f"base_{base_reason};current_{current_reason}"
        if base_reason == "missing_visits" or current_reason == "missing_visits":
            limitations.append(
                "visits are not provided by the current dataset; "
                "conversion change cannot be computed"
            )
        return ConversionChange(
            product_id=base.product_id,
            status="not_computable",
            reason=reason,
            base_visits=base.visits,
            current_visits=current.visits,
            base_orders=base.order_count,
            current_orders=current.order_count,
            base_rate=base_rate,
            current_rate=current_rate,
            absolute_change=None,
            rate=None,
            definition=f"{CONVERSION_DEFINITION}; {CONVERSION_CHANGE_NOTE}",
            limitations=tuple(limitations),
        )

    absolute_change = _quantize(current_rate - base_rate, "ratio")
    if base_rate == 0:
        # 基期转化率为 0 时只给绝对变化，不输出无穷大。
        rate = None
        limitations.append(
            "base conversion rate is 0; the relative change is not computable"
        )
    else:
        rate = _quantize((current_rate - base_rate) / base_rate, "ratio")

    order_samples = [
        value for value in (base.order_count, current.order_count) if value is not None
    ]
    if order_samples and min(order_samples) < MIN_RELIABLE_ORDERS:
        limitations.append(
            f"small sample: fewer than {MIN_RELIABLE_ORDERS} orders in at least one "
            "period; conversion change may be volatile"
        )

    return ConversionChange(
        product_id=base.product_id,
        status="computed",
        reason=None,
        base_visits=base.visits,
        current_visits=current.visits,
        base_orders=base.order_count,
        current_orders=current.order_count,
        base_rate=base_rate,
        current_rate=current_rate,
        absolute_change=absolute_change,
        rate=rate,
        definition=f"{CONVERSION_DEFINITION}; {CONVERSION_CHANGE_NOTE}",
        limitations=tuple(limitations),
    )


# --- 价差 -------------------------------------------------------------------


def _price_gap_detail(
    *,
    own_price: Decimal | None,
    own_currency: str,
    point,
) -> PriceGapDetail:
    """计算单个竞品的价差；不可比时保留竞品价格和原因，不强行相减。"""

    def detail(
        status: str,
        reason: str | None,
        *,
        gap_amount: Decimal | None = None,
        gap_pct: Decimal | None = None,
        limitations: tuple[str, ...] = (),
    ) -> PriceGapDetail:
        return PriceGapDetail(
            snapshot_id=point.snapshot_id,
            label=point.label,
            status=status,
            reason=reason,
            currency=point.currency,
            competitor_price=point.price,
            observed_at=point.observed_at,
            collected_at=point.collected_at,
            gap_amount=gap_amount,
            gap_pct=gap_pct,
            limitations=limitations,
        )

    if own_price is None:
        return detail(
            "not_computable",
            "own_price_missing",
            limitations=("own product has no list price",),
        )
    if point.price is None:
        return detail(
            "not_computable",
            "missing_price",
            limitations=("competitor snapshot has no price",),
        )
    if own_currency != point.currency:
        return detail(
            "not_computable",
            "currency_mismatch",
            limitations=(
                f"currencies differ ({own_currency} vs {point.currency}); "
                "no conversion rule is defined, so no subtraction was performed",
            ),
        )

    gap_amount = _quantize(own_price - point.price, "money")
    if point.price == 0:
        # 竞品价为 0 时保留绝对价差，但不输出百分比。
        return detail(
            "not_computable",
            "zero_base",
            gap_amount=gap_amount,
            limitations=(
                "competitor price is 0; the percentage gap is not computable",
            ),
        )
    return detail(
        "computed",
        None,
        gap_amount=gap_amount,
        gap_pct=_quantize((own_price - point.price) / point.price, "ratio"),
    )


def calculate_price_gap(
    *,
    product_id: uuid.UUID,
    own_price: Decimal | None,
    own_currency: str,
    competitors: Sequence,
) -> PriceGapResult:
    """计算自有商品与多个竞品的价差。

    - 价差 = 自有价 - 竞品价；正数表示自有价更高。
    - 缺价格、币种不同或竞品价为 0 时显式标记不可计算，不以 0 代替。
    - 对比数量有上限，超过直接拒绝，不静默截断。
    """
    points = list(competitors)
    if len(points) > MAX_PRICE_COMPARISONS:
        raise ComputationError(
            f"too many competitors to compare: {len(points)} > {MAX_PRICE_COMPARISONS}"
        )

    limitations: list[str] = [PRICE_GAP_LIMITATION, OWN_PRICE_LIMITATION]
    if not points:
        limitations.append("no competitor prices were provided")

    details = [
        _price_gap_detail(
            own_price=own_price,
            own_currency=own_currency,
            point=point,
        )
        for point in points
    ]

    computed = [item for item in details if item.status == "computed"]
    pct_values = [item.gap_pct for item in computed if item.gap_pct is not None]
    summary = PriceGapSummary(
        computed_count=len(computed),
        own_higher_count=sum(1 for item in computed if (item.gap_amount or 0) > 0),
        own_lower_count=sum(1 for item in computed if (item.gap_amount or 0) < 0),
        equal_count=sum(1 for item in computed if item.gap_amount == 0),
        average_gap_pct=(
            _quantize(sum(pct_values, Decimal(0)) / Decimal(len(pct_values)), "ratio")
            if pct_values
            else None
        ),
    )

    if not details or not computed:
        status = "not_computable"
    elif len(computed) == len(details):
        status = "computed"
    else:
        status = "partial"

    return PriceGapResult(
        product_id=product_id,
        own_price=own_price,
        currency=own_currency,
        status=status,
        items=tuple(details),
        summary=summary,
        limitations=tuple(limitations),
    )


# --- 异常检测 ---------------------------------------------------------------


def _find_gaps(
    points: Sequence[DailySalesPoint],
    metric: str,
    date_from: date,
    date_to: date,
) -> tuple[DateGap, ...]:
    """找出时间窗口内没有有效数据的连续日期区间。

    重复日期已在入口拒绝；指标为 None 的日期同样视为缺口，不补 0。
    """
    observed = {point.date for point in points if point.value_for(metric) is not None}
    gaps: list[DateGap] = []
    gap_start: date | None = None
    current_day = date_from

    while current_day <= date_to:
        if current_day not in observed:
            if gap_start is None:
                gap_start = current_day
        elif gap_start is not None:
            gaps.append(DateGap(start=gap_start, end=current_day - timedelta(days=1)))
            gap_start = None
        current_day += timedelta(days=1)

    if gap_start is not None:
        gaps.append(DateGap(start=gap_start, end=date_to))
    return tuple(gaps)


def detect_sales_anomalies(
    *,
    points: Sequence[DailySalesPoint],
    thresholds: AnomalyThresholds,
    date_from: date,
    date_to: date,
) -> AnomalyReport:
    """用修正 z 分数检测销售异常候选。

    规则：
    - 以中位数为基线、MAD 为离散度；MAD 为 0 时回退到平均绝对偏差。
    - |0.6745 * (x - median) / scale| >= z_threshold 且绝对偏离达到
      min_absolute_deviation 时，记录为 spike / drop 候选。
    - 观测天数少于 min_points 时返回 insufficient_data，不做结论。
    - 结果同时返回覆盖率、断档区间和阈值解释；异常不是因果结论。
    """
    if date_to < date_from:
        raise ComputationError("date_to must not be earlier than date_from")
    days_in_range = (date_to - date_from).days + 1
    if days_in_range > MAX_ANOMALY_POINTS:
        raise ComputationError(
            f"anomaly window must not exceed {MAX_ANOMALY_POINTS} days"
        )
    if len(points) > MAX_ANOMALY_POINTS:
        raise ComputationError(
            f"too many sales points: {len(points)} > {MAX_ANOMALY_POINTS}"
        )

    # 输入校验：重复日期、越界日期和混合币种都会让结果无法复算，直接拒绝。
    seen: set[date] = set()
    for point in points:
        if point.date in seen:
            raise ComputationError(f"duplicate date in sales points: {point.date}")
        seen.add(point.date)
        if point.date < date_from or point.date > date_to:
            raise ComputationError(
                f"sales point date {point.date} is outside the requested range"
            )

    currencies = {point.currency for point in points}
    if len(currencies) > 1:
        raise ComputationError(
            "mixed currencies in sales points; no conversion rule is defined"
        )
    currency = next(iter(currencies)) if currencies else None

    metric = thresholds.metric
    valid = [point for point in points if point.value_for(metric) is not None]
    observed_days = len(valid)
    missing_days = days_in_range - observed_days
    coverage = _quantize(Decimal(observed_days) / Decimal(days_in_range), "ratio")
    gaps = _find_gaps(points, metric, date_from, date_to)

    limitations: list[str] = [
        ANOMALY_CANDIDATE_LIMITATION,
        f"thresholds: {thresholds.describe()}",
    ]
    if missing_days:
        limitations.append(
            f"{missing_days} of {days_in_range} day(s) have no {metric} data; "
            "gaps reduce detection reliability"
        )

    def report(
        status: str,
        *,
        reason: str | None = None,
        anomalies: tuple[AnomalyPoint, ...] = (),
    ) -> AnomalyReport:
        return AnomalyReport(
            metric=metric,
            status=status,
            reason=reason,
            date_from=date_from,
            date_to=date_to,
            currency=currency,
            thresholds=thresholds,
            method=thresholds.describe(),
            observed_days=observed_days,
            missing_days=missing_days,
            coverage=coverage,
            gaps=gaps,
            anomalies=anomalies,
            limitations=tuple(limitations),
        )

    if not valid:
        limitations.append("no data points in the requested range")
        return report("not_computable", reason="no_data")

    if observed_days < thresholds.min_points:
        limitations.append(
            f"only {observed_days} observed point(s); the configured minimum is "
            f"{thresholds.min_points} points for anomaly detection"
        )
        return report("insufficient_data", reason="insufficient_data")

    values = [point.value_for(metric) for point in valid]
    # 上一步已过滤 None，这里只为类型收窄。
    numeric_values = [value for value in values if value is not None]
    baseline = _median(numeric_values)
    deviations = [abs(value - baseline) for value in numeric_values]
    scale = _median(deviations)

    if scale == 0:
        # 多数值完全相同时 MAD 为 0，改用平均绝对偏差继续评分。
        scale = sum(deviations, Decimal(0)) / Decimal(len(deviations))
        if scale == 0:
            limitations.append(
                "no variation in the series; no anomalies can be detected"
            )
            return report("computed")
        limitations.append("MAD is 0; fell back to mean absolute deviation for scoring")

    anomalies: list[AnomalyPoint] = []
    for point in valid:
        value = point.value_for(metric)
        if value is None:
            continue
        deviation = abs(value - baseline)
        score = _quantize(MODIFIED_Z_FACTOR * (value - baseline) / scale, "ratio")
        if (
            abs(score) < thresholds.z_threshold
            or deviation < thresholds.min_absolute_deviation
        ):
            continue
        direction = "spike" if value > baseline else "drop"
        anomalies.append(
            AnomalyPoint(
                date=point.date,
                metric=metric,
                value=_quantize(value, "money" if metric == "revenue" else "items"),
                baseline=_quantize(
                    baseline, "money" if metric == "revenue" else "items"
                ),
                mad=_quantize(scale, "ratio"),
                score=score,
                direction=direction,
                rule=(
                    f"modified z-score {score} crosses ±{thresholds.z_threshold} "
                    f"with deviation {deviation} >= "
                    f"{thresholds.min_absolute_deviation}"
                ),
            )
        )

    anomalies.sort(key=lambda item: item.date)
    return report("computed", anomalies=tuple(anomalies))


# --- 证据包 -----------------------------------------------------------------


def _day_evidence_period(day: date, tz_name: str | None) -> EvidencePeriod:
    """把业务日转换为 UTC 半开区间，做法与只读查询门面一致。"""
    tz = ZoneInfo(tz_name or settings.SHOP_TIMEZONE)
    start = datetime(day.year, day.month, day.day, tzinfo=tz)
    next_day = day + timedelta(days=1)
    end = datetime(next_day.year, next_day.month, next_day.day, tzinfo=tz)
    return EvidencePeriod(start=start.astimezone(UTC), end=end.astimezone(UTC))


def _unique_limitations(items: Sequence[str], limit: int = 20) -> tuple[str, ...]:
    """去重并截断限制说明，避免超过证据契约上限；保持首次出现顺序。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = item.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text[:1000])
        if len(result) >= limit:
            break
    return tuple(result)


def _unavailable_item(
    *,
    item_id: str,
    metric: str,
    subject_id: uuid.UUID,
    definition: str,
    unit: str,
    currency: str | None,
    reason: str | None,
) -> EvidenceItem:
    """构造明确不可用的证据项：没有数值，也不伪造来源。"""
    return EvidenceItem(
        id=item_id,
        metric=metric,
        subject_id=subject_id,
        definition=definition,
        value=None,
        unit=unit,
        currency=currency,
        status="unavailable",
        limitations=(f"not computed: {reason or 'missing data'}",),
    )


def build_evidence_bundle(
    *,
    product_id: uuid.UUID,
    period: QueryPeriod,
    sales_change: SalesChange | None = None,
    conversion_change: ConversionChange | None = None,
    price_gap: PriceGapResult | None = None,
    anomaly_report: AnomalyReport | None = None,
    tz_name: str | None = None,
    extra_limitations: Sequence[str] = (),
) -> EvidenceBundle:
    """把确定性计算结果组装成统一证据包。

    - 销售和转化指标引用 SalesEvidenceSource，按商品、口径和业务时段定位，
      只记录聚合值，不携带订单明细。product_id 是证据主体标识：单商品分析传
      商品 ID；店铺级分析传服务端可信上下文中的主体 ID，不要使用模型提供的值。
    - 价差引用竞品快照 ID 和采集时间，可逐条回溯到原始快照。
    - 异常候选引用当天销售数据；覆盖率不足时标记 partial，不丢失限制说明。
    - 本函数只生成证据项，不生成事实/推断结论；结论由上层在引用证据后另行校验。
    """
    items: list[EvidenceItem] = []
    limitations: list[str] = [BUNDLE_LIMITATION]

    # --- 销售变化 -----------------------------------------------------------
    if sales_change is not None:
        period_start = EvidencePeriod(start=period.start, end=period.end)
        for key, change in (
            ("revenue", sales_change.revenue_change),
            ("units", sales_change.units_change),
            ("orders", sales_change.orders_change),
        ):
            # 绝对变化：有数值即可作为证据；不可计算时显式标记 unavailable。
            absolute_id = f"sales.{key}_absolute_change"
            if change.absolute_change is not None:
                items.append(
                    EvidenceItem(
                        id=absolute_id,
                        metric=f"{key}_absolute_change",
                        subject_id=product_id,
                        definition=change.definition,
                        value=change.absolute_change,
                        unit=change.unit,
                        currency=change.currency,
                        period=period_start,
                        source=SalesEvidenceSource(kind="sales_orders"),
                        status=(
                            "available" if change.status == "computed" else "partial"
                        ),
                        limitations=(
                            ()
                            if change.status == "computed"
                            else (f"absolute change only: {change.reason}",)
                        ),
                    )
                )
            else:
                items.append(
                    _unavailable_item(
                        item_id=absolute_id,
                        metric=f"{key}_absolute_change",
                        subject_id=product_id,
                        definition=change.definition,
                        unit=change.unit,
                        currency=change.currency,
                        reason=change.reason,
                    )
                )

            # 变化率：基期为 0 或数据缺失时为空，绝不输出无穷大。
            rate_id = f"sales.{key}_change_rate"
            if change.rate is not None:
                items.append(
                    EvidenceItem(
                        id=rate_id,
                        metric=f"{key}_change_rate",
                        subject_id=product_id,
                        definition=change.definition,
                        value=change.rate,
                        unit="ratio",
                        period=period_start,
                        source=SalesEvidenceSource(kind="sales_orders"),
                        status="available",
                    )
                )
            else:
                items.append(
                    _unavailable_item(
                        item_id=rate_id,
                        metric=f"{key}_change_rate",
                        subject_id=product_id,
                        definition=change.definition,
                        unit="ratio",
                        currency=None,
                        reason=change.reason,
                    )
                )
        limitations.extend(sales_change.limitations)

    # --- 转化变化 -----------------------------------------------------------
    if conversion_change is not None:
        period_start = EvidencePeriod(start=period.start, end=period.end)
        if conversion_change.current_rate is not None:
            items.append(
                EvidenceItem(
                    id="conversion.current_rate",
                    metric="conversion_rate",
                    subject_id=product_id,
                    definition=conversion_change.definition,
                    value=conversion_change.current_rate,
                    unit="ratio",
                    period=period_start,
                    source=SalesEvidenceSource(kind="sales_orders"),
                    status="available",
                )
            )
        else:
            items.append(
                _unavailable_item(
                    item_id="conversion.current_rate",
                    metric="conversion_rate",
                    subject_id=product_id,
                    definition=conversion_change.definition,
                    unit="ratio",
                    currency=None,
                    reason=conversion_change.reason,
                )
            )

        if conversion_change.rate is not None:
            items.append(
                EvidenceItem(
                    id="conversion.change_rate",
                    metric="conversion_rate_change",
                    subject_id=product_id,
                    definition=conversion_change.definition,
                    value=conversion_change.rate,
                    unit="ratio",
                    period=period_start,
                    source=SalesEvidenceSource(kind="sales_orders"),
                    status="available",
                )
            )
        else:
            items.append(
                _unavailable_item(
                    item_id="conversion.change_rate",
                    metric="conversion_rate_change",
                    subject_id=product_id,
                    definition=conversion_change.definition,
                    unit="ratio",
                    currency=None,
                    reason=conversion_change.reason or "zero_base",
                )
            )
        limitations.extend(conversion_change.limitations)

    # --- 价差 ---------------------------------------------------------------
    if price_gap is not None:
        for index, detail in enumerate(price_gap.items, start=1):
            item_id = f"price_gap.{index}"
            metric = "competitor_price_gap"
            label = detail.label or str(detail.snapshot_id)
            definition = f"{PRICE_GAP_DEFINITION}; competitor: {label}"

            if detail.status == "computed":
                # 完全可计算：引用快照 ID 和采集时间，可独立回溯。
                items.append(
                    EvidenceItem(
                        id=item_id,
                        metric=metric,
                        subject_id=product_id,
                        definition=definition,
                        value=detail.gap_amount,
                        unit="money",
                        currency=detail.currency,
                        period=EvidencePeriod(
                            start=detail.observed_at, end=detail.observed_at
                        ),
                        source=CompetitorEvidenceSource(
                            kind="competitor_snapshot",
                            snapshot_id=detail.snapshot_id,
                        ),
                        collected_at=detail.collected_at,
                        status="available",
                    )
                )
            elif detail.gap_amount is not None:
                # 只有绝对价差可用（如竞品价为 0），标记为部分可用。
                items.append(
                    EvidenceItem(
                        id=item_id,
                        metric=metric,
                        subject_id=product_id,
                        definition=definition,
                        value=detail.gap_amount,
                        unit="money",
                        currency=detail.currency,
                        period=EvidencePeriod(
                            start=detail.observed_at, end=detail.observed_at
                        ),
                        source=CompetitorEvidenceSource(
                            kind="competitor_snapshot",
                            snapshot_id=detail.snapshot_id,
                        ),
                        collected_at=detail.collected_at,
                        status="partial",
                        limitations=detail.limitations
                        or (f"absolute gap only: {detail.reason}",),
                    )
                )
            else:
                items.append(
                    _unavailable_item(
                        item_id=item_id,
                        metric=metric,
                        subject_id=product_id,
                        definition=definition,
                        unit="money",
                        currency=detail.currency,
                        reason=detail.reason,
                    )
                )
        limitations.extend(price_gap.limitations)

    # --- 异常候选 -----------------------------------------------------------
    if anomaly_report is not None:
        unit = "money" if anomaly_report.metric == "revenue" else "items"
        currency = anomaly_report.currency if unit == "money" else None
        for index, anomaly in enumerate(
            anomaly_report.anomalies[:MAX_EVIDENCE_ANOMALIES], start=1
        ):
            item_limitations: list[str] = [anomaly.rule]
            status = "available"
            if anomaly_report.coverage is not None and anomaly_report.coverage < 1:
                status = "partial"
                item_limitations.append(
                    f"coverage {anomaly_report.coverage} < 1; "
                    "the anomaly is a statistical candidate only"
                )
            items.append(
                EvidenceItem(
                    id=f"anomaly.{index}",
                    metric=f"sales_anomaly_{anomaly.metric}",
                    subject_id=product_id,
                    definition=(
                        f"{anomaly.metric} anomaly candidate on {anomaly.date}; "
                        f"median baseline {anomaly.baseline}, MAD {anomaly.mad}, "
                        f"modified z-score {anomaly.score}"
                    ),
                    value=anomaly.value,
                    unit=unit,
                    currency=currency,
                    period=_day_evidence_period(anomaly.date, tz_name),
                    source=SalesEvidenceSource(kind="sales_orders"),
                    status=status,
                    coverage=anomaly_report.coverage,
                    limitations=_unique_limitations(item_limitations),
                )
            )
        if len(anomaly_report.anomalies) > MAX_EVIDENCE_ANOMALIES:
            limitations.append(
                f"only the first {MAX_EVIDENCE_ANOMALIES} anomaly candidates "
                "were included in the evidence bundle"
            )
        limitations.extend(anomaly_report.limitations)

    limitations.extend(extra_limitations)
    return EvidenceBundle(
        items=tuple(items),
        limitations=_unique_limitations(limitations),
    )
