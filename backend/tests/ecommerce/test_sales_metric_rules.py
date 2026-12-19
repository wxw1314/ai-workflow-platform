"""EC-011 销售统计口径规则测试（纯函数，不连库）。

口径：paid / shipped / completed 计入销售额；
pending_payment / cancelled / closed / refunded 不计入。
部分退款：订单状态不变，按退款件数比例折算明细净额。
"""

from decimal import Decimal

import pytest

from app.domains.sales.service import (
    SALES_COUNTED_STATUSES,
    is_sales_counted,
    net_line_amount,
)
from app.models_ecommerce import OrderStatus

COUNTED = {OrderStatus.paid, OrderStatus.shipped, OrderStatus.completed}
EXCLUDED = {
    OrderStatus.pending_payment,
    OrderStatus.cancelled,
    OrderStatus.closed,
    OrderStatus.refunded,
}


def test_counted_status_set_is_explicit() -> None:
    assert set(SALES_COUNTED_STATUSES) == COUNTED


@pytest.mark.parametrize('status', list(OrderStatus))
def test_every_status_has_defined_treatment(status: OrderStatus) -> None:
    # 枚举新增状态时，此用例会失败，提醒同步更新口径文档
    assert status in COUNTED | EXCLUDED
    assert is_sales_counted(status) is (status in COUNTED)


@pytest.mark.parametrize('status', sorted(EXCLUDED))
def test_excluded_statuses_not_counted(status: OrderStatus) -> None:
    assert is_sales_counted(status) is False


@pytest.mark.parametrize(
    ('line_amount', 'quantity', 'refund_quantity', 'expected'),
    [
        ('100.00', 3, None, '100.00'),
        ('100.00', 3, 0, '100.00'),
        ('100.00', 4, 1, '75.00'),
        ('100.00', 4, 4, '0.00'),
        ('10.00', 3, 1, '6.67'),
        ('0.00', 2, 1, '0.00'),
    ],
)
def test_net_line_amount(
    line_amount: str, quantity: int, refund_quantity: int | None, expected: str
) -> None:
    result = net_line_amount(Decimal(line_amount), quantity, refund_quantity)
    assert isinstance(result, Decimal)
    assert result == Decimal(expected)
    assert result.as_tuple().exponent == -2


def test_net_line_amount_rejects_refund_over_quantity() -> None:
    with pytest.raises(ValueError):
        net_line_amount(Decimal('10.00'), 2, 3)


def test_net_line_amount_rejects_non_positive_quantity() -> None:
    with pytest.raises(ValueError):
        net_line_amount(Decimal('10.00'), 0, None)
