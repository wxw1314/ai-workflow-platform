"""Task 9: 历史回看、非流式与流式 token 水合测试。

覆盖：
- TokenAliasHydrator 分片跨别名输出无半截、不丢字，flush 释放暂留尾
- stream() 的 token 事件与 done.answer 出现真实 SKU 且无 s_xxxx 别名
- stream() 结束前加密保存本轮揭示表（turn_seq 递增）
- ask() 返回前水合 answer 与 report，并保存揭示表
- extract_analysis_messages 按轮次读取揭示行，历史恢复真实 SKU 与真实指标
- read_analysis_conversation_messages 按 thread_id + owner_id 加载揭示行并水合
"""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
import pytest
from sqlmodel import Session, select

from app.domains.analysis.analysis_agent_service import AnalysisAgentService
from app.domains.analysis.masking import (
    MaskingService,
    RevealEntry,
    TokenAliasHydrator,
    load_turn_reveals,
    save_turn_reveal,
)
from app.domains.analysis.masking_models import AnalysisTurnReveal
from app.models import User


@pytest.fixture(autouse=True)
def _cleanup_created_users(db: Session):
    """测试结束后删除本文件创建的临时用户，避免残留数据影响其他用例。"""
    yield
    from sqlmodel import delete, select

    users = db.exec(select(User).where(User.email.like("hyd-%@test.local"))).all()
    for user in users:
        db.delete(user)
    db.commit()


def _owner(db: Session) -> User:
    user = User(
        email=f"hyd-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _masking_with_alias(alias: str, sku: str) -> MaskingService:
    masking = MaskingService(None, None)
    masking.reveals.append(RevealEntry(kind="alias", alias=alias, sku=sku))
    return masking


# ---------------------------------------------------------------------------
# TokenAliasHydrator
# ---------------------------------------------------------------------------


class TestTokenAliasHydrator:
    def test_alias_split_across_chunks_is_hydrated_without_loss(self) -> None:
        hydrator = TokenAliasHydrator({"s_9c2f1a2b": "REAL-SKU-1"})
        first = hydrator.feed("商品 s_9c")
        # 暂留可能是别名前缀的尾部，不能发出半截别名
        assert first == "商品 "
        second = hydrator.feed("2f1a2b 表现很好")
        tail = hydrator.flush()
        assert second + tail == "REAL-SKU-1 表现很好"
        assert "s_9c" not in second + tail

    def test_flush_releases_pending_partial_alias(self) -> None:
        hydrator = TokenAliasHydrator({"s_9c2f1a2b": "REAL-SKU-1"})
        first = hydrator.feed("代码 s_9")
        assert first == "代码 "
        assert hydrator.flush() == "s_9"
        assert hydrator.flush() == ""

    def test_unknown_alias_like_token_passes_through(self) -> None:
        hydrator = TokenAliasHydrator({"s_9c2f1a2b": "REAL-SKU-1"})
        text = "编码 s_ffffffff 不是别名"
        assert hydrator.feed(text) + hydrator.flush() == text

    def test_alias_at_chunk_boundary_is_replaced(self) -> None:
        hydrator = TokenAliasHydrator({"s_9c2f1a2b": "REAL-SKU-1"})
        out = hydrator.feed("s_9c2f1a2b") + hydrator.feed("，销量稳定") + hydrator.flush()
        assert out == "REAL-SKU-1，销量稳定"


# ---------------------------------------------------------------------------
# stream() / ask() 水合
# ---------------------------------------------------------------------------


def _stream_service(alias: str, sku: str, chunks: list[str], final_text: str):
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service.chat_model = MagicMock()

    def fake_build_graph(*, guard, **_kwargs):
        guard.bind_masking(_masking_with_alias(alias, sku))
        fake_graph = MagicMock()

        async def fake_astream(*_args, **_kwargs2):
            for chunk in chunks:
                yield {
                    "type": "messages",
                    "data": (
                        AIMessageChunk(content=chunk),
                        {"langgraph_node": "agent"},
                    ),
                }
            yield {
                "type": "updates",
                "data": {"agent": {"messages": [AIMessage(content=final_text)]}},
            }

        fake_graph.astream = fake_astream
        return fake_graph

    service.build_graph = MagicMock(side_effect=fake_build_graph)
    return service


def test_stream_hydrates_tokens_and_done_answer() -> None:
    alias, sku = "s_9c2f1a2b", "REAL-SKU-1"
    chunks = ["商品 s_9c", "2f1a2b 卖得", "好"]
    final_text = "商品 s_9c2f1a2b 卖得好"
    service = _stream_service(alias, sku, chunks, final_text)

    async def collect():
        return [
            event
            async for event in service.stream(
                session=MagicMock(),
                owner_id=uuid.uuid4(),
                query="分析 s_9c2f1a2b",
                thread_id=f"hyd-{uuid.uuid4().hex}",
                checkpointer=MagicMock(),
            )
        ]

    events = asyncio.run(collect())
    token_text = "".join(
        e["data"]["content"] for e in events if e["event"] == "token"
    )
    assert token_text == "商品 REAL-SKU-1 卖得好"
    assert "s_9c2f1a2b" not in token_text
    done = next(e for e in events if e["event"] == "done")
    assert done["data"]["answer"] == "商品 REAL-SKU-1 卖得好"


def test_stream_flushes_pending_partial_before_done() -> None:
    alias, sku = "s_9c2f1a2b", "REAL-SKU-1"
    service = _stream_service(alias, sku, ["代码 s_9c"], "代码 s_9c")

    async def collect():
        return [
            event
            async for event in service.stream(
                session=MagicMock(),
                owner_id=uuid.uuid4(),
                query="代码是什么",
                thread_id=f"hyd-{uuid.uuid4().hex}",
                checkpointer=MagicMock(),
            )
        ]

    events = asyncio.run(collect())
    token_text = "".join(
        e["data"]["content"] for e in events if e["event"] == "token"
    )
    assert token_text == "代码 s_9c"
    assert events[-1]["event"] == "done"


def test_stream_saves_encrypted_turn_reveal(db: Session) -> None:
    owner = _owner(db)
    alias, sku = "s_9c2f1a2b", "REAL-SKU-1"
    thread_id = f"hyd-thread-{uuid.uuid4().hex}"
    service = _stream_service(alias, sku, ["看 s_9c2f1a2b"], "看 s_9c2f1a2b")

    async def run():
        async for _ in service.stream(
            session=db,
            owner_id=owner.id,
            query="看 s_9c2f1a2b",
            thread_id=thread_id,
            checkpointer=MagicMock(),
        ):
            pass

    asyncio.run(run())
    rows = db.exec(
        select(AnalysisTurnReveal).where(
            AnalysisTurnReveal.thread_id == thread_id,
            AnalysisTurnReveal.owner_id == owner.id,
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].turn_seq == 1
    loaded = load_turn_reveals(db, owner.id, thread_id)
    assert loaded[0].alias_map == {alias: sku}


def test_ask_hydrates_answer_and_report(db: Session) -> None:
    owner = _owner(db)
    alias, sku = "s_9c2f1a2b", "REAL-SKU-1"
    draft = json.dumps(
        {
            "query": "看 s_9c2f1a2b",
            "status": "complete",
            "conclusion": "商品 s_9c2f1a2b 表现稳定。",
            "metrics": [],
            "sections": [],
        },
        ensure_ascii=False,
    )
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service.chat_model = MagicMock()

    def fake_build_graph(*, guard, **_kwargs):
        guard.bind_masking(_masking_with_alias(alias, sku))
        graph = MagicMock()

        async def ainvoke(*_args, **_kwargs2):
            return {"messages": [AIMessage(content=draft)]}

        graph.ainvoke = ainvoke
        return graph

    service.build_graph = MagicMock(side_effect=fake_build_graph)
    thread_id = f"hyd-ask-{uuid.uuid4().hex}"

    result = asyncio.run(
        service.ask(
            session=db,
            owner_id=owner.id,
            query="看 s_9c2f1a2b",
            thread_id=thread_id,
            checkpointer=MagicMock(),
        )
    )
    assert "REAL-SKU-1" in result["answer"]
    assert "s_9c2f1a2b" not in result["answer"]
    assert "REAL-SKU-1" in result["report"]["conclusion"]
    loaded = load_turn_reveals(db, owner.id, thread_id)
    assert loaded and loaded[0].alias_map == {alias: sku}


# ---------------------------------------------------------------------------
# 历史恢复水合
# ---------------------------------------------------------------------------


def _history_fixture():
    product_id = str(uuid.uuid4())
    alias, sku = "s_abcd1234", "REAL-SKU-9"
    raw_payload = {
        "source": "sales.aggregate",
        "period": {
            "date_from": "2026-12-01",
            "date_to": "2026-12-07",
            "timezone": "Asia/Shanghai",
        },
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
    masked_tool_message = ToolMessage(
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
                    "gmv_index": "2.80",
                    "units_index": "3.00",
                    "orders_index": "2.00",
                },
            }
        ),
    )
    draft = {
        "query": "销量怎么样？",
        "status": "complete",
        "conclusion": "商品 s_abcd1234 的销量为 3 件。",
        "metrics": [
            {
                "name": "total_units_sold",
                "value": "3.00",
                "unit": "units",
                "evidence_id": (
                    f"sales.{product_id}.2026-12-01.2026-12-07.total_units_sold"
                ),
            }
        ],
        "sections": [
            {
                "kind": "inference",
                "text": "商品 s_abcd1234 趋势稳定",
                "evidence_ids": [
                    f"sales.{product_id}.2026-12-01.2026-12-07.total_units_sold"
                ],
            }
        ],
    }
    reveal_row = SimpleNamespace(
        turn_seq=1,
        raw_payloads=[
            {"tool": "query_product_sales", "status": "ok", "raw_payload": raw_payload}
        ],
        reveals=[{"kind": "alias", "alias": alias, "sku": sku}],
    )
    messages = [
        HumanMessage(content="销量怎么样？"),
        masked_tool_message,
        AIMessage(content=json.dumps(draft, ensure_ascii=False)),
    ]
    return messages, reveal_row


def test_extract_history_hydrates_real_sku_and_real_metric() -> None:
    from app.api.routes.analysis_agent import extract_analysis_messages

    messages, reveal_row = _history_fixture()
    result = extract_analysis_messages(messages, reveals_rows=[reveal_row])
    ai = result[1]
    assert "REAL-SKU-9" in ai["content"]
    assert "s_abcd1234" not in ai["content"]
    report = ai["report"]
    assert report is not None
    assert "REAL-SKU-9" in report["conclusion"]
    assert "s_abcd1234" not in report["conclusion"]
    assert report["metrics"][0]["value"] == "3"
    assert report["metrics"][0]["unit"] == "units"


def test_extract_history_uses_matching_turn_reveal_only() -> None:
    from app.api.routes.analysis_agent import extract_analysis_messages

    messages, reveal_row = _history_fixture()
    second_row = SimpleNamespace(
        turn_seq=2,
        raw_payloads=[],
        reveals=[{"kind": "alias", "alias": "s_abcd1234", "sku": "OTHER-SKU"}],
    )
    result = extract_analysis_messages(messages, reveals_rows=[reveal_row, second_row])
    assert "REAL-SKU-9" in result[1]["content"]
    assert "OTHER-SKU" not in result[1]["content"]


def test_extract_history_without_reveals_still_works() -> None:
    from app.api.routes.analysis_agent import extract_analysis_messages

    messages, _ = _history_fixture()
    result = extract_analysis_messages(messages)
    assert result[1]["report"] is not None
    assert "s_abcd1234" in result[1]["content"]


def test_read_messages_route_loads_and_hydrates_reveals(
    client, db: Session, normal_user_token_headers: dict
) -> None:
    from app.core.config import settings
    from app.main import app
    from app.services.conversation_service import build_analysis_thread_id

    conv_api = "/api/v1/agent/analysis/conversations"
    conv = client.post(conv_api, json={"title": "历史"}, headers=normal_user_token_headers).json()
    user = db.exec(select(User).where(User.email == settings.EMAIL_TEST_USER)).first()
    assert user is not None
    thread_id = build_analysis_thread_id(
        owner_id=user.id, conversation_id=uuid.UUID(conv["id"])
    )
    messages, reveal_row = _history_fixture()
    save_turn_reveal(
        db,
        user.id,
        thread_id,
        1,
        reveal_row.raw_payloads,
        reveal_row.reveals,
    )

    class _FakeCheckpointer:
        async def aget_tuple(self, _config):
            return SimpleNamespace(
                checkpoint={"channel_values": {"messages": messages}}
            )

    previous = getattr(app.state, "checkpointer", None)
    app.state.checkpointer = _FakeCheckpointer()
    try:
        response = client.get(
            f"{conv_api}/{conv['id']}/messages",
            headers=normal_user_token_headers,
        )
    finally:
        app.state.checkpointer = previous
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    ai = data[1]
    assert "REAL-SKU-9" in ai["content"]
    assert "s_abcd1234" not in ai["content"]
    assert "REAL-SKU-9" in ai["report"]["conclusion"]
    assert ai["report"]["metrics"][0]["value"] == "3"
