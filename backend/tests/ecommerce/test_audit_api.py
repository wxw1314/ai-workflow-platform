"""EC-043 审计 API 测试：权限、分页、所有权隔离。"""

import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.domains.audit.service import write_audit_log
from app.models import User, UserCreate
from tests.utils.user import user_authentication_headers

API = settings.API_V1_STR
PASSWORD = "password12345"


def _make_user(db: Session, tag: str, *, is_approver: bool = False) -> User:
    email = f"ec043-api-{tag}-{uuid.uuid4().hex[:8]}@example.com"
    user = crud.create_user(
        session=db,
        user_create=UserCreate(email=email, password=PASSWORD),
    )
    if is_approver:
        user.is_approver = True
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _headers(client: TestClient, email: str) -> dict[str, str]:
    return user_authentication_headers(client=client, email=email, password=PASSWORD)


def _write(db: Session, owner: User, action: str = "approve") -> uuid.UUID:
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=owner.id,
        owner_id=owner.id,
        action=action,
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id=None,
    )
    db.commit()
    return resource_id


@pytest.fixture()
def owner(db: Session) -> Generator[User]:
    yield _make_user(db, "owner")


@pytest.fixture()
def approver(db: Session) -> Generator[User]:
    yield _make_user(db, "approver", is_approver=True)


@pytest.fixture()
def stranger(db: Session) -> Generator[User]:
    yield _make_user(db, "stranger")


# ------------------------------------------------------------------ 认证


def test_list_audit_logs_requires_auth(client: TestClient) -> None:
    response = client.get(f"{API}/audit/logs")
    assert response.status_code == 401


# ------------------------------------------------------------------ 普通用户只看自己


def test_owner_sees_own_logs(
    client: TestClient, db: Session, owner: User
) -> None:
    rid = _write(db, owner)
    response = client.get(
        f"{API}/audit/logs", headers=_headers(client, owner.email)
    )
    assert response.status_code == 200
    data = response.json()
    ids = [r["resource_id"] for r in data["data"]]
    assert str(rid) in ids


def test_stranger_cannot_see_others_logs(
    client: TestClient, db: Session, owner: User, stranger: User
) -> None:
    rid = _write(db, owner)
    response = client.get(
        f"{API}/audit/logs", headers=_headers(client, stranger.email)
    )
    assert response.status_code == 200
    ids = [r["resource_id"] for r in response.json()["data"]]
    assert str(rid) not in ids


# ------------------------------------------------------------------ 审批人可跨 owner


def test_approver_sees_all_logs(
    client: TestClient, db: Session, owner: User, approver: User
) -> None:
    rid = _write(db, owner)
    response = client.get(
        f"{API}/audit/logs", headers=_headers(client, approver.email)
    )
    assert response.status_code == 200
    ids = [r["resource_id"] for r in response.json()["data"]]
    assert str(rid) in ids


def test_approver_can_filter_by_owner_id(
    client: TestClient, db: Session, owner: User, stranger: User, approver: User
) -> None:
    rid_owner = _write(db, owner)
    rid_stranger = _write(db, stranger)

    response = client.get(
        f"{API}/audit/logs",
        params={"owner_id": str(owner.id)},
        headers=_headers(client, approver.email),
    )
    assert response.status_code == 200
    ids = [r["resource_id"] for r in response.json()["data"]]
    assert str(rid_owner) in ids
    assert str(rid_stranger) not in ids


# ------------------------------------------------------------------ 分页


def test_pagination_returns_correct_slice(
    client: TestClient, db: Session, owner: User
) -> None:
    for _ in range(5):
        _write(db, owner)

    response = client.get(
        f"{API}/audit/logs",
        params={"skip": 0, "limit": 2},
        headers=_headers(client, owner.email),
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["data"]) == 2
    assert body["count"] >= 5


# ------------------------------------------------------------------ 单条记录


def test_get_audit_log_by_id(
    client: TestClient, db: Session, owner: User
) -> None:
    rid = _write(db, owner)
    # 先从列表拿到 id
    rows = client.get(
        f"{API}/audit/logs", headers=_headers(client, owner.email)
    ).json()["data"]
    target = next(r for r in rows if r["resource_id"] == str(rid))

    response = client.get(
        f"{API}/audit/logs/{target['id']}",
        headers=_headers(client, owner.email),
    )
    assert response.status_code == 200
    assert response.json()["id"] == target["id"]


def test_get_audit_log_by_id_stranger_gets_404(
    client: TestClient, db: Session, owner: User, stranger: User
) -> None:
    rid = _write(db, owner)
    rows = client.get(
        f"{API}/audit/logs", headers=_headers(client, owner.email)
    ).json()["data"]
    target = next(r for r in rows if r["resource_id"] == str(rid))

    response = client.get(
        f"{API}/audit/logs/{target['id']}",
        headers=_headers(client, stranger.email),
    )
    assert response.status_code == 404


# ------------------------------------------------------------------ 只读（无写/删端点）


def test_no_write_endpoint_exists(client: TestClient, owner: User) -> None:
    """POST /audit/logs 不存在（405 或 404）。"""
    response = client.post(
        f"{API}/audit/logs",
        headers=_headers(client, owner.email),
        json={},
    )
    assert response.status_code in (404, 405)
