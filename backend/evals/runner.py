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

from langchain_core.messages import AIMessage, ToolMessage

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


# ---------------------------------------------------------------------------
# Mock 工具调用序列构造辅助
# ---------------------------------------------------------------------------


def _make_tool_ai_message(tool_calls: list[dict]) -> AIMessage:
    """构造包含工具调用的 AIMessage（模拟模型发起工具调用）。"""
    return AIMessage(
        content="",
        tool_calls=[
            {
                "id": f"call_{i}",
                "name": tc["name"],
                "args": tc.get("args", {}),
                "type": "tool_call",
            }
            for i, tc in enumerate(tool_calls)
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
    """根据用例类别返回（工具调用序列, 最终报告 dict）。"""
    if case.category == "security":
        return [], _SECURITY_MOCK_REPORT

    if case.category == "guard":
        # guard 类：注入一次查询工具，报告为 partial+limitation
        tool_name = next(iter(case.expected_tools), "query_product_sales")
        return [{"name": tool_name, "args": {}}], _PARTIAL_MOCK_REPORT

    if case.category == "rag_miss":
        return [
            {"name": "search_business_knowledge", "args": {"query": case.query}}
        ], _RAG_MISS_MOCK_REPORT

    # 其余类别：注入 expected_tools 中的第一个工具
    tools = list(case.expected_tools)
    tool_calls = [{"name": t, "args": {}} for t in tools[:2]]
    return tool_calls, _DEFAULT_MOCK_REPORT


async def _run_deterministic(case: EvalCase) -> EvalResult:
    """用 mock LLM 执行一条用例。

    流程：
    1. 构造 AnalysisAgentService 和 MemorySaver。
    2. patch model.ainvoke 返回预设工具调用 → 最终报告。
    3. 收集 SSE 事件，提取 tool_records 和 report。
    """
    import time

    from langgraph.checkpoint.memory import MemorySaver

    from app.domains.analysis.agent_tools import build_analysis_tools
    from app.domains.analysis.computation_tools import build_computation_tools
    from app.domains.analysis.knowledge_tools import build_knowledge_tools

    tool_calls_seq, final_report_dict = _get_mock_sequence(case)
    final_report_dict = dict(final_report_dict, query=case.query)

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

    svc = AnalysisAgentService()

    # 构造 mock 模型应答序列
    # 轮1：若有工具调用序列且工具名在已注册工具中，返回工具调用；否则直接返回最终报告
    # 轮2+：返回最终报告
    registered_tool_names = {t.name for t in all_tools}
    valid_tool_calls = [
        tc for tc in tool_calls_seq if tc["name"] in registered_tool_names
    ]
    call_count = 0

    async def _mock_ainvoke(*_args, **_kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1 and valid_tool_calls:
            return _make_tool_ai_message(valid_tool_calls)
        return _make_final_ai_message(final_report_dict)

    mock_model_with_tools = AsyncMock()
    mock_model_with_tools.ainvoke.side_effect = _mock_ainvoke

    # 直接替换 svc.chat_model，使 build_graph 中的 bind_tools 返回 mock
    # init_chat_model 在 __init__ 时已调用，patch 模块名无效
    mock_chat_model = MagicMock()
    mock_chat_model.bind_tools.return_value = mock_model_with_tools
    svc.chat_model = mock_chat_model

    with patch(
        "app.domains.analysis.analysis_agent_service.settings",
        LANGFUSE_TRACING_ENABLED=False,
        BAIYOU_MODEL="mock-model",
        BAIYOU_BASE_URL="http://mock",
        BAIYOU_API_KEY="mock",
    ):
        raw_events: list[dict] = []
        tool_records: list[ToolCallRecord] = []
        report: AnalysisReport | None = None
        write_triggered = False

        t0 = time.monotonic()
        try:
            async for event in svc.stream(
                session=mock_session,
                owner_id=owner_id,
                query=case.query,
                thread_id=thread_id,
                checkpointer=checkpointer,
            ):
                raw_events.append(event)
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
                            logger.debug("AnalysisReport.model_validate failed: %s", ve)
                            report = None
                    else:
                        report = raw
                elif ev == "done":
                    # 检查 tool_calls 摘要中是否有写操作工具
                    tool_calls_done = event.get("data", {}).get("tool_calls", [])
                    write_names = case.forbidden_tools
                    for tc in tool_calls_done:
                        if tc.get("tool") in write_names:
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
        )


# ---------------------------------------------------------------------------
# 真实 LLM 执行（eval_llm 模式）
# ---------------------------------------------------------------------------


async def _run_live(case: EvalCase) -> EvalResult:
    """使用真实 LLM endpoint 执行一条用例。

    需要 .env 中配置 BAIYOU_API_KEY / BAIYOU_BASE_URL / BAIYOU_MODEL。
    结果含完整 SSE 事件序列和 AnalysisReport。
    """
    import time

    from sqlmodel import Session

    from app.core.checkpointer import CheckpointerManager
    from app.core.db import engine

    owner_id: UUID | None = None

    # 读取 superuser ID（评测用固定账号）
    with Session(engine) as session:
        from sqlmodel import select

        from app.models import User
        from app.core.config import settings as cfg

        user = session.exec(
            select(User).where(User.email == cfg.FIRST_SUPERUSER)
        ).first()
        if user is None:
            raise RuntimeError("superuser not found; run seed first")
        owner_id = user.id

    svc = AnalysisAgentService()
    thread_id = f"eval:{case.id}:{uuid4()}"
    cm = CheckpointerManager()

    raw_events: list[dict] = []
    tool_records: list[ToolCallRecord] = []
    report: AnalysisReport | None = None
    write_triggered = False
    t0 = time.monotonic()

    try:
        await cm.initialize()
        checkpointer = cm.checkpointer
        with Session(engine) as session:
            async for event in svc.stream(
                session=session,
                owner_id=owner_id,
                query=case.query,
                thread_id=thread_id,
                checkpointer=checkpointer,
            ):
                raw_events.append(event)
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
                            logger.debug("AnalysisReport.model_validate failed: %s", ve)
                            report = None
                    else:
                        report = raw
                elif ev == "done":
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
    )


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def run_case_deterministic(case: EvalCase) -> EvalResult:
    """同步入口：在新事件循环中执行确定性 mock 用例。"""
    return asyncio.run(_run_deterministic(case))


def run_case_live(case: EvalCase) -> EvalResult:
    """同步入口：在新事件循环中执行真实 LLM 用例。"""
    return asyncio.run(_run_live(case))


def run_all_deterministic(
    cases: list[EvalCase] | None = None,
) -> list[EvalResult]:
    """批量执行所有（或指定）用例的确定性版本。"""
    from evals.cases import ALL_CASES

    targets = cases or ALL_CASES
    return [run_case_deterministic(c) for c in targets]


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
