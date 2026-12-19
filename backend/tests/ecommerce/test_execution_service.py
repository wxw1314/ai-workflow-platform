"""EC-042 受控执行 Service 测试。

覆盖：执行前重新校验（状态 / hash / 目标漂移 / 字段白名单）、幂等、
Adapter 成功/失败/超时、审计链、可见性与权限。
"""

import time
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import update
from sqlmodel import Session, col, select

from app import crud
from app.core.config import settings
from app.domains.approvals import execution_service
from app.domains.approvals.execution_adapters import registry
from app.domains.approvals.execution_schemas import (
    ExecutionConflictError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionTargetChangedError,
    ExecutionValidationError,
)
from app.domains.approvals.schemas import (
    ApprovalPayload,
    ApprovalRequestCreate,
)
from app.domains.approvals.service import (
    ApprovalExpiredError,
    ApprovalIntegrityError,
    ApprovalNotFoundError,
    ApprovalStateError,
    approve_request,
    create_approval_request,
)
from app.models import User, UserCreate
from app.models_approval import (
    ActionExecution,
    ApprovalAction,
    ApprovalActionKind,
    ApprovalActionType,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalTargetType,
    ExecutionStatus,
)
from app.models_ecommerce import (
    Platform,
    Product,
    ProductStatus,
    SourceType,
)


def _make_user(db: Session, tag: str, *, is_approver: bool = False) -> User:
    email = f"ec042-svc-{tag}-{uuid.uuid4().hex[:8]}@example.com"
    user = crud.create_user(
        session=db, user_create=UserCreate(email=email, password="password12345")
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


def _make_product(
    db: Session, owner: User, *, price: str = "100.00"
) -> Product:
    product = Product(
        owner_id=owner.id,
        sku=f"SKU-{uuid.uuid4().hex[:8]}",
        platform=Platform.taobao,
        title="执行测试商品",
        status=ProductStatus.active,
        list_price=Decimal(price),
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def _approved_request(
    db: Session,
    requester: User,
    approver: User,
    product: Product,
    *,
    before: str | None = None,
    after: str = "110.00",
) -> ApprovalRequest:
    request = create_approval_request(
        session=db,
        viewer=requester,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": before or str(product.list_price)},
                after={"price": after},
                note="EC-042 执行测试",
            ),
        ),
    )
    return approve_request(
        session=db, viewer=approver, request_id=request.id, reason=None
    )


def _execute(db: Session, viewer: User, request: ApprovalRequest, **kwargs):
    return execution_service.execute_approved_action(
        session=db, viewer=viewer, request_id=request.id, **kwargs
    )


def _executions(db: Session, request: ApprovalRequest) -> list[ActionExecution]:
    return list(
        db.exec(
            select(ActionExecution).where(ActionExecution.request_id == request.id)
        ).all()
    )


def _actions(db: Session, request: ApprovalRequest) -> list[ApprovalAction]:
    return list(
        db.exec(
            select(ApprovalAction)
            .where(ApprovalAction.request_id == request.id)
            .order_by(col(ApprovalAction.seq))
        ).all()
    )


# ---------------------------------------------------------------- 状态校验


def test_pending_request_cannot_execute(
    db: Session, requester: User
) -> None:
    product = _make_product(db, requester)
    request = create_approval_request(
        session=db,
        viewer=requester,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": "100.00"}, after={"price": "110.00"}
            ),
        ),
    )
    with pytest.raises(ApprovalStateError):
        _execute(db, requester, request)
    assert _executions(db, request) == []


def test_rejected_request_cannot_execute(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = create_approval_request(
        session=db,
        viewer=requester,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": "100.00"}, after={"price": "110.00"}
            ),
        ),
    )
    from app.domains.approvals.service import reject_request

    reject_request(
        session=db, viewer=approver, request_id=request.id, reason="不批准"
    )
    with pytest.raises(ApprovalStateError):
        _execute(db, requester, request)


def test_expired_approved_request_cannot_execute(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)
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

    with pytest.raises(ApprovalExpiredError):
        _execute(db, requester, request)
    assert _executions(db, request) == []


def test_tampered_payload_blocks_execution(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)
    # 直接改库模拟篡改：payload 变了但 hash 没变
    db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.id == request.id)
        .values(payload={"before": {"price": "1.00"}, "after": {"price": "2.00"}})
    )
    db.commit()
    db.refresh(request)

    with pytest.raises(ApprovalIntegrityError):
        _execute(db, requester, request)
    assert _executions(db, request) == []


# ---------------------------------------------------------------- 目标校验


def test_price_drift_blocks_execution(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)
    # 审批后商品价格被别处改动
    product.list_price = Decimal("95.00")
    db.add(product)
    db.commit()

    with pytest.raises(ExecutionTargetChangedError):
        _execute(db, requester, request)
    assert _executions(db, request) == []


def test_missing_target_blocks_execution(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)
    db.delete(product)
    db.commit()

    with pytest.raises(ExecutionTargetChangedError):
        _execute(db, requester, request)


def test_disallowed_payload_field_rejected(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = create_approval_request(
        session=db,
        viewer=requester,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": "100.00", "cost": "50.00"},
                after={"price": "110.00", "cost": "50.00"},
            ),
        ),
    )
    approve_request(session=db, viewer=approver, request_id=request.id, reason=None)

    with pytest.raises(ExecutionValidationError, match="cost"):
        _execute(db, requester, request)
    assert _executions(db, request) == []


# ---------------------------------------------------------------- 正常执行


def test_requester_executes_approved_request(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    execution = _execute(db, requester, request)

    assert execution.status is ExecutionStatus.succeeded
    assert execution.external_ref and execution.external_ref.startswith("demo-")
    assert execution.adapter_key == "demo"
    assert execution.finished_at is not None
    db.refresh(request)
    assert request.status is ApprovalStatus.succeeded

    kinds = [a.kind for a in _actions(db, request)]
    assert kinds == [
        ApprovalActionKind.submit,
        ApprovalActionKind.approve,
        ApprovalActionKind.begin_execution,
        ApprovalActionKind.succeed,
    ]
    # 提交人 / 审批人 / 执行人都要能追溯到本人
    assert _actions(db, request)[2].actor_id == requester.id
    assert _actions(db, request)[3].actor_id == requester.id


def test_approver_can_execute(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    execution = _execute(db, approver, request)

    assert execution.status is ExecutionStatus.succeeded
    assert _actions(db, request)[2].actor_id == approver.id


def test_stranger_cannot_execute(
    db: Session, requester: User, approver: User, stranger: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    with pytest.raises(ApprovalNotFoundError):
        _execute(db, stranger, request)


# ---------------------------------------------------------------- 幂等


def test_repeat_execution_is_idempotent(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    first = _execute(db, requester, request)
    second = _execute(db, requester, request)

    assert first.id == second.id
    assert len(_executions(db, request)) == 1
    # 第二次没有再写 begin_execution/succeed 审计
    kinds = [a.kind for a in _actions(db, request)]
    assert kinds.count(ApprovalActionKind.begin_execution) == 1


def test_custom_idempotency_key_is_reused(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    first = _execute(db, requester, request, idempotency_key="client-key-1")
    second = _execute(db, requester, request, idempotency_key="client-key-1")

    assert first.id == second.id
    assert len(_executions(db, request)) == 1


def test_idempotency_key_used_by_other_request_conflicts(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    first_request = _approved_request(db, requester, approver, product)
    _execute(db, requester, first_request, idempotency_key="shared-key")

    second_request = _approved_request(db, requester, approver, product)
    with pytest.raises(ExecutionConflictError):
        _execute(db, requester, second_request, idempotency_key="shared-key")


def test_idempotency_key_length_is_validated(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    with pytest.raises(ExecutionValidationError):
        _execute(db, requester, request, idempotency_key="x" * 129)
    with pytest.raises(ExecutionValidationError):
        _execute(db, requester, request, idempotency_key="   ")


# ---------------------------------------------------------------- Adapter


def test_unknown_adapter_is_rejected(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    with pytest.raises(ExecutionValidationError, match="未启用"):
        _execute(db, requester, request, adapter_key="no-such-adapter")
    db.refresh(request)
    assert request.status is ApprovalStatus.approved


class _FailingAdapter:
    key = "test-failing"

    def supports(self, action_type: ApprovalActionType) -> bool:
        return True

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        raise RuntimeError("平台返回 500")


class _SlowAdapter:
    key = "test-slow"

    def supports(self, action_type: ApprovalActionType) -> bool:
        return True

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        time.sleep(0.5)
        return ExecutionResult.succeeded(external_ref="too-late")


@pytest.fixture()
def registered_adapters() -> Generator[None]:
    unique = uuid.uuid4().hex[:6]

    class Failing(_FailingAdapter):
        key = f"test-failing-{unique}"

    class Slow(_SlowAdapter):
        key = f"test-slow-{unique}"

    registry.register(Failing())
    registry.register(Slow())
    yield
    # 注册表没有反注册接口：key 唯一，不影响其他用例


@pytest.mark.usefixtures("registered_adapters")
def test_adapter_failure_marks_request_failed(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)
    failing_key = next(k for k in registry.keys() if k.startswith("test-failing"))

    execution = _execute(db, requester, request, adapter_key=failing_key)

    assert execution.status is ExecutionStatus.failed
    assert execution.error_code == "adapter_error"
    assert "平台返回 500" in (execution.error_message or "")
    db.refresh(request)
    assert request.status is ApprovalStatus.failed
    assert _actions(db, request)[-1].kind is ApprovalActionKind.fail


@pytest.mark.usefixtures("registered_adapters")
def test_adapter_timeout_stays_executing_and_never_retries(
    db: Session,
    requester: User,
    approver: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)
    slow_key = next(k for k in registry.keys() if k.startswith("test-slow"))

    monkeypatch.setattr(settings, "EXECUTION_TIMEOUT_SECONDS", 0.05)
    execution = _execute(db, requester, request, adapter_key=slow_key)

    assert execution.status is ExecutionStatus.unknown
    assert execution.error_code == "timeout"
    db.refresh(request)
    # 结果未知：审批停在 executing，等待人工查询，不自动成功也不自动失败
    assert request.status is ApprovalStatus.executing

    # 同一幂等键再次调用只会返回原记录，不会重放 Adapter
    again = _execute(db, requester, request, adapter_key=slow_key)
    assert again.id == execution.id
    assert len(_executions(db, request)) == 1


# ---------------------------------------------------------------- 执行记录查询


def test_list_executions_respects_visibility(
    db: Session, requester: User, approver: User, stranger: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)
    _execute(db, requester, request)

    assert len(
        execution_service.list_action_executions(
            session=db, viewer=requester, request_id=request.id
        )
    ) == 1
    assert len(
        execution_service.list_action_executions(
            session=db, viewer=approver, request_id=request.id
        )
    ) == 1
    with pytest.raises(ApprovalNotFoundError):
        execution_service.list_action_executions(
            session=db, viewer=stranger, request_id=request.id
        )


def test_execution_summary_records_normalized_payload(
    db: Session, requester: User, approver: User
) -> None:
    product = _make_product(db, requester)
    request = _approved_request(db, requester, approver, product)

    execution = _execute(db, requester, request, idempotency_key="summary-key")

    summary = execution.request_summary
    assert summary["payload_hash"] == request.payload_hash
    assert summary["idempotency_key"] == "summary-key"
    assert summary["target_id"] == str(product.id)
    assert summary["adapter_key"] == "demo"
