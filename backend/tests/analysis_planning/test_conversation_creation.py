"""会话绑定权限与分段诊断；使用受控 Session，不连接业务数据库。"""

import logging
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_async_db
from app.api.routes.analysis_agent import router
from app.core.security import create_access_token
from app.models import AnalysisConversation, User
from app.models_ecommerce import CompetitorProduct, Product

API = "/api/v1/agent/analysis/conversations"


@pytest.fixture(autouse=True)
def test_signing_key(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(
        settings, "SECRET_KEY", "test-signing-key-for-conversation-tests-only"
    )


def setup_client(*, admin, target_kind, own=False, exists=True):
    user = User(
        id=uuid.uuid4(),
        email="mock@example.com",
        hashed_password="unused",
        is_superuser=admin,
    )
    target_id = uuid.uuid4()
    target = (
        SimpleNamespace(
            id=target_id,
            owner_id=user.id if own else uuid.uuid4(),
            title="商品名称",
            display_name="竞品名称",
        )
        if exists
        else None
    )
    session = AsyncMock()
    session.add = MagicMock()
    session.get.side_effect = [user, target]
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    async def database():
        yield session

    app.dependency_overrides[get_async_db] = database
    client = TestClient(app)
    body = {
        "title": "我的分析",
        "target_kind": target_kind,
        "target_id": str(target_id),
        "target_name": "伪造名称",
    }
    return client, session, user, body


@pytest.mark.parametrize(
    "kind,model,name",
    [
        ("product", Product, "商品名称"),
        ("competitor_product", CompetitorProduct, "竞品名称"),
    ],
)
@pytest.mark.parametrize(
    "admin,own,status",
    [(True, False, 200), (True, True, 200), (False, True, 200), (False, False, 422)],
)
def test_target_permissions(kind, model, name, admin, own, status):
    client, session, user, body = setup_client(admin=admin, target_kind=kind, own=own)
    response = client.post(
        API,
        json=body,
        headers={
            "Authorization": f"Bearer {create_access_token(user.id, expires_delta=timedelta(minutes=5), token_version=user.token_version)}"
        },
    )
    assert response.status_code == status, response.text
    assert session.get.call_args_list[1].args == (model, uuid.UUID(body["target_id"]))
    if status == 200:
        saved = session.add.call_args.args[0]
        assert isinstance(saved, AnalysisConversation)
        assert saved.owner_id == user.id
        assert response.json()["target_name"] == name
        assert response.json()["target_id"] == body["target_id"]
        session.commit.assert_awaited_once()
    else:
        assert response.json() == {"detail": "target not found"}
        session.add.assert_not_called()
        session.commit.assert_not_awaited()


@pytest.mark.parametrize("kind", ["product", "competitor_product"])
def test_admin_missing_target_still_rejected(kind):
    client, session, user, body = setup_client(
        admin=True, target_kind=kind, exists=False
    )
    response = client.post(
        API,
        json=body,
        headers={
            "Authorization": f"Bearer {create_access_token(user.id, expires_delta=timedelta(minutes=5), token_version=user.token_version)}"
        },
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "target not found"}
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("own", [True, False])
def test_stage_logs_include_failure_cleanup_without_credentials(own, caplog):
    client, session, user, body = setup_client(
        admin=False, target_kind="product", own=own
    )
    with caplog.at_level(logging.INFO):
        response = client.post(
            API,
            json=body,
            headers={
                "Authorization": f"Bearer {create_access_token(user.id, expires_delta=timedelta(minutes=5), token_version=user.token_version)}"
            },
        )
    assert response.status_code == (200 if own else 422)
    messages = "\n".join(
        record.getMessage()
        for record in caplog.records
        if "conversation_stage" in record.getMessage()
    )
    for stage in [
        "connection_acquire",
        "auth_user_query",
        "target_lookup",
        "db_cleanup",
    ]:
        assert f"stage={stage}" in messages
    assert "duration_ms=" in messages
    assert f"stage=target_lookup outcome={'ok' if own else 'error'}" in messages
    if own:
        for stage in ["insert_flush", "commit", "refresh"]:
            assert f"stage={stage} outcome=ok" in messages
    else:
        assert "stage=commit" not in messages
    for secret in [
        str(user.id),
        body["target_id"],
        body["title"],
        "Authorization",
        "Bearer",
        "mock@example.com",
    ]:
        assert secret not in messages
    session.close.assert_awaited_once()
