"""EC-027 竞品价格变化与价差分析 Service 测试。

覆盖：Decimal 精度、除零、币种不一致、同刻多来源、空值、乱序、新鲜度、
跨租户、归档、显式快照选择、关联状态与对比数量上限。
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.domains.competitors.analysis_service import (
    FRESHNESS_THRESHOLD,
    MAX_COMPARE_ITEMS,
    CompareLimitError,
    InvalidComparisonError,
    SnapshotNotFoundError,
    compute_price_change,
    compute_price_gap,
)
from app.domains.competitors.service import (
    CompetitorProductNotFoundError,
    archive_competitor_product,
    remove_link,
)
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.domains.competitors.snapshot_service import record_snapshot
from app.domains.products.service import ProductNotFoundError
from app.models_ecommerce import (
    CompetitorSnapshot,
    SnapshotStatus,
    SourceType,
)
from tests.ecommerce.test_competitor_links_api import link
from tests.ecommerce.test_competitors_api import API, new_competitor, new_cp, tenant

T0 = datetime(2026, 11, 1, tzinfo=UTC)
NOW = datetime(2026, 11, 10, tzinfo=UTC)


def new_product(
    client: TestClient,
    headers: dict,
    sku: str = "P1",
    list_price: str | None = None,
    currency: str = "CNY",
) -> dict:
    payload: dict = {
        "sku": sku,
        "platform": "taobao",
        "title": "自有商品",
        "currency": currency,
    }
    if list_price is not None:
        payload["list_price"] = list_price
    r = client.post(f"{API}/products/", json=payload, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def seed(
    db: Session,
    owner: uuid.UUID,
    cp_id: str,
    days: int,
    price: Decimal | None = Decimal("99.99"),
    **kw,
) -> uuid.UUID:
    base = {
        "observed_at": T0 + timedelta(days=days),
        "price": price,
        "currency": "CNY",
        "source_type": SourceType.provider,
        "source_ref": f"ref-{days}-{price}",
    }
    base.update(kw)
    result = record_snapshot(
        session=db,
        owner_id=owner,
        competitor_product_id=uuid.UUID(cp_id),
        data=SnapshotWrite(**base),
    )
    return result.snapshot_id


def raw_snapshot(
    db: Session,
    owner: uuid.UUID,
    cp_id: str,
    *,
    days: int,
    price: Decimal = Decimal("0.00"),
    currency: str = "CNY",
    status: SnapshotStatus = SnapshotStatus.ok,
    source_ref: str | None = None,
) -> uuid.UUID:
    """绕过 SnapshotWrite 的正数校验，直接落库以覆盖库里可能存在的 0 价数据。"""
    row = CompetitorSnapshot(
        owner_id=owner,
        competitor_product_id=uuid.UUID(cp_id),
        price=price if status == SnapshotStatus.ok else None,
        currency=currency,
        status=status,
        observed_at=T0 + timedelta(days=days),
        collected_at=T0 + timedelta(days=days),
        source_type=SourceType.manual,
        source_ref=source_ref,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row.id


def change(db: Session, owner: uuid.UUID, cp_id: str, **kw):
    return compute_price_change(
        session=db,
        owner_id=owner,
        competitor_product_id=uuid.UUID(cp_id),
        now=NOW,
        **kw,
    )


def gap(db: Session, owner: uuid.UUID, product_id: str, **kw):
    return compute_price_gap(
        session=db, owner_id=owner, product_id=uuid.UUID(product_id), now=NOW, **kw
    )


# ---------------------------------------------------------------- price change


def test_change_computed_with_decimal_precision(client: TestClient, db: Session) -> None:
    with tenant(client, db, "chg") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("99.99"))
        seed(db, user.id, cp["id"], 3, price=Decimal("89.50"))

        r = change(db, user.id, cp["id"])
        assert r.status == "computed"
        assert r.reason is None
        assert r.base is not None and r.current is not None
        assert r.base.price == Decimal("99.99")
        assert r.current.price == Decimal("89.50")
        # -10.49 / 99.99 = -0.104910... → -0.1049（ROUND_HALF_UP 到 4 位）
        assert r.absolute_change == Decimal("-10.49")
        assert r.pct_change == Decimal("-0.1049")
        assert r.interval_seconds == 3 * 86400
        assert r.is_stale is False


def test_zero_base_keeps_absolute_but_not_rate(client: TestClient, db: Session) -> None:
    with tenant(client, db, "zero") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        raw_snapshot(db, user.id, cp["id"], days=0, price=Decimal("0.00"))
        seed(db, user.id, cp["id"], 1, price=Decimal("50.00"))

        r = change(db, user.id, cp["id"])
        assert r.status == "not_computable"
        assert r.reason == "zero_base"
        assert r.absolute_change == Decimal("50.00")
        assert r.pct_change is None


def test_currency_mismatch_blocks_subtraction(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cur") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("99.99"), currency="CNY")
        seed(db, user.id, cp["id"], 1, price=Decimal("12.00"), currency="USD")

        r = change(db, user.id, cp["id"])
        assert r.status == "not_computable"
        assert r.reason == "currency_mismatch"
        assert r.absolute_change is None and r.pct_change is None
        assert r.base.currency == "CNY" and r.current.currency == "USD"


def test_same_observed_at_is_not_a_price_change(client: TestClient, db: Session) -> None:
    with tenant(client, db, "same") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("100.00"), source_ref="a")
        seed(db, user.id, cp["id"], 0, price=Decimal("90.00"), source_ref="b")

        r = change(db, user.id, cp["id"])
        assert r.status == "not_computable"
        assert r.reason == "same_observed_at"
        assert r.interval_seconds == 0
        assert r.absolute_change is None and r.pct_change is None


def test_missing_data_is_not_zero(client: TestClient, db: Session) -> None:
    with tenant(client, db, "nodata") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        r = change(db, user.id, cp["id"])
        assert r.status == "not_computable" and r.reason == "no_data"
        assert r.base is None and r.current is None
        assert r.absolute_change is None and r.pct_change is None

        seed(db, user.id, cp["id"], 0)
        r = change(db, user.id, cp["id"])
        assert r.reason == "insufficient_data"


def test_non_ok_and_null_price_snapshots_are_skipped(
    client: TestClient, db: Session
) -> None:
    with tenant(client, db, "skip") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("100.00"))
        seed(
            db, user.id, cp["id"], 1,
            price=None, status=SnapshotStatus.missing, source_ref="missing",
        )
        seed(
            db, user.id, cp["id"], 2,
            price=None, status=SnapshotStatus.error, source_ref="error",
        )
        seed(db, user.id, cp["id"], 3, price=Decimal("80.00"))

        r = change(db, user.id, cp["id"])
        assert r.base.price == Decimal("100.00")
        assert r.current.price == Decimal("80.00")
        assert r.absolute_change == Decimal("-20.00")


def test_out_of_order_arrival_uses_observed_at(client: TestClient, db: Session) -> None:
    with tenant(client, db, "order") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 2, price=Decimal("70.00"))
        seed(db, user.id, cp["id"], 0, price=Decimal("100.00"))
        seed(db, user.id, cp["id"], 1, price=Decimal("90.00"))

        r = change(db, user.id, cp["id"])
        assert r.base.price == Decimal("90.00")
        assert r.current.price == Decimal("70.00")
        assert r.absolute_change == Decimal("-20.00")
        assert r.interval_seconds == 86400


def test_staleness_uses_collected_at(client: TestClient, db: Session) -> None:
    with tenant(client, db, "stale") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("100.00"))
        seed(
            db, user.id, cp["id"], 1,
            price=Decimal("90.00"),
            collected_at=NOW - FRESHNESS_THRESHOLD - timedelta(hours=1),
        )

        r = change(db, user.id, cp["id"])
        assert r.status == "computed"
        assert r.is_stale is True
        assert r.current.is_stale is True
        assert any("stale" in x for x in r.limitations)


def test_source_conflict_blocks_change(client: TestClient, db: Session) -> None:
    with tenant(client, db, "confchg") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("100.00"), source_ref="a")
        seed(db, user.id, cp["id"], 0, price=Decimal("90.00"), source_ref="b")
        seed(db, user.id, cp["id"], 1, price=Decimal("80.00"), source_ref="c")

        r = change(db, user.id, cp["id"])
        assert r.status == "not_computable"
        assert r.reason == "source_conflict"
        assert r.absolute_change is None and r.pct_change is None
        assert any("conflict" in x for x in r.limitations)


def test_collection_lag_is_flagged(client: TestClient, db: Session) -> None:
    """观测时间与采集时间相差过大（晚采集）时提示，不能用采集时间冒充观测时间。"""
    with tenant(client, db, "lag") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(
            db, user.id, cp["id"], 0,
            price=Decimal("100.00"), collected_at=NOW,
        )
        seed(
            db, user.id, cp["id"], 1,
            price=Decimal("90.00"), collected_at=NOW,
        )

        r = change(db, user.id, cp["id"])
        assert r.status == "computed"
        assert r.is_stale is False
        assert any("collection lag" in x for x in r.limitations)


def test_explicit_snapshot_selection(client: TestClient, db: Session) -> None:
    with tenant(client, db, "pick") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        first = seed(db, user.id, cp["id"], 0, price=Decimal("100.00"))
        seed(db, user.id, cp["id"], 1, price=Decimal("90.00"))
        last = seed(db, user.id, cp["id"], 2, price=Decimal("80.00"))

        r = change(
            db, user.id, cp["id"],
            base_snapshot_id=first, current_snapshot_id=last,
        )
        assert r.base.price == Decimal("100.00")
        assert r.current.price == Decimal("80.00")
        assert r.absolute_change == Decimal("-20.00")
        assert r.interval_seconds == 2 * 86400


def test_explicit_selection_validation(client: TestClient, db: Session) -> None:
    with tenant(client, db, "pickbad") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        first = seed(db, user.id, cp["id"], 0, price=Decimal("100.00"))
        last = seed(db, user.id, cp["id"], 2, price=Decimal("80.00"))

        with pytest.raises(InvalidComparisonError):
            change(db, user.id, cp["id"], base_snapshot_id=first)
        with pytest.raises(InvalidComparisonError):
            change(
                db, user.id, cp["id"],
                base_snapshot_id=last, current_snapshot_id=first,
            )


def test_unknown_snapshot_id(client: TestClient, db: Session) -> None:
    with tenant(client, db, "nosnap") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("100.00"))
        seed(db, user.id, cp["id"], 1, price=Decimal("90.00"))
        with pytest.raises(SnapshotNotFoundError):
            change(
                db, user.id, cp["id"],
                base_snapshot_id=uuid.uuid4(), current_snapshot_id=uuid.uuid4(),
            )


def test_cross_tenant_is_not_found(client: TestClient, db: Session) -> None:
    with tenant(client, db, "tenant-a") as (owner_a, h_a):
        cp = new_cp(client, h_a, new_competitor(client, h_a)["id"])
        seed(db, owner_a.id, cp["id"], 0, price=Decimal("100.00"))
        seed(db, owner_a.id, cp["id"], 1, price=Decimal("90.00"))
        with tenant(client, db, "tenant-b") as (owner_b, _):
            with pytest.raises(CompetitorProductNotFoundError):
                change(db, owner_b.id, cp["id"])


def test_archived_competitor_product_history_still_computable(
    client: TestClient, db: Session
) -> None:
    with tenant(client, db, "arch") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("100.00"))
        seed(db, user.id, cp["id"], 1, price=Decimal("90.00"))
        archive_competitor_product(
            session=db, owner_id=user.id, competitor_product_id=uuid.UUID(cp["id"])
        )
        r = change(db, user.id, cp["id"])
        assert r.status == "computed"
        assert r.absolute_change == Decimal("-10.00")


# -------------------------------------------------------------------- price gap


def test_gap_computed_with_decimal_precision(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gap") as (user, h):
        product = new_product(client, h, sku="GAP1", list_price="100.00")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        link(client, h, cp["id"], product["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("79.99"))

        r = gap(db, user.id, product["id"])
        assert r.count == 1
        item = r.items[0]
        assert item.status == "computed" and item.reason is None
        assert item.gap_amount == Decimal("20.01")
        # 20.01 / 79.99 = 0.250156... → 0.2502
        assert item.gap_pct == Decimal("0.2502")
        assert item.latest.price == Decimal("79.99")
        assert item.latest.source_ref.startswith("ref-0")
        assert r.own_price == Decimal("100.00")
        assert any("list_price" in x for x in r.limitations)


def test_gap_own_price_missing(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gapown") as (user, h):
        product = new_product(client, h, sku="GAP2")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        link(client, h, cp["id"], product["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("79.99"))

        r = gap(db, user.id, product["id"])
        item = r.items[0]
        assert item.status == "not_computable"
        assert item.reason == "own_price_missing"
        assert item.gap_amount is None and item.gap_pct is None


def test_gap_currency_mismatch(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gapcur") as (user, h):
        product = new_product(client, h, sku="GAP3", list_price="100.00", currency="CNY")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        link(client, h, cp["id"], product["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("12.00"), currency="USD")

        item = gap(db, user.id, product["id"]).items[0]
        assert item.status == "not_computable"
        assert item.reason == "currency_mismatch"
        assert item.gap_amount is None and item.gap_pct is None


def test_gap_without_ok_snapshot(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gapnone") as (user, h):
        product = new_product(client, h, sku="GAP4", list_price="100.00")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        link(client, h, cp["id"], product["id"])
        seed(
            db, user.id, cp["id"], 0,
            price=None, status=SnapshotStatus.error, source_ref="err",
        )

        item = gap(db, user.id, product["id"]).items[0]
        assert item.status == "not_computable"
        assert item.reason == "no_ok_snapshot"
        assert item.latest is None


def test_gap_ignores_inactive_links(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gapoff") as (user, h):
        product = new_product(client, h, sku="GAP5", list_price="100.00")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        created = link(client, h, cp["id"], product["id"]).json()
        remove_link(
            session=db, owner_id=user.id,
            competitor_product_id=uuid.UUID(cp["id"]),
            link_id=uuid.UUID(created["id"]),
        )
        seed(db, user.id, cp["id"], 0, price=Decimal("50.00"))

        r = gap(db, user.id, product["id"])
        assert r.count == 0 and r.items == []


def test_gap_zero_competitor_price(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gapzero") as (user, h):
        product = new_product(client, h, sku="GAP6", list_price="100.00")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        link(client, h, cp["id"], product["id"])
        raw_snapshot(db, user.id, cp["id"], days=0, price=Decimal("0.00"))

        item = gap(db, user.id, product["id"]).items[0]
        assert item.status == "not_computable"
        assert item.reason == "zero_base"
        assert item.gap_amount == Decimal("100.00")
        assert item.gap_pct is None


def test_gap_marks_conflict(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gapconf") as (user, h):
        product = new_product(client, h, sku="GAP7", list_price="100.00")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        link(client, h, cp["id"], product["id"])
        seed(db, user.id, cp["id"], 0, price=Decimal("50.00"), source_ref="a")
        seed(db, user.id, cp["id"], 0, price=Decimal("60.00"), source_ref="b")

        item = gap(db, user.id, product["id"]).items[0]
        assert item.latest is not None and item.latest.conflict is True
        # 同刻多来源价格矛盾时不择一计算价差
        assert item.status == "not_computable"
        assert item.reason == "source_conflict"
        assert any("conflict" in x for x in item.limitations)


def test_gap_limit_and_missing_product(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gaplim") as (user, h):
        product = new_product(client, h, sku="GAP8", list_price="100.00")
        competitor = new_competitor(client, h)
        for i in range(MAX_COMPARE_ITEMS + 1):
            cp = new_cp(client, h, competitor["id"], ext=f"L{i}")
            link(client, h, cp["id"], product["id"])
        with pytest.raises(CompareLimitError):
            gap(db, user.id, product["id"])

    with tenant(client, db, "gapmiss") as (user, _):
        with pytest.raises(ProductNotFoundError):
            gap(db, user.id, str(uuid.uuid4()))


def test_gap_cross_tenant_product_is_not_found(client: TestClient, db: Session) -> None:
    with tenant(client, db, "gap-ta") as (_, h):
        product = new_product(client, h, sku="GAP9", list_price="100.00")
        with tenant(client, db, "gap-tb") as (other, _):
            with pytest.raises(ProductNotFoundError):
                gap(db, other.id, product["id"])
