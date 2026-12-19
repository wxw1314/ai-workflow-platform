"""竞品 CRUD 路由（EC-020）。

DELETE 语义：软删除（status→archived），保留竞品商品与价格快照历史。
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.competitors.schemas import (
    CompetitorCreate,
    CompetitorPublic,
    CompetitorsPublic,
    CompetitorUpdate,
)
from app.domains.competitors.service import (
    MAX_PAGE_LIMIT,
    CompetitorNotFoundError,
    DuplicateCompetitorError,
    archive_competitor,
    create_competitor,
    get_competitor,
    get_competitors,
    update_competitor,
)
from app.models import Message
from app.models_ecommerce import CompetitorStatus, Platform

router = APIRouter(prefix="/competitors", tags=["competitors"])


@router.post("/", response_model=CompetitorPublic, status_code=201)
def create_competitor_endpoint(
    *, session: SessionDep, current_user: CurrentUser, competitor_in: CompetitorCreate
) -> Any:
    try:
        return create_competitor(
            session=session, owner_id=current_user.id, competitor_in=competitor_in
        )
    except DuplicateCompetitorError:
        raise HTTPException(status_code=409, detail="Competitor already exists")


@router.get("/", response_model=CompetitorsPublic)
def list_competitors(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
    status: CompetitorStatus | None = None,
    platform: Platform | None = None,
) -> Any:
    items, total = get_competitors(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
        status=status,
        platform=platform,
        view_all=current_user.is_superuser,
    )
    return CompetitorsPublic(data=items, count=total)


@router.get("/{competitor_id}", response_model=CompetitorPublic)
def get_competitor_endpoint(
    session: SessionDep, current_user: CurrentUser, competitor_id: uuid.UUID
) -> Any:
    try:
        return get_competitor(
            session=session,
            owner_id=current_user.id,
            competitor_id=competitor_id,
            view_all=current_user.is_superuser,
        )
    except CompetitorNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor not found")


@router.patch("/{competitor_id}", response_model=CompetitorPublic)
def update_competitor_endpoint(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    competitor_id: uuid.UUID,
    competitor_in: CompetitorUpdate,
) -> Any:
    try:
        return update_competitor(
            session=session,
            owner_id=current_user.id,
            competitor_id=competitor_id,
            competitor_in=competitor_in,
        )
    except CompetitorNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor not found")
    except DuplicateCompetitorError:
        raise HTTPException(status_code=409, detail="Competitor already exists")


@router.delete("/{competitor_id}", response_model=Message)
def archive_competitor_endpoint(
    *, session: SessionDep, current_user: CurrentUser, competitor_id: uuid.UUID
) -> Message:
    try:
        archive_competitor(
            session=session, owner_id=current_user.id, competitor_id=competitor_id
        )
    except CompetitorNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor not found")
    return Message(message="Competitor archived successfully")
