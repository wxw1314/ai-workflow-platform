"""EC-045 告警 Service 测试。

覆盖：raise_alert 新建、去重合并、acknowledge、resolve、list/get、越权隔离。
"""

import uuid

import pytest
from sqlmodel import Session

from app import crud
from app.domains.monitoring.alert_schemas import (
    AlertCreate,
    AlertSeverity,
    AlertStatus,
)
from app.domains.monitoring.alert_service import (
    AlertNotFoundError,
    acknowledge_alert,
    get_alert,
    list_alerts,
    raise_alert,
    resolve_alert,
)
from app.domains.monitoring.schemas import MonitoringTaskCreate
from app.domains.monitoring.service import create_task
from app.models import User, UserCreate
from app.models_ecommerce import MonitoringTaskType


def _make_user(db: Session) -> User:
    email = f"ec045-alert-svc-{uuid.uuid4().hex[:8]}@example.com"
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password="password12345")
    )


def _make_task(db: Session, owner: User) -> uuid.UUID:
    task = create_task(
        session=db,
        owner_id=owner.id,
        data=MonitoringTaskCreate(
            task_type=MonitoringTaskType.price_monitor,
            target_id=uuid.uuid4(),
            name="测试监控",
            frequency_minutes=30,
        ),
    )
    return task.id


def _alert_create(task_id: uuid.UUID, rule_key: str = "price_drop_5pct") -> AlertCreate:
    return AlertCreate(
        task_id=task_id,
        rule_key=rule_key,
        severity=AlertSeverity.warning,
        evidence={"delta_pct": -6.2, "competitor_price": 99.0},
    )


# ---------------------------------------------------------------------------
# 新建
# ---------------------------------------------------------------------------


def test_raise_alert_creates_new(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(
        session=db,
        owner_id=owner.id,
        data=_alert_create(task_id),
    )
    assert alert.status == AlertStatus.open
    assert alert.occurrence_count == 1
    assert alert.owner_id == owner.id
    assert alert.task_id == task_id
    assert alert.rule_key == "price_drop_5pct"
    assert alert.severity == AlertSeverity.warning


def test_raise_alert_evidence_stored(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(
        session=db,
        owner_id=owner.id,
        data=AlertCreate(
            task_id=task_id,
            rule_key="margin_low",
            severity=AlertSeverity.critical,
            evidence={"margin_pct": 1.5},
        ),
    )
    assert alert.evidence is not None
    assert alert.evidence.get("margin_pct") == 1.5


# ---------------------------------------------------------------------------
# 去重合并
# ---------------------------------------------------------------------------


def test_raise_alert_dedup_increments_count(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    data = _alert_create(task_id)
    first = raise_alert(session=db, owner_id=owner.id, data=data)
    second = raise_alert(session=db, owner_id=owner.id, data=data)
    assert first.id == second.id
    assert second.occurrence_count == 2


def test_raise_alert_dedup_updates_evidence(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    raise_alert(
        session=db,
        owner_id=owner.id,
        data=AlertCreate(
            task_id=task_id,
            rule_key="price_drop_5pct",
            severity=AlertSeverity.warning,
            evidence={"delta_pct": -6.0},
        ),
    )
    merged = raise_alert(
        session=db,
        owner_id=owner.id,
        data=AlertCreate(
            task_id=task_id,
            rule_key="price_drop_5pct",
            severity=AlertSeverity.warning,
            evidence={"delta_pct": -8.0},
        ),
    )
    assert merged.evidence["delta_pct"] == -8.0


def test_raise_alert_different_rule_key_creates_new(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    a1 = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id, "rule_a"))
    a2 = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id, "rule_b"))
    assert a1.id != a2.id


def test_raise_alert_resolved_creates_new(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    a1 = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    resolve_alert(session=db, owner_id=owner.id, alert_id=a1.id)
    a2 = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    assert a1.id != a2.id
    assert a2.occurrence_count == 1


# ---------------------------------------------------------------------------
# acknowledge / resolve
# ---------------------------------------------------------------------------


def test_acknowledge_alert(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    acked = acknowledge_alert(session=db, owner_id=owner.id, alert_id=alert.id)
    assert acked.status == AlertStatus.acknowledged
    assert acked.acknowledged_at is not None


def test_resolve_alert(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    resolved = resolve_alert(session=db, owner_id=owner.id, alert_id=alert.id)
    assert resolved.status == AlertStatus.resolved
    assert resolved.resolved_at is not None


def test_acknowledge_idempotent(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    acknowledge_alert(session=db, owner_id=owner.id, alert_id=alert.id)
    second = acknowledge_alert(session=db, owner_id=owner.id, alert_id=alert.id)
    assert second.status == AlertStatus.acknowledged


def test_resolve_idempotent(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    resolve_alert(session=db, owner_id=owner.id, alert_id=alert.id)
    second = resolve_alert(session=db, owner_id=owner.id, alert_id=alert.id)
    assert second.status == AlertStatus.resolved


# ---------------------------------------------------------------------------
# get / list
# ---------------------------------------------------------------------------


def test_get_alert(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    created = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    fetched = get_alert(session=db, owner_id=owner.id, alert_id=created.id)
    assert fetched.id == created.id


def test_list_alerts_filter_status(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    a1 = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id, "r1"))
    a2 = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id, "r2"))
    resolve_alert(session=db, owner_id=owner.id, alert_id=a2.id)
    result = list_alerts(session=db, owner_id=owner.id, status=AlertStatus.open)
    ids = [a.id for a in result.data]
    assert a1.id in ids
    assert a2.id not in ids


# ---------------------------------------------------------------------------
# 越权隔离
# ---------------------------------------------------------------------------


def test_get_alert_cross_owner_raises(db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    with pytest.raises(AlertNotFoundError):
        get_alert(session=db, owner_id=other.id, alert_id=alert.id)


def test_acknowledge_cross_owner_raises(db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    with pytest.raises(AlertNotFoundError):
        acknowledge_alert(session=db, owner_id=other.id, alert_id=alert.id)


def test_resolve_cross_owner_raises(db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(session=db, owner_id=owner.id, data=_alert_create(task_id))
    with pytest.raises(AlertNotFoundError):
        resolve_alert(session=db, owner_id=other.id, alert_id=alert.id)


# ---------------------------------------------------------------------------
# evidence 脱敏
# ---------------------------------------------------------------------------


def test_raise_alert_redacts_sensitive_evidence(db: Session) -> None:
    owner = _make_user(db)
    task_id = _make_task(db, owner)
    alert = raise_alert(
        session=db,
        owner_id=owner.id,
        data=AlertCreate(
            task_id=task_id,
            rule_key="leak_test",
            severity=AlertSeverity.info,
            evidence={"password": "secret123", "delta_pct": -5.0},
        ),
    )
    assert alert.evidence["password"] == "[REDACTED]"
    assert alert.evidence["delta_pct"] == -5.0
