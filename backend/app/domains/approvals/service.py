"""EC-041 审批请求 Service：持久化状态机、乐观锁、审计链。

设计边界：
- 本模块不执行任何外部写；`approved -> executing -> succeeded/failed`
  只提供受控转移函数，由 EC-042 的执行服务在重新校验后调用。
- Service 不依赖 FastAPI，错误以领域异常抛出，由 Router 映射为 HTTP 状态码。
- 审批人角色是平台级权限（`User.is_approver` / `is_superuser`）：由于本系统
  `owner_id` 就是用户本人，同一租户内没有第二个用户，审批人必须跨租户查看
  待办；每一次动作都以 `actor_id` 落审计，普通用户只能看到自己的请求。
"""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlmodel import Session, col, func, select

from app.core.config import settings
from app.domains.approvals.schemas import (
    MAX_PAGE_LIMIT,
    MAX_PAYLOAD_BYTES,
    ApprovalPayload,
    ApprovalRequestCreate,
    ApprovalRequestDetail,
    as_utc,
)
from app.domains.audit.service import write_audit_log
from app.models import User
from app.models_approval import (
    ApprovalAction,
    ApprovalActionKind,
    ApprovalRequest,
    ApprovalStatus,
)

# 允许的状态转移；终态不在字典中，任何离开终态的转换都会被拒绝
ALLOWED_TRANSITIONS: dict[ApprovalStatus, frozenset[ApprovalStatus]] = {
    ApprovalStatus.pending: frozenset(
        {ApprovalStatus.approved, ApprovalStatus.rejected, ApprovalStatus.expired}
    ),
    ApprovalStatus.approved: frozenset(
        {ApprovalStatus.executing, ApprovalStatus.expired}
    ),
    ApprovalStatus.executing: frozenset(
        {ApprovalStatus.succeeded, ApprovalStatus.failed}
    ),
    ApprovalStatus.rejected: frozenset(),
    ApprovalStatus.expired: frozenset(),
    ApprovalStatus.succeeded: frozenset(),
    ApprovalStatus.failed: frozenset(),
}

# 仍可因到期而失效的状态
EXPIRABLE_STATUSES = frozenset({ApprovalStatus.pending, ApprovalStatus.approved})


class ApprovalNotFoundError(Exception):
    """审批请求不存在，或当前用户无权查看（统一按不存在处理，避免探测）。"""


class ApprovalPermissionError(Exception):
    """当前用户没有审批人权限。"""


class ApprovalSelfApprovalError(Exception):
    """请求人不能审批自己的请求（未开启例外）。"""


class ApprovalStateError(Exception):
    """非法状态转换。"""

    def __init__(self, from_status: ApprovalStatus, to_status: ApprovalStatus) -> None:
        super().__init__(f"不允许从 {from_status.value} 转换到 {to_status.value}")
        self.from_status = from_status
        self.to_status = to_status


class ApprovalExpiredError(Exception):
    """审批请求已过期。"""


class ApprovalConflictError(Exception):
    """并发更新冲突：目标行已被其他事务修改。"""


class ApprovalValidationError(Exception):
    """业务校验失败（有效期、拒绝原因、payload 大小）。"""


class ApprovalIntegrityError(Exception):
    """payload 与 payload_hash 不一致，内容被篡改。"""


# ------------------------------------------------------------------ payload


def canonical_payload(payload: dict[str, Any]) -> str:
    """稳定序列化：键排序、无多余空白，保证同一内容永远得到同一 hash。"""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def compute_payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_payload(payload).encode("utf-8")).hexdigest()


def normalize_payload(payload: ApprovalPayload) -> dict[str, Any]:
    """规范化 payload：结构已由 schema 校验，这里固定落库形态。"""
    raw = payload.storage_payload()
    encoded = canonical_payload(raw)
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ApprovalValidationError(
            f"payload 超过 {MAX_PAYLOAD_BYTES} 字节上限"
        )
    # 通过一次 JSON 往返去掉调用方可能传入的元组等非 JSON 结构
    normalized: dict[str, Any] = json.loads(encoded)
    return normalized


def ensure_request_integrity(request: ApprovalRequest) -> None:
    """重算 payload hash 并与落库值比对；不一致说明内容被改过。"""
    actual = compute_payload_hash(request.payload)
    if actual != request.payload_hash:
        raise ApprovalIntegrityError("审批 payload 与 payload_hash 不一致")


# ------------------------------------------------------------------ 权限


def _is_approver(viewer: User) -> bool:
    return bool(viewer.is_approver or viewer.is_superuser)


def _can_view(viewer: User, request: ApprovalRequest) -> bool:
    return request.owner_id == viewer.id or _is_approver(viewer)


def _require_approver(viewer: User) -> None:
    if not _is_approver(viewer):
        raise ApprovalPermissionError("当前用户没有审批权限")


def _check_self_approval(viewer: User, request: ApprovalRequest) -> bool:
    """返回本次是否属于自批；未开启例外时直接拒绝。"""
    if request.requester_id != viewer.id:
        return False
    if not settings.APPROVAL_ALLOW_SELF_APPROVAL:
        raise ApprovalSelfApprovalError("请求人不能审批自己的请求")
    return True


# ------------------------------------------------------------------ 内部写入


def _append_action(
    *,
    session: Session,
    request: ApprovalRequest,
    kind: ApprovalActionKind,
    actor_id: uuid.UUID | None,
    from_status: ApprovalStatus | None,
    to_status: ApprovalStatus,
    reason: str | None = None,
    self_approved: bool = False,
) -> ApprovalAction:
    action = ApprovalAction(
        owner_id=request.owner_id,
        request_id=request.id,
        actor_id=actor_id,
        kind=kind,
        from_status=from_status,
        to_status=to_status,
        reason=reason,
        payload_hash=request.payload_hash,
        self_approved=self_approved,
    )
    session.add(action)
    return action


def _transition(
    *,
    session: Session,
    request: ApprovalRequest,
    to_status: ApprovalStatus,
    kind: ApprovalActionKind,
    actor_id: uuid.UUID | None,
    reason: str | None = None,
    self_approved: bool = False,
    extra_values: dict[str, Any] | None = None,
    audit_spec: dict[str, Any] | None = None,
) -> ApprovalRequest:
    """乐观锁状态转移：`WHERE id AND version AND status`，命中 0 行即冲突。

    状态检查基于内存中的对象，可能已过期；真正的并发防线是 SQL 的 version 条件，
    因此两个审批人同时批准时，先提交者成功，后提交者得到 `ApprovalConflictError`。

    audit_spec 非空时，audit_logs 写入与状态转移、审批动作同处一个事务：
    审计写失败则整个转移回滚（fail closed，高风险动作不留无审计的状态变更）。
    """
    if to_status not in ALLOWED_TRANSITIONS[request.status]:
        raise ApprovalStateError(request.status, to_status)

    from_status = request.status
    now = datetime.now(UTC)
    values: dict[str, Any] = {
        "status": to_status,
        "updated_at": now,
        "version": request.version + 1,
    }
    if extra_values:
        values.update(extra_values)

    result = session.execute(
        sa.update(ApprovalRequest)
        .where(ApprovalRequest.id == request.id)
        .where(ApprovalRequest.version == request.version)
        .where(ApprovalRequest.status == from_status)
        .values(**values)
    )
    if result.rowcount != 1:
        session.rollback()
        raise ApprovalConflictError(
            "审批请求已被其他操作修改，请刷新后重试"
        )

    _append_action(
        session=session,
        request=request,
        kind=kind,
        actor_id=actor_id,
        from_status=from_status,
        to_status=to_status,
        reason=reason,
        self_approved=self_approved,
    )
    if audit_spec is not None:
        try:
            write_audit_log(session=session, fail_closed=True, **audit_spec)
        except Exception:
            session.rollback()
            raise
    session.commit()
    session.refresh(request)
    return request


def _expire_if_due(
    *, session: Session, request: ApprovalRequest
) -> ApprovalRequest:
    if request.status in EXPIRABLE_STATUSES and as_utc(request.expires_at) <= datetime.now(
        UTC
    ):
        _transition(
            session=session,
            request=request,
            to_status=ApprovalStatus.expired,
            kind=ApprovalActionKind.expire,
            actor_id=None,
            reason="审批请求已超过有效期",
        )
        raise ApprovalExpiredError("审批请求已过期")
    return request


# ------------------------------------------------------------------ 查询


def get_approval_request(
    *, session: Session, viewer: User, request_id: uuid.UUID
) -> ApprovalRequest:
    request = session.get(ApprovalRequest, request_id)
    if request is None or not _can_view(viewer, request):
        raise ApprovalNotFoundError("Approval request not found")
    return request


def get_approval_detail(
    *, session: Session, viewer: User, request_id: uuid.UUID
) -> ApprovalRequestDetail:
    request = get_approval_request(session=session, viewer=viewer, request_id=request_id)
    # 详情提示只读。真正提交时仍由状态机重查权限、时限与 payload hash。
    deadline_passed = (
        request.status in EXPIRABLE_STATUSES
        and as_utc(request.expires_at) <= datetime.now(UTC)
    )
    return ApprovalRequestDetail.model_validate(
        request,
        update={
            "can_review": (
                request.status is ApprovalStatus.pending
                and not deadline_passed
                and _is_approver(viewer)
                and (
                    request.requester_id != viewer.id
                    or settings.APPROVAL_ALLOW_SELF_APPROVAL
                )
            ),
            "can_execute": request.status is ApprovalStatus.approved and not deadline_passed,
            "deadline_passed": deadline_passed,
        },
    )


def list_approval_requests(
    *,
    session: Session,
    viewer: User,
    status: ApprovalStatus | None = None,
    owner_id: uuid.UUID | None = None,
    skip: int = 0,
    limit: int = 20,
) -> tuple[list[ApprovalRequest], int]:
    """普通用户只能看到自己的请求；审批人可跨 owner 查看，可按 owner_id 过滤。"""
    limit = max(1, min(limit, MAX_PAGE_LIMIT))
    statement = select(ApprovalRequest)
    if _is_approver(viewer):
        if owner_id is not None:
            statement = statement.where(ApprovalRequest.owner_id == owner_id)
    else:
        statement = statement.where(ApprovalRequest.owner_id == viewer.id)
    if status is not None:
        statement = statement.where(ApprovalRequest.status == status)

    count = session.exec(
        select(func.count()).select_from(statement.subquery())
    ).one()
    rows = session.exec(
        statement.order_by(
            col(ApprovalRequest.created_at).desc(), col(ApprovalRequest.id)
        )
        .offset(skip)
        .limit(limit)
    ).all()
    return list(rows), count


def list_approval_actions(
    *, session: Session, viewer: User, request_id: uuid.UUID
) -> list[ApprovalAction]:
    request = get_approval_request(session=session, viewer=viewer, request_id=request_id)
    rows = session.exec(
        select(ApprovalAction)
        .where(ApprovalAction.request_id == request.id)
        .where(ApprovalAction.owner_id == request.owner_id)
        .order_by(col(ApprovalAction.seq))
    ).all()
    return list(rows)


# ------------------------------------------------------------------ 写操作


def create_approval_request(
    *,
    session: Session,
    viewer: User,
    data: ApprovalRequestCreate,
    http_request_id: str | None = None,
) -> ApprovalRequest:
    """创建审批请求。创建 ≠ 批准，状态固定为 pending。"""
    now = datetime.now(UTC)
    default_ttl = timedelta(hours=settings.APPROVAL_REQUEST_TTL_HOURS)
    max_ttl = timedelta(hours=settings.APPROVAL_MAX_TTL_HOURS)

    expires_at = as_utc(data.expires_at) if data.expires_at else now + default_ttl
    if expires_at <= now:
        raise ApprovalValidationError("expires_at 必须晚于当前时间")
    if expires_at - now > max_ttl:
        raise ApprovalValidationError(
            f"expires_at 不得超过当前时间 {settings.APPROVAL_MAX_TTL_HOURS} 小时"
        )

    payload = normalize_payload(data.payload)
    request = ApprovalRequest(
        owner_id=viewer.id,
        requester_id=viewer.id,
        action_type=data.action_type,
        target_type=data.target_type,
        target_id=data.target_id,
        payload=payload,
        payload_hash=compute_payload_hash(payload),
        status=ApprovalStatus.pending,
        expires_at=expires_at,
        created_at=now,
        updated_at=now,
        version=1,
    )
    session.add(request)
    session.flush()
    _append_action(
        session=session,
        request=request,
        kind=ApprovalActionKind.submit,
        actor_id=viewer.id,
        from_status=None,
        to_status=ApprovalStatus.pending,
    )
    session.commit()
    session.refresh(request)
    write_audit_log(
        session=session,
        actor_id=viewer.id,
        owner_id=request.owner_id,
        action="submit",
        resource_type="approval_request",
        resource_id=request.id,
        result="success",
        request_id=http_request_id,
        summary={
            "action_type": request.action_type.value,
            "target_type": request.target_type.value,
            "target_id": str(request.target_id),
            "payload_hash": request.payload_hash,
        },
        fail_closed=False,
    )
    session.commit()
    return request


def approve_request(
    *,
    session: Session,
    viewer: User,
    request_id: uuid.UUID,
    reason: str | None = None,
    http_request_id: str | None = None,
) -> ApprovalRequest:
    # 角色先于可见性判定：非审批人对 approve/reject 统一得到 403，
    # 不会因为请求 id 是否存在而改变响应，避免探测他人请求。
    _require_approver(viewer)
    request = get_approval_request(session=session, viewer=viewer, request_id=request_id)
    self_approved = _check_self_approval(viewer, request)
    request = _expire_if_due(session=session, request=request)
    if request.status != ApprovalStatus.pending:
        raise ApprovalStateError(request.status, ApprovalStatus.approved)
    ensure_request_integrity(request)

    now = datetime.now(UTC)
    result = _transition(
        session=session,
        request=request,
        to_status=ApprovalStatus.approved,
        kind=ApprovalActionKind.approve,
        actor_id=viewer.id,
        reason=reason,
        self_approved=self_approved,
        extra_values={
            "approver_id": viewer.id,
            "decided_at": now,
            "reason": reason,
        },
        audit_spec={
            "actor_id": viewer.id,
            "owner_id": request.owner_id,
            "action": "approve",
            "resource_type": "approval_request",
            "resource_id": request.id,
            "result": "success",
            "request_id": http_request_id,
            "summary": {
                "action_type": request.action_type.value,
                "target_type": request.target_type.value,
                "target_id": str(request.target_id),
                "payload_hash": request.payload_hash,
                "self_approved": self_approved,
            },
        },
    )
    return result


def reject_request(
    *,
    session: Session,
    viewer: User,
    request_id: uuid.UUID,
    reason: str | None,
    http_request_id: str | None = None,
) -> ApprovalRequest:
    if reason is None or not reason.strip():
        raise ApprovalValidationError("拒绝审批必须填写原因")
    _require_approver(viewer)
    request = get_approval_request(session=session, viewer=viewer, request_id=request_id)
    self_approved = _check_self_approval(viewer, request)
    request = _expire_if_due(session=session, request=request)
    if request.status != ApprovalStatus.pending:
        raise ApprovalStateError(request.status, ApprovalStatus.rejected)

    now = datetime.now(UTC)
    result = _transition(
        session=session,
        request=request,
        to_status=ApprovalStatus.rejected,
        kind=ApprovalActionKind.reject,
        actor_id=viewer.id,
        reason=reason.strip(),
        self_approved=self_approved,
        extra_values={
            "approver_id": viewer.id,
            "decided_at": now,
            "reason": reason.strip(),
        },
        audit_spec={
            "actor_id": viewer.id,
            "owner_id": request.owner_id,
            "action": "reject",
            "resource_type": "approval_request",
            "resource_id": request.id,
            "result": "success",
            "request_id": http_request_id,
            "summary": {
                "action_type": request.action_type.value,
                "target_type": request.target_type.value,
                "target_id": str(request.target_id),
                "payload_hash": request.payload_hash,
            },
        },
    )
    return result


def revalidate_for_execution(
    *, session: Session, request: ApprovalRequest
) -> ApprovalRequest:
    """EC-042 执行前的统一复检：过期先落库为 expired，hash 不一致直接拒绝。

    必须在读取目标对象之前调用——目标校验依赖 payload，被篡改的 payload
    应先被 hash 拦下，而不是拿篡改后的内容去比价。
    """
    request = _expire_if_due(session=session, request=request)
    ensure_request_integrity(request)
    return request


def begin_execution(
    *,
    session: Session,
    request: ApprovalRequest,
    actor_id: uuid.UUID | None = None,
) -> ApprovalRequest:
    """EC-042 执行入口的第一步：批准后、执行前重新校验并占用状态。

    本函数不执行外部写；它只把 approved 变成 executing，防止同一审批被执行两次。
    """
    request = revalidate_for_execution(session=session, request=request)
    if request.status != ApprovalStatus.approved:
        raise ApprovalStateError(request.status, ApprovalStatus.executing)

    return _transition(
        session=session,
        request=request,
        to_status=ApprovalStatus.executing,
        kind=ApprovalActionKind.begin_execution,
        actor_id=actor_id,
    )


def complete_execution(
    *,
    session: Session,
    request: ApprovalRequest,
    succeeded: bool,
    reason: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> ApprovalRequest:
    target = ApprovalStatus.succeeded if succeeded else ApprovalStatus.failed
    if request.status != ApprovalStatus.executing:
        raise ApprovalStateError(request.status, target)

    return _transition(
        session=session,
        request=request,
        to_status=target,
        kind=(
            ApprovalActionKind.succeed if succeeded else ApprovalActionKind.fail
        ),
        actor_id=actor_id,
        reason=reason,
    )
