"""脱敏策略：指数基数与档位阈值（纯函数，无 IO）。

所有档位在缺数据时返回 `unknown`，不补 0。
"""

import re
from decimal import ROUND_HALF_UP, Decimal

SKU_ALIAS_PATTERN = re.compile(r"s_[0-9a-f]{8,32}")

PRICE_INDEX_BASE = Decimal("88")
GMV_INDEX_BASE = Decimal("1000")
ORDERS_INDEX_BASE = Decimal("100")
UNITS_INDEX_BASE = Decimal("100")
VISITS_INDEX_BASE = Decimal("1000")

_CENT = Decimal("0.01")


def _rate(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def price_index(value: Decimal | None) -> str | None:
    return scale_index(value, PRICE_INDEX_BASE)


def scale_index(value: Decimal | int | None, base: Decimal) -> str | None:
    if value is None:
        return None
    scaled = (Decimal(str(value)) / base * Decimal("100")).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    return str(scaled)


def change_tier(rate: Decimal | None) -> str:
    if rate is None:
        return "unknown"
    value = _rate(Decimal(str(rate)))
    if value == 0:
        return "base_zero"
    if value <= Decimal("-0.20"):
        return "drop_over_20"
    if value <= Decimal("-0.05"):
        return "drop_5_to_20"
    if value < Decimal("0.05"):
        return "flat"
    if value < Decimal("0.20"):
        return "rise_5_to_20"
    return "rise_over_20"


def refund_tier(rate: Decimal | None) -> str:
    if rate is None:
        return "unknown"
    value = Decimal(str(rate))
    if value <= 0:
        return "none"
    if value < Decimal("0.03"):
        return "low"
    if value <= Decimal("0.08"):
        return "medium"
    return "high"


def trend_tier(
    current: Decimal | None,
    previous: Decimal | None,
    *,
    flat_band: Decimal = Decimal("0.005"),
) -> str:
    if current is None or previous is None:
        return "unknown"
    diff = Decimal(str(current)) - Decimal(str(previous))
    if abs(diff) <= flat_band:
        return "flat"
    return "up" if diff > 0 else "down"


def margin_tier(cushion: Decimal | None) -> str:
    if cushion is None:
        return "unknown"
    value = Decimal(str(cushion))
    if value < 0:
        return "negative"
    if value < Decimal("0.10"):
        return "thin"
    if value < Decimal("0.30"):
        return "normal"
    return "healthy"


def inventory_health_tier(days_of_supply: Decimal | None, *, stock: int | None) -> str:
    if stock is None:
        return "unknown"
    if stock == 0:
        return "out_of_stock"
    if days_of_supply is None:
        return "unknown"
    days = Decimal(str(days_of_supply))
    if days < 3:
        return "critical"
    if days < 7:
        return "low"
    if days < 30:
        return "healthy"
    return "overstock"


def discount_tier(discount_pct: Decimal | None) -> str:
    if discount_pct is None:
        return "unknown"
    value = Decimal(str(discount_pct))
    if value <= 0:
        return "none"
    if value < Decimal("0.10"):
        return "light"
    if value < Decimal("0.30"):
        return "medium"
    return "deep"
