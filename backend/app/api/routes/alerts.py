"""EC-045 告警与收件人 API 路由。

告警端点：
  POST   /alerts                       — 触发告警（通常由 scheduler 调用，此处也暴露 HTTP 端点）
  GET    /alerts                       — 列表，支持 status 过滤
  GET    /alerts/{alert_id}            — 详情
  POST   /alerts/{alert_id}/acknowledge
  POST   /alerts/{alert_id}/resolve

收件人端点：
  GET    /notification-recipients
  POST   /notification-recipients
  DELETE /notification-recipients/{recipient_id}

owner_id 一律取自认证用户，前端不可传入。
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep, get_current_active_superuser
from app.domains.monitoring.alert_schemas import (
    AlertCreate,
    AlertPublic,
    AlertsPublic,
    AlertStatus,
    RecipientCreate,
    RecipientPublic,
)
from app.domains.monitoring.alert_service import (
    AlertNotFoundError,
    acknowledge_alert,
    get_alert,
    list_alerts,
    raise_alert,
    resolve_alert,
)
from app.domains.monitoring.notification_service import (
    InvalidRecipientAddress,
    RecipientNotFoundError,
    create_recipient,
    delete_recipient,
    list_recipients,
)
from app.models import User

CurrentSuperuser = Annotated[User, Depends(get_current_active_superuser)]

router = APIRouter(tags=["alerts"])


# ---------------------------------------------------------------------------
# 告警
# ---------------------------------------------------------------------------


@router.post("/alerts", response_model=AlertPublic, status_code=201)
def create_alert(
    session: SessionDep,
    _current_user: CurrentSuperuser,
    body: AlertCreate,
) -> Any:
    """触发告警（仅 superuser；调度器走内部 Service 调用）。

    告警归属监控任务所有者，而非触发操作的 superuser。
    """
    from app.models_ecommerce import MonitoringTask

    task = session.get(MonitoringTask, body.task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Monitoring task not found")
    return raise_alert(session=session, owner_id=task.owner_id, data=body)


@router.get("/alerts", response_model=AlertsPublic)
def list_alerts_route(
    session: SessionDep,
    current_user: CurrentUser,
    status: AlertStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> Any:
    return list_alerts(
        session=session,
        owner_id=current_user.id,
        status=status,
        skip=skip,
        limit=limit,
        view_all=current_user.is_superuser,
    )


@router.get("/alerts/{alert_id}", response_model=AlertPublic)
def get_alert_route(
    session: SessionDep,
    current_user: CurrentUser,
    alert_id: uuid.UUID,
) -> Any:
    try:
        return get_alert(
            session=session,
            owner_id=current_user.id,
            alert_id=alert_id,
            view_all=current_user.is_superuser,
        )
    except AlertNotFoundError:
        raise HTTPException(status_code=404, detail="Alert not found")


@router.post("/alerts/{alert_id}/acknowledge", response_model=AlertPublic)
def acknowledge_alert_route(
    session: SessionDep,
    current_user: CurrentUser,
    alert_id: uuid.UUID,
) -> Any:
    try:
        return acknowledge_alert(session=session, owner_id=current_user.id, alert_id=alert_id)
    except AlertNotFoundError:
        raise HTTPException(status_code=404, detail="Alert not found")


@router.post("/alerts/{alert_id}/resolve", response_model=AlertPublic)
def resolve_alert_route(
    session: SessionDep,
    current_user: CurrentUser,
    alert_id: uuid.UUID,
) -> Any:
    try:
        return resolve_alert(session=session, owner_id=current_user.id, alert_id=alert_id)
    except AlertNotFoundError:
        raise HTTPException(status_code=404, detail="Alert not found")


# ---------------------------------------------------------------------------
# 收件人白名单
# ---------------------------------------------------------------------------


@router.get("/notification-recipients", response_model=list[RecipientPublic])
def list_recipients_route(
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    return list_recipients(
        session=session,
        owner_id=current_user.id,
        view_all=current_user.is_superuser,
    )


@router.post("/notification-recipients", response_model=RecipientPublic, status_code=201)
def create_recipient_route(
    session: SessionDep,
    current_user: CurrentUser,
    body: RecipientCreate,
) -> Any:
    try:
        return create_recipient(session=session, owner_id=current_user.id, data=body)
    except InvalidRecipientAddress as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.delete("/notification-recipients/{recipient_id}", status_code=204)
def delete_recipient_route(
    session: SessionDep,
    current_user: CurrentUser,
    recipient_id: uuid.UUID,
) -> None:
    try:
        delete_recipient(session=session, owner_id=current_user.id, recipient_id=recipient_id)
    except RecipientNotFoundError:
        raise HTTPException(status_code=404, detail="Recipient not found")
