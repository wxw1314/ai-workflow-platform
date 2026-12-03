# EC-014 促销口径纯函数测试：区间重叠、状态派生、折扣异常、叠加标记、窗口校验。

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.domains.sales.promotion_service import (
    MAX_RANGE_DAYS,
    PromotionRangeError,
    derive_time_state,
    discount_warnings,
    find_overlaps,
    status_warnings,
    validate_window,
    windows_overlap,
)
from app.models_ecommerce import PromotionDiscountType, PromotionStatus

T0 = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
H = timedelta(hours=1)


def test_overlap_is_half_open() -> None:
    # 恰好首尾相接不算重叠
    assert not windows_overlap(T0, T0 + 2 * H, T0 + 2 * H, T0 + 3 * H)
    assert not windows_overlap(T0 + 2 * H, T0 + 3 * H, T0, T0 + 2 * H)
    assert windows_overlap(T0, T0 + 2 * H, T0 + H, T0 + 3 * H)
    assert windows_overlap(T0, T0 + 5 * H, T0 + H, T0 + 2 * H)


def test_overlap_open_ended() -> None:
    assert windows_overlap(T0, None, T0 + 5 * H, T0 + 6 * H)
    assert windows_overlap(T0 + 5 * H, T0 + 6 * H, T0, None)
    assert not windows_overlap(T0 + 5 * H, None, T0, T0 + 5 * H)
    assert windows_overlap(T0, None, T0 + H, None)


def test_derive_time_state_boundaries() -> None:
    start, end = T0, T0 + 2 * H
    assert derive_time_state(start, end, start - timedelta(seconds=1)) == 'upcoming'
    assert derive_time_state(start, end, start) == 'running'
    assert derive_time_state(start, end, end - timedelta(seconds=1)) == 'running'
    assert derive_time_state(start, end, end) == 'expired'
    assert derive_time_state(start, None, T0 + timedelta(days=3650)) == 'running'


@pytest.mark.parametrize(
    ('status', 'state', 'warns'),
    [
        (PromotionStatus.active, 'running', False),
        (PromotionStatus.active, 'expired', True),
        (PromotionStatus.active, 'upcoming', True),
        (PromotionStatus.scheduled, 'upcoming', False),
        (PromotionStatus.scheduled, 'running', True),
        (PromotionStatus.scheduled, 'expired', True),
        (PromotionStatus.ended, 'expired', False),
        (PromotionStatus.ended, 'running', True),
        (PromotionStatus.ended, 'upcoming', True),
        (PromotionStatus.draft, 'running', False),
        (PromotionStatus.cancelled, 'expired', False),
    ],
)
def test_status_warnings(status: PromotionStatus, state: str, warns: bool) -> None:
    assert bool(status_warnings(status, state)) is warns


@pytest.mark.parametrize(
    ('dtype', 'value', 'warns'),
    [
        (PromotionDiscountType.percent_off, '85.00', False),
        (PromotionDiscountType.percent_off, '100.00', False),
        (PromotionDiscountType.percent_off, '100.01', True),
        (PromotionDiscountType.percent_off, '0', True),
        (PromotionDiscountType.amount_off, '10.00', False),
        (PromotionDiscountType.amount_off, '0', True),
        (PromotionDiscountType.fixed_price, '99.90', False),
        (PromotionDiscountType.fixed_price, '0', True),
    ],
)
def test_discount_warnings(dtype: PromotionDiscountType, value: str, warns: bool) -> None:
    assert bool(discount_warnings(dtype, Decimal(value))) is warns


def test_find_overlaps_marks_peers_only() -> None:
    a, b, c = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)
    result = find_overlaps(
        [(a, T0, T0 + 2 * H), (b, T0 + H, T0 + 3 * H), (c, T0 + 3 * H, None)]
    )
    assert result == {a: [b], b: [a], c: []}


def test_find_overlaps_open_ended_overlaps_later_window() -> None:
    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    result = find_overlaps([(a, T0, None), (b, T0 + 10 * H, T0 + 11 * H)])
    assert result == {a: [b], b: [a]}


def test_validate_window_rules() -> None:
    validate_window(T0, T0 + timedelta(days=MAX_RANGE_DAYS))
    with pytest.raises(PromotionRangeError):
        validate_window(T0, T0 + timedelta(days=MAX_RANGE_DAYS, seconds=1))
    with pytest.raises(PromotionRangeError):
        validate_window(T0 + H, T0)
    with pytest.raises(PromotionRangeError):
        validate_window(T0, T0)
    with pytest.raises(PromotionRangeError):
        validate_window(datetime(2026, 11, 1), datetime(2026, 11, 2, tzinfo=UTC))
    with pytest.raises(PromotionRangeError):
        validate_window(T0, datetime(2026, 11, 2))
