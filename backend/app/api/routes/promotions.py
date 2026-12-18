"""促销活动只读路由（EC-014）。

owner_id 一律取自认证用户；促销或商品不属于当前用户返回 404；
时间窗非法（缺时区、颠倒、为空或超过最大跨度）返回 422。
本模块只有 GET 接口，不提供创建、修改或发布促销的能力。
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.promotion_schemas import (
    ProductPromotionsPublic,
    PromotionDetailPublic,
    PromotionsPublic,
)
from app.domains.sales.promotion_service import (
    MAX_PAGE_LIMIT,
    PromotionNotFoundError,
    PromotionRangeError,
    get_promotion,
    list_product_promotions,
    list_promotions,
)
from app.models_ecommerce import PromotionStatus

router = APIRouter(tags=["promotions"])


@router.get("/promotions", response_model=PromotionsPublic)
def list_promotions_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    start: datetime | None = None,
    end: datetime | None = None,
    status: PromotionStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
) -> Any:
    try:
        data, total = list_promotions(
            session=session,
            owner_id=current_user.id,
            start=start,
            end=end,
            status=status,
            skip=skip,
            limit=limit,
            view_all=current_user.is_superuser,
        )
    except PromotionRangeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return PromotionsPublic(data=data, count=total)


@router.get("/promotions/{promotion_id}", response_model=PromotionDetailPublic)
def get_promotion_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    promotion_id: uuid.UUID,
) -> Any:
    try:
        return get_promotion(
            session=session,
            owner_id=current_user.id,
            promotion_id=promotion_id,
            view_all=current_user.is_superuser,
        )
    except PromotionNotFoundError:
        raise HTTPException(status_code=404, detail="Promotion not found")


@router.get(
    "/products/{product_id}/promotions", response_model=ProductPromotionsPublic
)
def list_product_promotions_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    status: list[PromotionStatus] | None = Query(default=None),
) -> Any:
    try:
        return list_product_promotions(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            start=start,
            end=end,
            statuses=status,
            view_all=current_user.is_superuser,
        )
    except PromotionRangeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
