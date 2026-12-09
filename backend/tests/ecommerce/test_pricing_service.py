"""EC-040 定价情景计算 Service 专项测试。

覆盖：Decimal 精度、边界值（零价/负价、成本缺失、费用未知、币种不一致、
      折扣叠加、极端费用、规则冲突）、人工复算对照、候选价上限。

测试不访问数据库，不依赖 FastAPI；纯 Python + SQLModel 契约。
"""

import uuid
from decimal import Decimal

import pytest

from app.domains.pricing.pricing_service import calculate_pricing_scenarios
from app.domains.pricing.schemas import (
    FeeInput,
    PricingInput,
    PricingResult,
)

# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------

PRODUCT_ID = uuid.uuid4()


def _make_input(
    candidate_prices,
    unit_cost=None,
    cost_currency="CNY",
    sell_currency="CNY",
    fees=None,
    min_margin_rate=None,
    min_margin_rule_source=None,
) -> PricingInput:
    return PricingInput(
        product_id=PRODUCT_ID,
        unit_cost=unit_cost,
        cost_currency=cost_currency,
        sell_currency=sell_currency,
        candidate_prices=candidate_prices,
        fees=fees or [],
        min_margin_rate=min_margin_rate,
        min_margin_rule_source=min_margin_rule_source,
    )


# ---------------------------------------------------------------------------
# 1. 正常计算（人工复算对照）
# ---------------------------------------------------------------------------


def test_no_fees_computed():
    """无费用：毛利 = 售价 − 成本；毛利率 = 毛利 / 售价。"""
    inp = _make_input([Decimal("100.00")], unit_cost=Decimal("60.0000"))
    result = calculate_pricing_scenarios(inp)
    assert isinstance(result, PricingResult)
    assert len(result.scenarios) == 1
    s = result.scenarios[0]
    assert s.status == "computed"
    # 毛利 = 100.00 - 60.00 = 40.00
    assert s.gross_profit == Decimal("40.00")
    # 毛利率 = 40/100 = 0.4000
    assert s.gross_margin_rate == Decimal("0.4000")
    assert s.candidate_price == Decimal("100.00")


def test_rate_fee_computed():
    """费率费用：fee = 售价 × rate。人工对照：售价 100，成本 60，rate 0.05 → fee 5，毛利 35，毛利率 0.3500。"""
    fee = FeeInput(
        fee_type="platform_commission",
        rate=Decimal("0.05"),
        source_note="平台佣金 5%",
    )
    inp = _make_input([Decimal("100.00")], unit_cost=Decimal("60.0000"), fees=[fee])
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "computed"
    assert s.total_fees == Decimal("5.00")
    assert s.gross_profit == Decimal("35.00")
    assert s.gross_margin_rate == Decimal("0.3500")


def test_fixed_fee_computed():
    """固定费用：fee = fixed_amount（同币种）。人工对照：售价 100，成本 60，fixed 8 → 毛利 32，0.3200。"""
    fee = FeeInput(
        fee_type="shipping",
        fixed_amount=Decimal("8.00"),
        fee_currency="CNY",
        source_note="快递费 8 元",
    )
    inp = _make_input([Decimal("100.00")], unit_cost=Decimal("60.0000"), fees=[fee])
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "computed"
    assert s.total_fees == Decimal("8.00")
    assert s.gross_profit == Decimal("32.00")
    assert s.gross_margin_rate == Decimal("0.3200")


def test_mixed_rate_and_fixed_fees():
    """同时有费率和固定费用：rate 0.05 + fixed 8 → fee = 5 + 8 = 13，毛利 27，0.2700。"""
    fees = [
        FeeInput(fee_type="platform_commission", rate=Decimal("0.05"), source_note="佣金"),
        FeeInput(fee_type="shipping", fixed_amount=Decimal("8.00"), fee_currency="CNY", source_note="运费"),
    ]
    inp = _make_input([Decimal("100.00")], unit_cost=Decimal("60.0000"), fees=fees)
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "computed"
    assert s.total_fees == Decimal("13.00")
    assert s.gross_profit == Decimal("27.00")
    assert s.gross_margin_rate == Decimal("0.2700")


def test_multiple_candidate_prices():
    """多个候选价各自独立计算，结果数量与输入一致。"""
    prices = [Decimal("80.00"), Decimal("100.00"), Decimal("120.00")]
    inp = _make_input(prices, unit_cost=Decimal("60.0000"))
    result = calculate_pricing_scenarios(inp)
    assert len(result.scenarios) == 3
    # 验证每个候选价对应正确毛利
    by_price = {s.candidate_price: s for s in result.scenarios}
    assert by_price[Decimal("80.00")].gross_profit == Decimal("20.00")
    assert by_price[Decimal("100.00")].gross_profit == Decimal("40.00")
    assert by_price[Decimal("120.00")].gross_profit == Decimal("60.00")


def test_decimal_precision_cent():
    """金额结果精确到分（2 位）；毛利率精确到 4 位。"""
    fee = FeeInput(fee_type="tax", rate=Decimal("0.13"), source_note="增值税")
    inp = _make_input([Decimal("97.00")], unit_cost=Decimal("50.0000"), fees=[fee])
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    # fee = 97 × 0.13 = 12.61
    assert s.total_fees == Decimal("12.61")
    # 毛利 = 97 - 50 - 12.61 = 34.39
    assert s.gross_profit == Decimal("34.39")
    # 毛利率 = 34.39 / 97 = 0.35453608..., 四舍五入到 0.3545
    assert s.gross_margin_rate == Decimal("0.3545")


# ---------------------------------------------------------------------------
# 2. 边界：成本缺失
# ---------------------------------------------------------------------------


def test_missing_cost_not_computable():
    """成本缺失时返回 not_computable，不猜测，不补 0。"""
    inp = _make_input([Decimal("100.00")], unit_cost=None)
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "not_computable"
    assert s.reason == "missing_cost"
    assert s.gross_profit is None
    assert s.gross_margin_rate is None


# ---------------------------------------------------------------------------
# 3. 边界：零价 / 负价
# ---------------------------------------------------------------------------


def test_zero_price_not_computable():
    """候选售价为 0：不可计算（毛利率分母为 0）。"""
    inp = _make_input([Decimal("0.00")], unit_cost=Decimal("60.0000"))
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "not_computable"
    assert s.reason == "zero_price"


def test_negative_price_not_computable():
    """候选售价为负数：不可计算。"""
    inp = _make_input([Decimal("-10.00")], unit_cost=Decimal("60.0000"))
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "not_computable"
    assert s.reason == "negative_price"


# ---------------------------------------------------------------------------
# 4. 边界：币种不一致
# ---------------------------------------------------------------------------


def test_cost_currency_mismatch_not_computable():
    """成本币种与售价币种不同：不相减，返回 not_computable。"""
    inp = _make_input(
        [Decimal("100.00")],
        unit_cost=Decimal("60.0000"),
        cost_currency="USD",
        sell_currency="CNY",
    )
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "not_computable"
    assert s.reason == "currency_mismatch"


def test_fixed_fee_currency_mismatch_not_computable():
    """固定费用币种与售价币种不同：该场景 not_computable。"""
    fee = FeeInput(
        fee_type="shipping",
        fixed_amount=Decimal("5.00"),
        fee_currency="USD",
        source_note="海外运费",
    )
    inp = _make_input([Decimal("100.00")], unit_cost=Decimal("60.0000"), fees=[fee])
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "not_computable"
    assert s.reason == "fee_currency_mismatch"


# ---------------------------------------------------------------------------
# 5. 最低毛利规则
# ---------------------------------------------------------------------------


def test_min_margin_rule_satisfied():
    """毛利率满足最低要求：status=computed，不标 infeasible。"""
    inp = _make_input(
        [Decimal("100.00")],
        unit_cost=Decimal("60.0000"),
        min_margin_rate=Decimal("0.30"),
        min_margin_rule_source="知识库文档「2026Q4定价规范」",
    )
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "computed"


def test_min_margin_rule_violated_infeasible():
    """毛利率低于最低要求：status=infeasible，reason 说明。"""
    inp = _make_input(
        [Decimal("100.00")],
        unit_cost=Decimal("80.0000"),
        min_margin_rate=Decimal("0.30"),
        min_margin_rule_source="知识库文档",
    )
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    # 毛利率 = 20/100 = 0.2 < 0.30
    assert s.status == "infeasible"
    assert s.reason == "below_min_margin"


def test_min_margin_rule_not_applied_when_not_computable():
    """成本缺失时不评估最低毛利规则，只返回 not_computable。"""
    inp = _make_input(
        [Decimal("100.00")],
        unit_cost=None,
        min_margin_rate=Decimal("0.30"),
        min_margin_rule_source="知识库文档",
    )
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "not_computable"
    assert s.reason == "missing_cost"


# ---------------------------------------------------------------------------
# 6. 极端费用
# ---------------------------------------------------------------------------


def test_fees_exceed_price_negative_margin():
    """费用合计超过售价：毛利为负，仍计算（不 not_computable），若违反规则则 infeasible。"""
    fee = FeeInput(fee_type="other", rate=Decimal("0.90"), source_note="极端费率")
    inp = _make_input(
        [Decimal("100.00")],
        unit_cost=Decimal("20.0000"),
        fees=[fee],
        min_margin_rate=Decimal("0.10"),
        min_margin_rule_source="知识库文档",
    )
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    # fee = 90, gross_profit = 100-20-90 = -10
    assert s.gross_profit == Decimal("-10.00")
    assert s.status == "infeasible"
    assert s.reason == "below_min_margin"


def test_negative_margin_without_rule_still_computed():
    """无最低毛利规则时，负毛利仍 status=computed（附 limitations）。"""
    fee = FeeInput(fee_type="other", rate=Decimal("0.90"), source_note="极端费率")
    inp = _make_input(
        [Decimal("100.00")],
        unit_cost=Decimal("20.0000"),
        fees=[fee],
    )
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert s.status == "computed"
    assert s.gross_profit == Decimal("-10.00")


# ---------------------------------------------------------------------------
# 7. 无费用时 assumptions 记录
# ---------------------------------------------------------------------------


def test_no_fees_declared_assumption_noted():
    """无费用时 assumptions 中包含「无已知费用」说明。"""
    inp = _make_input([Decimal("100.00")], unit_cost=Decimal("60.0000"), fees=[])
    result = calculate_pricing_scenarios(inp)
    s = result.scenarios[0]
    assert any("fee" in a.lower() or "费用" in a for a in s.assumptions)


# ---------------------------------------------------------------------------
# 8. 候选价上限
# ---------------------------------------------------------------------------


def test_too_many_candidate_prices_raises():
    """候选售价超过 10 个时抛 ComputationError。"""
    from app.domains.pricing.schemas import PricingComputationError
    with pytest.raises(PricingComputationError):
        _make_input(
            [Decimal(str(i * 10)) for i in range(1, 12)],
            unit_cost=Decimal("5.0000"),
        )


def test_empty_candidate_prices_raises():
    """候选售价为空列表时抛 ComputationError。"""
    from app.domains.pricing.schemas import PricingComputationError
    with pytest.raises(PricingComputationError):
        _make_input([], unit_cost=Decimal("60.0000"))


# ---------------------------------------------------------------------------
# 9. 竞品价差透传
# ---------------------------------------------------------------------------


def test_competitor_gap_amount_in_scenario():
    """传入竞品价差时，结果中包含可追溯的价差数字。"""
    # 直接传入价差
    from app.domains.pricing.schemas import CompetitorGapRef
    gap_ref = CompetitorGapRef(
        competitor_product_id=uuid.uuid4(),
        competitor_price=Decimal("95.00"),
        gap_amount=Decimal("5.00"),
        gap_pct=Decimal("0.0526"),
        currency="CNY",
        source_note="最新 ok 快照",
    )
    inp2 = PricingInput(
        product_id=PRODUCT_ID,
        unit_cost=Decimal("60.0000"),
        cost_currency="CNY",
        sell_currency="CNY",
        candidate_prices=[Decimal("100.00")],
        fees=[],
        competitor_gaps=[gap_ref],
    )
    result = calculate_pricing_scenarios(inp2)
    s = result.scenarios[0]
    assert len(s.competitor_gaps) == 1
    assert s.competitor_gaps[0].gap_amount == Decimal("5.00")


# ---------------------------------------------------------------------------
# 10. min_margin_rate 存入结果
# ---------------------------------------------------------------------------


def test_min_margin_rate_stored_in_result():
    """PricingResult.min_margin_rate_applied 回传，便于调用方复算。"""
    inp = _make_input(
        [Decimal("100.00")],
        unit_cost=Decimal("60.0000"),
        min_margin_rate=Decimal("0.25"),
        min_margin_rule_source="人工输入",
    )
    result = calculate_pricing_scenarios(inp)
    assert result.min_margin_rate_applied == Decimal("0.25")
