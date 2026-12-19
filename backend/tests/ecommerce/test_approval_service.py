"""EC-041 审批状态机 Service 测试。

覆盖：状态机合法/非法转换、payload 规范化与 hash 篡改、乐观锁并发、
自批开关、过期、越权与可见性、执行前后状态、审计链完整性。
"""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import update
from sqlmodel import Session

from app import crud
from app.core.config import settings
from app.core.db import engine
from app.domains.approvals.schemas import (
    ApprovalPayload,
    ApprovalRequestCreate,
)
from app.domains.approvals.service import (
    ApprovalConflictError,
    ApprovalExpiredError,
    ApprovalIntegrityError,
    ApprovalNotFoundError,
    ApprovalPermissionError,
    ApprovalSelfApprovalError,
    ApprovalStateError,
    ApprovalValidationError,
    approve_request,
    begin_execution,
    complete_execution,
    compute_payload_hash,
    create_approval_request,
    ensure_request_integrity,
    get_approval_request,
    list_approval_actions,
    list_approval_requests,
    reject_request,
)
from app.models import User, UserCreate
from app.models_approval import (
    ApprovalActionKind,
    ApprovalActionType,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalTargetType,
)


def _make_user(db: Session, tag: str, *, is_approver: bool = False) -> User:
    email = f"ec041-svc-{tag}-{uuid.uuid4().hex[:8]}@example.com"
    user = crud.create_user(
        session=db,
        user_create=UserCreate(email=email, password="password12345"),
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


def _payload(price_before: str = "100.00", price_after: str = "110.00") -> ApprovalPayload:
    return ApprovalPayload(
        before={"price": price_before},
        after={"price": price_after},
        note="按竞品价差调整",
    )


def _create_data(**overrides) -> ApprovalRequestCreate:
    base = {
        "action_type": ApprovalActionType.price_adjust,
        "target_type": ApprovalTargetType.product,
        "target_id": uuid.uuid4(),
        "payload": _payload(),
    }
    base.update(overrides)
    return ApprovalRequestCreate(**base)


def _submit(db: Session, requester: User, **overrides) -> ApprovalRequest:
    return create_approval_request(
        session=db, viewer=requester, data=_create_data(**overrides)
    )


def _force_expired(db: Session, request: ApprovalRequest) -> ApprovalRequest:
    """把请求整体挪到过去：created_at 更早、expires_at 已过。

    不能只把 expires_at 改到过去——`ck_approval_requests_expires_after_created`
    会拒绝这种写入，所以连 created_at 一起前移。
    """
    now = datetime.now(UTC)
    db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.id == request.id)
        .values(
            created_at=now - timedelta(hours=2),
            expires_at=now - timedelta(hours=1),
        )
    )
    db.commit()
    db.refresh(request)
    return request


# ---------------------------------------------------------------- payload / hash


def test_create_request_is_pending_with_hash(db: Session, requester: User) -> None:
    request = _submit(db, requester)

    assert request.status == ApprovalStatus.pending
    assert request.version == 1
    assert request.owner_id == requester.id
    assert request.requester_id == requester.id
    assert request.approver_id is None
    assert request.decided_at is None
    assert len(request.payload_hash) == 64
    assert request.payload_hash == compute_payload_hash(request.payload)


def test_hash_is_key_order_independent() -> None:
    first = compute_payload_hash(
        {"before": {"price": "1.00", "qty": "2"}, "after": {"price": "2.00"}}
    )
    second = compute_payload_hash(
        {"after": {"price": "2.00"}, "before": {"qty": "2", "price": "1.00"}}
    )
    assert first == second


def test_hash_changes_with_content() -> None:
    base = {"before": {"price": "1.00"}, "after": {"price": "2.00"}}
    changed = {"before": {"price": "1.00"}, "after": {"price": "2.01"}}
    assert compute_payload_hash(base) != compute_payload_hash(changed)


def test_payload_rejects_float() -> None:
    with pytest.raises(ValidationError) as exc:
        ApprovalPayload(before={"price": 1.5}, after={"price": 2.5})
    assert "浮点" in str(exc.value)


def test_payload_rejects_identical_before_after() -> None:
    with pytest.raises(ValidationError):
        ApprovalPayload(before={"price": "1.00"}, after={"price": "1.00"})


def test_payload_rejects_deep_nesting() -> None:
    deep: dict = {"v": "x"}
    for _ in range(5):
        deep = {"n": deep}
    with pytest.raises(ValidationError):
        ApprovalPayload(before=deep, after={"v": "y"})


def test_action_and_target_must_pair() -> None:
    with pytest.raises(ValidationError) as exc:
        _create_data(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.promotion,
        )
    assert "只能审批目标类型" in str(exc.value)


def test_expires_at_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError):
        _create_data(expires_at=datetime(2030, 1, 1))


def test_tampered_payload_detected(db: Session, requester: User) -> None:
    request = _submit(db, requester)

    db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.id == request.id)
        .values(payload={"before": {"price": "100.00"}, "after": {"price": "999.00"}})
    )
    db.commit()
    db.refresh(request)

    with pytest.raises(ApprovalIntegrityError):
        ensure_request_integrity(request)


# ---------------------------------------------------------------- 创建边界


def test_expiry_defaults_to_ttl(db: Session, requester: User) -> None:
    request = _submit(db, requester)
    expected = datetime.now(UTC) + timedelta(hours=settings.APPROVAL_REQUEST_TTL_HOURS)
    delta = abs((request.expires_at.replace(tzinfo=UTC) - expected).total_seconds())
    assert delta < 120


def test_expiry_in_past_rejected(db: Session, requester: User) -> None:
    with pytest.raises(ApprovalValidationError):
        _submit(db, requester, expires_at=datetime.now(UTC) - timedelta(minutes=1))


def test_expiry_beyond_limit_rejected(db: Session, requester: User) -> None:
    too_far = datetime.now(UTC) + timedelta(
        hours=settings.APPROVAL_MAX_TTL_HOURS + 1
    )
    with pytest.raises(ApprovalValidationError):
        _submit(db, requester, expires_at=too_far)


def test_creation_writes_submit_action(db: Session, requester: User) -> None:
    request = _submit(db, requester)
    actions = list_approval_actions(session=db, viewer=requester, request_id=request.id)

    assert len(actions) == 1
    assert actions[0].kind == ApprovalActionKind.submit
    assert actions[0].from_status is None
    assert actions[0].to_status == ApprovalStatus.pending
    assert actions[0].actor_id == requester.id
    assert actions[0].payload_hash == request.payload_hash


# ---------------------------------------------------------------- 批准 / 拒绝


def test_approve_by_approver(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)

    approved = approve_request(
        session=db, viewer=approver, request_id=request.id, reason="价格合理"
    )

    assert approved.status == ApprovalStatus.approved
    assert approved.approver_id == approver.id
    assert approved.decided_at is not None
    assert approved.version == 2
    kinds = [
        a.kind for a in list_approval_actions(session=db, viewer=requester, request_id=request.id)
    ]
    assert kinds == [ApprovalActionKind.submit, ApprovalActionKind.approve]


def test_non_approver_cannot_approve(
    db: Session, requester: User, stranger: User
) -> None:
    request = _submit(db, requester)
    with pytest.raises(ApprovalPermissionError):
        approve_request(session=db, viewer=stranger, request_id=request.id)


def test_self_approval_allowed_by_default(
    db: Session, requester: User
) -> None:
    """本部署由管理者兼任审批人，默认允许自批，但必须留审计标记。"""
    requester.is_approver = True
    db.add(requester)
    db.commit()
    db.refresh(requester)

    request = _submit(db, requester)
    approved = approve_request(session=db, viewer=requester, request_id=request.id)

    assert approved.status == ApprovalStatus.approved
    assert approved.approver_id == requester.id
    actions = list_approval_actions(
        session=db, viewer=requester, request_id=request.id
    )
    assert actions[-1].kind == ApprovalActionKind.approve
    assert actions[-1].self_approved is True


def test_self_approval_forbidden_when_disabled(
    db: Session, requester: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    requester.is_approver = True
    db.add(requester)
    db.commit()
    db.refresh(requester)

    monkeypatch.setattr(settings, "APPROVAL_ALLOW_SELF_APPROVAL", False)
    request = _submit(db, requester)
    with pytest.raises(ApprovalSelfApprovalError):
        approve_request(session=db, viewer=requester, request_id=request.id)


def test_self_approval_allowed_when_configured(
    db: Session, requester: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    requester.is_approver = True
    db.add(requester)
    db.commit()
    db.refresh(requester)

    monkeypatch.setattr(settings, "APPROVAL_ALLOW_SELF_APPROVAL", True)
    request = _submit(db, requester)
    approved = approve_request(session=db, viewer=requester, request_id=request.id)

    assert approved.status == ApprovalStatus.approved
    actions = list_approval_actions(session=db, viewer=requester, request_id=request.id)
    approve_action = actions[-1]
    assert approve_action.kind == ApprovalActionKind.approve
    assert approve_action.self_approved is True


def test_reject_requires_reason(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    for blank in ("", "   ", None):
        with pytest.raises(ApprovalValidationError):
            reject_request(
                session=db, viewer=approver, request_id=request.id, reason=blank
            )


def test_reject_records_reason(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    rejected = reject_request(
        session=db, viewer=approver, request_id=request.id, reason="毛利低于底线"
    )

    assert rejected.status == ApprovalStatus.rejected
    assert rejected.reason == "毛利低于底线"
    assert rejected.approver_id == approver.id
    actions = list_approval_actions(session=db, viewer=requester, request_id=request.id)
    assert actions[-1].kind == ApprovalActionKind.reject
    assert actions[-1].reason == "毛利低于底线"


# ---------------------------------------------------------------- 状态机


def test_approve_twice_raises_state_error(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    approve_request(session=db, viewer=approver, request_id=request.id)

    with pytest.raises(ApprovalStateError):
        approve_request(session=db, viewer=approver, request_id=request.id)


def test_reject_after_approve_raises(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    approve_request(session=db, viewer=approver, request_id=request.id)

    with pytest.raises(ApprovalStateError):
        reject_request(
            session=db, viewer=approver, request_id=request.id, reason="反悔"
        )


def test_approve_after_reject_raises(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    reject_request(
        session=db, viewer=approver, request_id=request.id, reason="不行"
    )

    with pytest.raises(ApprovalStateError):
        approve_request(session=db, viewer=approver, request_id=request.id)


def test_cannot_execute_pending(
    db: Session, requester: User
) -> None:
    request = _submit(db, requester)
    with pytest.raises(ApprovalStateError):
        begin_execution(session=db, request=request)


def test_execution_path_approved_to_succeeded(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    approve_request(session=db, viewer=approver, request_id=request.id)

    executing = begin_execution(session=db, request=request)
    assert executing.status == ApprovalStatus.executing

    succeeded = complete_execution(
        session=db, request=executing, succeeded=True, reason="已同步平台"
    )
    assert succeeded.status == ApprovalStatus.succeeded

    kinds = [
        a.kind for a in list_approval_actions(session=db, viewer=requester, request_id=request.id)
    ]
    assert kinds[-2:] == [ApprovalActionKind.begin_execution, ApprovalActionKind.succeed]


def test_execution_failure_path(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    approve_request(session=db, viewer=approver, request_id=request.id)
    begin_execution(session=db, request=request)

    failed = complete_execution(
        session=db, request=request, succeeded=False, reason="平台超时"
    )
    assert failed.status == ApprovalStatus.failed


def test_terminal_state_is_final(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    approve_request(session=db, viewer=approver, request_id=request.id)
    begin_execution(session=db, request=request)
    complete_execution(session=db, request=request, succeeded=True)

    with pytest.raises(ApprovalStateError):
        complete_execution(session=db, request=request, succeeded=False)
    with pytest.raises(ApprovalStateError):
        begin_execution(session=db, request=request)


# ---------------------------------------------------------------- 过期


def test_approving_expired_request_marks_expired(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    _force_expired(db, request)

    with pytest.raises(ApprovalExpiredError):
        approve_request(session=db, viewer=approver, request_id=request.id)

    db.refresh(request)
    assert request.status == ApprovalStatus.expired
    actions = list_approval_actions(session=db, viewer=requester, request_id=request.id)
    assert actions[-1].kind == ApprovalActionKind.expire
    assert actions[-1].actor_id is None


def test_expired_request_cannot_be_rejected(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    _force_expired(db, request)

    with pytest.raises(ApprovalExpiredError):
        reject_request(
            session=db, viewer=approver, request_id=request.id, reason="过了"
        )


# ---------------------------------------------------------------- 并发 / 乐观锁


def test_concurrent_approval_conflicts(
    db: Session, requester: User, approver: User
) -> None:
    request = _submit(db, requester)
    stale = get_approval_request(
        session=db, viewer=approver, request_id=request.id
    )

    with Session(engine) as other:
        approve_request(session=other, viewer=approver, request_id=request.id)

    # 当前会话里的对象仍是 version=1 / pending，更新会命中 0 行
    with pytest.raises(ApprovalConflictError):
        approve_request(session=db, viewer=approver, request_id=stale.id)

    db.expire_all()
    fresh = get_approval_request(session=db, viewer=approver, request_id=request.id)
    assert fresh.status == ApprovalStatus.approved
    assert fresh.version == 2


# ---------------------------------------------------------------- 权限 / 可见性


def test_get_other_owner_request_not_found(
    db: Session, requester: User, stranger: User
) -> None:
    request = _submit(db, requester)
    with pytest.raises(ApprovalNotFoundError):
        get_approval_request(session=db, viewer=stranger, request_id=request.id)


def test_regular_user_list_only_sees_own(
    db: Session, requester: User, stranger: User, approver: User
) -> None:
    _submit(db, requester, target_id=uuid.uuid4())
    _submit(db, stranger, target_id=uuid.uuid4())

    own, own_count = list_approval_requests(session=db, viewer=stranger)
    assert own_count == 1
    assert all(r.owner_id == stranger.id for r in own)

    all_rows, all_count = list_approval_requests(session=db, viewer=approver)
    assert all_count >= 2
    owners = {r.owner_id for r in all_rows}
    assert {requester.id, stranger.id} <= owners


def test_regular_user_cannot_filter_other_owner(
    db: Session, requester: User, stranger: User
) -> None:
    _submit(db, requester)
    rows, count = list_approval_requests(
        session=db, viewer=stranger, owner_id=requester.id
    )
    assert rows == []
    assert count == 0


def test_list_filters_by_status_and_paginates(
    db: Session, requester: User, approver: User
) -> None:
    first = _submit(db, requester, target_id=uuid.uuid4())
    _submit(db, requester, target_id=uuid.uuid4())
    approve_request(session=db, viewer=approver, request_id=first.id)

    approved, approved_count = list_approval_requests(
        session=db, viewer=requester, status=ApprovalStatus.approved
    )
    assert approved_count == 1
    assert approved[0].id == first.id

    page, total = list_approval_requests(session=db, viewer=requester, skip=0, limit=1)
    assert len(page) == 1
    assert total == 2


def test_actions_visible_only_to_owner_or_approver(
    db: Session, requester: User, stranger: User
) -> None:
    request = _submit(db, requester)
    with pytest.raises(ApprovalNotFoundError):
        list_approval_actions(session=db, viewer=stranger, request_id=request.id)
