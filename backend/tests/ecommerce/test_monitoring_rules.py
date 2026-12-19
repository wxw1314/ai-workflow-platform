"""监控规则评估测试（价格监控 / 指标监控）。

覆盖：价格跌/涨越界、阈值内不触发、数据不足、无阈值、价格为空、
指标环比下跌、指标未超阈值、指标数据不足、不支持的指标字段。
"""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlmodel import Session, select

from app import crud
from app.core.db import engine
from app.domains.monitoring import scheduler as monitoring_scheduler
from app.domains.monitoring.alert_schemas import AlertSeverity
from app.domains.monitoring.rules import evaluate_metric, evaluate_price
from app.domains.monitoring.schemas import MonitoringTaskCreate
from app.domains.monitoring.service import create_task
from app.models import User, UserCreate
from app.models_ecommerce import (
    Alert,
    Competitor,
    CompetitorProduct,
    CompetitorSnapshot,
    CompetitorStatus,
    Platform,
    Product,
    ProductDailyMetric,
    ProductStatus,
    SnapshotStatus,
    SourceType,
)

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _make_user(db: Session) -> User:
    email = f"rules-{uuid.uuid4().hex[:8]}@example.com"
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password="password12345")
    )


def _make_competitor_product(db: Session, owner: User) -> CompetitorProduct:
    competitor = Competitor(
        owner_id=owner.id,
        name=f"竞品-{uuid.uuid4().hex[:6]}",
        platform=Platform.taobao,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)
    cp = CompetitorProduct(
        owner_id=owner.id,
        competitor_id=competitor.id,
        external_id=f"EXT-{uuid.uuid4().hex[:6]}",
        display_name="竞品商品",
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(cp)
    db.commit()
    db.refresh(cp)
    return cp


def _add_snapshot(
    db: Session,
    owner: User,
    cp: CompetitorProduct,
    price,
    observed_at: datetime,
    status: SnapshotStatus = SnapshotStatus.ok,
) -> None:
    snap = CompetitorSnapshot(
        owner_id=owner.id,
        competitor_product_id=cp.id,
        price=price,
        currency="CNY",
        status=status,
        observed_at=observed_at,
        source_type=SourceType.provider,
        source_ref=observed_at.isoformat(),
    )
    db.add(snap)
    db.commit()


def _make_product(db: Session, owner: User) -> Product:
    product = Product(
        owner_id=owner.id,
        sku=f"SKU-{uuid.uuid4().hex[:8]}",
        platform=Platform.taobao,
        title="自有商品",
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def _add_metric(
    db: Session, owner: User, product: Product, day: date, **kwargs
) -> None:
    row = ProductDailyMetric(
        owner_id=owner.id,
        product_id=product.id,
        metric_date=day,
        currency="CNY",
        source_type=SourceType.manual,
        **kwargs,
    )
    db.add(row)
    db.commit()


# ---------------------------------------------------------------------------
# 价格监控
# ---------------------------------------------------------------------------


def test_price_drop_triggers_alert(db: Session) -> None:
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("89.00"), T0 + timedelta(days=1))

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10, "severity": "warning"},
    )
    triggered = [r for r in results if r.triggered]
    assert len(triggered) == 1
    assert triggered[0].rule_key == "price_drop"
    assert triggered[0].severity == AlertSeverity.warning
    assert "11.0" in triggered[0].summary
    assert triggered[0].evidence["old_price"] == "100.00"
    assert triggered[0].evidence["new_price"] == "89.00"


def test_price_rise_triggers_alert(db: Session) -> None:
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("130.00"), T0 + timedelta(days=1))

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"rise_pct": 20},
    )
    triggered = [r for r in results if r.triggered]
    assert len(triggered) == 1
    assert triggered[0].rule_key == "price_rise"


def test_price_no_trigger_within_threshold(db: Session) -> None:
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("97.00"), T0 + timedelta(days=1))

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []
    assert results  # 仍返回一条未触发的评估说明
    assert all(r.triggered is False for r in results)


def test_price_insufficient_data(db: Session) -> None:
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


def test_price_no_snapshot_at_all(db: Session) -> None:
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


def test_price_null_threshold(db: Session) -> None:
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("50.00"), T0 + timedelta(days=1))

    for cfg in (None, {}):
        results = evaluate_price(
            session=db,
            owner_id=owner.id,
            competitor_product_id=cp.id,
            threshold_config=cfg,
        )
        assert [r for r in results if r.triggered] == []
        assert any("无阈值" in r.summary for r in results)


def test_price_null_price_field(db: Session) -> None:
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, None, T0)
    _add_snapshot(db, owner, cp, Decimal("80.00"), T0 + timedelta(days=1))

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


def test_price_ignores_other_tenants_snapshots(db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)

    results = evaluate_price(
        session=db,
        owner_id=other.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


# ---------------------------------------------------------------------------
# 指标监控
# ---------------------------------------------------------------------------


def test_metric_revenue_drop_triggers(db: Session) -> None:
    owner = _make_user(db)
    product = _make_product(db, owner)
    day1 = date(2026, 12, 1)
    _add_metric(db, owner, product, day1, revenue=Decimal("1000.00"))
    _add_metric(db, owner, product, day1 + timedelta(days=1), revenue=Decimal("700.00"))

    results = evaluate_metric(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        threshold_config={"metric": "revenue", "drop_pct": 20},
    )
    triggered = [r for r in results if r.triggered]
    assert len(triggered) == 1
    assert triggered[0].rule_key == "metric_drop"
    assert "30.0" in triggered[0].summary
    assert triggered[0].evidence["metric"] == "revenue"


def test_metric_no_drop(db: Session) -> None:
    owner = _make_user(db)
    product = _make_product(db, owner)
    day1 = date(2026, 12, 1)
    _add_metric(db, owner, product, day1, revenue=Decimal("1000.00"))
    _add_metric(db, owner, product, day1 + timedelta(days=1), revenue=Decimal("950.00"))

    results = evaluate_metric(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        threshold_config={"metric": "revenue", "drop_pct": 20},
    )
    assert [r for r in results if r.triggered] == []


def test_metric_insufficient_data(db: Session) -> None:
    owner = _make_user(db)
    product = _make_product(db, owner)
    _add_metric(
        db, owner, product, date(2026, 12, 1), revenue=Decimal("1000.00")
    )

    results = evaluate_metric(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        threshold_config={"metric": "revenue", "drop_pct": 20},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


def test_metric_unsupported_field(db: Session) -> None:
    owner = _make_user(db)
    product = _make_product(db, owner)
    day1 = date(2026, 12, 1)
    _add_metric(db, owner, product, day1, revenue=Decimal("1000.00"))
    _add_metric(db, owner, product, day1 + timedelta(days=1), revenue=Decimal("10.00"))

    results = evaluate_metric(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        threshold_config={"metric": "unknown_field", "drop_pct": 20},
    )
    assert [r for r in results if r.triggered] == []
    assert any("无阈值" in r.summary or "不支持" in r.summary for r in results)


def test_metric_null_value_is_insufficient(db: Session) -> None:
    owner = _make_user(db)
    product = _make_product(db, owner)
    day1 = date(2026, 12, 1)
    _add_metric(db, owner, product, day1, revenue=None)
    _add_metric(db, owner, product, day1 + timedelta(days=1), revenue=Decimal("10.00"))

    results = evaluate_metric(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        threshold_config={"metric": "revenue", "drop_pct": 20},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


# ---------------------------------------------------------------------------
# 调度器接入
# ---------------------------------------------------------------------------


def _session_factory():
    """与 scheduler 期望一致：返回可作为上下文管理器使用的 Session。"""
    return Session(engine)


def _make_monitoring_task(
    db: Session,
    owner: User,
    task_type,
    target_id: uuid.UUID,
    threshold_config: dict | None,
):
    return create_task(
        session=db,
        owner_id=owner.id,
        data=MonitoringTaskCreate(
            task_type=task_type,
            target_id=target_id,
            name=f"规则评估-{uuid.uuid4().hex[:6]}",
            frequency_minutes=30,
            threshold_config=threshold_config,
        ),
    )


def test_dispatch_raises_alert_on_price_drop(db: Session) -> None:
    from app.models_ecommerce import MonitoringTaskType

    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("80.00"), T0 + timedelta(days=1))
    task = _make_monitoring_task(
        db,
        owner,
        MonitoringTaskType.price_monitor,
        cp.id,
        {"drop_pct": 10, "severity": "critical"},
    )

    asyncio.run(monitoring_scheduler._dispatch(task.id, _session_factory))
    db.expire_all()

    alerts = list(db.exec(select(Alert).where(Alert.task_id == task.id)).all())
    assert len(alerts) == 1
    assert alerts[0].rule_key == "price_drop"
    assert alerts[0].severity == "critical"
    assert alerts[0].owner_id == owner.id


def test_dispatch_writes_readable_summary(db: Session) -> None:
    from app.models_ecommerce import MonitoringTaskRun, MonitoringTaskType

    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("80.00"), T0 + timedelta(days=1))
    task = _make_monitoring_task(
        db, owner, MonitoringTaskType.price_monitor, cp.id, {"drop_pct": 10}
    )

    asyncio.run(monitoring_scheduler._dispatch(task.id, _session_factory))
    db.expire_all()

    run = db.exec(
        select(MonitoringTaskRun).where(MonitoringTaskRun.task_id == task.id)
    ).one()
    assert run.status == "succeeded"
    assert run.result_summary is not None
    assert "竞品价格" in run.result_summary
    assert "已触发告警" in run.result_summary


def test_dispatch_repeats_merge_into_single_alert(db: Session) -> None:
    from app.models_ecommerce import MonitoringTaskType

    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("80.00"), T0 + timedelta(days=1))
    task = _make_monitoring_task(
        db, owner, MonitoringTaskType.price_monitor, cp.id, {"drop_pct": 10}
    )

    asyncio.run(monitoring_scheduler._dispatch(task.id, _session_factory))
    asyncio.run(monitoring_scheduler._dispatch(task.id, _session_factory))
    db.expire_all()

    alerts = list(db.exec(select(Alert).where(Alert.task_id == task.id)).all())
    assert len(alerts) == 1
    assert alerts[0].occurrence_count >= 2


def test_dispatch_metric_monitor_triggers(db: Session) -> None:
    from app.models_ecommerce import MonitoringTaskType

    owner = _make_user(db)
    product = _make_product(db, owner)
    day1 = date(2026, 12, 1)
    _add_metric(db, owner, product, day1, revenue=Decimal("1000.00"))
    _add_metric(db, owner, product, day1 + timedelta(days=1), revenue=Decimal("700.00"))
    task = _make_monitoring_task(
        db,
        owner,
        MonitoringTaskType.metric_monitor,
        product.id,
        {"metric": "revenue", "drop_pct": 20},
    )

    asyncio.run(monitoring_scheduler._dispatch(task.id, _session_factory))
    db.expire_all()

    alerts = list(db.exec(select(Alert).where(Alert.task_id == task.id)).all())
    assert len(alerts) == 1
    assert alerts[0].rule_key == "metric_drop"


# ---------------------------------------------------------------------------
# 审查发现的缺陷回归
# ---------------------------------------------------------------------------


def test_price_ignores_failed_snapshots(db: Session) -> None:
    """最新一条采集失败（status=missing、无价格）不应让评估停摆。"""
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("80.00"), T0 + timedelta(days=1))
    _add_snapshot(
        db,
        owner,
        cp,
        None,
        T0 + timedelta(days=2),
        status=SnapshotStatus.missing,
    )

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    triggered = [r for r in results if r.triggered]
    assert len(triggered) == 1
    assert triggered[0].rule_key == "price_drop"


def test_price_error_snapshot_with_zero_price_not_alarmed(db: Session) -> None:
    """采集异常行可能带 price=0，不能算成 -100% 触发告警。"""
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(
        db,
        owner,
        cp,
        Decimal("0.00"),
        T0 + timedelta(days=1),
        status=SnapshotStatus.error,
    )

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


def test_price_does_not_round_before_comparing_threshold(db: Session) -> None:
    """实际跌幅 9.96% 不应因四舍五入成 10.0% 而触发 10% 阈值。"""
    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("90.04"), T0 + timedelta(days=1))

    results = evaluate_price(
        session=db,
        owner_id=owner.id,
        competitor_product_id=cp.id,
        threshold_config={"drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []


def test_metric_negative_base_is_insufficient(db: Session) -> None:
    """基期指标为负（如亏损）时，变化率符号无业务含义，按数据不足处理。"""
    owner = _make_user(db)
    product = _make_product(db, owner)
    day1 = date(2026, 12, 1)
    _add_metric(db, owner, product, day1, revenue=Decimal("-100.00"))
    _add_metric(db, owner, product, day1 + timedelta(days=1), revenue=Decimal("-50.00"))

    results = evaluate_metric(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        threshold_config={"metric": "revenue", "drop_pct": 10},
    )
    assert [r for r in results if r.triggered] == []
    assert any("数据不足" in r.summary for r in results)


def test_dispatch_records_insufficient_data_summary(db: Session) -> None:
    """数据不足时运行记录要可读，且不产生告警。"""
    from app.models_ecommerce import MonitoringTaskRun, MonitoringTaskType

    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    task = _make_monitoring_task(
        db, owner, MonitoringTaskType.price_monitor, cp.id, {"drop_pct": 10}
    )

    asyncio.run(monitoring_scheduler._dispatch(task.id, _session_factory))
    db.expire_all()

    run = db.exec(
        select(MonitoringTaskRun).where(MonitoringTaskRun.task_id == task.id)
    ).one()
    assert run.status == "succeeded"
    assert run.result_summary is not None
    assert "数据不足" in run.result_summary
    assert list(db.exec(select(Alert).where(Alert.task_id == task.id)).all()) == []


def test_dispatch_recovers_when_alert_write_fails(db: Session, monkeypatch) -> None:
    """告警写入失败后必须能回滚并落 failed，否则任务会永久卡在 running。"""
    from sqlalchemy import text

    from app.domains.monitoring import scheduler as sched
    from app.models_ecommerce import MonitoringTaskRun, MonitoringTaskType

    owner = _make_user(db)
    cp = _make_competitor_product(db, owner)
    _add_snapshot(db, owner, cp, Decimal("100.00"), T0)
    _add_snapshot(db, owner, cp, Decimal("80.00"), T0 + timedelta(days=1))
    task = _make_monitoring_task(
        db, owner, MonitoringTaskType.price_monitor, cp.id, {"drop_pct": 10}
    )

    def failing_raise_alert(*, session, **_kwargs):
        # 制造一个让会话进入 aborted 状态的数据库错误，模拟提交失败
        session.exec(text("SELECT 1/0"))
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "app.domains.monitoring.alert_service.raise_alert", failing_raise_alert
    )
    asyncio.run(sched._dispatch(task.id, _session_factory))
    db.expire_all()

    run = db.exec(
        select(MonitoringTaskRun).where(MonitoringTaskRun.task_id == task.id)
    ).one()
    assert run.status == "failed"
