"""EC-035 经营分析 Agent 路由。

复用现有 SSE、Checkpointer 和会话归属校验模式；会话使用独立的
analysis_conversation 表，不绑定知识库。

设计边界：
- owner_id 只来自 CurrentUser 认证上下文，经 QueryContext 闭包注入工具。
- 工具层使用同步 Session（按请求创建、串行执行）；图本身异步。
- 写操作不在此图执行；调价/促销建议只生成文本。
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage
from sqlmodel import Session, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import models
from app.api.deps import AsyncSessionDep, CurrentUserAsync
from app.core.db import engine
from app.core.rate_limit import enforce_agent_rate_limit
from app.domains.analysis.analysis_agent_service import (
    _try_parse_report,
    analysis_agent_service,
)
from app.models import (
    AnalysisAgentAskResponse,
    AnalysisAgentRequest,
    AnalysisConversation,
    AnalysisConversationBase,
    AnalysisConversationPublic,
    AnalysisConversationsPublic,
)
from app.services.conversation_service import build_analysis_thread_id

logger = logging.getLogger(__name__)

router = APIRouter(tags=["analysis-agent"])


def extract_analysis_messages(messages: list) -> list[dict]:
    """把 Checkpointer 里的 LangChain 消息转为前端可渲染的历史消息。

    - 只保留用户消息和不带 tool_calls 的最终 AI 回复；工具调用中间消息跳过。
    - 最终 AI 回复若可解析为结构化报告，附带 report 字段，否则 report=None。
    """
    result: list[dict] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            result.append({"type": "human", "content": message.text})
        elif isinstance(message, AIMessage):
            if message.tool_calls:
                continue
            content = message.text or ""
            report = _try_parse_report(content) if content else None
            result.append(
                {
                    "type": "ai",
                    "content": content,
                    "report": report.model_dump(mode="json") if report else None,
                    "structured": report is not None,
                }
            )
    return result


async def _get_analysis_conversation(
    *,
    session: AsyncSession,
    conversation_id: UUID,
    current_user,
):
    """校验分析会话归属；不存在或不属于当前用户时 404。"""
    conversation = (
        await session.exec(
            select(AnalysisConversation).where(
                AnalysisConversation.id == conversation_id,
                AnalysisConversation.owner_id == current_user.id,
            )
        )
    ).first()
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


async def _get_agent_context(
    *,
    session: AsyncSessionDep,
    body: AnalysisAgentRequest,
    current_user,
    request: Request,
):
    """校验会话归属并获取 Checkpointer；限流在入口执行。"""
    enforce_agent_rate_limit(str(current_user.id))

    conversation = await _get_analysis_conversation(
        session=session,
        conversation_id=body.session_id,
        current_user=current_user,
    )

    checkpointer = getattr(request.app.state, "checkpointer", None)
    if checkpointer is None:
        raise HTTPException(status_code=503, detail="Checkpointer is not available")

    thread_id = build_analysis_thread_id(
        owner_id=current_user.id,
        conversation_id=conversation.id,
    )
    return conversation, checkpointer, thread_id


@router.post(
    "/agent/analysis",
    response_model=AnalysisAgentAskResponse,
)
async def run_analysis_agent(
    *,
    request: Request,
    session: AsyncSessionDep,
    body: AnalysisAgentRequest,
    current_user: CurrentUserAsync,
):
    conversation, checkpointer, thread_id = await _get_agent_context(
        session=session,
        body=body,
        current_user=current_user,
        request=request,
    )

    # 工具层为同步 Session：按请求创建，分析结束后关闭；图内串行使用。
    with Session(engine) as sync_session:
        result = await analysis_agent_service.ask(
            session=sync_session,
            owner_id=current_user.id,
            query=body.query,
            thread_id=thread_id,
            checkpointer=checkpointer,
        )

    conversation.updated_at = models.get_datetime_utc()
    session.add(conversation)
    await session.commit()

    return AnalysisAgentAskResponse(
        answer=result["answer"],
        tool_calls=result["tool_calls"],
    )


@router.post("/agent/analysis/stream")
async def stream_analysis_agent(
    *,
    request: Request,
    session: AsyncSessionDep,
    body: AnalysisAgentRequest,
    current_user: CurrentUserAsync,
):
    conversation, checkpointer, thread_id = await _get_agent_context(
        session=session,
        body=body,
        current_user=current_user,
        request=request,
    )

    async def event_generator() -> AsyncIterator[str]:
        # 同步 Session 在生成器外创建，随流关闭
        sync_session = Session(engine)
        try:
            async for event in analysis_agent_service.stream(
                session=sync_session,
                owner_id=current_user.id,
                query=body.query,
                thread_id=thread_id,
                checkpointer=checkpointer,
            ):
                if event["event"] == "done":
                    conversation.updated_at = models.get_datetime_utc()
                    session.add(conversation)
                    await session.commit()
                yield (
                    f"event: {event['event']}\n"
                    f"data: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                )
        except asyncio.CancelledError:
            logger.info("Analysis agent stream cancelled: thread_id=%s", thread_id)
            await session.rollback()
            raise
        except Exception:
            logger.exception("Analysis agent streaming failed")
            await session.rollback()
            yield (
                "event: error\n"
                "data: "
                + json.dumps({"message": "Agent execution failed"}, ensure_ascii=False)
                + "\n\n"
            )
        finally:
            sync_session.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get(
    "/agent/analysis/conversations",
    response_model=AnalysisConversationsPublic,
)
async def list_analysis_conversations(
    *,
    session: AsyncSessionDep,
    current_user: CurrentUserAsync,
):
    """列出当前用户的分析会话，按更新时间倒序，最多 100 条。"""
    rows = (
        await session.exec(
            select(AnalysisConversation)
            .where(AnalysisConversation.owner_id == current_user.id)
            .order_by(AnalysisConversation.updated_at.desc())
            .limit(100)
        )
    ).all()
    data = [
        AnalysisConversationPublic.model_validate(row, from_attributes=True)
        for row in rows
    ]
    return AnalysisConversationsPublic(data=data, count=len(data))


@router.post(
    "/agent/analysis/conversations",
    response_model=AnalysisConversationPublic,
)
async def create_analysis_conversation(
    *,
    session: AsyncSessionDep,
    current_user: CurrentUserAsync,
    body: AnalysisConversationBase,
):
    """创建一个分析会话；归属只来自认证上下文。"""
    conversation = AnalysisConversation(
        title=body.title,
        owner_id=current_user.id,
    )
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return AnalysisConversationPublic.model_validate(conversation, from_attributes=True)


@router.delete(
    "/agent/analysis/conversations/{conversation_id}",
    status_code=204,
)
async def delete_analysis_conversation(
    *,
    session: AsyncSessionDep,
    current_user: CurrentUserAsync,
    conversation_id: UUID,
):
    """删除分析会话；归属校验，不属于当前用户时 404。"""
    conversation = await _get_analysis_conversation(
        session=session,
        conversation_id=conversation_id,
        current_user=current_user,
    )
    await session.delete(conversation)
    await session.commit()


@router.get("/agent/analysis/conversations/{conversation_id}/messages")
async def read_analysis_conversation_messages(
    *,
    request: Request,
    session: AsyncSessionDep,
    current_user: CurrentUserAsync,
    conversation_id: UUID,
):
    """读取分析会话的完整历史消息（来自 Checkpointer）。

    会话归属校验后，按与 Agent 相同的 thread_id 读取最新 checkpoint；
    没有历史时返回空列表。最终 AI 回复若为结构化报告会附带 report 字段，
    供前端重连或切换会话时还原报告卡片。
    """
    conversation = await _get_analysis_conversation(
        session=session,
        conversation_id=conversation_id,
        current_user=current_user,
    )

    checkpointer = getattr(request.app.state, "checkpointer", None)
    if checkpointer is None:
        raise HTTPException(status_code=503, detail="Checkpointer is not available")

    thread_id = build_analysis_thread_id(
        owner_id=current_user.id,
        conversation_id=conversation.id,
    )
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}

    checkpoint_tuple = await checkpointer.aget_tuple(config)
    if checkpoint_tuple is None:
        return {"data": [], "count": 0}

    raw_messages = checkpoint_tuple.checkpoint.get("channel_values", {}).get(
        "messages", []
    )
    data = extract_analysis_messages(raw_messages)
    return {"data": data, "count": len(data)}
