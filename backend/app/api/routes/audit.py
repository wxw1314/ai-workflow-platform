"""EC-043 审计日志只读查询 API。

不提供任何写/删端点；审计记录只由内部业务 Service 写入。
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import CurrentUser, SessionDep
from app.domains.audit.schemas import AuditLogPublic, AuditLogsPublic
from app.domains.audit.service import list_audit_logs
from app.models_audit import AuditLog

router = APIRouter(prefix="/audit", tags=["audit"])

NOT_FOUND = "Audit log not found"


def _can_view(viewer: Any, log: AuditLog) -> bool:
    return log.owner_id == viewer.id or bool(
        getattr(viewer, "is_approver", False) or getattr(viewer, "is_superuser", False)
    )


@router.get("/logs", response_model=AuditLogsPublic)
def list_audit_logs_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    owner_id: uuid.UUID | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    request_id: str | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> Any:
    rows, count = list_audit_logs(
        session=session,
        viewer=current_user,
        owner_id=owner_id,
        action=action,
        resource_type=resource_type,
        request_id=request_id,
        skip=skip,
        limit=limit,
    )
    return AuditLogsPublic(
        data=[AuditLogPublic.model_validate(r) for r in rows],
        count=count,
    )


@router.get("/logs/{log_id}", response_model=AuditLogPublic)
def get_audit_log_endpoint(
    session: SessionDep,
    current_user: CurrentUser,
    log_id: uuid.UUID,
) -> Any:
    log = session.get(AuditLog, log_id)
    if log is None or not _can_view(current_user, log):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return AuditLogPublic.model_validate(log)
