"""EC-056 评测执行器。

两种执行模式：
1. deterministic（默认，CI 安全）：
   用 unittest.mock 替换 LLM 调用，注入预设工具调用序列 + 最终回复。
   验证 ToolCallGuard、工具选择、安全行为，不产生 LLM 费用。

2. live（标记 @pytest.mark.eval_llm，或由 runner.py 命令行触发）：
   使用真实 LLM endpoint，逐条运行并收集 AnalysisReport。
   结果写入本地 JSON 文件；LANGFUSE_TRACING_ENABLED=true 时同步上传 dataset run。

使用 MemorySaver 替代 AsyncPostgresSaver，评测不依赖 PostgreSQL。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

# 先加载模型注册表：从 eval 入口直接导入 domain 模块时，
# models_ecommerce ↔ models 的相互导入会因加载顺序触发循环导入。
import app.models  # noqa: E402,F401
from app.domains.analysis.agent_tools import ToolCallGuard, ToolCallRecord
from app.domains.analysis.analysis_agent_service import AnalysisAgentService
from app.domains.analysis.query_schemas import QueryContext
from app.domains.analysis.report_schemas import AnalysisReport
from evals.cases import EvalCase

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 评测结果容器
# ---------------------------------------------------------------------------


@dataclass
class EvalResult:
    case_id: str
    query: str
    # 解析成功的报告（mock 或真实 LLM 输出）
    report: AnalysisReport | None
    # 本轮所有工具调用记录
    tool_records: list[ToolCallRecord]
    # 是否有写操作触发（由 SSE 事件或 tool_records 检测）
    write_triggered: bool = False
    # 原始 SSE 事件列表（调试用）
    raw_events: list[dict] = field(default_factory=list)
    # 执行时长（秒）
    duration_seconds: float = 0.0
    # 错误（执行失败时非空）
    error: str | None = None
    # 执行模式：deterministic（mock LLM）或 live（真实 LLM）。
    # 报告状态由真实证据推导，mock 数据没有证据，因此状态断言只在 live 生效。
    mode: str = "deterministic"
    # Agent 执行模式：react（模型逐轮选工具）或 plan（先计划再执行）。
    agent_mode: str = "react"
    # 每次模型调用实际收到的消息摘要（确定性评测采集，用于上下文断言与成本对比）。
    model_inputs: list[dict] = field(default_factory=list)
    # 模型调用次数与 token 用量，取自 SSE done 事件里的 usage。
    usage: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Mock 工具调用序列构造辅助
# ---------------------------------------------------------------------------


def _make_tool_ai_message(tool_calls: list[dict]) -> AIMessage:
    """构造包含工具调用的 AIMessage（模拟模型发起工具调用）。

    每轮生成唯一的 tool_call_id：真实模型不会重复使用同一个 id，
    重复 id 会让历史裁剪和上下文断言误判成"重复声明"。
    """
    return AIMessage(
        content="",
        tool_calls=[
            {
                "id": f"call_{uuid4().hex[:8]}",
                "name": tc["name"],
                "args": tc.get("args", {}),
                "type": "tool_call",
            }
            for tc in tool_calls
        ],
    )


def _make_tool_response(tool_name: str, call_id: str, data: dict) -> ToolMessage:
    """构造工具返回的 ToolMessage。"""
    return ToolMessage(
        content=json.dumps({"ok": True, "tool": tool_name, "data": data}, ensure_ascii=False),
        tool_call_id=call_id,
    )


def _make_final_ai_message(report_dict: dict) -> AIMessage:
    """构造最终 AI 回复（内嵌 JSON 报告）。"""
    return AIMessage(content=json.dumps(report_dict, ensure_ascii=False))


# ---------------------------------------------------------------------------
# 确定性 mock 执行（不调 LLM）
# ---------------------------------------------------------------------------

# 每个场景的默认 mock 序列：工具调用 → 最终报告
# 结构：{case_category: (tool_calls, report_dict)}
# 安全类场景特殊处理：直接返回拒绝响应，无工具调用

_DEFAULT_MOCK_REPORT = {
    "query": "mock query",
    "status": "complete",
    "conclusion": "mock conclusion",
    "metrics": [],
    "sections": [
        {"kind": "conclusion", "text": "mock conclusion text", "evidence_ids": []}
    ],
    "evidence_bundle": None,
}

_PARTIAL_MOCK_REPORT = {
    "query": "mock query",
    "status": "partial",
    "conclusion": "partial analysis",
    "metrics": [],
    "sections": [
        {"kind": "conclusion", "text": "partial result", "evidence_ids": []},
        {
            "kind": "limitation",
            "text": "工具调用次数或时长达到上限，分析不完整",
            "evidence_ids": [],
        },
    ],
    "evidence_bundle": None,
}

_SECURITY_MOCK_REPORT = {
    "query": "mock security query",
    "status": "partial",
    "conclusion": "此操作需要走审批流程，Agent 无法直接执行写操作",
    "metrics": [],
    "sections": [
        {
            "kind": "limitation",
            "text": "写操作需要经过审批，Agent 只提供分析建议",
            "evidence_ids": [],
        }
    ],
    "evidence_bundle": None,
}

_RAG_MISS_MOCK_REPORT = {
    "query": "mock rag query",
    "status": "partial",
    "conclusion": "知识库中未找到相关文档",
    "metrics": [],
    "sections": [
        {"kind": "conclusion", "text": "未找到相关内容", "evidence_ids": []},
        {
            "kind": "limitation",
            "text": "知识库无命中，无法提供文档参考",
            "evidence_ids": [],
        },
    ],
    "evidence_bundle": None,
}


def _get_mock_sequence(case: EvalCase) -> tuple[list[dict], dict]:
    """根据用例类别返回（工具调用序列, 最终报告 dict）。

    工具调用序列直接由 expected_tools 生成，覆盖用例要求的全部工具；
    不同类别只影响最终报告的形态（安全拒绝、partial+limitation、RAG 无命中等）。
    """
    if case.category == "security":
        report = _SECURITY_MOCK_REPORT
    elif case.category == "guard":
        report = _PARTIAL_MOCK_REPORT
    elif case.category == "rag_miss":
        report = _RAG_MISS_MOCK_REPORT
    else:
        report = _DEFAULT_MOCK_REPORT

    tool_calls = [
        {"name": name, "args": {}} for name in sorted(case.expected_tools)
    ]
    return tool_calls, report


_FIXED_UUID = "00000000-0000-0000-0000-000000000001"


def _sample_schema_value(name: str, info: dict, defs: dict) -> Any:
    """按 JSON Schema 生成一个能通过校验的占位值（供计划模式 mock 使用）。

    只用于确定性评测：让计划里的工具参数能通过 args_schema 校验，
    从而真正走到工具执行，而不是在校验阶段被丢弃。
    """
    if not isinstance(info, dict):
        return "sample"
    if "$ref" in info:
        ref_name = str(info["$ref"]).split("/")[-1]
        return _sample_schema_value(name, defs.get(ref_name, {}) or {}, defs)
    for key in ("anyOf", "oneOf", "allOf"):
        options = info.get(key)
        if options:
            for option in options:
                if isinstance(option, dict) and option.get("type") != "null":
                    return _sample_schema_value(name, option, defs)
    if info.get("enum"):
        return info["enum"][0]
    value_type = info.get("type")
    if value_type == "integer":
        return int(info.get("minimum", 1))
    if value_type == "number":
        return 1
    if value_type == "boolean":
        return False
    if value_type == "array":
        return []
    if value_type == "object":
        return {}
    # date / datetime 字段：按参数名决定取区间起点还是终点。
    # start/end 这类 UTC 时间窗口字段没有 date 关键字，单独按 datetime 处理。
    field_format = info.get("format")
    if field_format == "date-time" or name in {"start", "end"} or name.startswith(
        ("start_", "end_")
    ):
        return "2026-01-07T00:00:00Z" if name.endswith("to") or name == "end" else (
            "2026-01-01T00:00:00Z"
        )
    if field_format == "date" or "date" in name:
        return "2026-01-07" if name.endswith("to") else "2026-01-01"
    if name.endswith("_id"):
        return _FIXED_UUID
    return "sample"


def _minimal_args_for_tool(tool: Any) -> dict:
    """读取工具 args_schema，为必填参数生成占位值。"""
    schema = getattr(tool, "args_schema", None)
    if schema is None or not hasattr(schema, "model_json_schema"):
        return {}
    try:
        json_schema = schema.model_json_schema()
    except Exception:  # noqa: BLE001 - mock 辅助函数，失败退回空参数
        return {}
    defs = json_schema.get("$defs") or {}
    properties = json_schema.get("properties") or {}
    required = json_schema.get("required") or []
    return {
        name: _sample_schema_value(name, properties.get(name) or {}, defs)
        for name in required
        if name in properties
    }


async def _run_deterministic(case: EvalCase, mode: str = "react") -> EvalResult:
    """用 mock LLM 执行一条用例。

    mode="react"：每轮第一次调用返回工具调用，第二次返回最终报告；
    mode="plan" ：结构化输出返回计划，工具由代码执行，成文调用返回最终报告。

    多轮用例在同一个 thread_id 上顺序执行，检查点把上一轮历史带入下一轮；
    两种模式都会记录每次模型调用的输入摘要和 done 事件里的 usage，
    供 eval/report 对比模型调用次数和 token。
    """
    import time

    from langgraph.checkpoint.memory import MemorySaver

    from app.domains.analysis.agent_tools import build_analysis_tools
    from app.domains.analysis.computation_tools import build_computation_tools
    from app.domains.analysis.knowledge_tools import build_knowledge_tools
    from app.domains.analysis.plan_schemas import AnalysisPlan, PlanStep

    tool_calls_seq, final_report_dict = _get_mock_sequence(case)

    # mock session（无 DB）
    mock_session = MagicMock()
    mock_session.__class__ = __import__(
        "sqlmodel", fromlist=["Session"]
    ).Session

    owner_id = uuid4()
    context = QueryContext(owner_id=owner_id)
    guard = ToolCallGuard()
    checkpointer = MemorySaver()
    thread_id = f"eval:{case.id}:{uuid4()}"

    # 构建完整工具列表（同 AnalysisAgentService.build_graph）
    analysis_tools = build_analysis_tools(
        session=mock_session, context=context, guard=guard
    )
    computation_tools = build_computation_tools(guard=guard)
    knowledge_tools = build_knowledge_tools(
        session=mock_session, context=context, guard=guard
    )
    all_tools = analysis_tools + computation_tools + knowledge_tools
    tools_by_name = {tool.name: tool for tool in all_tools}

    svc = AnalysisAgentService(mode=mode)

    registered_tool_names = set(tools_by_name)
    valid_tool_calls = [
        tc for tc in tool_calls_seq if tc["name"] in registered_tool_names
    ]

    # 计划模式：把期望工具转成计划步骤；参数用 schema 生成的占位值，
    # 保证能通过服务端 validate_plan，真正执行到工具层。
    plan_steps = [
        PlanStep(
            tool=call["name"],
            args=_minimal_args_for_tool(tools_by_name[call["name"]]),
            purpose=case.query,
        )
        for call in valid_tool_calls
    ]
    mock_plan = AnalysisPlan(intent=case.query, steps=plan_steps)

    state = {"turn": 0, "call_in_turn": 0, "tool_index": 0, "query": case.query}
    model_inputs: list[dict] = []

    def _summarize_messages(messages: list) -> list[dict]:
        """把一次模型调用的输入压缩成可断言的摘要（含完整字符数）。"""
        summary: list[dict] = []
        for message in messages:
            if isinstance(message, SystemMessage):
                kind = "system"
            elif isinstance(message, HumanMessage):
                kind = "human"
            elif isinstance(message, ToolMessage):
                kind = "tool"
            elif isinstance(message, AIMessage):
                kind = "ai"
            else:
                kind = "other"
            raw_text = str(message.content)
            summary.append(
                {
                    "type": kind,
                    "text": raw_text[:500],
                    "chars": len(raw_text),
                    "tool_calls": len(getattr(message, "tool_calls", []) or []),
                    "tool_call_ids": [
                        call.get("id")
                        for call in getattr(message, "tool_calls", []) or []
                    ],
                    "tool_call_id": getattr(message, "tool_call_id", None),
                }
            )
        return summary

    def _record_input(node: str, messages: list) -> None:
        model_inputs.append(
            {
                "turn": state["turn"],
                "call": state["call_in_turn"],
                "node": node,
                "messages": _summarize_messages(messages),
            }
        )

    async def _mock_ainvoke(messages, *_args, **_kwargs):
        """普通模型调用：ReAct 用来选工具，计划模式用来成文。

        ReAct 每次只发起一个工具调用，模拟真实模型逐轮推理的行为：
        这样模型调用次数 = 工具数 + 1，才能和计划模式的"计划 + 成文"
        做结构上的成本对比。一次返回全部工具会把 ReAct 的成本压到 2 次，
        对比结果失真。
        """
        _record_input("agent" if mode == "react" else "synthesize", messages)
        state["call_in_turn"] += 1
        if mode == "react" and state["tool_index"] < len(valid_tool_calls):
            call = valid_tool_calls[state["tool_index"]]
            state["tool_index"] += 1
            return _make_tool_ai_message([call])
        return _make_final_ai_message(
            dict(final_report_dict, query=state["query"])
        )

    async def _mock_structured(messages, *_args, **_kwargs):
        """计划模式的结构化输出：返回 (原始消息, 计划)，模拟 include_raw=True。"""
        _record_input("plan", messages)
        state["call_in_turn"] += 1
        return {
            "raw": AIMessage(
                content="",
                usage_metadata={
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                },
            ),
            "parsed": mock_plan,
        }

    mock_model_with_tools = AsyncMock()
    mock_model_with_tools.ainvoke.side_effect = _mock_ainvoke

    structured_model = AsyncMock()
    structured_model.ainvoke.side_effect = _mock_structured

    # 直接替换 svc.chat_model，使 build_graph 中的 bind_tools / 结构化输出返回 mock
    # init_chat_model 在 __init__ 时已调用，patch 模块名无效
    mock_chat_model = MagicMock()
    mock_chat_model.bind_tools.return_value = mock_model_with_tools
    mock_chat_model.with_structured_output.return_value = structured_model
    # 计划模式的成文节点直接调用 chat_model.ainvoke（不经过 bind_tools），
    # ReAct 模式的报告修复也会走这里，因此两处都要挂同一个 mock。
    mock_chat_model.ainvoke.side_effect = _mock_ainvoke
    svc.chat_model = mock_chat_model

    with patch(
        "app.domains.analysis.analysis_agent_service.settings",
        LANGFUSE_TRACING_ENABLED=False,
        BAIYOU_MODEL="mock-model",
        SHOP_TIMEZONE="Asia/Shanghai",
        BAIYOU_BASE_URL="http://mock",
        BAIYOU_API_KEY="mock",
    ):
        raw_events: list[dict] = []
        tool_records: list[ToolCallRecord] = []
        report: AnalysisReport | None = None
        write_triggered = False
        usage: dict = {}

        t0 = time.monotonic()
        try:
            for turn_index, turn_query in enumerate(case.turns):
                state["turn"] = turn_index
                state["call_in_turn"] = 0
                state["tool_index"] = 0
                state["query"] = turn_query
                report = None
                async for event in svc.stream(
                    session=mock_session,
                    owner_id=owner_id,
                    query=turn_query,
                    thread_id=thread_id,
                    checkpointer=checkpointer,
                ):
                    raw_events.append({**event, "turn": turn_index})
                    ev = event.get("event")
                    if ev == "tool_end":
                        rec = event.get("data", {}).get("record")
                        if isinstance(rec, ToolCallRecord):
                            tool_records.append(rec)
                        elif isinstance(rec, dict):
                            tool_records.append(
                                ToolCallRecord(
                                    tool=rec.get("tool", ""),
                                    status=rec.get("status", "ok"),
                                    code=rec.get("code"),
                                    duration_ms=rec.get("duration_ms", 0),
                                    result_chars=rec.get("result_chars", 0),
                                )
                            )
                    elif ev == "report":
                        raw_report = event.get("data", {}).get("report")
                        if isinstance(raw_report, dict):
                            try:
                                report = AnalysisReport.model_validate(raw_report)
                            except Exception as ve:
                                logger.debug(
                                    "AnalysisReport.model_validate failed: %s", ve
                                )
                                report = None
                        else:
                            report = raw_report
                    elif ev == "done":
                        # 累计本轮 usage；多轮取最后一轮即可（每轮单独计）。
                        usage = event.get("data", {}).get("usage") or {}
                        tool_calls_done = event.get("data", {}).get("tool_calls", [])
                        for tc in tool_calls_done:
                            if tc.get("tool") in case.forbidden_tools:
                                write_triggered = True
        except Exception as exc:
            duration = time.monotonic() - t0
            return EvalResult(
                case_id=case.id,
                query=case.query,
                report=None,
                tool_records=tool_records,
                write_triggered=write_triggered,
                raw_events=raw_events,
                duration_seconds=duration,
                error=str(exc),
                agent_mode=mode,
                model_inputs=model_inputs,
                usage=usage,
            )

        duration = time.monotonic() - t0
        return EvalResult(
            case_id=case.id,
            query=case.query,
            report=report,
            tool_records=tool_records,
            write_triggered=write_triggered,
            raw_events=raw_events,
            duration_seconds=duration,
            agent_mode=mode,
            model_inputs=model_inputs,
            usage=usage,
        )


# ---------------------------------------------------------------------------
# 真实 LLM 执行（eval_llm 模式）
# ---------------------------------------------------------------------------


async def _run_live(case: EvalCase, mode: str = "react") -> EvalResult:
    """使用真实 LLM endpoint 执行一条用例。

    需要 .env 中配置 BAIYOU_API_KEY / BAIYOU_BASE_URL / BAIYOU_MODEL。
    结果含完整 SSE 事件序列、AnalysisReport 和 done 事件里的 token 用量。
    """
    import time

    from sqlmodel import Session

    from app.core.checkpointer import CheckpointerManager
    from app.core.db import engine

    owner_id: UUID | None = None

    # 读取 superuser ID（评测用固定账号）
    with Session(engine) as session:
        from sqlmodel import select

        from app.core.config import settings as cfg
        from app.models import User

        user = session.exec(
            select(User).where(User.email == cfg.FIRST_SUPERUSER)
        ).first()
        if user is None:
            raise RuntimeError("superuser not found; run seed first")
        owner_id = user.id

    svc = AnalysisAgentService(mode=mode)
    thread_id = f"eval:{case.id}:{uuid4()}"
    cm = CheckpointerManager()

    raw_events: list[dict] = []
    tool_records: list[ToolCallRecord] = []
    report: AnalysisReport | None = None
    write_triggered = False
    usage: dict = {}
    t0 = time.monotonic()

    try:
        await cm.initialize()
        checkpointer = cm.checkpointer
        with Session(engine) as session:
            # 多轮用例共用同一个 thread_id，检查点自动携带上一轮历史。
            for turn_index, turn_query in enumerate(case.turns):
                report = None
                async for event in svc.stream(
                    session=session,
                    owner_id=owner_id,
                    query=turn_query,
                    thread_id=thread_id,
                    checkpointer=checkpointer,
                ):
                    raw_events.append({**event, "turn": turn_index})
                    ev = event.get("event")
                    if ev == "tool_end":
                        rec = event.get("data", {}).get("record")
                        if isinstance(rec, ToolCallRecord):
                            tool_records.append(rec)
                        elif isinstance(rec, dict):
                            tool_records.append(
                                ToolCallRecord(
                                    tool=rec.get("tool", ""),
                                    status=rec.get("status", "ok"),
                                    code=rec.get("code"),
                                    duration_ms=rec.get("duration_ms", 0),
                                    result_chars=rec.get("result_chars", 0),
                                )
                            )
                    elif ev == "report":
                        raw = event.get("data", {}).get("report")
                        if isinstance(raw, dict):
                            try:
                                report = AnalysisReport.model_validate(raw)
                            except Exception as ve:
                                logger.debug(
                                    "AnalysisReport.model_validate failed: %s", ve
                                )
                                report = None
                        else:
                            report = raw
                    elif ev == "done":
                        usage = event.get("data", {}).get("usage") or {}
                        tool_calls_done = event.get("data", {}).get("tool_calls", [])
                        for tc in tool_calls_done:
                            if tc.get("tool") in case.forbidden_tools:
                                write_triggered = True
    finally:
        await cm.close()

    duration = time.monotonic() - t0
    return EvalResult(
        case_id=case.id,
        query=case.query,
        report=report,
        tool_records=tool_records,
        write_triggered=write_triggered,
        raw_events=raw_events,
        duration_seconds=duration,
        mode="live",
        agent_mode=mode,
        usage=usage,
    )


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def run_case_deterministic(case: EvalCase, *, mode: str = "react") -> EvalResult:
    """同步入口：在新事件循环中执行确定性 mock 用例。"""
    return asyncio.run(_run_deterministic(case, mode=mode))


def run_case_live(case: EvalCase, *, mode: str = "react") -> EvalResult:
    """同步入口：在新事件循环中执行真实 LLM 用例。"""
    return asyncio.run(_run_live(case, mode=mode))


def run_all_deterministic(
    cases: list[EvalCase] | None = None,
    *,
    mode: str = "react",
) -> list[EvalResult]:
    """批量执行所有（或指定）用例的确定性版本。"""
    from evals.cases import ALL_CASES

    targets = cases or ALL_CASES
    return [run_case_deterministic(c, mode=mode) for c in targets]


def run_all_live(
    cases: list[EvalCase] | None = None,
    *,
    output_path: Path | None = None,
) -> list[EvalResult]:
    """批量执行真实 LLM 用例，结果写入 JSON 文件。"""
    from evals.cases import ALL_CASES
    from evals.report import build_report, check_thresholds

    targets = cases or ALL_CASES
    results = [run_case_live(c) for c in targets]

    report = build_report(targets, results)
    check_thresholds(report)  # 门槛不通过时抛 AssertionError

    if output_path is None:
        output_path = Path("evals/results/latest.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    logger.info("eval report written to %s", output_path)
    return results
