"""竞品价格快照 Service（EC-021）：只追加写入、历史查询、来源冲突标记。

快照不可变：幂等键已存在则跳过，不覆盖；同一时刻多来源并存，不择一不合并。
Service 不依赖 FastAPI；所有读写先校验竞品商品归属并带 owner_id。
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func as sa_func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from app.domains.competitors.service import (
    ArchivedTargetError,
    get_competitor_product,
)
from app.domains.competitors.snapshot_schemas import (
    CompetitorSnapshotPublic,
    SnapshotWrite,
    SnapshotWriteResult,
)
from app.models_ecommerce import (
    CompetitorSnapshot,
    CompetitorStatus,
    SnapshotStatus,
)

MAX_PAGE_LIMIT = 100
MAX_RANGE_DAYS = 366
FUTURE_TOLERANCE = timedelta(minutes=5)


class SnapshotRangeError(ValueError):
    """历史查询时间范围非法：缺时区、起止颠倒或超过最大跨度。"""


class FutureObservationError(ValueError):
    """observed_at 晚于当前时间超过容差。"""


def _as_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def validate_history_range(start: datetime, end: datetime) -> None:
    if start.tzinfo is None or end.tzinfo is None:
        raise SnapshotRangeError("range bounds must be timezone-aware")
    if end <= start:
        raise SnapshotRangeError("end must be later than start")
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise SnapshotRangeError(f"range must not exceed {MAX_RANGE_DAYS} days")


def _price_key(s: CompetitorSnapshot) -> tuple:
    return (s.price, s.list_price, s.currency)


def _find_existing(
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    data: SnapshotWrite,
) -> CompetitorSnapshot | None:
    return session.exec(
        select(CompetitorSnapshot).where(
            CompetitorSnapshot.owner_id == owner_id,
            CompetitorSnapshot.competitor_product_id == competitor_product_id,
            CompetitorSnapshot.observed_at == data.observed_at,
            CompetitorSnapshot.source_type == data.source_type,
            sa_func.coalesce(CompetitorSnapshot.source_ref, "")
            == (data.source_ref or ""),
        )
    ).first()


def record_snapshot(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    data: SnapshotWrite,
) -> SnapshotWriteResult:
    """幂等追加一条快照；不覆盖已有记录。跨租户抛 CompetitorProductNotFoundError。"""
    item = get_competitor_product(
        session=session,
        owner_id=owner_id,
        competitor_product_id=competitor_product_id,
    )
    if item.status == CompetitorStatus.archived:
        raise ArchivedTargetError("competitor product is archived")
    if data.observed_at > datetime.now(UTC) + FUTURE_TOLERANCE:
        raise FutureObservationError("observed_at is in the future")

    existing = _find_existing(session, owner_id, item.id, data)
    if existing is not None:
        differs = (
            existing.price != data.price
            or existing.list_price != data.list_price
            or existing.currency != data.currency
            or existing.status != data.status
        )
        return SnapshotWriteResult(
            snapshot_id=existing.id, outcome="skipped", differs=differs
        )

    values = data.model_dump(exclude={"collected_at", "collection_run_id"})
    snapshot = CompetitorSnapshot(
        owner_id=owner_id, competitor_product_id=item.id, **values
    )
    if data.collected_at is not None:
        snapshot.collected_at = data.collected_at
    if data.collection_run_id is not None:
        snapshot.collection_run_id = data.collection_run_id
    try:
        with session.begin_nested():
            session.add(snapshot)
            session.flush()
    except IntegrityError:
        # 并发写入同一幂等键：按已存在处理
        existing = _find_existing(session, owner_id, item.id, data)
        if existing is None:
            raise
        return SnapshotWriteResult(
            snapshot_id=existing.id, outcome="skipped", differs=False
        )
    session.commit()
    return SnapshotWriteResult(snapshot_id=snapshot.id, outcome="inserted")


def conflict_times(
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    times: set[datetime],
    *,
    view_all: bool = False,
) -> set[datetime]:
    """同一 observed_at 下 ok 快照价格口径不止一种的时刻集合。"""
    if not times:
        return set()
    conditions = [
        CompetitorSnapshot.competitor_product_id == competitor_product_id,
        CompetitorSnapshot.observed_at.in_(times),  # type: ignore[attr-defined]
        CompetitorSnapshot.status == SnapshotStatus.ok,
    ]
    if not view_all:
        conditions.insert(0, CompetitorSnapshot.owner_id == owner_id)
    rows = session.exec(select(CompetitorSnapshot).where(*conditions)).all()
    keys: dict[datetime, set[tuple]] = {}
    for r in rows:
        keys.setdefault(_as_utc(r.observed_at), set()).add(_price_key(r))
    return {t for t, ks in keys.items() if len(ks) > 1}


def to_public(snapshot: CompetitorSnapshot, conflict: bool = False) -> CompetitorSnapshotPublic:
    public = CompetitorSnapshotPublic.model_validate(snapshot)
    public.observed_at = _as_utc(snapshot.observed_at)
    public.collected_at = _as_utc(snapshot.collected_at)
    if snapshot.source_updated_at is not None:
        public.source_updated_at = _as_utc(snapshot.source_updated_at)
    public.conflict = conflict and snapshot.status == SnapshotStatus.ok
    return public


def list_snapshot_history(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    skip: int = 0,
    limit: int = 31,
    status: SnapshotStatus | None = None,
    view_all: bool = False,
) -> tuple[list[CompetitorSnapshotPublic], int]:
    """按 observed_at 升序返回 [start, end) 内的快照；乱序到达不影响排序。

    缺失时间点不补行；已归档竞品商品的历史仍可查询；跨租户抛 CompetitorProductNotFoundError。
    """
    validate_history_range(start, end)
    get_competitor_product(
        session=session,
        owner_id=owner_id,
        competitor_product_id=competitor_product_id,
        view_all=view_all,
    )
    limit = min(limit, MAX_PAGE_LIMIT)
    conds = [
        CompetitorSnapshot.competitor_product_id == competitor_product_id,
        CompetitorSnapshot.observed_at >= start,
        CompetitorSnapshot.observed_at < end,
    ]
    if not view_all:
        conds.insert(0, CompetitorSnapshot.owner_id == owner_id)
    if status is not None:
        conds.append(CompetitorSnapshot.status == status)
    total = session.exec(
        select(func.count()).select_from(CompetitorSnapshot).where(*conds)
    ).one()
    rows = list(
        session.exec(
            select(CompetitorSnapshot)
            .where(*conds)
            .order_by(CompetitorSnapshot.observed_at, CompetitorSnapshot.id)  # type: ignore[arg-type]
            .offset(skip)
            .limit(limit)
        ).all()
    )
    conflicts = conflict_times(
        session,
        owner_id,
        competitor_product_id,
        {_as_utc(r.observed_at) for r in rows},
        view_all=view_all,
    )
    return [to_public(r, _as_utc(r.observed_at) in conflicts) for r in rows], total
