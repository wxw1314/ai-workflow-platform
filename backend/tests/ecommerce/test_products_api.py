"""EC-010 商品 CRUD API 测试。

覆盖：创建/查询/修改/归档、分页上限、跨租户 IDOR、重复 SKU 409。
测试用户随会话清理（conftest db fixture）。
"""

import uuid

from fastapi.testclient import TestClient
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.models import User, UserCreate
from app.models_ecommerce import Product, ProductStatus
from tests.utils.user import user_authentication_headers


def make_user(db: Session, tag: str) -> User:
    email = f"ec010-{tag}-{uuid.uuid4().hex[:8]}@example.com"
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password="password12345")
    )


def auth_headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(
        client=client, email=user.email, password="password12345"
    )


def create_product_payload(sku: str = "SKU-A", **overrides) -> dict:
    payload = {
        "sku": sku,
        "platform": "taobao",
        "title": "测试商品",
        "list_price": "99.00",
        "currency": "CNY",
    }
    payload.update(overrides)
    return payload


def cleanup_products(db: Session, user: User) -> None:
    user_id = user.id
    db.exec(Product.__table__.delete().where(Product.owner_id == user_id))  # type: ignore[attr-defined]
    db.commit()


def test_create_and_get_product(client: TestClient, db: Session) -> None:
    user = make_user(db, "create")
    try:
        headers = auth_headers(client, user)
        r = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(),
            headers=headers,
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["sku"] == "SKU-A"
        assert body["status"] == "active"
        assert body["owner_id"] == str(user.id)
        assert body["list_price"] == "99.00"

        r = client.get(f"{settings.API_V1_STR}/products/{body['id']}", headers=headers)
        assert r.status_code == 200
        assert r.json()["sku"] == "SKU-A"
    finally:
        cleanup_products(db, user)
        db.delete(user)
        db.commit()


def test_duplicate_sku_conflict(client: TestClient, db: Session) -> None:
    user = make_user(db, "dup")
    try:
        headers = auth_headers(client, user)
        r1 = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-DUP"),
            headers=headers,
        )
        assert r1.status_code == 201

        r2 = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-DUP"),
            headers=headers,
        )
        assert r2.status_code == 409, r2.text
    finally:
        cleanup_products(db, user)
        db.delete(user)
        db.commit()


def test_same_sku_different_platform_allowed(client: TestClient, db: Session) -> None:
    user = make_user(db, "plat")
    try:
        headers = auth_headers(client, user)
        r1 = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-P", platform="taobao"),
            headers=headers,
        )
        assert r1.status_code == 201
        r2 = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-P", platform="jd"),
            headers=headers,
        )
        assert r2.status_code == 201
    finally:
        cleanup_products(db, user)
        db.delete(user)
        db.commit()


def test_list_pagination_and_filters(client: TestClient, db: Session) -> None:
    user = make_user(db, "list")
    try:
        headers = auth_headers(client, user)
        for i in range(3):
            client.post(
                f"{settings.API_V1_STR}/products/",
                json=create_product_payload(sku=f"SKU-L{i}", platform="taobao"),
                headers=headers,
            )
        client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-LJ", platform="jd"),
            headers=headers,
        )

        r = client.get(
            f"{settings.API_V1_STR}/products/", params={"skip": 0, "limit": 2}, headers=headers
        )
        assert r.status_code == 200
        body = r.json()
        assert len(body["data"]) == 2
        assert body["count"] == 4

        r = client.get(
            f"{settings.API_V1_STR}/products/",
            params={"platform": "jd"},
            headers=headers,
        )
        body = r.json()
        assert body["count"] == 1
        assert body["data"][0]["sku"] == "SKU-LJ"

        # 分页上限：超限 422
        r = client.get(
            f"{settings.API_V1_STR}/products/", params={"limit": 101}, headers=headers
        )
        assert r.status_code == 422
    finally:
        cleanup_products(db, user)
        db.delete(user)
        db.commit()


def test_update_product(client: TestClient, db: Session) -> None:
    user = make_user(db, "upd")
    try:
        headers = auth_headers(client, user)
        r = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-U"),
            headers=headers,
        )
        pid = r.json()["id"]

        r = client.patch(
            f"{settings.API_V1_STR}/products/{pid}",
            json={"title": "新标题", "status": "inactive"},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["title"] == "新标题"
        assert body["status"] == "inactive"
    finally:
        cleanup_products(db, user)
        db.delete(user)
        db.commit()


def test_archive_product_soft_delete(client: TestClient, db: Session) -> None:
    user = make_user(db, "arch")
    try:
        headers = auth_headers(client, user)
        r = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-ARCH"),
            headers=headers,
        )
        pid = r.json()["id"]

        r = client.delete(f"{settings.API_V1_STR}/products/{pid}", headers=headers)
        assert r.status_code == 200, r.text

        # 软删后仍可查到，状态 archived
        r = client.get(f"{settings.API_V1_STR}/products/{pid}", headers=headers)
        assert r.status_code == 200
        assert r.json()["status"] == "archived"

        # 行仍在数据库
        from sqlmodel import select
        row = db.exec(select(Product).where(Product.id == uuid.UUID(pid))).first()
        assert row is not None
        assert row.status == ProductStatus.archived
    finally:
        cleanup_products(db, user)
        db.delete(user)
        db.commit()


def test_idor_cross_tenant_denied(client: TestClient, db: Session) -> None:
    user_a = make_user(db, "idora")
    user_b = make_user(db, "idorb")
    try:
        headers_a = auth_headers(client, user_a)
        headers_b = auth_headers(client, user_b)
        r = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(sku="SKU-IDA"),
            headers=headers_a,
        )
        pid = r.json()["id"]

        # B 看 A 的商品：404
        assert (
            client.get(f"{settings.API_V1_STR}/products/{pid}", headers=headers_b).status_code
            == 404
        )
        # B 改 A 的商品：404
        assert (
            client.patch(
                f"{settings.API_V1_STR}/products/{pid}",
                json={"title": "劫持"},
                headers=headers_b,
            ).status_code
            == 404
        )
        # B 删 A 的商品：404
        assert (
            client.delete(f"{settings.API_V1_STR}/products/{pid}", headers=headers_b).status_code
            == 404
        )
        # B 列表看不到 A 的商品
        r = client.get(f"{settings.API_V1_STR}/products/", headers=headers_b)
        assert r.json()["count"] == 0
    finally:
        cleanup_products(db, user_a)
        cleanup_products(db, user_b)
        db.delete(user_a)
        db.delete(user_b)
        db.commit()


def test_unauthenticated_rejected(client: TestClient) -> None:
    r = client.get(f"{settings.API_V1_STR}/products/")
    assert r.status_code == 401


def test_invalid_platform_rejected(client: TestClient, db: Session) -> None:
    user = make_user(db, "inv")
    try:
        headers = auth_headers(client, user)
        r = client.post(
            f"{settings.API_V1_STR}/products/",
            json=create_product_payload(platform="bogus"),
            headers=headers,
        )
        assert r.status_code == 422
    finally:
        db.delete(user)
        db.commit()
