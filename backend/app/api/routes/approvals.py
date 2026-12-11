"""EC-041 审批请求 API：创建、查询、批准、拒绝与审计链。

EC-042 追加：受控执行（execute）与执行记录查询。

错误语义：
- 404：请求不存在，或普通用户查看他人请求（统一按不存在处理）。
- 403：没有审批人角色；或请求人自批（未开启例外）。
- 409：非法状态转换、已过期、并发冲突、payload 与 hash 不一致、目标已漂移。
- 422：请求体非法（动作/目标不配对、payload 含 float 或超限、拒绝原因为空、
  执行参数越界或 Adapter 不支持）。
- 429：执行接口按用户限流。
"""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.core.rate_limit import enforce_execution_rate_limit
from app.domains.approvals import execution_service, service
from app.domains.approvals.execution_schemas import (
    ExecutionAdapterUnavailableError,
    ExecutionConflictError,
    ExecutionCreate,
    ExecutionPublic,
    ExecutionsPublic,
    ExecutionTargetChangedError,
    ExecutionValidationError,
)
from app.domains.approvals.schemas import (
    MAX_PAGE_LIMIT,
    ApprovalActionPublic,
    ApprovalActionsPublic,
    ApprovalApproveRequest,
    ApprovalRejectRequest,
    ApprovalRequestCreate,
    ApprovalRequestDetail,
    ApprovalRequestPublic,
    ApprovalRequestsPublic,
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
)
from app.models_approval import ApprovalStatus

router = APIRouter(prefix="/approvals", tags=["approvals"])

NOT_FOUND = "Approval request not found"

# 允许发起审批写操作的前端来源（与 CORS 配置保持一致）
TRUSTED_ORIGINS = {settings.FRONTEND_HOST.rstrip("/")}


def verify_request_origin(request: Request) -> None:
    """审批写操作的 CSRF 防护。

    浏览器会话走 httpOnly Cookie，跨站表单/脚本可携带 Cookie 发起写请求，
    因此对 Cookie 凭据额外校验 Origin；Bearer 头必须由脚本显式设置，
    跨站表单无法伪造，直接放行。

    SameSite=lax 仍是第一道防线，这里防的是配置被改成 none 或同站子域场景。
    """
    if request.headers.get("authorization"):
        return
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in TRUSTED_ORIGINS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-site request rejected",
        )


def _to_http(exc: Exception) -> HTTPException:
    """领域异常 → HTTP 错误；未识别的异常继续上抛（交给全局 500 处理）。"""
    if isinstance(exc, ApprovalNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND
        )
    if isinstance(exc, (ApprovalPermissionError, ApprovalSelfApprovalError)):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        )
    if isinstance(
        exc,
        (
            ApprovalStateError,
            ApprovalExpiredError,
            ApprovalConflictError,
            ApprovalIntegrityError,
            # EC-042：目标对象在审批后被改动/删除，审批内容不再成立
            ExecutionTargetChangedError,
            ExecutionConflictError,
        ),
    ):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(
        exc, (ApprovalValidationError, ExecutionValidationError, ExecutionAdapterUnavailableError)
    ):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        )
    raise exc


def enforce_execute_rate_limit(
    request: Request, current_user: CurrentUser
) -> None:
    """执行接口按用户限流；放在依赖里，未通过限流时不会读取或改动数据。"""
    _ = request
    enforce_execution_rate_limit(str(current_user.id))


@router.post(
    "/requests",
    response_model=ApprovalRequestPublic,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_request_origin)],
)
def create_approval_request_endpoint(
    request: Request,
    session: SessionDep,
    current_user: CurrentUser,
    data: ApprovalRequestCreate,
) -> Any:
    try:
        return service.create_approval_request(
            session=session,
            viewer=current_user,
            data=data,
            http_request_id=request.headers.get("x-request-id"),
        )
    except Exception as exc:  # noqa: BLE001 - 统一映射领域异常
        raise _to_http(exc)


@router.get("/requests", response_model=ApprovalRequestsPublic)
def list_approval_requests_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    request_status: ApprovalStatus | None = Query(default=None, alias="status"),
    owner_id: uuid.UUID | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=MAX_PAGE_LIMIT),
) -> Any:
    rows, count = service.list_approval_requests(
        session=session,
        viewer=current_user,
        status=request_status,
        owner_id=owner_id,
        skip=skip,
        limit=limit,
    )
    return ApprovalRequestsPublic(
        data=[ApprovalRequestPublic.model_validate(row) for row in rows],
        count=count,
    )


@router.get("/requests/{request_id}")
def get_approval_request_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    request_id: uuid.UUID,
) -> ApprovalRequestDetail:
    try:
        return service.get_approval_detail(
            session=session, viewer=current_user, request_id=request_id
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)


@router.get(
    "/requests/{request_id}/actions", response_model=ApprovalActionsPublic
)
def list_approval_actions_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    request_id: uuid.UUID,
) -> Any:
    try:
        actions = service.list_approval_actions(
            session=session, viewer=current_user, request_id=request_id
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)
    return ApprovalActionsPublic(
        data=[ApprovalActionPublic.model_validate(action) for action in actions],
        count=len(actions),
    )


@router.post(
    "/requests/{request_id}/approve",
    response_model=ApprovalRequestPublic,
    dependencies=[Depends(verify_request_origin)],
)
def approve_request_endpoint(
    request: Request,
    session: SessionDep,
    current_user: CurrentUser,
    request_id: uuid.UUID,
    data: ApprovalApproveRequest | None = None,
) -> Any:
    try:
        return service.approve_request(
            session=session,
            viewer=current_user,
            request_id=request_id,
            reason=data.reason if data else None,
            http_request_id=request.headers.get("x-request-id"),
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)


@router.post(
    "/requests/{request_id}/reject",
    response_model=ApprovalRequestPublic,
    dependencies=[Depends(verify_request_origin)],
)
def reject_request_endpoint(
    request: Request,
    session: SessionDep,
    current_user: CurrentUser,
    request_id: uuid.UUID,
    data: ApprovalRejectRequest,
) -> Any:
    try:
        return service.reject_request(
            session=session,
            viewer=current_user,
            request_id=request_id,
            reason=data.reason,
            http_request_id=request.headers.get("x-request-id"),
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)


@router.post(
    "/requests/{request_id}/execute",
    response_model=ExecutionPublic,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(verify_request_origin),
        Depends(enforce_execute_rate_limit),
    ],
)
def execute_request_endpoint(
    request: Request,
    session: SessionDep,
    current_user: CurrentUser,
    request_id: uuid.UUID,
    data: ExecutionCreate | None = None,
) -> Any:
    """执行已批准的请求。请求人本人与审批人都可以触发，均落审计。"""
    try:
        return execution_service.execute_approved_action(
            session=session,
            viewer=current_user,
            request_id=request_id,
            idempotency_key=data.idempotency_key if data else None,
            adapter_key=data.adapter_key if data else None,
            http_request_id=request.headers.get("x-request-id"),
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)


@router.get(
    "/requests/{request_id}/executions", response_model=ExecutionsPublic
)
def list_executions_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    request_id: uuid.UUID,
) -> Any:
    try:
        rows = execution_service.list_action_executions(
            session=session, viewer=current_user, request_id=request_id
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)
    return ExecutionsPublic(
        data=[ExecutionPublic.model_validate(row) for row in rows],
        count=len(rows),
    )
