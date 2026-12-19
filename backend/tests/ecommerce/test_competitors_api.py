"""EC-020 竞品与竞品商品 API 测试。

覆盖：CRUD、软删除、重复 409、跨租户 404、分页上限、URL 输入校验。
测试用户随用例清理，电商数据经 owner 外键级联删除。
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.models import User, UserCreate
from tests.utils.user import user_authentication_headers

API = settings.API_V1_STR


@contextmanager
def tenant(client: TestClient, db: Session, tag: str) -> Iterator[tuple[User, dict]]:
    email = f"ec020-{tag}-{uuid.uuid4().hex[:8]}@example.com"
    user = crud.create_user(
        session=db, user_create=UserCreate(email=email, password="password12345")
    )
    user_id = user.id
    try:
        headers = user_authentication_headers(
            client=client, email=email, password="password12345"
        )
        yield user, headers
    finally:
        db.rollback()
        db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": user_id})
        db.commit()


def new_competitor(client: TestClient, headers: dict, name: str = "竞品A") -> dict:
    r = client.post(
        f"{API}/competitors/",
        json={"name": name, "platform": "tmall", "note": "主要对手"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def new_cp(client: TestClient, headers: dict, competitor_id: str, ext: str = "X1", **kw) -> dict:
    payload = {"competitor_id": competitor_id, "external_id": ext, "display_name": "竞品商品"}
    payload.update(kw)
    r = client.post(f"{API}/competitor-products/", json=payload, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def test_competitor_crud_and_soft_delete(client: TestClient, db: Session) -> None:
    with tenant(client, db, "crud") as (user, h):
        c = new_competitor(client, h)
        assert c["status"] == "active" and c["owner_id"] == str(user.id)
        r = client.patch(f"{API}/competitors/{c['id']}", json={"note": "改"}, headers=h)
        assert r.status_code == 200 and r.json()["note"] == "改"
        r = client.delete(f"{API}/competitors/{c['id']}", headers=h)
        assert r.status_code == 200
        r = client.get(f"{API}/competitors/{c['id']}", headers=h)
        assert r.status_code == 200 and r.json()["status"] == "archived"
        r = client.get(f"{API}/competitors/?status=active", headers=h)
        assert r.json()["count"] == 0


def test_duplicate_competitor_409(client: TestClient, db: Session) -> None:
    with tenant(client, db, "dup") as (_, h):
        new_competitor(client, h)
        r = client.post(
            f"{API}/competitors/", json={"name": "竞品A", "platform": "tmall"}, headers=h
        )
        assert r.status_code == 409


def test_same_name_allowed_across_tenants(client: TestClient, db: Session) -> None:
    with tenant(client, db, "t1") as (_, h1), tenant(client, db, "t2") as (_, h2):
        new_competitor(client, h1)
        new_competitor(client, h2)


def test_cross_tenant_competitor_is_404(client: TestClient, db: Session) -> None:
    with tenant(client, db, "own") as (_, h1), tenant(client, db, "oth") as (_, h2):
        c = new_competitor(client, h1)
        cp = new_cp(client, h1, c["id"])
        assert client.get(f"{API}/competitors/{c['id']}", headers=h2).status_code == 404
        r = client.patch(f"{API}/competitors/{c['id']}", json={"note": "x"}, headers=h2)
        assert r.status_code == 404
        assert client.delete(f"{API}/competitors/{c['id']}", headers=h2).status_code == 404
        assert client.get(f"{API}/competitor-products/{cp['id']}", headers=h2).status_code == 404
        assert client.get(f"{API}/competitors/", headers=h2).json()["count"] == 0
        # 他人的竞品不能挂商品
        r = client.post(
            f"{API}/competitor-products/",
            json={"competitor_id": c["id"], "external_id": "Z", "display_name": "n"},
            headers=h2,
        )
        assert r.status_code == 404


def test_pagination_limit_capped(client: TestClient, db: Session) -> None:
    with tenant(client, db, "page") as (_, h):
        assert client.get(f"{API}/competitors/?limit=101", headers=h).status_code == 422
        assert client.get(f"{API}/competitors/?skip=-1", headers=h).status_code == 422


def test_competitor_product_duplicate_and_archive(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cp") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"], product_url="https://item.example.com/1?a=b")
        assert cp["product_url"] == "https://item.example.com/1?a=b"
        r = client.post(
            f"{API}/competitor-products/",
            json={"competitor_id": c["id"], "external_id": "X1", "display_name": "d"},
            headers=h,
        )
        assert r.status_code == 409
        assert client.delete(f"{API}/competitor-products/{cp['id']}", headers=h).status_code == 200
        r = client.get(f"{API}/competitor-products/{cp['id']}", headers=h)
        assert r.json()["status"] == "archived"
        # 竞品归档后不能再新增商品
        client.delete(f"{API}/competitors/{c['id']}", headers=h)
        r = client.post(
            f"{API}/competitor-products/",
            json={"competitor_id": c["id"], "external_id": "X2", "display_name": "d"},
            headers=h,
        )
        assert r.status_code == 409


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://example.com/a",
        "http://user:pass@example.com/a",
        "http://",
        "https://example.com/a\nb",
        "https://example.com/a b",
        "https://example.com/" + "a" * 1000,
    ],
)
def test_invalid_product_url_rejected(client: TestClient, db: Session, url: str) -> None:
    with tenant(client, db, "url") as (_, h):
        c = new_competitor(client, h)
        r = client.post(
            f"{API}/competitor-products/",
            json={"competitor_id": c["id"], "external_id": "U1", "display_name": "d", "product_url": url},
            headers=h,
        )
        assert r.status_code == 422, r.text
        cp = new_cp(client, h, c["id"], ext="U2")
        r = client.patch(
            f"{API}/competitor-products/{cp['id']}", json={"product_url": url}, headers=h
        )
        assert r.status_code == 422


def test_html_in_text_fields_is_stored_as_plain_text(client: TestClient, db: Session) -> None:
    """XSS：后端不执行也不改写文本，响应为 JSON 文本，由前端转义渲染。"""
    with tenant(client, db, "xss") as (_, h):
        payload = "<script>alert(1)</script>"
        r = client.post(
            f"{API}/competitors/", json={"name": payload, "platform": "jd"}, headers=h
        )
        assert r.status_code == 201
        assert r.json()["name"] == payload
        assert r.headers["content-type"].startswith("application/json")


def test_url_update_and_clear(client: TestClient, db: Session) -> None:
    with tenant(client, db, "urlchg") as (_, h):
        c = new_competitor(client, h)
        cp = new_cp(client, h, c["id"], product_url="https://a.example.com/1")
        r = client.patch(
            f"{API}/competitor-products/{cp['id']}",
            json={"product_url": "https://b.example.com/2"},
            headers=h,
        )
        assert r.json()["product_url"] == "https://b.example.com/2"
        r = client.patch(
            f"{API}/competitor-products/{cp['id']}", json={"product_url": None}, headers=h
        )
        assert r.status_code == 200 and r.json()["product_url"] is None
