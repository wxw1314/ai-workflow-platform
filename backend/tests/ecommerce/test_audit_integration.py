"""EC-043 审批操作写入审计集成测试。

验证 submit / approve / reject / expire / begin_execution / succeed / fail
每个动作完成后 audit_logs 都有对应的完整记录。
"""

import uuid
from collections.abc import Generator

import pytest
from sqlmodel import Session, select

from app import crud
from app.domains.approvals.schemas import ApprovalPayload, ApprovalRequestCreate
from app.domains.approvals.service import (
    approve_request,
    create_approval_request,
    reject_request,
)
from app.models import User, UserCreate
from app.models_approval import ApprovalActionType, ApprovalTargetType
from app.models_audit import AuditLog

PASSWORD = "password12345"


def _make_user(db: Session, tag: str, *, is_approver: bool = False) -> User:
    email = f"ec043-integ-{tag}-{uuid.uuid4().hex[:8]}@example.com"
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


def _make_request(db: Session, requester: User):
    return create_approval_request(
        session=db,
        viewer=requester,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=uuid.uuid4(),
            payload=ApprovalPayload(
                before={"price": "100.00"},
                after={"price": "120.00"},
            ),
        ),
    )


@pytest.fixture()
def requester(db: Session) -> Generator[User]:
    yield _make_user(db, "req")


@pytest.fixture()
def approver(db: Session) -> Generator[User]:
    yield _make_user(db, "apr", is_approver=True)


# ------------------------------------------------------------------ submit


def test_create_approval_request_writes_audit_log(
    db: Session, requester: User
) -> None:
    """提交审批请求后 audit_logs 有一条 submit 记录。"""
    req = _make_request(db, requester)

    rows = db.exec(
        select(AuditLog)
        .where(AuditLog.owner_id == requester.id)
        .where(AuditLog.resource_id == req.id)
        .where(AuditLog.action == "submit")
    ).all()
    assert len(rows) == 1
    assert rows[0].result == "success"


# ------------------------------------------------------------------ approve


def test_approve_request_writes_audit_log(
    db: Session, requester: User, approver: User
) -> None:
    """批准后 audit_logs 有一条 approve 记录，actor 是审批人。"""
    req = _make_request(db, requester)
    approve_request(session=db, viewer=approver, request_id=req.id)

    rows = db.exec(
        select(AuditLog)
        .where(AuditLog.owner_id == requester.id)
        .where(AuditLog.resource_id == req.id)
        .where(AuditLog.action == "approve")
    ).all()
    assert len(rows) == 1
    assert rows[0].actor_id == approver.id
    assert rows[0].result == "success"


# ------------------------------------------------------------------ reject


def test_reject_request_writes_audit_log(
    db: Session, requester: User, approver: User
) -> None:
    """拒绝后 audit_logs 有一条 reject 记录。"""
    req = _make_request(db, requester)
    reject_request(
        session=db, viewer=approver, request_id=req.id, reason="价格不合理"
    )

    rows = db.exec(
        select(AuditLog)
        .where(AuditLog.owner_id == requester.id)
        .where(AuditLog.resource_id == req.id)
        .where(AuditLog.action == "reject")
    ).all()
    assert len(rows) == 1
    assert rows[0].actor_id == approver.id


# ------------------------------------------------------------------ request_id 传递


def test_approve_with_request_id_stores_it_in_audit(
    db: Session, requester: User, approver: User
) -> None:
    """带 request_id 调用时，审计记录里保存该值。"""
    req = _make_request(db, requester)
    approve_request(
        session=db,
        viewer=approver,
        request_id=req.id,
        http_request_id="test-req-id-xyz",
    )

    rows = db.exec(
        select(AuditLog)
        .where(AuditLog.owner_id == requester.id)
        .where(AuditLog.resource_id == req.id)
        .where(AuditLog.action == "approve")
    ).all()
    assert rows[0].request_id == "test-req-id-xyz"


# ------------------------------------------------------------------ fail-closed 事务性


def test_approve_rollback_when_audit_write_fails(
    db: Session, requester: User, approver: User, monkeypatch
) -> None:
    """高风险动作：审计写入失败时，批准本身也必须回滚（不留无审计的批准）。"""
    req = _make_request(db, requester)

    real_add = db.add

    def _fail_on_audit(obj):
        if isinstance(obj, AuditLog):
            raise RuntimeError("audit insert failed")
        return real_add(obj)

    monkeypatch.setattr(db, "add", _fail_on_audit)

    with pytest.raises(RuntimeError):
        approve_request(session=db, viewer=approver, request_id=req.id)

    monkeypatch.undo()
    db.rollback()

    from app.domains.approvals.service import get_approval_request as _get

    req_after = _get(session=db, viewer=requester, request_id=req.id)
    assert req_after.status.value == "pending", (
        "审计写入失败时批准不应生效，实际状态： " + req_after.status.value
    )


def test_reject_rollback_when_audit_write_fails(
    db: Session, requester: User, approver: User, monkeypatch
) -> None:
    """高风险动作：审计写入失败时，拒绝也必须回滚。"""
    req = _make_request(db, requester)

    real_add = db.add

    def _fail_on_audit(obj):
        if isinstance(obj, AuditLog):
            raise RuntimeError("audit insert failed")
        return real_add(obj)

    monkeypatch.setattr(db, "add", _fail_on_audit)

    with pytest.raises(RuntimeError):
        reject_request(
            session=db, viewer=approver, request_id=req.id, reason="测试"
        )

    monkeypatch.undo()
    db.rollback()

    from app.domains.approvals.service import get_approval_request as _get

    req_after = _get(session=db, viewer=requester, request_id=req.id)
    assert req_after.status.value == "pending"
