"""从当前轮已授权的查询工具结果生成报告证据，并完成报告最终校验。

实时流与历史恢复共用这里的证据提取。输入为本轮工具消息和模型报告草稿，
证据来自已授权的业务查询结果，模型只提供结论、文字解读和指标引用。

设计边界：
- 证据 ID 由业务范围（商品、时段、指标）确定性推导，可被模型原样复制，
  不依赖工具消息在轮次中的位置。
- 报告状态由服务端根据工具执行记录和证据质量推导，不采信模型自报。
- 推断段落必须引用可核验证据；无法解析引用的推断改写为限制段落，
  并记录结构化日志供观测，不静默丢弃。
"""

import json
import logging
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
    DraftMetric,
    DraftSection,
    ReportDraft,
    ReportMetric,
    ReportSection,
    ReportStatus,
)
from app.domains.competitors.analysis_schemas import PriceChange, ProductPriceGap
from app.domains.competitors.snapshot_schemas import CompetitorSnapshotPublic
from app.domains.sales.stats_schemas import AggregateSales, CompareSales

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 1000
MAX_EVIDENCE_REFS = 20
# 竞品价格以指数形式进入模型上下文（基数 88 元 = 100），证据也必须如实标注口径。
PRICE_INDEX_NOTE = "竞品价格以指数形式提供（基数 88 元 = 100），仅用于相对比较，不代表绝对金额"


def _sales_evidence_id(data: AggregateSales, metric: str) -> str:
    """按商品与统计时段生成销售证据 ID，模型可在工具结果中原样复制。"""
    return (
        f"sales.{data.product_id}.{data.date_from.isoformat()}."
        f"{data.date_to.isoformat()}.{metric}"
    )


def _sales_items(data: AggregateSales) -> Iterator[EvidenceItem]:
    """把单商品、单时段的销售汇总转换为销售额、销量和订单数证据。

    每项证据保留商品、统计口径和业务时段，金额证据另带币种。
    无计入销售的订单时不生成证据。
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
            id=_sales_evidence_id(data, metric),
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
    """从一条竞品观测生成可凭快照 ID 追溯的价格指数证据。

    subject_id 是竞品商品 ID。快照状态异常、缺少价格或价格无法换算时返回 None。
    价格在进入模型上下文前已转换为指数，因此证据单位为 price_index，
    并始终带上口径限制，避免指数被当成绝对金额使用。
    """
    # observed_at 是价格观测时点，collected_at 是实际采集时间。
    # 冲突、过期和演示来源各自保留限制，便于用户判断该快照能支持什么。
    if point.status != "ok" or point.price is None:
        return None
    stale = getattr(point, "is_stale", False)
    limitations = tuple(
        label
        for enabled, label in (
            (True, PRICE_INDEX_NOTE),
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
        definition="竞品在快照中的观测价格指数（基数 88 元 = 100）",
        value=point.price,
        unit="price_index",
        period=EvidencePeriod(start=point.observed_at, end=point.observed_at),
        source=CompetitorEvidenceSource(
            kind="competitor_snapshot", snapshot_id=snapshot_id
        ),
        collected_at=point.collected_at,
        status="conflict"
        if point.conflict
        else "stale"
        if stale
        else "partial",
        limitations=limitations,
    )


def _items_for(tool_name: str, source: object, data: object) -> Iterator[EvidenceItem]:
    """按工具名和结果来源解析业务证据；未知来源不产生证据。"""
    # 同时检查工具名和来源，再按业务结果的 schema 解析，防止其他工具的字段被误认成证据。
    # 双期销售分别保留基期与当前期，竞品对比从返回值中提取可追溯到快照的观测价。
    match (tool_name, source):
        case ("query_product_sales", "sales.aggregate"):
            yield from _sales_items(AggregateSales.model_validate(data))
        case ("compare_sales_periods", "sales.compare"):
            comparison = CompareSales.model_validate(data)
            yield from _sales_items(comparison.base_period)
            yield from _sales_items(comparison.current_period)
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


def _project(message: ToolMessage) -> Iterator[EvidenceItem]:
    """解析一条工具消息，返回其支持的业务证据；失败结果不产生证据。"""
    if message.status == "error" or not isinstance(message.content, str):
        return
    payload = json.loads(message.content)
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return
    yield from _items_for(message.name, payload.get("source"), payload.get("data"))


def evidence_ids_for_tool(tool_name: str, payload: object) -> list[str]:
    """在不脱敏的原始 payload 上推导证据 ID，供工具结果注入给模型。

    与 build_report_evidence 使用同一套推导逻辑，保证模型复制的 ID
    与后续证据包中的 ID 完全一致。无法解析时返回空列表，不影响工具返回。
    """
    if not isinstance(payload, dict):
        return []
    try:
        items = list(_items_for(tool_name, payload.get("source"), payload.get("data")))
    except (ValidationError, ValueError, KeyError, TypeError, OverflowError):
        return []
    return [item.id for item in items]


def build_report_evidence(messages: Iterable[ToolMessage]) -> EvidenceBundle | None:
    """汇总本轮工具消息的证据，按证据 ID 去重，最多保留 100 项。

    单条工具结果解析失败时继续处理其他结果，并记录日志。整轮无可提取证据时返回 None。
    """
    items: dict[str, EvidenceItem] = {}
    for message in messages:
        try:
            for item in _project(message):
                # 快照在同一轮可能被查询和比价重复引用，按证据 ID 合并。
                # 已带限制的记录会保留，避免后续的普通观测覆盖限制。
                previous = items.get(item.id)
                if previous is None or previous.status == "available":
                    items[item.id] = item
                if len(items) == 100:
                    return EvidenceBundle(items=tuple(items.values()))
        except (ValidationError, ValueError, KeyError, TypeError, OverflowError) as exc:
            logger.warning(
                "report_evidence_skipped tool=%s error=%s",
                getattr(message, "name", "unknown"),
                type(exc).__name__,
            )
            continue
    return EvidenceBundle(items=tuple(items.values())) if items else None


def _resolve_ref(ref: str | None, items: dict[str, EvidenceItem]) -> str | None:
    """把模型给的引用解析成真实证据 ID。

    支持两种写法：完整证据 ID，或唯一指标名（例如 total_units_sold）。
    指标名不唯一时拒绝解析，避免把不同商品/时段的证据混用。
    """
    if not ref:
        return None
    if ref in items:
        return ref
    matches = [item.id for item in items.values() if item.metric == ref]
    return matches[0] if len(matches) == 1 else None


def derive_status(
    *,
    bundle: EvidenceBundle | None,
    dropped_metrics: int = 0,
    demoted_sections: int = 0,
    records: Iterable[object] | None = None,
) -> ReportStatus:
    """根据工具执行记录和证据质量推导报告状态。

    模型自报的 complete 不可信：工具失败、证据带限制、指标被丢弃
    都意味着结论不完整。
    """
    if records is not None:
        records = list(records)
        codes = {getattr(record, "code", None) for record in records}
        if "database_unavailable" in codes:
            return ReportStatus.degraded
        failed = any(
            getattr(record, "status", "ok") in {"error", "rejected"}
            for record in records
        )
    else:
        failed = False

    if bundle is None or not bundle.items:
        return ReportStatus.degraded

    limited = any(item.status != "available" for item in bundle.items)
    if failed or limited or dropped_metrics or demoted_sections:
        return ReportStatus.partial
    return ReportStatus.complete


def _verified_metrics(
    metrics: Iterable[DraftMetric], items: dict[str, EvidenceItem]
) -> tuple[tuple[ReportMetric, ...], tuple[str, ...]]:
    """逐项核对模型指标，返回通过核对的指标和被丢弃原因。"""
    # 依次核对证据状态、指标名、Decimal 数值、单位和币种。若模型指定了引用，
    # 引用必须解析到同一条证据。只有唯一匹配才输出指标卡。
    kept: list[ReportMetric] = []
    dropped: list[str] = []
    seen_names: set[str] = set()
    for index, metric in enumerate(metrics):
        if metric.value is None or not metric.unit:
            dropped.append(f"metric[{index}]:missing_value_or_unit")
            continue
        if metric.name in seen_names:
            # 同名指标重复出现属于格式问题：保留首条即可，不因此降级整份报告。
            logger.info("report_metric_duplicate name=%s index=%s", metric.name, index)
            continue
        try:
            value = Decimal(metric.value)
        except (ArithmeticError, ValueError):
            dropped.append(f"metric[{index}]:invalid_value")
            continue
        resolved = _resolve_ref(metric.evidence_id, items)
        matches = [
            item
            for item in items.values()
            if item.status in {"available", "partial"}
            and item.metric == metric.name
            and item.value == value
            and item.unit == metric.unit
            and item.currency == metric.currency
            and (resolved is None or item.id == resolved)
        ]
        if len(matches) != 1:
            dropped.append(f"metric[{index}]:no_matching_evidence")
            continue
        try:
            kept.append(
                ReportMetric(
                    name=metric.name,
                    label=metric.label,
                    value=metric.value,
                    unit=metric.unit,
                    currency=metric.currency,
                    evidence_id=matches[0].id,
                )
            )
            seen_names.add(metric.name)
        except ValidationError:
            dropped.append(f"metric[{index}]:schema_mismatch")
    return tuple(kept), tuple(dropped)


def _resolve_sections(
    sections: Iterable[DraftSection], items: dict[str, EvidenceItem]
) -> tuple[tuple[ReportSection, ...], int, int]:
    """解析段落引用；返回 (段落, 被降级的推断数, 被丢弃段落数)。"""
    resolved_sections: list[ReportSection] = []
    demoted = 0
    dropped = 0
    for index, section in enumerate(sections):
        references: list[str] = []
        for ref in section.evidence_ids:
            resolved = _resolve_ref(ref, items)
            if resolved and resolved not in references:
                references.append(resolved)
        try:
            if section.kind == "inference" and not references:
                # 没有可核验引用的推断不能当事实展示，改写为限制说明但保留原文。
                demoted += 1
                resolved_sections.append(
                    ReportSection(
                        kind="limitation",
                        text=f"未能关联到可核验证据的推断（仅供参考）：{section.text}"[
                            :MAX_TEXT_CHARS
                        ],
                    )
                )
                continue
            resolved_sections.append(
                ReportSection(
                    kind=section.kind,
                    text=section.text,
                    evidence_ids=tuple(references[:MAX_EVIDENCE_REFS]),
                )
            )
        except ValidationError:
            dropped += 1
            logger.warning(
                "report_section_dropped index=%s kind=%s",
                index,
                section.kind,
            )
    return tuple(resolved_sections), demoted, dropped


def _limitation_texts(
    *,
    status: ReportStatus,
    bundle: EvidenceBundle | None,
    records: Iterable[object] | None,
    dropped_metrics: int,
) -> list[str]:
    """按状态推导生成限制说明文本，只描述可验证的事实。

    被降级的推断已在各自段落里标注，不在这里重复统计，避免限制段落堆叠。
    """
    reasons: list[str] = []
    if status == ReportStatus.degraded:
        reasons.append("本轮没有可核验的业务证据，结论无法验证")
    if records is not None:
        failed = sum(
            1
            for record in records
            if getattr(record, "status", "ok") in {"error", "rejected"}
        )
        if failed:
            reasons.append(f"{failed} 次工具调用失败或被拒绝，相关范围未被覆盖")
    if bundle is not None:
        limited = sum(1 for item in bundle.items if item.status != "available")
        if limited:
            reasons.append(f"{limited} 项证据带有口径、时效或冲突限制")
    if dropped_metrics:
        reasons.append(
            f"{dropped_metrics} 项指标未能通过证据核对，已从指标卡中移除"
        )
    return reasons


def finalize_report(
    draft: ReportDraft,
    messages: Iterable[ToolMessage],
    *,
    query: str,
    records: Iterable[object] | None = None,
    dropped: tuple[str, ...] = (),
) -> AnalysisReport | None:
    """把模型草稿与本轮工具证据合成最终报告；无法合成时返回 None。

    证据包由工具结果重建，模型自报的证据包和状态一律忽略。
    推断与指标只有通过证据核对才保留为结构化内容。dropped 是归一化阶段
    已经丢弃的条目原因，必须计入状态和限制说明，不能静默消失。
    """
    bundle = build_report_evidence(messages)
    items = {item.id: item for item in bundle.items} if bundle else {}

    metrics, dropped_reasons = _verified_metrics(draft.metrics, items)
    sections, demoted, dropped_sections = _resolve_sections(draft.sections, items)
    records_list = list(records) if records is not None else None

    # 归一化阶段丢弃的指标同样要计入不完整状态。
    normalized_metric_drops = sum(
        1 for reason in dropped if reason.startswith("metric[")
    )
    total_dropped_metrics = len(dropped_reasons) + normalized_metric_drops

    status = derive_status(
        bundle=bundle,
        dropped_metrics=total_dropped_metrics,
        demoted_sections=demoted,
        records=records_list,
    )

    limitation_reasons = _limitation_texts(
        status=status,
        bundle=bundle,
        records=records_list,
        dropped_metrics=total_dropped_metrics,
    )
    if status != ReportStatus.complete and limitation_reasons:
        text = "；".join(limitation_reasons)[:MAX_TEXT_CHARS]
        if not any(section.kind == "limitation" and section.text == text for section in sections):
            sections = (
                *sections,
                ReportSection(kind="limitation", text=text),
            )

    logger.info(
        "report_finalized status=%s evidence=%s metrics=%s dropped_metrics=%s "
        "demoted_inferences=%s dropped_sections=%s",
        status,
        len(items),
        len(metrics),
        len(dropped_reasons),
        demoted,
        dropped_sections,
    )
    if dropped_reasons:
        logger.warning("report_metrics_dropped reasons=%s", ",".join(dropped_reasons))

    if not draft.conclusion:
        logger.warning("report_finalize_missing_conclusion")
        return None

    try:
        return AnalysisReport(
            query=query or draft.query,
            status=status,
            conclusion=draft.conclusion,
            metrics=metrics,
            sections=sections,
            evidence_bundle=bundle,
        )
    except ValidationError:
        logger.exception("report_finalize_invalid")
        return None
