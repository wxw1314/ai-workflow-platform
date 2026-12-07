"""EC-033 经营分析确定性计算专项测试。

覆盖范围：
- 销售额/销量/订单数变化：正常值、零基期、缺失值、币种不一致、小样本。
- 转化变化：正常值、缺少访客数、访客为 0、基期转化率为 0。
- 价差：正负价差、持平、缺少自有价/竞品价、币种不一致、竞品价为 0、数量上限。
- 异常检测：稳健 z 分数、MAD 为 0 的回退、小样本、数据断档、重复日期、混合币种。
- 证据包：来源可追溯、缺失证据显式标记、覆盖率与限制说明、可序列化复算。
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.domains.analysis.computation_schemas import (
    AnomalyThresholds,
    ComputationError,
    DailySalesPoint,
    PricePoint,
    SalesPeriodInput,
)
from app.domains.analysis.computation_service import (
    build_evidence_bundle,
    calculate_conversion_change,
    calculate_price_gap,
    calculate_sales_change,
    detect_sales_anomalies,
)
from app.domains.analysis.evidence_schemas import EvidenceBundle
from app.domains.analysis.query_schemas import QueryPeriod

PRODUCT_ID = uuid.UUID("05fc74cc-410b-4d65-80d8-5fcbdf1498aa")
OTHER_PRODUCT_ID = uuid.UUID("20b306ff-db91-4b9d-aac5-529f7ab3cb07")
PERIOD = QueryPeriod(
    start=datetime(2026, 11, 1, tzinfo=UTC),
    end=datetime(2026, 12, 1, tzinfo=UTC),
    granularity="day",
)


def sales_period(**overrides: object) -> SalesPeriodInput:
    """构造一期的销售输入；默认值是一组可正常计算的数字。"""
    values: dict[str, object] = {
        "product_id": PRODUCT_ID,
        "currency": "CNY",
        "date_from": date(2026, 11, 1),
        "date_to": date(2026, 11, 30),
        "revenue": Decimal("1000.00"),
        "units_sold": 100,
        "order_count": 50,
        "visits": 1000,
        "days_in_range": 30,
        "days_with_orders": 20,
        "is_demo": False,
    }
    values.update(overrides)
    return SalesPeriodInput.model_validate(values)


def price_point(snapshot_id: str, price: str | None, **overrides: object) -> PricePoint:
    """构造一个竞品价格观测；观测时间和采集时间默认带 UTC 时区。"""
    values: dict[str, object] = {
        "snapshot_id": uuid.UUID(snapshot_id),
        "price": Decimal(price) if price is not None else None,
        "currency": "CNY",
        "observed_at": datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
        "collected_at": datetime(2026, 11, 20, 8, 5, tzinfo=UTC),
    }
    values.update(overrides)
    return PricePoint.model_validate(values)


def day_point(day: date, revenue: str | None, **overrides: object) -> DailySalesPoint:
    """构造一天的销售点；revenue=None 表示当天指标缺失，而不是 0。"""
    values: dict[str, object] = {
        "date": day,
        "currency": "CNY",
        "revenue": Decimal(revenue) if revenue is not None else None,
        "units_sold": int(Decimal(revenue)) if revenue is not None else None,
        "order_count": int(Decimal(revenue)) if revenue is not None else None,
    }
    values.update(overrides)
    return DailySalesPoint.model_validate(values)


# --- 销售变化 ---------------------------------------------------------------


def test_sales_change_computes_amounts_and_rates() -> None:
    base = sales_period()
    current = sales_period(
        revenue=Decimal("1200.00"),
        units_sold=90,
        order_count=40,
    )

    result = calculate_sales_change(base=base, current=current)

    assert result.status == "computed"
    assert result.revenue_change.absolute_change == Decimal("200.00")
    assert result.revenue_change.rate == Decimal("0.2000")
    assert result.revenue_change.unit == "money"
    assert result.revenue_change.currency == "CNY"
    assert result.units_change.absolute_change == Decimal("-10")
    assert result.units_change.rate == Decimal("-0.1000")
    assert result.orders_change.absolute_change == Decimal("-10")
    assert result.orders_change.rate == Decimal("-0.2000")
    assert result.limitations == ()


def test_sales_change_zero_base_has_no_infinite_rate() -> None:
    base = sales_period(revenue=Decimal("0.00"))
    current = sales_period(revenue=Decimal("150.00"))

    result = calculate_sales_change(base=base, current=current)

    assert result.revenue_change.status == "not_computable"
    assert result.revenue_change.reason == "zero_base"
    assert result.revenue_change.absolute_change == Decimal("150.00")
    assert result.revenue_change.rate is None
    # 销量和订单数仍可正常计算，整体结论为部分可计算。
    assert result.units_change.status == "computed"
    assert result.status == "partial"


def test_sales_change_missing_value_is_not_zero() -> None:
    base = sales_period(revenue=None)
    current = sales_period(revenue=Decimal("1200.00"))

    result = calculate_sales_change(base=base, current=current)

    assert result.revenue_change.status == "not_computable"
    assert result.revenue_change.reason == "missing_base"
    assert result.revenue_change.base is None
    assert result.revenue_change.absolute_change is None
    assert result.status == "partial"


def test_sales_change_currency_mismatch_blocks_money_only() -> None:
    base = sales_period()
    current = sales_period(currency="USD")

    result = calculate_sales_change(base=base, current=current)

    assert result.revenue_change.status == "not_computable"
    assert result.revenue_change.reason == "currency_mismatch"
    assert result.revenue_change.rate is None
    assert result.units_change.status == "computed"
    assert result.orders_change.status == "computed"
    assert any("currenc" in item.lower() for item in result.limitations)


def test_sales_change_rejects_different_products() -> None:
    with pytest.raises(ComputationError):
        calculate_sales_change(
            base=sales_period(), current=sales_period(product_id=OTHER_PRODUCT_ID)
        )


def test_sales_change_marks_small_sample() -> None:
    base = sales_period(order_count=3)
    current = sales_period(order_count=4, revenue=Decimal("40.00"), units_sold=4)

    result = calculate_sales_change(base=base, current=current)

    assert any("small sample" in item.lower() for item in result.limitations)


# --- 转化变化 ---------------------------------------------------------------


def test_conversion_change_computes_rates() -> None:
    base = sales_period(visits=1000, order_count=50)
    current = sales_period(visits=800, order_count=48)

    result = calculate_conversion_change(base=base, current=current)

    assert result.status == "computed"
    assert result.base_rate == Decimal("0.0500")
    assert result.current_rate == Decimal("0.0600")
    assert result.absolute_change == Decimal("0.0100")
    assert result.rate == Decimal("0.2000")


def test_conversion_change_missing_visits_is_not_computable() -> None:
    base = sales_period(visits=None)
    current = sales_period(visits=800, order_count=48)

    result = calculate_conversion_change(base=base, current=current)

    assert result.status == "not_computable"
    assert result.reason == "missing_visits"
    assert result.base_rate is None
    assert result.rate is None


def test_conversion_change_zero_visits_has_no_division_by_zero() -> None:
    base = sales_period(visits=0, order_count=0)
    current = sales_period(visits=800, order_count=48)

    result = calculate_conversion_change(base=base, current=current)

    assert result.status == "not_computable"
    assert result.reason == "zero_visits"
    assert result.base_rate is None


def test_conversion_change_zero_base_rate_keeps_absolute_change() -> None:
    base = sales_period(visits=100, order_count=0)
    current = sales_period(visits=100, order_count=6)

    result = calculate_conversion_change(base=base, current=current)

    assert result.status == "computed"
    assert result.absolute_change == Decimal("0.0600")
    assert result.rate is None
    assert any("relative" in item.lower() for item in result.limitations)


# --- 价差 -------------------------------------------------------------------


def test_price_gap_computes_positive_negative_and_equal() -> None:
    competitors = [
        price_point("00000000-0000-0000-0000-000000000001", "80.00"),
        price_point("00000000-0000-0000-0000-000000000002", "125.00"),
        price_point("00000000-0000-0000-0000-000000000003", "100.00"),
    ]

    result = calculate_price_gap(
        product_id=PRODUCT_ID,
        own_price=Decimal("100.00"),
        own_currency="CNY",
        competitors=competitors,
    )

    assert result.status == "computed"
    assert result.items[0].gap_amount == Decimal("20.00")
    assert result.items[0].gap_pct == Decimal("0.2500")
    assert result.items[1].gap_amount == Decimal("-25.00")
    assert result.items[1].gap_pct == Decimal("-0.2000")
    assert result.items[2].gap_amount == Decimal("0.00")
    assert result.summary.own_higher_count == 1
    assert result.summary.own_lower_count == 1
    assert result.summary.equal_count == 1
    assert result.summary.average_gap_pct == Decimal("0.0167")


def test_price_gap_handles_missing_currency_and_zero_price() -> None:
    competitors = [
        price_point("00000000-0000-0000-0000-000000000001", None),
        price_point("00000000-0000-0000-0000-000000000002", "90.00", currency="USD"),
        price_point("00000000-0000-0000-0000-000000000003", "0.00"),
    ]

    result = calculate_price_gap(
        product_id=PRODUCT_ID,
        own_price=Decimal("100.00"),
        own_currency="CNY",
        competitors=competitors,
    )

    assert result.status == "not_computable"
    assert [item.reason for item in result.items] == [
        "missing_price",
        "currency_mismatch",
        "zero_base",
    ]
    # 基价为 0 时仍保留绝对价差，但不输出百分比。
    assert result.items[2].gap_amount == Decimal("100.00")
    assert result.items[2].gap_pct is None


def test_price_gap_missing_own_price_marks_all_items() -> None:
    result = calculate_price_gap(
        product_id=PRODUCT_ID,
        own_price=None,
        own_currency="CNY",
        competitors=[price_point("00000000-0000-0000-0000-000000000001", "80.00")],
    )

    assert result.status == "not_computable"
    assert result.items[0].status == "not_computable"
    assert result.items[0].reason == "own_price_missing"
    assert result.summary.computed_count == 0


def test_price_gap_rejects_too_many_competitors() -> None:
    competitors = [
        price_point(f"00000000-0000-0000-0000-{index:012d}", "80.00")
        for index in range(21)
    ]

    with pytest.raises(ComputationError, match="too many"):
        calculate_price_gap(
            product_id=PRODUCT_ID,
            own_price=Decimal("100.00"),
            own_currency="CNY",
            competitors=competitors,
        )


# --- 异常检测 ---------------------------------------------------------------


def anomaly_points(values: list[str | None], start: date = date(2026, 11, 1)):
    """按顺序生成连续日期的销售点。"""
    return [
        day_point(start + timedelta(days=index), value)
        for index, value in enumerate(values)
    ]


def test_detect_anomalies_flags_spike_with_modified_z_score() -> None:
    points = anomaly_points(["10", "12", "11", "13", "12", "11", "12", "50"])
    thresholds = AnomalyThresholds(min_points=5)

    report = detect_sales_anomalies(
        points=points,
        thresholds=thresholds,
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 8),
    )

    assert report.status == "computed"
    assert len(report.anomalies) == 1
    anomaly = report.anomalies[0]
    assert anomaly.date == date(2026, 11, 8)
    assert anomaly.value == Decimal("50")
    assert anomaly.baseline == Decimal("12.00")
    assert anomaly.mad == Decimal("1.0000")
    assert anomaly.score == Decimal("25.6310")
    assert anomaly.direction == "spike"
    assert any("candidate" in item.lower() for item in report.limitations)


def test_detect_anomalies_requires_minimum_points() -> None:
    points = anomaly_points(["10", "11", "12", "13"])

    report = detect_sales_anomalies(
        points=points,
        thresholds=AnomalyThresholds(min_points=7),
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 4),
    )

    assert report.status == "insufficient_data"
    assert report.anomalies == ()
    assert report.coverage == Decimal("1.0000")
    assert any("minimum" in item.lower() for item in report.limitations)


def test_detect_anomalies_reports_gaps_and_coverage() -> None:
    # 10 天窗口内只有 8 天有数据，11-03 和 11-04 断档。
    points = [
        day_point(date(2026, 11, 1), "10"),
        day_point(date(2026, 11, 2), "10"),
        day_point(date(2026, 11, 5), "10"),
        day_point(date(2026, 11, 6), "10"),
        day_point(date(2026, 11, 7), "10"),
        day_point(date(2026, 11, 8), "10"),
        day_point(date(2026, 11, 9), "10"),
        day_point(date(2026, 11, 10), "10"),
    ]

    report = detect_sales_anomalies(
        points=points,
        thresholds=AnomalyThresholds(),
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 10),
    )

    assert report.status == "computed"
    assert report.coverage == Decimal("0.8000")
    assert report.observed_days == 8
    assert report.missing_days == 2
    assert len(report.gaps) == 1
    assert report.gaps[0].start == date(2026, 11, 3)
    assert report.gaps[0].end == date(2026, 11, 4)
    assert report.anomalies == ()
    assert any("no variation" in item.lower() for item in report.limitations)


def test_detect_anomalies_missing_metric_is_not_zero() -> None:
    points = anomaly_points(["10", "10", None, "10", "10", "10", "10", "10"])

    report = detect_sales_anomalies(
        points=points,
        thresholds=AnomalyThresholds(),
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 8),
    )

    assert report.observed_days == 7
    assert report.missing_days == 1
    assert report.gaps[0].start == date(2026, 11, 3)
    # 缺失日不会被当成 0 参与计算，也不会被判为下跌异常。
    assert all(item.date != date(2026, 11, 3) for item in report.anomalies)


def test_detect_anomalies_rejects_duplicate_dates() -> None:
    points = anomaly_points(["10", "10"])
    points.append(day_point(date(2026, 11, 1), "11"))

    with pytest.raises(ComputationError, match="duplicate"):
        detect_sales_anomalies(
            points=points,
            thresholds=AnomalyThresholds(min_points=3),
            date_from=date(2026, 11, 1),
            date_to=date(2026, 11, 2),
        )


def test_detect_anomalies_rejects_mixed_currencies() -> None:
    points = anomaly_points(["10", "10"])
    points.append(day_point(date(2026, 11, 3), "10", currency="USD"))

    with pytest.raises(ComputationError, match="currenc"):
        detect_sales_anomalies(
            points=points,
            thresholds=AnomalyThresholds(min_points=3),
            date_from=date(2026, 11, 1),
            date_to=date(2026, 11, 3),
        )


def test_detect_anomalies_rejects_points_outside_range() -> None:
    with pytest.raises(ComputationError, match="outside"):
        detect_sales_anomalies(
            points=anomaly_points(["10"]),
            thresholds=AnomalyThresholds(min_points=3),
            date_from=date(2026, 11, 2),
            date_to=date(2026, 11, 5),
        )


# --- 证据包 -----------------------------------------------------------------


def sample_sales_change():
    return calculate_sales_change(
        base=sales_period(),
        current=sales_period(revenue=Decimal("1200.00"), units_sold=90, order_count=40),
    )


def sample_price_gap():
    return calculate_price_gap(
        product_id=PRODUCT_ID,
        own_price=Decimal("100.00"),
        own_currency="CNY",
        competitors=[
            price_point("00000000-0000-0000-0000-000000000001", "80.00"),
            price_point("00000000-0000-0000-0000-000000000002", None),
        ],
    )


def sample_anomaly_report():
    points = [
        day_point(date(2026, 11, 1), "10"),
        day_point(date(2026, 11, 2), "10"),
        day_point(date(2026, 11, 5), "10"),
        day_point(date(2026, 11, 6), "10"),
        day_point(date(2026, 11, 7), "10"),
        day_point(date(2026, 11, 8), "10"),
        day_point(date(2026, 11, 9), "50"),
        day_point(date(2026, 11, 10), "10"),
    ]
    return detect_sales_anomalies(
        points=points,
        thresholds=AnomalyThresholds(),
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 10),
    )


def test_build_evidence_bundle_is_traceable_and_serializable() -> None:
    sales_change = sample_sales_change()
    conversion = calculate_conversion_change(
        base=sales_period(visits=1000, order_count=50),
        current=sales_period(visits=800, order_count=48),
    )
    price_gap = sample_price_gap()
    anomalies = sample_anomaly_report()

    bundle = build_evidence_bundle(
        product_id=PRODUCT_ID,
        period=PERIOD,
        sales_change=sales_change,
        conversion_change=conversion,
        price_gap=price_gap,
        anomaly_report=anomalies,
        extra_limitations=("本报告只包含当前账号的数据",),
    )

    items = {item.id: item for item in bundle.items}
    revenue_rate = items["sales.revenue_change_rate"]
    assert revenue_rate.value == Decimal("0.2000")
    assert revenue_rate.unit == "ratio"
    assert revenue_rate.currency is None
    assert revenue_rate.source.kind == "sales_orders"
    assert revenue_rate.status == "available"
    assert revenue_rate.period.start == PERIOD.start

    price_item = items["price_gap.1"]
    assert price_item.status == "available"
    assert price_item.source.kind == "competitor_snapshot"
    assert price_item.source.snapshot_id == uuid.UUID(
        "00000000-0000-0000-0000-000000000001"
    )
    assert price_item.collected_at is not None
    assert price_item.unit == "money"
    assert price_item.currency == "CNY"

    missing_price = items["price_gap.2"]
    assert missing_price.status == "unavailable"
    assert missing_price.value is None
    assert missing_price.source is None
    assert missing_price.limitations

    anomaly_item = items["anomaly.1"]
    assert anomaly_item.status == "partial"
    assert anomaly_item.coverage == Decimal("0.8000")
    assert anomaly_item.value == Decimal("50")
    assert anomaly_item.limitations

    assert "本报告只包含当前账号的数据" in bundle.limitations
    assert any("candidate" in item.lower() for item in bundle.limitations)

    # 证据包必须能稳定序列化并原样反序列化，供后续报告引用和复算。
    encoded = bundle.model_dump_json()
    assert EvidenceBundle.model_validate_json(encoded) == bundle


def test_build_evidence_bundle_marks_missing_metrics_unavailable() -> None:
    sales_change = calculate_sales_change(
        base=sales_period(revenue=None),
        current=sales_period(revenue=Decimal("1200.00")),
    )

    bundle = build_evidence_bundle(
        product_id=PRODUCT_ID,
        period=PERIOD,
        sales_change=sales_change,
    )

    items = {item.id: item for item in bundle.items}
    assert items["sales.revenue_absolute_change"].status == "unavailable"
    assert items["sales.revenue_change_rate"].status == "unavailable"
    assert items["sales.units_change_rate"].status == "available"
    # 不可用证据不携带数值，也不伪造来源。
    assert items["sales.revenue_change_rate"].value is None
    assert items["sales.revenue_change_rate"].source is None


def test_build_evidence_bundle_requires_at_least_one_input() -> None:
    bundle = build_evidence_bundle(product_id=PRODUCT_ID, period=PERIOD)

    assert bundle.items == ()
    assert bundle.claims == ()
    assert bundle.limitations


def test_calculations_are_deterministic() -> None:
    """同样输入重复计算结果完全一致，保证关键数字可复算。"""
    first = calculate_sales_change(base=sales_period(), current=sales_period())
    second = calculate_sales_change(base=sales_period(), current=sales_period())

    assert first == second


# --- 表驱动边界补充 ---------------------------------------------------------


@pytest.mark.parametrize(
    ("base_revenue", "current_revenue", "expected_rate"),
    [
        ("100.00", "150.00", "0.5000"),  # 正常增长
        ("100.00", "50.00", "-0.5000"),  # 正常下跌
        ("100.00", "100.00", "0.0000"),  # 持平
        ("0.50", "0.75", "0.5000"),  # 小额金额仍保留 4 位
    ],
)
def test_sales_change_rate_matches_manual_calculation(
    base_revenue: str, current_revenue: str, expected_rate: str
) -> None:
    """与人工计算对照：变化率始终等于 (current - base) / base。"""
    result = calculate_sales_change(
        base=sales_period(revenue=Decimal(base_revenue)),
        current=sales_period(revenue=Decimal(current_revenue)),
    )

    assert result.revenue_change.rate == Decimal(expected_rate)
    # 关键数字必须能按输出字段独立复算。
    manual = (Decimal(current_revenue) - Decimal(base_revenue)) / Decimal(base_revenue)
    assert result.revenue_change.rate == manual.quantize(Decimal("0.0001"))


def test_detect_anomalies_flags_drop_direction() -> None:
    points = anomaly_points(["50", "12", "11", "13", "12", "11", "12", "0"])

    report = detect_sales_anomalies(
        points=points,
        thresholds=AnomalyThresholds(min_points=5),
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 8),
    )

    assert report.status == "computed"
    assert [item.direction for item in report.anomalies] == ["spike", "drop"]
    # 异常解释必须包含阈值和数据覆盖情况。
    assert any("threshold" in item.lower() for item in report.limitations)
    assert report.coverage == Decimal("1.0000")


def test_detect_anomalies_rejects_oversized_window() -> None:
    with pytest.raises(ComputationError, match="exceed"):
        detect_sales_anomalies(
            points=anomaly_points(["10"] * 3),
            thresholds=AnomalyThresholds(),
            date_from=date(2025, 1, 1),
            date_to=date(2026, 1, 2),
        )


def test_price_gap_without_competitors_is_not_computable() -> None:
    result = calculate_price_gap(
        product_id=PRODUCT_ID,
        own_price=Decimal("100.00"),
        own_currency="CNY",
        competitors=[],
    )

    assert result.status == "not_computable"
    assert result.items == ()
    assert result.summary.computed_count == 0
    assert any("no competitor" in item.lower() for item in result.limitations)


def test_conversion_change_missing_orders_is_not_computable() -> None:
    result = calculate_conversion_change(
        base=sales_period(visits=1000, order_count=None),
        current=sales_period(visits=800, order_count=48),
    )

    assert result.status == "not_computable"
    assert result.reason == "missing_orders"
    # 基期缺订单数时整体不可比，但对比期自身的转化率仍如实给出。
    assert result.base_rate is None
    assert result.current_rate == Decimal("0.0600")
    assert result.rate is None


def test_sales_change_supports_store_level_aggregation() -> None:
    """店铺级对比：product_id=None 表示当前租户全部商品，不能与单商品混算。"""
    base = sales_period(product_id=None)
    current = sales_period(product_id=None, revenue=Decimal("1200.00"))

    result = calculate_sales_change(base=base, current=current)

    assert result.product_id is None
    assert result.status == "computed"
    assert result.revenue_change.rate == Decimal("0.2000")

    # 店铺级与单商品维度不一致时拒绝比较，避免把不同口径混在一起。
    with pytest.raises(ComputationError):
        calculate_sales_change(base=base, current=sales_period())
