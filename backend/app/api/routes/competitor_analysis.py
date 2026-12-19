"""竞品价格变化与价差分析只读路由（EC-027）。

- GET /competitor-products/{id}/price-change：两个 ok 快照间的绝对/百分比变化。
- GET /products/{id}/price-gap：自有标价与各 active 关联竞品最新快照的价差。
- owner_id 一律取自认证用户；跨租户与不存在对象统一 404。
- 无法计算时返回 200 + status/reason/limitations，不以 4xx 隐藏分析结论。
- 无写接口：本功能不触发任何外部写操作。
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException

from app.api.deps import CurrentUser, SessionDep
from app.domains.competitors.analysis_schemas import PriceChange, ProductPriceGap
from app.domains.competitors.analysis_service import (
    CompareLimitError,
    InvalidComparisonError,
    SnapshotNotFoundError,
    compute_price_change,
    compute_price_gap,
)
from app.domains.competitors.service import CompetitorProductNotFoundError
from app.domains.products.service import ProductNotFoundError

competitor_router = APIRouter(
    prefix="/competitor-products", tags=["competitor-analysis"]
)
product_router = APIRouter(prefix="/products", tags=["competitor-analysis"])


@competitor_router.get("/{competitor_product_id}/price-change", response_model=PriceChange)
def get_price_change(
    session: SessionDep,
    current_user: CurrentUser,
    competitor_product_id: uuid.UUID,
    base_snapshot_id: uuid.UUID | None = None,
    current_snapshot_id: uuid.UUID | None = None,
) -> Any:
    try:
        return compute_price_change(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
            base_snapshot_id=base_snapshot_id,
            current_snapshot_id=current_snapshot_id,
            view_all=current_user.is_superuser,
        )
    except CompetitorProductNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor product not found")
    except SnapshotNotFoundError:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    except InvalidComparisonError as e:
        raise HTTPException(status_code=422, detail=str(e))


@product_router.get("/{product_id}/price-gap", response_model=ProductPriceGap)
def get_price_gap(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
) -> Any:
    try:
        return compute_price_gap(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            view_all=current_user.is_superuser,
        )
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
    except CompareLimitError as e:
        raise HTTPException(status_code=422, detail=str(e))
