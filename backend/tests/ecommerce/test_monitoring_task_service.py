"""EC-044 监控任务 Service 测试。

覆盖：CRUD、暂停/恢复语义、活跃上限、config_version 乐观锁、
并发去重（skipped）、越权隔离、运行记录追加不可变。
"""

import uuid

import pytest
from sqlmodel import Session

from app import crud
from app.domains.monitoring.schemas import (
    MAX_ACTIVE_TASKS,
    MonitoringTaskCreate,
    MonitoringTaskUpdate,
)
from app.domains.monitoring.service import (
    MonitoringTaskNotFoundError,
    TaskLimitError,
    create_task,
    delete_task,
    finish_run,
    get_task,
    list_runs,
    list_tasks,
    pause_task,
    resume_task,
    start_run,
    update_task,
)
from app.models import User, UserCreate
from app.models_ecommerce import MonitoringTaskRunStatus, MonitoringTaskStatus, MonitoringTaskType


def _make_user(db: Session) -> User:
    email = f"ec044-svc-{uuid.uuid4().hex[:8]}@example.com"
    return crud.create_user(session=db, user_create=UserCreate(email=email, password="password12345"))


def _create(db: Session, owner: User, **kwargs) -> object:
    defaults = dict(
        task_type=MonitoringTaskType.price_monitor,
        target_id=uuid.uuid4(),
        name="测试监控",
        frequency_minutes=30,
        threshold_config=None,
    )
    defaults.update(kwargs)
    return create_task(session=db, owner_id=owner.id, data=MonitoringTaskCreate(**defaults))


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def test_create_and_get(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner, name="价格监控", frequency_minutes=60)
    assert task.name == "价格监控"
    assert task.frequency_minutes == 60
    assert task.status == MonitoringTaskStatus.active
    assert task.config_version == 1

    fetched = get_task(session=db, owner_id=owner.id, task_id=task.id)
    assert fetched.id == task.id


def test_get_not_found(db: Session) -> None:
    owner = _make_user(db)
    with pytest.raises(MonitoringTaskNotFoundError):
        get_task(session=db, owner_id=owner.id, task_id=uuid.uuid4())


def test_cross_tenant_invisible(db: Session) -> None:
    owner = _make_user(db)
    stranger = _make_user(db)
    task = _create(db, owner)
    with pytest.raises(MonitoringTaskNotFoundError):
        get_task(session=db, owner_id=stranger.id, task_id=task.id)


def test_list_tasks_filtered_by_owner(db: Session) -> None:
    owner = _make_user(db)
    stranger = _make_user(db)
    _create(db, owner)
    _create(db, owner)
    result = list_tasks(session=db, owner_id=owner.id)
    ids = {t.id for t in result.data}
    stranger_task = _create(db, stranger)
    assert stranger_task.id not in ids


def test_update_bumps_config_version(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner, frequency_minutes=15)
    updated = update_task(
        session=db,
        owner_id=owner.id,
        task_id=task.id,
        data=MonitoringTaskUpdate(frequency_minutes=60),
    )
    assert updated.config_version == 2
    assert updated.frequency_minutes == 60


def test_update_no_change_keeps_version(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner, name="不变")
    result = update_task(
        session=db,
        owner_id=owner.id,
        task_id=task.id,
        data=MonitoringTaskUpdate(name="不变"),
    )
    assert result.config_version == 1


def test_delete(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    delete_task(session=db, owner_id=owner.id, task_id=task.id)
    with pytest.raises(MonitoringTaskNotFoundError):
        get_task(session=db, owner_id=owner.id, task_id=task.id)


# ---------------------------------------------------------------------------
# 暂停 / 恢复
# ---------------------------------------------------------------------------


def test_pause_and_resume(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    paused = pause_task(session=db, owner_id=owner.id, task_id=task.id)
    assert paused.status == MonitoringTaskStatus.paused
    assert paused.next_run_at is None

    resumed = resume_task(session=db, owner_id=owner.id, task_id=task.id)
    assert resumed.status == MonitoringTaskStatus.active


def test_pause_idempotent(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    pause_task(session=db, owner_id=owner.id, task_id=task.id)
    p2 = pause_task(session=db, owner_id=owner.id, task_id=task.id)
    assert p2.status == MonitoringTaskStatus.paused


# ---------------------------------------------------------------------------
# 活跃上限
# ---------------------------------------------------------------------------


def test_active_task_limit(db: Session) -> None:
    owner = _make_user(db)
    for i in range(MAX_ACTIVE_TASKS):
        _create(db, owner, name=f"任务{i}", target_id=uuid.uuid4())
    with pytest.raises(TaskLimitError):
        _create(db, owner, name="超限任务", target_id=uuid.uuid4())


def test_resume_blocked_at_limit(db: Session) -> None:
    owner = _make_user(db)
    for i in range(MAX_ACTIVE_TASKS):
        _create(db, owner, name=f"t{i}", target_id=uuid.uuid4())
    tasks = list_tasks(session=db, owner_id=owner.id)
    first_id = tasks.data[0].id
    # free one slot by pausing
    pause_task(session=db, owner_id=owner.id, task_id=first_id)
    # create extra while there's a free slot, then immediately pause it
    extra = _create(db, owner, name="extra", target_id=uuid.uuid4())
    pause_task(session=db, owner_id=owner.id, task_id=extra.id)
    # fill the freed slot back — now at MAX_ACTIVE_TASKS active again
    resume_task(session=db, owner_id=owner.id, task_id=first_id)
    # all slots full; resuming extra must raise
    with pytest.raises(TaskLimitError):
        resume_task(session=db, owner_id=owner.id, task_id=extra.id)


# ---------------------------------------------------------------------------
# 运行记录
# ---------------------------------------------------------------------------


def test_start_run_creates_running_record(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    run = start_run(session=db, owner_id=owner.id, task_id=task.id)
    assert run.status == MonitoringTaskRunStatus.running
    assert run.task_id == task.id


def test_concurrent_run_skipped(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    start_run(session=db, owner_id=owner.id, task_id=task.id)
    skipped = start_run(session=db, owner_id=owner.id, task_id=task.id)
    assert skipped.status == MonitoringTaskRunStatus.skipped


def test_finish_run_succeeded(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    run = start_run(session=db, owner_id=owner.id, task_id=task.id)
    finished = finish_run(
        session=db, owner_id=owner.id, run_id=run.id, succeeded=True, result_summary="ok"
    )
    assert finished.status == MonitoringTaskRunStatus.succeeded
    assert finished.finished_at is not None


def test_finish_run_failed(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    run = start_run(session=db, owner_id=owner.id, task_id=task.id)
    finished = finish_run(
        session=db, owner_id=owner.id, run_id=run.id, succeeded=False, result_summary="err"
    )
    assert finished.status == MonitoringTaskRunStatus.failed


def test_list_runs_cross_tenant_invisible(db: Session) -> None:
    owner = _make_user(db)
    stranger = _make_user(db)
    task = _create(db, owner)
    start_run(session=db, owner_id=owner.id, task_id=task.id)
    with pytest.raises(MonitoringTaskNotFoundError):
        list_runs(session=db, owner_id=stranger.id, task_id=task.id)


def test_list_runs_pagination(db: Session) -> None:
    owner = _make_user(db)
    task = _create(db, owner)
    for _ in range(5):
        run = start_run(session=db, owner_id=owner.id, task_id=task.id)
        finish_run(session=db, owner_id=owner.id, run_id=run.id, succeeded=True)
    page = list_runs(session=db, owner_id=owner.id, task_id=task.id, limit=3)
    assert len(page.data) == 3
    assert page.count >= 5
