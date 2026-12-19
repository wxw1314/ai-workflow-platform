"""EC-015 销售统计口径规则测试（纯函数，不连库）。

口径：变化率计算、零除处理、区间重叠判断。
"""

from datetime import date
from decimal import Decimal

import pytest

from app.domains.sales.stats_service import _compute_change, _periods_overlap


@pytest.mark.parametrize(
    ("base", "current", "expected_status", "expected_value"),
    [
        (100, 150, "computed", Decimal("0.5000")),
        (100, 50, "computed", Decimal("-0.5000")),
        (100, 100, "computed", Decimal("0.0000")),
        (100, 0, "computed", Decimal("-1.0000")),
        (0, 100, "not_computable", None),
        (0, 0, "not_computable", None),
        (Decimal("50.00"), Decimal("75.00"), "computed", Decimal("0.5000")),
        (Decimal("50.00"), Decimal("25.00"), "computed", Decimal("-0.5000")),
    ],
)
def test_compute_change_rate(base, current, expected_status, expected_value) -> None:
    result = _compute_change(base, current)
    assert result.status == expected_status
    assert result.value == expected_value


def test_zero_base_returns_not_computable() -> None:
    result = _compute_change(0, 100)
    assert result.status == "not_computable"
    assert result.value is None


def test_negative_values_allowed() -> None:
    # 退款场景可能出现负值：从 -10 到 -5，变化率 = (-5-(-10))/-10 = -0.5
    result = _compute_change(-10, -5)
    assert result.status == "computed"
    assert result.value == Decimal("-0.5000")


@pytest.mark.parametrize(
    ("base_from", "base_to", "current_from", "current_to", "expected"),
    [
        # 无重叠
        (date(2026, 11, 1), date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 20), False),
        (date(2026, 11, 11), date(2026, 11, 20), date(2026, 11, 1), date(2026, 11, 10), False),
        # 首尾相接不算重叠
        (date(2026, 11, 1), date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 20), False),
        # 有重叠
        (date(2026, 11, 1), date(2026, 11, 10), date(2026, 11, 10), date(2026, 11, 20), True),
        (date(2026, 11, 1), date(2026, 11, 15), date(2026, 11, 10), date(2026, 11, 20), True),
        (date(2026, 11, 10), date(2026, 11, 20), date(2026, 11, 1), date(2026, 11, 15), True),
        # 完全包含
        (date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 10), date(2026, 11, 20), True),
        (date(2026, 11, 10), date(2026, 11, 20), date(2026, 11, 1), date(2026, 11, 30), True),
        # 完全一致
        (date(2026, 11, 1), date(2026, 11, 10), date(2026, 11, 1), date(2026, 11, 10), True),
    ],
)
def test_periods_overlap_detection(
    base_from: date, base_to: date, current_from: date, current_to: date, expected: bool
) -> None:
    assert _periods_overlap(base_from, base_to, current_from, current_to) == expected
