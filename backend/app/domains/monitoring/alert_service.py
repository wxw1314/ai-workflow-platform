"""EC-045 告警 Service。

规则：
- raise_alert：同 (owner_id, task_id, rule_key) 且 status=open 时去重合并
  （occurrence_count +1，更新 evidence 和 last_seen_at），否则新建。
- resolved 告警不参与去重；下次触发同规则重新建立新告警。
- evidence 中含敏感键（password/token/secret/api_key/Authorization）的值
  替换为 [REDACTED]，控制字符转义，防止日志注入。
- acknowledge / resolve：幂等；越权或不存在统一 AlertNotFoundError → 404。
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlmodel import Session, func, select

from app.domains.monitoring.alert_schemas import (
    AlertCreate,
    AlertPublic,
    AlertsPublic,
    AlertStatus,
)
from app.models_ecommerce import Alert

# 敏感键名正则（大小写不敏感）
_SENSITIVE_KEY_RE = re.compile(
    r"(password|token|secret|api_key|apikey|authorization|auth)", re.IGNORECASE
)
# 控制字符（换行、回车、Tab 以外）
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class AlertNotFoundError(LookupError):
    """告警不存在或不属于当前租户。"""


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------


def _redact_evidence(evidence: dict[str, Any] | None) -> dict[str, Any] | None:
    if evidence is None:
        return None
    result: dict[str, Any] = {}
    for k, v in evidence.items():
        if _SENSITIVE_KEY_RE.search(k):
            result[k] = "[REDACTED]"
        elif isinstance(v, str):
            result[k] = _CTRL_RE.sub("?", v)
        else:
            result[k] = v
    return result


def _get_alert(
    session: Session,
    owner_id: uuid.UUID,
    alert_id: uuid.UUID,
    *,
    view_all: bool = False,
) -> Alert:
    alert = session.get(Alert, alert_id)
    if alert is None or (not view_all and alert.owner_id != owner_id):
        raise AlertNotFoundError("alert not found")
    return alert


def _find_open(
    session: Session, owner_id: uuid.UUID, task_id: uuid.UUID, rule_key: str
) -> Alert | None:
    return session.exec(
        select(Alert).where(
            Alert.owner_id == owner_id,
            Alert.task_id == task_id,
            Alert.rule_key == rule_key,
            Alert.status == AlertStatus.open,
        )
    ).first()


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def raise_alert(
    *,
    session: Session,
    owner_id: uuid.UUID,
    data: AlertCreate,
) -> AlertPublic:
    """触发告警；open 态重复则合并，resolved 态重新建立。"""
    cleaned_evidence = _redact_evidence(data.evidence)
    now = datetime.now(UTC)
    existing = _find_open(session, owner_id, data.task_id, data.rule_key)
    if existing is not None:
        existing.occurrence_count += 1
        existing.last_seen_at = now
        existing.evidence = cleaned_evidence
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return AlertPublic.model_validate(existing)
    alert = Alert(
        owner_id=owner_id,
        task_id=data.task_id,
        rule_key=data.rule_key,
        severity=data.severity,
        status=AlertStatus.open,
        evidence=cleaned_evidence,
        occurrence_count=1,
        last_seen_at=now,
        created_at=now,
    )
    session.add(alert)
    session.commit()
    session.refresh(alert)
    return AlertPublic.model_validate(alert)


def acknowledge_alert(
    *, session: Session, owner_id: uuid.UUID, alert_id: uuid.UUID
) -> AlertPublic:
    alert = _get_alert(session, owner_id, alert_id)
    if alert.status != AlertStatus.acknowledged:
        alert.status = AlertStatus.acknowledged
        alert.acknowledged_at = datetime.now(UTC)
        session.add(alert)
        session.commit()
        session.refresh(alert)
    return AlertPublic.model_validate(alert)


def resolve_alert(
    *, session: Session, owner_id: uuid.UUID, alert_id: uuid.UUID
) -> AlertPublic:
    alert = _get_alert(session, owner_id, alert_id)
    if alert.status != AlertStatus.resolved:
        alert.status = AlertStatus.resolved
        alert.resolved_at = datetime.now(UTC)
        session.add(alert)
        session.commit()
        session.refresh(alert)
    return AlertPublic.model_validate(alert)


def get_alert(
    *,
    session: Session,
    owner_id: uuid.UUID,
    alert_id: uuid.UUID,
    view_all: bool = False,
) -> AlertPublic:
    return AlertPublic.model_validate(
        _get_alert(session, owner_id, alert_id, view_all=view_all)
    )


def list_alerts(
    *,
    session: Session,
    owner_id: uuid.UUID,
    status: AlertStatus | None = None,
    skip: int = 0,
    limit: int = 20,
    view_all: bool = False,
) -> AlertsPublic:
    limit = min(limit, 100)
    q = select(Alert)
    if not view_all:
        q = q.where(Alert.owner_id == owner_id)
    if status is not None:
        q = q.where(Alert.status == status)
    total = session.exec(select(func.count()).select_from(q.subquery())).one()
    rows = list(
        session.exec(
            q.order_by(Alert.last_seen_at.desc(), Alert.id)  # type: ignore[attr-defined]
            .offset(skip)
            .limit(limit)
        ).all()
    )
    return AlertsPublic(
        data=[AlertPublic.model_validate(r) for r in rows],
        count=total,
    )
