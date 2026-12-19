"""订单只读路由（EC-011）。

只提供列表与详情；owner_id 一律取自认证用户，跨租户返回 404。
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.sales.schemas import (
    OrderDetailPublic,
    OrderItemPublic,
    OrderPublic,
    OrdersPublic,
)
from app.domains.sales.service import (
    MAX_PAGE_LIMIT,
    OrderNotFoundError,
    get_order,
    list_order_items,
    list_orders,
)
from app.models_ecommerce import OrderStatus, Platform

router = APIRouter(prefix="/orders", tags=["orders"])


@router.get("/", response_model=OrdersPublic)
def list_orders_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
    status: OrderStatus | None = None,
    platform: Platform | None = None,
    ordered_from: datetime | None = None,
    ordered_to: datetime | None = None,
) -> Any:
    orders, total = list_orders(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
        status=status,
        platform=platform,
        ordered_from=ordered_from,
        ordered_to=ordered_to,
        view_all=current_user.is_superuser,
    )
    return OrdersPublic(
        data=[OrderPublic.model_validate(o) for o in orders], count=total
    )


@router.get("/{order_id}", response_model=OrderDetailPublic)
def get_order_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    order_id: uuid.UUID,
) -> Any:
    try:
        order = get_order(
            session=session,
            owner_id=current_user.id,
            order_id=order_id,
            view_all=current_user.is_superuser,
        )
        items = list_order_items(
            session=session,
            owner_id=current_user.id,
            order_id=order_id,
            view_all=current_user.is_superuser,
        )
    except OrderNotFoundError:
        raise HTTPException(status_code=404, detail="Order not found")
    return OrderDetailPublic(
        **OrderPublic.model_validate(order).model_dump(),
        items=[OrderItemPublic.model_validate(i) for i in items],
    )
