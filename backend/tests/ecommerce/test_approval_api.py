# EC-041 审批 API 测试：认证、角色、越权、状态冲突、审计链只读、角色字段授权。

import uuid
from collections.abc import Generator
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.domains.approvals import service
from app.models import User, UserCreate
from tests.utils.user import user_authentication_headers
from tests.utils.utils import get_superuser_token_headers

API = settings.API_V1_STR
PASSWORD = "password12345"


def _make_user(db: Session, tag: str, *, is_approver: bool = False) -> User:
    email = f"ec041-api-{tag}-{uuid.uuid4().hex[:8]}@example.com"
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


@pytest.fixture()
def requester(db: Session) -> Generator[User]:
    yield _make_user(db, "requester")


@pytest.fixture()
def approver(db: Session) -> Generator[User]:
    yield _make_user(db, "approver", is_approver=True)


@pytest.fixture()
def stranger(db: Session) -> Generator[User]:
    yield _make_user(db, "stranger")


def _body(**overrides) -> dict:
    base = {
        "action_type": "price_adjust",
        "target_type": "product",
        "target_id": str(uuid.uuid4()),
        "payload": {
            "before": {"price": "100.00"},
            "after": {"price": "110.00"},
            "note": "按竞品价差调整",
        },
    }
    base.update(overrides)
    return base


def _create(client: TestClient, headers: dict[str, str], **overrides) -> dict:
    response = client.post(
        f"{API}/approvals/requests", headers=headers, json=_body(**overrides)
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_requires_auth(client: TestClient) -> None:
    response = client.post(f"{API}/approvals/requests", json=_body())
    assert response.status_code == 401


def test_create_returns_pending_request(
    client: TestClient, requester: User
) -> None:
    data = _create(client, _headers(client, requester.email))

    assert data["status"] == "pending"
    assert data["owner_id"] == str(requester.id)
    assert data["requester_id"] == str(requester.id)
    assert len(data["payload_hash"]) == 64
    assert data["version"] == 1


def test_invalid_action_target_pairing_is_422(
    client: TestClient, requester: User
) -> None:
    response = client.post(
        f"{API}/approvals/requests",
        headers=_headers(client, requester.email),
        json=_body(target_type="promotion"),
    )
    assert response.status_code == 422


def test_payload_float_is_422(client: TestClient, requester: User) -> None:
    response = client.post(
        f"{API}/approvals/requests",
        headers=_headers(client, requester.email),
        json=_body(payload={"before": {"price": 100.0}, "after": {"price": 110.0}}),
    )
    assert response.status_code == 422


def test_owner_sees_own_request_only(
    client: TestClient, requester: User, stranger: User
) -> None:
    data = _create(client, _headers(client, requester.email))

    stranger_headers = _headers(client, stranger.email)
    assert (
        client.get(
            f"{API}/approvals/requests/{data['id']}", headers=stranger_headers
        ).status_code
        == 404
    )
    listed = client.get(f"{API}/approvals/requests", headers=stranger_headers)
    assert listed.status_code == 200
    assert data["id"] not in {row["id"] for row in listed.json()["data"]}


def test_approver_can_approve(client: TestClient, requester: User, approver: User) -> None:
    data = _create(client, _headers(client, requester.email))

    response = client.post(
        f"{API}/approvals/requests/{data['id']}/approve",
        headers=_headers(client, approver.email),
        json={"reason": "毛利达标"},
    )
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["status"] == "approved"
    assert approved["approver_id"] == str(approver.id)
    assert approved["version"] == 2


def test_non_approver_cannot_approve(
    client: TestClient, requester: User, stranger: User
) -> None:
    data = _create(client, _headers(client, requester.email))
    response = client.post(
        f"{API}/approvals/requests/{data['id']}/approve",
        headers=_headers(client, stranger.email),
    )
    assert response.status_code == 403


def test_requester_can_approve_own_request(
    client: TestClient, requester: User, db: Session
) -> None:
    """管理者兼任审批人：自批默认允许，但 audit 必须标 self_approved。"""
    requester.is_approver = True
    db.add(requester)
    db.commit()
    db.refresh(requester)

    data = _create(client, _headers(client, requester.email))
    response = client.post(
        f"{API}/approvals/requests/{data['id']}/approve",
        headers=_headers(client, requester.email),
        json={"reason": "本人处理"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"

    actions = client.get(
        f"{API}/approvals/requests/{data['id']}/actions",
        headers=_headers(client, requester.email),
    ).json()["data"]
    assert actions[-1]["kind"] == "approve"
    assert actions[-1]["self_approved"] is True


def test_reject_requires_reason(
    client: TestClient, requester: User, approver: User
) -> None:
    data = _create(client, _headers(client, requester.email))
    response = client.post(
        f"{API}/approvals/requests/{data['id']}/reject",
        headers=_headers(client, approver.email),
        json={"reason": ""},
    )
    assert response.status_code == 422


def test_reject_records_reason(
    client: TestClient, requester: User, approver: User
) -> None:
    data = _create(client, _headers(client, requester.email))
    response = client.post(
        f"{API}/approvals/requests/{data['id']}/reject",
        headers=_headers(client, approver.email),
        json={"reason": "毛利低于底线"},
    )
    assert response.status_code == 200, response.text
    rejected = response.json()
    assert rejected["status"] == "rejected"
    assert rejected["reason"] == "毛利低于底线"


def test_duplicate_approve_is_409(
    client: TestClient, requester: User, approver: User
) -> None:
    data = _create(client, _headers(client, requester.email))
    headers = _headers(client, approver.email)

    first = client.post(
        f"{API}/approvals/requests/{data['id']}/approve", headers=headers
    )
    assert first.status_code == 200
    second = client.post(
        f"{API}/approvals/requests/{data['id']}/approve", headers=headers
    )
    assert second.status_code == 409


def test_actions_endpoint_returns_audit_chain(
    client: TestClient, requester: User, approver: User
) -> None:
    data = _create(client, _headers(client, requester.email))
    client.post(
        f"{API}/approvals/requests/{data['id']}/approve",
        headers=_headers(client, approver.email),
        json={"reason": "同意"},
    )

    response = client.get(
        f"{API}/approvals/requests/{data['id']}/actions",
        headers=_headers(client, requester.email),
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 2
    assert [row["kind"] for row in payload["data"]] == ["submit", "approve"]
    assert payload["data"][-1]["payload_hash"] == data["payload_hash"]


def test_actions_endpoint_is_read_only() -> None:
    """审计链只读：/actions 只注册 GET，没有 PUT/PATCH/DELETE。"""
    from app.api.routes import approvals as approvals_routes

    routes = [
        route
        for route in approvals_routes.router.routes
        if route.path.endswith("/actions")
    ]
    assert len(routes) == 1
    assert routes[0].methods == {"GET"}


def test_limit_above_max_is_422(
    client: TestClient, requester: User
) -> None:
    response = client.get(
        f"{API}/approvals/requests",
        headers=_headers(client, requester.email),
        params={"limit": 101},
    )
    assert response.status_code == 422


def test_is_approver_cannot_be_self_granted(
    client: TestClient, requester: User
) -> None:
    headers = _headers(client, requester.email)
    response = client.patch(
        f"{API}/users/me", headers=headers, json={"is_approver": True}
    )
    assert response.status_code == 200
    assert response.json()["is_approver"] is False


def test_superuser_can_grant_approver(
    client: TestClient, requester: User
) -> None:
    response = client.patch(
        f"{API}/users/{requester.id}",
        headers=get_superuser_token_headers(client),
        json={"is_approver": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["is_approver"] is True


def _login_cookie(client: TestClient, email: str) -> None:
    """走登录接口写入 httpOnly Cookie，模拟浏览器会话。"""
    response = client.post(
        f"{API}/login/access-token",
        data={"username": email, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text


def test_cookie_session_with_foreign_origin_rejected(
    client: TestClient, requester: User, approver: User
) -> None:
    data = _create(client, _headers(client, requester.email))

    _login_cookie(client, approver.email)
    response = client.post(
        f"{API}/approvals/requests/{data['id']}/approve",
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert "Cross-site" in response.json()["detail"]


def test_cookie_session_with_trusted_origin_allowed(
    client: TestClient, requester: User, approver: User
) -> None:
    data = _create(client, _headers(client, requester.email))

    _login_cookie(client, approver.email)
    response = client.post(
        f"{API}/approvals/requests/{data['id']}/approve",
        headers={"Origin": settings.FRONTEND_HOST},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"


def test_detail_reports_review_permission_and_expiry(
    client: TestClient, requester: User, approver: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "APPROVAL_ALLOW_SELF_APPROVAL", False)
    owner_headers = _headers(client, requester.email)
    approver_headers = _headers(client, approver.email)

    payload = _body()["payload"] | {
        "data_timestamp": "2026-12-01T08:00:00+08:00",
        "impact": "影响一个商品",
        "risk": "售价上升后需观察转化率",
    }
    request = _create(client, owner_headers, payload=payload)
    assert request["payload"] == payload | {"data_timestamp": "2026-12-01T00:00:00Z"}
    url = f"{API}/approvals/requests/{request['id']}"
    assert client.get(url, headers=owner_headers).json()["can_review"] is False
    assert client.get(url, headers=approver_headers).json()["can_review"] is True

    own_request = _create(client, approver_headers)
    own_url = f"{API}/approvals/requests/{own_request['id']}"
    assert client.get(own_url, headers=approver_headers).json()["can_review"] is False
    assert client.post(f"{own_url}/approve", headers=approver_headers).status_code == 403

    # 推进业务时钟，验证详情提示与写接口的过期判定一致。
    class FutureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return service.as_utc(datetime.fromisoformat(request["expires_at"])) + timedelta(seconds=1)

    monkeypatch.setattr(service, "datetime", FutureClock)
    detail = client.get(url, headers=approver_headers).json()
    assert detail["deadline_passed"] is True
    assert detail["can_review"] is False
    assert client.post(f"{url}/approve", headers=approver_headers).status_code == 409
    assert client.get(url, headers=approver_headers).json()["status"] == "expired"
