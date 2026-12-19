"""EC-027 竞品价格变化与价差分析 API 测试。

覆盖：只读、证据可追溯（来源/采集时间/限制说明）、跨租户 404、
参数校验 422、对比数量上限 422、无写接口。
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.domains.competitors.analysis_service import MAX_COMPARE_ITEMS
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.domains.competitors.snapshot_service import record_snapshot
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorProductLink,
    Platform,
    SourceType,
)
from tests.ecommerce.test_competitor_links_api import link
from tests.ecommerce.test_competitors_api import API, new_competitor, new_cp, tenant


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
    *,
    price: Decimal,
    observed_at: datetime,
    source_ref: str = "src",
    currency: str = "CNY",
) -> uuid.UUID:
    result = record_snapshot(
        session=db,
        owner_id=owner,
        competitor_product_id=uuid.UUID(cp_id),
        data=SnapshotWrite(
            observed_at=observed_at,
            price=price,
            currency=currency,
            source_type=SourceType.provider,
            source_ref=source_ref,
            collected_at=observed_at + timedelta(minutes=5),
        ),
    )
    return result.snapshot_id


def change_url(cp_id: str) -> str:
    return f"{API}/competitor-products/{cp_id}/price-change"


def gap_url(product_id: str) -> str:
    return f"{API}/products/{product_id}/price-gap"


def test_price_change_returns_evidence(client: TestClient, db: Session) -> None:
    with tenant(client, db, "api-chg") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        now = datetime.now(UTC)
        seed(db, user.id, cp["id"], price=Decimal("100.00"),
             observed_at=now - timedelta(days=2), source_ref="old")
        seed(db, user.id, cp["id"], price=Decimal("90.00"),
             observed_at=now - timedelta(days=1), source_ref="new")

        r = client.get(change_url(cp["id"]), headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "computed"
        assert body["absolute_change"] == "-10.00"
        assert body["pct_change"] == "-0.1000"
        assert body["interval_seconds"] == 86400
        assert body["base"]["source_ref"] == "old"
        assert body["current"]["source_ref"] == "new"
        assert body["current"]["source_type"] == "provider"
        assert body["current"]["observed_at"] and body["current"]["collected_at"]
        assert body["freshness_threshold_seconds"] > 0
        assert any("causal" in x or "因果" in x for x in body["limitations"])


def test_price_change_explicit_snapshot_params(client: TestClient, db: Session) -> None:
    with tenant(client, db, "api-pick") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        now = datetime.now(UTC)
        first = seed(db, user.id, cp["id"], price=Decimal("100.00"),
                     observed_at=now - timedelta(days=3))
        seed(db, user.id, cp["id"], price=Decimal("95.00"),
             observed_at=now - timedelta(days=2))
        last = seed(db, user.id, cp["id"], price=Decimal("80.00"),
                    observed_at=now - timedelta(days=1))

        r = client.get(
            change_url(cp["id"]),
            params={"base_snapshot_id": str(first), "current_snapshot_id": str(last)},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert r.json()["absolute_change"] == "-20.00"

        bad = client.get(change_url(cp["id"]), params={"base_snapshot_id": str(first)}, headers=h)
        assert bad.status_code == 422
        unknown = client.get(
            change_url(cp["id"]),
            params={"base_snapshot_id": str(uuid.uuid4()), "current_snapshot_id": str(last)},
            headers=h,
        )
        assert unknown.status_code == 404


def test_price_change_cross_tenant_404(client: TestClient, db: Session) -> None:
    with tenant(client, db, "api-chg-a") as (owner, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, owner.id, cp["id"], price=Decimal("100.00"),
             observed_at=datetime.now(UTC) - timedelta(days=1))
        with tenant(client, db, "api-chg-b") as (_, other):
            assert client.get(change_url(cp["id"]), headers=other).status_code == 404
            assert client.get(change_url(str(uuid.uuid4())), headers=other).status_code == 404


def test_price_gap_returns_evidence_and_limits(client: TestClient, db: Session) -> None:
    with tenant(client, db, "api-gap") as (user, h):
        product = new_product(client, h, sku="API1", list_price="100.00")
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        link(client, h, cp["id"], product["id"])
        seed(db, user.id, cp["id"], price=Decimal("79.99"),
             observed_at=datetime.now(UTC) - timedelta(days=1))

        r = client.get(gap_url(product["id"]), headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["count"] == 1
        item = body["items"][0]
        assert item["status"] == "computed"
        assert item["gap_amount"] == "20.01"
        assert item["gap_pct"] == "0.2502"
        assert item["competitor_name"] == "竞品A"
        assert item["latest"]["source_ref"] == "src"
        assert item["limitations"]
        assert any("list_price" in x for x in body["limitations"])

        missing = client.get(gap_url(str(uuid.uuid4())), headers=h)
        assert missing.status_code == 404


def test_price_gap_cross_tenant_404(client: TestClient, db: Session) -> None:
    with tenant(client, db, "api-gap-a") as (_, h):
        product = new_product(client, h, sku="API2", list_price="100.00")
        with tenant(client, db, "api-gap-b") as (_, other):
            assert client.get(gap_url(product["id"]), headers=other).status_code == 404


def test_price_gap_compare_limit_422(client: TestClient, db: Session) -> None:
    with tenant(client, db, "api-gap-lim") as (user, h):
        product = new_product(client, h, sku="API3", list_price="100.00")
        competitor = Competitor(
            owner_id=user.id, name="批量竞品", platform=Platform.tmall
        )
        db.add(competitor)
        db.commit()
        db.refresh(competitor)
        for i in range(MAX_COMPARE_ITEMS + 1):
            cp = CompetitorProduct(
                owner_id=user.id,
                competitor_id=competitor.id,
                external_id=f"B{i}",
                display_name=f"批量竞品商品{i}",
            )
            db.add(cp)
            db.commit()
            db.refresh(cp)
            db.add(
                CompetitorProductLink(
                    owner_id=user.id,
                    competitor_product_id=cp.id,
                    product_id=uuid.UUID(product["id"]),
                )
            )
            db.commit()

        r = client.get(gap_url(product["id"]), headers=h)
        assert r.status_code == 422, r.text


def test_analysis_endpoints_are_read_only(client: TestClient, db: Session) -> None:
    with tenant(client, db, "api-ro") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        product = new_product(client, h, sku="API4", list_price="100.00")
        assert client.post(change_url(cp["id"]), headers=h).status_code == 405
        assert client.post(gap_url(product["id"]), headers=h).status_code == 405


def test_analysis_requires_auth(client: TestClient) -> None:
    # 独立用例：tenant() 会写入登录 Cookie，与未认证断言不能放在同一会话
    assert client.get(change_url(str(uuid.uuid4()))).status_code in (401, 403)
    assert client.get(gap_url(str(uuid.uuid4()))).status_code in (401, 403)
