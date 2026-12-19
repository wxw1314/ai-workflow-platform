"""销售商品表现只读路由（EC-017）：趋势、排名、汇总摘要。

owner_id 一律取自认证用户；跨租户返回 404；日期非法返回 422。
"""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.metrics_service import DateRangeError
from app.domains.sales.performance_schemas import (
    ProductRankResult,
    ProductTrend,
    SalesSummary,
)
from app.domains.sales.performance_service import (
    MAX_RANK_LIMIT,
    product_trend,
    rank_products,
    summarize_sales,
)

router = APIRouter(prefix="/sales/performance", tags=["sales-performance"])


@router.get("/products/{product_id}/trend", response_model=ProductTrend)
def product_trend_endpoint(
    product_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    date_from: date = Query(..., description="业务日起始（含，YYYY-MM-DD）"),
    date_to: date = Query(..., description="业务日截止（含，YYYY-MM-DD）"),
    tz: str | None = Query(default=None, description="时区名称，默认使用 SHOP_TIMEZONE"),
) -> Any:
    """单商品按业务日展开销售趋势（无销售的日期不补 0 点）。"""
    try:
        return product_trend(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            date_from=date_from,
            date_to=date_to,
            tz_name=tz,
            view_all=current_user.is_superuser,
        )
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
    except DateRangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/products/top", response_model=ProductRankResult)
def rank_products_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    date_from: date = Query(..., description="业务日起始（含，YYYY-MM-DD）"),
    date_to: date = Query(..., description="业务日截止（含，YYYY-MM-DD）"),
    sort_by: str = Query(default="revenue", description="排序指标：revenue / units / orders"),
    sort_order: str = Query(default="desc", description="排序方向：desc（Top）/ asc（Bottom）"),
    limit: int = Query(default=10, ge=1, le=MAX_RANK_LIMIT, description="返回条数"),
    offset: int = Query(default=0, ge=0, description="跳过条数"),
    tz: str | None = Query(default=None, description="时区名称，默认使用 SHOP_TIMEZONE"),
) -> Any:
    """多商品排名（Top/Bottom）。数据不足时返回空列表，不编造排名。"""
    try:
        return rank_products(
            session=session,
            owner_id=current_user.id,
            date_from=date_from,
            date_to=date_to,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
            tz_name=tz,
            view_all=current_user.is_superuser,
        )
    except DateRangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/summary", response_model=SalesSummary)
def sales_summary_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    date_from: date = Query(..., description="业务日起始（含，YYYY-MM-DD）"),
    date_to: date = Query(..., description="业务日截止（含，YYYY-MM-DD）"),
    tz: str | None = Query(default=None, description="时区名称，默认使用 SHOP_TIMEZONE"),
) -> Any:
    """全部商品销售汇总摘要：总销售额、总销量、总订单数、商品数、覆盖天数。"""
    try:
        return summarize_sales(
            session=session,
            owner_id=current_user.id,
            date_from=date_from,
            date_to=date_to,
            tz_name=tz,
            view_all=current_user.is_superuser,
        )
    except DateRangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
