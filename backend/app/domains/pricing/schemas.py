"""EC-040 定价情景计算契约。

本模块只定义数据结构与校验，不访问数据库、不访问网络。
设计口径：
- 成本/费用输入全部来自调用方（cost_service 组装或人工输入），缺失值用 None 表达，绝不补 0。
- 计算不可行时返回 not_computable 和原因；违反最低毛利规则返回 infeasible 和原因。
- 帙种、费用口径（source_note）和假设随结果一起返回，保证关键数字可独立复算。
- 核心计算不交给 LLM；最低毛利规则来源必须显式标注。
"""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# 单次最多候选售价数；超出直接拒绝，不静默截断。
MAX_CANDIDATE_PRICES = 10
# 货币代码统一使用三位大写字母。
CURRENCY_PATTERN = r"^[A-Z]{3}$"
# 口径/假设文本上限。
MAX_NOTE_LENGTH = 500


class PricingComputationError(Exception):
    """输入不满足定价计算契约时抛出。

    继承 Exception 而非 ValueError，确保不被 Pydantic model_validator 包裹成
    ValidationError，调用方可直接 pytest.raises(PricingComputationError) 捕获。
    调用方应修正输入或如实报告数据不足，不得猜测、补 0 或吞掉异常。
    """

    def __init__(self, message: str, *, code: str = "invalid_input") -> None:
        super().__init__(message)
        self.code = code


class PricingModel(BaseModel):
    """定价计算契约基类：禁止契约外字段，冻结实例。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class FeeType(StrEnum):
    """费用类型；与 pricing_fee_configs.fee_type 的 CHECK 值一致。"""

    platform_commission = "platform_commission"
    tax = "tax"
    shipping = "shipping"
    other = "other"


class FeeInput(PricingModel):
    """单条费用配置快照（来自 pricing_fee_configs 或调用方显式提供）。

    rate 与 fixed_amount 至少一个非空：
    - rate：按售价的比例费用（如平台佣金率）。
    - fixed_amount：每单固定费用（如快递费）；fee_currency 必填且应与售价币种一致。
    source_note 必填：费用口径说明，随结果透传，保证可复算。
    """

    fee_type: FeeType
    rate: Decimal | None = Field(
        default=None, ge=0, le=1, max_digits=7, decimal_places=6
    )
    fixed_amount: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=2
    )
    fee_currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN)
    source_note: str = Field(max_length=MAX_NOTE_LENGTH)
    config_id: uuid.UUID | None = Field(
        default=None, description="落库配置 ID；人工输入时为 None"
    )

    @model_validator(mode="after")
    def check_amount(self) -> FeeInput:
        if self.rate is None and self.fixed_amount is None:
            raise ValueError("fee must carry a rate or a fixed_amount")
        if self.fixed_amount is not None and self.fee_currency is None:
            raise ValueError("fixed_amount requires fee_currency")
        return self


class CompetitorGapRef(PricingModel):
    """竞品价差引用（来自 EC-027 compute_price_gap 的结果快照）。

    只承载可追溯的数字和来源说明；定价计算不重新抓取竞品价。
    """

    competitor_product_id: uuid.UUID
    competitor_price: Decimal | None = Field(
        default=None, max_digits=12, decimal_places=2
    )
    gap_amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    gap_pct: Decimal | None = Field(default=None, max_digits=8, decimal_places=4)
    currency: str = Field(pattern=CURRENCY_PATTERN)
    source_note: str = Field(max_length=MAX_NOTE_LENGTH)
    snapshot_id: uuid.UUID | None = Field(default=None)


class PricingInput(PricingModel):
    """一次定价情景计算的输入。

    - unit_cost=None 表示成本缺失（无生效的 product_costs 版本）。
    - cost_currency 是成本币种；sell_currency 是售价/结果币种；不一致时不可计算。
    - candidate_prices：候选售价列表，1~MAX_CANDIDATE_PRICES 个，必须为正。
    - min_margin_rate + min_margin_rule_source：最低毛利率规则；
      rate 无下限约束时为 None，规则来源必填（「知识库文档…」/「人工输入」）。
    - 竞品价差通过 competitor_gaps 透传，不在此重新计算。
    """

    product_id: uuid.UUID
    unit_cost: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=4
    )
    cost_currency: str = Field(default="CNY", pattern=CURRENCY_PATTERN)
    sell_currency: str = Field(default="CNY", pattern=CURRENCY_PATTERN)
    candidate_prices: list[Decimal] = Field()
    fees: list[FeeInput] = Field(default_factory=list)
    competitor_gaps: list[CompetitorGapRef] = Field(default_factory=list)
    # 留一位整数，确保 0% 和 100% 边界与六位小数精度同时有效。
    min_margin_rate: Decimal | None = Field(
        default=None, ge=0, le=1, max_digits=7, decimal_places=6
    )
    min_margin_rule_source: str | None = Field(default=None, max_length=MAX_NOTE_LENGTH)

    @model_validator(mode="after")
    def check_prices(self) -> PricingInput:
        if not self.candidate_prices:
            raise PricingComputationError("candidate_prices must not be empty")
        if len(self.candidate_prices) > MAX_CANDIDATE_PRICES:
            raise PricingComputationError(
                f"too many candidate prices: {len(self.candidate_prices)} > "
                f"{MAX_CANDIDATE_PRICES}"
            )
        if self.min_margin_rate is not None and not self.min_margin_rule_source:
            raise PricingComputationError(
                "min_margin_rule_source is required when min_margin_rate is set"
            )
        return self


class PricingScenario(PricingModel):
    """单个候选售价的定价情景结果。

    status：
    - computed：数字齐全且（若有规则）满足最低毛利。
    - infeasible：数字可算，但违反最低毛利规则；reason=below_min_margin。
    - not_computable：成本/币种等缺失，无确定性结论；reason 见 schema。
    gross_profit / gross_margin_rate 在 not_computable 时为 None。
    """

    candidate_price: Decimal = Field(max_digits=12, decimal_places=2)
    status: Literal["computed", "infeasible", "not_computable"]
    reason: str | None = None
    # 派生结果可能超过单笔金额位数，例如多项费用叠加或小额售价出现大幅负毛利。
    total_fees: Decimal | None = Field(default=None, decimal_places=2)
    gross_profit: Decimal | None = Field(default=None, decimal_places=2)
    gross_margin_rate: Decimal | None = Field(default=None, decimal_places=4)
    competitor_gaps: tuple[CompetitorGapRef, ...] = ()
    assumptions: tuple[str, ...] = Field(default=(), max_length=20)
    limitations: tuple[str, ...] = Field(default=(), max_length=20)


class PricingResult(PricingModel):
    """一次定价情景计算的完整结果，含口径与限制说明。"""

    product_id: uuid.UUID
    currency: str = Field(pattern=CURRENCY_PATTERN)
    unit_cost: Decimal | None = Field(
        default=None, max_digits=12, decimal_places=4
    )
    scenarios: tuple[PricingScenario, ...]
    min_margin_rate_applied: Decimal | None = Field(
        default=None, max_digits=7, decimal_places=6
    )
    min_margin_rule_source: str | None = None
    fee_caliber: tuple[str, ...] = Field(default=(), max_length=20)
    limitations: tuple[str, ...] = Field(default=(), max_length=20)

    @model_validator(mode="after")
    def check_scenarios(self) -> PricingResult:
        if not self.scenarios:
            raise ValueError("pricing result must contain at least one scenario")
        return self


class PricingPreviewInput(PricingModel):
    """试算只接收价格和人工毛利底线，成本与费率由服务端读取。"""

    candidate_prices: list[
        Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    ] = Field(min_length=1, max_length=MAX_CANDIDATE_PRICES)
    min_margin_percent: Decimal | None = Field(
        default=None, ge=0, le=100, decimal_places=4
    )


class PricingPreview(PricingResult):
    current_price: Decimal | None
    product_updated_at: datetime
    cost_effective_from: datetime | None
    calculated_at: datetime
