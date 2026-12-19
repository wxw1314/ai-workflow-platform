"""报告修复调用与 ask() 路径：只修复结构损坏的 JSON，且最多一次。"""

import asyncio
import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from langchain_core.messages import AIMessage, AIMessageChunk

from app.domains.analysis.analysis_agent_service import AnalysisAgentService

_VALID_REPORT = json.dumps(
    {
        "conclusion": "销售额数据已核对。",
        "metrics": [],
        "sections": [
            {"kind": "limitation", "text": "未调用工具，暂无证据。", "evidence_ids": []}
        ],
    },
    ensure_ascii=False,
)

# 结构合法但无法构成报告：触发修复，而不是直接降级。
_BROKEN_REPORT = '分析进行中。{"conclusion": "", "metrics": []}'


def _make_service(repair_response: AIMessage | None) -> AnalysisAgentService:
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    fake_model = MagicMock()
    fake_model.bind_tools = MagicMock(return_value=fake_model)
    fake_model.ainvoke = AsyncMock(return_value=repair_response)
    service.chat_model = fake_model
    return service


async def _collect(service: AnalysisAgentService, answer: str, query: str = "销量如何？"):
    ai_chunk = AIMessageChunk(content=answer)
    ai_message = AIMessage(content=answer)
    fake_graph = MagicMock()

    async def fake_astream(*_args, **_kwargs):
        yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
        yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

    fake_graph.astream = fake_astream
    events = []
    with patch.object(service, "build_graph", return_value=fake_graph):
        async for event in service.stream(
            session=MagicMock(),
            owner_id=uuid.uuid4(),
            query=query,
            thread_id="repair-test",
            checkpointer=MagicMock(),
        ):
            events.append(event)
    return events


def test_invalid_report_triggers_one_repair_call() -> None:
    service = _make_service(AIMessage(content=_VALID_REPORT))
    events = asyncio.run(_collect(service, _BROKEN_REPORT))

    assert service.chat_model.ainvoke.await_count == 1
    report_event = next(e for e in events if e["event"] == "report")
    assert report_event["data"]["report"]["conclusion"] == "销售额数据已核对。"
    assert events[-1]["event"] == "done"
    assert events[-1]["data"]["structured"] is True


def test_plain_prose_does_not_trigger_repair() -> None:
    service = _make_service(AIMessage(content=_VALID_REPORT))
    events = asyncio.run(_collect(service, "数据不足，无法给出结论。"))

    assert service.chat_model.ainvoke.await_count == 0
    assert all(e["event"] != "report" for e in events)
    assert events[-1]["data"]["structured"] is False


def test_failed_repair_degrades_without_second_attempt() -> None:
    service = _make_service(AIMessage(content="还是无法修复。"))
    events = asyncio.run(_collect(service, _BROKEN_REPORT))

    assert service.chat_model.ainvoke.await_count == 1
    assert all(e["event"] != "report" for e in events)
    assert events[-1]["data"]["structured"] is False


def test_ask_returns_report_payload() -> None:
    service = _make_service(None)
    from langchain_core.messages import HumanMessage

    fake_graph = MagicMock()
    fake_graph.ainvoke = AsyncMock(
        return_value={
            "messages": [HumanMessage(content="销量如何？"), AIMessage(content=_VALID_REPORT)]
        }
    )
    with patch.object(service, "build_graph", return_value=fake_graph):
        result = asyncio.run(
            service.ask(
                session=MagicMock(),
                owner_id=uuid.uuid4(),
                query="销量如何？",
                thread_id="ask-test",
                checkpointer=MagicMock(),
            )
        )

    assert result["answer"] == _VALID_REPORT
    assert result["report"] is not None
    assert result["report"]["status"] == "degraded"
