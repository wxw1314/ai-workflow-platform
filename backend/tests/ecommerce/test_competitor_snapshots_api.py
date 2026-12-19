"""EC-021 竞品价格历史 API 测试：只读、跨租户 404、范围非法 422、分页上限、可追溯。"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.domains.competitors.snapshot_service import record_snapshot
from app.models_ecommerce import SnapshotStatus, SourceType
from tests.ecommerce.test_competitors_api import API, new_competitor, new_cp, tenant

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def seed(db: Session, owner: uuid.UUID, cp_id: str, days: int, **kw) -> None:
    base = {
        "observed_at": T0 + timedelta(days=days),
        "price": Decimal("99.50"),
        "list_price": Decimal("120.00"),
        "currency": "CNY",
        "source_type": SourceType.provider,
        "source_ref": f"ref-{days}",
        "source_updated_at": T0 + timedelta(days=days, hours=-2),
    }
    base.update(kw)
    record_snapshot(
        session=db, owner_id=owner, competitor_product_id=uuid.UUID(cp_id),
        data=SnapshotWrite(**base),
    )


def params(**kw) -> dict:
    p = {"start": T0.isoformat(), "end": (T0 + timedelta(days=30)).isoformat()}
    p.update(kw)
    return p


def url(cp_id: str) -> str:
    return f"{API}/competitor-products/{cp_id}/snapshots"


def test_history_traceable_to_source_and_time(client: TestClient, db: Session) -> None:
    with tenant(client, db, "hist") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 2)
        seed(db, user.id, cp["id"], 1)
        r = client.get(url(cp["id"]), params=params(), headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["count"] == 2
        first = body["data"][0]
        assert first["source_ref"] == "ref-1" and first["source_type"] == "provider"
        assert first["price"] == "99.50" and first["list_price"] == "120.00"
        assert first["currency"] == "CNY" and first["status"] == "ok"
        assert first["observed_at"] < body["data"][1]["observed_at"]
        assert first["source_updated_at"] and first["collected_at"]
        assert "owner_id" not in first


def test_status_filter_and_null_price(client: TestClient, db: Session) -> None:
    with tenant(client, db, "stat") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 1)
        seed(db, user.id, cp["id"], 2, price=None, list_price=None, status=SnapshotStatus.missing)
        r = client.get(url(cp["id"]), params=params(status="missing"), headers=h)
        data = r.json()["data"]
        assert len(data) == 1 and data[0]["price"] is None and data[0]["list_price"] is None


def test_conflict_flag_in_api(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cflag") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        seed(db, user.id, cp["id"], 1, source_ref="a", price=Decimal("10.00"), list_price=None)
        seed(db, user.id, cp["id"], 1, source_ref="b", price=Decimal("12.00"), list_price=None)
        data = client.get(url(cp["id"]), params=params(), headers=h).json()["data"]
        assert len(data) == 2 and all(d["conflict"] for d in data)


def test_cross_tenant_404(client: TestClient, db: Session) -> None:
    with tenant(client, db, "xa") as (a, ha), tenant(client, db, "xb") as (_, hb):
        cp = new_cp(client, ha, new_competitor(client, ha)["id"])
        seed(db, a.id, cp["id"], 1)
        assert client.get(url(cp["id"]), params=params(), headers=hb).status_code == 404
        assert client.get(url(str(uuid.uuid4())), params=params(), headers=ha).status_code == 404
        # 登录会把 Cookie 写进共享 client，需先清空才是真正的未认证请求
        client.cookies.clear()
        assert client.get(url(cp["id"]), params=params()).status_code in (401, 403)


def test_invalid_range_and_limits_422(client: TestClient, db: Session) -> None:
    with tenant(client, db, "bad") as (_, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        u = url(cp["id"])
        assert client.get(u, params=params(end=T0.isoformat()), headers=h).status_code == 422
        assert client.get(
            u, params=params(end=(T0 + timedelta(days=400)).isoformat()), headers=h
        ).status_code == 422
        assert client.get(
            u, params={"start": "2026-11-01T00:00:00", "end": "2026-11-10T00:00:00"}, headers=h
        ).status_code == 422
        assert client.get(u, params=params(limit=101), headers=h).status_code == 422
        assert client.get(u, params=params(skip=-1), headers=h).status_code == 422
        assert client.get(u, params={"start": T0.isoformat()}, headers=h).status_code == 422


def test_pagination(client: TestClient, db: Session) -> None:
    with tenant(client, db, "page") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        for d in (1, 2, 3):
            seed(db, user.id, cp["id"], d)
        body = client.get(url(cp["id"]), params=params(skip=1, limit=1), headers=h).json()
        assert body["count"] == 3 and len(body["data"]) == 1
        assert body["data"][0]["source_ref"] == "ref-2"


def test_no_write_endpoint(client: TestClient, db: Session) -> None:
    with tenant(client, db, "ro") as (_, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        body = {"observed_at": T0.isoformat(), "price": "1.00", "currency": "CNY"}
        for method in (client.post, client.put, client.patch):
            assert method(url(cp["id"]), json=body, headers=h).status_code == 405
        assert client.delete(url(cp["id"]), headers=h).status_code == 405
