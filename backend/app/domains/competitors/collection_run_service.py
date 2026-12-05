"""采集批次 Service（EC-026）：collection_runs 生命周期管理。

规则：
- create_run 建立批次（pending → running），started_at 为当前 UTC；
- finish_run 写 finished_at 并按计数派生状态：全成功 succeeded、
  有成有败 partial、全败 failed（item_total 为 0 视为 succeeded）；
- abort_run 供任务超时/进程中断恢复使用，置 failed 并补 finished_at；
- 所有读写带 owner 过滤；跨租户不可见（404 语义由调用方决定）；
- error_summary 截断 1000 字符，不落密钥或响应体。
重复采集防重：快照由幂等键去重（snapshot_service），批次允许并发，
collection_run_id 仅作关联标记，不参与去重。
"""

import uuid
from datetime import UTC, datetime

from sqlmodel import Session, select

from app.domains.competitors.collection_run_schemas import CollectionRunPublic
from app.models_ecommerce import CollectionRun, CollectionRunStatus

MAX_ERROR_SUMMARY_LENGTH = 1000


class CollectionRunNotFoundError(LookupError):
    """批次不存在或不属于当前租户。"""


def _get_run(
    session: Session, owner_id: uuid.UUID, run_id: uuid.UUID
) -> CollectionRun:
    run = session.get(CollectionRun, run_id)
    if run is None or run.owner_id != owner_id:
        raise CollectionRunNotFoundError("collection run not found")
    return run


def create_run(
    *, session: Session, owner_id: uuid.UUID
) -> CollectionRun:
    """建立采集批次并立即进入 running。返回后由调用方执行采集。"""
    run = CollectionRun(
        owner_id=owner_id,
        status=CollectionRunStatus.running,
        started_at=datetime.now(UTC),
        item_total=0,
        item_ok=0,
        item_failed=0,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _derive_status(item_ok: int, item_failed: int) -> CollectionRunStatus:
    if item_failed == 0:
        return CollectionRunStatus.succeeded
    if item_ok == 0:
        return CollectionRunStatus.failed
    return CollectionRunStatus.partial


def finish_run(
    *,
    session: Session,
    owner_id: uuid.UUID,
    run_id: uuid.UUID,
    item_total: int,
    item_ok: int,
    item_failed: int,
    error_summary: str | None = None,
) -> CollectionRun:
    """结束批次：写 finished_at，按计数派生状态。

    item_ok + item_failed <= item_total 由数据库 CHECK 保证；
    超界时 IntegrityError 向上抛出，调用方决定回滚。
    """
    run = _get_run(session, owner_id, run_id)
    run.status = _derive_status(item_ok, item_failed)
    run.finished_at = datetime.now(UTC)
    run.item_total = item_total
    run.item_ok = item_ok
    run.item_failed = item_failed
    run.error_summary = (
        error_summary[:MAX_ERROR_SUMMARY_LENGTH] if error_summary else None
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def abort_run(
    *,
    session: Session,
    owner_id: uuid.UUID,
    run_id: uuid.UUID,
    error_summary: str | None = None,
) -> CollectionRun:
    """中断/恢复用：任务超时或进程中断后把批次标记为 failed。"""
    run = _get_run(session, owner_id, run_id)
    run.status = CollectionRunStatus.failed
    run.finished_at = datetime.now(UTC)
    if error_summary:
        run.error_summary = error_summary[:MAX_ERROR_SUMMARY_LENGTH]
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def get_run(
    *, session: Session, owner_id: uuid.UUID, run_id: uuid.UUID
) -> CollectionRunPublic:
    run = _get_run(session, owner_id, run_id)
    return CollectionRunPublic.model_validate(run)


def list_runs(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 20,
) -> tuple[list[CollectionRunPublic], int]:
    """按 started_at 降序分页列出当前租户的批次。"""
    limit = min(limit, 100)
    total = session.exec(
        select(CollectionRun).where(CollectionRun.owner_id == owner_id)
    ).all()
    rows = list(
        session.exec(
            select(CollectionRun)
            .where(CollectionRun.owner_id == owner_id)
            .order_by(CollectionRun.started_at.desc(), CollectionRun.id)  # type: ignore[attr-defined]
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return [CollectionRunPublic.model_validate(r) for r in rows], len(total)
