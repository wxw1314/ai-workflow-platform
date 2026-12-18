"""为当前用户的商品组装定价试算快照。"""

import uuid
from datetime import UTC, datetime

from sqlmodel import Session

from app.domains.pricing.cost_service import (
    CostNotFoundError,
    get_effective_cost,
    load_fee_configs,
)
from app.domains.pricing.pricing_service import calculate_pricing_scenarios
from app.domains.pricing.schemas import (
    PricingInput,
    PricingPreview,
    PricingPreviewInput,
)
from app.domains.products.service import get_product


def _as_utc(value: datetime) -> datetime:
    # 旧表字段可能读出无时区时间，其存储口径为 UTC。
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def preview_pricing(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    data: PricingPreviewInput,
    view_all: bool = False,
) -> PricingPreview:
    product = get_product(
        session=session, owner_id=owner_id, product_id=product_id, view_all=view_all
    )
    # 成本与费用配置始终按商品所属 owner 读取，避免跨租户混合费率。
    cost_owner_id = product.owner_id
    now = datetime.now(UTC)
    try:
        cost = get_effective_cost(
            session=session, owner_id=cost_owner_id, product_id=product_id, as_of=now
        )
    except CostNotFoundError:
        # 无生效成本时保留缺失状态，由计算服务返回不可计算及原因。
        cost = None

    fees = load_fee_configs(
        session=session,
        owner_id=cost_owner_id,
        product_id=product_id,
        platform=product.platform,
        as_of=now,
    )
    floor = data.min_margin_percent
    result = calculate_pricing_scenarios(
        PricingInput(
            product_id=product_id,
            unit_cost=cost.unit_cost if cost is not None else None,
            cost_currency=cost.currency if cost is not None else product.currency,
            sell_currency=product.currency,
            fees=fees,
            candidate_prices=data.candidate_prices,
            min_margin_rate=floor / 100 if floor is not None else None,
            min_margin_rule_source="人工输入" if floor is not None else None,
        )
    )
    return PricingPreview(
        **result.model_dump(),
        current_price=product.list_price,
        product_updated_at=_as_utc(product.updated_at),
        cost_effective_from=_as_utc(cost.effective_from) if cost is not None else None,
        calculated_at=now,
    )
