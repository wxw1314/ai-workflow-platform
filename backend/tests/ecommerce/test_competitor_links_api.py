"""EC-020 竞品商品 ↔ 自有商品关联 API 测试。

覆盖：多对多、重复 409、解除后复活、归档限制、跨租户隔离、状态可追溯。
"""

from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.ecommerce.test_competitors_api import API, new_competitor, new_cp, tenant


def new_product(client: TestClient, headers: dict, sku: str = "P1") -> dict:
    r = client.post(
        f"{API}/products/",
        json={"sku": sku, "platform": "taobao", "title": "自有商品"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def link(client: TestClient, headers: dict, cp_id: str, product_id: str):
    return client.post(
        f"{API}/competitor-products/{cp_id}/links",
        json={"product_id": product_id},
        headers=headers,
    )


def test_link_many_to_many_and_duplicate(client: TestClient, db: Session) -> None:
    with tenant(client, db, "m2m") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        p1, p2 = new_product(client, h, "P1"), new_product(client, h, "P2")
        r1 = link(client, h, cp["id"], p1["id"])
        r2 = link(client, h, cp["id"], p2["id"])
        assert r1.status_code == 201 and r2.status_code == 201
        assert r1.json()["status"] == "active"
        assert link(client, h, cp["id"], p1["id"]).status_code == 409
        r = client.get(f"{API}/competitor-products/{cp['id']}/links", headers=h)
        assert r.json()["count"] == 2
        # 另一个竞品商品也可关联同一自有商品
        cp2 = new_cp(client, h, c["id"], ext="X2")
        assert link(client, h, cp2["id"], p1["id"]).status_code == 201


def test_unlink_is_soft_and_relink_revives_same_row(client: TestClient, db: Session) -> None:
    with tenant(client, db, "revive") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        p = new_product(client, h)
        created = link(client, h, cp["id"], p["id"]).json()
        url = f"{API}/competitor-products/{cp['id']}/links/{created['id']}"
        r = client.delete(url, headers=h)
        assert r.status_code == 200 and r.json()["status"] == "inactive"
        assert client.delete(url, headers=h).status_code == 200  # 幂等
        r = client.get(f"{API}/competitor-products/{cp['id']}/links?status=active", headers=h)
        assert r.json()["count"] == 0
        r = client.get(f"{API}/competitor-products/{cp['id']}/links?status=inactive", headers=h)
        assert r.json()["count"] == 1
        again = link(client, h, cp["id"], p["id"])
        assert again.status_code == 201
        body = again.json()
        assert body["id"] == created["id"] and body["status"] == "active"
        assert body["created_at"] == created["created_at"]
        assert body["updated_at"] >= created["updated_at"]


def test_link_to_archived_product_rejected_inactive_allowed(client: TestClient, db: Session) -> None:
    with tenant(client, db, "arch") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        p_inactive = new_product(client, h, "PI")
        p_archived = new_product(client, h, "PA")
        client.patch(f"{API}/products/{p_inactive['id']}", json={"status": "inactive"}, headers=h)
        client.delete(f"{API}/products/{p_archived['id']}", headers=h)
        assert link(client, h, cp["id"], p_inactive["id"]).status_code == 201
        assert link(client, h, cp["id"], p_archived["id"]).status_code == 409


def test_link_from_archived_competitor_product_rejected(client: TestClient, db: Session) -> None:
    with tenant(client, db, "archcp") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        p = new_product(client, h)
        client.delete(f"{API}/competitor-products/{cp['id']}", headers=h)
        assert link(client, h, cp["id"], p["id"]).status_code == 409


def test_cross_tenant_link_isolation(client: TestClient, db: Session) -> None:
    with tenant(client, db, "a") as (_, ha), tenant(client, db, "b") as (_, hb):
        ca = new_competitor(client, ha)
        cpa = new_cp(client, ha, ca["id"])
        pa = new_product(client, ha, "PA")
        pb = new_product(client, hb, "PB")
        # B 不能操作 A 的竞品商品
        assert link(client, hb, cpa["id"], pb["id"]).status_code == 404
        # A 不能关联 B 的自有商品
        assert link(client, ha, cpa["id"], pb["id"]).status_code == 404
        created = link(client, ha, cpa["id"], pa["id"]).json()
        # B 看不到、删不掉 A 的关联
        assert client.get(f"{API}/competitor-products/{cpa['id']}/links", headers=hb).status_code == 404
        r = client.delete(
            f"{API}/competitor-products/{cpa['id']}/links/{created['id']}", headers=hb
        )
        assert r.status_code == 404
        # 关联 ID 与路径中的竞品商品不匹配时同样 404
        cpa2 = new_cp(client, ha, ca["id"], ext="X2")
        r = client.delete(
            f"{API}/competitor-products/{cpa2['id']}/links/{created['id']}", headers=ha
        )
        assert r.status_code == 404


def test_archiving_competitor_product_keeps_links_traceable(client: TestClient, db: Session) -> None:
    with tenant(client, db, "keep") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        p = new_product(client, h)
        link(client, h, cp["id"], p["id"])
        client.delete(f"{API}/competitor-products/{cp['id']}", headers=h)
        r = client.get(f"{API}/competitor-products/{cp['id']}/links", headers=h)
        assert r.status_code == 200 and r.json()["count"] == 1
