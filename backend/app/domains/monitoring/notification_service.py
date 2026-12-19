"""EC-045 通知 Service。

规则：
- 收件人白名单：仅 notification_recipients 表中 is_active 的收件人可接收。
- 频率限制：同 (alert_id, recipient_id) 在 RATE_LIMIT_MINUTES 内已有
  sent/skipped 记录则本次记为 skipped，不重复发送。
- 发送通道：in_app / simulated 均为站内/模拟实现，不产生真实外部请求；
  模板渲染结果只存脱敏、转义后的主题行。
- 幂等：attempt 内唯一索引（alert_id, recipient_id, template_key, created_at
  秒级）不强制，靠频率窗口保证实际不重发。
- 越权：收件人不属于当前 owner 时抛 RecipientNotFoundError。
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, select

from app.domains.monitoring.alert_schemas import (
    NotificationStatus,
    RecipientCreate,
    RecipientPublic,
)
from app.models_ecommerce import (
    Alert,
    NotificationLog,
    NotificationRecipient,
)

# 同一 alert + recipient 的最小通知间隔（分钟）
RATE_LIMIT_MINUTES = 60
# 频率窗口查询的最近记录条数上限
_RECENT_WINDOW_COUNT = 5

_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# 模板首版：内置固定模板，subject 由 rule_key + severity 组合渲染
_TEMPLATES = {
    "alert_info": "[{severity}] 监控规则 {rule_key} 已触发",
    "alert_warning": "[{severity}] 监控规则 {rule_key} 已触发，请关注",
    "alert_critical": "[{severity}] 监控规则 {rule_key} 触发严重异常，请立即处理",
}


class RecipientNotFoundError(LookupError):
    """收件人不存在或不属于当前租户。"""


class NotificationError(ValueError):
    """通知发送参数或状态非法。"""


class InvalidRecipientAddress(ValueError):
    """收件人地址格式非法。"""


# ---------------------------------------------------------------------------
# 收件人 CRUD
# ---------------------------------------------------------------------------


def _get_recipient(
    session: Session, owner_id: uuid.UUID, recipient_id: uuid.UUID
) -> NotificationRecipient:
    r = session.get(NotificationRecipient, recipient_id)
    if r is None or r.owner_id != owner_id:
        raise RecipientNotFoundError("recipient not found")
    return r


def create_recipient(
    *, session: Session, owner_id: uuid.UUID, data: RecipientCreate
) -> RecipientPublic:
    if not _ADDRESS_RE.match(data.address):
        raise InvalidRecipientAddress("address format invalid")
    now = datetime.now(UTC)
    r = NotificationRecipient(
        owner_id=owner_id,
        channel=data.channel,
        address=data.address,
        is_active=True,
        created_at=now,
    )
    session.add(r)
    session.commit()
    session.refresh(r)
    return RecipientPublic.model_validate(r)


def list_recipients(
    *,
    session: Session,
    owner_id: uuid.UUID,
    include_inactive: bool = False,
    view_all: bool = False,
) -> list[RecipientPublic]:
    q = select(NotificationRecipient)
    if not view_all:
        q = q.where(NotificationRecipient.owner_id == owner_id)
    if not include_inactive:
        q = q.where(NotificationRecipient.is_active == True)  # noqa: E712
    rows = list(session.exec(q).all())
    return [RecipientPublic.model_validate(r) for r in rows]


def delete_recipient(
    *, session: Session, owner_id: uuid.UUID, recipient_id: uuid.UUID
) -> None:
    r = _get_recipient(session, owner_id, recipient_id)
    session.delete(r)
    session.commit()


# ---------------------------------------------------------------------------
# 发送
# ---------------------------------------------------------------------------


def _render_subject(template_key: str, alert) -> str | None:
    tpl = _TEMPLATES.get(template_key)
    if tpl is None:
        return None
    rendered = tpl.format(
        severity=getattr(alert, "severity", "warning"),
        rule_key=getattr(alert, "rule_key", "unknown"),
    )
    return _CTRL_RE.sub("?", rendered)[:200]


def _recent_sent_within_window(
    session: Session, alert_id: uuid.UUID, recipient_id: uuid.UUID
) -> bool:
    window_start = datetime.now(UTC) - timedelta(minutes=RATE_LIMIT_MINUTES)
    recent = session.exec(
        select(NotificationLog)
        .where(
            NotificationLog.alert_id == alert_id,
            NotificationLog.recipient_id == recipient_id,
            NotificationLog.status.in_(
                [NotificationStatus.sent, NotificationStatus.skipped]
            ),
            NotificationLog.created_at >= window_start,
        )
        .order_by(NotificationLog.created_at.desc())  # type: ignore[attr-defined]
        .limit(_RECENT_WINDOW_COUNT)
    ).all()
    return len(list(recent)) > 0


def send_notification(
    *,
    session: Session,
    owner_id: uuid.UUID,
    alert_id: uuid.UUID,
    recipient_id: uuid.UUID,
    template_key: str,
) -> object:
    """向白名单收件人发送一次通知（站内/模拟），返回 NotificationLog。"""
    recipient = _get_recipient(session, owner_id, recipient_id)
    if not recipient.is_active:
        raise NotificationError("recipient is inactive")

    alert = session.get(Alert, alert_id)
    if alert is None or alert.owner_id != owner_id:
        raise NotificationError("alert not found")

    now = datetime.now(UTC)

    if _recent_sent_within_window(session, alert_id, recipient_id):
        log = NotificationLog(
            owner_id=owner_id,
            alert_id=alert_id,
            recipient_id=recipient_id,
            channel=recipient.channel,
            template_key=template_key,
            rendered_subject=None,
            status=NotificationStatus.skipped,
            error_message=None,
            sent_at=now,
            created_at=now,
        )
        session.add(log)
        session.commit()
        session.refresh(log)
        return log

    rendered = _render_subject(template_key, alert)
    if rendered is None:
        raise NotificationError(f"unknown template_key: {template_key}")

    # in_app / simulated：首版均为模拟发送，不发起真实外部请求
    log = NotificationLog(
        owner_id=owner_id,
        alert_id=alert_id,
        recipient_id=recipient_id,
        channel=recipient.channel,
        template_key=template_key,
        rendered_subject=rendered,
        status=NotificationStatus.sent,
        error_message=None,
        sent_at=now,
        created_at=now,
    )
    session.add(log)
    session.commit()
    session.refresh(log)
    return log


def list_notification_logs(
    *,
    session: Session,
    owner_id: uuid.UUID,
    alert_id: uuid.UUID | None = None,
    skip: int = 0,
    limit: int = 20,
    view_all: bool = False,
) -> list[object]:
    from app.domains.monitoring.alert_schemas import NotificationLogPublic

    limit = min(limit, 100)
    q = select(NotificationLog)
    if not view_all:
        q = q.where(NotificationLog.owner_id == owner_id)
    if alert_id is not None:
        q = q.where(NotificationLog.alert_id == alert_id)
    rows = list(
        session.exec(
            q.order_by(NotificationLog.created_at.desc())  # type: ignore[attr-defined]
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return [NotificationLogPublic.model_validate(r) for r in rows]
