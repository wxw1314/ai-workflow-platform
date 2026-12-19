"""EC-044 监控任务 API 测试。

覆盖：认证鉴权、CRUD 路由、暂停/恢复、越权隔离、422 超限、运行记录列表。
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.models import User, UserCreate
from tests.utils.user import user_authentication_headers

API = settings.API_V1_STR
PASSWORD = "password12345"


def _make_user(db: Session) -> User:
    email = f"ec044-api-{uuid.uuid4().hex[:8]}@example.com"
    return crud.create_user(session=db, user_create=UserCreate(email=email, password=PASSWORD))


def _headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(client=client, email=user.email, password=PASSWORD)


def _body(**overrides) -> dict:
    base = {
        "task_type": "price_monitor",
        "target_id": str(uuid.uuid4()),
        "name": "API测试监控",
        "frequency_minutes": 30,
    }
    base.update(overrides)
    return base


def _create(client: TestClient, headers: dict, **overrides) -> dict:
    r = client.post(f"{API}/monitoring-tasks", headers=headers, json=_body(**overrides))
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------
# 认证
# ---------------------------------------------------------------------------


def test_create_requires_auth(client: TestClient) -> None:
    r = client.post(f"{API}/monitoring-tasks", json=_body())
    assert r.status_code == 401


def test_list_requires_auth(client: TestClient) -> None:
    r = client.get(f"{API}/monitoring-tasks")
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def test_create_and_get(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    task = _create(client, h, name="价格监控", frequency_minutes=60)
    assert task["name"] == "价格监控"
    assert task["config_version"] == 1
    assert task["status"] == "active"

    r = client.get(f"{API}/monitoring-tasks/{task['id']}", headers=h)
    assert r.status_code == 200
    assert r.json()["id"] == task["id"]


def test_get_not_found(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    r = client.get(f"{API}/monitoring-tasks/{uuid.uuid4()}", headers=h)
    assert r.status_code == 404


def test_cross_tenant_get_returns_404(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    stranger = _make_user(db)
    h_owner = _headers(client, owner)
    h_stranger = _headers(client, stranger)
    task = _create(client, h_owner)
    r = client.get(f"{API}/monitoring-tasks/{task['id']}", headers=h_stranger)
    assert r.status_code == 404


def test_list_only_own_tasks(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    stranger = _make_user(db)
    h_owner = _headers(client, owner)
    h_stranger = _headers(client, stranger)
    t1 = _create(client, h_owner)
    _create(client, h_stranger)
    r = client.get(f"{API}/monitoring-tasks", headers=h_owner)
    assert r.status_code == 200
    ids = {t["id"] for t in r.json()["data"]}
    assert t1["id"] in ids
    # stranger's task must not appear
    r2 = client.get(f"{API}/monitoring-tasks", headers=h_stranger)
    for t in r2.json()["data"]:
        assert t["id"] not in ids


def test_patch_updates_name_and_bumps_version(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    task = _create(client, h)
    r = client.patch(
        f"{API}/monitoring-tasks/{task['id']}", headers=h, json={"name": "新名字"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "新名字"
    assert body["config_version"] == 2


def test_delete(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    task = _create(client, h)
    r = client.delete(f"{API}/monitoring-tasks/{task['id']}", headers=h)
    assert r.status_code == 204
    r2 = client.get(f"{API}/monitoring-tasks/{task['id']}", headers=h)
    assert r2.status_code == 404


# ---------------------------------------------------------------------------
# 暂停 / 恢复
# ---------------------------------------------------------------------------


def test_pause_and_resume(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    task = _create(client, h)

    r = client.post(f"{API}/monitoring-tasks/{task['id']}/pause", headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "paused"

    r = client.post(f"{API}/monitoring-tasks/{task['id']}/resume", headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "active"


def test_pause_cross_tenant_returns_404(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    stranger = _make_user(db)
    h_owner = _headers(client, owner)
    h_stranger = _headers(client, stranger)
    task = _create(client, h_owner)
    r = client.post(f"{API}/monitoring-tasks/{task['id']}/pause", headers=h_stranger)
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 运行记录
# ---------------------------------------------------------------------------


def test_list_runs_empty(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    task = _create(client, h)
    r = client.get(f"{API}/monitoring-tasks/{task['id']}/runs", headers=h)
    assert r.status_code == 200
    assert r.json()["count"] == 0


def test_list_runs_cross_tenant_returns_404(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    stranger = _make_user(db)
    h_owner = _headers(client, owner)
    h_stranger = _headers(client, stranger)
    task = _create(client, h_owner)
    r = client.get(f"{API}/monitoring-tasks/{task['id']}/runs", headers=h_stranger)
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 验证约束
# ---------------------------------------------------------------------------


def test_create_frequency_too_low(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    r = client.post(f"{API}/monitoring-tasks", headers=h, json=_body(frequency_minutes=5))
    assert r.status_code == 422


def test_create_blank_name(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    r = client.post(f"{API}/monitoring-tasks", headers=h, json=_body(name="   "))
    assert r.status_code == 422
