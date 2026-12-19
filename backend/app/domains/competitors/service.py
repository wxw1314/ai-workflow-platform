"""竞品域 Service（EC-020）。

职责：owner 校验、分页筛选、重复检测、软删除、关联管理。
Router 负责 HTTP 边界；Service 不依赖 FastAPI。
关联只表示分析映射，不代表两个商品完全同质。
"""

import uuid

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from app.domains.competitors.schemas import (
    CompetitorCreate,
    CompetitorProductCreate,
    CompetitorProductUpdate,
    CompetitorUpdate,
)
from app.models import get_datetime_utc
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorProductLink,
    CompetitorStatus,
    LinkStatus,
    Platform,
    Product,
    ProductStatus,
    SourceType,
)

MAX_PAGE_LIMIT = 100


class CompetitorNotFoundError(Exception):
    """竞品不存在或不属于该 owner。"""


class CompetitorProductNotFoundError(Exception):
    """竞品商品不存在或不属于该 owner。"""


class LinkTargetNotFoundError(Exception):
    """待关联的自有商品不存在或不属于该 owner。"""


class LinkNotFoundError(Exception):
    """关联不存在或不属于该 owner。"""


class DuplicateCompetitorError(Exception):
    """同 owner + platform + name 的竞品已存在。"""


class DuplicateCompetitorProductError(Exception):
    """同 owner + 竞品 + external_id 的竞品商品已存在。"""


class DuplicateLinkError(Exception):
    """该竞品商品与自有商品已存在生效中的关联。"""


class ArchivedTargetError(Exception):
    """目标已归档，不能新增子对象或关联。"""


def _page(limit: int) -> int:
    return min(limit, MAX_PAGE_LIMIT)


def _commit(session: Session, duplicate: Exception | None, marker: str) -> None:
    try:
        session.commit()
    except IntegrityError as e:
        session.rollback()
        if duplicate is not None and marker in str(e.orig):
            raise duplicate from e
        raise


# ---------- 竞品 ----------


def create_competitor(
    *, session: Session, owner_id: uuid.UUID, competitor_in: CompetitorCreate
) -> Competitor:
    competitor = Competitor(
        owner_id=owner_id,
        name=competitor_in.name,
        platform=competitor_in.platform,
        note=competitor_in.note,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    session.add(competitor)
    _commit(
        session,
        DuplicateCompetitorError(competitor_in.name),
        "uq_competitors_owner_platform_name",
    )
    session.refresh(competitor)
    return competitor


def get_competitors(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 20,
    status: CompetitorStatus | None = None,
    platform: Platform | None = None,
    view_all: bool = False,
) -> tuple[list[Competitor], int]:
    conds = [] if view_all else [Competitor.owner_id == owner_id]
    if status is not None:
        conds.append(Competitor.status == status)
    if platform is not None:
        conds.append(Competitor.platform == platform)
    total = session.exec(select(func.count()).select_from(Competitor).where(*conds)).one()
    stmt = (
        select(Competitor)
        .where(*conds)
        .order_by(Competitor.created_at, Competitor.id)
        .offset(skip)
        .limit(_page(limit))
    )
    return list(session.exec(stmt).all()), total


def get_competitor(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_id: uuid.UUID,
    view_all: bool = False,
) -> Competitor:
    competitor = session.get(Competitor, competitor_id)
    if not competitor or (not view_all and competitor.owner_id != owner_id):
        raise CompetitorNotFoundError(competitor_id)
    return competitor


def update_competitor(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_id: uuid.UUID,
    competitor_in: CompetitorUpdate,
) -> Competitor:
    competitor = get_competitor(
        session=session, owner_id=owner_id, competitor_id=competitor_id
    )
    for field, value in competitor_in.model_dump(exclude_unset=True).items():
        setattr(competitor, field, value)
    competitor.updated_at = get_datetime_utc()
    session.add(competitor)
    _commit(
        session,
        DuplicateCompetitorError(competitor.name),
        "uq_competitors_owner_platform_name",
    )
    session.refresh(competitor)
    return competitor


def archive_competitor(
    *, session: Session, owner_id: uuid.UUID, competitor_id: uuid.UUID
) -> Competitor:
    """软删除：status → archived，保留竞品商品与价格快照历史。"""
    return update_competitor(
        session=session,
        owner_id=owner_id,
        competitor_id=competitor_id,
        competitor_in=CompetitorUpdate(status=CompetitorStatus.archived),
    )


# ---------- 竞品商品 ----------


def create_competitor_product(
    *, session: Session, owner_id: uuid.UUID, product_in: CompetitorProductCreate
) -> CompetitorProduct:
    competitor = get_competitor(
        session=session, owner_id=owner_id, competitor_id=product_in.competitor_id
    )
    if competitor.status == CompetitorStatus.archived:
        raise ArchivedTargetError("competitor is archived")
    item = CompetitorProduct(
        owner_id=owner_id,
        competitor_id=competitor.id,
        external_id=product_in.external_id,
        display_name=product_in.display_name,
        product_url=product_in.product_url,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    session.add(item)
    _commit(
        session,
        DuplicateCompetitorProductError(product_in.external_id),
        "uq_competitor_products_owner_competitor_external",
    )
    session.refresh(item)
    return item


def get_competitor_products(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 20,
    competitor_id: uuid.UUID | None = None,
    status: CompetitorStatus | None = None,
    view_all: bool = False,
) -> tuple[list[CompetitorProduct], int]:
    conds = [] if view_all else [CompetitorProduct.owner_id == owner_id]
    if competitor_id is not None:
        conds.append(CompetitorProduct.competitor_id == competitor_id)
    if status is not None:
        conds.append(CompetitorProduct.status == status)
    total = session.exec(
        select(func.count()).select_from(CompetitorProduct).where(*conds)
    ).one()
    stmt = (
        select(CompetitorProduct)
        .where(*conds)
        .order_by(CompetitorProduct.created_at, CompetitorProduct.id)
        .offset(skip)
        .limit(_page(limit))
    )
    return list(session.exec(stmt).all()), total


def get_competitor_product(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    view_all: bool = False,
) -> CompetitorProduct:
    item = session.get(CompetitorProduct, competitor_product_id)
    if not item or (not view_all and item.owner_id != owner_id):
        raise CompetitorProductNotFoundError(competitor_product_id)
    return item


def update_competitor_product(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    product_in: CompetitorProductUpdate,
) -> CompetitorProduct:
    item = get_competitor_product(
        session=session,
        owner_id=owner_id,
        competitor_product_id=competitor_product_id,
    )
    for field, value in product_in.model_dump(exclude_unset=True).items():
        setattr(item, field, value)
    item.updated_at = get_datetime_utc()
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def archive_competitor_product(
    *, session: Session, owner_id: uuid.UUID, competitor_product_id: uuid.UUID
) -> CompetitorProduct:
    """软删除：status → archived，保留价格快照历史与既有关联记录。"""
    return update_competitor_product(
        session=session,
        owner_id=owner_id,
        competitor_product_id=competitor_product_id,
        product_in=CompetitorProductUpdate(status=CompetitorStatus.archived),
    )


# ---------- 关联 ----------


def create_link(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    product_id: uuid.UUID,
) -> CompetitorProductLink:
    """新建关联；同一对已存在 inactive 记录时复活原记录。"""
    item = get_competitor_product(
        session=session,
        owner_id=owner_id,
        competitor_product_id=competitor_product_id,
    )
    if item.status == CompetitorStatus.archived:
        raise ArchivedTargetError("competitor product is archived")
    parent = session.get(Competitor, item.competitor_id)
    if parent is None or parent.owner_id != owner_id:
        raise CompetitorProductNotFoundError(competitor_product_id)
    if parent.status == CompetitorStatus.archived:
        raise ArchivedTargetError("competitor is archived")
    product = session.get(Product, product_id)
    if not product or product.owner_id != owner_id:
        raise LinkTargetNotFoundError(product_id)
    if product.status == ProductStatus.archived:
        raise ArchivedTargetError("product is archived")

    link = session.exec(
        select(CompetitorProductLink).where(
            CompetitorProductLink.owner_id == owner_id,
            CompetitorProductLink.competitor_product_id == item.id,
            CompetitorProductLink.product_id == product.id,
        )
    ).first()
    if link is not None:
        if link.status == LinkStatus.active:
            raise DuplicateLinkError(product_id)
        link.status = LinkStatus.active
        link.updated_at = get_datetime_utc()
    else:
        link = CompetitorProductLink(
            owner_id=owner_id,
            competitor_product_id=item.id,
            product_id=product.id,
            status=LinkStatus.active,
        )
    session.add(link)
    _commit(
        session, DuplicateLinkError(product_id), "uq_competitor_product_links_pair"
    )
    session.refresh(link)
    return link


def get_links(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    skip: int = 0,
    limit: int = 20,
    status: LinkStatus | None = None,
    view_all: bool = False,
) -> tuple[list[CompetitorProductLink], int]:
    get_competitor_product(
        session=session,
        owner_id=owner_id,
        competitor_product_id=competitor_product_id,
        view_all=view_all,
    )
    conds = [CompetitorProductLink.competitor_product_id == competitor_product_id]
    if not view_all:
        conds.insert(0, CompetitorProductLink.owner_id == owner_id)
    if status is not None:
        conds.append(CompetitorProductLink.status == status)
    total = session.exec(
        select(func.count()).select_from(CompetitorProductLink).where(*conds)
    ).one()
    stmt = (
        select(CompetitorProductLink)
        .where(*conds)
        .order_by(CompetitorProductLink.created_at, CompetitorProductLink.id)
        .offset(skip)
        .limit(_page(limit))
    )
    return list(session.exec(stmt).all()), total


def remove_link(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    link_id: uuid.UUID,
) -> CompetitorProductLink:
    """解除关联：软删除（status → inactive），保留行以便追溯；重复解除幂等。"""
    link = session.get(CompetitorProductLink, link_id)
    if (
        not link
        or link.owner_id != owner_id
        or link.competitor_product_id != competitor_product_id
    ):
        raise LinkNotFoundError(link_id)
    if link.status != LinkStatus.inactive:
        link.status = LinkStatus.inactive
        link.updated_at = get_datetime_utc()
        session.add(link)
        session.commit()
        session.refresh(link)
    return link
