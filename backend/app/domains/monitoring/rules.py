"""监控规则评估（价格监控 / 经营指标监控）。

设计：
- 纯查询 + 计算，不写库；告警写入由调用方（scheduler）完成。
- 数据不足（快照或指标不足两期、数值缺失、基数为 0）不触发告警，
  返回 triggered=False 的说明结果，运行记录据此展示可读原因。
- threshold_config 字段：
  price_monitor  → drop_pct / rise_pct / severity（可选）
  metric_monitor → metric / drop_pct / severity（可选）
  百分数为数值语义：10 表示 10%。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from sqlmodel import Session, select

from app.domains.monitoring.alert_schemas import AlertSeverity
from app.models_ecommerce import (
    CompetitorSnapshot,
    ProductDailyMetric,
    SnapshotStatus,
)

# 支持的指标字段：metric_monitor 的 threshold_config["metric"]
SUPPORTED_METRICS: dict[str, str] = {
    "revenue": "收入",
    "units_sold": "销量",
    "visits": "访客数",
    "conversion_rate": "转化率",
}

INSUFFICIENT_PREFIX = "数据不足"
NO_THRESHOLD_PREFIX = "无阈值"


@dataclass
class RuleResult:
    """单条规则评估结果。触发与否都会返回，用于生成运行摘要。"""

    triggered: bool
    rule_key: str
    severity: AlertSeverity
    summary: str
    evidence: dict = field(default_factory=dict)


def _severity(config: dict) -> AlertSeverity:
    raw = config.get("severity")
    if isinstance(raw, str):
        try:
            return AlertSeverity(raw)
        except ValueError:
            pass
    return AlertSeverity.warning


def _as_positive(value: object) -> float | None:
    """把阈值配置里的数值转成正数；非数值或 <= 0 视为未配置。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _change_pct(old: Decimal, new: Decimal) -> float | None:
    """变化率（原始值，不在比较前取整）。

    基期 <= 0 时变化率没有业务含义（如亏损基期、零基数），返回 None
    交由调用方按「数据不足」处理，避免把改善误判为下跌。
    """
    if old <= 0:
        return None
    return float((new - old) / old * 100)


def _insufficient(rule_key: str, reason: str) -> list[RuleResult]:
    return [
        RuleResult(
            triggered=False,
            rule_key=rule_key,
            severity=AlertSeverity.info,
            summary=f"{INSUFFICIENT_PREFIX}：{reason}，本次不评估",
            evidence={},
        )
    ]


def _no_threshold(rule_key: str, reason: str) -> list[RuleResult]:
    return [
        RuleResult(
            triggered=False,
            rule_key=rule_key,
            severity=AlertSeverity.info,
            summary=f"{NO_THRESHOLD_PREFIX}：{reason}，仅记录数据不做判定",
            evidence={},
        )
    ]


# ---------------------------------------------------------------------------
# 价格监控
# ---------------------------------------------------------------------------


def evaluate_price(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    threshold_config: dict | None,
) -> list[RuleResult]:
    """对比竞品最近两次快照价格，按阈值判断涨跌越界。"""
    rule_key = "price_drop"
    if not threshold_config:
        return _no_threshold(rule_key, "未配置价格阈值")

    drop_pct = _as_positive(threshold_config.get("drop_pct"))
    rise_pct = _as_positive(threshold_config.get("rise_pct"))
    if drop_pct is None and rise_pct is None:
        return _no_threshold(rule_key, "未配置价格阈值")

    rows = list(
        session.exec(
            select(CompetitorSnapshot)
            .where(
                CompetitorSnapshot.owner_id == owner_id,
                CompetitorSnapshot.competitor_product_id == competitor_product_id,
                # 采集失败/缺失的行不代表真实价格，不能参与涨跌判定；
                # 否则一次采集抖动就会让评估停摆或把异常值算成暴跌。
                CompetitorSnapshot.status == SnapshotStatus.ok,
                CompetitorSnapshot.price.is_not(None),
            )
            .order_by(
                CompetitorSnapshot.observed_at.desc(),  # type: ignore[attr-defined]
                CompetitorSnapshot.id,
            )
            .limit(2)
        ).all()
    )
    if len(rows) < 2:
        return _insufficient(rule_key, "有效竞品快照不足两条")

    latest, previous = rows[0], rows[1]
    if latest.price is None or previous.price is None:
        return _insufficient(rule_key, "竞品价格缺失")

    change = _change_pct(previous.price, latest.price)
    if change is None:
        return _insufficient(rule_key, "基期价格非正值，无法计算变化率")

    severity = _severity(threshold_config)
    evidence = {
        "competitor_product_id": str(competitor_product_id),
        "old_price": f"{previous.price:.2f}",
        "new_price": f"{latest.price:.2f}",
        "change_pct": round(change, 1),
        "observed_at": latest.observed_at.isoformat(),
        "threshold_drop_pct": drop_pct,
        "threshold_rise_pct": rise_pct,
    }

    results: list[RuleResult] = []
    movement = "跌幅" if change < 0 else "涨幅"
    base = (
        f"竞品价格 {previous.price:.2f}→{latest.price:.2f}，"
        f"{movement} {abs(change):.1f}%"
    )

    if drop_pct is not None and change <= -drop_pct:
        results.append(
            RuleResult(
                triggered=True,
                rule_key="price_drop",
                severity=severity,
                summary=f"{base}，超过下跌阈值 {drop_pct:g}%，已触发告警",
                evidence=evidence,
            )
        )
    if rise_pct is not None and change >= rise_pct:
        results.append(
            RuleResult(
                triggered=True,
                rule_key="price_rise",
                severity=severity,
                summary=f"{base}，超过上涨阈值 {rise_pct:g}%，已触发告警",
                evidence=evidence,
            )
        )

    if not results:
        limits = []
        if drop_pct is not None:
            limits.append(f"下跌阈值 {drop_pct:g}%")
        if rise_pct is not None:
            limits.append(f"上涨阈值 {rise_pct:g}%")
        results.append(
            RuleResult(
                triggered=False,
                rule_key=rule_key,
                severity=severity,
                summary=f"{base}，未超过{'、'.join(limits)}",
                evidence=evidence,
            )
        )
    return results


# ---------------------------------------------------------------------------
# 经营指标监控
# ---------------------------------------------------------------------------


def evaluate_metric(
    *,
    session: Session,
    owner_id: uuid.UUID,
    product_id: uuid.UUID,
    threshold_config: dict | None,
) -> list[RuleResult]:
    """对比商品最近两个业务日的指标值，按阈值判断环比下跌越界。"""
    rule_key = "metric_drop"
    if not threshold_config:
        return _no_threshold(rule_key, "未配置指标阈值")

    metric_name = threshold_config.get("metric")
    if not isinstance(metric_name, str) or metric_name not in SUPPORTED_METRICS:
        return _no_threshold(rule_key, "未配置受支持的监控指标")

    drop_pct = _as_positive(threshold_config.get("drop_pct"))
    if drop_pct is None:
        return _no_threshold(rule_key, "未配置下跌阈值")

    rows = list(
        session.exec(
            select(ProductDailyMetric)
            .where(
                ProductDailyMetric.owner_id == owner_id,
                ProductDailyMetric.product_id == product_id,
            )
            .order_by(
                ProductDailyMetric.metric_date.desc(),  # type: ignore[attr-defined]
                ProductDailyMetric.id,
            )
            .limit(2)
        ).all()
    )
    if len(rows) < 2:
        return _insufficient(rule_key, "日指标数据不足两天")

    latest, previous = rows[0], rows[1]
    new_value = getattr(latest, metric_name)
    old_value = getattr(previous, metric_name)
    if new_value is None or old_value is None:
        return _insufficient(rule_key, f"{SUPPORTED_METRICS[metric_name]}数据缺失")

    change = _change_pct(Decimal(old_value), Decimal(new_value))
    if change is None:
        return _insufficient(rule_key, "基期指标非正值，无法计算变化率")

    severity = _severity(threshold_config)
    label = SUPPORTED_METRICS[metric_name]
    evidence = {
        "product_id": str(product_id),
        "metric": metric_name,
        "metric_label": label,
        "old_value": str(old_value),
        "new_value": str(new_value),
        "change_pct": round(change, 1),
        "old_date": previous.metric_date.isoformat(),
        "new_date": latest.metric_date.isoformat(),
        "threshold_drop_pct": drop_pct,
    }
    summary = (
        f"{label} {old_value}→{new_value}（{previous.metric_date}→"
        f"{latest.metric_date}），环比 {change:+.1f}%"
    )

    if change <= -drop_pct:
        return [
            RuleResult(
                triggered=True,
                rule_key=rule_key,
                severity=severity,
                summary=f"{summary}，超过下跌阈值 {drop_pct:g}%，已触发告警",
                evidence=evidence,
            )
        ]
    return [
        RuleResult(
            triggered=False,
            rule_key=rule_key,
            severity=severity,
            summary=f"{summary}，未超过下跌阈值 {drop_pct:g}%",
            evidence=evidence,
        )
    ]
