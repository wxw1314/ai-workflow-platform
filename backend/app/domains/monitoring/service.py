"""EC-044 监控任务 Service。

规则：
- 每租户最多 MAX_ACTIVE_TASKS 个 active 任务；超限返回 TaskLimitError。
- frequency_minutes 范围由 schema 层校验，service 仅保证 DB 约束已一致。
- 暂停/恢复语义明确：pause → status=paused, next_run_at=None；
  resume → status=active, next_run_at 由 scheduler 在下次 tick 重新计算。
- 配置变更时 config_version +1（乐观锁）；并发写冲突时 IntegrityError 向上抛出。
- 所有读写带 owner_id 过滤；跨租户不可见（404 语义由路由层决定）。
- 任务运行记录只追加，不可修改；并发去重：已有 running 记录时 start_run 返回 skipped。
"""

import uuid
from datetime import UTC, datetime

from sqlmodel import Session, func, select

from app.domains.monitoring.schemas import (
    MAX_ACTIVE_TASKS,
    MAX_RESULT_SUMMARY,
    MonitoringTaskCreate,
    MonitoringTaskUpdate,
    MonitoringTaskPublic,
    MonitoringTaskRunPublic,
    MonitoringTaskRunsPublic,
    MonitoringTasksPublic,
)
from app.models_ecommerce import (
    MonitoringTask,
    MonitoringTaskRun,
    MonitoringTaskRunStatus,
    MonitoringTaskStatus,
)


class MonitoringTaskNotFoundError(LookupError):
    """任务不存在或不属于当前租户。"""


class MonitoringTaskRunNotFoundError(LookupError):
    """运行记录不存在或不属于当前租户。"""


class TaskLimitError(ValueError):
    """已达到每租户活跃任务上限。"""


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------


def _get_task(session: Session, owner_id: uuid.UUID, task_id: uuid.UUID) -> MonitoringTask:
    task = session.get(MonitoringTask, task_id)
    if task is None or task.owner_id != owner_id:
        raise MonitoringTaskNotFoundError("monitoring task not found")
    return task


def _active_count(session: Session, owner_id: uuid.UUID) -> int:
    return session.exec(
        select(func.count(MonitoringTask.id)).where(
            MonitoringTask.owner_id == owner_id,
            MonitoringTask.status == MonitoringTaskStatus.active,
        )
    ).one()


# ---------------------------------------------------------------------------
# 任务 CRUD
# ---------------------------------------------------------------------------


def create_task(
    *, session: Session, owner_id: uuid.UUID, data: MonitoringTaskCreate
) -> MonitoringTaskPublic:
    if _active_count(session, owner_id) >= MAX_ACTIVE_TASKS:
        raise TaskLimitError(
            f"active task limit reached ({MAX_ACTIVE_TASKS}); pause or delete existing tasks first"
        )
    now = datetime.now(UTC)
    task = MonitoringTask(
        owner_id=owner_id,
        task_type=data.task_type,
        target_id=data.target_id,
        name=data.name,
        status=MonitoringTaskStatus.active,
        frequency_minutes=data.frequency_minutes,
        threshold_config=data.threshold_config,
        config_version=1,
        created_at=now,
        updated_at=now,
    )
    session.add(task)
    session.commit()
    session.refresh(task)
    return MonitoringTaskPublic.model_validate(task)


def get_task(
    *, session: Session, owner_id: uuid.UUID, task_id: uuid.UUID
) -> MonitoringTaskPublic:
    return MonitoringTaskPublic.model_validate(_get_task(session, owner_id, task_id))


def list_tasks(
    *,
    session: Session,
    owner_id: uuid.UUID,
    status: MonitoringTaskStatus | None = None,
    skip: int = 0,
    limit: int = 20,
) -> MonitoringTasksPublic:
    limit = min(limit, 100)
    q = select(MonitoringTask).where(MonitoringTask.owner_id == owner_id)
    if status is not None:
        q = q.where(MonitoringTask.status == status)
    total = session.exec(select(func.count()).select_from(q.subquery())).one()
    rows = list(
        session.exec(
            q.order_by(MonitoringTask.created_at.desc(), MonitoringTask.id)  # type: ignore[attr-defined]
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return MonitoringTasksPublic(
        data=[MonitoringTaskPublic.model_validate(r) for r in rows],
        count=total,
    )


def update_task(
    *,
    session: Session,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    data: MonitoringTaskUpdate,
) -> MonitoringTaskPublic:
    task = _get_task(session, owner_id, task_id)
    changed = False
    if data.name is not None and data.name != task.name:
        task.name = data.name
        changed = True
    if data.frequency_minutes is not None and data.frequency_minutes != task.frequency_minutes:
        task.frequency_minutes = data.frequency_minutes
        changed = True
    if data.threshold_config is not None and data.threshold_config != task.threshold_config:
        task.threshold_config = data.threshold_config
        changed = True
    if changed:
        task.config_version += 1
        task.updated_at = datetime.now(UTC)
        session.add(task)
        session.commit()
        session.refresh(task)
    return MonitoringTaskPublic.model_validate(task)


def delete_task(
    *, session: Session, owner_id: uuid.UUID, task_id: uuid.UUID
) -> None:
    task = _get_task(session, owner_id, task_id)
    session.delete(task)
    session.commit()


# ---------------------------------------------------------------------------
# 启停
# ---------------------------------------------------------------------------


def pause_task(
    *, session: Session, owner_id: uuid.UUID, task_id: uuid.UUID
) -> MonitoringTaskPublic:
    task = _get_task(session, owner_id, task_id)
    if task.status == MonitoringTaskStatus.paused:
        return MonitoringTaskPublic.model_validate(task)
    task.status = MonitoringTaskStatus.paused
    task.next_run_at = None
    task.updated_at = datetime.now(UTC)
    session.add(task)
    session.commit()
    session.refresh(task)
    return MonitoringTaskPublic.model_validate(task)


def resume_task(
    *, session: Session, owner_id: uuid.UUID, task_id: uuid.UUID
) -> MonitoringTaskPublic:
    task = _get_task(session, owner_id, task_id)
    if task.status == MonitoringTaskStatus.active:
        return MonitoringTaskPublic.model_validate(task)
    if _active_count(session, owner_id) >= MAX_ACTIVE_TASKS:
        raise TaskLimitError(
            f"active task limit reached ({MAX_ACTIVE_TASKS}); pause or delete existing tasks first"
        )
    task.status = MonitoringTaskStatus.active
    task.updated_at = datetime.now(UTC)
    session.add(task)
    session.commit()
    session.refresh(task)
    return MonitoringTaskPublic.model_validate(task)


# ---------------------------------------------------------------------------
# 运行记录
# ---------------------------------------------------------------------------


def _has_running_run(session: Session, task_id: uuid.UUID) -> bool:
    return session.exec(
        select(func.count(MonitoringTaskRun.id)).where(
            MonitoringTaskRun.task_id == task_id,
            MonitoringTaskRun.status == MonitoringTaskRunStatus.running,
        )
    ).one() > 0


def start_run(
    *, session: Session, owner_id: uuid.UUID, task_id: uuid.UUID
) -> MonitoringTaskRunPublic:
    """触发一次运行；若同任务已有 running 记录则返回 skipped 而不重复执行。"""
    task = _get_task(session, owner_id, task_id)
    now = datetime.now(UTC)
    if _has_running_run(session, task.id):
        run = MonitoringTaskRun(
            task_id=task.id,
            owner_id=owner_id,
            status=MonitoringTaskRunStatus.skipped,
            triggered_at=now,
            finished_at=now,
            result_summary="overlapping run skipped",
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        return MonitoringTaskRunPublic.model_validate(run)
    run = MonitoringTaskRun(
        task_id=task.id,
        owner_id=owner_id,
        status=MonitoringTaskRunStatus.running,
        triggered_at=now,
    )
    from datetime import timedelta

    task.last_run_at = now
    task.next_run_at = now + timedelta(minutes=task.frequency_minutes)
    task.updated_at = now
    session.add(task)
    session.add(run)
    session.commit()
    session.refresh(run)
    return MonitoringTaskRunPublic.model_validate(run)


def finish_run(
    *,
    session: Session,
    owner_id: uuid.UUID,
    run_id: uuid.UUID,
    succeeded: bool = True,
    result_summary: str | None = None,
) -> MonitoringTaskRunPublic:
    run = session.get(MonitoringTaskRun, run_id)
    if run is None or run.owner_id != owner_id:
        raise MonitoringTaskRunNotFoundError("monitoring task run not found")
    run.status = (
        MonitoringTaskRunStatus.succeeded if succeeded else MonitoringTaskRunStatus.failed
    )
    run.finished_at = datetime.now(UTC)
    if result_summary:
        run.result_summary = result_summary[:MAX_RESULT_SUMMARY]
    session.add(run)
    session.commit()
    session.refresh(run)
    return MonitoringTaskRunPublic.model_validate(run)


def get_run(
    *, session: Session, owner_id: uuid.UUID, run_id: uuid.UUID
) -> MonitoringTaskRunPublic:
    run = session.get(MonitoringTaskRun, run_id)
    if run is None or run.owner_id != owner_id:
        raise MonitoringTaskRunNotFoundError("monitoring task run not found")
    return MonitoringTaskRunPublic.model_validate(run)


def list_runs(
    *,
    session: Session,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    skip: int = 0,
    limit: int = 20,
) -> MonitoringTaskRunsPublic:
    _get_task(session, owner_id, task_id)
    limit = min(limit, 100)
    q = select(MonitoringTaskRun).where(
        MonitoringTaskRun.task_id == task_id,
        MonitoringTaskRun.owner_id == owner_id,
    )
    total = session.exec(select(func.count()).select_from(q.subquery())).one()
    rows = list(
        session.exec(
            q.order_by(MonitoringTaskRun.triggered_at.desc(), MonitoringTaskRun.id)  # type: ignore[attr-defined]
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return MonitoringTaskRunsPublic(
        data=[MonitoringTaskRunPublic.model_validate(r) for r in rows],
        count=total,
    )
