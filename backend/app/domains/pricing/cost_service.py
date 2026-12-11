"""EC-040 定价成本查询 Service。

职责：
- get_effective_cost：从 product_costs 取当前生效的成本版本（owner 过滤）。
- load_fee_configs：从 pricing_fee_configs 取当前生效的费用配置，组装为 FeeInput 列表。
- 两个函数均不写库、不访问网络，只做只读查询。
- 缺失成本抛 CostNotFoundError，调用方决定如何处理（不补 0，不猜测）。
"""

import uuid
from datetime import datetime

from sqlmodel import Session, or_, select

from app.domains.pricing.schemas import FeeInput, FeeType
from app.models_ecommerce import Platform, PricingFeeConfig, ProductCost


class CostNotFoundError(Exception):
    """当前时间点无生效的成本版本，或成本不属于该租户。"""

    def __init__(self, product_id: uuid.UUID, owner_id: uuid.UUID) -> None:
        super().__init__(
            f"no effective cost for product {product_id} at given time "
            f"(owner={owner_id})"
        )
        self.product_id = product_id
        self.owner_id = owner_id


def get_effective_cost(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    as_of: datetime,
) -> ProductCost:
    """返回 as_of 时刻生效的成本版本（[effective_from, effective_to) 语义）。

    - 多版本时取 effective_from 最大（最近）的一条。
    - 跨租户或无生效版本均抛 CostNotFoundError。
    """
    stmt = (
        select(ProductCost)
        .where(
            ProductCost.owner_id == owner_id,
            ProductCost.product_id == product_id,
            ProductCost.effective_from <= as_of,
            or_(
                ProductCost.effective_to.is_(None),  # type: ignore[union-attr]
                ProductCost.effective_to > as_of,  # type: ignore[union-attr]
            ),
        )
        .order_by(
            ProductCost.effective_from.desc(),  # type: ignore[attr-defined]
            ProductCost.id.desc(),  # type: ignore[attr-defined]
        )
        .limit(1)
    )
    row = session.exec(stmt).first()
    if row is None:
        raise CostNotFoundError(product_id=product_id, owner_id=owner_id)
    return row


def load_fee_configs(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    platform: Platform | None,
    as_of: datetime,
) -> list[FeeInput]:
    """加载当前生效的费用配置，组装为 FeeInput 列表。

    返回同时满足以下条件的配置行：
    - owner_id 匹配（租户隔离）。
    - product_id 匹配 OR product_id 为 NULL（平台级默认）。
    - platform 匹配 OR platform 为 NULL（不限平台）。
    - effective_from <= as_of AND (effective_to IS NULL OR effective_to > as_of)。
    配置均叠加，不静默合并；返回空列表表示无已知费用。
    """
    stmt = select(PricingFeeConfig).where(
        PricingFeeConfig.owner_id == owner_id,
        or_(
            PricingFeeConfig.product_id == product_id,
            PricingFeeConfig.product_id.is_(None),  # type: ignore[union-attr]
        ),
        or_(
            PricingFeeConfig.platform == platform if platform is not None
            else PricingFeeConfig.platform.is_(None),  # type: ignore[union-attr]
            PricingFeeConfig.platform.is_(None),  # type: ignore[union-attr]
        ),
        PricingFeeConfig.effective_from <= as_of,
        or_(
            PricingFeeConfig.effective_to.is_(None),  # type: ignore[union-attr]
            PricingFeeConfig.effective_to > as_of,  # type: ignore[union-attr]
        ),
    )
    rows = list(session.exec(stmt).all())
    return [_to_fee_input(row) for row in rows]


def _to_fee_input(cfg: PricingFeeConfig) -> FeeInput:
    """PricingFeeConfig 行 → FeeInput 契约对象。"""
    return FeeInput(
        fee_type=FeeType(cfg.fee_type),
        rate=cfg.rate,
        fixed_amount=cfg.fixed_amount,
        fee_currency=cfg.fee_currency,
        source_note=cfg.source_note,
        config_id=cfg.id,
    )
