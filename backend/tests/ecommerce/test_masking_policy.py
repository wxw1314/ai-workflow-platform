"""脱敏策略纯函数测试：价格指数、固定基数指数与各档位边界。"""

from decimal import Decimal

from app.domains.analysis import masking_policy as p


def test_price_and_scale_index():
    assert p.price_index(Decimal("88")) == "100.00"
    assert p.price_index(None) is None
    assert p.scale_index(Decimal("2000"), p.GMV_INDEX_BASE) == "200.00"
    assert p.scale_index(None, p.GMV_INDEX_BASE) is None


def test_change_tier_boundaries():
    assert p.change_tier(None) == "unknown"
    assert p.change_tier(Decimal("0")) == "base_zero"
    assert p.change_tier(Decimal("-0.20")) == "drop_over_20"
    assert p.change_tier(Decimal("-0.05")) == "drop_5_to_20"
    assert p.change_tier(Decimal("0.049")) == "flat"
    assert p.change_tier(Decimal("0.20")) == "rise_over_20"


def test_refund_margin_inventory_discount_tiers():
    assert p.refund_tier(None) == "unknown"
    assert p.refund_tier(Decimal("0")) == "none"
    assert p.refund_tier(Decimal("0.05")) == "medium"
    assert p.refund_tier(Decimal("0.10")) == "high"
    assert p.trend_tier(Decimal("0.10"), None) == "unknown"
    assert p.trend_tier(Decimal("0.105"), Decimal("0.10")) == "flat"
    assert p.margin_tier(Decimal("-0.01")) == "negative"
    assert p.margin_tier(Decimal("0.35")) == "healthy"
    assert p.inventory_health_tier(None, stock=None) == "unknown"
    assert p.inventory_health_tier(Decimal("2"), stock=0) == "out_of_stock"
    assert p.inventory_health_tier(None, stock=5) == "unknown"
    assert p.inventory_health_tier(Decimal("2"), stock=5) == "critical"
    assert p.inventory_health_tier(Decimal("5"), stock=5) == "low"
    assert p.inventory_health_tier(Decimal("10"), stock=5) == "healthy"
    assert p.inventory_health_tier(Decimal("40"), stock=5) == "overstock"
    assert p.discount_tier(None) == "unknown"
    assert p.discount_tier(Decimal("0.05")) == "light"
    assert p.discount_tier(Decimal("0.35")) == "deep"
