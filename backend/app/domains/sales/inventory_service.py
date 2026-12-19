"""库存快照 Service（EC-013）：采集延迟、当前库存、历史查询、幂等导入。

口径：库存是时间点事实，只追加不覆盖；NULL 表示库存未知，不等于 0；
当前库存取 observed_at <= 查询时刻的最新快照，晚到的旧快照不改变当前库存。
Service 不依赖 FastAPI；所有查询先校验商品归属并带 owner_id。
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from app.domains.products.service import get_product
from app.domains.sales.inventory_schemas import (
    CurrentInventoryPublic,
    InventoryImportIssue,
    InventoryImportReport,
    InventorySnapshotImport,
    InventorySnapshotPublic,
)
from app.models_ecommerce import InventorySnapshot, Product, SourceType

MAX_PAGE_LIMIT = 100
MAX_RANGE_DAYS = 366
MAX_IMPORT_ROWS = 1000
# 采集延迟阈值：collected_at - observed_at 超过该值标记为 delayed
DELAY_THRESHOLD = timedelta(hours=24)
# observed_at 晚于当前时间超过该容差则拒绝
FUTURE_TOLERANCE = timedelta(minutes=5)


class InventoryRangeError(ValueError):
    """历史查询时间范围非法：起止颠倒、为空、缺少时区或超过最大跨度。"""


def _require_aware(ts: datetime, name: str) -> None:
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError(f'{name} must be timezone-aware')


def classify_delay(
    observed_at: datetime, collected_at: datetime | None
) -> tuple[int | None, str]:
    """返回 (延迟秒数, 状态)。collected_at 缺失为 (None, 'unknown')，不当作 0。

    延迟恰好等于阈值仍为 on_time，超过才是 delayed；采集早于观测不算延迟。
    """
    _require_aware(observed_at, 'observed_at')
    if collected_at is None:
        return None, 'unknown'
    _require_aware(collected_at, 'collected_at')
    delta = collected_at - observed_at
    status = 'delayed' if delta > DELAY_THRESHOLD else 'on_time'
    return int(delta.total_seconds()), status


def is_future_observation(observed_at: datetime, now: datetime) -> bool:
    """observed_at 晚于 now 超过 FUTURE_TOLERANCE 时为 True。"""
    _require_aware(observed_at, 'observed_at')
    _require_aware(now, 'now')
    return observed_at > now + FUTURE_TOLERANCE


def stock_status(quantity_on_hand: int | None) -> str:
    """None 为 unknown；0 是已知的零库存，状态为 known。"""
    return 'unknown' if quantity_on_hand is None else 'known'


def validate_history_range(start: datetime, end: datetime) -> None:
    """半开区间 [start, end) 校验：带时区、end 晚于 start、跨度不超过上限。"""
    if start.tzinfo is None or end.tzinfo is None:
        raise InventoryRangeError('range bounds must be timezone-aware')
    if end <= start:
        raise InventoryRangeError('end must be later than start')
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise InventoryRangeError(f'range must not exceed {MAX_RANGE_DAYS} days')


def to_public(snapshot: InventorySnapshot) -> InventorySnapshotPublic:
    """ORM 行转输出，附采集延迟；数据库读出的时间戳按 UTC 处理。"""
    observed = _as_utc(snapshot.observed_at)
    collected = (
        _as_utc(snapshot.collected_at) if snapshot.collected_at is not None else None
    )
    seconds, status = classify_delay(observed, collected)
    public = InventorySnapshotPublic.model_validate(snapshot)
    public.collection_delay_seconds = seconds
    public.delay_status = status
    return public


def _as_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def list_inventory_history(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    start: datetime,
    end: datetime,
    skip: int = 0,
    limit: int = 31,
    view_all: bool = False,
) -> tuple[list[InventorySnapshot], int]:
    """按 observed_at 升序返回 [start, end) 内的快照；乱序到达不影响排序。

    缺失的时间点不补行。跨租户抛 ProductNotFoundError。
    """
    validate_history_range(start, end)
    get_product(session=session, owner_id=owner_id, product_id=product_id, view_all=view_all)
    limit = min(limit, MAX_PAGE_LIMIT)
    conditions = [
        InventorySnapshot.product_id == product_id,
        InventorySnapshot.observed_at >= start,
        InventorySnapshot.observed_at < end,
    ]
    if not view_all:
        conditions.append(InventorySnapshot.owner_id == owner_id)
    total = session.exec(
        select(func.count()).select_from(InventorySnapshot).where(*conditions)
    ).one()
    stmt = (
        select(InventorySnapshot)
        .where(*conditions)
        .order_by(InventorySnapshot.observed_at, InventorySnapshot.id)  # type: ignore[arg-type]
        .offset(skip)
        .limit(limit)
    )
    return list(session.exec(stmt).all()), total


def get_current_inventory(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    as_of: datetime | None = None,
    view_all: bool = False,
) -> CurrentInventoryPublic:
    """当前库存 = observed_at <= as_of 的最新快照。

    最新快照数量为 NULL 时状态为 unknown，不回退成 0，并附最近一次已知数量；
    没有任何快照时状态为 no_data。
    """
    as_of = as_of or datetime.now(UTC)
    _require_aware(as_of, 'as_of')
    get_product(session=session, owner_id=owner_id, product_id=product_id, view_all=view_all)
    base = [
        InventorySnapshot.product_id == product_id,
        InventorySnapshot.observed_at <= as_of,
    ]
    if not view_all:
        base.append(InventorySnapshot.owner_id == owner_id)
    latest = session.exec(
        select(InventorySnapshot)
        .where(*base)
        .order_by(InventorySnapshot.observed_at.desc())  # type: ignore[attr-defined]
        .limit(1)
    ).first()
    if latest is None:
        return CurrentInventoryPublic(
            product_id=product_id, as_of=as_of, status='no_data'
        )
    public = to_public(latest)
    result = CurrentInventoryPublic(
        product_id=product_id,
        as_of=as_of,
        status=stock_status(latest.quantity_on_hand),
        quantity_on_hand=latest.quantity_on_hand,
        observed_at=public.observed_at,
        collection_delay_seconds=public.collection_delay_seconds,
        delay_status=public.delay_status,
    )
    if latest.quantity_on_hand is None:
        known = session.exec(
            select(InventorySnapshot)
            .where(*base, InventorySnapshot.quantity_on_hand.is_not(None))  # type: ignore[union-attr]
            .order_by(InventorySnapshot.observed_at.desc())  # type: ignore[attr-defined]
            .limit(1)
        ).first()
        if known is not None:
            result.last_known_quantity = known.quantity_on_hand
            result.last_known_observed_at = _as_utc(known.observed_at)
    return result


# --- SECTION: query done ---

def _issue(row: InventorySnapshotImport, message: str) -> InventoryImportIssue:
    return InventoryImportIssue(
        product_sku=row.product_sku, observed_at=row.observed_at, message=message
    )


def _check_row(row: InventorySnapshotImport, now: datetime) -> str | None:
    """返回拒绝原因；None 表示通过。"""
    if row.observed_at.tzinfo is None or row.observed_at.utcoffset() is None:
        return 'observed_at must be timezone-aware'
    if row.collected_at is not None and (
        row.collected_at.tzinfo is None or row.collected_at.utcoffset() is None
    ):
        return 'collected_at must be timezone-aware'
    if is_future_observation(row.observed_at, now):
        return 'observed_at is in the future'
    return None


def import_inventory_snapshots(
    *,
    session: Session,
    owner_id: uuid.UUID,
    rows: list[InventorySnapshotImport],
) -> InventoryImportReport:
    """幂等导入。(owner, product, observed_at) 已存在则跳过，不覆盖。

    已存在记录的数量或仓库与导入行不同时，在 conflicts 中标记，不更新。
    商品按 (owner_id, platform, sku) 查找，不存在或属于其他租户则拒绝该行。
    单行失败只拒绝该行；缺失数量保持 NULL，不填 0。
    """
    if len(rows) > MAX_IMPORT_ROWS:
        raise ValueError(f'at most {MAX_IMPORT_ROWS} rows per import')
    report = InventoryImportReport()
    now = datetime.now(UTC)
    products: dict[tuple[str, str], Product | None] = {}
    for row in rows:
        reason = _check_row(row, now)
        if reason is not None:
            report.rejected.append(_issue(row, reason))
            continue
        key = (row.platform.value, row.product_sku)
        if key not in products:
            products[key] = session.exec(
                select(Product).where(
                    Product.owner_id == owner_id,
                    Product.platform == row.platform,
                    Product.sku == row.product_sku,
                )
            ).first()
        product = products[key]
        if product is None:
            report.rejected.append(_issue(row, 'product not found'))
            continue
        existing = session.exec(
            select(InventorySnapshot).where(
                InventorySnapshot.owner_id == owner_id,
                InventorySnapshot.product_id == product.id,
                InventorySnapshot.observed_at == row.observed_at,
            )
        ).first()
        if existing is not None:
            report.skipped += 1
            if (
                existing.quantity_on_hand != row.quantity_on_hand
                or existing.warehouse != row.warehouse
            ):
                report.conflicts.append(
                    _issue(row, 'existing snapshot differs; kept unchanged')
                )
            continue
        try:
            with session.begin_nested():
                session.add(
                    InventorySnapshot(
                        owner_id=owner_id,
                        product_id=product.id,
                        quantity_on_hand=row.quantity_on_hand,
                        observed_at=row.observed_at,
                        warehouse=row.warehouse,
                        collected_at=row.collected_at,
                        source_ref=row.source_ref,
                        source_type=SourceType.import_,
                    )
                )
                session.flush()
        except IntegrityError:
            report.rejected.append(_issue(row, 'database constraint violation'))
            continue
        report.inserted += 1
        _, delay_status = classify_delay(row.observed_at, row.collected_at)
        if delay_status == 'delayed':
            report.warnings.append(_issue(row, 'snapshot collected with delay'))
        elif delay_status == 'unknown':
            report.warnings.append(_issue(row, 'collected_at missing; delay unknown'))
    session.commit()
    return report
