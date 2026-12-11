"""EC-044 监控任务调度器。

使用 APScheduler AsyncIOScheduler + MemoryJobStore（单 worker）。
多 worker 场景需改用共享 JobStore（已知限制，与现有限流实现一致）。

调度逻辑：
- 启动时从 DB 恢复所有 active 任务，注册 IntervalTrigger。
- 任务执行通过 session_factory 拿 Session，owner_id 来自 DB 行，不信任外部传入。
- 只读采集：start_run / finish_run；禁止自动调价或发布促销。
- 进程重启后 last_run_at 已持久化，next_run_at 由 Scheduler 重新计算。
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlmodel import Session, select

from app.models_ecommerce import MonitoringTask, MonitoringTaskStatus

logger = logging.getLogger(__name__)

_scheduler = AsyncIOScheduler()


def get_scheduler() -> AsyncIOScheduler:
    return _scheduler


def _job_id(task_id: uuid.UUID) -> str:
    return f"monitoring_task_{task_id}"


def _make_trigger(frequency_minutes: int) -> IntervalTrigger:
    return IntervalTrigger(minutes=frequency_minutes)


async def _dispatch(task_id: uuid.UUID, session_factory: type[Session]) -> None:
    """执行单次监控采集（只读分析，不写调价/促销）。"""
    from app.domains.monitoring.service import (
        MonitoringTaskNotFoundError,
        finish_run,
        start_run,
    )

    with session_factory() as session:
        task = session.get(MonitoringTask, task_id)
        if task is None or task.status != MonitoringTaskStatus.active:
            return
        owner_id = task.owner_id

    with session_factory() as session:
        try:
            run = start_run(session=session, owner_id=owner_id, task_id=task_id)
            if run.status.value == "skipped":
                return
            # 此处扩展：调用竞品分析或指标分析 service（只读）
            finish_run(
                session=session,
                owner_id=owner_id,
                run_id=run.id,
                succeeded=True,
                result_summary="ok",
            )
            # EC-045：run 完成后评估规则，触发告警（只读评估，不调价）
            try:
                from app.domains.monitoring.alert_service import raise_alert
                from app.domains.monitoring.alert_schemas import AlertCreate, AlertSeverity

                # 首版：仅记录 run 完成的信息性告警，实际规则评估由后续 EC 扩展
                # 此处不产生告警，占位供后续业务规则接入
                _ = (raise_alert, AlertCreate, AlertSeverity)  # noqa: F841
            except Exception:
                logger.exception("alert evaluation failed for task %s (non-fatal)", task_id)
        except MonitoringTaskNotFoundError:
            logger.warning("dispatch: task %s not found, skipping", task_id)
        except Exception:
            logger.exception("dispatch: task %s failed", task_id)
            try:
                finish_run(
                    session=session,
                    owner_id=owner_id,
                    run_id=run.id,
                    succeeded=False,
                    result_summary="unexpected error",
                )
            except Exception:
                pass


def register_task(task_id: uuid.UUID, frequency_minutes: int, session_factory: type[Session]) -> None:
    """注册或更新一个调度任务。"""
    jid = _job_id(task_id)
    if _scheduler.get_job(jid):
        _scheduler.reschedule_job(jid, trigger=_make_trigger(frequency_minutes))
    else:
        _scheduler.add_job(
            _dispatch,
            trigger=_make_trigger(frequency_minutes),
            id=jid,
            args=[task_id, session_factory],
            replace_existing=True,
            misfire_grace_time=60,
        )


def unregister_task(task_id: uuid.UUID) -> None:
    jid = _job_id(task_id)
    if _scheduler.get_job(jid):
        _scheduler.remove_job(jid)


async def start(session_factory: type[Session]) -> None:
    """FastAPI lifespan 中调用；从 DB 恢复 active 任务后启动调度器。"""
    with session_factory() as session:
        tasks = list(
            session.exec(
                select(MonitoringTask).where(
                    MonitoringTask.status == MonitoringTaskStatus.active
                )
            ).all()
        )
    for task in tasks:
        register_task(task.id, task.frequency_minutes, session_factory)
        logger.info("scheduler: restored task %s freq=%dm", task.id, task.frequency_minutes)
    _scheduler.start()
    logger.info("monitoring scheduler started with %d tasks", len(tasks))


async def stop() -> None:
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("monitoring scheduler stopped")
