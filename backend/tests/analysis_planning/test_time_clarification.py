"""三种日期状态：明确则查询，缺失则澄清，无需日期的工具照常执行。"""

import asyncio
import json
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph

from app.domains.analysis.analysis_agent_service import (
    AnalysisAgentService,
    UsageTracker,
)
from app.domains.analysis.date_context import TimeRangeRequired, resolve_date_context
from app.domains.analysis.date_tools import date_checked_tools
from app.domains.analysis.plan_schemas import AnalysisPlan, PlanStep

NOW = datetime(2026, 12, 16, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    "query", ["销量最差的商品", "双十一期间销量", "最近0天", "最近7天对比最近30天"]
)
def test_unresolved_user_time_rejects_even_fabricated_valid_dates(query):
    context = resolve_date_context(query, now=NOW)
    with pytest.raises(TimeRangeRequired) as exc:
        context.normalize_args(
            "rank_products_by_sales",
            {"date_from": "2026-12-01", "date_to": "2026-12-16"},
        )
    assert exc.value.payload()["needs_clarification"] is True


def test_current_inventory_requires_no_range_but_history_does():
    context = resolve_date_context("查询当前库存", now=NOW)
    assert context.normalize_args("query_inventory", {"product_id": "p1"}) == {
        "product_id": "p1"
    }
    with pytest.raises(TimeRangeRequired):
        context.normalize_args(
            "query_inventory", {"product_id": "p1", "include_history": True}
        )


def test_mixed_tool_calls_execute_only_date_free_tools_and_keep_message_pairs():
    calls = []

    @tool
    def query_products() -> str:
        """商品列表，无日期要求。"""
        calls.append("products")
        return '{"ok":true,"data":[]}'

    @tool
    def rank_products_by_sales(date_from: date, date_to: date) -> str:
        """需要日期的销售排名。"""
        pytest.fail(f"日期未明确时不得调用业务函数：{date_from} 至 {date_to}")

    execute = date_checked_tools(
        [query_products, rank_products_by_sales],
        lambda _messages: resolve_date_context("查询销量和商品", now=NOW),
    )
    builder = StateGraph(MessagesState)
    builder.add_node("tools", execute)
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    graph = builder.compile()
    result = asyncio.run(
        graph.ainvoke(
            {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "id": "blocked",
                                "name": "rank_products_by_sales",
                                "args": {},
                            },
                            {"id": "allowed", "name": "query_products", "args": {}},
                        ],
                    )
                ]
            }
        )
    )
    result["messages"] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert calls == ["products"]
    assert [m.tool_call_id for m in result["messages"]] == ["blocked", "allowed"]
    assert json.loads(result["messages"][0].content)["code"] == "time_range_required"


@pytest.mark.parametrize("mode", ["plan", "react"])
def test_graph_pauses_and_resumes_original_question_after_user_supplies_dates(mode):
    executed = []

    @tool
    def rank_products_by_sales(date_from: date, date_to: date) -> str:
        """销量排名。"""
        executed.append((date_from, date_to))
        return '{"ok":true,"is_empty":false,"data":{"units":10}}'

    def ai_call(identity):
        # 首轮缺日期；第二轮也不依赖模型填参数，由后端按用户日期补齐。
        return AIMessage(
            content="",
            tool_calls=[{"id": identity, "name": "rank_products_by_sales", "args": {}}],
        )

    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service.mode = mode
    service._build_all_tools = MagicMock(return_value=[rank_products_by_sales])
    model = MagicMock()
    model.ainvoke = AsyncMock(
        side_effect=[
            AIMessage(content="你想查询哪段时间？"),
            AIMessage(content="已查询销量。"),
        ]
    )
    bound = MagicMock()
    bound.ainvoke = AsyncMock(
        side_effect=[
            ai_call("first"),
            ai_call("second"),
            AIMessage(content="已查询销量。"),
        ]
    )
    model.bind_tools.return_value = bound
    service.chat_model = model
    plan = AnalysisPlan(steps=[PlanStep(tool="rank_products_by_sales", args={})])
    service._plan_once = AsyncMock(side_effect=[plan, plan])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz or UTC)

    with patch("app.domains.analysis.analysis_agent_service.datetime", Clock):
        graph = service.build_graph(
            session=MagicMock(),
            owner_id=uuid4(),
            guard=MagicMock(),
            checkpointer=MemorySaver(),
            thread_id=f"time-{mode}",
            usage=UsageTracker(),
        )
    config = {"configurable": {"thread_id": f"time-{mode}"}}

    async def run():
        first = await graph.ainvoke(
            {"messages": [HumanMessage(content="销量最差的商品是哪个？")]},
            config=config,
        )
        assert executed == []
        assert first["messages"][-1].content == "你想查询哪段时间？"
        failures = [
            json.loads(m.content)
            for m in first["messages"]
            if isinstance(m, ToolMessage)
        ]
        assert failures[0]["code"] == "time_range_required"
        if mode == "plan":
            assert service._plan_once.await_count == 1
        else:
            assert bound.ainvoke.await_count == 1
        assert (
            "time_range_required" in model.ainvoke.await_args_list[0].args[0][1].content
        )
        await graph.ainvoke(
            {"messages": [HumanMessage(content="最近15天")]}, config=config
        )

    asyncio.run(run())
    assert executed == [(date(2026, 12, 2), date(2026, 12, 16))]
    # 原始问题保存在 checkpoint 对话中，并进入补日期后的模型上下文。
    history = (
        service._plan_once.await_args_list[1].args[0]
        if mode == "plan"
        else bound.ainvoke.await_args_list[1].args[0]
    )
    assert any("销量最差的商品" in str(m.content) for m in history)


@pytest.mark.parametrize("mode", ["plan", "react"])
def test_sse_exposes_clarification_tokens_and_time_error_code(mode):
    from langchain_core.messages import AIMessageChunk

    question = "你想查询最近几天的销量？"
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service.mode = mode
    graph = MagicMock()

    async def events(*_args, **_kwargs):
        yield {
            "type": "updates",
            "data": {
                "tools": {
                    "messages": [
                        ToolMessage(
                            content=json.dumps(
                                {
                                    "ok": False,
                                    "code": "time_range_required",
                                    "needs_clarification": True,
                                }
                            ),
                            tool_call_id="time-error",
                            name="rank_products_by_sales",
                            status="error",
                        )
                    ]
                }
            },
        }
        yield {
            "type": "messages",
            "data": (AIMessageChunk(content=question), {"langgraph_node": "clarify"}),
        }
        yield {
            "type": "updates",
            "data": {"clarify": {"messages": [AIMessage(content=question)]}},
        }

    graph.astream = events
    service.build_graph = MagicMock(return_value=graph)

    async def collect():
        return [
            event
            async for event in service.stream(
                session=MagicMock(),
                owner_id=uuid4(),
                query="查销量",
                thread_id="clarify-sse",
                checkpointer=MemorySaver(),
            )
        ]

    results = asyncio.run(collect())
    assert any(
        e["event"] == "token" and e["data"]["content"] == question for e in results
    )
    tool_end = next(e for e in results if e["event"] == "tool_end")
    assert tool_end["data"]["record"]["code"] == "time_range_required"
    assert results[-1]["event"] == "done"
    assert results[-1]["data"]["answer"] == question
    assert results[-1]["data"]["structured"] is False


def test_clarifier_falls_back_to_question_if_model_tries_to_call_tools():
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    model = MagicMock()
    model.ainvoke = AsyncMock(
        return_value=AIMessage(
            content="",
            tool_calls=[
                {"id": "retry", "name": "rank_products_by_sales", "args": {}},
            ],
        )
    )
    service.chat_model = model
    response = asyncio.run(
        service._clarify_time([HumanMessage(content="查销量")], usage=UsageTracker())
    )
    assert response.tool_calls == []
    assert "起止日期" in response.content


def test_followup_can_reuse_user_confirmed_dates_but_new_ambiguous_time_cannot():
    from app.domains.analysis.date_context import resolve_conversation_date_context

    context = resolve_conversation_date_context(
        ["最近7天的销量如何", "那商品B呢"], now=NOW, timezone="Asia/Shanghai"
    )
    assert context.date_from == date(2026, 12, 10)
    assert context.date_to == date(2026, 12, 16)
    context = resolve_conversation_date_context(
        ["最近7天的销量如何", "双十一呢"], now=NOW, timezone="Asia/Shanghai"
    )
    with pytest.raises(TimeRangeRequired):
        context.normalize_args(
            "rank_products_by_sales",
            {"date_from": "2026-11-01", "date_to": "2026-11-11"},
        )
