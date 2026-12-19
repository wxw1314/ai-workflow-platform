"""EC-012 日指标口径纯函数测试：业务日归属、NULL 汇总、日期范围。"""

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.core.config import settings
from app.domains.sales.metrics_service import (
    MAX_RANGE_DAYS,
    DateRangeError,
    business_date,
    sum_known,
    validate_range,
)

SH = 'Asia/Shanghai'


def test_business_date_shanghai_midnight_boundary() -> None:
    # UTC 15:59:59 = 上海 23:59:59（当日）；UTC 16:00:00 = 上海次日 00:00:00
    assert business_date(datetime(2026, 11, 1, 15, 59, 59, tzinfo=UTC), SH) == date(2026, 11, 1)
    assert business_date(datetime(2026, 11, 1, 16, 0, 0, tzinfo=UTC), SH) == date(2026, 11, 2)


def test_business_date_differs_between_utc_and_shop_timezone() -> None:
    ts = datetime(2026, 11, 1, 20, 0, tzinfo=UTC)
    assert business_date(ts, 'UTC') == date(2026, 11, 1)
    assert business_date(ts, SH) == date(2026, 11, 2)


def test_business_date_accepts_other_offset() -> None:
    ts = datetime(2026, 11, 2, 0, 30, tzinfo=timezone(timedelta(hours=8)))
    assert business_date(ts, SH) == date(2026, 11, 2)
    assert business_date(ts, 'UTC') == date(2026, 11, 1)


def test_business_date_defaults_to_shop_timezone() -> None:
    ts = datetime(2026, 11, 1, 16, 0, tzinfo=UTC)
    assert business_date(ts) == business_date(ts, settings.SHOP_TIMEZONE)


def test_business_date_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        business_date(datetime(2026, 11, 1, 12, 0), SH)


def test_sum_known_all_missing_is_none_not_zero() -> None:
    assert sum_known([]) == (None, 0)
    assert sum_known([None, None]) == (None, 0)


def test_sum_known_partial_missing_sums_known_only() -> None:
    assert sum_known([1, None, 3]) == (4, 2)


def test_sum_known_zero_is_a_known_value() -> None:
    assert sum_known([0, None]) == (0, 1)


def test_sum_known_decimal_keeps_negative_adjustment() -> None:
    total, known = sum_known([Decimal('10.50'), Decimal('-2.25'), None])
    assert total == Decimal('8.25')
    assert known == 2


def test_validate_range_single_day_is_one() -> None:
    assert validate_range(date(2026, 11, 1), date(2026, 11, 1)) == 1


def test_validate_range_inclusive_days_and_upper_limit() -> None:
    start = date(2026, 1, 1)
    assert validate_range(start, start + timedelta(days=MAX_RANGE_DAYS - 1)) == MAX_RANGE_DAYS
    with pytest.raises(DateRangeError):
        validate_range(start, start + timedelta(days=MAX_RANGE_DAYS))


def test_validate_range_rejects_reversed_dates() -> None:
    with pytest.raises(DateRangeError):
        validate_range(date(2026, 11, 2), date(2026, 11, 1))
