"""独立调度进程：本地数据库业务测试和 PostgreSQL 锁协议测试。"""

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import MetaData
from sqlalchemy.dialects import postgresql
from sqlmodel import Session, create_engine, select

from app.domains.monitoring import scheduler, service
from app.domains.monitoring.schemas import MonitoringTaskCreate, MonitoringTaskUpdate
from app.models import User
from app.models_ecommerce import (
    MonitoringTask,
    MonitoringTaskRun,
    MonitoringTaskRunStatus,
    MonitoringTaskType,
)
from app.workers.monitoring import exclusive_worker


@pytest.fixture
def task_store():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    for model in (User, MonitoringTask, MonitoringTaskRun):
        model.__table__.to_metadata(metadata)
    metadata.create_all(engine)
    owner_id = uuid4()
    with Session(engine) as session:
        session.add(
            User(id=owner_id, email="worker@example.com", hashed_password="unused")
        )
        session.commit()
    yield engine, owner_id
    engine.dispose()


def make_task(engine, owner_id):
    with Session(engine) as session:
        return service.create_task(
            session=session,
            owner_id=owner_id,
            data=MonitoringTaskCreate(
                task_type=MonitoringTaskType.metric_monitor,
                target_id=uuid4(),
                name="测试调度",
                frequency_minutes=15,
            ),
        )


def make_due(engine, task_id):
    with Session(engine) as session:
        task = session.get(MonitoringTask, task_id)
        task.next_run_at = datetime.now(UTC) - timedelta(seconds=1)
        session.add(task)
        session.commit()


def test_create_update_pause_resume_persist_schedule(task_store):
    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    assert task.next_run_at > datetime.now(UTC)
    with Session(engine) as session:
        updated = service.update_task(
            session=session,
            owner_id=owner_id,
            task_id=task.id,
            data=MonitoringTaskUpdate(frequency_minutes=60),
        )
        assert updated.next_run_at > datetime.now(UTC) + timedelta(minutes=59)
        paused = service.pause_task(session=session, owner_id=owner_id, task_id=task.id)
        assert paused.next_run_at is None
        service.update_task(
            session=session,
            owner_id=owner_id,
            task_id=task.id,
            data=MonitoringTaskUpdate(frequency_minutes=30),
        )
        assert (
            service.get_task(
                session=session, owner_id=owner_id, task_id=task.id
            ).next_run_at
            is None
        )
        resumed = service.resume_task(
            session=session, owner_id=owner_id, task_id=task.id
        )
        assert resumed.next_run_at > datetime.now(UTC) + timedelta(minutes=29)


def test_due_claim_rechecks_time_and_advances_it(task_store):
    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    with Session(engine) as session:
        assert (
            service.start_run(
                session=session, owner_id=owner_id, task_id=task.id, only_if_due=True
            )
            is None
        )
    make_due(engine, task.id)
    with Session(engine) as session:
        run = service.start_run(
            session=session, owner_id=owner_id, task_id=task.id, only_if_due=True
        )
        assert run.status == MonitoringTaskRunStatus.running
    # 模拟同一个扫描结果被再次使用，不能重复领取。
    with Session(engine) as session:
        assert (
            service.start_run(
                session=session, owner_id=owner_id, task_id=task.id, only_if_due=True
            )
            is None
        )
        assert len(session.exec(select(MonitoringTaskRun)).all()) == 1


def test_claim_uses_postgres_row_lock(task_store, monkeypatch):
    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    with Session(engine) as session:
        original = session.exec
        statements = []

        def capture(statement, *args, **kwargs):
            statements.append(str(statement.compile(dialect=postgresql.dialect())))
            return original(statement, *args, **kwargs)

        monkeypatch.setattr(session, "exec", capture)
        service.start_run(
            session=session, owner_id=owner_id, task_id=task.id, only_if_due=True
        )
    assert any("FOR UPDATE" in statement for statement in statements)


def test_paused_or_cross_owner_cannot_be_claimed(task_store):
    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    make_due(engine, task.id)
    with Session(engine) as session:
        service.pause_task(session=session, owner_id=owner_id, task_id=task.id)
        assert (
            service.start_run(
                session=session, owner_id=owner_id, task_id=task.id, only_if_due=True
            )
            is None
        )
        with pytest.raises(service.MonitoringTaskNotFoundError):
            service.start_run(
                session=session, owner_id=uuid4(), task_id=task.id, only_if_due=True
            )


def test_recover_only_stale_running_records(task_store):
    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    now = datetime.now(UTC)
    with Session(engine) as session:
        stale = MonitoringTaskRun(
            task_id=task.id, owner_id=owner_id, triggered_at=now - timedelta(minutes=10)
        )
        fresh = MonitoringTaskRun(task_id=task.id, owner_id=owner_id, triggered_at=now)
        session.add(stale)
        session.add(fresh)
        session.commit()
        assert (
            service.recover_stale_runs(
                session=session, cutoff=now - timedelta(minutes=3)
            )
            == 1
        )
        session.refresh(stale)
        session.refresh(fresh)
        assert stale.status == MonitoringTaskRunStatus.failed
        assert stale.finished_at is not None
        assert fresh.status == MonitoringTaskRunStatus.running


def test_scanner_sees_changes_without_local_registration(task_store, monkeypatch):
    engine, owner_id = task_store
    called = []

    async def dispatch(task_id, session_factory, **kwargs):
        assert kwargs["only_if_due"]
        called.append(task_id)
        # 真正领取并推进时间，下一轮不能重复执行。
        with session_factory() as session:
            run = service.start_run(
                session=session, owner_id=owner_id, task_id=task_id, only_if_due=True
            )
            service.finish_run(session=session, owner_id=owner_id, run_id=run.id)

    monkeypatch.setattr(scheduler, "_dispatch", dispatch)

    async def scan():
        await scheduler.scan_due(
            lambda: Session(engine),
            stop_event=asyncio.Event(),
            check_leader=lambda: None,
        )

    asyncio.run(scan())
    task = make_task(engine, owner_id)
    asyncio.run(scan())
    assert called == []
    make_due(engine, task.id)
    asyncio.run(scan())
    asyncio.run(scan())
    assert called == [task.id]
    with Session(engine) as session:
        service.pause_task(session=session, owner_id=owner_id, task_id=task.id)
    make_due(engine, task.id)
    asyncio.run(scan())
    assert called == [task.id]


def test_scanner_checks_stop_before_starting_tasks(task_store, monkeypatch):
    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    make_due(engine, task.id)

    async def forbidden(*_args, **_kwargs):
        pytest.fail("停止后不能领取新任务")

    monkeypatch.setattr(scheduler, "_dispatch", forbidden)

    async def scan():
        event = asyncio.Event()
        event.set()
        await scheduler.scan_due(
            lambda: Session(engine), stop_event=event, check_leader=lambda: None
        )

    asyncio.run(scan())


def test_worker_exits_promptly_when_stopped(monkeypatch):
    async def run():
        event = asyncio.Event()

        async def scan(*_args, **_kwargs):
            event.set()

        monkeypatch.setattr(scheduler, "scan_due", scan)
        await asyncio.wait_for(
            scheduler.run_forever(
                lambda: None, stop_event=event, check_leader=lambda: None
            ),
            timeout=1,
        )

    asyncio.run(run())


class LockConnection:
    closed = False
    invalidated = False
    acquired = True
    pid = 100

    def __init__(self):
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def execution_options(self, **kwargs):
        assert kwargs["isolation_level"] == "AUTOCOMMIT"
        return self

    def execute(self, statement, *_args):
        sql = str(statement)
        self.statements.append(sql)
        value = self.acquired if "try_advisory_lock" in sql else self.pid
        return SimpleNamespace(scalar_one=lambda: value)


def test_singleton_lock_rejects_duplicate_and_unlocks_on_exit():
    connection = LockConnection()
    with exclusive_worker(SimpleNamespace(connect=lambda: connection)) as check:
        check()
    assert "pg_advisory_unlock" in connection.statements[-1]
    connection = LockConnection()
    connection.acquired = False
    with pytest.raises(RuntimeError, match="another monitoring worker"):
        with exclusive_worker(SimpleNamespace(connect=lambda: connection)):
            pytest.fail("不能启动重复实例")


@pytest.mark.parametrize("mode", ["closed", "invalidated", "changed_pid"])
def test_lock_loss_stops_worker(mode):
    connection = LockConnection()
    with exclusive_worker(SimpleNamespace(connect=lambda: connection)) as check:
        if mode == "changed_pid":
            connection.pid += 1
        else:
            setattr(connection, mode, True)
        with pytest.raises(RuntimeError, match="lock connection"):
            check()


def test_api_entrypoints_do_not_start_or_register_scheduler():
    root = Path(__file__).parents[2] / "app"
    for path in (root / "main.py", root / "api/routes/monitoring_tasks.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not any("scheduler" in alias.name for alias in node.names)
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"register_task", "unregister_task"}


def test_scan_executes_and_persists_monitoring_result(task_store, monkeypatch):
    from app.domains.monitoring import rules

    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    make_due(engine, task.id)
    monkeypatch.setattr(rules, "evaluate_metric", lambda **_kwargs: [])
    asyncio.run(
        scheduler.scan_due(
            lambda: Session(engine),
            stop_event=asyncio.Event(),
            check_leader=lambda: None,
        )
    )
    with Session(engine) as session:
        run = session.exec(select(MonitoringTaskRun)).one()
        assert run.status == MonitoringTaskRunStatus.succeeded
        assert run.result_summary == "ok"
        assert session.get(MonitoringTask, task.id).next_run_at > datetime.now(UTC)


def test_task_timeout_records_failure_and_scan_continues(task_store, monkeypatch):
    from app.domains.competitors import collection_service

    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    with Session(engine) as session:
        row = session.get(MonitoringTask, task.id)
        row.task_type = MonitoringTaskType.price_monitor
        session.add(row)
        session.commit()
    make_due(engine, task.id)

    async def hanging_collection(**_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(collection_service, "collect_price", hanging_collection)
    monkeypatch.setattr(scheduler, "TASK_TIMEOUT_SECONDS", 0.01)
    asyncio.run(
        scheduler.scan_due(
            lambda: Session(engine),
            stop_event=asyncio.Event(),
            check_leader=lambda: None,
        )
    )
    with Session(engine) as session:
        assert (
            session.exec(select(MonitoringTaskRun)).one().status
            == MonitoringTaskRunStatus.failed
        )


def test_pause_during_collection_suppresses_alert_evaluation(task_store, monkeypatch):
    from app.domains.competitors import collection_service
    from app.domains.monitoring import rules

    engine, owner_id = task_store
    task = make_task(engine, owner_id)
    with Session(engine) as session:
        row = session.get(MonitoringTask, task.id)
        row.task_type = MonitoringTaskType.price_monitor
        session.add(row)
        session.commit()
    make_due(engine, task.id)

    async def pause_during_collection(**_kwargs):
        with Session(engine) as session:
            service.pause_task(session=session, owner_id=owner_id, task_id=task.id)
        return "inserted"

    def forbidden(**_kwargs):
        pytest.fail("暂停后不能继续产生告警")

    monkeypatch.setattr(collection_service, "collect_price", pause_during_collection)
    monkeypatch.setattr(rules, "evaluate_price", forbidden)
    asyncio.run(
        scheduler.scan_due(
            lambda: Session(engine),
            stop_event=asyncio.Event(),
            check_leader=lambda: None,
        )
    )
    with Session(engine) as session:
        assert (
            "evaluation skipped"
            in session.exec(select(MonitoringTaskRun)).one().result_summary
        )
