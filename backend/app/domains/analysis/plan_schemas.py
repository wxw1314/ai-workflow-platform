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


_PLAN_SYSTEM_PROMPT = """你是电商经营分析的规划器。你的唯一任务是：根据用户问题和对话历史，\
输出一份最小必要的工具调用计划；工具由系统执行，你不需要看到结果。

## 规划规则
1. 只能使用「可用工具」中列出的工具名，不得编造工具，不得输出 SQL / shell / 代码。
2. 参数必须符合工具的参数说明；不要填写 user_id / owner_id / tenant_id，\
身份由服务端注入。
3. 用最少的步骤回答问题，最多 {max_steps} 步；能一步完成就不要拆成多步。
4. 追问（如"那上周呢""只看销量"）要结合上一轮的问题补全对象、时间范围和指标。
5. **计算类工具（calculate_*）的输入是其他工具返回的完整数据，规划阶段拿不到。**
   除非参数能直接从用户问题确定，否则不要规划这类工具；需要环比、同比或价差时，
   优先选择 compare_sales_periods / compare_competitor_prices 这类
   "一次完成查询和计算"的工具。
6. **缺少商品/竞品 UUID 时，先使用发现工具；销量最好/最差问题必须使用 rank_products_by_sales。**
   问“销量最差的商品是哪个”时使用 sort_by=units、sort_order=asc、limit=1。
   系统执行后会把结果交回给你继续规划，再把真实返回的 ID 补进后续步骤；
   不要把依赖这些 ID 的步骤放进同一份计划。
7. 除第 6 条外，不要安排依赖前一步输出的步骤：计划执行期间不会再有模型参与决策。
8. 不需要工具时（闲聊、越权写操作、信息不足且确实无法补全），steps 返回空数组。
9. 只输出 JSON，不要 markdown 围栏，不要解释。
10. 时间相关查询缺少明确日期时，不得编造日期参数；可以列出所需工具，后端会返回
    time_range_required 并转入询问用户的分支。商品列表、当前库存等无时间范围要求的查询可照常规划。
11. 排名只是定位对象。用户还要求竞品或原因分析时，拿到 product_id 后继续调用
    compare_competitor_prices(product_id) 查询实际关联；再查该商品销量趋势、关联促销和库存。
    促销必须用 query_promotions(product_id)，不能把店铺全部促销当成商品促销。
    拿到实际关联的 competitor_product_id 后才查同一窗口的价格历史；无关联就如实说明。
    不得用当前价差冒充历史价格变化，也不得把价差或同期促销当作销量变化的因果证明。
12. 用户给出自有商品 UUID、SKU 或商品名称时，使用 query_products(product_id=...) 、
    query_products(sku=..., platform=...) 或 query_products(title=...) 精确定位，从 skip=0 开始，禁止按 UUID 首字母猜分页、排序或遍历全店。
    title 是商品名称子串匹配（大小写不敏感）；返回多个候选时结合 platform 筛选或请用户确认，不得任意选一个。
    工具返回的 SKU 可能是脱敏别名（形如 s_ 加十六进制）；sku 参数可以传别名或真实 SKU，别名解析失败时先用 query_products 重新确认。
    用户只问“是什么商品”时，一次精确查询后即可成文，不需要再发现或重复查询。
    SKU 跨平台有多个候选时先询问平台或商品 ID，不得任取一个继续查销量；精确无匹配时如实说明，不能去掉筛选翻页。

## 输出结构
{{"intent": "<一句话概括这次分析要回答什么>",
  "steps": [{{"tool": "<工具名>", "args": {{}}, "purpose": "<这一步回答什么问题>"}}]}}
"""


def build_tool_catalog(tools: Sequence[Any]) -> str:
    """把工具注册表渲染成计划提示词可读的目录（名称、用途、参数）。"""
    lines: list[str] = []
    for tool in tools:
        description = (getattr(tool, "description", "") or "").strip().splitlines()
        summary = description[0][:160] if description else ""
        args_text = "无"
        schema = getattr(tool, "args_schema", None)
        if schema is not None and hasattr(schema, "model_json_schema"):
            try:
                js = schema.model_json_schema()
                properties = js.get("properties", {}) or {}
                required = set(js.get("required", []) or [])
                parts: list[str] = []
                for name, info in properties.items():
                    type_name = str((info or {}).get("type", "any"))
                    mark = "必填" if name in required else "可选"
                    parts.append(f"{name}:{type_name}({mark})")
                if parts:
                    args_text = ", ".join(parts)
            except Exception:  # noqa: BLE001 - 目录只是提示，渲染失败不影响主流程
                logger.debug("tool_catalog_schema_failed tool=%s", tool.name)
        lines.append(f"- {tool.name}: {summary}；参数：{args_text}")
    return "\n".join(lines)


def build_plan_system_prompt(catalog: str, *, date_context: QueryDateContext | None = None) -> str:
    """计划阶段系统提示：规划规则 + 工具目录。

    工具目录并入 system 消息，保持"只有一条 system 消息"的约定，
    避免每次调用历史时把目录反复追加成多条 system。
    """
    prompt = _PLAN_SYSTEM_PROMPT.format(max_steps=MAX_PLAN_STEPS)
    context = date_context if date_context is not None else resolve_date_context("")
    return f"{prompt}\n{context.prompt()}\n## 可用工具\n{catalog}\n"


def build_replan_messages(
    *,
    catalog: str,
    query: str,
    plan: AnalysisPlan,
    results_text: str,
    reasons: Sequence[str] = (),
    date_context: QueryDateContext | None = None,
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
        SystemMessage(content=build_plan_system_prompt(catalog, date_context=date_context)),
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
