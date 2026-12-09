"""EC-043 审计 Service：写入与只读查询。

设计边界：
- 只追加：本模块不提供 audit_logs 的更新或删除。
- write_audit_log 是低层写入函数，供各业务 Service 在关键动作处调用，
  调用方决定该动作是否 fail closed（审计写失败即回滚业务操作）。
- 敏感信息脱敏：token / password / key 类内容不落原文，控制字符被转义。
- 查询权限：普通用户只看自己（owner_id 过滤），审批人/超管可跨 owner。
"""

import logging
import re
import uuid
from typing import Any

from sqlmodel import Session, col, func, select

from app.models import User
from app.models_audit import AuditLog

logger = logging.getLogger(__name__)

# 分页上限
MAX_PAGE_LIMIT = 100

# 敏感键名（summary 中出现时值被替换）
SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|passwd|token|secret|api_key|apikey|authorization|credential)",
    re.IGNORECASE,
)

# 错误消息中的凭证样式（JWT / Bearer / 长十六进制 / 常见 key=value）
SECRET_VALUE_PATTERNS = [
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),  # JWT
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]+"),
    re.compile(r"(?i)(token|secret|key|password)\s*[=:]\s*\S+", re.IGNORECASE),
    re.compile(r"\b[0-9a-f]{32,}\b"),  # 长十六进制串
]
_REDACTED = "[REDACTED]"

# 控制字符（防日志注入：换行、回车等不允许进入单字段）
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class AuditPermissionError(Exception):
    """当前用户无权查询审计记录。"""


def _redact_text(text: str) -> str:
    """清洗文本：替换凭证样式的值，转义控制字符。"""
    cleaned = text
    for pattern in SECRET_VALUE_PATTERNS:
        # 只替换值部分：key=[REDACTED]
        cleaned = pattern.sub(
            lambda m: m.group(0).split("=")[0] + "=" + _REDACTED
            if "=" in m.group(0)
            else _REDACTED,
            cleaned,
        )
    # 控制字符转成可见的 \n 形式，防止伪造日志行
    cleaned = _CONTROL_CHARS.sub(lambda m: repr(m.group(0))[1:-1], cleaned)
    # 长度截断
    if len(cleaned) > 500:
        cleaned = cleaned[:500]
    return cleaned


def _redact_summary(summary: dict[str, Any] | None) -> dict[str, Any] | None:
    """脱敏 summary：敏感键的值替换，字符串值清洗控制字符。"""
    if summary is None:
        return None
    cleaned: dict[str, Any] = {}
    for key, value in summary.items():
        if SENSITIVE_KEY_PATTERN.search(str(key)):
            cleaned[str(key)] = _REDACTED
        elif isinstance(value, str):
            cleaned[str(key)] = _redact_text(value)
        elif isinstance(value, dict):
            cleaned[str(key)] = _redact_summary(value) or {}
        else:
            cleaned[str(key)] = value
    return cleaned


def _sanitize_request_id(request_id: str | None) -> str | None:
    if request_id is None:
        return None
    return _CONTROL_CHARS.sub("", request_id)[:128] or None


# ------------------------------------------------------------------ 写入


def write_audit_log(
    *,
    session: Session,
    actor_id: uuid.UUID | None,
    owner_id: uuid.UUID,
    action: str,
    resource_type: str,
    resource_id: uuid.UUID,
    result: str = "success",
    request_id: str | None = None,
    error_category: str | None = None,
    error_message: str | None = None,
    summary: dict[str, Any] | None = None,
    fail_closed: bool = False,
) -> AuditLog:
    """写入一条审计记录。

    fail_closed=True 时写入失败直接抛异常，由调用方回滚业务事务；
    False 时只记录日志不阻断业务。

    `action` 本身不参与 fail-closed 判定：调用方（各业务 Service）
    根据动作风险决定传 True 或 False，本函数不做白名单查找，
    保持低层写入职责单一。
    """
    log = AuditLog(
        owner_id=owner_id,
        actor_id=actor_id,
        request_id=_sanitize_request_id(request_id),
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        result=result,
        error_category=error_category,
        error_message=_redact_text(error_message) if error_message else None,
        summary=_redact_summary(summary),
    )

    try:
        session.add(log)
        session.flush()
    except Exception:
        if fail_closed:
            raise
        logger.exception(
            "audit write failed action=%s resource_type=%s resource_id=%s",
            action,
            resource_type,
            resource_id,
        )
        return log  # 调用方拿到的对象未持久化，但业务继续

    return log


# ------------------------------------------------------------------ 查询


def _is_auditor(viewer: User) -> bool:
    return bool(viewer.is_approver or viewer.is_superuser)


def list_audit_logs(
    *,
    session: Session,
    viewer: User,
    owner_id: uuid.UUID | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    request_id: str | None = None,
    skip: int = 0,
    limit: int = 20,
) -> tuple[list[AuditLog], int]:
    """只读查询。普通用户只能看到自己的记录；审批人/超管可跨 owner。"""
    limit = max(1, min(limit, MAX_PAGE_LIMIT))

    statement = select(AuditLog)
    if _is_auditor(viewer):
        if owner_id is not None:
            statement = statement.where(AuditLog.owner_id == owner_id)
    else:
        # 普通用户指定了他人的 owner_id 也只会得到空集，不报错
        effective_owner = owner_id if owner_id == viewer.id else viewer.id
        statement = statement.where(AuditLog.owner_id == effective_owner)
    if action is not None:
        statement = statement.where(AuditLog.action == action)
    if resource_type is not None:
        statement = statement.where(AuditLog.resource_type == resource_type)
    if request_id is not None:
        statement = statement.where(AuditLog.request_id == request_id)

    count = session.exec(
        select(func.count()).select_from(statement.subquery())
    ).one()
    rows = session.exec(
        statement.order_by(
            col(AuditLog.created_at).desc(), col(AuditLog.id)
        )
        .offset(max(0, skip))
        .limit(limit)
    ).all()
    return list(rows), count
