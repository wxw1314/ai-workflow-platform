"""EC-045 告警 API 测试。

覆盖：列表/详情/acknowledge/resolve 路由、鉴权、越权 404、收件人 CRUD API。
POST /alerts 仅 superuser 可用；普通用户收 403。
"""

import uuid

from fastapi.testclient import TestClient
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.models import User, UserCreate
from tests.utils.user import user_authentication_headers
from tests.utils.utils import get_superuser_token_headers

API = settings.API_V1_STR
PASSWORD = "password12345"


def _make_user(db: Session) -> User:
    email = f"ec045-api-{uuid.uuid4().hex[:8]}@example.com"
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password=PASSWORD)
    )


def _headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(client=client, email=user.email, password=PASSWORD)


def _superuser_headers(client: TestClient) -> dict[str, str]:
    return get_superuser_token_headers(client)


def _create_monitoring_task(client: TestClient, headers: dict) -> str:
    resp = client.post(
        f"{API}/monitoring-tasks",
        json={
            "task_type": "price_monitor",
            "target_id": str(uuid.uuid4()),
            "name": "API测试监控",
            "frequency_minutes": 30,
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _create_alert(client: TestClient, superuser_headers: dict, task_id: str) -> dict:
    """POST /alerts 须用 superuser；告警归属任务所有者。"""
    resp = client.post(
        f"{API}/alerts",
        json={
            "task_id": task_id,
            "rule_key": "price_drop_5pct",
            "severity": "warning",
            "evidence": {"delta_pct": -6.0},
        },
        headers=superuser_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 告警列表与详情
# ---------------------------------------------------------------------------


def test_list_alerts_requires_auth(client: TestClient) -> None:
    resp = client.get(f"{API}/alerts")
    assert resp.status_code == 401


def test_create_alert_requires_superuser(client: TestClient, db: Session) -> None:
    """普通用户 POST /alerts 应收 403。"""
    owner = _make_user(db)
    h = _headers(client, owner)
    task_id = _create_monitoring_task(client, h)
    resp = client.post(
        f"{API}/alerts",
        json={"task_id": task_id, "rule_key": "r", "severity": "info", "evidence": {}},
        headers=h,
    )
    assert resp.status_code == 403


def test_create_and_list_alert(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h_owner = _headers(client, owner)
    h_super = _superuser_headers(client)
    task_id = _create_monitoring_task(client, h_owner)
    _create_alert(client, h_super, task_id)
    resp = client.get(f"{API}/alerts", headers=h_owner)
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] >= 1


def test_get_alert_detail(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h_owner = _headers(client, owner)
    h_super = _superuser_headers(client)
    task_id = _create_monitoring_task(client, h_owner)
    created = _create_alert(client, h_super, task_id)
    resp = client.get(f"{API}/alerts/{created['id']}", headers=h_owner)
    assert resp.status_code == 200
    assert resp.json()["id"] == created["id"]


def test_get_alert_cross_owner_404(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    h_owner = _headers(client, owner)
    h_other = _headers(client, other)
    h_super = _superuser_headers(client)
    task_id = _create_monitoring_task(client, h_owner)
    created = _create_alert(client, h_super, task_id)
    resp = client.get(f"{API}/alerts/{created['id']}", headers=h_other)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# acknowledge / resolve
# ---------------------------------------------------------------------------


def test_acknowledge_alert(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h_owner = _headers(client, owner)
    h_super = _superuser_headers(client)
    task_id = _create_monitoring_task(client, h_owner)
    created = _create_alert(client, h_super, task_id)
    resp = client.post(f"{API}/alerts/{created['id']}/acknowledge", headers=h_owner)
    assert resp.status_code == 200
    assert resp.json()["status"] == "acknowledged"


def test_resolve_alert(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h_owner = _headers(client, owner)
    h_super = _superuser_headers(client)
    task_id = _create_monitoring_task(client, h_owner)
    created = _create_alert(client, h_super, task_id)
    resp = client.post(f"{API}/alerts/{created['id']}/resolve", headers=h_owner)
    assert resp.status_code == 200
    assert resp.json()["status"] == "resolved"


def test_acknowledge_cross_owner_404(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    h_owner = _headers(client, owner)
    h_other = _headers(client, other)
    h_super = _superuser_headers(client)
    task_id = _create_monitoring_task(client, h_owner)
    created = _create_alert(client, h_super, task_id)
    resp = client.post(f"{API}/alerts/{created['id']}/acknowledge", headers=h_other)
    assert resp.status_code == 404


def test_list_alerts_filter_status(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h_owner = _headers(client, owner)
    h_super = _superuser_headers(client)
    task_id1 = _create_monitoring_task(client, h_owner)
    task_id2 = _create_monitoring_task(client, h_owner)
    a1 = _create_alert(client, h_super, task_id1)
    a2 = _create_alert(client, h_super, task_id2)
    client.post(f"{API}/alerts/{a2['id']}/resolve", headers=h_owner)
    resp = client.get(f"{API}/alerts?status=open", headers=h_owner)
    assert resp.status_code == 200
    ids = [x["id"] for x in resp.json()["data"]]
    assert a1["id"] in ids
    assert a2["id"] not in ids


# ---------------------------------------------------------------------------
# 收件人 CRUD API
# ---------------------------------------------------------------------------


def test_create_and_list_recipient_api(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    resp = client.post(
        f"{API}/notification-recipients",
        json={"channel": "simulated", "address": "api-test@example.com"},
        headers=h,
    )
    assert resp.status_code == 201
    r = resp.json()
    assert r["channel"] == "simulated"
    list_resp = client.get(f"{API}/notification-recipients", headers=h)
    assert list_resp.status_code == 200
    assert any(x["id"] == r["id"] for x in list_resp.json())


def test_delete_recipient_api(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    h = _headers(client, owner)
    r = client.post(
        f"{API}/notification-recipients",
        json={"channel": "in_app", "address": "del@example.com"},
        headers=h,
    ).json()
    resp = client.delete(f"{API}/notification-recipients/{r['id']}", headers=h)
    assert resp.status_code == 204


def test_delete_recipient_cross_owner_404(client: TestClient, db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    h_owner = _headers(client, owner)
    h_other = _headers(client, other)
    r = client.post(
        f"{API}/notification-recipients",
        json={"channel": "in_app", "address": "iso@example.com"},
        headers=h_owner,
    ).json()
    resp = client.delete(f"{API}/notification-recipients/{r['id']}", headers=h_other)
    assert resp.status_code == 404
