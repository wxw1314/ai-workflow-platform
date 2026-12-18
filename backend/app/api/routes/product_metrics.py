"""商品日指标只读路由（EC-012）。

owner_id 一律取自认证用户；商品不属于当前用户返回 404；
日期范围非法（颠倒或超过最大跨度）返回 422。
"""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.metrics_schemas import (
    DailyMetricPublic,
    DailyMetricsPublic,
    MetricsSummaryPublic,
)
from app.domains.sales.metrics_service import (
    MAX_PAGE_LIMIT,
    DateRangeError,
    list_daily_metrics,
    summarize_metrics,
)

router = APIRouter(prefix="/products", tags=["product-metrics"])


@router.get("/{product_id}/daily-metrics", response_model=DailyMetricsPublic)
def list_daily_metrics_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=31, ge=1, le=MAX_PAGE_LIMIT),
) -> Any:
    try:
        rows, total = list_daily_metrics(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            date_from=date_from,
            date_to=date_to,
            skip=skip,
            limit=limit,
            view_all=current_user.is_superuser,
        )
    except DateRangeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
    return DailyMetricsPublic(
        data=[DailyMetricPublic.model_validate(r) for r in rows], count=total
    )


@router.get(
    "/{product_id}/daily-metrics/summary", response_model=MetricsSummaryPublic
)
def summarize_daily_metrics_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
    date_from: date,
    date_to: date,
) -> Any:
    try:
        return summarize_metrics(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            date_from=date_from,
            date_to=date_to,
            view_all=current_user.is_superuser,
        )
    except DateRangeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
