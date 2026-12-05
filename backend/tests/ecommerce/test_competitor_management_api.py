"""EC-022 竞品管理 API 补充测试。

覆盖：竞品归档后禁止新建关联、竞品级归档保留快照历史、不存在对象与 IDOR、
输入长度/空值约束、响应字段白名单与批量赋值忽略。
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.ecommerce.test_competitor_links_api import link, new_product
from tests.ecommerce.test_competitor_snapshots_api import params, seed
from tests.ecommerce.test_competitor_snapshots_api import url as snap_url
from tests.ecommerce.test_competitors_api import API, new_competitor, new_cp, tenant


def test_archived_competitor_blocks_new_link_and_relink(client: TestClient, db: Session) -> None:
    with tenant(client, db, "archc") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        p1, p2 = new_product(client, h, "P1"), new_product(client, h, "P2")
        created = link(client, h, cp["id"], p1["id"]).json()
        client.delete(f"{API}/competitor-products/{cp['id']}/links/{created['id']}", headers=h)
        assert client.delete(f"{API}/competitors/{c['id']}", headers=h).status_code == 200
        # 新建与复活均被拒绝
        assert link(client, h, cp["id"], p2["id"]).status_code == 409
        assert link(client, h, cp["id"], p1["id"]).status_code == 409
        # 已有关联记录仍可追溯
        r = client.get(f"{API}/competitor-products/{cp['id']}/links", headers=h)
        assert r.status_code == 200 and r.json()["count"] == 1


def test_archiving_competitor_keeps_snapshot_history(client: TestClient, db: Session) -> None:
    with tenant(client, db, "hist") as (user, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        seed(db, user.id, cp["id"], 1)
        assert client.delete(f"{API}/competitors/{c['id']}", headers=h).status_code == 200
        r = client.get(snap_url(cp["id"]), params=params(), headers=h)
        assert r.status_code == 200 and r.json()["count"] == 1


def test_archiving_competitor_does_not_touch_own_products(client: TestClient, db: Session) -> None:
    with tenant(client, db, "own") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        p = new_product(client, h)
        link(client, h, cp["id"], p["id"])
        client.delete(f"{API}/competitors/{c['id']}", headers=h)
        r = client.get(f"{API}/products/{p['id']}", headers=h)
        assert r.status_code == 200 and r.json()["status"] != "archived"


def test_nonexistent_ids_404(client: TestClient, db: Session) -> None:
    with tenant(client, db, "nx") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        m = str(uuid.uuid4())
        for base in ("competitors", "competitor-products"):
            assert client.get(f"{API}/{base}/{m}", headers=h).status_code == 404
            assert client.patch(f"{API}/{base}/{m}", json={"status": "inactive"}, headers=h).status_code == 404
            assert client.delete(f"{API}/{base}/{m}", headers=h).status_code == 404
        assert client.get(f"{API}/competitor-products/{m}/links", headers=h).status_code == 404
        assert client.delete(
            f"{API}/competitor-products/{cp['id']}/links/{m}", headers=h
        ).status_code == 404
        assert link(client, h, cp["id"], m).status_code == 404
        r = client.post(
            f"{API}/competitor-products/",
            json={"competitor_id": m, "external_id": "Z", "display_name": "n"},
            headers=h,
        )
        assert r.status_code == 404


def test_idor_filter_and_link_paths(client: TestClient, db: Session) -> None:
    with tenant(client, db, "ia") as (_, ha), tenant(client, db, "ib") as (_, hb):
        ca = new_competitor(client, ha)
        cpa = new_cp(client, ha, ca["id"])
        pa = new_product(client, ha, "PA")
        created = link(client, ha, cpa["id"], pa["id"]).json()
        # B 用 A 的 competitor_id 作为筛选条件，看不到任何数据
        r = client.get(f"{API}/competitor-products/?competitor_id={ca['id']}", headers=hb)
        assert r.status_code == 200 and r.json()["count"] == 0
        # B 用自己的竞品商品路径删除 A 的关联，同样 404
        cb = new_competitor(client, hb)
        cpb = new_cp(client, hb, cb["id"])
        r = client.delete(
            f"{API}/competitor-products/{cpb['id']}/links/{created['id']}", headers=hb
        )
        assert r.status_code == 404
        # A 的关联仍为 active
        r = client.get(f"{API}/competitor-products/{cpa['id']}/links?status=active", headers=ha)
        assert r.json()["count"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "platform": "tmall"},
        {"name": "   ", "platform": "tmall"},
        {"name": "a" * 256, "platform": "tmall"},
        {"name": "ok", "platform": "tmall", "note": "n" * 1001},
        {"name": "ok", "platform": "not-a-platform"},
    ],
)
def test_competitor_input_constraints_422(client: TestClient, db: Session, payload: dict) -> None:
    with tenant(client, db, "cin") as (_, h):
        assert client.post(f"{API}/competitors/", json=payload, headers=h).status_code == 422


@pytest.mark.parametrize(
    "extra",
    [
        {"external_id": ""},
        {"external_id": "e" * 129},
        {"display_name": ""},
        {"display_name": "d" * 256},
    ],
)
def test_competitor_product_input_constraints_422(
    client: TestClient, db: Session, extra: dict
) -> None:
    with tenant(client, db, "pin") as (_, h):
        c = new_competitor(client, h)
        payload = {"competitor_id": c["id"], "external_id": "E1", "display_name": "d"}
        payload.update(extra)
        r = client.post(f"{API}/competitor-products/", json=payload, headers=h)
        assert r.status_code == 422, r.text


def test_update_null_or_empty_rejected_422(client: TestClient, db: Session) -> None:
    with tenant(client, db, "upd") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"])
        for body in ({"name": None}, {"name": ""}, {"status": None}, {"note": "n" * 1001}):
            assert client.patch(f"{API}/competitors/{c['id']}", json=body, headers=h).status_code == 422
        for body in ({"display_name": None}, {"display_name": ""}, {"status": None}):
            r = client.patch(f"{API}/competitor-products/{cp['id']}", json=body, headers=h)
            assert r.status_code == 422


def test_response_whitelist_and_mass_assignment_ignored(client: TestClient, db: Session) -> None:
    with tenant(client, db, "wl") as (user, h):
        other = str(uuid.uuid4())
        r = client.post(
            f"{API}/competitors/",
            json={"name": "WL", "platform": "jd", "owner_id": other, "is_demo": True, "status": "archived"},
            headers=h,
        )
        assert r.status_code == 201, r.text
        c = r.json()
        assert set(c) == {
            "id", "owner_id", "name", "platform", "note", "status",
            "is_demo", "created_at", "updated_at",
        }
        assert c["owner_id"] == str(user.id) and c["is_demo"] is False and c["status"] == "active"
        r = client.post(
            f"{API}/competitor-products/",
            json={"competitor_id": c["id"], "external_id": "W1", "display_name": "d", "owner_id": other},
            headers=h,
        )
        assert r.status_code == 201, r.text
        cp = r.json()
        assert set(cp) == {
            "id", "owner_id", "competitor_id", "external_id", "display_name",
            "product_url", "status", "is_demo", "created_at", "updated_at",
        }
        assert cp["owner_id"] == str(user.id)
        p = new_product(client, h)
        lk = link(client, h, cp["id"], p["id"]).json()
        assert set(lk) == {
            "id", "owner_id", "competitor_product_id", "product_id",
            "status", "created_at", "updated_at",
        }
