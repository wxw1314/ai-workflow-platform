"""竞品商品与关联管理路由（EC-020）。

- DELETE 竞品商品：软删除（status→archived）。
- DELETE 关联：软删除（status→inactive），保留记录以便追溯。
- 关联只是分析映射，不代表两个商品完全同质；URL 仅作来源元数据，不会被抓取。
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.competitors.schemas import (
    CompetitorLinkCreate,
    CompetitorLinkPublic,
    CompetitorLinksPublic,
    CompetitorProductCreate,
    CompetitorProductPublic,
    CompetitorProductsPublic,
    CompetitorProductUpdate,
)
from app.domains.competitors.service import (
    MAX_PAGE_LIMIT,
    ArchivedTargetError,
    CompetitorNotFoundError,
    CompetitorProductNotFoundError,
    DuplicateCompetitorProductError,
    DuplicateLinkError,
    LinkNotFoundError,
    LinkTargetNotFoundError,
    archive_competitor_product,
    create_competitor_product,
    create_link,
    get_competitor_product,
    get_competitor_products,
    get_links,
    remove_link,
    update_competitor_product,
)
from app.models import Message
from app.models_ecommerce import CompetitorStatus, LinkStatus

router = APIRouter(prefix="/competitor-products", tags=["competitor-products"])


@router.post("/", response_model=CompetitorProductPublic, status_code=201)
def create_competitor_product_endpoint(
    *, session: SessionDep, current_user: CurrentUser, product_in: CompetitorProductCreate
) -> Any:
    try:
        return create_competitor_product(
            session=session, owner_id=current_user.id, product_in=product_in
        )
    except CompetitorNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor not found")
    except ArchivedTargetError:
        raise HTTPException(status_code=409, detail="Competitor is archived")
    except DuplicateCompetitorProductError:
        raise HTTPException(
            status_code=409, detail="Competitor product already exists"
        )


@router.get("/", response_model=CompetitorProductsPublic)
def list_competitor_products(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
    competitor_id: uuid.UUID | None = None,
    status: CompetitorStatus | None = None,
) -> Any:
    items, total = get_competitor_products(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
        competitor_id=competitor_id,
        status=status,
        view_all=current_user.is_superuser,
    )
    return CompetitorProductsPublic(data=items, count=total)


@router.get("/{competitor_product_id}", response_model=CompetitorProductPublic)
def get_competitor_product_endpoint(
    session: SessionDep, current_user: CurrentUser, competitor_product_id: uuid.UUID
) -> Any:
    try:
        return get_competitor_product(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
            view_all=current_user.is_superuser,
        )
    except CompetitorProductNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor product not found")


@router.patch("/{competitor_product_id}", response_model=CompetitorProductPublic)
def update_competitor_product_endpoint(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    competitor_product_id: uuid.UUID,
    product_in: CompetitorProductUpdate,
) -> Any:
    try:
        return update_competitor_product(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
            product_in=product_in,
        )
    except CompetitorProductNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor product not found")


@router.delete("/{competitor_product_id}", response_model=Message)
def archive_competitor_product_endpoint(
    *, session: SessionDep, current_user: CurrentUser, competitor_product_id: uuid.UUID
) -> Message:
    try:
        archive_competitor_product(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
        )
    except CompetitorProductNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor product not found")
    return Message(message="Competitor product archived successfully")


# ---------- 关联管理 ----------


@router.post(
    "/{competitor_product_id}/links",
    response_model=CompetitorLinkPublic,
    status_code=201,
)
def create_link_endpoint(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    competitor_product_id: uuid.UUID,
    link_in: CompetitorLinkCreate,
) -> Any:
    try:
        return create_link(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
            product_id=link_in.product_id,
        )
    except CompetitorProductNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor product not found")
    except LinkTargetNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
    except ArchivedTargetError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except DuplicateLinkError:
        raise HTTPException(status_code=409, detail="Link already exists")


@router.get(
    "/{competitor_product_id}/links", response_model=CompetitorLinksPublic
)
def list_links(
    session: SessionDep,
    current_user: CurrentUser,
    competitor_product_id: uuid.UUID,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
    status: LinkStatus | None = None,
) -> Any:
    try:
        items, total = get_links(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
            skip=skip,
            limit=limit,
            status=status,
            view_all=current_user.is_superuser,
        )
    except CompetitorProductNotFoundError:
        raise HTTPException(status_code=404, detail="Competitor product not found")
    return CompetitorLinksPublic(data=items, count=total)


@router.delete(
    "/{competitor_product_id}/links/{link_id}", response_model=CompetitorLinkPublic
)
def remove_link_endpoint(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    competitor_product_id: uuid.UUID,
    link_id: uuid.UUID,
) -> Any:
    try:
        return remove_link(
            session=session,
            owner_id=current_user.id,
            competitor_product_id=competitor_product_id,
            link_id=link_id,
        )
    except LinkNotFoundError:
        raise HTTPException(status_code=404, detail="Link not found")
