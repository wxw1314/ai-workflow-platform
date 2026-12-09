# EC-042 受控执行 API 测试：认证、权限、状态冲突、幂等、限流、CSRF。

import uuid
from collections.abc import Generator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.core.rate_limit import reset_rate_limiters
from app.models import User, UserCreate
from app.models_ecommerce import Platform, Product, ProductStatus, SourceType
from tests.utils.user import user_authentication_headers

API = settings.API_V1_STR
PASSWORD = "password12345"


def _make_user(db: Session, tag: str, *, is_approver: bool = False) -> User:
    email = f"ec042-api-{tag}-{uuid.uuid4().hex[:8]}@example.com"
    user = crud.create_user(
        session=db, user_create=UserCreate(email=email, password=PASSWORD)
    )
    if is_approver:
        user.is_approver = True
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


@pytest.fixture()
def requester(db: Session) -> Generator[User]:
    yield _make_user(db, "requester")


@pytest.fixture()
def approver(db: Session) -> Generator[User]:
    yield _make_user(db, "approver", is_approver=True)


@pytest.fixture()
def stranger(db: Session) -> Generator[User]:
    yield _make_user(db, "stranger")


@pytest.fixture()
def product(db: Session, requester: User) -> Generator[Product]:
    row = Product(
        owner_id=requester.id,
        sku=f"SKU-{uuid.uuid4().hex[:8]}",
        platform=Platform.taobao,
        title="执行 API 测试商品",
        status=ProductStatus.active,
        list_price=Decimal("100.00"),
        source_type=SourceType.manual,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    yield row


def _headers(client: TestClient, email: str) -> dict[str, str]:
    return user_authentication_headers(client=client, email=email, password=PASSWORD)


def _approved(client: TestClient, requester: User, approver: User, product: Product) -> dict:
    created = client.post(
        f"{API}/approvals/requests",
        headers=_headers(client, requester.email),
        json={
            "action_type": "price_adjust",
            "target_type": "product",
            "target_id": str(product.id),
            "payload": {
                "before": {"price": "100.00"},
                "after": {"price": "110.00"},
                "note": "EC-042 API 测试",
            },
        },
    )
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    approved = client.post(
        f"{API}/approvals/requests/{request_id}/approve",
        headers=_headers(client, approver.email),
        json={},
    )
    assert approved.status_code == 200, approved.text
    return approved.json()


def _execute(client: TestClient, email: str, request_id: str, **body):
    return client.post(
        f"{API}/approvals/requests/{request_id}/execute",
        headers=_headers(client, email),
        json=body or None,
    )


def test_execute_requires_auth(client: TestClient) -> None:
    response = client.post(
        f"{API}/approvals/requests/{uuid.uuid4()}/execute", json={}
    )
    assert response.status_code == 401


def test_execute_pending_request_conflicts(
    client: TestClient, requester: User, product: Product
) -> None:
    created = client.post(
        f"{API}/approvals/requests",
        headers=_headers(client, requester.email),
        json={
            "action_type": "price_adjust",
            "target_type": "product",
            "target_id": str(product.id),
            "payload": {"before": {"price": "100.00"}, "after": {"price": "110.00"}},
        },
    )
    request_id = created.json()["id"]

    response = _execute(client, requester.email, request_id)
    assert response.status_code == 409


def test_requester_can_execute_approved_request(
    client: TestClient, requester: User, approver: User, product: Product
) -> None:
    request = _approved(client, requester, approver, product)

    response = _execute(client, requester.email, request["id"])
    assert response.status_code == 201, response.text

    execution = response.json()
    assert execution["status"] == "succeeded"
    assert execution["adapter_key"] == "demo"
    assert execution["external_ref"].startswith("demo-")
    assert execution["request_id"] == request["id"]
    assert execution["finished_at"] is not None

    detail = client.get(
        f"{API}/approvals/requests/{request['id']}",
        headers=_headers(client, requester.email),
    )
    assert detail.json()["status"] == "succeeded"


def test_approver_can_execute_approved_request(
    client: TestClient, requester: User, approver: User, product: Product
) -> None:
    request = _approved(client, requester, approver, product)

    response = _execute(client, approver.email, request["id"])
    assert response.status_code == 201
    assert response.json()["status"] == "succeeded"


def test_stranger_cannot_execute(
    client: TestClient,
    requester: User,
    approver: User,
    stranger: User,
    product: Product,
) -> None:
    request = _approved(client, requester, approver, product)

    response = _execute(client, stranger.email, request["id"])
    assert response.status_code == 404


def test_repeat_execute_is_idempotent(
    client: TestClient, requester: User, approver: User, product: Product
) -> None:
    request = _approved(client, requester, approver, product)

    first = _execute(client, requester.email, request["id"])
    second = _execute(client, requester.email, request["id"])

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]

    listed = client.get(
        f"{API}/approvals/requests/{request['id']}/executions",
        headers=_headers(client, requester.email),
    )
    assert listed.status_code == 200
    assert listed.json()["count"] == 1


def test_execute_with_unknown_adapter_is_422(
    client: TestClient, requester: User, approver: User, product: Product
) -> None:
    request = _approved(client, requester, approver, product)

    response = _execute(
        client, requester.email, request["id"], adapter_key="no-such-adapter"
    )
    assert response.status_code == 422


def test_invalid_idempotency_key_is_422(
    client: TestClient, requester: User, approver: User, product: Product
) -> None:
    request = _approved(client, requester, approver, product)

    empty = _execute(client, requester.email, request["id"], idempotency_key="")
    too_long = _execute(
        client, requester.email, request["id"], idempotency_key="x" * 129
    )
    wrong_type = client.post(
        f"{API}/approvals/requests/{request['id']}/execute",
        headers=_headers(client, requester.email),
        json={"idempotency_key": 123},
    )

    assert empty.status_code == 422
    assert too_long.status_code == 422
    assert wrong_type.status_code == 422


def test_execute_after_price_drift_is_409(
    client: TestClient,
    db: Session,
    requester: User,
    approver: User,
    product: Product,
) -> None:
    request = _approved(client, requester, approver, product)
    product.list_price = Decimal("95.00")
    db.add(product)
    db.commit()

    response = _execute(client, requester.email, request["id"])
    assert response.status_code == 409


def test_executions_are_read_only_and_permission_checked(
    client: TestClient,
    requester: User,
    approver: User,
    stranger: User,
    product: Product,
) -> None:
    request = _approved(client, requester, approver, product)
    _execute(client, requester.email, request["id"])

    stranger_view = client.get(
        f"{API}/approvals/requests/{request['id']}/executions",
        headers=_headers(client, stranger.email),
    )
    assert stranger_view.status_code == 404


def test_cookie_session_with_foreign_origin_rejected(
    client: TestClient, requester: User, approver: User, product: Product
) -> None:
    request = _approved(client, requester, approver, product)

    client.cookies.clear()
    login = client.post(
        f"{API}/login/access-token",
        data={"username": requester.email, "password": PASSWORD},
    )
    assert login.status_code == 200

    response = client.post(
        f"{API}/approvals/requests/{request['id']}/execute",
        headers={"Origin": "https://evil.example"},
        json={},
    )
    assert response.status_code == 403
    assert "Cross-site" in response.json()["detail"]


def test_execute_is_rate_limited(
    client: TestClient, requester: User, approver: User, product: Product
) -> None:
    request = _approved(client, requester, approver, product)
    original_enabled = settings.RATE_LIMIT_ENABLED
    original_limit = settings.EXECUTION_RATE_LIMIT_PER_MINUTE
    settings.RATE_LIMIT_ENABLED = True
    settings.EXECUTION_RATE_LIMIT_PER_MINUTE = 1
    reset_rate_limiters()
    try:
        first = _execute(client, requester.email, request["id"])
        second = _execute(client, requester.email, request["id"])
    finally:
        settings.RATE_LIMIT_ENABLED = original_enabled
        settings.EXECUTION_RATE_LIMIT_PER_MINUTE = original_limit
        reset_rate_limiters()

    assert first.status_code == 201
    assert second.status_code == 429
    assert "Retry-After" in second.headers
