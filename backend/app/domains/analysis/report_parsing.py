"""报告草稿解析：把模型输出归一化为可校验的 ReportDraft。

设计边界：
- 只做结构与格式归一化，不做证据核对；证据归属和状态由 report_evidence 完成。
- 单条指标或段落格式错误只丢该条并记录原因，不因为一条坏数据丢弃整份报告。
- query / status / evidence_bundle / created_at 由服务端接管，模型输出一律忽略。
- 解析失败时保留错误摘要，供上层决定是否发起一次修复调用。
"""

import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from app.domains.analysis.report_schemas import (
    AnalysisReport,
    DraftMetric,
    DraftSection,
    ReportDraft,
    ReportMetric,
    ReportSection,
    ReportStatus,
)

logger = logging.getLogger(__name__)

MAX_QUERY_CHARS = 2000
MAX_TEXT_CHARS = 1000
MAX_EVIDENCE_REFS = 20

_NUMBER_PATTERN = re.compile(r"^-?\d+(\.\d+)?$")
_CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")

# 模型常用的中文指标名 → 证据层的规范指标名。
_METRIC_ALIASES = {
    "销售额": "total_revenue",
    "营收": "total_revenue",
    "收入": "total_revenue",
    "销量": "total_units_sold",
    "件数": "total_units_sold",
    "订单数": "order_count",
    "订单量": "order_count",
    "订单": "order_count",
    "竞品价格": "competitor_price",
    "价格": "competitor_price",
    "退款率": "refund_rate",
    "毛利安全垫": "margin_cushion",
}

# 指标缺省单位；模型漏填时按规范指标名补齐。
_UNIT_BY_METRIC = {
    "total_revenue": "money",
    "total_units_sold": "units",
    "order_count": "orders",
    "competitor_price": "price_index",
    "refund_rate": "ratio",
    "margin_cushion": "ratio",
}

_UNIT_ALIASES = {
    "金额": "money",
    "元": "money",
    "人民币": "money",
    "件": "units",
    "个": "units",
    "单": "orders",
    "订单": "orders",
    "比率": "ratio",
}

_CURRENCY_ALIASES = {
    "元": "CNY",
    "人民币": "CNY",
    "RMB": "CNY",
    "¥": "CNY",
    "￥": "CNY",
}

_KIND_ALIASES = {
    "结论": "conclusion",
    "推断": "inference",
    "建议": "recommendation",
    "限制": "limitation",
}
_ALLOWED_KINDS = frozenset(_KIND_ALIASES.values())

# 数值串里允许出现但需要剔除的字符：千分位、空格、货币符号与单位后缀。
_STRIP_CHARS = str.maketrans("", "", " ,，¥￥$元人民币RMBrmb")


@dataclass(frozen=True)
class ParseResult:
    """一次解析的结果：成功时给出草稿，失败时给出原因和候选数量。"""

    draft: ReportDraft | None
    candidates: int
    error: str | None = None
    dropped: tuple[str, ...] = ()

    @property
    def has_json(self) -> bool:
        """模型是否至少输出了一个 JSON 片段（决定是否值得发起修复调用）。"""
        return self.candidates > 0


def strip_fences(text: str) -> str:
    """剥离 markdown 代码围栏（```json ... ```）。"""
    if "```" not in text:
        return text
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
    return "\n".join(lines).strip()


def extract_balanced_json(text: str) -> list[str]:
    """从任意文本中提取所有括号平衡的 {...} 片段。

    识别字符串内的花括号（含转义），避免值里出现 '{' / '}' 时截断。
    """
    candidates: list[str] = []
    length = len(text)
    index = 0
    while index < length:
        if text[index] != "{":
            index += 1
            continue
        depth = 0
        in_string = False
        escaped = False
        end: int | None = None
        for pos in range(index, length):
            char = text[pos]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = pos
                    break
        if end is None:
            break
        candidates.append(text[index : end + 1])
        index = end + 1
    return candidates


def normalize_value(raw: object) -> str | None:
    """把模型给的数值归一化为纯十进制字符串；无法安全解析时返回 None。

    不猜测量级：出现“万”“千”“约”等无法量化表达的数值整条丢弃，
    由服务端在限制段落里说明，不用 0 或近似值顶替。
    """
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        try:
            return format(Decimal(str(raw)), "f")
        except (InvalidOperation, ValueError):
            return None
    if not isinstance(raw, str):
        return None
    text = raw.strip().translate(_STRIP_CHARS)
    if not text or not _NUMBER_PATTERN.match(text):
        return None
    try:
        Decimal(text)
    except InvalidOperation:
        return None
    return text


def _canonical_metric(name: object) -> str:
    key = str(name or "").strip()
    if not key:
        return ""
    return _METRIC_ALIASES.get(key, key.lower())


def _canonical_unit(unit: object, metric: str) -> str:
    key = str(unit or "").strip()
    if not key:
        return _UNIT_BY_METRIC.get(metric, "")
    return _UNIT_ALIASES.get(key, key.lower())


def _canonical_currency(currency: object) -> str | None:
    key = str(currency or "").strip()
    if not key:
        return None
    if key in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[key]
    upper = key.upper()
    return upper if _CURRENCY_PATTERN.match(upper) else None


def _canonical_kind(kind: object) -> str:
    key = str(kind or "").strip()
    if key in _KIND_ALIASES:
        return _KIND_ALIASES[key]
    lowered = key.lower()
    return lowered if lowered in _ALLOWED_KINDS else "conclusion"


def _normalize_metric(raw: object, index: int) -> tuple[DraftMetric | None, str | None]:
    """归一化单条指标；返回 (草稿, 丢弃原因)。"""
    if not isinstance(raw, dict):
        return None, f"metric[{index}]:not_an_object"
    name = _canonical_metric(raw.get("name"))
    if not name:
        return None, f"metric[{index}]:missing_name"
    value = normalize_value(raw.get("value"))
    if value is None:
        return None, f"metric[{index}]:invalid_value"
    unit = _canonical_unit(raw.get("unit"), name)
    currency = _canonical_currency(raw.get("currency"))
    if unit == "money" and currency is None:
        return None, f"metric[{index}]:money_without_currency"
    if unit != "money":
        currency = None
    label = raw.get("label")
    return (
        DraftMetric(
            name=name,
            label=str(label).strip()[:128] if label else None,
            value=value,
            unit=unit or None,
            currency=currency,
            evidence_id=str(raw["evidence_id"]).strip()
            if raw.get("evidence_id")
            else None,
        ),
        None,
    )


def _normalize_section(raw: object, index: int) -> tuple[DraftSection | None, str | None]:
    if not isinstance(raw, dict):
        return None, f"section[{index}]:not_an_object"
    text = str(raw.get("text") or "").strip()[:MAX_TEXT_CHARS]
    if not text:
        return None, f"section[{index}]:empty_text"
    refs = raw.get("evidence_ids")
    evidence_ids: list[str] = []
    if isinstance(refs, list):
        for ref in refs:
            if isinstance(ref, str) and ref.strip() and ref.strip() not in evidence_ids:
                evidence_ids.append(ref.strip())
    return (
        DraftSection(
            kind=_canonical_kind(raw.get("kind")),
            text=text,
            evidence_ids=evidence_ids[:MAX_EVIDENCE_REFS],
        ),
        None,
    )


def normalize_draft(
    payload: dict, *, query: str = ""
) -> tuple[ReportDraft, tuple[str, ...]]:
    """把模型输出的字典归一化为草稿，并返回被丢弃条目的原因列表。"""
    if not isinstance(payload, dict):
        return ReportDraft(query=query), ("payload:not_an_object",)

    reasons: list[str] = []
    metrics: list[DraftMetric] = []
    raw_metrics = payload.get("metrics")
    if isinstance(raw_metrics, list):
        for index, raw in enumerate(raw_metrics):
            metric, reason = _normalize_metric(raw, index)
            if metric is not None:
                metrics.append(metric)
            elif reason:
                reasons.append(reason)

    sections: list[DraftSection] = []
    raw_sections = payload.get("sections")
    if isinstance(raw_sections, list):
        for index, raw in enumerate(raw_sections):
            section, reason = _normalize_section(raw, index)
            if section is not None:
                sections.append(section)
            elif reason:
                reasons.append(reason)

    model_query = str(payload.get("query") or "").strip()[:MAX_QUERY_CHARS]
    conclusion = str(payload.get("conclusion") or "").strip()[:MAX_TEXT_CHARS]
    if not conclusion:
        # conclusion 缺失但模型写了 conclusion 段落时，用该段文本补位；
        # 这是模型自己的原文，不是服务端编造。
        conclusion = next(
            (
                section.text
                for section in sections
                if section.kind == "conclusion" and section.text
            ),
            "",
        )
    draft = ReportDraft(
        query=(query.strip()[:MAX_QUERY_CHARS] or model_query),
        status="complete",  # 占位：最终状态一律由服务端推导
        conclusion=conclusion,
        metrics=metrics,
        sections=sections,
    )
    return draft, tuple(reasons)


def parse_draft(text: str, *, query: str = "") -> ParseResult:
    """从模型回答中解析报告草稿；失败返回原因，不抛异常。
    它的流程：
      1. 先判断输入文本是否为空，空的话直接返回 `empty_text`；
      2. 组装多组候选：原文、去掉 markdown 代码围栏后的文本、从原文和去围栏文本中提取的平衡 JSON 片段；
      3. 候选去重，保证不重复解析同一个字符串；
      4. 统计以 `{` 开头的 JSON 片段数量，给上层判断是否发起模型修复重试；
      5. **倒序遍历候选**，优先尝试后面提取出来的片段；依次校验：能不能正常 load 成 JSON、顶层是不是字典、经过 `normalize_draft` 转换、并且报告至少包含 conclusion /sections/metrics 之一；
      6. 找到第一个合格的就返回带 draft 的成功结果；全部试完都不行，返回 `draft=None` 和最后一条错误。

      风险点有四个：

      - 倒序匹配，多个 JSON 时靠后的优先命中；
      - `candidates` 只统计 `{` 开头，就算解析失败计数也可能大于 0，触发重试；
      - JSON 语法合法不等于业务合法，还要做业务校验；
      - 只会保存最后一次的解析错误，前面候选的失败原因会被覆盖，不利于排查。
    """
    stripped_text = text.strip()
    if not stripped_text:
        return ParseResult(draft=None, candidates=0, error="empty_text")

    raw_candidates: list[str] = [stripped_text]
    unfenced = strip_fences(stripped_text)
    if unfenced and unfenced != stripped_text:
        raw_candidates.append(unfenced)
    raw_candidates.extend(extract_balanced_json(stripped_text))
    if unfenced and unfenced != stripped_text:
        raw_candidates.extend(extract_balanced_json(unfenced))

    seen: set[str] = set()
    ordered: list[str] = []
    for candidate in raw_candidates:
        candidate = candidate.strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            ordered.append(candidate)

    # candidates 只统计模型真正写出来的 JSON 片段，用于判断是否值得发起修复调用；
    # 纯叙述回答不应触发额外模型调用。
    json_fragments = sum(1 for candidate in ordered if candidate.startswith("{"))

    last_error: str | None = None
    for candidate in reversed(ordered):
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_error = f"json: {exc.msg} at pos {exc.pos}"
            continue
        if not isinstance(payload, dict):
            last_error = "json: top-level value is not an object"
            continue
        draft, reasons = normalize_draft(payload, query=query)
        if not (draft.conclusion or draft.sections or draft.metrics):
            last_error = "json: report has no conclusion, sections or metrics"
            continue
        return ParseResult(
            draft=draft,
            candidates=json_fragments,
            error=None,
            dropped=reasons,
        )

    return ParseResult(
        draft=None,
        candidates=json_fragments,
        error=last_error or "json: no report candidate",
    )


def draft_to_report(draft: ReportDraft) -> AnalysisReport | None:
    """无证据上下文时把草稿转成报告（历史兼容与降级路径）。

    没有证据包可核对，因此只做结构收敛：无引用的推断改写为限制段落，
    不把未经核验的推断当作事实输出。
    """
    if not draft.conclusion:
        return None
    metrics: list[ReportMetric] = []
    for metric in draft.metrics:
        try:
            metrics.append(
                ReportMetric(
                    name=metric.name,
                    label=metric.label,
                    value=metric.value,
                    unit=metric.unit,
                    currency=metric.currency,
                )
            )
        except ValidationError:
            continue
    sections: list[ReportSection] = []
    for section in draft.sections:
        if section.kind == "inference" and not section.evidence_ids:
            sections.append(
                ReportSection(
                    kind="limitation",
                    text=f"未关联可核验证据的推断：{section.text}"[:MAX_TEXT_CHARS],
                )
            )
            continue
        try:
            sections.append(
                ReportSection(
                    kind=section.kind,
                    text=section.text,
                    evidence_ids=tuple(section.evidence_ids),
                )
            )
        except ValidationError:
            continue
    status = (
        ReportStatus.partial
        if any(section.kind == "limitation" for section in sections)
        else ReportStatus.complete
    )
    if status != ReportStatus.complete and not any(
        section.kind == "limitation" for section in sections
    ):
        sections.append(ReportSection(kind="limitation", text="缺少可核验证据。"))
    try:
        return AnalysisReport(
            query=draft.query or "未提供问题",
            status=status,
            conclusion=draft.conclusion,
            metrics=tuple(metrics),
            sections=tuple(sections),
        )
    except ValidationError:
        logger.info("draft_to_report validation failed — degrading")
        return None


_REPAIR_SYSTEM_PROMPT = """你是报告格式修复器。用户会给出一次失败的经营分析报告输出和解析错误。
只输出一个修正后的 JSON 对象，不要解释、不要 markdown 围栏、不要新增数据。
规则：
- 保留原有结论与段落文本，只修正 JSON 结构、字段名和数值格式。
- 不得编造任何数字、证据 ID 或结论。
- 指标名只能是 total_revenue / total_units_sold / order_count / competitor_price。
- value 只写纯数字，不带货币符号、千分位或单位。
- 推断段落必须保留模型原本给出的 evidence_ids；没有就留空数组。"""


def build_repair_messages(
    original: str, error: str | None, *, query: str
) -> list:
    """构造一次修复调用的消息；只包含原始输出和错误摘要。"""
    detail = (error or "unknown")[:500]
    body = original.strip()[:8000]
    return [
        SystemMessage(content=_REPAIR_SYSTEM_PROMPT),
        HumanMessage(
            content=(
                f"用户问题：{query[:MAX_QUERY_CHARS]}\n\n"
                f"原始输出：\n{body}\n\n"
                f"解析错误：{detail}\n\n"
                "请只输出修正后的 JSON 对象。"
            )
        ),
    ]
