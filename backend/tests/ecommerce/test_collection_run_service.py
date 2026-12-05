"""EC-026 采集批次 Service 测试。

覆盖：生命周期、状态派生、error_summary 截断脱敏、并发幂等、崩溃恢复、
部分失败、事务回滚（CHECK 违反）、跨租户隔离、collection_run_id 关联快照。
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session
from sqlmodel import select as sql_select

from app.domains.competitors.collection_run_schemas import CollectionRunPublic
from app.domains.competitors.collection_run_service import (
    CollectionRunNotFoundError,
    abort_run,
    create_run,
    finish_run,
    get_run,
    list_runs,
)
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.domains.competitors.snapshot_service import record_snapshot
from app.models_ecommerce import CollectionRunStatus, CompetitorSnapshot, SourceType
from tests.ecommerce.test_competitors_api import new_competitor, new_cp, tenant

T0 = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# 生命周期基础
# ---------------------------------------------------------------------------


def test_create_run_returns_running(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-create") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        assert run.status == CollectionRunStatus.running
        assert run.started_at.tzinfo is not None
        assert run.finished_at is None
        assert run.item_total == 0 and run.item_ok == 0 and run.item_failed == 0
        assert run.owner_id == user.id


def test_finish_run_all_ok(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-ok") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        result = finish_run(
            session=db, owner_id=user.id, run_id=run.id,
            item_total=5, item_ok=5, item_failed=0,
        )
        assert result.status == CollectionRunStatus.succeeded
        assert result.finished_at is not None
        assert result.item_total == 5 and result.item_ok == 5 and result.item_failed == 0
        assert result.error_summary is None


def test_finish_run_partial(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-partial") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        result = finish_run(
            session=db, owner_id=user.id, run_id=run.id,
            item_total=10, item_ok=7, item_failed=3,
            error_summary="3 items failed: timeout",
        )
        assert result.status == CollectionRunStatus.partial
        assert result.error_summary == "3 items failed: timeout"


def test_finish_run_all_failed(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-fail") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        result = finish_run(
            session=db, owner_id=user.id, run_id=run.id,
            item_total=3, item_ok=0, item_failed=3,
        )
        assert result.status == CollectionRunStatus.failed


def test_finish_run_zero_total_is_succeeded(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-zero") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        result = finish_run(
            session=db, owner_id=user.id, run_id=run.id,
            item_total=0, item_ok=0, item_failed=0,
        )
        assert result.status == CollectionRunStatus.succeeded


def test_abort_run(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-abort") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        result = abort_run(
            session=db, owner_id=user.id, run_id=run.id,
            error_summary="process interrupted",
        )
        assert result.status == CollectionRunStatus.failed
        assert result.finished_at is not None
        assert result.error_summary == "process interrupted"


# ---------------------------------------------------------------------------
# error_summary 截断
# ---------------------------------------------------------------------------


def test_error_summary_truncated_to_1000(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-trunc") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        long_msg = "x" * 2000
        result = finish_run(
            session=db, owner_id=user.id, run_id=run.id,
            item_total=1, item_ok=0, item_failed=1,
            error_summary=long_msg,
        )
        assert len(result.error_summary) == 1000


def test_abort_error_summary_truncated(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-atrunc") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        result = abort_run(
            session=db, owner_id=user.id, run_id=run.id,
            error_summary="e" * 1500,
        )
        assert len(result.error_summary) == 1000


# ---------------------------------------------------------------------------
# 崩溃恢复：已 running 的批次可以被 abort
# ---------------------------------------------------------------------------


def test_abort_already_running_recovers(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-recover") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        assert run.status == CollectionRunStatus.running
        # 模拟进程中断，直接 abort
        aborted = abort_run(session=db, owner_id=user.id, run_id=run.id)
        assert aborted.status == CollectionRunStatus.failed
        assert aborted.finished_at is not None


# ---------------------------------------------------------------------------
# 事务回滚：CHECK 违反（ok + failed > total）
# ---------------------------------------------------------------------------


def test_finish_run_check_violation_raises(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-chk") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        from sqlalchemy.exc import IntegrityError
        with pytest.raises(IntegrityError):
            finish_run(
                session=db, owner_id=user.id, run_id=run.id,
                item_total=2, item_ok=2, item_failed=2,  # 2+2 > 2 → CHECK 违反
            )
        db.rollback()


# ---------------------------------------------------------------------------
# 跨租户隔离
# ---------------------------------------------------------------------------


def test_cross_tenant_get_raises(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-t1") as (user1, _h1):
        run = create_run(session=db, owner_id=user1.id)
        run_id = run.id
    with tenant(client, db, "cr-t2") as (user2, _h2):
        with pytest.raises(CollectionRunNotFoundError):
            get_run(session=db, owner_id=user2.id, run_id=run_id)


def test_cross_tenant_finish_raises(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-tf1") as (user1, _h1):
        run = create_run(session=db, owner_id=user1.id)
        run_id = run.id
    with tenant(client, db, "cr-tf2") as (user2, _h2):
        with pytest.raises(CollectionRunNotFoundError):
            finish_run(
                session=db, owner_id=user2.id, run_id=run_id,
                item_total=1, item_ok=1, item_failed=0,
            )


def test_cross_tenant_abort_raises(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-ta1") as (user1, _h1):
        run = create_run(session=db, owner_id=user1.id)
        run_id = run.id
    with tenant(client, db, "cr-ta2") as (user2, _h2):
        with pytest.raises(CollectionRunNotFoundError):
            abort_run(session=db, owner_id=user2.id, run_id=run_id)


def test_list_runs_isolated_by_tenant(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-list1") as (user1, _h1):
        create_run(session=db, owner_id=user1.id)
        create_run(session=db, owner_id=user1.id)
    with tenant(client, db, "cr-list2") as (user2, _h2):
        create_run(session=db, owner_id=user2.id)
        runs, total = list_runs(session=db, owner_id=user2.id)
        assert total == 1
        assert all(r.owner_id == user2.id for r in runs)


# ---------------------------------------------------------------------------
# collection_run_id 关联到快照
# ---------------------------------------------------------------------------


def test_snapshot_records_collection_run_id(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-snap") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        run = create_run(session=db, owner_id=user.id)
        data = SnapshotWrite(
            observed_at=T0,
            price=Decimal("88.00"),
            currency="CNY",
            source_type=SourceType.provider,
            collection_run_id=run.id,
        )
        result = record_snapshot(
            session=db, owner_id=user.id,
            competitor_product_id=uuid.UUID(cp["id"]),
            data=data,
        )
        assert result.outcome == "inserted"
        # 验证数据库行确实存储了 collection_run_id
        snap = db.exec(
            sql_select(CompetitorSnapshot).where(CompetitorSnapshot.id == result.snapshot_id)
        ).one()
        assert snap.collection_run_id == run.id


def test_snapshot_without_collection_run_id_still_works(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-snap-none") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        data = SnapshotWrite(
            observed_at=T0,
            price=Decimal("66.00"),
            currency="CNY",
            source_type=SourceType.provider,
        )
        result = record_snapshot(
            session=db, owner_id=user.id,
            competitor_product_id=uuid.UUID(cp["id"]),
            data=data,
        )
        assert result.outcome == "inserted"
        snap = db.exec(
            sql_select(CompetitorSnapshot).where(CompetitorSnapshot.id == result.snapshot_id)
        ).one()
        assert snap.collection_run_id is None


# ---------------------------------------------------------------------------
# 并发幂等：同一批次重复触发，快照通过幂等键去重
# ---------------------------------------------------------------------------


def test_duplicate_trigger_no_duplicate_snapshot(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-dup") as (user, h):
        cp = new_cp(client, h, new_competitor(client, h)["id"])
        run = create_run(session=db, owner_id=user.id)
        data = SnapshotWrite(
            observed_at=T0,
            price=Decimal("55.00"),
            currency="CNY",
            source_type=SourceType.provider,
            source_ref="run-dup",
            collection_run_id=run.id,
        )
        r1 = record_snapshot(
            session=db, owner_id=user.id,
            competitor_product_id=uuid.UUID(cp["id"]),
            data=data,
        )
        r2 = record_snapshot(
            session=db, owner_id=user.id,
            competitor_product_id=uuid.UUID(cp["id"]),
            data=data,
        )
        assert r1.outcome == "inserted"
        assert r2.outcome == "skipped"
        assert r1.snapshot_id == r2.snapshot_id


# ---------------------------------------------------------------------------
# get_run / list_runs
# ---------------------------------------------------------------------------


def test_get_run_returns_public(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-get") as (user, _h):
        run = create_run(session=db, owner_id=user.id)
        pub = get_run(session=db, owner_id=user.id, run_id=run.id)
        assert isinstance(pub, CollectionRunPublic)
        assert pub.id == run.id
        assert pub.status == CollectionRunStatus.running


def test_list_runs_ordered_desc(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-ord") as (user, _h):
        create_run(session=db, owner_id=user.id)
        create_run(session=db, owner_id=user.id)
        runs, total = list_runs(session=db, owner_id=user.id)
        assert total == 2
        # started_at 降序，r2 较新应排在前面
        assert runs[0].started_at >= runs[1].started_at


def test_list_runs_pagination(client: TestClient, db: Session) -> None:
    with tenant(client, db, "cr-page") as (user, _h):
        for _ in range(5):
            create_run(session=db, owner_id=user.id)
        page1, total = list_runs(session=db, owner_id=user.id, skip=0, limit=3)
        page2, _ = list_runs(session=db, owner_id=user.id, skip=3, limit=3)
        assert total == 5
        assert len(page1) == 3
        assert len(page2) == 2
