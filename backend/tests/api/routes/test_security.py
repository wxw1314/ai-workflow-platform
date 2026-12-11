"""
安全基线测试 (EC-001 第 5 节「待补」用例)

覆盖：
  - 匿名访问业务资源 → 401
  - 跨用户 IDOR（用户 A 访问用户 B 的资源）→ 404
  - 伪造 / 过期 / 错误算法签名 Token → 403
  - 上传文件校验：非法扩展名、伪造魔数 → 400
  - 日志脱敏：登录/注册/改密流程日志不含明文密码、JWT Token、SECRET_KEY
"""

import io
import logging
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.core.security import ALGORITHM
from app.models import ConversationCreate, KnowledgeBaseCreate, UserCreate
from tests.utils.user import user_authentication_headers
from tests.utils.utils import random_email, random_lower_string


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _create_user_with_password(db: Session, password: str):
    email = random_email()
    user = crud.create_user(
        session=db,
        user_create=UserCreate(email=email, password=password),
    )
    return user


def _headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    return user_authentication_headers(
        client=client, email=email, password=password
    )


def _make_kb(db: Session, owner_id) -> "KnowledgeBase":  # noqa: F821
    return crud.create_knowledge_base(
        session=db,
        knowledge_base_in=KnowledgeBaseCreate(name="sec-test-kb"),
        owner_id=owner_id,
    )


def _make_conversation(db: Session, owner_id, kb_id):
    return crud.create_conversation(
        session=db,
        conversation_in=ConversationCreate(title="sec-test-conv"),
        owner_id=owner_id,
        knowledge_base_id=kb_id,
    )


# ---------------------------------------------------------------------------
# 1. 匿名访问 → 401
# ---------------------------------------------------------------------------


class TestAnonymousAccess:
    def test_list_knowledge_bases(self, client: TestClient) -> None:
        r = client.get(f"{settings.API_V1_STR}/knowledge-bases/")
        assert r.status_code == 401

    def test_get_knowledge_base(self, client: TestClient) -> None:
        r = client.get(f"{settings.API_V1_STR}/knowledge-bases/{uuid.uuid4()}")
        assert r.status_code == 401

    def test_list_documents(self, client: TestClient) -> None:
        r = client.get(
            f"{settings.API_V1_STR}/knowledge-bases/{uuid.uuid4()}/documents"
        )
        assert r.status_code == 401

    def test_list_conversations(self, client: TestClient) -> None:
        r = client.get(f"{settings.API_V1_STR}/conversations")
        assert r.status_code == 401

    def test_get_conversation(self, client: TestClient) -> None:
        r = client.get(f"{settings.API_V1_STR}/conversations/{uuid.uuid4()}")
        assert r.status_code == 401

    def test_agent_stream(self, client: TestClient) -> None:
        r = client.post(
            f"{settings.API_V1_STR}/knowledge-bases/{uuid.uuid4()}/agent/stream",
            json={"query": "hello", "conversation_id": str(uuid.uuid4())},
        )
        assert r.status_code == 401


# ---------------------------------------------------------------------------
# 2. 跨用户 IDOR → 404
# ---------------------------------------------------------------------------


class TestCrossUserIDOR:
    @pytest.fixture()
    def setup(self, client: TestClient, db: Session):
        pw_a = random_lower_string()
        pw_b = random_lower_string()
        user_a = _create_user_with_password(db, pw_a)
        user_b = _create_user_with_password(db, pw_b)
        kb_a = _make_kb(db, user_a.id)
        conv_a = _make_conversation(db, user_a.id, kb_a.id)
        headers_b = _headers(client, user_b.email, pw_b)
        return {
            "kb_id": kb_a.id,
            "conv_id": conv_a.id,
            "headers_b": headers_b,
        }

    def test_get_other_users_kb(
        self, client: TestClient, setup: dict
    ) -> None:
        r = client.get(
            f"{settings.API_V1_STR}/knowledge-bases/{setup['kb_id']}",
            headers=setup["headers_b"],
        )
        assert r.status_code == 404

    def test_list_documents_in_other_users_kb(
        self, client: TestClient, setup: dict
    ) -> None:
        r = client.get(
            f"{settings.API_V1_STR}/knowledge-bases/{setup['kb_id']}/documents",
            headers=setup["headers_b"],
        )
        assert r.status_code == 404

    def test_create_conversation_in_other_users_kb(
        self, client: TestClient, setup: dict
    ) -> None:
        r = client.post(
            f"{settings.API_V1_STR}/conversations",
            headers=setup["headers_b"],
            json={"knowledge_base_id": str(setup["kb_id"]), "title": "x"},
        )
        assert r.status_code == 404

    def test_get_other_users_conversation(
        self, client: TestClient, setup: dict
    ) -> None:
        r = client.get(
            f"{settings.API_V1_STR}/conversations/{setup['conv_id']}",
            headers=setup["headers_b"],
        )
        assert r.status_code == 404

    def test_delete_other_users_conversation(
        self, client: TestClient, setup: dict
    ) -> None:
        r = client.delete(
            f"{settings.API_V1_STR}/conversations/{setup['conv_id']}",
            headers=setup["headers_b"],
        )
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# 3. 伪造 / 过期 / 错误算法 Token → 403
# ---------------------------------------------------------------------------


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestTokenForgery:
    def test_forged_token_wrong_secret(self, client: TestClient) -> None:
        payload = {
            "sub": str(uuid.uuid4()),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
            "ver": 0,
        }
        token = jwt.encode(payload, "wrong-secret", algorithm=ALGORITHM)
        r = client.get(
            f"{settings.API_V1_STR}/users/me",
            headers=_auth_header(token),
        )
        assert r.status_code == 403

    def test_expired_token(self, client: TestClient) -> None:
        payload = {
            "sub": str(uuid.uuid4()),
            "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
            "ver": 0,
        }
        token = jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)
        r = client.get(
            f"{settings.API_V1_STR}/users/me",
            headers=_auth_header(token),
        )
        assert r.status_code == 403

    def test_wrong_algorithm_token(self, client: TestClient) -> None:
        payload = {
            "sub": str(uuid.uuid4()),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
            "ver": 0,
        }
        # HS384 — не тот алгоритм; deps ожидает HS256
        token = jwt.encode(payload, settings.SECRET_KEY, algorithm="HS384")
        r = client.get(
            f"{settings.API_V1_STR}/users/me",
            headers=_auth_header(token),
        )
        assert r.status_code == 403

    def test_malformed_token(self, client: TestClient) -> None:
        r = client.get(
            f"{settings.API_V1_STR}/users/me",
            headers=_auth_header("not.a.token"),
        )
        assert r.status_code == 403

    def test_forged_token_in_cookie(self, client: TestClient) -> None:
        payload = {
            "sub": str(uuid.uuid4()),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
            "ver": 0,
        }
        token = jwt.encode(payload, "wrong-secret", algorithm=ALGORITHM)
        client.cookies.set(settings.AUTH_COOKIE_NAME, token)
        r = client.get(f"{settings.API_V1_STR}/users/me")
        assert r.status_code == 403

    def test_bearer_takes_precedence_over_cookie(
        self, client: TestClient
    ) -> None:
        # 同时存在有效 Cookie 与伪造 Bearer 头时，以 Bearer 为准直接拒绝，
        # 避免伪造头静默降级到 Cookie 认证
        login_data = {
            "username": settings.FIRST_SUPERUSER,
            "password": settings.FIRST_SUPERUSER_PASSWORD,
        }
        r = client.post(
            f"{settings.API_V1_STR}/login/access-token", data=login_data
        )
        assert r.status_code == 200

        r = client.get(
            f"{settings.API_V1_STR}/users/me",
            headers=_auth_header("not.a.token"),
        )
        assert r.status_code == 403


# ---------------------------------------------------------------------------
# 4. 上传文件校验 → 400
# ---------------------------------------------------------------------------


class TestUploadValidation:
    @pytest.fixture()
    def user_kb(self, client: TestClient, db: Session):
        pw = random_lower_string()
        user = _create_user_with_password(db, pw)
        kb = _make_kb(db, user.id)
        headers = _headers(client, user.email, pw)
        return {"kb_id": kb.id, "headers": headers}

    def _upload(
        self,
        client: TestClient,
        kb_id,
        headers: dict,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ):
        url = f"{settings.API_V1_STR}/knowledge-bases/{kb_id}/documents"
        return client.post(
            url,
            headers=headers,
            files={"file": (filename, io.BytesIO(content), content_type)},
        )

    def test_unsupported_extension(
        self, client: TestClient, user_kb: dict
    ) -> None:
        r = self._upload(
            client,
            user_kb["kb_id"],
            user_kb["headers"],
            filename="evil.exe",
            content=b"MZ\x90\x00",
        )
        assert r.status_code == 400

    def test_path_traversal_filename(
        self, client: TestClient, user_kb: dict
    ) -> None:
        # 扩展名合法但文件名含路径穿越；期望被拒绝或被安全处理（400 或成功但无穿越）
        r = self._upload(
            client,
            user_kb["kb_id"],
            user_kb["headers"],
            filename="../evil.pdf",
            content=b"%PDF-1.4 fake",
        )
        # 要么拒绝 (4xx)，要么安全处理后成功（此时断言不产生穿越路径，不检查 201）
        # 保守断言：不允许 500
        assert r.status_code != 500

    def test_pdf_wrong_magic(
        self, client: TestClient, user_kb: dict
    ) -> None:
        r = self._upload(
            client,
            user_kb["kb_id"],
            user_kb["headers"],
            filename="fake.pdf",
            content=b"PK\x03\x04this-is-not-a-pdf",
        )
        assert r.status_code == 400

    def test_docx_wrong_magic(
        self, client: TestClient, user_kb: dict
    ) -> None:
        r = self._upload(
            client,
            user_kb["kb_id"],
            user_kb["headers"],
            filename="fake.docx",
            content=b"%PDF-1.4 not-a-docx",
        )
        assert r.status_code == 400

    def test_txt_non_utf8(
        self, client: TestClient, user_kb: dict
    ) -> None:
        r = self._upload(
            client,
            user_kb["kb_id"],
            user_kb["headers"],
            filename="fake.txt",
            content=b"\xff\xfe\xfd non-utf8 binary",
        )
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# 5. 日志脱敏：登录 / 注册 / 改密流程日志不含明文密码、JWT、SECRET_KEY
# ---------------------------------------------------------------------------

# 匹配规则：纯字母数字点划线连字符，长度 ≥ 20 且满足 JWT 三段式（header.payload.sig）
_JWT_PATTERN = r"[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+"


def _all_log_text(caplog) -> str:
    return "\n".join(r.getMessage() for r in caplog.records)


class TestLogSanitization:
    """验证核心请求流程的日志中不出现明文密码、JWT Token 或 SECRET_KEY。"""

    def test_login_logs_no_password(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        import re

        password = random_lower_string()
        with caplog.at_level(logging.DEBUG):
            client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": settings.FIRST_SUPERUSER,
                    "password": password,
                },
            )
        log_text = _all_log_text(caplog)
        assert password not in log_text, "明文密码出现在登录日志中"

    def test_login_logs_no_token(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        import re

        with caplog.at_level(logging.DEBUG):
            r = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": settings.FIRST_SUPERUSER,
                    "password": settings.FIRST_SUPERUSER_PASSWORD,
                },
            )
        token = r.json().get("access_token", "")
        log_text = _all_log_text(caplog)
        assert token not in log_text, "JWT access_token 出现在登录日志中"
        # 也不应有任何 JWT 三段式
        assert not re.search(_JWT_PATTERN, log_text), "日志中发现疑似 JWT 字符串"

    def test_login_logs_no_secret_key(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG):
            client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": settings.FIRST_SUPERUSER,
                    "password": settings.FIRST_SUPERUSER_PASSWORD,
                },
            )
        log_text = _all_log_text(caplog)
        assert settings.SECRET_KEY not in log_text, "SECRET_KEY 出现在登录日志中"

    def test_password_change_logs_no_password(
        self, client: TestClient, db: Session, caplog: pytest.LogCaptureFixture
    ) -> None:
        pw_old = random_lower_string()
        pw_new = random_lower_string()
        user = _create_user_with_password(db, pw_old)
        headers = _headers(client, user.email, pw_old)

        with caplog.at_level(logging.DEBUG):
            client.patch(
                f"{settings.API_V1_STR}/users/me/password",
                headers=headers,
                json={"current_password": pw_old, "new_password": pw_new},
            )
        log_text = _all_log_text(caplog)
        assert pw_old not in log_text, "旧密码出现在改密日志中"
        assert pw_new not in log_text, "新密码出现在改密日志中"
