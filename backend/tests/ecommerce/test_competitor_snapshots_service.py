"""EC-021 竞品价格快照 Service 测试。

覆盖：金额精度、空值、价格/币种校验、幂等不覆盖、来源冲突、快照时间、跨租户、归档。
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import Session

from app.domains.competitors.service import (
    ArchivedTargetError,
    CompetitorProductNotFoundError,
    archive_competitor_product,
)
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.domains.competitors.snapshot_service import (
    FutureObservationError,
    SnapshotRangeError,
    list_snapshot_history,
    record_snapshot,
)
from app.models_ecommerce import SnapshotStatus, SourceType
from tests.ecommerce.test_competitors_api import new_competitor, new_cp, tenant

T0 = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
END = T0 + timedelta(days=30)


def make(**kw) -> SnapshotWrite:
    base = {
        "observed_at": T0,
        "price": Decimal("99.99"),
        "currency": "CNY",
        "source_type": SourceType.provider,
        "source_ref": "src-a",
    }
    base.update(kw)
    return SnapshotWrite(**base)


def history(db: Session, owner: uuid.UUID, cp: str, **kw):
    return list_snapshot_history(
        session=db, owner_id=owner, competitor_product_id=uuid.UUID(cp),
        start=T0 - timedelta(days=1), end=END, **kw,
    )


def test_decimal_precision_and_source_traceability(client: TestClient, db: Session) -> None:
    with tenant(client, db, "prec") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        src_updated = T0 - timedelta(hours=3)
        r = record_snapshot(
            session=db, owner_id=user.id, competitor_product_id=uuid.UUID(cp["id"]),
            data=make(
                price=Decimal("99.99"), list_price=Decimal("129.10"),
                rating=Decimal("4.75"), review_count=1200, source_updated_at=src_updated,
            ),
        )
        assert r.outcome == "inserted"
        rows, total = history(db, user.id, cp["id"])
        s = rows[0]
        assert total == 1
        assert s.price == Decimal("99.99") and s.list_price == Decimal("129.10")
        assert s.rating == Decimal("4.75") and s.review_count == 1200
        assert s.source_updated_at == src_updated
        assert s.source_type == SourceType.provider and s.source_ref == "src-a"
        assert s.collected_at.tzinfo is not None and s.observed_at == T0


def test_missing_fields_stay_null(client: TestClient, db: Session) -> None:
    with tenant(client, db, "null") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        record_snapshot(
            session=db, owner_id=user.id, competitor_product_id=uuid.UUID(cp["id"]),
            data=make(price=None, status=SnapshotStatus.missing, source_ref=None),
        )
        s = history(db, user.id, cp["id"])[0][0]
        assert s.price is None and s.list_price is None
        assert s.rating is None and s.review_count is None and s.source_updated_at is None
        assert s.conflict is False


@pytest.mark.parametrize(
    "kw",
    [
        {"price": Decimal("0")},
        {"price": Decimal("-1.00")},
        {"list_price": Decimal("0")},
        {"price": Decimal("50"), "list_price": Decimal("40")},
        {"currency": "RMB1"},
        {"currency": ""},
        {"observed_at": datetime(2026, 11, 1)},
        {"source_updated_at": datetime(2026, 11, 1)},
        {"source_ref": "a\nb"},
        {"source_ref": "x" * 513},
        {"rating": Decimal("5.01")},
        {"review_count": -1},
        {"status": SnapshotStatus.error},  # 非 ok 不得携带价格
    ],
)
def test_invalid_input_rejected(kw: dict) -> None:
    with pytest.raises(ValidationError):
        make(**kw)


def test_currency_required_and_normalized() -> None:
    with pytest.raises(ValidationError):
        SnapshotWrite(observed_at=T0, price=Decimal("1"), source_type=SourceType.provider)
    assert make(currency=" usd ").currency == "USD"


def test_idempotent_never_overwrites(client: TestClient, db: Session) -> None:
    with tenant(client, db, "idem") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        cid = uuid.UUID(cp["id"])
        first = record_snapshot(session=db, owner_id=user.id, competitor_product_id=cid, data=make())
        again = record_snapshot(session=db, owner_id=user.id, competitor_product_id=cid, data=make())
        assert again.outcome == "skipped" and again.snapshot_id == first.snapshot_id
        assert again.differs is False
        diff = record_snapshot(
            session=db, owner_id=user.id, competitor_product_id=cid,
            data=make(price=Decimal("79.00")),
        )
        assert diff.outcome == "skipped" and diff.differs is True
        rows, total = history(db, user.id, cp["id"])
        assert total == 1 and rows[0].price == Decimal("99.99")


def test_multi_source_conflict_flagged_not_merged(client: TestClient, db: Session) -> None:
    with tenant(client, db, "conf") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        cid = uuid.UUID(cp["id"])
        for ref, price in (("src-a", "99.99"), ("src-b", "89.99")):
            record_snapshot(
                session=db, owner_id=user.id, competitor_product_id=cid,
                data=make(source_ref=ref, price=Decimal(price)),
            )
        # 另一时刻两个来源价格一致：不算冲突
        for ref in ("src-a", "src-b"):
            record_snapshot(
                session=db, owner_id=user.id, competitor_product_id=cid,
                data=make(observed_at=T0 + timedelta(days=1), source_ref=ref, price=Decimal("95.00")),
            )
        rows, total = history(db, user.id, cp["id"])
        assert total == 4
        assert [r.conflict for r in rows] == [True, True, False, False]


def test_out_of_order_arrival_sorted_by_observed_at(client: TestClient, db: Session) -> None:
    with tenant(client, db, "order") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        cid = uuid.UUID(cp["id"])
        for d in (5, 1, 3):
            record_snapshot(
                session=db, owner_id=user.id, competitor_product_id=cid,
                data=make(observed_at=T0 + timedelta(days=d), source_ref=f"d{d}"),
            )
        rows, _ = history(db, user.id, cp["id"])
        assert [r.observed_at for r in rows] == [T0 + timedelta(days=d) for d in (1, 3, 5)]
        page, total = history(db, user.id, cp["id"], skip=1, limit=1)
        assert total == 3 and len(page) == 1 and page[0].observed_at == T0 + timedelta(days=3)


def test_future_observation_rejected(client: TestClient, db: Session) -> None:
    with tenant(client, db, "future") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        with pytest.raises(FutureObservationError):
            record_snapshot(
                session=db, owner_id=user.id, competitor_product_id=uuid.UUID(cp["id"]),
                data=make(observed_at=datetime.now(UTC) + timedelta(hours=1)),
            )


def test_range_validation(client: TestClient, db: Session) -> None:
    with tenant(client, db, "range") as (user, h):
        cp = uuid.UUID(new_cp(client, h, new_competitor(client, h)["id"])["id"])
        for start, end in (
            (T0, T0),
            (T0 + timedelta(days=1), T0),
            (T0, T0 + timedelta(days=400)),
            (datetime(2026, 11, 1), END),
        ):
            with pytest.raises(SnapshotRangeError):
                list_snapshot_history(
                    session=db, owner_id=user.id, competitor_product_id=cp, start=start, end=end
                )


def test_cross_tenant_not_found(client: TestClient, db: Session) -> None:
    with tenant(client, db, "ta") as (a, ha), tenant(client, db, "tb") as (b, _):
        cp = new_cp(client, ha, new_competitor(client, ha)["id"])
        cid = uuid.UUID(cp["id"])
        record_snapshot(session=db, owner_id=a.id, competitor_product_id=cid, data=make())
        with pytest.raises(CompetitorProductNotFoundError):
            history(db, b.id, cp["id"])
        with pytest.raises(CompetitorProductNotFoundError):
            record_snapshot(session=db, owner_id=b.id, competitor_product_id=cid, data=make(source_ref="x"))
        assert history(db, a.id, cp["id"])[1] == 1


def test_archived_keeps_history_but_rejects_writes(client: TestClient, db: Session) -> None:
    with tenant(client, db, "arch") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        cid = uuid.UUID(cp["id"])
        record_snapshot(session=db, owner_id=user.id, competitor_product_id=cid, data=make())
        archive_competitor_product(session=db, owner_id=user.id, competitor_product_id=cid)
        assert history(db, user.id, cp["id"])[1] == 1
        with pytest.raises(ArchivedTargetError):
            record_snapshot(
                session=db, owner_id=user.id, competitor_product_id=cid,
                data=make(observed_at=T0 + timedelta(days=1)),
            )
