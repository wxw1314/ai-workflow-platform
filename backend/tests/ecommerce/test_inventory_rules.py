"""EC-013 库存口径纯函数测试：采集延迟、未来时间、未知与 0、历史范围。"""

from datetime import UTC, datetime, timedelta

import pytest

from app.domains.sales.inventory_service import (
    DELAY_THRESHOLD,
    FUTURE_TOLERANCE,
    MAX_RANGE_DAYS,
    InventoryRangeError,
    classify_delay,
    is_future_observation,
    stock_status,
    validate_history_range,
)

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)


def test_threshold_constants() -> None:
    assert DELAY_THRESHOLD == timedelta(hours=24)
    assert FUTURE_TOLERANCE == timedelta(minutes=5)


def test_delay_exactly_at_threshold_is_on_time() -> None:
    seconds, status = classify_delay(T0, T0 + DELAY_THRESHOLD)
    assert (seconds, status) == (86400, 'on_time')


def test_delay_over_threshold_is_delayed() -> None:
    seconds, status = classify_delay(T0, T0 + DELAY_THRESHOLD + timedelta(seconds=1))
    assert (seconds, status) == (86401, 'delayed')


def test_delay_small_is_on_time() -> None:
    assert classify_delay(T0, T0 + timedelta(minutes=3)) == (180, 'on_time')


def test_delay_missing_collected_at_is_unknown_not_zero() -> None:
    assert classify_delay(T0, None) == (None, 'unknown')


def test_delay_collected_before_observed_is_not_delayed() -> None:
    seconds, status = classify_delay(T0, T0 - timedelta(seconds=30))
    assert status == 'on_time'
    assert seconds == -30


def test_delay_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        classify_delay(datetime(2026, 11, 1, 8, 0), T0)
    with pytest.raises(ValueError):
        classify_delay(T0, datetime(2026, 11, 1, 9, 0))


def test_future_observation_tolerance_boundary() -> None:
    assert is_future_observation(T0 + FUTURE_TOLERANCE, T0) is False
    assert is_future_observation(T0 + FUTURE_TOLERANCE + timedelta(seconds=1), T0) is True
    assert is_future_observation(T0 - timedelta(days=30), T0) is False


def test_future_observation_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        is_future_observation(datetime(2026, 11, 1, 8, 0), T0)


def test_stock_status_unknown_vs_zero() -> None:
    assert stock_status(None) == 'unknown'
    assert stock_status(0) == 'known'
    assert stock_status(25) == 'known'


def test_history_range_single_instant_window_ok() -> None:
    validate_history_range(T0, T0 + timedelta(seconds=1))


def test_history_range_upper_limit() -> None:
    validate_history_range(T0, T0 + timedelta(days=MAX_RANGE_DAYS))
    with pytest.raises(InventoryRangeError):
        validate_history_range(T0, T0 + timedelta(days=MAX_RANGE_DAYS, seconds=1))


def test_history_range_rejects_reversed_and_empty() -> None:
    with pytest.raises(InventoryRangeError):
        validate_history_range(T0 + timedelta(days=1), T0)
    with pytest.raises(InventoryRangeError):
        validate_history_range(T0, T0)


def test_history_range_rejects_naive_datetime() -> None:
    with pytest.raises(InventoryRangeError):
        validate_history_range(datetime(2026, 11, 1), T0)
