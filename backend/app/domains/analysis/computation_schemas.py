"""EC-033 经营分析确定性计算契约。

本模块只定义数据结构与校验，不访问数据库、不访问网络。
设计口径：
- 输入全部来自既有只读查询结果的规范化快照；缺失值用 None 表达，绝不把缺失当作 0。
- 计算不可行时显式返回 not_computable 和原因，不以 0、空值或无穷大冒充结论。
- 阈值、口径和限制说明随结果一起返回，保证关键数字可独立复算。
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# 单次价差计算最多对比的竞品数，与 EC-027 的 MAX_COMPARE_ITEMS 保持一致。
MAX_PRICE_COMPARISONS = 20
# 单次异常检测最多接收的天数，与只读查询的最大区间保持一致，避免超大规模输入。
MAX_ANOMALY_POINTS = 366
# 货币代码统一使用三位大写字母。
CURRENCY_PATTERN = r"^[A-Z]{3}$"
# 单项指标的业务口径文本上限，与证据契约的 definition 上限保持一致。
MAX_DEFINITION_LENGTH = 1000


class ComputationError(ValueError):
    """输入不满足确定性计算契约时抛出。

    调用方应修正输入或如实报告数据不足，不得猜测、补 0 或吞掉异常。
    """

    def __init__(self, message: str, *, code: str = "invalid_input") -> None:
        super().__init__(message)
        self.code = code


class ComputationModel(BaseModel):
    """确定性计算结果基类：禁止契约外字段，冻结实例保证结果不可被意外改写。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class SalesPeriodInput(ComputationModel):
    """单期销售输入（EC-015 聚合结果的规范化快照）。

    product_id=None 表示店铺级聚合（覆盖当前租户全部商品），
    单商品对比则传入商品 ID；两期的维度必须一致。
    revenue / units_sold / order_count / visits 为 None 表示该指标缺失，
    计算时必须显式标记不可计算，不能补 0。
    """

    product_id: uuid.UUID | None = Field(
        default=None, description="商品 ID；None 表示店铺级聚合"
    )
    currency: str = Field(pattern=CURRENCY_PATTERN, description="区间内统一币种")
    date_from: date = Field(description="业务日起始（含）")
    date_to: date = Field(description="业务日结束（含）")
    revenue: Decimal | None = Field(
        default=None, max_digits=12, decimal_places=2, description="退款后净销售额"
    )
    units_sold: int | None = Field(default=None, ge=0, description="净销量")
    order_count: int | None = Field(default=None, ge=0, description="计入销售的订单数")
    visits: int | None = Field(
        default=None, ge=0, description="访客数；数据不支持时为 None"
    )
    days_in_range: int = Field(ge=1, le=MAX_ANOMALY_POINTS, description="闭区间天数")
    days_with_orders: int | None = Field(default=None, ge=0, description="有订单的天数")
    is_demo: bool = Field(default=False, description="是否演示/模拟数据")

    @model_validator(mode="after")
    def check_period(self) -> SalesPeriodInput:
        if self.date_to < self.date_from:
            raise ValueError("date_to must not be earlier than date_from")
        if (
            self.days_with_orders is not None
            and self.days_with_orders > self.days_in_range
        ):
            raise ValueError("days_with_orders cannot exceed days_in_range")
        return self


class PeriodView(ComputationModel):
    """参与计算的一期时间与样本信息，便于结果复算。"""

    date_from: date
    date_to: date
    days_in_range: int
    days_with_orders: int | None
    is_demo: bool


class ChangeMetric(ComputationModel):
    """单项指标的双期变化。

    status=not_computable 时 reason 说明原因（missing_base、zero_base 等）；
    即使变化率不可计算，absolute_change 仍可能有效。
    """

    metric: str
    unit: Literal["money", "items", "ratio"]
    currency: str | None = Field(default=None, description="money 单位必填")
    status: Literal["computed", "not_computable"]
    reason: str | None = None
    base: Decimal | None = None
    current: Decimal | None = None
    absolute_change: Decimal | None = None
    rate: Decimal | None = Field(default=None, description="相对变化，保留 4 位小数")
    definition: str = Field(max_length=MAX_DEFINITION_LENGTH)


class SalesChange(ComputationModel):
    """销售额、销量、订单数三项双期变化。

    product_id=None 表示店铺级变化；单商品变化时给出商品 ID。
    """

    product_id: uuid.UUID | None = None
    currency: str | None = Field(default=None, description="两期币种一致时给出")
    base: PeriodView
    current: PeriodView
    revenue_change: ChangeMetric
    units_change: ChangeMetric
    orders_change: ChangeMetric
    status: Literal["computed", "partial", "not_computable"]
    limitations: tuple[str, ...] = Field(default=(), max_length=20)


class ConversionChange(ComputationModel):
    """转化率双期变化；转化率 = 订单数 / 访客数，由代码计算。"""

    product_id: uuid.UUID
    status: Literal["computed", "not_computable"]
    reason: str | None = None
    base_visits: int | None = None
    current_visits: int | None = None
    base_orders: int | None = None
    current_orders: int | None = None
    base_rate: Decimal | None = None
    current_rate: Decimal | None = None
    absolute_change: Decimal | None = Field(default=None, description="两期转化率之差")
    rate: Decimal | None = Field(
        default=None, description="相对变化；基期率为 0 时为空"
    )
    definition: str = Field(max_length=MAX_DEFINITION_LENGTH)
    limitations: tuple[str, ...] = Field(default=(), max_length=20)


class PricePoint(ComputationModel):
    """一个可追溯的竞品价格观测；price=None 表示价格缺失。"""

    snapshot_id: uuid.UUID
    price: Decimal | None = Field(
        default=None, max_digits=12, decimal_places=2, description="竞品售价"
    )
    currency: str = Field(pattern=CURRENCY_PATTERN)
    observed_at: AwareDatetime = Field(description="价格被观测的时刻")
    collected_at: AwareDatetime = Field(description="采集到该价格的时刻")
    label: str | None = Field(
        default=None, max_length=200, description="竞品或商品名称"
    )


class PriceGapDetail(ComputationModel):
    """单个竞品的价差结果；价差 = 自有价 - 竞品价，正数表示自有价更高。"""

    snapshot_id: uuid.UUID
    label: str | None = None
    status: Literal["computed", "not_computable"]
    reason: str | None = None
    currency: str
    competitor_price: Decimal | None = None
    observed_at: AwareDatetime
    collected_at: AwareDatetime
    gap_amount: Decimal | None = None
    gap_pct: Decimal | None = None
    limitations: tuple[str, ...] = Field(default=(), max_length=20)


class PriceGapSummary(ComputationModel):
    """价差汇总；只统计完全可计算的条目，避免用不可比数据凑数。"""

    computed_count: int = Field(ge=0)
    own_higher_count: int = Field(ge=0)
    own_lower_count: int = Field(ge=0)
    equal_count: int = Field(ge=0)
    average_gap_pct: Decimal | None = Field(
        default=None, description="可计算条目的平均价差率，保留 4 位小数"
    )


class PriceGapResult(ComputationModel):
    """自有商品与多个竞品的价差结果。"""

    product_id: uuid.UUID
    own_price: Decimal | None = None
    currency: str | None = None
    status: Literal["computed", "partial", "not_computable"]
    items: tuple[PriceGapDetail, ...] = ()
    summary: PriceGapSummary
    limitations: tuple[str, ...] = Field(default=(), max_length=20)


class AnomalyThresholds(ComputationModel):
    """异常检测阈值；全部可配置，并随结果返回解释。"""

    metric: Literal["revenue", "units_sold", "order_count"] = "revenue"
    z_threshold: Decimal = Field(default=Decimal("3.0"), ge=1, le=10)
    min_points: int = Field(default=7, ge=3, le=90)
    min_absolute_deviation: Decimal = Field(
        default=Decimal("0"), ge=0, description="偏离中位数的最小绝对幅度"
    )
    method: Literal["modified_z_score"] = "modified_z_score"

    def describe(self) -> str:
        """返回阈值说明，写入结果供人工和模型核对。"""
        return (
            f"metric={self.metric}; rule=|0.6745*(x-median)/MAD| >= {self.z_threshold} "
            f"and |x-median| >= {self.min_absolute_deviation}; "
            f"min_points={self.min_points}; MAD=0 时回退到平均绝对偏差"
        )


class DailySalesPoint(ComputationModel):
    """一天的销售观测；指标为 None 表示缺失，不等于 0。"""

    date: date
    currency: str = Field(pattern=CURRENCY_PATTERN)
    revenue: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    units_sold: int | None = Field(default=None, ge=0)
    order_count: int | None = Field(default=None, ge=0)

    def value_for(self, metric: str) -> Decimal | None:
        """按指标名取值；未知指标返回 None，由调用方校验。"""
        raw = getattr(self, metric, None)
        return None if raw is None else Decimal(raw)


class DateGap(ComputationModel):
    """数据断档区间，起止日期均包含。"""

    start: date
    end: date

    @model_validator(mode="after")
    def check_order(self) -> DateGap:
        if self.end < self.start:
            raise ValueError("gap end precedes start")
        return self


class AnomalyPoint(ComputationModel):
    """一个异常候选；只是统计意义上的偏离，不是因果结论。"""

    date: date
    metric: str
    value: Decimal
    baseline: Decimal = Field(description="中位数基线")
    mad: Decimal = Field(description="用于评分的离散度（MAD 或回退值）")
    score: Decimal = Field(description="修正 z 分数，保留 4 位小数")
    direction: Literal["spike", "drop"]
    rule: str = Field(max_length=MAX_DEFINITION_LENGTH)


class AnomalyReport(ComputationModel):
    """异常检测结果，包含阈值、数据覆盖和断档说明。"""

    metric: str
    status: Literal["computed", "insufficient_data", "not_computable"]
    reason: str | None = None
    date_from: date
    date_to: date
    currency: str | None = None
    thresholds: AnomalyThresholds
    method: str = Field(max_length=MAX_DEFINITION_LENGTH)
    observed_days: int = Field(ge=0)
    missing_days: int = Field(ge=0)
    coverage: Decimal | None = Field(default=None, ge=0, le=1)
    gaps: tuple[DateGap, ...] = ()
    anomalies: tuple[AnomalyPoint, ...] = ()
    limitations: tuple[str, ...] = Field(default=(), max_length=20)
