"""销售统计只读路由（EC-015）：单期聚合与双期对比。

owner_id 一律取自认证用户；跨租户返回 404；日期非法返回 422。
"""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.products.service import ProductNotFoundError
from app.domains.sales.metrics_service import DateRangeError
from app.domains.sales.stats_schemas import AggregateSales, CompareSales
from app.domains.sales.stats_service import aggregate_sales, compare_sales

router = APIRouter(prefix="/sales/stats", tags=["sales-stats"])


@router.get("/products/{product_id}/aggregate", response_model=AggregateSales)
def aggregate_sales_endpoint(
    product_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    date_from: date = Query(..., description="业务日起始（含，YYYY-MM-DD）"),
    date_to: date = Query(..., description="业务日截止（含，YYYY-MM-DD）"),
    tz: str | None = Query(default=None, description="时区名称，默认使用 SHOP_TIMEZONE"),
) -> Any:
    """按商品 + 时间段统计销量、销售额、订单数。

    返回指标口径说明、实际覆盖天数与缺失提示。
    """
    try:
        return aggregate_sales(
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


@router.get("/products/{product_id}/compare", response_model=CompareSales)
def compare_sales_endpoint(
    product_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    base_from: date = Query(..., description="基期起始（含，YYYY-MM-DD）"),
    base_to: date = Query(..., description="基期截止（含，YYYY-MM-DD）"),
    current_from: date = Query(..., description="对比期起始（含，YYYY-MM-DD）"),
    current_to: date = Query(..., description="对比期截止（含，YYYY-MM-DD）"),
    allow_overlap: bool = Query(default=False, description="允许两期重叠时仍计算（附说明）"),
    tz: str | None = Query(default=None, description="时区名称，默认使用 SHOP_TIMEZONE"),
) -> Any:
    """两个时间段对比及变化率。

    base 为 0 时变化率返回 not_computable；区间重叠默认返回 422。
    """
    try:
        return compare_sales(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            base_from=base_from,
            base_to=base_to,
            current_from=current_from,
            current_to=current_to,
            allow_overlap=allow_overlap,
            tz_name=tz,
            view_all=current_user.is_superuser,
        )
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
    except DateRangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
