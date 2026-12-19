"""EC-043 审计 Service 测试。

覆盖：审计记录写入（完整字段）、脱敏、越权查询、敏感信息扫描、fail-closed。
"""

import uuid
from collections.abc import Generator

import pytest
from sqlmodel import Session, select

from app import crud
from app.core.db import engine

# 以下导入在 RED 阶段会失败，这是预期的
from app.domains.audit.service import (
    list_audit_logs,
    write_audit_log,
)
from app.models import User, UserCreate
from app.models_audit import AuditLog

PASSWORD = "password12345"


def _make_user(db: Session, tag: str, *, is_approver: bool = False) -> User:
    email = f"ec043-svc-{tag}-{uuid.uuid4().hex[:8]}@example.com"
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


@pytest.fixture()
def db_session() -> Generator[Session]:
    with Session(engine) as session:
        yield session


@pytest.fixture()
def actor(db: Session) -> User:
    return _make_user(db, "actor")


@pytest.fixture()
def approver(db: Session) -> User:
    return _make_user(db, "approver", is_approver=True)


@pytest.fixture()
def stranger(db: Session) -> User:
    return _make_user(db, "stranger")


# ------------------------------------------------------------------ 写入


def test_write_audit_log_persists_required_fields(db: Session, actor: User) -> None:
    """写入后能查到，且关键字段全部在位。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="approve",
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id="req-abc123",
    )

    rows = db.exec(
        select(AuditLog).where(AuditLog.owner_id == actor.id)
    ).all()
    assert len(rows) >= 1
    row = next(r for r in rows if r.resource_id == resource_id)
    assert row.actor_id == actor.id
    assert row.action == "approve"
    assert row.resource_type == "approval_request"
    assert row.result == "success"
    assert row.request_id == "req-abc123"
    assert row.created_at is not None


def test_write_audit_log_accepts_none_request_id(db: Session, actor: User) -> None:
    """request_id 允许为空（内部调用可能没有 HTTP 上下文）。"""
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="expire",
        resource_type="approval_request",
        resource_id=uuid.uuid4(),
        result="success",
        request_id=None,
    )
    # 不抛异常即通过


def test_write_audit_log_stores_error_category(db: Session, actor: User) -> None:
    """执行失败时保存错误分类字段。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="begin_execution",
        resource_type="approval_request",
        resource_id=resource_id,
        result="failed",
        request_id=None,
        error_category="adapter_error",
        error_message="connection timeout",
    )
    row = db.exec(
        select(AuditLog).where(AuditLog.resource_id == resource_id)
    ).one()
    assert row.error_category == "adapter_error"
    assert row.error_message == "connection timeout"


def test_write_audit_log_stores_summary(db: Session, actor: User) -> None:
    """摘要字段被持久化。"""
    resource_id = uuid.uuid4()
    summary = {"action_type": "price_adjust", "target_id": str(uuid.uuid4())}
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="begin_execution",
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id=None,
        summary=summary,
    )
    row = db.exec(
        select(AuditLog).where(AuditLog.resource_id == resource_id)
    ).one()
    assert row.summary["action_type"] == "price_adjust"


# ------------------------------------------------------------------ 脱敏


def test_write_audit_log_redacts_token_in_error_message(db: Session, actor: User) -> None:
    """error_message 中含 token 模式的内容被脱敏。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="begin_execution",
        resource_type="approval_request",
        resource_id=resource_id,
        result="failed",
        request_id=None,
        error_category="auth_error",
        error_message="invalid token=eyJhbGciOiJIUzI1NiJ9.secret",
    )
    row = db.exec(
        select(AuditLog).where(AuditLog.resource_id == resource_id)
    ).one()
    # 原始 token 值不应出现在存储中
    assert "eyJhbGciOiJIUzI1NiJ9.secret" not in (row.error_message or "")


def test_write_audit_log_redacts_password_in_summary(db: Session, actor: User) -> None:
    """summary 中含 password 键的值被脱敏。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="login",
        resource_type="user",
        resource_id=resource_id,
        result="success",
        request_id=None,
        summary={"email": "test@example.com", "password": "s3cr3t"},
    )
    row = db.exec(
        select(AuditLog).where(AuditLog.resource_id == resource_id)
    ).one()
    assert row.summary.get("password") != "s3cr3t"


def test_write_audit_log_prevents_log_injection(db: Session, actor: User) -> None:
    """包含换行符等控制字符的字段被转义，不能注入日志行。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="approve",
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id="req\nINJECTED action=delete resource_type=user",
    )
    row = db.exec(
        select(AuditLog).where(AuditLog.resource_id == resource_id)
    ).one()
    # 换行符不应出现在存储的 request_id 中
    assert "\n" not in (row.request_id or "")


# ------------------------------------------------------------------ 查询权限


def test_owner_can_list_own_audit_logs(db: Session, actor: User) -> None:
    """普通用户只能查到自己的审计记录。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="approve",
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id=None,
    )
    rows, count = list_audit_logs(session=db, viewer=actor)
    assert count >= 1
    ids = {r.resource_id for r in rows}
    assert resource_id in ids


def test_stranger_cannot_see_others_audit_logs(
    db: Session, actor: User, stranger: User
) -> None:
    """普通用户查询时，看不到他人的审计记录。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="approve",
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id=None,
    )
    rows, _ = list_audit_logs(session=db, viewer=stranger)
    ids = {r.resource_id for r in rows}
    assert resource_id not in ids


def test_approver_can_list_all_audit_logs(
    db: Session, actor: User, approver: User
) -> None:
    """审批人可跨 owner 查看审计记录。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="approve",
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id=None,
    )
    rows, _ = list_audit_logs(session=db, viewer=approver)
    ids = {r.resource_id for r in rows}
    assert resource_id in ids


def test_list_audit_logs_filter_by_owner_id(
    db: Session, actor: User, approver: User, stranger: User
) -> None:
    """审批人按 owner_id 过滤可得精确结果。"""
    resource_id = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="approve",
        resource_type="approval_request",
        resource_id=resource_id,
        result="success",
        request_id=None,
    )
    # 以 stranger 身份也写一条
    stranger_rid = uuid.uuid4()
    write_audit_log(
        session=db,
        actor_id=stranger.id,
        owner_id=stranger.id,
        action="approve",
        resource_type="approval_request",
        resource_id=stranger_rid,
        result="success",
        request_id=None,
    )

    rows, count = list_audit_logs(session=db, viewer=approver, owner_id=actor.id)
    ids = {r.resource_id for r in rows}
    assert resource_id in ids
    assert stranger_rid not in ids


def test_list_audit_logs_respects_pagination(db: Session, actor: User) -> None:
    """分页参数有效。"""
    for _ in range(5):
        write_audit_log(
            session=db,
            actor_id=actor.id,
            owner_id=actor.id,
            action="approve",
            resource_type="approval_request",
            resource_id=uuid.uuid4(),
            result="success",
            request_id=None,
        )
    rows, count = list_audit_logs(session=db, viewer=actor, skip=0, limit=2)
    assert len(rows) == 2
    assert count >= 5


# ------------------------------------------------------------------ fail-closed


def test_fail_closed_action_raises_on_audit_write_failure(
    db: Session, actor: User, monkeypatch
) -> None:
    """high-risk 动作审计写入失败时抛出异常（fail closed）。"""

    def _broken_add(_obj):
        raise RuntimeError("DB write failed")

    monkeypatch.setattr(db, "add", _broken_add)

    with pytest.raises(RuntimeError):
        write_audit_log(
            session=db,
            actor_id=actor.id,
            owner_id=actor.id,
            action="approve",           # approve 是高风险动作
            resource_type="approval_request",
            resource_id=uuid.uuid4(),
            result="success",
            request_id=None,
            fail_closed=True,
        )


def test_non_fail_closed_action_does_not_raise_on_audit_write_failure(
    db: Session, actor: User, monkeypatch
) -> None:
    """非高风险动作，审计写入失败只记日志，不阻断调用方。"""

    def _broken_add(_obj):
        raise RuntimeError("DB write failed")

    monkeypatch.setattr(db, "add", _broken_add)

    # 不应抛出异常
    write_audit_log(
        session=db,
        actor_id=actor.id,
        owner_id=actor.id,
        action="list_requests",        # 低风险动作
        resource_type="approval_request",
        resource_id=uuid.uuid4(),
        result="success",
        request_id=None,
        fail_closed=False,
    )
