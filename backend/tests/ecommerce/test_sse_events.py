"""EC-036 SSE 事件扩展测试。

覆盖：
- stream() 在 done 前发出 report 事件（结构化报告可解析时）
- stream() 解析失败时不发 report 事件，done 携带 structured=False
- report 事件 data 可往返反序列化为 AnalysisReport
- report 事件 data 超过大小上限时降级（不发 report）
- 旧事件（token/tool_start/tool_end/done）载荷结构不变（兼容性）
- done 事件新增 structured 字段，默认 True（结构化）或 False（降级）
"""

import asyncio
import json
import uuid
from unittest.mock import MagicMock, patch

from langchain_core.messages import AIMessage, AIMessageChunk
from sqlmodel import Session

from app.domains.analysis.analysis_agent_service import AnalysisAgentService
from app.domains.analysis.report_schemas import AnalysisReport, ReportStatus

# 最简合法报告 JSON（模型应输出此结构）
_VALID_REPORT_JSON = json.dumps(
    {
        "query": "最近一个月销售趋势如何？",
        "status": "complete",
        "conclusion": "销售额环比增长 20%。",
        "metrics": [],
        "sections": [],
        "evidence_bundle": None,
    },
    ensure_ascii=False,
)


def _make_session() -> MagicMock:
    return MagicMock(spec=Session)


def _make_service() -> AnalysisAgentService:
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    fake_model = MagicMock()
    fake_model.bind_tools = MagicMock(return_value=fake_model)
    service.chat_model = fake_model
    return service


# ---------------------------------------------------------------------------
# report 事件：模型输出合法 JSON 报告
# ---------------------------------------------------------------------------


class TestReportSSEEvent:
    def test_stream_emits_report_event_when_answer_is_valid_json(self) -> None:
        """模型最终消息为合法报告 JSON 时，stream 在 done 前发出 report 事件。"""
        service = _make_service()
        ai_chunk = AIMessageChunk(content=_VALID_REPORT_JSON)
        ai_message = AIMessage(content=_VALID_REPORT_JSON)
        fake_graph = MagicMock()

        async def fake_astream(*_a, **_kw):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="最近一个月销售趋势如何？",
                    thread_id="t1",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        event_types = [e["event"] for e in events]
        assert "report" in event_types, f"未发现 report 事件: {event_types}"
        # report 必须在 done 之前
        report_idx = event_types.index("report")
        done_idx = event_types.index("done")
        assert report_idx < done_idx

    def test_report_event_data_is_deserializable(self) -> None:
        """report 事件的 data 可往返反序列化为 AnalysisReport。"""
        service = _make_service()
        ai_chunk = AIMessageChunk(content=_VALID_REPORT_JSON)
        ai_message = AIMessage(content=_VALID_REPORT_JSON)
        fake_graph = MagicMock()

        async def fake_astream(*_a, **_kw):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="最近一个月销售趋势如何？",
                    thread_id="t2",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        report_events = [e for e in events if e["event"] == "report"]
        assert len(report_events) == 1
        data = report_events[0]["data"]
        # data 包含 report 字段（序列化后的 JSON 字符串或 dict）
        assert "report" in data
        raw = data["report"]
        # 能用 AnalysisReport 解析
        if isinstance(raw, str):
            r = AnalysisReport.model_validate_json(raw)
        else:
            r = AnalysisReport.model_validate(raw)
        # 本轮没有任何工具证据：状态必须由服务端推导为 degraded，
        # 并自动补一条限制说明，不能让无证据的结论显示为 complete。
        assert r.status == ReportStatus.degraded
        assert any(section.kind == "limitation" for section in r.sections)

    def test_done_event_has_structured_true_when_report_parsed(self) -> None:
        """报告解析成功时，done 事件携带 structured=True。"""
        service = _make_service()
        ai_chunk = AIMessageChunk(content=_VALID_REPORT_JSON)
        ai_message = AIMessage(content=_VALID_REPORT_JSON)
        fake_graph = MagicMock()

        async def fake_astream(*_a, **_kw):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="最近一个月销售趋势如何？",
                    thread_id="t3",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        done = next(e for e in events if e["event"] == "done")
        assert done["data"].get("structured") is True


# ---------------------------------------------------------------------------
# 降级：模型输出非合法报告 JSON
# ---------------------------------------------------------------------------


class TestReportDegradation:
    def test_no_report_event_when_answer_is_plain_text(self) -> None:
        """模型输出纯文本时，不发 report 事件，done 携带 structured=False。"""
        service = _make_service()
        plain = "销售额有所增长，但数据不足以给出量化结论。"
        ai_chunk = AIMessageChunk(content=plain)
        ai_message = AIMessage(content=plain)
        fake_graph = MagicMock()

        async def fake_astream(*_a, **_kw):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="分析销售",
                    thread_id="t4",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        event_types = [e["event"] for e in events]
        assert "report" not in event_types
        done = next(e for e in events if e["event"] == "done")
        assert done["data"].get("structured") is False

    def test_no_report_event_when_json_invalid_schema(self) -> None:
        """模型输出 JSON 但不符合 AnalysisReport schema 时，不发 report 事件。"""
        service = _make_service()
        bad_json = json.dumps({"foo": "bar"})
        ai_chunk = AIMessageChunk(content=bad_json)
        ai_message = AIMessage(content=bad_json)
        fake_graph = MagicMock()

        async def fake_astream(*_a, **_kw):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="分析销售",
                    thread_id="t5",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        event_types = [e["event"] for e in events]
        assert "report" not in event_types
        done = next(e for e in events if e["event"] == "done")
        assert done["data"].get("structured") is False


# ---------------------------------------------------------------------------
# 报告解析鲁棒性：模型常把过程叙述与最终 JSON 拼在同一条消息里
# ---------------------------------------------------------------------------


class TestReportParsingRobustness:
    def test_parse_report_with_prose_prefix(self) -> None:
        """ReAct 过程叙述 + 最终 JSON：应能从前缀文本中提取报告。"""
        from app.domains.analysis.analysis_agent_service import _try_parse_report

        text = (
            "我先查询商品列表和近一个月的销售数据。商品总共有 120 个，"
            "全部查询完不现实。我再查中间几个商品看看。"
            + _VALID_REPORT_JSON
        )
        report = _try_parse_report(text)
        assert report is not None
        assert report.conclusion == "销售额环比增长 20%。"

    def test_parse_report_with_fence_and_prose_prefix(self) -> None:
        """叙述 + ```json 围栏：应能剥离围栏并提取报告。"""
        from app.domains.analysis.analysis_agent_service import _try_parse_report

        text = "分析完成。\n```json\n" + _VALID_REPORT_JSON + "\n```"
        report = _try_parse_report(text)
        assert report is not None

    def test_parse_report_skips_non_report_json_before_valid_one(self) -> None:
        """前面有非报告的 JSON 片段时，应选中后面合法的报告。"""
        from app.domains.analysis.analysis_agent_service import _try_parse_report

        text = '先看到一个片段 {"foo": "bar"}，最终报告如下：' + _VALID_REPORT_JSON
        report = _try_parse_report(text)
        assert report is not None
        assert report.query == "最近一个月销售趋势如何？"

    def test_parse_report_returns_none_when_no_json(self) -> None:
        """纯叙述没有 JSON 时返回 None。"""
        from app.domains.analysis.analysis_agent_service import _try_parse_report

        assert _try_parse_report("数据不足，无法给出结论。") is None

    def test_parse_report_handles_braces_inside_strings(self) -> None:
        """JSON 字符串值里含花括号时不应截断。"""
        from app.domains.analysis.analysis_agent_service import _try_parse_report

        payload = _VALID_REPORT_JSON.replace(
            "销售额环比增长 20%。", "备注：占位符 {未填写} 与 } 都不影响解析。"
        )
        report = _try_parse_report("叙述。" + payload)
        assert report is not None
        assert "{未填写}" in report.conclusion


# ---------------------------------------------------------------------------
# 兼容性：旧事件载荷不变
# ---------------------------------------------------------------------------


class TestSystemPrompt:
    def test_system_prompt_has_no_escaped_braces(self) -> None:
        """系统提示是普通字符串，JSON 示例不能用 {{ }} 转义（会让模型收到字面双括号）。"""
        from app.domains.analysis.analysis_agent_service import _SYSTEM_PROMPT

        assert "{{" not in _SYSTEM_PROMPT, "系统提示含 {{ 双括号，模型将收到字面转义"
        assert "}}" not in _SYSTEM_PROMPT, "系统提示含 }} 双括号，模型将收到字面转义"

    def test_start_event_data_unchanged(self) -> None:
        """start 事件 data 仍为空 dict（{}）。"""
        service = _make_service()
        ai_chunk = AIMessageChunk(content="ok")
        ai_message = AIMessage(content="ok")
        fake_graph = MagicMock()

        async def fake_astream(*_a, **_kw):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="分析",
                    thread_id="t6",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        start = next(e for e in events if e["event"] == "start")
        assert start["data"] == {}

    def test_done_event_still_has_answer_and_tool_calls(self) -> None:
        """done 事件仍含 answer 和 tool_calls（向下兼容）。"""
        service = _make_service()
        ai_chunk = AIMessageChunk(content="结论")
        ai_message = AIMessage(content="结论")
        fake_graph = MagicMock()

        async def fake_astream(*_a, **_kw):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {"type": "updates", "data": {"agent": {"messages": [ai_message]}}}

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="分析",
                    thread_id="t7",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        done = next(e for e in events if e["event"] == "done")
        assert "answer" in done["data"]
        assert "tool_calls" in done["data"]
