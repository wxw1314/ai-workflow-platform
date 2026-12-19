"""计划执行模式（plan-and-execute）的计划结构、校验与提示词构造。

设计目标（与 ReAct 模式对照）：

- ReAct：每次工具调用前都要问一次模型，工具结果会在后续每一轮里重复进入
  上下文，调用次数越多，输入 token 越接近平方增长。
- 计划执行：先让模型一次性给出"要调哪些工具、用什么参数、这一步回答什么"，
  工具由代码顺序执行，最后再让模型基于压缩后的结果写报告。模型调用次数从
  简单查询只需计划和成文两次模型调用；发现对象或排名后诊断允许有界续查。

这里只放**纯函数**：解析、校验、提示词、结果压缩、重规划判定。
图结构和模型调用在 analysis_agent_service.py，便于单独测试。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domains.analysis.date_context import (
    QueryDateContext,
    TimeRangeRequired,
    resolve_date_context,
)
from app.domains.analysis.report_parsing import extract_balanced_json, strip_fences

logger = logging.getLogger(__name__)

# 计划最多包含的步骤数。过多说明用户问题本身需要拆分成多次分析，
# 或者模型在凑步骤；两种情况都应该先收敛范围。
MAX_PLAN_STEPS = 6

# 允许触发重规划的工具错误码：这些通常是模型填错参数，换个写法就能成功。
# database_unavailable / internal_error 重规划没有意义，直接按现有结果成文。
REPLAN_ERROR_CODES = frozenset({"invalid_argument", "invalid_range"})

# 发现类工具：用户没给商品/竞品 UUID 时，第一步只能先查出候选对象。
# 这类工具执行成功后仍需要一轮规划，把拿到的 ID 补进后续步骤。
DISCOVERY_TOOLS = frozenset({"query_products", "query_competitors"})

# 单个工具结果进入成文提示词时的字符上限，避免一次分析把整页数据塞进去。
# 双期对比类工具（compare_sales_periods）单个结果就有两个完整周期，
# 800 字符会在 current_period 中途截断，导致模型看不到本期数据。
STEP_RESULT_MAX_CHARS = 2000
STEP_RESULTS_TOTAL_CHARS = 12000

# 历史对话压缩后进入计划/成文提示词的条数与单条字符上限。
HISTORY_MAX_MESSAGES = 6
HISTORY_MAX_CHARS = 300


class PlanStep(BaseModel):
    """计划中的一步：调用哪个工具、传什么参数、这一步回答什么问题。"""

    model_config = ConfigDict(extra="ignore")

    tool: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    # 给最终报告用的说明：这一段数据在回答什么问题。
    purpose: str = ""


class AnalysisPlan(BaseModel):
    """一次分析的完整计划。"""

    model_config = ConfigDict(extra="ignore")

    intent: str = ""
    steps: list[PlanStep] = Field(default_factory=list)


@dataclass(frozen=True)
class PlanParseResult:
    """计划解析结果；plan 为 None 时 error 说明原因。"""

    plan: AnalysisPlan | None
    error: str | None = None
    candidates: int = 0


@dataclass(frozen=True)
class PlanCheck:
    """工具执行后的确定性检查结果。"""

    needs_replan: bool
    reasons: list[str] = field(default_factory=list)
    checked: int = 0


# ---------------------------------------------------------------------------
# 解析与校验
# ---------------------------------------------------------------------------


def parse_plan(text: str) -> PlanParseResult:
    """把模型输出解析成 AnalysisPlan。

    与报告解析同样的宽容策略：去围栏、从文本中找 JSON 片段、逐段尝试。
    结构化输出失败时（网关不支持 json_schema）走这里兜底。
    """
    if not text or not text.strip():
        return PlanParseResult(None, "empty output")

    cleaned = strip_fences(text)
    fragments = extract_balanced_json(cleaned)
    if not fragments:
        # 有的模型会直接输出整段 JSON；extract_balanced_json 只认 '{' 开头，
        # 这里再给一次整体解析的机会。
        fragments = [cleaned]

    errors: list[str] = []
    for fragment in fragments:
        try:
            raw = json.loads(fragment)
        except json.JSONDecodeError as exc:
            errors.append(f"json: {exc}")
            continue
        if not isinstance(raw, dict):
            errors.append("plan is not a json object")
            continue
        try:
            return PlanParseResult(
                AnalysisPlan.model_validate(raw), candidates=len(fragments)
            )
        except ValidationError as exc:
            errors.append(f"schema: {exc.errors()[:2]}")

    return PlanParseResult(
        None,
        "; ".join(errors) or "no json object found",
        candidates=len(fragments),
    )


def _describe_validation_error(exc: Exception) -> str:
    """把 pydantic 校验错误压成一行，供重规划提示使用。

    只取第一个字段错误：模型一次改一个点比看完整错误栈更容易修正。
    """
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            first = errors()[0]
            location = ".".join(str(part) for part in first.get("loc", []))
            message = str(first.get("msg", "")).split(" [type=")[0]
            return f"{location}: {message}"[:120]
        except Exception:  # noqa: BLE001 - 提示文本失败不影响主流程
            pass
    return type(exc).__name__


def validate_plan(
    plan: AnalysisPlan,
    *,
    tools_by_name: dict[str, Any],
    max_steps: int = MAX_PLAN_STEPS,
    date_context: QueryDateContext | None = None,
) -> tuple[AnalysisPlan, list[str]]:
    """执行前校验计划，返回（可执行计划, 被丢弃原因）。

    四类问题直接在服务端拦掉，不传给工具：
    1. 工具名不在注册表里（模型编造）；
    2. 参数里带身份字段（身份只能来自服务端上下文）；
    3. 参数不符合工具 args_schema；
    4. 重复步骤（同工具同参数）与超出步数上限。

    丢弃而不是整份作废：一条坏步骤不应该让整次分析失败。
    """
    reasons: list[str] = []
    kept: list[PlanStep] = []
    seen: set[tuple[str, str]] = set()

    for step in plan.steps:
        if len(kept) >= max_steps:
            reasons.append("plan_step_limit")
            break

        tool_name = (step.tool or "").strip()
        tool = tools_by_name.get(tool_name)
        if tool is None:
            reasons.append(f"unknown_tool:{tool_name or '<empty>'}")
            continue

        args = dict(step.args or {})
        identity_fields = {"user_id", "owner_id", "tenant_id"} & set(args)
        if identity_fields:
            reasons.append(f"identity_argument:{tool_name}:{sorted(identity_fields)}")
            continue

        needs_time = False
        if date_context is not None:
            try:
                # 执行前由后端锁定用户日期，避免模型猜年份或在重规划时扩大窗口。
                args = date_context.normalize_args(tool_name, args)
            except TimeRangeRequired:
                # 交给执行边界返回结构化澄清结果，不让模型通过重规划编造日期。
                needs_time = True
            except ValueError:
                reasons.append(f"invalid_date_context:{tool_name}")
                continue

        schema = getattr(tool, "args_schema", None)
        if not needs_time and schema is not None and hasattr(schema, "model_validate"):
            try:
                schema.model_validate(args)
            except Exception as exc:  # noqa: BLE001 - 校验失败只丢弃该步骤
                # 把第一个字段错误带给模型，重规划时才知道该改哪里。
                reasons.append(
                    f"invalid_args:{tool_name}:{_describe_validation_error(exc)}"
                )
                continue

        key = (tool_name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key in seen:
            reasons.append(f"duplicate_step:{tool_name}")
            continue
        seen.add(key)
        kept.append(PlanStep(tool=tool_name, args=args, purpose=step.purpose))

    if reasons:
        logger.info("plan_validation_dropped reasons=%s", ",".join(reasons))
    return AnalysisPlan(intent=plan.intent, steps=kept), reasons


def plan_to_ai_message(plan: AnalysisPlan) -> AIMessage:
    """把计划转成一条带 tool_calls 的 AIMessage。

    这样做有两个好处：
    1. 直接复用 LangGraph 的 ToolNode 和现有 SSE 的 tool_start/tool_end 事件；
    2. 工具结果仍然是成对的 ToolMessage，历史裁剪和多轮断言不用改。
    """
    suffix = uuid4().hex[:8]
    return AIMessage(
        content="",
        tool_calls=[
            {
                "id": f"plan_{suffix}_{index}",
                "name": step.tool,
                "args": step.args,
                "type": "tool_call",
            }
            for index, step in enumerate(plan.steps)
        ],
    )


# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------


_PLAN_SYSTEM_PROMPT = """你是电商经营分析规划器。根据用户问题和对话历史，只输出一份最小必要的工具调用计划（JSON），工具由系统执行。

## 规划规则
1. 只能用「可用工具」中的工具名，不编造工具、SQL 或代码；最多 {max_steps} 步，能一步完成就不拆。
2. 参数遵守工具说明，不填任何用户身份/租户字段（由服务端通过 tenant_id 等上下文注入）。
3. 追问（如"那上周呢"）结合上一轮补全对象、时间范围与指标；时间不明确时不编造日期，后端会返回 time_range_required。
4. 计算工具（calculate_*）的输入是其他工具结果，规划阶段拿不到；需环比、同比或价差时优先用 compare_sales_periods、compare_competitor_prices 等一次完成查询与计算的工具。
5. 缺商品/竞品 UUID 时先用发现工具 query_products / query_competitors；销量最好/最差用 rank_products_by_sales（最差：sort_by=units、sort_order=asc、limit=1），拿到 ID 后再续规划，不要把依赖前一步结果的步骤放进同一份计划。
6. 排名后需竞品或原因分析时先 compare_competitor_prices(product_id) 确认关联；促销用 query_promotions(product_id)；无关联或空结果如实说明，不得编造。
7. 用户给出 UUID/SKU/名称时用 query_products 精确定位，从 skip=0 开始，不猜分页或遍历全店；多候选先确认平台或请用户选择。
8. 不需要工具时（闲聊、越权写操作、信息不足）steps 返回空数组。

## 输出结构
{{"intent": "<一句话概括分析目标>",
  "steps": [{{"tool": "<工具名>", "args": {{}}, "purpose": "<这一步回答什么>"}}]}}
"""


def build_tool_catalog(tools: Sequence[Any]) -> str:
    """把工具注册表渲染成计划提示词可读的目录（名称 + 一行用途）。"""
    lines: list[str] = []
    for tool in tools:
        description = (getattr(tool, "description", "") or "").strip().splitlines()
        summary = description[0][:120] if description else ""
        lines.append(f"- {tool.name}: {summary}")
    return "\n".join(lines)


def build_session_target_block(
    *,
    target_kind: str,
    target_id: Any,
    target_name: str | None,
    available: bool,
) -> str:
    """会话绑定对象的提示片段，计划与 ReAct 模式共用。"""
    kind_label = "自有商品" if target_kind == "product" else "竞品商品"
    name = target_name or "未命名对象"
    lines = [
        "## 会话绑定对象",
        f"本会话固定分析单个对象：{name}（类型：{kind_label}，ID：{target_id}）。",
        "只允许查询该对象的数据；用户要求分析其他商品/竞品或全店排名、列表类问题时，",
        "停止并提示用户新建一个不绑定对象的会话。不要编造该对象以外的数据。",
    ]
    if not available:
        lines.append(
            "该对象已被删除或不再可用；请提示用户新建会话重新选择对象，不要改用其他对象代替。"
        )
    return "\n".join(lines)


def build_plan_system_prompt(
    catalog: str,
    *,
    date_context: QueryDateContext | None = None,
    target_block: str | None = None,
) -> str:
    """计划阶段系统提示：静态规则 → 会话绑定对象 → 日期上下文 → 工具目录。

    工具目录并入 system 消息，保持"只有一条 system 消息"的约定，
    避免每次调用历史时把目录反复追加成多条 system。
    """
    prompt = _PLAN_SYSTEM_PROMPT.format(max_steps=MAX_PLAN_STEPS)
    context = date_context if date_context is not None else resolve_date_context("")
    sections = [prompt]
    if target_block:
        sections.append(target_block)
    sections.append(context.prompt())
    sections.append(f"## 可用工具\n{catalog}")
    return "\n".join(sections) + "\n"


def build_replan_messages(
    *,
    catalog: str,
    query: str,
    plan: AnalysisPlan,
    results_text: str,
    reasons: Sequence[str] = (),
    date_context: QueryDateContext | None = None,
    target_block: str | None = None,
) -> list[BaseMessage]:
    """重规划提示：告诉模型上一次计划、执行结果和重规划原因。"""
    plan_text = "\n".join(
        f"{index + 1}. {step.tool}（{step.purpose or '未说明'}）参数={json.dumps(step.args, ensure_ascii=False)}"
        for index, step in enumerate(plan.steps)
    ) or "（空）"
    problem = ""
    if reasons:
        problem = "\n## 上次计划的问题\n" + "\n".join(f"- {reason}" for reason in reasons)
    human = f"""## 用户问题
{query}

## 上一次计划
{plan_text}

## 执行结果
{results_text or '（无结果）'}{problem}

## 要求
请根据已执行结果和未完成目标，输出接下来需要执行的计划；参数错误时修正参数：
可以修正错误参数或换一个工具，但必须保留用户指定的时间范围，
不得因为结果为空而扩大到30天、改换年份或放宽用户明确指定的条件。
但不要重复已经成功拿到数据的步骤。仍然只输出 JSON。"""
    return [
        SystemMessage(
            content=build_plan_system_prompt(
                catalog, date_context=date_context, target_block=target_block
            )
        ),
        HumanMessage(content=human),
    ]


def build_synthesize_messages(
    *,
    system_prompt: str,
    query: str,
    history: str,
    plan: AnalysisPlan,
    tool_messages: Sequence[ToolMessage],
) -> list[BaseMessage]:
    """成文提示：问题 + 历史摘要 + 计划 + 压缩后的工具结果。

    注意这里**不传完整 messages**。ReAct 模式把历史、工具结果原样带给模型，
    是 token 增长的主要来源；成文阶段只带必要信息。
    """
    plan_text = "\n".join(
        f"{index + 1}. {step.tool}：{step.purpose or '未说明'}"
        for index, step in enumerate(plan.steps)
    ) or "（本次没有调用工具）"
    results_text = format_step_results(tool_messages, plan)
    parts = [
        f"## 用户问题\n{query}",
        f"## 本轮计划\n{plan_text}",
        f"## 工具结果\n{results_text or '（没有工具结果）'}",
    ]
    if history:
        parts.append(f"## 历史对话摘要\n{history}")
    parts.append(
        "工具已经执行完毕，不要调用工具。请严格按输出格式生成最终报告 JSON，"
        "指标只能使用工具结果里的原始值，evidence_id 只能从工具结果的 evidence_ids 里复制。"
    )
    return [
        SystemMessage(content=system_prompt),
        HumanMessage(content="\n\n".join(parts)),
    ]


# ---------------------------------------------------------------------------
# 工具结果压缩与执行检查
# ---------------------------------------------------------------------------


def _message_text(message: Any) -> str:
    """取出消息文本（兼容 OpenAI 的 content 分片结构）。"""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content)


def trailing_tool_messages(messages: Sequence[BaseMessage]) -> list[ToolMessage]:
    """取最近一批工具结果（从尾部向前直到遇到非 ToolMessage）。

    一次计划执行的所有 ToolMessage 是连续追加的，因此尾部连续段就是
    本轮计划的结果，不会混入之前轮次的数据。
    """
    trailing: list[ToolMessage] = []
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            trailing.append(message)
        else:
            break
    trailing.reverse()
    return trailing


def _parse_payload(message: ToolMessage) -> dict[str, Any] | None:
    text = _message_text(message)
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _is_empty_payload(payload: dict[str, Any]) -> bool:
    """判断工具结果是否为"空"（查询成功但没有数据）。"""
    if payload.get("ok") is False:
        return False
    if payload.get("is_empty") is True:
        return True
    data = payload.get("data")
    return data in (None, [], {})


def format_step_results(
    tool_messages: Sequence[ToolMessage],
    plan: AnalysisPlan,
    *,
    max_chars: int = STEP_RESULT_MAX_CHARS,
    total_chars: int = STEP_RESULTS_TOTAL_CHARS,
) -> str:
    """把工具结果压缩成成文提示词里的证据段落。

    截断按"每条上限 + 总量上限"双重控制；截断只影响模型看到的展示副本，
    证据 ID 已在服务端按业务范围确定，不受截断影响。
    """
    blocks: list[str] = []
    budget = total_chars
    for index, message in enumerate(tool_messages):
        step = plan.steps[index] if index < len(plan.steps) else None
        tool_name = getattr(message, "name", None) or (
            step.tool if step else "unknown_tool"
        )
        header = f"### 步骤 {index + 1}：{tool_name}"
        if step and step.purpose:
            header += f"（目的：{step.purpose}）"

        payload = _parse_payload(message)
        evidence_ids: list[str] = []
        if payload is not None:
            evidence_ids = [
                str(item) for item in (payload.get("evidence_ids") or [])
            ]
            # 证据 ID 单独前置展示，再从正文里去掉：即使正文被截断，
            # 模型仍然能逐字复制证据 ID，不会因为截断丢掉整份证据。
            body = {key: value for key, value in payload.items() if key != "evidence_ids"}
            text = json.dumps(body, ensure_ascii=False)
        else:
            text = _message_text(message)
        if len(text) > max_chars:
            text = text[:max_chars] + "…（已截断）"

        lines = [header]
        if evidence_ids:
            lines.append(f"证据 ID：{json.dumps(evidence_ids, ensure_ascii=False)}")
        lines.append(text)
        block = "\n".join(lines)
        if budget - len(block) < 0:
            blocks.append("### 其余步骤结果因长度上限省略")
            break
        budget -= len(block)
        blocks.append(block)
    return "\n\n".join(blocks)


def inspect_plan_results(
    messages: Sequence[BaseMessage],
    *,
    plan: AnalysisPlan | None = None,
    skip_empty_tools: frozenset[str] = frozenset(),
    discovery_tools: frozenset[str] = DISCOVERY_TOOLS,
    continue_discovery: bool = True,
) -> PlanCheck:
    """执行后的确定性检查：是否需要重规划。

    规则（宁可不成文也不要盲目重试）：
    - 参数类错误（invalid_argument / invalid_range）→ 可以重规划一次；
    - 所有成功结果都为空 → 可能是时间范围或筛选条件过窄，重规划一次；
    - 数据库不可用、内部错误 → 不重规划，按现有结果成文并标注限制。
    - 发现类工具（query_products / query_competitors）成功返回后 → 需要第二轮规划，
      把拿到的商品/竞品 ID 补进后续步骤；发现结果为空则不重规划。

    skip_empty_tools 用于知识库检索这类"无命中是合法结果"的工具：
    检索不到文档不代表参数错了，重规划只会浪费一次模型调用，
    应该直接把"无命中"写进限制说明。
    continue_discovery=False 用于精确详情已足够回答，或 SKU 候选有歧义需用户确认；
    仅停止发现续查，不影响参数错误检查和空结果处理。
    """
    trailing = trailing_tool_messages(messages)
    if not trailing:
        return PlanCheck(needs_replan=False, reasons=[], checked=0)

    reasons: list[str] = []
    all_ok_empty = True
    empty_tools: list[str] = []
    for message in trailing:
        payload = _parse_payload(message)
        tool_name = (
            getattr(message, "name", None)
            or (payload or {}).get("tool")
            or "unknown_tool"
        )
        if payload is None:
            all_ok_empty = False
            continue
        if payload.get("ok") is False:
            code = str(payload.get("code") or "")
            if code in REPLAN_ERROR_CODES:
                reasons.append(f"{code}:{tool_name}")
            all_ok_empty = False
            continue
        if _is_empty_payload(payload):
            empty_tools.append(str(tool_name))
        else:
            all_ok_empty = False

    if not reasons and all_ok_empty:
        # 知识库无命中、或发现不到任何商品/竞品：没有可继续的输入，不重规划。
        if empty_tools and all(
            tool in skip_empty_tools or tool in discovery_tools
            for tool in empty_tools
        ):
            return PlanCheck(
                needs_replan=False,
                reasons=["empty_result_expected"],
                checked=len(trailing),
            )
        reasons.append("empty_result")

    # 发现步骤成功返回了候选对象 → 必须再规划一轮，否则后续步骤拿不到 ID。
    if (
        not reasons
        and plan is not None
        and plan.steps
        and discovery_tools
        and continue_discovery
        and all(step.tool in discovery_tools for step in plan.steps)
        and not all_ok_empty
    ):
        reasons.append("discovery_round")

    return PlanCheck(
        needs_replan=bool(reasons), reasons=reasons, checked=len(trailing)
    )


def compact_history(
    messages: Sequence[BaseMessage],
    *,
    current_query: str,
    max_messages: int = HISTORY_MAX_MESSAGES,
    max_chars: int = HISTORY_MAX_CHARS,
) -> str:
    """把历史对话压成短文本，供计划/成文使用。

    只保留 human / ai 的文本内容，跳过工具结果和空消息；当前轮问题
    单独放在提示词里，不在这里重复。
    """
    items: list[str] = []
    skipped_current = False
    for message in reversed(messages):
        if isinstance(message, (SystemMessage, ToolMessage)):
            continue
        text = _message_text(message).strip()
        if not text:
            continue
        if (
            not skipped_current
            and isinstance(message, HumanMessage)
            and text == current_query
        ):
            skipped_current = True
            continue
        role = "用户" if isinstance(message, HumanMessage) else "助手"
        items.append(f"{role}：{text[:max_chars]}")
        if len(items) >= max_messages:
            break
    items.reverse()
    return "\n".join(items)
