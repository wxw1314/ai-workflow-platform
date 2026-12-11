"""EC-040 定价情景计算 Service。

职责：
- 对每个候选售价计算毛利额、毛利率，并应用最低毛利规则。
- 只消费调用方传入的快照数据（成本、费用、竞品价差），不访问数据库、不访问网络。
- 缺失数据不视为 0；基期为 0 不输出无穷大；负毛利可计算但应声明。
- 所有口径和假设随结果返回，保证关键数字稳定可复算。

本模块不依赖 FastAPI，也不依赖 Agent；API、Agent Tools 和单元测试可直接复用。
"""

from decimal import ROUND_HALF_UP, Decimal

from app.domains.pricing.schemas import (
    CompetitorGapRef,
    FeeInput,
    PricingInput,
    PricingResult,
    PricingScenario,
)

# --- 计算精度 ---------------------------------------------------------------
# 金额保留到分（2 位小数），毛利率保留 4 位小数；全部四舍五入。
CENT = Decimal("0.01")
RATE = Decimal("0.0001")

# --- 口径常量 ---------------------------------------------------------------
COST_DEFINITION = (
    "unit cost from product_costs effective version at calculation time; "
    "does not include platform fees, tax, or shipping unless provided as FeeInput"
)
GROSS_PROFIT_DEFINITION = (
    "gross profit = candidate price − unit cost − total fees; "
    "gross margin rate = gross profit / candidate price"
)
NO_FEE_ASSUMPTION = (
    "no fee items provided; total fees assumed zero — "
    "verify platform commission, tax, and shipping before use"
)
NEGATIVE_MARGIN_NOTE = (
    "gross profit is negative; selling at this price recovers less than cost + fees"
)


def _amount(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _rate(value: Decimal) -> Decimal:
    return value.quantize(RATE, rounding=ROUND_HALF_UP)


def _compute_total_fees(
    candidate_price: Decimal,
    fees: list[FeeInput],
    sell_currency: str,
) -> tuple[Decimal, str | None]:
    """计算费用合计。

    返回 (total_fees, error_reason)。
    - 费率费用 = candidate_price × rate。
    - 固定费用 = fixed_amount（需与售价同币种）。
    - 任意固定费用币种不一致 → error_reason='fee_currency_mismatch'。
    """
    total = Decimal("0")
    for fee in fees:
        if fee.rate is not None:
            total += candidate_price * fee.rate
        if fee.fixed_amount is not None:
            if fee.fee_currency != sell_currency:
                return Decimal("0"), "fee_currency_mismatch"
            total += fee.fixed_amount
    return _amount(total), None


def _fee_caliber(fees: list[FeeInput]) -> list[str]:
    """收集每条费用的 source_note，作为口径说明透传。"""
    return [f"{fee.fee_type}: {fee.source_note}" for fee in fees]


def _compute_scenario(
    candidate_price: Decimal,
    sell_currency: str,
    unit_cost: Decimal | None,
    cost_currency: str,
    fees: list[FeeInput],
    competitor_gaps: list[CompetitorGapRef],
    min_margin_rate: Decimal | None,
    min_margin_rule_source: str | None,  # noqa: ARG001 — 透传至 PricingResult，此层不使用
) -> PricingScenario:
    """计算单个候选售价的情景结果。"""
    base_limitations = [GROSS_PROFIT_DEFINITION]
    assumptions: list[str] = []

    # 负价已由 PricingInput validator 拦截；此处保留防御
    if candidate_price < 0:
        return PricingScenario(
            candidate_price=_amount(candidate_price),
            status="not_computable",
            reason="negative_price",
            competitor_gaps=tuple(competitor_gaps),
            limitations=tuple(base_limitations),
        )

    if candidate_price == 0:
        return PricingScenario(
            candidate_price=_amount(candidate_price),
            status="not_computable",
            reason="zero_price",
            competitor_gaps=tuple(competitor_gaps),
            limitations=tuple(base_limitations),
        )

    if unit_cost is None:
        return PricingScenario(
            candidate_price=_amount(candidate_price),
            status="not_computable",
            reason="missing_cost",
            competitor_gaps=tuple(competitor_gaps),
            limitations=tuple(base_limitations),
        )

    if cost_currency != sell_currency:
        base_limitations.append(
            f"cost currency ({cost_currency}) differs from sell currency "
            f"({sell_currency}); no conversion rule defined"
        )
        return PricingScenario(
            candidate_price=_amount(candidate_price),
            status="not_computable",
            reason="currency_mismatch",
            competitor_gaps=tuple(competitor_gaps),
            limitations=tuple(base_limitations),
        )

    # 费用计算
    total_fees, fee_error = _compute_total_fees(candidate_price, fees, sell_currency)
    if fee_error:
        base_limitations.append(
            "one or more fixed fee currencies differ from sell currency; "
            "no conversion rule defined"
        )
        return PricingScenario(
            candidate_price=_amount(candidate_price),
            status="not_computable",
            reason=fee_error,
            competitor_gaps=tuple(competitor_gaps),
            limitations=tuple(base_limitations),
        )

    if not fees:
        assumptions.append(NO_FEE_ASSUMPTION)

    # 核心计算
    gross_profit = _amount(candidate_price - unit_cost - total_fees)
    gross_margin_rate = _rate(gross_profit / candidate_price)

    if gross_profit < 0:
        base_limitations.append(NEGATIVE_MARGIN_NOTE)

    # 最低毛利规则
    if min_margin_rate is not None:
        if gross_margin_rate < min_margin_rate:
            return PricingScenario(
                candidate_price=_amount(candidate_price),
                status="infeasible",
                reason="below_min_margin",
                total_fees=total_fees,
                gross_profit=gross_profit,
                gross_margin_rate=gross_margin_rate,
                competitor_gaps=tuple(competitor_gaps),
                assumptions=tuple(assumptions),
                limitations=tuple(base_limitations),
            )

    return PricingScenario(
        candidate_price=_amount(candidate_price),
        status="computed",
        total_fees=total_fees,
        gross_profit=gross_profit,
        gross_margin_rate=gross_margin_rate,
        competitor_gaps=tuple(competitor_gaps),
        assumptions=tuple(assumptions),
        limitations=tuple(base_limitations),
    )


def calculate_pricing_scenarios(inp: PricingInput) -> PricingResult:
    """计算全部候选售价的定价情景，返回结构化结果。

    - 每个候选价独立计算，互不影响。
    - 竞品价差透传到每个情景结果，不重新计算。
    - 口径说明和假设随结果返回，不依赖调用方记忆。
    """
    scenarios: list[PricingScenario] = []
    for price in inp.candidate_prices:
        s = _compute_scenario(
            candidate_price=price,
            sell_currency=inp.sell_currency,
            unit_cost=inp.unit_cost,
            cost_currency=inp.cost_currency,
            fees=list(inp.fees),
            competitor_gaps=list(inp.competitor_gaps),
            min_margin_rate=inp.min_margin_rate,
            min_margin_rule_source=inp.min_margin_rule_source,
        )
        scenarios.append(s)

    fee_caliber = _fee_caliber(list(inp.fees))
    limitations = [COST_DEFINITION]

    return PricingResult(
        product_id=inp.product_id,
        currency=inp.sell_currency,
        unit_cost=inp.unit_cost,
        scenarios=tuple(scenarios),
        min_margin_rate_applied=inp.min_margin_rate,
        min_margin_rule_source=inp.min_margin_rule_source,
        fee_caliber=tuple(fee_caliber),
        limitations=tuple(limitations),
    )
