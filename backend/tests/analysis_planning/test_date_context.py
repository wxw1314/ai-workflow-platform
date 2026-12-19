"""业务时区、相对日期和规划重试的确定性回归。"""

import asyncio
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver

from app.domains.analysis.analysis_agent_service import (
    AnalysisAgentService,
    UsageTracker,
)
from app.domains.analysis.date_context import resolve_date_context
from app.domains.analysis.plan_schemas import (
    AnalysisPlan,
    PlanStep,
    build_replan_messages,
)

NOW = datetime(2026, 12, 16, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    "query,start,end",
    [
        ("最近一周销量最差的商品", "2026-12-10", "2026-12-16"),
        ("最近7天", "2026-12-10", "2026-12-16"),
        ("近15天", "2026-12-02", "2026-12-16"),
        ("过去十五天", "2026-12-02", "2026-12-16"),
        ("最近 45 天", "2026-11-02", "2026-12-16"),
        ("最近一个月", "2026-11-17", "2026-12-16"),
        ("近两个月", "2026-10-17", "2026-12-16"),
        ("最近两周", "2026-12-03", "2026-12-16"),
        ("前两周", "2026-12-02", "2026-12-15"),
        ("前三周", "2026-11-25", "2026-12-15"),
        ("前15天", "2026-12-01", "2026-12-15"),
        ("前2个月", "2026-10-16", "2026-12-15"),
        ("前三个月", "2026-09-16", "2026-12-15"),
        ("最近一个星期", "2026-12-10", "2026-12-16"),
        ("前两个星期", "2026-12-02", "2026-12-15"),
        ("两周前", "2026-12-02", "2026-12-02"),
        ("三个月以前", "2026-09-16", "2026-09-16"),
        ("15天之前", "2026-12-01", "2026-12-01"),
        ("上个月", "2026-11-01", "2026-11-30"),
        ("本月", "2026-12-01", "2026-12-16"),
        ("上周", "2026-12-07", "2026-12-13"),
        ("本周", "2026-12-14", "2026-12-16"),
        ("昨天", "2026-12-15", "2026-12-15"),
        ("今天", "2026-12-16", "2026-12-16"),
        ("最近半个月", "2026-12-02", "2026-12-16"),
        ("查2023-12-21至2024-01-21的销量", "2023-12-21", "2024-01-21"),
    ],
)
def test_relative_dates(query, start, end):
    context = resolve_date_context(query, now=NOW)
    assert str(context.date_from) == start
    assert str(context.date_to) == end
    assert context.error is None


@pytest.mark.parametrize(
    "query",
    [
        "最近0天",
        "最近367天",
        "最近一百周",
        "前0个月",
        "前100周",
        "2026-12-16至2026-12-01",
    ],
)
def test_invalid_ranges_stop_timed_tools(query):
    context = resolve_date_context(query, now=NOW)
    assert context.error
    with pytest.raises(ValueError):
        context.normalize_args("rank_products_by_sales", {})


def test_month_end_leap_day_timezone_and_year_boundary():
    context = resolve_date_context("最近一个月", now=datetime(2024, 3, 31, tzinfo=UTC))
    assert context.date_from == date(2024, 3, 1)
    context = resolve_date_context(
        "最近7天", now=datetime(2026, 12, 31, 17, tzinfo=UTC)
    )
    assert context.today == date(2027, 1, 1)
    assert context.date_from == date(2026, 12, 26)
    assert context.utc_window() == (
        "2026-12-25T16:00:00+00:00",
        "2027-01-01T16:00:00+00:00",
    )


def test_backend_corrects_wrong_year_and_widening_without_changing_other_args():
    context = resolve_date_context("最近15天销量最差商品", now=NOW)
    args = context.normalize_args(
        "rank_products_by_sales",
        {
            "date_from": "2023-12-21",
            "date_to": "2024-01-21",
            "sort_by": "units",
            "sort_order": "asc",
        },
    )
    assert args["date_from"] == "2026-12-02"
    assert args["date_to"] == "2026-12-16"
    assert args["sort_by"] == "units"
    compare = context.normalize_args(
        "compare_sales_periods", {"base_date_from": "2026-11-17"}
    )
    assert compare["base_date_from"] == "2026-11-17"
    assert compare["current_date_from"] == "2026-12-02"


def test_no_date_request_does_not_invent_a_window_and_complex_queries_are_preserved():
    for query in ("查一下商品", "比较最近7天和最近30天", "今年双十一"):
        context = resolve_date_context(query, now=NOW)
        assert context.date_from is None
        assert "2026-12-16" in context.prompt()
        assert context.normalize_args("query_products", {"limit": 5}) == {"limit": 5}


def test_replan_keeps_authoritative_context():
    context = resolve_date_context("最近一周", now=NOW)
    messages = build_replan_messages(
        catalog="",
        query="最近一周",
        plan=AnalysisPlan(),
        results_text="无数据",
        date_context=context,
    )
    assert "2026-12-10" in messages[0].content
    assert "2026-12-16" in messages[0].content
    assert "可以调整时间范围" not in messages[1].content
    assert "不得因为结果为空而扩大到30天" in messages[1].content


def test_plan_graph_locks_dates_through_empty_result_replan():
    received = []

    @tool
    def rank_products_by_sales(date_from: date, date_to: date) -> str:
        """模拟销售排名。"""
        received.append((date_from, date_to))
        return '{"ok":true,"is_empty":true,"data":[]}'

    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service.chat_model = MagicMock()
    service.chat_model.ainvoke = AsyncMock(return_value=AIMessage(content="没有数据"))
    service._build_all_tools = MagicMock(return_value=[rank_products_by_sales])

    def plan(start, end):
        return AnalysisPlan(
            steps=[
                PlanStep(
                    tool="rank_products_by_sales",
                    args={"date_from": start, "date_to": end},
                )
            ]
        )

    service._plan_once = AsyncMock(
        side_effect=[plan("2023-12-21", "2024-01-21"), plan("2026-11-17", "2026-12-16")]
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz or UTC)

    with patch("app.domains.analysis.analysis_agent_service.datetime", Clock):
        graph = service._build_plan_graph(
            session=MagicMock(),
            owner_id=uuid4(),
            guard=MagicMock(),
            checkpointer=MemorySaver(),
            thread_id="date-test",
            usage=UsageTracker(),
        )
    asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content="最近一周销量最差的商品")]},
            config={"configurable": {"thread_id": "date-test"}},
        )
    )
    assert received == [(date(2026, 12, 10), date(2026, 12, 16))] * 2
    for call in service._plan_once.await_args_list:
        assert "2026-12-16" in call.args[0][0].content
    assert "2026-12-10" in service.chat_model.ainvoke.await_args.args[0][0].content


def test_react_graph_also_corrects_tool_dates():
    received = []

    @tool
    def rank_products_by_sales(date_from: date, date_to: date) -> str:
        """模拟销售排名。"""
        received.append((date_from, date_to))
        return '{"ok":true,"is_empty":true,"data":[]}'

    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service._build_all_tools = MagicMock(return_value=[rank_products_by_sales])
    service.chat_model = MagicMock()
    bound = MagicMock()
    bound.ainvoke = AsyncMock(
        side_effect=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "date-call",
                        "name": "rank_products_by_sales",
                        "args": {"date_from": "2023-12-21", "date_to": "2024-01-21"},
                    }
                ],
            ),
            AIMessage(content="无数据"),
        ]
    )
    service.chat_model.bind_tools.return_value = bound

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz or UTC)

    with patch("app.domains.analysis.analysis_agent_service.datetime", Clock):
        graph = service._build_react_graph(
            session=MagicMock(),
            owner_id=uuid4(),
            guard=MagicMock(),
            checkpointer=MemorySaver(),
            thread_id="react-dates",
            usage=UsageTracker(),
        )
    asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content="最近15天销量最差的商品")]},
            config={"configurable": {"thread_id": "react-dates"}},
        )
    )
    assert received == [(date(2026, 12, 2), date(2026, 12, 16))]
    assert "2026-12-16" in bound.ainvoke.await_args_list[0].args[0][0].content


def test_previous_month_rollover_and_multiwindow_queries_do_not_collapse():
    context = resolve_date_context("前两个月", now=datetime(2026, 1, 16, tzinfo=UTC))
    assert str(context.date_from) == "2025-11-16"
    assert str(context.date_to) == "2026-01-15"
    context = resolve_date_context("前一个月", now=datetime(2024, 3, 31, tzinfo=UTC))
    assert str(context.date_from) == "2024-02-29"
    assert str(context.date_to) == "2024-03-30"
    for query in ("比较前两周和最近7天", "比较两周前与三周前", "今年双十一活动期间"):
        context = resolve_date_context(query, now=NOW)
        assert context.date_from is None
        assert "尚未确定唯一查询窗口" in context.prompt()


def test_previous_window_remains_fixed_during_replanning():
    context = resolve_date_context("前三周销量最差商品", now=NOW)
    args = context.normalize_args(
        "rank_products_by_sales",
        {
            "date_from": "2023-12-21",
            "date_to": "2024-01-21",
        },
    )
    assert args == {"date_from": "2026-11-25", "date_to": "2026-12-15"}
    messages = build_replan_messages(
        catalog="",
        query="前三周销量最差商品",
        plan=AnalysisPlan(),
        results_text="没有数据",
        date_context=context,
    )
    assert "2026-11-25 至 2026-12-15" in messages[0].content


def test_explicit_single_date_is_a_confirmed_one_day_window():
    context = resolve_date_context("查2026-12-01这个商品的销量", now=NOW)
    assert context.date_from == context.date_to == date(2026, 12, 1)
