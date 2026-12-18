"""库存快照只读路由（EC-013）。

owner_id 一律取自认证用户；商品不属于当前用户返回 404；
历史查询时间范围非法（缺时区、颠倒、为空或超过最大跨度）返回 422。
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.inventory_schemas import (
    CurrentInventoryPublic,
    InventorySnapshotsPublic,
)
from app.domains.sales.inventory_service import (
    MAX_PAGE_LIMIT,
    InventoryRangeError,
    get_current_inventory,
    list_inventory_history,
    to_public,
)

router = APIRouter(prefix="/products", tags=["inventory"])


@router.get("/{product_id}/inventory", response_model=CurrentInventoryPublic)
def get_current_inventory_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
    as_of: datetime | None = None,
) -> Any:
    if as_of is not None and as_of.tzinfo is None:
        raise HTTPException(status_code=422, detail="as_of must include a timezone")
    try:
        return get_current_inventory(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            as_of=as_of,
            view_all=current_user.is_superuser,
        )
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")


@router.get(
    "/{product_id}/inventory/history", response_model=InventorySnapshotsPublic
)
def list_inventory_history_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=31, ge=1, le=MAX_PAGE_LIMIT),
) -> Any:
    try:
        rows, total = list_inventory_history(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            start=start,
            end=end,
            skip=skip,
            limit=limit,
            view_all=current_user.is_superuser,
        )
    except InventoryRangeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
    return InventorySnapshotsPublic(data=[to_public(r) for r in rows], count=total)
