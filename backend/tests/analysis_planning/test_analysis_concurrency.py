"""慢数据库与取消清理回归，不访问真实数据库和模型。"""

import asyncio
import threading
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.domains.analysis.agent_tools import ToolCallGuard
from app.domains.analysis.concurrency import run_sync_complete


def test_sync_work_does_not_block_loop_and_cancellation_waits():
    async def run():
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def slow_database():
            entered.set()
            release.wait(2)
            finished.set()

        task = asyncio.create_task(run_sync_complete(slow_database))
        try:
            deadline = time.monotonic() + 1
            while not entered.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert entered.is_set()
            assert not finished.is_set()  # 事件循环在慢查询期间仍能前进。
            task.cancel()
            await asyncio.sleep(0.01)
            assert not task.done()  # 取消不提前释放线程持有的资源。
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()

    asyncio.run(run())


def test_tool_releases_connection_before_model_wait():
    guard = ToolCallGuard()
    release = MagicMock()
    guard.after_call = release
    guard.invoke("query_products", {}, lambda: {"data": []})
    release.assert_called_once()
    # 异常出口同样归还连接。
    with patch.object(guard, "_invoke", side_effect=RuntimeError("database failed")):
        with pytest.raises(RuntimeError):
            guard.invoke("query_products", {}, lambda: {})
    assert release.call_count == 2


def test_stream_releases_auth_connection_and_uses_short_completion_transaction():
    from app.api.routes import analysis_agent as route
    from app.models import AnalysisAgentRequest

    async def run():
        auth_session = AsyncMock()
        completion = AsyncMock()
        user = SimpleNamespace(id=uuid.uuid4(), is_superuser=False)
        conversation = SimpleNamespace(id=uuid.uuid4())
        request = MagicMock()
        observed = []

        async def stream(**kwargs):
            auth_session.close.assert_awaited_once()
            observed.append(kwargs["owner_id"])
            yield {"event": "start", "data": {}}
            # 模拟模型等待；此时尚未获取完成事务。
            completion.execute.assert_not_awaited()
            await asyncio.sleep(0)
            yield {"event": "done", "data": {"answer": "ok"}}

        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=completion)
        manager.__aexit__ = AsyncMock(return_value=False)
        with (
            patch.object(route, "_get_agent_context", AsyncMock(return_value=(conversation, MagicMock(), "thread"))),
            patch.object(route, "_session_target_from_conversation", return_value=None),
            patch.object(route, "Session"),
            patch.object(route, "async_session_maker", return_value=manager),
            patch.object(route.analysis_agent_service, "stream", stream),
        ):
            response = await route.stream_analysis_agent(
                request=request, session=auth_session, current_user=user,
                body=AnalysisAgentRequest(session_id=conversation.id, query="分析"),
            )
            frames = [frame async for frame in response.body_iterator]
        assert observed == [user.id]
        assert "event: done" in frames[-1]
        completion.execute.assert_awaited_once()
        completion.commit.assert_awaited_once()
        auth_session.commit.assert_not_awaited()

    asyncio.run(run())


def test_cancelling_tool_node_waits_for_database_thread():
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool
    from langgraph.graph import END, START, MessagesState, StateGraph

    from app.domains.analysis.date_tools import date_checked_tools

    async def run():
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        @tool
        def slow_query() -> str:
            """模拟正在执行的数据库查询。"""
            entered.set()
            release.wait(2)
            finished.set()
            return "ok"

        context = MagicMock()
        context.normalize_args.side_effect = lambda name, args: args
        execute = date_checked_tools([slow_query], lambda messages: context)
        builder = StateGraph(MessagesState)
        builder.add_node("tools", execute)
        builder.add_edge(START, "tools")
        builder.add_edge("tools", END)
        graph = builder.compile()
        task = asyncio.create_task(graph.ainvoke({"messages": [AIMessage(
            content="", tool_calls=[{"name": "slow_query", "args": {}, "id": "query-1"}],
        )]}))
        try:
            deadline = time.monotonic() + 1
            while not entered.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            if task.done():
                await task
            assert entered.is_set()
            task.cancel()
            await asyncio.sleep(0.01)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()

    asyncio.run(run())


def test_slow_stream_database_does_not_block_another_http_request():
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.routes import analysis_agent as route
    from app.models import AnalysisAgentRequest

    async def run():
        entered, release = threading.Event(), threading.Event()
        user = SimpleNamespace(id=uuid.uuid4(), is_superuser=False)
        conversation = SimpleNamespace(id=uuid.uuid4())
        app = FastAPI()

        def slow_target(*_args, **_kwargs):
            entered.set()
            release.wait(2)

        async def fake_stream(**_kwargs):
            yield {"event": "start", "data": {}}

        @app.post("/analysis")
        async def analysis():
            return await route.stream_analysis_agent(
                request=MagicMock(), session=AsyncMock(), current_user=user,
                body=AnalysisAgentRequest(session_id=conversation.id, query="分析"),
            )

        @app.get("/probe")
        async def probe():
            return {"ok": True}

        with (
            patch.object(route, "_get_agent_context", AsyncMock(return_value=(conversation, MagicMock(), "thread"))),
            patch.object(route, "_session_target_from_conversation", slow_target),
            patch.object(route, "Session"),
            patch.object(route.analysis_agent_service, "stream", fake_stream),
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                started = time.monotonic()
                task = asyncio.create_task(client.post("/analysis"))
                try:
                    while not entered.is_set() and time.monotonic() - started < 1:
                        await asyncio.sleep(0.005)
                    assert entered.is_set()
                    response = await client.get("/probe")
                    assert response.json() == {"ok": True}
                    assert time.monotonic() - started < 1
                    assert not task.done()
                finally:
                    release.set()
                response = await task
                assert response.status_code == 200
                assert "event: start" in response.text

    asyncio.run(run())
