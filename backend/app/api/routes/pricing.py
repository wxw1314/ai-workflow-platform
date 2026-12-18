"""定价方案的只读试算入口。"""

import uuid

from fastapi import APIRouter, HTTPException

from app.api.deps import CurrentUser, SessionDep
from app.domains.pricing.preview_service import preview_pricing
from app.domains.pricing.schemas import (
    PricingComputationError,
    PricingPreview,
    PricingPreviewInput,
)
from app.domains.products.service import ProductNotFoundError

router = APIRouter(prefix="/pricing", tags=["pricing"])


@router.post("/products/{product_id}/preview")
def preview_pricing_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
    data: PricingPreviewInput,
) -> PricingPreview:
    try:
        return preview_pricing(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            data=data,
            view_all=current_user.is_superuser,
        )
    except ProductNotFoundError as exc:
        raise HTTPException(status_code=404, detail="商品不存在") from exc
    except PricingComputationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
