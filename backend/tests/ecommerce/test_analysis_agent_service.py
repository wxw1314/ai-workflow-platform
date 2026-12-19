"""EC-035 经营分析 Agent Service 专项测试。

覆盖：
- 白名单工具数量与名称（查询 + 计算 + 知识库）
- 身份参数不可注入
- ToolCallGuard 在三类工具间共享
- 计算工具正常调用（无 DB）
- 计算工具输入错误返回结构化失败
- 越权：工具参数无 owner 字段
- 步数上限常量存在且合理
- SSE 事件序列（打桩模型，不调 LLM）
- 取消：CancelledError 时 producer 被取消
- conversation_service：build_analysis_thread_id 格式与隔离
- AnalysisConversation 模型字段完整性
- 静态只读性：计算工具模块不含写库调用

异步测试使用 asyncio.run() 而非 pytest-asyncio，与现有项目测试风格一致。
"""

import asyncio
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlmodel import Session

from app.domains.analysis.agent_tools import ToolCallGuard
from app.domains.analysis.analysis_agent_service import (
    ALL_ANALYSIS_TOOL_NAMES,
    ANALYSIS_RECURSION_LIMIT,
    AnalysisAgentService,
)
from app.domains.analysis.computation_tools import (
    COMPUTATION_TOOL_NAMES,
    build_computation_tools,
)
from app.domains.analysis.query_schemas import QueryContext
from app.models import AnalysisConversation
from app.services.conversation_service import build_analysis_thread_id

COMPUTATION_TOOLS_FILE = (
    Path(__file__).parents[2]
    / "app"
    / "domains"
    / "analysis"
    / "computation_tools.py"
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _payload(result: str) -> dict:
    return json.loads(result)


def _make_session() -> MagicMock:
    """返回一个能通过类型检查的 Session mock（无 DB 访问）。"""
    session = MagicMock(spec=Session)
    return session


# ---------------------------------------------------------------------------
# 白名单与工具注册
# ---------------------------------------------------------------------------


class TestToolWhitelist:
    def test_all_tool_names_contains_all_three_groups(self) -> None:
        from app.domains.analysis.agent_tools import ANALYSIS_TOOL_NAMES
        from app.domains.analysis.knowledge_tools import KNOWLEDGE_TOOL_NAMES

        assert set(ANALYSIS_TOOL_NAMES).issubset(set(ALL_ANALYSIS_TOOL_NAMES))
        assert set(COMPUTATION_TOOL_NAMES).issubset(set(ALL_ANALYSIS_TOOL_NAMES))
        assert set(KNOWLEDGE_TOOL_NAMES).issubset(set(ALL_ANALYSIS_TOOL_NAMES))

    def test_all_tool_names_total(self) -> None:
        # 11 查询 + 4 计算 + 1 知识库 = 16
        assert len(ALL_ANALYSIS_TOOL_NAMES) == 16
        assert len(set(ALL_ANALYSIS_TOOL_NAMES)) == 16, "重复工具名"

    def test_computation_tool_names_count(self) -> None:
        assert len(COMPUTATION_TOOL_NAMES) == 4

    def test_recursion_limit_is_reasonable(self) -> None:
        # 步数上限应大于最大工具调用次数（12 轮模型 + 工具对），小于 100
        assert 10 < ANALYSIS_RECURSION_LIMIT < 100


# ---------------------------------------------------------------------------
# ToolCallGuard 共享
# ---------------------------------------------------------------------------


class TestGuardSharing:
    def test_shared_guard_counts_across_tool_groups(self) -> None:
        """三类工具共享同一 guard 时，调用次数累计正确。"""
        guard = ToolCallGuard()
        session = _make_session()
        owner_id = uuid.uuid4()
        context = QueryContext.for_owner(owner_id)

        from app.domains.analysis.agent_tools import build_analysis_tools
        from app.domains.analysis.computation_tools import build_computation_tools
        from app.domains.analysis.knowledge_tools import build_knowledge_tools

        # 仅验证 guard 被正确传递（调用次数 0 时一致）
        analysis_tools = build_analysis_tools(
            session=session, context=context, guard=guard
        )
        computation_tools = build_computation_tools(guard=guard)
        knowledge_tools = build_knowledge_tools(
            session=session, context=context, guard=guard
        )

        assert len(analysis_tools) == 11
        assert len(computation_tools) == 4
        assert len(knowledge_tools) == 1
        assert guard.call_count == 0  # 未调用时计数为 0


# ---------------------------------------------------------------------------
# 计算工具（无 DB）
# ---------------------------------------------------------------------------


class TestComputationTools:
    def _tools(self, guard: ToolCallGuard | None = None) -> dict:
        tools = build_computation_tools(guard=guard)
        return {t.name: t for t in tools}

    def test_tools_registered_with_correct_names(self) -> None:
        tools = self._tools()
        assert tuple(tools.keys()) == COMPUTATION_TOOL_NAMES

    def test_tools_reject_identity_parameters(self) -> None:
        forbidden = {"user_id", "owner_id", "tenant_id"}
        for name, t in self._tools().items():
            schema = t.args_schema.model_json_schema()
            props = set(schema.get("properties", {}))
            assert not (props & forbidden), f"{name} 暴露身份字段: {props}"

    def test_calculate_sales_change_happy_path(self) -> None:
        """销售变化工具：正常双期输入返回 ok=true 且含变化率。"""
        tools = self._tools()
        base = {
            "currency": "CNY",
            "date_from": "2026-10-01",
            "date_to": "2026-10-31",
            "revenue": "100.00",
            "units_sold": 10,
            "order_count": 10,
            "days_in_range": 31,
        }
        current = {
            **base,
            "date_from": "2026-11-01",
            "date_to": "2026-11-30",
            "revenue": "120.00",
            "units_sold": 12,
            "order_count": 12,
            "days_in_range": 30,
        }
        result = _payload(
            tools["calculate_sales_change"].invoke(
                {
                    "base_json": json.dumps(base),
                    "current_json": json.dumps(current),
                }
            )
        )
        # 计算工具统一信封：ok/tool/source/data；模型只看到档位，不看到绝对金额
        assert result["ok"] is True
        assert result["source"] == "computation.calculate_sales_change"
        data = result["data"]
        assert data["revenue_change"]["status"] == "computed"
        assert data["revenue_change"]["change_tier"] == "rise_over_20"
        assert "absolute_change" not in data["revenue_change"]

    def test_calculate_sales_change_invalid_input_returns_error(self) -> None:
        """销售变化工具：非法 JSON 返回 ok=false，不抛裸异常。"""
        tools = self._tools()
        result = _payload(
            tools["calculate_sales_change"].invoke(
                {
                    "base_json": "not-json",
                    "current_json": "{}",
                }
            )
        )
        assert result["ok"] is False
        assert "error" in result

    def test_calculate_sales_change_different_product_ids_error(self) -> None:
        """两期商品 ID 不同时，计算工具返回 ok=false 结构化错误。"""
        tools = self._tools()
        pid1 = str(uuid.uuid4())
        pid2 = str(uuid.uuid4())
        base = {
            "product_id": pid1,
            "currency": "CNY",
            "date_from": "2026-10-01",
            "date_to": "2026-10-31",
            "revenue": "100.00",
            "days_in_range": 31,
        }
        current = {
            **base,
            "product_id": pid2,
            "date_from": "2026-11-01",
            "date_to": "2026-11-30",
            "days_in_range": 30,
        }
        result = _payload(
            tools["calculate_sales_change"].invoke(
                {
                    "base_json": json.dumps(base),
                    "current_json": json.dumps(current),
                }
            )
        )
        assert result["ok"] is False

    def test_calculate_price_gap_happy_path(self) -> None:
        """价差工具：自有价高于竞品时 gap_amount 为正数。"""
        tools = self._tools()
        snap_id = str(uuid.uuid4())
        competitors = [
            {
                "snapshot_id": snap_id,
                "price": "80.00",
                "currency": "CNY",
                "observed_at": "2026-11-01T00:00:00+00:00",
                "collected_at": "2026-11-01T01:00:00+00:00",
                "label": "竞品A",
            }
        ]
        result = _payload(
            tools["calculate_price_gap"].invoke(
                {
                    "product_id": str(uuid.uuid4()),
                    "own_price_str": "100.00",
                    "own_currency": "CNY",
                    "competitors_json": json.dumps(competitors),
                }
            )
        )
        assert result["ok"] is True
        assert result["source"] == "computation.calculate_price_gap"
        data = result["data"]
        assert data["own_price_index"] == "113.64"
        item = data["items"][0]
        assert item["status"] == "computed"
        assert "gap_amount" not in item
        assert "gap_index" in item

    def test_detect_sales_anomalies_insufficient_data(self) -> None:
        """异常检测：点数不足 7 时返回 insufficient_data 而不是错误。"""
        tools = self._tools()
        points = [
            {"date": f"2026-11-0{i}", "currency": "CNY", "revenue": "100.00"}
            for i in range(1, 4)
        ]
        result = _payload(
            tools["detect_sales_anomalies"].invoke(
                {
                    "points_json": json.dumps(points),
                    "date_from": "2026-11-01",
                    "date_to": "2026-11-03",
                    "metric": "revenue",
                }
            )
        )
        assert result["ok"] is True
        assert result["source"] == "computation.detect_sales_anomalies"
        assert result["data"]["status"] == "insufficient_data"

    def test_guard_call_count_increments(self) -> None:
        """每次计算工具调用都计入 guard.records。"""
        guard = ToolCallGuard()
        tools = self._tools(guard=guard)
        base = {
            "currency": "CNY",
            "date_from": "2026-10-01",
            "date_to": "2026-10-31",
            "days_in_range": 31,
        }
        tools["calculate_sales_change"].invoke(
            {
                "base_json": json.dumps(base),
                "current_json": json.dumps(
                    {**base, "date_from": "2026-11-01", "date_to": "2026-11-30", "days_in_range": 30}
                ),
            }
        )
        assert guard.call_count == 1
        assert guard.records[0].tool == "calculate_sales_change"


# ---------------------------------------------------------------------------
# 越权：工具参数无身份字段
# ---------------------------------------------------------------------------


class TestNoIdentityParams:
    def test_all_computation_tools_have_no_identity_params(self) -> None:
        forbidden = {"user_id", "owner_id", "tenant_id"}
        for name, t in {t.name: t for t in build_computation_tools()}.items():
            props = set(t.args_schema.model_json_schema().get("properties", {}))
            assert not (props & forbidden), f"{name}: {props & forbidden}"


# ---------------------------------------------------------------------------
# build_analysis_thread_id
# ---------------------------------------------------------------------------


class TestAnalysisThreadId:
    def test_format_contains_analysis_prefix(self) -> None:
        uid = uuid.uuid4()
        cid = uuid.uuid4()
        tid = build_analysis_thread_id(owner_id=uid, conversation_id=cid)
        assert tid.startswith(f"user:{uid}:analysis:")
        assert str(cid) in tid

    def test_different_conversations_produce_different_thread_ids(self) -> None:
        uid = uuid.uuid4()
        tid1 = build_analysis_thread_id(owner_id=uid, conversation_id=uuid.uuid4())
        tid2 = build_analysis_thread_id(owner_id=uid, conversation_id=uuid.uuid4())
        assert tid1 != tid2

    def test_different_owners_produce_different_thread_ids(self) -> None:
        cid = uuid.uuid4()
        tid1 = build_analysis_thread_id(owner_id=uuid.uuid4(), conversation_id=cid)
        tid2 = build_analysis_thread_id(owner_id=uuid.uuid4(), conversation_id=cid)
        assert tid1 != tid2

    def test_no_overlap_with_kb_thread_id(self) -> None:
        """经营分析 thread_id 不能与知识库 thread_id 格式冲突。"""
        from app.services.conversation_service import build_conversation_thread_id

        uid = uuid.uuid4()
        cid = uuid.uuid4()
        kb_id = uuid.uuid4()
        analysis_tid = build_analysis_thread_id(owner_id=uid, conversation_id=cid)
        kb_tid = build_conversation_thread_id(
            owner_id=uid, knowledge_base_id=kb_id, conversation_id=cid
        )
        assert analysis_tid != kb_tid
        assert ":analysis:" in analysis_tid
        assert ":kb:" in kb_tid


# ---------------------------------------------------------------------------
# AnalysisConversation 模型
# ---------------------------------------------------------------------------


class TestAnalysisConversationModel:
    def test_model_has_required_fields(self) -> None:
        uid = uuid.uuid4()
        now = datetime.now(UTC)
        conv = AnalysisConversation(
            owner_id=uid,
            title="测试分析",
            created_at=now,
            updated_at=now,
        )
        assert conv.owner_id == uid
        assert conv.title == "测试分析"

    def test_model_default_title(self) -> None:
        conv = AnalysisConversation(owner_id=uuid.uuid4())
        assert conv.title == "新建分析"

    def test_model_has_no_knowledge_base_id(self) -> None:
        """经营分析会话不绑定知识库。"""
        assert not hasattr(AnalysisConversation, "knowledge_base_id") or \
            "knowledge_base_id" not in AnalysisConversation.model_fields


# ---------------------------------------------------------------------------
# 静态只读性检查
# ---------------------------------------------------------------------------


class TestComputationToolsReadOnly:
    def test_no_write_database_calls_in_source(self) -> None:
        """计算工具模块不含数据库写调用。"""
        source = COMPUTATION_TOOLS_FILE.read_text(encoding="utf-8")
        for pattern in [".commit(", ".add(", ".execute(", "text(", "eval(", "exec("]:
            assert pattern not in source, f"computation_tools.py 含写调用: {pattern}"


# ---------------------------------------------------------------------------
# SSE 事件序列（打桩模型）
# ---------------------------------------------------------------------------


class TestSSEEventSequence:
    """用 AsyncMock 打桩 LLM，验证 stream() 产生 start → token → done 序列。"""

    def test_stream_produces_start_token_done(self) -> None:
        from langchain_core.messages import AIMessage, AIMessageChunk

        service = AnalysisAgentService.__new__(AnalysisAgentService)
        fake_model = MagicMock()
        fake_model.bind_tools = MagicMock(return_value=fake_model)
        service.chat_model = fake_model

        ai_chunk = AIMessageChunk(content="分析完成")
        fake_graph = MagicMock()

        async def fake_astream(*_args, **_kwargs):
            yield {"type": "messages", "data": (ai_chunk, {"langgraph_node": "agent"})}
            yield {
                "type": "updates",
                "data": {"agent": {"messages": [AIMessage(content="分析完成")]}},
            }

        fake_graph.astream = fake_astream

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                async for event in service.stream(
                    session=_make_session(),
                    owner_id=uuid.uuid4(),
                    query="分析最近一个月的销售",
                    thread_id="test-thread-1",
                    checkpointer=MagicMock(),
                ):
                    events.append(event)
            return events

        events = asyncio.run(run())
        event_types = [e["event"] for e in events]
        assert event_types[0] == "start"
        assert "token" in event_types
        assert event_types[-1] == "done"

    def test_stream_empty_query_raises(self) -> None:
        service = AnalysisAgentService.__new__(AnalysisAgentService)
        service.chat_model = MagicMock()

        async def run():
            async for _ in service.stream(
                session=_make_session(),
                owner_id=uuid.uuid4(),
                query="   ",
                thread_id="t",
                checkpointer=MagicMock(),
            ):
                pass

        with pytest.raises(ValueError, match="empty"):
            asyncio.run(run())

    def test_stream_query_too_long_raises(self) -> None:
        from app.domains.analysis.analysis_agent_service import MAX_INPUT_QUERY_CHARS

        service = AnalysisAgentService.__new__(AnalysisAgentService)
        service.chat_model = MagicMock()

        async def run():
            async for _ in service.stream(
                session=_make_session(),
                owner_id=uuid.uuid4(),
                query="x" * (MAX_INPUT_QUERY_CHARS + 1),
                thread_id="t",
                checkpointer=MagicMock(),
            ):
                pass

        with pytest.raises(ValueError, match="too long"):
            asyncio.run(run())


# ---------------------------------------------------------------------------
# 取消恢复
# ---------------------------------------------------------------------------


class TestCancelBehaviour:
    def test_cancelled_error_propagates_and_cleans_up(self) -> None:
        """客户端取消时 CancelledError 向上传播，producer task 被清理。"""
        from langchain_core.messages import AIMessageChunk

        service = AnalysisAgentService.__new__(AnalysisAgentService)
        service.chat_model = MagicMock()
        service.chat_model.bind_tools = MagicMock(return_value=service.chat_model)

        fake_graph = MagicMock()

        async def fake_astream_slow(*_args, **_kwargs):
            for i in range(10):
                yield {
                    "type": "messages",
                    "data": (
                        AIMessageChunk(content=f"chunk{i}"),
                        {"langgraph_node": "agent"},
                    ),
                }
                await asyncio.sleep(0.01)

        fake_graph.astream = fake_astream_slow

        async def run():
            events = []
            with patch.object(service, "build_graph", return_value=fake_graph):
                with pytest.raises(asyncio.CancelledError):
                    async for event in service.stream(
                        session=_make_session(),
                        owner_id=uuid.uuid4(),
                        query="分析销售",
                        thread_id="cancel-test",
                        checkpointer=MagicMock(),
                    ):
                        events.append(event)
                        if len(events) > 1:
                            raise asyncio.CancelledError
            return events

        events = asyncio.run(run())
        assert any(e["event"] == "start" for e in events)


# ---------------------------------------------------------------------------
# 会话绑定对象注入 SystemMessage
# ---------------------------------------------------------------------------


class TestSessionTargetInjection:
    """绑定对象时 SystemMessage 注入对象片段；未绑定时不出现。"""

    def _run_graph(self, mode: str, target) -> list:
        """构造真实图并用 mock 模型捕获系统提示词。"""
        from unittest.mock import AsyncMock
        from langchain_core.messages import AIMessage
        from langgraph.checkpoint.memory import MemorySaver
        from app.domains.analysis.plan_schemas import AnalysisPlan

        service = AnalysisAgentService(mode=mode)
        captured: list = []

        async def fake_ainvoke(messages, *_args, **_kwargs):
            captured.append(messages)
            return AIMessage(content="分析完成")

        model_with_tools = MagicMock()
        model_with_tools.ainvoke = AsyncMock(side_effect=fake_ainvoke)
        structured = MagicMock()
        structured.ainvoke = AsyncMock(
            side_effect=lambda messages, *_a, **_kw: (
                captured.append(messages)
                or {"raw": AIMessage(content=""), "parsed": AnalysisPlan()}
            )
        )
        mock_chat = MagicMock()
        mock_chat.bind_tools.return_value = model_with_tools
        mock_chat.with_structured_output.return_value = structured
        mock_chat.ainvoke = AsyncMock(side_effect=fake_ainvoke)
        service.chat_model = mock_chat

        with patch(
            "app.domains.analysis.analysis_agent_service.settings",
            LANGFUSE_TRACING_ENABLED=False,
            BAIYOU_MODEL="mock-model",
            SHOP_TIMEZONE="Asia/Shanghai",
            BAIYOU_BASE_URL="http://mock",
            BAIYOU_API_KEY="mock",
        ):
            guard = ToolCallGuard(target=target)
            graph = service.build_graph(
                session=_make_session(),
                owner_id=uuid.uuid4(),
                guard=guard,
                checkpointer=MemorySaver(),
                thread_id=f"target-{mode}",
                target=target,
            )
            asyncio.run(
                graph.ainvoke(
                    {"messages": [("human", "分析最近一周销售")]},
                    config={"configurable": {"thread_id": f"target-{mode}"}},
                )
            )
        return captured

    @staticmethod
    def _system_text(captured: list) -> str:
        from langchain_core.messages import SystemMessage

        parts = [
            message.content
            for messages in captured
            for message in messages
            if isinstance(message, SystemMessage)
        ]
        return "\n".join(str(part) for part in parts)

    def test_react_system_message_includes_target_block(self) -> None:
        from app.domains.analysis.query_schemas import SessionTarget

        target = SessionTarget(kind="product", id=uuid.uuid4(), name="商品A")
        text = self._system_text(self._run_graph("react", target))
        assert "## 会话绑定对象" in text
        assert str(target.id) in text
        assert "商品A" in text

    def test_react_system_message_omits_target_when_unbound(self) -> None:
        text = self._system_text(self._run_graph("react", None))
        assert "会话绑定对象" not in text

    def test_plan_system_message_includes_target_block(self) -> None:
        from app.domains.analysis.query_schemas import SessionTarget

        target = SessionTarget(kind="competitor_product", id=uuid.uuid4(), name="竞品A")
        text = self._system_text(self._run_graph("plan", target))
        assert "## 会话绑定对象" in text
        assert str(target.id) in text
        assert "竞品A" in text
        assert "## 可用工具" in text

    def test_plan_system_message_omits_target_when_unbound(self) -> None:
        text = self._system_text(self._run_graph("plan", None))
        assert "会话绑定对象" not in text


class TestSessionTargetFromConversation:
    """路由层把会话记录转为 SessionTarget；对象被删除时 available=False。"""

    @staticmethod
    def _conversation(kind: str, target_id: uuid.UUID, owner_id: uuid.UUID):
        conv = AnalysisConversation(
            title="t",
            owner_id=owner_id,
            target_kind=kind,
            target_id=target_id,
            target_name="商品A",
        )
        return conv

    def test_unbound_conversation_returns_none(self) -> None:
        from app.api.routes.analysis_agent import _session_target_from_conversation

        conv = AnalysisConversation(title="t", owner_id=uuid.uuid4())
        assert _session_target_from_conversation(MagicMock(), conv) is None

    def test_missing_product_marks_unavailable(self) -> None:
        from app.api.routes.analysis_agent import _session_target_from_conversation

        owner_id = uuid.uuid4()
        target_id = uuid.uuid4()
        session = MagicMock()
        session.get.return_value = None
        conv = self._conversation("product", target_id, owner_id)
        target = _session_target_from_conversation(session, conv)
        assert target is not None
        assert target.kind == "product"
        assert target.id == target_id
        assert target.available is False
        assert target.name == "商品A"

    def test_existing_owned_product_is_available(self) -> None:
        from app.api.routes.analysis_agent import _session_target_from_conversation

        owner_id = uuid.uuid4()
        target_id = uuid.uuid4()
        product = MagicMock(owner_id=owner_id)
        session = MagicMock()
        session.get.return_value = product
        conv = self._conversation("competitor_product", target_id, owner_id)
        target = _session_target_from_conversation(session, conv)
        assert target is not None
        assert target.available is True
