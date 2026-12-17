"""销量排名后的多轮诊断：对象来自工具结果，缺失数据不编造，保留全部结果。"""

import asyncio
import json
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
from app.domains.analysis.plan_schemas import AnalysisPlan, PlanStep

NOW = datetime(2026, 12, 16, 10, tzinfo=UTC)


@pytest.mark.parametrize("competitor_count", [0, 1, 8])
@pytest.mark.parametrize("date_only_reply", [True, False])
def test_ranking_continues_to_actual_links_product_context_and_optional_history(
    competitor_count,
    date_only_reply,
):
    has_competitor = competitor_count > 0
    pid = str(uuid4())
    cpids = [str(uuid4()) for _ in range(competitor_count)]
    calls = []

    @tool
    def rank_products_by_sales(
        date_from: date,
        date_to: date,
        sort_by: str = "revenue",
        sort_order: str = "desc",
        limit: int = 20,
    ) -> str:
        """销售排名。"""
        calls.append(("rank", date_from, date_to, sort_by, sort_order, limit))
        return json.dumps(
            {
                "ok": True,
                "source": "sales.rank",
                "is_empty": False,
                "data": {
                    "items": [
                        {
                            "product_id": pid,
                            "title": "排名商品证据",
                            "total_units_sold": 9,
                        }
                    ]
                },
            }
        )

    @tool
    def compare_competitor_prices(product_id: str) -> str:
        """查实际关联竞品与最新价差。"""
        assert product_id == pid
        calls.append(("gap", product_id))
        return json.dumps(
            {
                "ok": True,
                "source": "competitors.price_gap",
                "data": {
                    "items": [
                        {
                            "competitor_product_id": cpid,
                            "competitor_name": "关联竞品证据",
                        }
                        for cpid in cpids
                    ],
                    "count": competitor_count,
                },
            }
        )

    @tool
    def query_product_sales(
        product_id: str, date_from: date, date_to: date, include_trend: bool = False
    ) -> str:
        """商品销售趋势。"""
        assert product_id == pid and include_trend
        calls.append(("sales", date_from, date_to))
        return '{"ok":true,"data":{"trend":"销售趋势证据"}}'

    @tool
    def query_promotions(product_id: str, start: datetime, end: datetime) -> str:
        """商品促销。"""
        assert product_id == pid
        calls.append(("promotions", start, end))
        return '{"ok":true,"source":"promotions.product","data":{"items":[]}}'

    @tool
    def query_inventory(
        product_id: str, start: datetime, end: datetime, include_history: bool = False
    ) -> str:
        """库存历史。"""
        assert product_id == pid and include_history
        calls.append(("inventory", start, end))
        return '{"ok":true,"is_empty":true,"data":null}'

    @tool
    def query_competitor_snapshots(
        competitor_product_id: str, start: datetime, end: datetime, status: str = "ok"
    ) -> str:
        """关联竞品历史。"""
        assert has_competitor and competitor_product_id in cpids and status == "ok"
        calls.append(("history", start, end))
        return '{"ok":true,"data":{"items":[{"price":88,"note":"历史价格证据"}]}}'

    tools = [
        rank_products_by_sales,
        compare_competitor_prices,
        query_product_sales,
        query_promotions,
        query_inventory,
        query_competitor_snapshots,
    ]
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service._build_all_tools = MagicMock(return_value=tools)
    # 模拟最初仅返回排名，后续模型仍漏步骤；受控补全也必须完成诊断链路。
    initial = AnalysisPlan(steps=[PlanStep(tool="rank_products_by_sales")])
    service._plan_once = AsyncMock(
        side_effect=[initial, AnalysisPlan(), AnalysisPlan()]
    )
    service.chat_model = MagicMock()
    service.chat_model.ainvoke = AsyncMock(
        return_value=AIMessage(content="仅列事实和可能原因，证据不足需说明。")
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
            thread_id="rank-followup",
            usage=UsageTracker(),
        )
    question = "销量最差的商品是哪个，然后看下有没有对应竞品，分析下原因"
    messages = (
        [
            HumanMessage(content=question),
            AIMessage(content="请补充查询时间范围。"),
            HumanMessage(content="最近一周"),
        ]
        if date_only_reply
        else [HumanMessage(content="最近一周" + question)]
    )
    result = asyncio.run(
        graph.ainvoke(
            {"messages": messages},
            config={"configurable": {"thread_id": "rank-followup"}},
        )
    )
    assert len(result["followup_pending"]) == max(0, competitor_count - 6)
    assert sum(c[0] == "history" for c in calls) == min(6, competitor_count)
    assert calls[0] == (
        "rank",
        date(2026, 12, 10),
        date(2026, 12, 16),
        "units",
        "asc",
        1,
    )
    assert {c[0] for c in calls} == {
        "rank",
        "gap",
        "sales",
        "promotions",
        "inventory",
    } | ({"history"} if has_competitor else set())
    assert service._plan_once.await_count == (3 if has_competitor else 2)
    for call in calls:
        if call[0] in ("promotions", "inventory", "history"):
            assert call[1:] == (
                datetime(2026, 12, 9, 16, tzinfo=UTC),
                datetime(2026, 12, 16, 16, tzinfo=UTC),
            )
    prompt = service.chat_model.ainvoke.await_args.args[0]
    text = "\n".join(m.content for m in prompt)
    assert "排名商品证据" in text and "销售趋势证据" in text
    assert "query_promotions" in text and "query_inventory" in text
    assert "因果" in text
    if has_competitor:
        assert "关联竞品证据" in text and "历史价格证据" in text
        # 第三轮必须仍能看到首轮排名，不能只保留上一轮尾部工具结果。
        third_context = service._plan_once.await_args_list[2].args[0][1].content
        assert "排名商品证据" in third_context


def test_followup_completion_rejects_wrong_product_and_global_promotions():
    from app.domains.analysis.analysis_followup import complete_followup_plan

    required = [PlanStep(tool="query_promotions", args={"product_id": "correct"})]
    proposed = AnalysisPlan(
        steps=[
            PlanStep(tool="query_promotions"),
            PlanStep(tool="query_product_sales", args={"product_id": "wrong"}),
        ]
    )
    plan = complete_followup_plan(proposed, required, max_steps=6)
    assert plan.steps == required


def test_simple_ranking_does_not_trigger_diagnosis():
    from langchain_core.messages import ToolMessage

    from app.domains.analysis.analysis_followup import followup_steps

    messages = [
        HumanMessage(content="最近一周销量最差的商品是哪个"),
        AIMessage(
            content="",
            tool_calls=[{"id": "rank", "name": "rank_products_by_sales", "args": {}}],
        ),
        ToolMessage(
            tool_call_id="rank",
            name="rank_products_by_sales",
            content='{"ok":true,"data":{"items":[{"product_id":"p1"}]}}',
        ),
    ]
    assert followup_steps(messages[0].content, messages) == []


def test_pending_checks_force_partial_report():
    from app.domains.analysis.report_schemas import AnalysisReport, ReportStatus

    service = AnalysisAgentService.__new__(AnalysisAgentService)
    complete = AnalysisReport(
        query="测试", status=ReportStatus.complete, conclusion="已查询排名。"
    )
    with patch(
        "app.domains.analysis.analysis_agent_service.finalize_report",
        return_value=complete,
    ):
        report = asyncio.run(
            service._finalize_report(
                answer='{"conclusion":"已查询排名。","metrics":[],"sections":[]}',
                query="测试",
                tool_messages=[],
                records=[],
                thread_id="pending",
                pending_checks=["query_competitor_snapshots：关联竞品历史"],
            )
        )
    assert report.status == ReportStatus.partial
    assert "关联竞品历史" in report.sections[-1].text
    # 追加限制后仍满足公开报告契约。
    AnalysisReport.model_validate(report.model_dump())


def test_empty_ranking_does_not_invent_a_product():
    from langchain_core.messages import ToolMessage

    from app.domains.analysis.analysis_followup import followup_steps

    messages = [
        HumanMessage(content="最近一周销量最差的商品，看竞品并分析原因"),
        ToolMessage(
            tool_call_id="rank",
            name="rank_products_by_sales",
            content='{"ok":true,"is_empty":true,"data":{"items":[]}}',
        ),
    ]
    assert followup_steps(messages[0].content, messages) == []
