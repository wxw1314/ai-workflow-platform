"""竞品价格历史只读路由（EC-021）。

owner_id 一律取自认证用户；竞品商品不属于当前用户返回 404；
历史查询时间范围非法（缺时区、颠倒、为空或超过最大跨度）返回 422；
无写接口：快照由后续采集/导入任务通过 Service 写入。
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.competitors.service import CompetitorProductNotFoundError
from app.domains.competitors.snapshot_schemas import CompetitorSnapshotsPublic
from app.domains.competitors.snapshot_service import (
    MAX_PAGE_LIMIT,
    SnapshotRangeError,
    list_snapshot_history,
)
from app.models_ecommerce import SnapshotStatus

router = APIRouter(prefix="/competitor-products", tags=["competitor-snapshots"])


@router.get(
    "/{competitor_product_id}/snapshots", response_model=CompetitorSnapshotsPublic
)
def list_competitor_snapshots(
    session: SessionDep,
    current_user: CurrentUser,
    competitor_product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    status: SnapshotStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=31, ge=1, le=MAX_PAGE_LIMIT),
) -> Any:
    try:
        rows, total = list_snapshot_history(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
            start=start,
            end=end,
            skip=skip,
            limit=limit,
            status=status,
            view_all=current_user.is_superuser,
        )
    except SnapshotRangeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except CompetitorProductNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor product not found")
    return CompetitorSnapshotsPublic(data=rows, count=total)
