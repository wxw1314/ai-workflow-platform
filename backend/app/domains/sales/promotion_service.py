"""促销活动 Service（EC-014）：时间区间、状态派生、叠加标记、带归属校验的只读查询。

口径：促销生效区间为 [starts_at, ends_at)，ends_at 为 NULL 表示无结束时间；
只读，不发布促销、不计算最终成交价、不评估叠加规则；
Service 不依赖 FastAPI；所有查询先校验归属并带 owner_id。
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlmodel import Session, col, func, select

from app.domains.products.service import get_product
from app.domains.sales.promotion_schemas import (
    ProductPromotionPublic,
    ProductPromotionsPublic,
    PromotionDetailPublic,
    PromotionPublic,
)
from app.models_ecommerce import (
    Promotion,
    PromotionDiscountType,
    PromotionProduct,
    PromotionStatus,
)

MAX_PAGE_LIMIT = 100
MAX_RANGE_DAYS = 366
# 商品促销背景默认只返回真正生效过或将生效的状态；draft / cancelled 需显式传 status
DEFAULT_STATUSES = (
    PromotionStatus.scheduled,
    PromotionStatus.active,
    PromotionStatus.ended,
)


class PromotionRangeError(ValueError):
    """查询时间窗非法：起止颠倒、为空、缺少时区或超过最大跨度。"""


class PromotionNotFoundError(Exception):
    """促销不存在或不属于该 owner。"""


def as_utc(ts: datetime) -> datetime:
    """数据库读出的 naive 时间戳按 UTC 处理。"""
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def validate_window(start: datetime, end: datetime) -> None:
    """半开区间 [start, end) 校验：带时区、end 晚于 start、跨度不超过上限。"""
    if start.tzinfo is None or start.utcoffset() is None:
        raise PromotionRangeError('range bounds must be timezone-aware')
    if end.tzinfo is None or end.utcoffset() is None:
        raise PromotionRangeError('range bounds must be timezone-aware')
    if end <= start:
        raise PromotionRangeError('end must be later than start')
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise PromotionRangeError(f'range must not exceed {MAX_RANGE_DAYS} days')


def windows_overlap(
    a_start: datetime,
    a_end: datetime | None,
    b_start: datetime,
    b_end: datetime | None,
) -> bool:
    """两个半开区间 [start, end) 是否重叠；end 为 None 表示无结束时间。

    首尾恰好相接（a_end == b_start）不算重叠。
    """
    if a_end is not None and a_end <= b_start:
        return False
    if b_end is not None and b_end <= a_start:
        return False
    return True


def derive_time_state(
    starts_at: datetime, ends_at: datetime | None, as_of: datetime
) -> str:
    """按 as_of 派生时间状态：upcoming / running / expired。

    starts_at 当刻即 running；ends_at 当刻即 expired。
    """
    if as_of < starts_at:
        return 'upcoming'
    if ends_at is not None and as_of >= ends_at:
        return 'expired'
    return 'running'


def status_warnings(status: PromotionStatus, time_state: str) -> list[str]:
    """存储状态与派生时间状态不一致时给出提示，不改写数据库。"""
    if status == PromotionStatus.active and time_state != 'running':
        return [f'status is active but time window is {time_state}']
    if status == PromotionStatus.scheduled and time_state != 'upcoming':
        return [f'status is scheduled but time window is {time_state}']
    if status == PromotionStatus.ended and time_state != 'expired':
        return [f'status is ended but time window is {time_state}']
    return []


def discount_warnings(
    discount_type: PromotionDiscountType, discount_value: Decimal
) -> list[str]:
    """折扣值异常只标记，不隐藏记录；数据库只保证 discount_value >= 0。"""
    if discount_type == PromotionDiscountType.percent_off:
        if discount_value <= 0 or discount_value > 100:
            return ['percent_off value outside (0, 100]']
    elif discount_value == 0:
        return [f'{discount_type.value} value is 0']
    return []


def find_overlaps(
    items: list[tuple[uuid.UUID, datetime, datetime | None]],
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """返回每个促销在 items 内与之时间重叠的其他促销 ID（按 ID 排序，保证稳定）。"""
    result: dict[uuid.UUID, list[uuid.UUID]] = {}
    for pid, start, end in items:
        result[pid] = sorted(
            other_id
            for other_id, other_start, other_end in items
            if other_id != pid and windows_overlap(start, end, other_start, other_end)
        )
    return result


def _fill(
    public: PromotionPublic,
    promo: Promotion,
    as_of: datetime,
    product_count: int,
) -> None:
    """补充 UTC 时间、派生状态、关联商品数和数据警告；不改写数据库。"""
    starts = as_utc(promo.starts_at)
    ends = as_utc(promo.ends_at) if promo.ends_at is not None else None
    public.starts_at = starts
    public.ends_at = ends
    public.updated_at = as_utc(promo.updated_at)
    state = derive_time_state(starts, ends, as_of)
    public.time_state = state
    public.product_count = product_count
    warnings = status_warnings(promo.status, state)
    warnings += discount_warnings(promo.discount_type, promo.discount_value)
    if product_count == 0:
        warnings.append('no associated products')
    public.data_warnings = warnings


def _product_counts(
    session: Session,
    owner_id: uuid.UUID,
    promotion_ids: list[uuid.UUID],
    *,
    view_all: bool = False,
) -> dict[uuid.UUID, int]:
    if not promotion_ids:
        return {}
    conditions = [col(PromotionProduct.promotion_id).in_(promotion_ids)]
    if not view_all:
        conditions.insert(0, PromotionProduct.owner_id == owner_id)
    rows = session.exec(
        select(PromotionProduct.promotion_id, func.count())
        .where(*conditions)
        .group_by(PromotionProduct.promotion_id)
    ).all()
    return dict(rows)


def _window_conditions(start: datetime, end: datetime) -> list:
    # 促销 [starts_at, ends_at) 与查询窗 [start, end) 重叠；ends_at 为 NULL 视为无结束
    return [
        col(Promotion.starts_at) < end,
        col(Promotion.ends_at).is_(None) | (col(Promotion.ends_at) > start),
    ]


def list_promotions(
    *,
    session: Session,
    owner_id: uuid.UUID,
    start: datetime | None = None,
    end: datetime | None = None,
    status: PromotionStatus | None = None,
    skip: int = 0,
    limit: int = 20,
    as_of: datetime | None = None,
    view_all: bool = False,
) -> tuple[list[PromotionPublic], int]:
    """促销列表，只返回当前 owner 的记录；start 与 end 必须同时给出或同时缺省。"""
    if (start is None) != (end is None):
        raise PromotionRangeError('start and end must be provided together')
    conditions = [] if view_all else [Promotion.owner_id == owner_id]
    if start is not None and end is not None:
        validate_window(start, end)
        conditions += _window_conditions(start, end)
    if status is not None:
        conditions.append(Promotion.status == status)
    as_of = as_of or datetime.now(UTC)
    limit = min(limit, MAX_PAGE_LIMIT)
    total = session.exec(
        select(func.count()).select_from(Promotion).where(*conditions)
    ).one()
    promos = session.exec(
        select(Promotion)
        .where(*conditions)
        .order_by(col(Promotion.starts_at), col(Promotion.id))
        .offset(skip)
        .limit(limit)
    ).all()
    counts = _product_counts(
        session, owner_id, [p.id for p in promos], view_all=view_all
    )
    data = []
    for promo in promos:
        public = PromotionPublic.model_validate(promo)
        _fill(public, promo, as_of, counts.get(promo.id, 0))
        data.append(public)
    return data, total


def get_promotion(
    *,
    session: Session,
    owner_id: uuid.UUID,
    promotion_id: uuid.UUID,
    as_of: datetime | None = None,
    view_all: bool = False,
) -> PromotionDetailPublic:
    """促销详情含关联商品 ID；不存在或属于其他 owner 抛 PromotionNotFoundError。"""
    promo = session.get(Promotion, promotion_id)
    if promo is None or (not view_all and promo.owner_id != owner_id):
        raise PromotionNotFoundError(promotion_id)
    product_conditions = [PromotionProduct.promotion_id == promotion_id]
    if not view_all:
        product_conditions.insert(0, PromotionProduct.owner_id == owner_id)
    product_ids = list(
        session.exec(
            select(PromotionProduct.product_id)
            .where(*product_conditions)
            .order_by(col(PromotionProduct.product_id))
        ).all()
    )
    detail = PromotionDetailPublic.model_validate(promo)
    detail.product_ids = product_ids
    _fill(detail, promo, as_of or datetime.now(UTC), len(product_ids))
    return detail


def list_product_promotions(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    statuses: list[PromotionStatus] | None = None,
    as_of: datetime | None = None,
    view_all: bool = False,
) -> ProductPromotionsPublic:
    """某商品在 [start, end) 内的促销背景。

    先校验商品归属（跨租户抛 ProductNotFoundError），再用 promotions 与
    promotion_products 的 owner_id 双重过滤。默认排除 draft / cancelled。
    重叠促销只标记 overlaps_with，不计算最终成交价。
    """
    validate_window(start, end)
    get_product(session=session, owner_id=owner_id, product_id=product_id, view_all=view_all)
    as_of = as_of or datetime.now(UTC)
    wanted = statuses if statuses else list(DEFAULT_STATUSES)
    conditions = [
        PromotionProduct.product_id == product_id,
        col(Promotion.status).in_(wanted),
        *_window_conditions(start, end),
    ]
    if not view_all:
        conditions = [
            Promotion.owner_id == owner_id,
            PromotionProduct.owner_id == owner_id,
            *conditions,
        ]
    promos = session.exec(
        select(Promotion)
        .join(PromotionProduct, col(PromotionProduct.promotion_id) == Promotion.id)
        .where(*conditions)
        .order_by(col(Promotion.starts_at), col(Promotion.id))
        .limit(MAX_PAGE_LIMIT + 1)
    ).all()
    truncated = len(promos) > MAX_PAGE_LIMIT
    promos = promos[:MAX_PAGE_LIMIT]
    counts = _product_counts(
        session, owner_id, [p.id for p in promos], view_all=view_all
    )
    overlaps = find_overlaps(
        [
            (p.id, as_utc(p.starts_at), as_utc(p.ends_at) if p.ends_at else None)
            for p in promos
        ]
    )
    data = []
    for promo in promos:
        item = ProductPromotionPublic.model_validate(promo)
        _fill(item, promo, as_of, counts.get(promo.id, 0))
        item.overlaps_with = overlaps[promo.id]
        data.append(item)
    return ProductPromotionsPublic(
        product_id=product_id,
        window_start=start,
        window_end=end,
        as_of=as_of,
        data=data,
        count=len(data),
        has_overlap=any(item.overlaps_with for item in data),
        truncated=truncated,
    )
