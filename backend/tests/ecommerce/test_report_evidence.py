import asyncio
import json
from unittest.mock import MagicMock
from uuid import uuid4

from langchain_core.messages import ToolMessage

from app.domains.analysis.report_evidence import build_report_evidence


def test_sales_tool_evidence_keeps_scope_and_excludes_missing_data():
    product_id = str(uuid4())
    data = {
        "product_id": product_id,
        "date_from": "2026-12-01",
        "date_to": "2026-12-07",
        "days_in_range": 7,
        "days_with_orders": 2,
        "currency": "CNY",
        "total_revenue": "28.00",
        "total_units_sold": 3,
        "order_count": 2,
    }

    def result(data, name="query_product_sales"):
        return ToolMessage(
            name=name,
            tool_call_id=str(uuid4()),
            content=json.dumps({"ok": True, "source": "sales.aggregate", "data": data}),
        )

    bundle = build_report_evidence(
        [
            result(data),
            result({**data, "days_with_orders": 0}),
            result(data, "calculate_sales_change"),
        ]
    )
    assert bundle is not None
    assert {item.metric for item in bundle.items} == {
        "total_revenue",
        "total_units_sold",
        "order_count",
    }
    assert all(str(item.subject_id) == product_id for item in bundle.items)
    assert all(item.period is not None for item in bundle.items)


def test_competitor_snapshot_evidence_preserves_provenance_and_conflicts():
    snapshot_id = str(uuid4())
    competitor_id = str(uuid4())
    point = {
        "id": snapshot_id,
        "competitor_product_id": competitor_id,
        "price": "39.00",
        "list_price": None,
        "currency": "CNY",
        "rating": None,
        "review_count": None,
        "status": "ok",
        "observed_at": "2026-12-08T08:00:00Z",
        "source_updated_at": None,
        "collected_at": "2026-12-08T08:30:00Z",
        "source_type": "manual",
        "source_ref": None,
        "is_demo": False,
        "conflict": True,
    }
    message = ToolMessage(
        name="query_competitor_snapshots",
        tool_call_id="snapshot-query",
        content=json.dumps(
            {
                "ok": True,
                "source": "competitors.snapshots",
                "data": {"items": [point, point]},
            }
        ),
    )
    bundle = build_report_evidence([message])
    assert bundle is not None
    (item,) = bundle.items
    assert item.source is not None
    assert str(item.source.snapshot_id) == snapshot_id
    assert str(item.subject_id) == competitor_id
    assert item.collected_at.isoformat() == "2026-12-08T08:30:00+00:00"
    assert item.status == "conflict"


def test_stream_and_history_use_same_turn_evidence_and_drop_unverified_metrics():
    from langchain_core.messages import AIMessage, HumanMessage

    from app.api.routes.analysis_agent import extract_analysis_messages
    from app.domains.analysis.analysis_agent_service import AnalysisAgentService

    product_id = str(uuid4())
    tool_message = ToolMessage(
        name="query_product_sales",
        tool_call_id="sales-query",
        content=json.dumps(
            {
                "ok": True,
                "source": "sales.aggregate",
                "data": {
                    "product_id": product_id,
                    "date_from": "2026-12-01",
                    "date_to": "2026-12-07",
                    "days_in_range": 7,
                    "days_with_orders": 2,
                    "currency": "CNY",
                    "total_revenue": "28.00",
                    "total_units_sold": 3,
                    "order_count": 2,
                },
            }
        ),
    )
    raw = json.dumps(
        {
            "query": "销量怎么样？",
            "status": "complete",
            "conclusion": "销量数据如下。",
            "metrics": [
                {"name": "total_units_sold", "value": "3", "unit": "units"},
                {
                    "name": "total_revenue",
                    "value": "999",
                    "unit": "money",
                    "currency": "CNY",
                },
            ],
            "sections": [
                {"kind": "inference", "text": "推断", "evidence_ids": ["made-up"]}
            ],
            "evidence_bundle": None,
        }
    )
    history = extract_analysis_messages(
        [
            HumanMessage(content="first"),
            tool_message,
            AIMessage(content=raw),
            HumanMessage(content="second"),
            AIMessage(content=raw),
        ]
    )
    first, second = history[1]["report"], history[3]["report"]
    assert [metric["value"] for metric in first["metrics"]] == ["3"]
    assert (
        first["metrics"][0]["evidence_id"]
        == f"sales.{product_id}.2026-12-01.2026-12-07.total_units_sold"
    )
    assert first["sections"][0]["kind"] == "limitation"
    assert second["metrics"] == []
    assert second["evidence_bundle"] is None

    final = AIMessage(content=raw)

    async def graph_events(*_args, **_kwargs):
        yield {"type": "updates", "data": {"tools": {"messages": [tool_message]}}}
        yield {"type": "updates", "data": {"agent": {"messages": [final]}}}

    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service.build_graph = MagicMock(return_value=MagicMock(astream=graph_events))

    async def collect_events():
        return [
            item
            async for item in service.stream(
                session=MagicMock(),
                owner_id=uuid4(),
                query="销量怎么样？",
                thread_id="test-sales",
                checkpointer=MagicMock(),
            )
        ]

    events = asyncio.run(collect_events())
    streamed = next(
        item["data"]["report"] for item in events if item["event"] == "report"
    )
    assert streamed["evidence_bundle"] == first["evidence_bundle"]
    assert streamed["metrics"] == first["metrics"]
    assert events[-1]["event"] == "done"
