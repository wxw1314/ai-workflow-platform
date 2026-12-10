"""从当前轮已授权的查询工具结果生成报告证据。"""

# 实时流与历史恢复共用这里的证据提取。输入为本轮工具消息和模型报告，
# 证据来自已授权的业务查询结果，模型报告提供结论、文字解读和需要核对的指标。

import json
from collections.abc import Iterable, Iterator
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from langchain_core.messages import ToolMessage
from pydantic import ValidationError

from app.core.config import settings
from app.domains.analysis.evidence_schemas import (
    CompetitorEvidenceSource,
    EvidenceBundle,
    EvidenceItem,
    EvidencePeriod,
    SalesEvidenceSource,
)
from app.domains.analysis.report_schemas import (
    AnalysisReport,
    ReportMetric,
    ReportSection,
)
from app.domains.competitors.analysis_schemas import PriceChange, ProductPriceGap
from app.domains.competitors.snapshot_schemas import CompetitorSnapshotPublic
from app.domains.sales.stats_schemas import AggregateSales, CompareSales


def _sales_items(data: AggregateSales, prefix: str) -> Iterator[EvidenceItem]:
    """把单商品、单时段的销售汇总转换为销售额、销量和订单数证据。

    prefix 用于区分工具调用及双期比较的基期、对比期。每项证据保留商品、
    统计口径和业务时段，金额证据另带币种。无计入销售的订单时不生成证据。
    """
    # 空统计区间可能仍包含 0 值汇总。跳过没有计入销售订单的时段，
    # 避免把空查询的默认值展示成已经观测到的销量或销售额。
    if not data.days_with_orders:
        return
    tz = ZoneInfo(settings.SHOP_TIMEZONE)
    # 工具日期包含首尾两个业务日。证据改用业务时区的半开时段，
    # 例如 12 月 1 日至 7 日对应 1 日零点至 8 日零点，后者不含在内。
    period = EvidencePeriod(
        start=datetime.combine(data.date_from, time.min, tz),
        end=datetime.combine(data.date_to + timedelta(days=1), time.min, tz),
    )
    limitations = tuple(
        filter(
            None,
            (
                data.missing_note,
                "演示数据" if data.is_demo else None,
            ),
        )
    )
    for metric, unit in (
        ("total_revenue", "money"),
        ("total_units_sold", "units"),
        ("order_count", "orders"),
    ):
        yield EvidenceItem(
            id=f"{prefix}.{metric}",
            metric=metric,
            subject_id=data.product_id,
            definition=data.metric_definition,
            period=period,
            value=getattr(data, metric),
            unit=unit,
            currency=data.currency if unit == "money" else None,
            source=SalesEvidenceSource(kind="sales_orders"),
            status="partial" if limitations else "available",
            limitations=limitations,
        )


def _price_item(point, subject_id, *, snapshot_id, demo=False) -> EvidenceItem | None:
    """从一条竞品观测生成可凭快照 ID 追溯的价格证据。

    subject_id 是竞品商品 ID。快照状态异常或缺少价格时返回 None。
    过期、冲突或演示数据的限制随证据一起返回，供报告展示。
    """
    # observed_at 是价格观测时点，collected_at 是实际采集时间。
    # 冲突、过期和演示来源各自保留限制，便于用户判断该快照能支持什么。
    if point.status != "ok" or point.price is None:
        return None
    stale = getattr(point, "is_stale", False)
    limitations = tuple(
        label
        for enabled, label in (
            (point.conflict, "同一观测时刻的来源存在价格冲突"),
            (stale, "快照已超过新鲜度阈值"),
            (demo or point.source_type == "demo", "演示数据"),
        )
        if enabled
    )
    return EvidenceItem(
        id=f"price.{snapshot_id}",
        metric="competitor_price",
        subject_id=subject_id,
        definition=f"竞品在快照中的观测价格（{point.source_type}）",
        value=point.price,
        unit="money",
        currency=point.currency,
        period=EvidencePeriod(start=point.observed_at, end=point.observed_at),
        source=CompetitorEvidenceSource(
            kind="competitor_snapshot", snapshot_id=snapshot_id
        ),
        collected_at=point.collected_at,
        status="conflict"
        if point.conflict
        else "stale"
        if stale
        else ("partial" if limitations else "available"),
        limitations=limitations,
    )


def _project(message: ToolMessage, prefix: str) -> Iterator[EvidenceItem]:
    """按工具名和结果来源解析一条工具消息，逐项返回支持的业务证据。

    处理销售汇总、销售双期对比、竞品快照与竞品比价。失败结果及其他来源
    不产生证据，解析或校验异常由上层跳过该工具结果。
    """
    if message.status == "error" or not isinstance(message.content, str):
        return
    payload = json.loads(message.content)
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return
    source, data = payload.get("source"), payload.get("data")
    # 同时检查工具名和来源，再按业务结果的 schema 解析，防止其他工具的字段被误认成证据。
    # 双期销售分别保留基期与当前期，竞品对比从返回值中提取可追溯到快照的观测价。
    match (message.name, source):
        case ("query_product_sales", "sales.aggregate"):
            yield from _sales_items(AggregateSales.model_validate(data), prefix)
        case ("compare_sales_periods", "sales.compare"):
            comparison = CompareSales.model_validate(data)
            yield from _sales_items(comparison.base_period, f"{prefix}.base")
            yield from _sales_items(comparison.current_period, f"{prefix}.current")
        case ("query_competitor_snapshots", "competitors.snapshots"):
            for raw in data["items"]:
                point = CompetitorSnapshotPublic.model_validate(raw)
                item = _price_item(
                    point,
                    point.competitor_product_id,
                    snapshot_id=point.id,
                    demo=point.is_demo,
                )
                if item is not None:
                    yield item
        case ("compare_competitor_prices", "competitors.price_change"):
            change = PriceChange.model_validate(data)
            for point in (change.base, change.current):
                if point is not None:
                    item = _price_item(
                        point,
                        change.competitor_product_id,
                        snapshot_id=point.snapshot_id,
                    )
                    if item is not None:
                        yield item
        case ("compare_competitor_prices", "competitors.price_gap"):
            gap = ProductPriceGap.model_validate(data)
            for entry in gap.items:
                if entry.latest is not None:
                    item = _price_item(
                        entry.latest,
                        entry.competitor_product_id,
                        snapshot_id=entry.latest.snapshot_id,
                    )
                    if item is not None:
                        yield item


def build_report_evidence(messages: Iterable[ToolMessage]) -> EvidenceBundle | None:
    """汇总本轮工具消息的证据，按证据 ID 去重，最多保留 100 项。

    单条工具结果解析失败时继续处理其他结果。整轮无可提取证据时返回 None。
    """
    items: dict[str, EvidenceItem] = {}
    for index, message in enumerate(messages, 1):
        try:
            for item in _project(message, f"sales.{index}"):
                # 快照在同一轮可能被查询和比价重复引用，按证据 ID 合并。
                # 已带限制的记录会保留，避免后续的普通观测覆盖限制。
                previous = items.get(item.id)
                if previous is None or previous.status == "available":
                    items[item.id] = item
                if len(items) == 100:
                    return EvidenceBundle(items=tuple(items.values()))
        except ValidationError, ValueError, KeyError, TypeError, OverflowError:
            continue
    return EvidenceBundle(items=tuple(items.values())) if items else None


def _verified_metrics(
    metrics: tuple[ReportMetric, ...], items: dict[str, EvidenceItem]
) -> Iterator[ReportMetric]:
    """逐项核对模型指标，返回带唯一可信证据 ID 的指标摘要。"""
    # 依次核对证据状态、指标、Decimal 数值、单位和币种。若模型指定了 evidence_id，
    # 对应证据也必须匹配。只有唯一匹配才输出指标卡，避免把不同对象或时段的同值指标混用。
    for metric in metrics:
        if metric.value is None:
            continue
        matches = [
            item
            for item in items.values()
            if item.status in {"available", "partial"}
            and item.metric == metric.name
            and item.value == Decimal(metric.value)
            and item.unit == metric.unit
            and item.currency == metric.currency
            and (metric.evidence_id is None or metric.evidence_id == item.id)
        ]
        if len(matches) == 1:
            yield metric.model_copy(update={"evidence_id": matches[0].id})


def attach_report_evidence(
    report: AnalysisReport, messages: Iterable[ToolMessage]
) -> AnalysisReport:
    """返回附有本轮可信证据的报告副本，供实时推送和历史读取共用。

    用工具结果重建证据包，核对报告指标与段落引用。模型文字保留为解读，
    缺少可核验引用的推断会放入限制段落。
    """
    # 重新构建证据包并过滤报告引用。没有可核验引用的推断保留原文字，
    # 在限制区标明证据缺口，指标摘要只保留通过核对的条目。
    bundle = build_report_evidence(messages)
    items = {item.id: item for item in bundle.items} if bundle else {}
    sections = []
    for section in report.sections:
        references = tuple(ref for ref in section.evidence_ids if ref in items)
        if section.kind == "inference" and not references:
            sections.append(
                ReportSection(
                    kind="limitation",
                    text=f"未关联可核验证据的推断：{section.text}"[:1000],
                )
            )
        else:
            sections.append(section.model_copy(update={"evidence_ids": references}))
    return report.model_copy(
        update={
            "evidence_bundle": bundle,
            "metrics": tuple(_verified_metrics(report.metrics, items)),
            "sections": tuple(sections),
        }
    )
