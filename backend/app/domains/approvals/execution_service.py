"""EC-042 受控执行 Service：执行前重新校验 + 幂等 + 状态占用。

执行顺序固定，任何一步不通过都不调用 Adapter：

1. 取审批请求并校验可见性（请求人或审批人）。
2. 幂等键查重：已存在执行记录直接返回，不再执行。
3. 重新校验：状态 == approved、未过期、payload hash 一致、目标对象仍在且 owner 匹配、
   `payload.before` 与当前值一致（数据漂移即拒绝）、参数在白名单内、Adapter 支持该动作。
4. `begin_execution` 用乐观锁把 approved 改成 executing，先占状态再调外部。
5. 调用 Adapter（硬超时）。成功/失败写回执行记录并推进审批状态；
   超时或结果不确定记为 unknown，审批停在 executing，绝不自动重新提交。

LLM / Agent Tool 不暴露本 Service，执行入口只允许已认证用户调用。
"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlmodel import Session, col, select

from app.core.config import settings
from app.domains.approvals.execution_adapters import (
    ExecutionAdapter,
    registry,
)
from app.domains.approvals.execution_schemas import (
    ALLOWED_TARGET_FIELDS,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    ExecutionAdapterUnavailableError,
    ExecutionConflictError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionTargetChangedError,
    ExecutionValidationError,
)
from app.domains.approvals.service import (
    ApprovalStateError,
    begin_execution,
    complete_execution,
    get_approval_request,
    revalidate_for_execution,
)
from app.domains.audit.service import write_audit_log
from app.domains.products.service import ProductNotFoundError, get_product
from app.models import User
from app.models_approval import (
    ActionExecution,
    ApprovalActionType,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalTargetType,
    ExecutionStatus,
)
from app.models_ecommerce import Promotion

# 已结算的执行状态；running/unknown 仍可能在外部产生副作用，不能重提
SETTLED_STATUSES = frozenset(
    {ExecutionStatus.succeeded, ExecutionStatus.failed}
)


def _now() -> datetime:
    return datetime.now(UTC)


def resolve_idempotency_key(
    request_id: uuid.UUID, provided: str | None
) -> str:
    """幂等键：调用方可指定，省略时按审批请求 id 生成，保证默认只执行一次。"""
    key = (provided or str(request_id)).strip()
    if not key:
        raise ExecutionValidationError("幂等键不能为空")
    if len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ExecutionValidationError(
            f"幂等键不得超过 {MAX_IDEMPOTENCY_KEY_LENGTH} 字符"
        )
    return key


def _get_execution(
    *, session: Session, owner_id: uuid.UUID, idempotency_key: str
) -> ActionExecution | None:
    return session.exec(
        select(ActionExecution)
        .where(ActionExecution.owner_id == owner_id)
        .where(ActionExecution.idempotency_key == idempotency_key)
    ).first()


# ------------------------------------------------------------------ 目标校验


def _check_allowed_fields(
    action_type: ApprovalActionType, payload: dict[str, Any]
) -> None:
    allowed = ALLOWED_TARGET_FIELDS[action_type]
    for section in ("before", "after"):
        section_data = payload.get(section) or {}
        extra = set(section_data) - allowed
        if extra:
            raise ExecutionValidationError(
                f"{action_type.value} 不允许执行字段 {sorted(extra)}，"
                f"仅允许 {sorted(allowed)}"
            )


def _price_matches(expected: Any, actual: Decimal | None) -> bool:
    if actual is None:
        return False
    try:
        return Decimal(str(expected)) == actual
    except (InvalidOperation, ValueError):
        return False


def _validate_target(
    *, session: Session, request: ApprovalRequest
) -> None:
    """目标对象必须在、属于同一 owner，且与审批时的 before 值一致。"""
    before = request.payload.get("before") or {}

    if request.target_type is ApprovalTargetType.product:
        try:
            product = get_product(
                session=session,
                owner_id=request.owner_id,
                product_id=request.target_id,
            )
        except ProductNotFoundError:
            raise ExecutionTargetChangedError(
                "目标商品不存在或不属于当前租户，审批已失效"
            ) from None
        if "price" in before and not _price_matches(before["price"], product.list_price):
            raise ExecutionTargetChangedError(
                "商品价格在审批后已变化，需重新提交审批"
            )
        return

    if request.target_type is ApprovalTargetType.promotion:
        promotion = session.get(Promotion, request.target_id)
        if promotion is None or promotion.owner_id != request.owner_id:
            raise ExecutionTargetChangedError(
                "目标促销不存在或不属于当前租户，审批已失效"
            )
        if "status" in before and str(before["status"]) != promotion.status.value:
            raise ExecutionTargetChangedError(
                "促销状态在审批后已变化，需重新提交审批"
            )
        return

    raise ExecutionValidationError(
        f"不支持的目标类型 {request.target_type.value}"
    )


# ------------------------------------------------------------------ Adapter


def resolve_adapter(action_type: ApprovalActionType, adapter_key: str | None) -> ExecutionAdapter:
    key = adapter_key or settings.EXECUTION_ADAPTER
    try:
        adapter = registry.get(key)
    except ExecutionAdapterUnavailableError:
        raise ExecutionValidationError(f"执行适配器未启用: {key}") from None
    if not adapter.supports(action_type):
        raise ExecutionValidationError(
            f"适配器 {key} 不支持动作 {action_type.value}"
        )
    return adapter


def _run_adapter(
    adapter: ExecutionAdapter, request: ExecutionRequest
) -> ExecutionResult:
    """带硬超时的同步调用；超时结果按 unknown 处理，不重试。"""
    timeout = settings.EXECUTION_TIMEOUT_SECONDS
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="execution-adapter")
    try:
        future = pool.submit(adapter.execute, request)
        return future.result(timeout=timeout)
    except FutureTimeoutError:
        future.cancel()
        return ExecutionResult.unknown(
            error_code="timeout",
            error_message=f"适配器执行超过 {timeout:g}s，结果未知",
        )
    except Exception as exc:  # noqa: BLE001 - Adapter 任何异常都不得冒泡成 500
        return ExecutionResult.failed(
            error_code="adapter_error",
            error_message=f"{type(exc).__name__}: {exc}",
        )
    finally:
        pool.shutdown(wait=False)


def _execution_summary(
    request: ApprovalRequest, adapter_key: str, idempotency_key: str
) -> dict[str, Any]:
    return {
        "action_type": request.action_type.value,
        "target_type": request.target_type.value,
        "target_id": str(request.target_id),
        "payload": request.payload,
        "payload_hash": request.payload_hash,
        "adapter_key": adapter_key,
        "idempotency_key": idempotency_key,
    }


# ------------------------------------------------------------------ 查询


def list_action_executions(
    *, session: Session, viewer: User, request_id: uuid.UUID
) -> list[ActionExecution]:
    request = get_approval_request(session=session, viewer=viewer, request_id=request_id)
    rows = session.exec(
        select(ActionExecution)
        .where(ActionExecution.request_id == request.id)
        .where(ActionExecution.owner_id == request.owner_id)
        .order_by(col(ActionExecution.created_at), col(ActionExecution.id))
    ).all()
    return list(rows)


# ------------------------------------------------------------------ 执行


def execute_approved_action(
    *,
    session: Session,
    viewer: User,
    request_id: uuid.UUID,
    idempotency_key: str | None = None,
    adapter_key: str | None = None,
    http_request_id: str | None = None,
) -> ActionExecution:
    """执行一个已批准的审批请求。

    执行人可以是请求人本人，也可以是审批人；两者都会以 `actor_id` 落审计。
    """
    request = get_approval_request(session=session, viewer=viewer, request_id=request_id)
    key = resolve_idempotency_key(request.id, idempotency_key)

    existing = _get_execution(
        session=session, owner_id=request.owner_id, idempotency_key=key
    )
    if existing is not None:
        if existing.request_id != request.id:
            raise ExecutionConflictError("幂等键已被其他审批请求使用")
        # 已结算或进行中的执行直接返回，重复调用不会再次触发外部写
        return existing

    # 状态与数据校验放在调用 Adapter 之前：先复检过期与 hash，
    # 再用（已确认未被篡改的）payload 校验目标对象
    revalidate_for_execution(session=session, request=request)
    if request.status is not ApprovalStatus.approved:
        raise ApprovalStateError(request.status, ApprovalStatus.executing)
    _check_allowed_fields(request.action_type, request.payload)
    _validate_target(session=session, request=request)
    adapter = resolve_adapter(request.action_type, adapter_key)

    # 先占状态再调外部：并发执行第二个请求会在乐观锁上失败
    request = begin_execution(
        session=session, request=request, actor_id=viewer.id
    )

    # 高风险动作：begin_execution 审计写入失败即回滚，不调外部
    write_audit_log(
        session=session,
        actor_id=viewer.id,
        owner_id=request.owner_id,
        action="begin_execution",
        resource_type="approval_request",
        resource_id=request.id,
        result="success",
        request_id=http_request_id,
        summary={
            "action_type": request.action_type.value,
            "target_type": request.target_type.value,
            "target_id": str(request.target_id),
            "payload_hash": request.payload_hash,
            "adapter_key": adapter.key,
            "idempotency_key": key,
        },
        fail_closed=True,
    )

    started_at = _now()
    execution = ActionExecution(
        owner_id=request.owner_id,
        request_id=request.id,
        idempotency_key=key,
        adapter_key=adapter.key,
        status=ExecutionStatus.running,
        attempt=1,
        request_summary=_execution_summary(request, adapter.key, key),
        started_at=started_at,
        created_at=started_at,
    )
    session.add(execution)
    session.commit()
    session.refresh(execution)

    result = _run_adapter(
        adapter,
        ExecutionRequest(
            request_id=request.id,
            owner_id=request.owner_id,
            action_type=request.action_type,
            target_type=request.target_type,
            target_id=request.target_id,
            payload=request.payload,
            idempotency_key=key,
        ),
    )

    finished_at = _now()
    execution.status = result.status
    execution.external_ref = result.external_ref
    execution.response_summary = result.response_summary or None
    execution.error_code = result.error_code
    execution.error_message = result.error_message
    execution.finished_at = finished_at
    session.add(execution)
    session.commit()
    session.refresh(execution)

    # 执行结果审计：succeeded/failed/unknown 全部落记录，fail closed
    write_audit_log(
        session=session,
        actor_id=viewer.id,
        owner_id=request.owner_id,
        action=f"execution_{result.status.value}",
        resource_type="approval_request",
        resource_id=request.id,
        result=(
            "success"
            if result.status is ExecutionStatus.succeeded
            else "failed"
            if result.status is ExecutionStatus.failed
            else "unknown"
        ),
        request_id=http_request_id,
        error_category=result.error_code,
        error_message=result.error_message,
        summary={
            "action_type": request.action_type.value,
            "target_id": str(request.target_id),
            "idempotency_key": key,
            "adapter_key": adapter.key,
            "execution_id": str(execution.id),
        },
        fail_closed=True,
    )
    session.commit()

    if result.status in SETTLED_STATUSES:
        complete_execution(
            session=session,
            request=request,
            succeeded=result.status is ExecutionStatus.succeeded,
            reason=result.error_message or result.external_ref,
            actor_id=viewer.id,
        )
    # unknown：审批停在 executing，等待人工确认，不自动重提
    return execution
