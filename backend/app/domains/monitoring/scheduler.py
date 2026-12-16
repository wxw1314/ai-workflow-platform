"""独立监控进程使用的数据库扫描器和任务执行器。

API 仅维护 monitoring_tasks；本模块按 next_run_at 领取到期任务。
调度进程由 PostgreSQL 会话级锁保证单实例，不在 FastAPI worker 内启动。
"""

import asyncio
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, select

from app.models_ecommerce import (
    MonitoringTask,
    MonitoringTaskStatus,
    MonitoringTaskType,
)

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractContextManager[Session]]
POLL_SECONDS = 5
BATCH_SIZE = 20
TASK_TIMEOUT_SECONDS = 120
# 比单次任务超时多留一分钟，避免恢复仍在正常退出的运行记录。
STALE_AFTER_SECONDS = TASK_TIMEOUT_SECONDS + 60


async def _dispatch(
    task_id: uuid.UUID,
    session_factory: SessionFactory,
    *,
    only_if_due: bool = False,
) -> None:
    """执行单次监控：价格任务先采集再分析，指标任务直接分析已有经营数据。"""
    from app.domains.monitoring import rules as monitoring_rules
    from app.domains.monitoring.alert_schemas import AlertCreate
    from app.domains.monitoring.alert_service import raise_alert
    from app.domains.monitoring.service import (
        MonitoringTaskNotFoundError,
        MonitoringTaskRunNotFoundError,
        finish_run,
        start_run,
    )

    with session_factory() as session:
        task = session.get(MonitoringTask, task_id)
        if task is None or task.status != MonitoringTaskStatus.active:
            return
        owner_id = task.owner_id

    run = None
    try:
        with session_factory() as session:
            # 先持久化运行状态并检查重叠执行，再发起外部请求。
            run = start_run(
                session=session,
                owner_id=owner_id,
                task_id=task_id,
                only_if_due=only_if_due,
            )
            if run is None or run.status.value == "skipped":
                return
            # 使用领取后的配置，避免扫描与领取之间 API 修改了阈值或执行频率。
            task = session.get(MonitoringTask, task_id)
            if task is None:
                return
            task_type = task.task_type
            target_id = task.target_id
            threshold_config = task.threshold_config
            config_version = task.config_version

        collection_summary = None
        if task_type == MonitoringTaskType.price_monitor:
            from app.domains.competitors.collection_service import collect_price

            # 数据库会话已关闭；采集失败直接进入失败分支，不继续本轮价格告警。
            collection_summary = await collect_price(
                session_factory=session_factory,
                owner_id=owner_id,
                competitor_product_id=target_id,
            )

        with session_factory() as session:
            # 暂停不会撤销已发出的只读采集，但应停止按旧配置产生新的告警。
            current_task = session.get(MonitoringTask, task_id)
            if current_task is None:
                return
            if (
                current_task.status != MonitoringTaskStatus.active
                or current_task.config_version != config_version
            ):
                finish_run(
                    session=session,
                    owner_id=owner_id,
                    run_id=run.id,
                    succeeded=True,
                    result_summary="task changed; alert evaluation skipped",
                )
                return
            # EC-044/045 续：按任务类型评估阈值，命中则生成告警（只读评估）。
            if task_type == MonitoringTaskType.price_monitor:
                results = monitoring_rules.evaluate_price(
                    session=session,
                    owner_id=owner_id,
                    competitor_product_id=target_id,
                    threshold_config=threshold_config,
                )
            elif task_type == MonitoringTaskType.metric_monitor:
                results = monitoring_rules.evaluate_metric(
                    session=session,
                    owner_id=owner_id,
                    product_id=target_id,
                    threshold_config=threshold_config,
                )
            else:
                results = []

            for result in results:
                if not result.triggered:
                    continue
                # 同一问题持续存在时由 raise_alert 合并计数，不会刷屏。
                raise_alert(
                    session=session,
                    owner_id=owner_id,
                    data=AlertCreate(
                        task_id=task_id,
                        rule_key=result.rule_key,
                        severity=result.severity,
                        evidence=result.evidence,
                    ),
                )

            result_summary = (
                "; ".join(
                    filter(None, [collection_summary, *(r.summary for r in results)])
                )
                or "ok"
            )
            finish_run(
                session=session,
                owner_id=owner_id,
                run_id=run.id,
                succeeded=True,
                result_summary=result_summary,
            )
    except MonitoringTaskNotFoundError:
        logger.warning("dispatch: task %s not found, skipping", task_id)
    except (Exception, asyncio.CancelledError) as exc:
        # 只记录固定消息，不把外部响应或请求凭据放进 traceback。
        logger.error("dispatch: task %s failed", task_id)
        if run is not None:
            # 使用新会话收尾，避免复用已发生写入错误或回滚的会话。
            with session_factory() as session:
                try:
                    finish_run(
                        session=session,
                        owner_id=owner_id,
                        run_id=run.id,
                        succeeded=False,
                        result_summary="collection or evaluation failed",
                    )
                except MonitoringTaskRunNotFoundError:
                    # API 删除任务时会级联删除运行记录，无需重建该记录。
                    logger.info(
                        "monitoring task %s was deleted during execution", task_id
                    )
        if isinstance(exc, asyncio.CancelledError):
            # 完成状态记录后仍传播取消，保证服务关闭与调度器取消任务的语义。
            raise


async def scan_due(
    session_factory: SessionFactory,
    *,
    stop_event: asyncio.Event,
    check_leader: Callable[[], None],
) -> None:
    """一轮只读取有限数量的任务 ID；实际领取时会在事务中再次判断到期条件。"""
    from app.domains.monitoring.service import recover_stale_runs

    check_leader()
    with session_factory() as session:
        recover_stale_runs(
            session=session,
            cutoff=datetime.now(UTC) - timedelta(seconds=STALE_AFTER_SECONDS),
        )
        ids = list(
            session.exec(
                select(MonitoringTask.id)
                .where(
                    MonitoringTask.status == MonitoringTaskStatus.active,
                    (MonitoringTask.next_run_at.is_(None))
                    | (MonitoringTask.next_run_at <= datetime.now(UTC)),
                )
                .order_by(MonitoringTask.next_run_at, MonitoringTask.id)
                .limit(BATCH_SIZE)
            ).all()
        )

    for task_id in ids:
        if stop_event.is_set():
            break
        # 每个任务前验证独占连接仍然有效；锁连接丢失后立即退出，不继续领取任务。
        check_leader()
        try:
            await asyncio.wait_for(
                _dispatch(task_id, session_factory, only_if_due=True),
                timeout=TASK_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            logger.error("monitoring task %s exceeded execution timeout", task_id)


async def run_forever(
    session_factory: SessionFactory,
    *,
    stop_event: asyncio.Event,
    check_leader: Callable[[], None],
) -> None:
    """串行执行有界批次；收到退出信号后完成当前任务，不再领取新任务。"""
    while not stop_event.is_set():
        await scan_due(
            session_factory, stop_event=stop_event, check_leader=check_leader
        )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            pass
