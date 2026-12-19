"""商品 CRUD 路由（EC-010）。

DELETE 语义：软删除（status→archived），保留历史关联。
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.models import Message
from app.models_ecommerce import Platform, ProductStatus
from app.domains.products.schemas import (
    ProductCreate,
    ProductPublic,
    ProductsPublic,
    ProductUpdate,
)
from app.domains.products.service import (
    DuplicateSKUError,
    MAX_PAGE_LIMIT,
    ProductNotFoundError,
    archive_product,
    create_product,
    get_product,
    get_products,
    update_product,
)

router = APIRouter(prefix="/products", tags=["products"])


@router.post("/", response_model=ProductPublic, status_code=201)
def create_product_endpoint(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    product_in: ProductCreate,
) -> Any:
    try:
        return create_product(
            session=session,
            owner_id=current_user.id,
            product_in=product_in,
        )
    except DuplicateSKUError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/", response_model=ProductsPublic)
def list_products(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
    status: ProductStatus | None = None,
    platform: Platform | None = None,
    sku: str | None = Query(default=None, min_length=1, max_length=128),
    title: str | None = Query(default=None, min_length=1, max_length=200),
) -> Any:
    products, total = get_products(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
        status=status,
        platform=platform.value if platform else None,
        sku=sku,
        title=title,
        view_all=current_user.is_superuser,
    )
    return ProductsPublic(data=products, count=total)


@router.get("/{product_id}", response_model=ProductPublic)
def get_product_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
) -> Any:
    try:
        return get_product(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            view_all=current_user.is_superuser,
        )
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")


@router.patch("/{product_id}", response_model=ProductPublic)
def update_product_endpoint(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
    product_in: ProductUpdate,
) -> Any:
    try:
        return update_product(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
            product_in=product_in,
        )
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")


@router.delete("/{product_id}", response_model=Message)
def archive_product_endpoint(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    product_id: uuid.UUID,
) -> Message:
    try:
        archive_product(
            session=session,
            owner_id=current_user.id,
            product_id=product_id,
        )
    except ProductNotFoundError:
        raise HTTPException(status_code=404, detail="Product not found")
    return Message(message="Product archived successfully")
