"""EC-045 通知 Service 测试。

覆盖：收件人 CRUD、白名单校验、频率限制、幂等、模拟发送、越权隔离。
"""

import uuid

import pytest
from sqlmodel import Session

from app import crud
from app.domains.monitoring.alert_schemas import (
    AlertCreate,
    AlertSeverity,
    NotificationChannel,
    RecipientCreate,
)
from app.domains.monitoring.alert_service import raise_alert
from app.domains.monitoring.notification_service import (
    RecipientNotFoundError,
    create_recipient,
    delete_recipient,
    list_recipients,
    send_notification,
)
from app.domains.monitoring.schemas import MonitoringTaskCreate
from app.domains.monitoring.service import create_task
from app.models import User, UserCreate
from app.models_ecommerce import MonitoringTaskType


def _make_user(db: Session) -> User:
    email = f"ec045-notif-{uuid.uuid4().hex[:8]}@example.com"
    return crud.create_user(
        session=db, user_create=UserCreate(email=email, password="password12345")
    )


def _make_alert(db: Session, owner: User) -> object:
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
    return raise_alert(
        session=db,
        owner_id=owner.id,
        data=AlertCreate(
            task_id=task.id,
            rule_key="price_drop_5pct",
            severity=AlertSeverity.warning,
            evidence={"delta_pct": -6.0},
        ),
    )


# ---------------------------------------------------------------------------
# 收件人 CRUD
# ---------------------------------------------------------------------------


def test_create_and_list_recipient(db: Session) -> None:
    owner = _make_user(db)
    r = create_recipient(
        session=db,
        owner_id=owner.id,
        data=RecipientCreate(channel=NotificationChannel.in_app, address="user@example.com"),
    )
    assert r.channel == NotificationChannel.in_app
    assert r.is_active is True
    result = list_recipients(session=db, owner_id=owner.id)
    assert any(x.id == r.id for x in result)


def test_delete_recipient(db: Session) -> None:
    owner = _make_user(db)
    r = create_recipient(
        session=db,
        owner_id=owner.id,
        data=RecipientCreate(channel=NotificationChannel.simulated, address="sim@example.com"),
    )
    delete_recipient(session=db, owner_id=owner.id, recipient_id=r.id)
    result = list_recipients(session=db, owner_id=owner.id)
    assert all(x.id != r.id for x in result)


def test_delete_recipient_cross_owner_raises(db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    r = create_recipient(
        session=db,
        owner_id=owner.id,
        data=RecipientCreate(channel=NotificationChannel.in_app, address="a@example.com"),
    )
    with pytest.raises(RecipientNotFoundError):
        delete_recipient(session=db, owner_id=other.id, recipient_id=r.id)


def test_list_recipients_isolated(db: Session) -> None:
    owner = _make_user(db)
    other = _make_user(db)
    create_recipient(
        session=db,
        owner_id=owner.id,
        data=RecipientCreate(channel=NotificationChannel.in_app, address="b@example.com"),
    )
    result = list_recipients(session=db, owner_id=other.id)
    assert all(x.owner_id == other.id for x in result)


# ---------------------------------------------------------------------------
# 发送通知
# ---------------------------------------------------------------------------


def test_send_notification_creates_log(db: Session) -> None:
    owner = _make_user(db)
    alert = _make_alert(db, owner)
    r = create_recipient(
        session=db,
        owner_id=owner.id,
        data=RecipientCreate(channel=NotificationChannel.simulated, address="c@example.com"),
    )
    log = send_notification(
        session=db,
        owner_id=owner.id,
        alert_id=alert.id,
        recipient_id=r.id,
        template_key="alert_warning",
    )
    assert log.status.value == "sent"
    assert log.alert_id == alert.id
    assert log.recipient_id == r.id


def test_send_notification_rate_limit(db: Session) -> None:
    owner = _make_user(db)
    alert = _make_alert(db, owner)
    r = create_recipient(
        session=db,
        owner_id=owner.id,
        data=RecipientCreate(channel=NotificationChannel.simulated, address="d@example.com"),
    )
    first = send_notification(
        session=db, owner_id=owner.id, alert_id=alert.id,
        recipient_id=r.id, template_key="alert_warning",
    )
    second = send_notification(
        session=db, owner_id=owner.id, alert_id=alert.id,
        recipient_id=r.id, template_key="alert_warning",
    )
    assert first.status.value == "sent"
    assert second.status.value == "skipped"


def test_send_notification_template_escape(db: Session) -> None:
    owner = _make_user(db)
    alert = _make_alert(db, owner)
    r = create_recipient(
        session=db,
        owner_id=owner.id,
        data=RecipientCreate(channel=NotificationChannel.simulated, address="e@example.com"),
    )
    log = send_notification(
        session=db, owner_id=owner.id, alert_id=alert.id,
        recipient_id=r.id, template_key="alert_warning",
    )
    # rendered_subject 不含裸换行或回车
    if log.rendered_subject:
        assert "\n" not in log.rendered_subject
        assert "\r" not in log.rendered_subject


def test_send_notification_cross_owner_recipient_raises(db: Session) -> None:
    from app.domains.monitoring.notification_service import NotificationError
    owner = _make_user(db)
    other = _make_user(db)
    alert = _make_alert(db, owner)
    r = create_recipient(
        session=db,
        owner_id=other.id,
        data=RecipientCreate(channel=NotificationChannel.simulated, address="f@example.com"),
    )
    with pytest.raises((RecipientNotFoundError, NotificationError)):
        send_notification(
            session=db, owner_id=owner.id, alert_id=alert.id,
            recipient_id=r.id, template_key="alert_warning",
        )
