"""EC-044 监控任务 API 路由。

owner_id 一律取自认证用户；任务不属于当前用户返回 404；
频率超限或活跃任务数超限返回 422。
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUser, SessionDep
from app.domains.monitoring.schemas import (
    MonitoringTaskCreate,
    MonitoringTaskPublic,
    MonitoringTaskRunsPublic,
    MonitoringTasksPublic,
    MonitoringTaskUpdate,
)
from app.domains.monitoring.service import (
    MonitoringTaskNotFoundError,
    TaskLimitError,
    create_task,
    delete_task,
    get_task,
    list_runs,
    list_tasks,
    pause_task,
    resume_task,
    update_task,
)
from app.models_ecommerce import MonitoringTaskStatus

router = APIRouter(tags=["monitoring-tasks"])


@router.post("/monitoring-tasks", response_model=MonitoringTaskPublic, status_code=201)
def create_monitoring_task(
    session: SessionDep,
    current_user: CurrentUser,
    body: MonitoringTaskCreate,
) -> Any:
    try:
        task = create_task(session=session, owner_id=current_user.id, data=body)
    except TaskLimitError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return task


@router.get("/monitoring-tasks", response_model=MonitoringTasksPublic)
def list_monitoring_tasks(
    session: SessionDep,
    current_user: CurrentUser,
    status: MonitoringTaskStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> Any:
    return list_tasks(
        session=session,
        owner_id=current_user.id,
        status=status,
        skip=skip,
        limit=limit,
        view_all=current_user.is_superuser,
    )


@router.get("/monitoring-tasks/{task_id}", response_model=MonitoringTaskPublic)
def get_monitoring_task(
    session: SessionDep,
    current_user: CurrentUser,
    task_id: uuid.UUID,
) -> Any:
    try:
        return get_task(
            session=session,
            owner_id=current_user.id,
            task_id=task_id,
            view_all=current_user.is_superuser,
        )
    except MonitoringTaskNotFoundError:
        raise HTTPException(status_code=404, detail="Monitoring task not found")


@router.patch("/monitoring-tasks/{task_id}", response_model=MonitoringTaskPublic)
def update_monitoring_task(
    session: SessionDep,
    current_user: CurrentUser,
    task_id: uuid.UUID,
    body: MonitoringTaskUpdate,
) -> Any:
    try:
        task = update_task(
            session=session, owner_id=current_user.id, task_id=task_id, data=body
        )
    except MonitoringTaskNotFoundError:
        raise HTTPException(status_code=404, detail="Monitoring task not found")
    return task


@router.delete("/monitoring-tasks/{task_id}", status_code=204)
def delete_monitoring_task(
    session: SessionDep,
    current_user: CurrentUser,
    task_id: uuid.UUID,
) -> None:
    try:
        delete_task(session=session, owner_id=current_user.id, task_id=task_id)
    except MonitoringTaskNotFoundError:
        raise HTTPException(status_code=404, detail="Monitoring task not found")


@router.post("/monitoring-tasks/{task_id}/pause", response_model=MonitoringTaskPublic)
def pause_monitoring_task(
    session: SessionDep,
    current_user: CurrentUser,
    task_id: uuid.UUID,
) -> Any:
    try:
        task = pause_task(session=session, owner_id=current_user.id, task_id=task_id)
    except MonitoringTaskNotFoundError:
        raise HTTPException(status_code=404, detail="Monitoring task not found")
    return task


@router.post("/monitoring-tasks/{task_id}/resume", response_model=MonitoringTaskPublic)
def resume_monitoring_task(
    session: SessionDep,
    current_user: CurrentUser,
    task_id: uuid.UUID,
) -> Any:
    try:
        task = resume_task(session=session, owner_id=current_user.id, task_id=task_id)
    except MonitoringTaskNotFoundError:
        raise HTTPException(status_code=404, detail="Monitoring task not found")
    except TaskLimitError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return task


@router.get(
    "/monitoring-tasks/{task_id}/runs",
    response_model=MonitoringTaskRunsPublic,
)
def list_monitoring_task_runs(
    session: SessionDep,
    current_user: CurrentUser,
    task_id: uuid.UUID,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> Any:
    try:
        return list_runs(
            session=session,
            owner_id=current_user.id,
            task_id=task_id,
            skip=skip,
            limit=limit,
            view_all=current_user.is_superuser,
        )
    except MonitoringTaskNotFoundError:
        raise HTTPException(status_code=404, detail="Monitoring task not found")
