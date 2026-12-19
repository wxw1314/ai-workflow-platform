"""竞品价格变化与价差分析 Service（EC-027）。

口径：
- 变化点：时间上相邻的两条 status=ok 且 price 非空的快照，默认取最近两条；
  乱序到达不影响选择（按 observed_at 排序）。
- 价差：自有商品当前标价 products.list_price 减去竞品最新 ok 快照价；
  正数表示自有价更高。
- 金额差 ROUND_HALF_UP 到分，比率 ROUND_HALF_UP 到 0.0001；
  基价为 0 时比率不可计算，币种不同不相减，均不以 0 冒充结果。
- 新鲜度以 collected_at 计算，阈值随响应回传，便于独立复算。
- 只读：本 Service 不写库、不访问网络；所有查询强制带 owner_id。
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlmodel import Session, select

from app.domains.competitors.analysis_schemas import (
    PriceChange,
    PriceGapItem,
    ProductPriceGap,
    SnapshotPoint,
)
from app.domains.competitors.service import get_competitor_product
from app.domains.competitors.snapshot_service import conflict_times
from app.domains.products.service import get_product
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorProductLink,
    CompetitorSnapshot,
    LinkStatus,
    ProductStatus,
    SnapshotStatus,
)

# 单次价差分析最多对比的竞品商品数；超过直接拒绝，不静默截断
MAX_COMPARE_ITEMS = 20
# 采集时间超过该阈值即视为过期；库中无产品定义，先固化为常量并随响应回传
FRESHNESS_THRESHOLD = timedelta(days=7)

CENT = Decimal("0.01")
RATE = Decimal("0.0001")

CAUSAL_LIMITATION = (
    "price change and price gap are price facts only; "
    "they are not evidence of a causal sales impact"
)
OWN_PRICE_LIMITATION = (
    "own price is the current products.list_price; "
    "the platform stores no own price history"
)
LINK_LIMITATION = (
    "competitor links are manual mappings; "
    "no homogeneity or confidence score is available"
)


class SnapshotNotFoundError(Exception):
    """快照不存在、不属于该竞品商品或不属于当前租户。"""


class InvalidComparisonError(ValueError):
    """显式对比参数非法：必须成对提供、不能相同、基期不得晚于现期。"""


class CompareLimitError(ValueError):
    """关联的竞品商品数超过单次对比上限。"""


def _as_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def _amount(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _rate(value: Decimal) -> Decimal:
    return value.quantize(RATE, rounding=ROUND_HALF_UP)


def _snapshot_point(
    session: Session,
    owner_id: uuid.UUID,
    snapshot: CompetitorSnapshot,
    now: datetime,
    *,
    view_all: bool = False,
) -> SnapshotPoint:
    observed_at = _as_utc(snapshot.observed_at)
    collected_at = _as_utc(snapshot.collected_at)
    age = max(0, int((now - collected_at).total_seconds()))
    conflicts = conflict_times(
        session,
        owner_id,
        snapshot.competitor_product_id,
        {observed_at},
        view_all=view_all,
    )
    return SnapshotPoint(
        snapshot_id=snapshot.id,
        price=snapshot.price,
        list_price=snapshot.list_price,
        currency=snapshot.currency,
        status=snapshot.status,
        observed_at=observed_at,
        collected_at=collected_at,
        source_type=snapshot.source_type,
        source_ref=snapshot.source_ref,
        conflict=observed_at in conflicts and snapshot.status == SnapshotStatus.ok,
        age_seconds=age,
        is_stale=timedelta(seconds=age) > FRESHNESS_THRESHOLD,
    )


def _point_limitations(point: SnapshotPoint) -> list[str]:
    notes: list[str] = []
    if point.is_stale:
        notes.append(
            "stale snapshot: collected_at is older than the freshness threshold"
        )
    if point.conflict:
        notes.append(
            "source conflict: multiple sources reported different prices at the "
            "same observed_at; no source was chosen automatically"
        )
    lag = point.collected_at - point.observed_at
    if lag > FRESHNESS_THRESHOLD:
        notes.append(
            "collection lag: collected_at is much later than observed_at; "
            "the price may have changed before it was collected"
        )
    return notes


def _get_snapshot(
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    *,
    view_all: bool = False,
) -> CompetitorSnapshot:
    snapshot = session.get(CompetitorSnapshot, snapshot_id)
    if (
        snapshot is None
        or (not view_all and snapshot.owner_id != owner_id)
        or snapshot.competitor_product_id != competitor_product_id
    ):
        raise SnapshotNotFoundError(snapshot_id)
    return snapshot


def _latest_priced_ok_snapshots(
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    limit: int,
    *,
    view_all: bool = False,
) -> list[CompetitorSnapshot]:
    """按观测时间倒序取 status=ok 且价格非空的快照；缺失不补 0。"""
    conditions = [
        CompetitorSnapshot.competitor_product_id == competitor_product_id,
        CompetitorSnapshot.status == SnapshotStatus.ok,
        CompetitorSnapshot.price.is_not(None),  # type: ignore[union-attr]
    ]
    if not view_all:
        conditions.insert(0, CompetitorSnapshot.owner_id == owner_id)
    stmt = (
        select(CompetitorSnapshot)
        .where(*conditions)
        .order_by(
            CompetitorSnapshot.observed_at.desc(),  # type: ignore[attr-defined]
            CompetitorSnapshot.collected_at.desc(),  # type: ignore[attr-defined]
            CompetitorSnapshot.id.desc(),  # type: ignore[attr-defined]
        )
        .limit(limit)
    )
    return list(session.exec(stmt).all())


def compute_price_change(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    base_snapshot_id: uuid.UUID | None = None,
    current_snapshot_id: uuid.UUID | None = None,
    now: datetime | None = None,
    view_all: bool = False,
) -> PriceChange:
    """计算两个快照间的绝对变化、百分比变化和采集间隔。

    - 默认取最近两条 ok 快照；也可显式指定基期/现期快照 ID。
    - 跨租户或快照不属于该竞品商品抛 SnapshotNotFoundError。
    - 显式参数非法抛 InvalidComparisonError。
    """
    get_competitor_product(
        session=session,
        owner_id=owner_id,
        competitor_product_id=competitor_product_id,
        view_all=view_all,
    )
    now = _as_utc(now or datetime.now(UTC))
    threshold_seconds = int(FRESHNESS_THRESHOLD.total_seconds())

    if (base_snapshot_id is None) != (current_snapshot_id is None):
        raise InvalidComparisonError(
            "base_snapshot_id and current_snapshot_id must be provided together"
        )

    if base_snapshot_id is not None and current_snapshot_id is not None:
        base = _get_snapshot(
            session,
            owner_id,
            competitor_product_id,
            base_snapshot_id,
            view_all=view_all,
        )
        current = _get_snapshot(
            session,
            owner_id,
            competitor_product_id,
            current_snapshot_id,
            view_all=view_all,
        )
        if base.id == current.id:
            raise InvalidComparisonError("base and current snapshot must differ")
        if _as_utc(base.observed_at) > _as_utc(current.observed_at):
            raise InvalidComparisonError(
                "base snapshot must not be observed later than current snapshot"
            )
        pair = [base, current]
    else:
        pair = list(
            reversed(
                _latest_priced_ok_snapshots(
                    session,
                    owner_id,
                    competitor_product_id,
                    2,
                    view_all=view_all,
                )
            )
        )

    if not pair:
        return PriceChange(
            competitor_product_id=competitor_product_id,
            status="not_computable",
            reason="no_data",
            is_stale=False,
            freshness_threshold_seconds=threshold_seconds,
            limitations=[
                "no ok snapshot with a price exists for this competitor product",
                CAUSAL_LIMITATION,
            ],
        )
    if len(pair) < 2:
        only = _snapshot_point(session, owner_id, pair[0], now, view_all=view_all)
        return PriceChange(
            competitor_product_id=competitor_product_id,
            status="not_computable",
            reason="insufficient_data",
            current=only,
            is_stale=only.is_stale,
            freshness_threshold_seconds=threshold_seconds,
            limitations=[
                "only one ok snapshot with a price exists; at least two are required",
                *_point_limitations(only),
                CAUSAL_LIMITATION,
            ],
        )

    base, current = pair
    base_point = _snapshot_point(session, owner_id, base, now, view_all=view_all)
    current_point = _snapshot_point(session, owner_id, current, now, view_all=view_all)
    limitations = [
        *_point_limitations(base_point),
        *_point_limitations(current_point),
        CAUSAL_LIMITATION,
    ]
    interval = int(
        (_as_utc(current.observed_at) - _as_utc(base.observed_at)).total_seconds()
    )

    def result(status: str, reason: str | None, **kw) -> PriceChange:
        return PriceChange(
            competitor_product_id=competitor_product_id,
            status=status,
            reason=reason,
            base=base_point,
            current=current_point,
            interval_seconds=interval,
            is_stale=current_point.is_stale,
            freshness_threshold_seconds=threshold_seconds,
            limitations=limitations,
            **kw,
        )

    if base.status != SnapshotStatus.ok or current.status != SnapshotStatus.ok:
        limitations.append("both snapshots must have status ok to be compared")
        return result("not_computable", "not_ok_snapshot")
    if base.price is None or current.price is None:
        limitations.append("both snapshots must carry a price to be compared")
        return result("not_computable", "missing_price")
    if base.currency != current.currency:
        limitations.append(
            f"currencies differ ({base.currency} vs {current.currency}); "
            "no conversion rule is defined, so no subtraction was performed"
        )
        return result("not_computable", "currency_mismatch")
    if _as_utc(base.observed_at) == _as_utc(current.observed_at):
        limitations.append(
            "both snapshots share the same observed_at; "
            "this is a source difference, not a time-based change"
        )
        return result("not_computable", "same_observed_at")
    if base_point.conflict or current_point.conflict:
        limitations.append(
            "source conflict: the price at one of the compared times is ambiguous; "
            "no source was chosen automatically"
        )
        return result("not_computable", "source_conflict")

    absolute = _amount(current.price - base.price)
    if base.price == 0:
        limitations.append(
            "base price is 0; the percentage change is not computable"
        )
        return result("not_computable", "zero_base", absolute_change=absolute)
    pct = _rate((current.price - base.price) / base.price)
    return result("computed", None, absolute_change=absolute, pct_change=pct)


def _gap_item(
    *,
    session: Session,
    owner_id: uuid.UUID,
    link: CompetitorProductLink,
    competitor_product: CompetitorProduct,
    competitor: Competitor | None,
    own_price: Decimal | None,
    own_currency: str,
    now: datetime,
    view_all: bool = False,
) -> PriceGapItem:
    latest_row = _latest_priced_ok_snapshots(
        session, owner_id, competitor_product.id, 1, view_all=view_all
    )
    latest = (
        _snapshot_point(session, owner_id, latest_row[0], now, view_all=view_all)
        if latest_row
        else None
    )
    limitations: list[str] = []

    def item(status: str, reason: str | None, **kw) -> PriceGapItem:
        return PriceGapItem(
            link_id=link.id,
            competitor_product_id=competitor_product.id,
            competitor_id=competitor_product.competitor_id,
            competitor_name=competitor.name if competitor else "",
            competitor_product_name=competitor_product.display_name,
            latest=latest,
            status=status,
            reason=reason,
            limitations=[*limitations, CAUSAL_LIMITATION],
            **kw,
        )

    if latest is not None:
        limitations.extend(_point_limitations(latest))
    if own_price is None:
        limitations.append("own product has no list_price")
        return item("not_computable", "own_price_missing")
    if latest is None or latest.price is None:
        limitations.append("no ok snapshot with a price exists")
        return item("not_computable", "no_ok_snapshot")
    if latest.conflict:
        limitations.append(
            "source conflict: the latest price is ambiguous; "
            "no source was chosen automatically"
        )
        return item("not_computable", "source_conflict")
    if own_currency != latest.currency:
        limitations.append(
            f"currencies differ ({own_currency} vs {latest.currency}); "
            "no conversion rule is defined, so no subtraction was performed"
        )
        return item("not_computable", "currency_mismatch")

    gap_amount = _amount(own_price - latest.price)
    if latest.price == 0:
        limitations.append(
            "competitor price is 0; the percentage gap is not computable"
        )
        return item("not_computable", "zero_base", gap_amount=gap_amount)
    gap_pct = _rate((own_price - latest.price) / latest.price)
    return item("computed", None, gap_amount=gap_amount, gap_pct=gap_pct)


def compute_price_gap(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    now: datetime | None = None,
    view_all: bool = False,
) -> ProductPriceGap:
    """自有商品当前标价与全部 active 关联竞品商品最新 ok 快照的价差。

    - 跨租户商品抛 ProductNotFoundError。
    - 关联数超过 MAX_COMPARE_ITEMS 抛 CompareLimitError，不静默截断。
    """
    product = get_product(
        session=session, owner_id=owner_id, product_id=product_id, view_all=view_all
    )
    now = _as_utc(now or datetime.now(UTC))

    link_conditions = [
        CompetitorProductLink.product_id == product_id,
        CompetitorProductLink.status == LinkStatus.active,
    ]
    if not view_all:
        link_conditions.insert(0, CompetitorProductLink.owner_id == owner_id)
    links = list(
        session.exec(
            select(CompetitorProductLink)
            .where(*link_conditions)
            .order_by(
                CompetitorProductLink.created_at,  # type: ignore[arg-type]
                CompetitorProductLink.id,  # type: ignore[arg-type]
            )
        ).all()
    )
    if len(links) > MAX_COMPARE_ITEMS:
        raise CompareLimitError(
            f"too many linked competitor products: {len(links)} > "
            f"{MAX_COMPARE_ITEMS}"
        )

    items: list[PriceGapItem] = []
    for link in links:
        competitor_product = session.get(CompetitorProduct, link.competitor_product_id)
        if competitor_product is None or (
            not view_all and competitor_product.owner_id != owner_id
        ):
            continue
        competitor = session.get(Competitor, competitor_product.competitor_id)
        items.append(
            _gap_item(
                session=session,
                owner_id=owner_id,
                link=link,
                competitor_product=competitor_product,
                competitor=competitor,
                own_price=product.list_price,
                own_currency=product.currency,
                now=now,
                view_all=view_all,
            )
        )

    limitations = [OWN_PRICE_LIMITATION, LINK_LIMITATION, CAUSAL_LIMITATION]
    if product.status == ProductStatus.archived:
        limitations.append("own product is archived")

    return ProductPriceGap(
        product_id=product.id,
        sku=product.sku,
        own_price=product.list_price,
        currency=product.currency,
        own_price_as_of=_as_utc(product.updated_at),
        freshness_threshold_seconds=int(FRESHNESS_THRESHOLD.total_seconds()),
        items=items,
        count=len(items),
        limitations=limitations,
    )
