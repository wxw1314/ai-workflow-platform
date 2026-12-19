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
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy import update
from sqlmodel import Session, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import models
from app.api.deps import AsyncSessionDep, CurrentUserAsync
from app.core.db import async_session_maker, engine
from app.core.rate_limit import enforce_agent_rate_limit
from app.core.request_timing import conversation_stage
from app.domains.analysis.analysis_agent_service import analysis_agent_service
from app.domains.analysis.concurrency import run_sync_complete
from app.domains.analysis.masking import decrypt_turn_reveals, hydrate_text
from app.domains.analysis.masking_models import AnalysisTurnReveal
from app.domains.analysis.query_schemas import SessionTarget
from app.domains.analysis.report_evidence import finalize_report
from app.domains.analysis.report_parsing import parse_draft
from app.models import (
    AnalysisAgentAskResponse,
    AnalysisAgentRequest,
    AnalysisConversation,
    AnalysisConversationBase,
    AnalysisConversationPublic,
    AnalysisConversationsPublic,
    AnalysisConversationUpdateRequest,
)
from app.models_ecommerce import CompetitorProduct, Product
from app.services.conversation_service import build_analysis_thread_id

logger = logging.getLogger(__name__)

router = APIRouter(tags=["analysis-agent"])


def _alias_map_from_reveals(reveals) -> dict[str, str]:
    """
    从"揭示行"（reveals）里提取 kind == "alias" 的条目，构建 alias → sku 映射。

    为什么要别名？ 面向模型的工具结果被脱敏，SKU 被替换成 alias（如 SKU-A），避免真实 SKU 泄露到 LLM 上下文；对用户展示时再用这个映射还原回真实 SKU（hydrate_text）。

    """
    mapping: dict[str, str] = {}
    for entry in reveals or ():
        if isinstance(entry, dict):
            kind, alias, sku = entry.get("kind"), entry.get("alias"), entry.get("sku")
        else:
            kind = getattr(entry, "kind", None)
            alias = getattr(entry, "alias", None)
            sku = getattr(entry, "sku", None)
        if kind == "alias" and alias and sku:
            mapping[str(alias)] = str(sku)
    return mapping


def _row_field(row, name: str, default=None):
    """
    兼容"字典 or ORM 对象"两种数据来源
    """
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _records_from_raw_payloads(raw_payloads) -> list | None:
    """
    从持久化的 raw_payloads（脱敏前原始工具返回）重建 SimpleNamespace(tool, status, raw_payload) 列表。

    用途：历史恢复时，没有实时的 ToolCallRecord 对象，但 finalize_report 需要工具记录来归属证据 ID。这里用 SimpleNamespace 伪造出同构对象，保证证据 ID 的确定性推导在实时流和历史恢复两条路径上一致
    """
    records = []
    for item in raw_payloads or ():
        if not isinstance(item, dict) or not isinstance(item.get("raw_payload"), dict):
            continue
        records.append(
            SimpleNamespace(
                tool=item.get("tool"),
                status=item.get("status", "ok"),
                raw_payload=item.get("raw_payload"),
            )
        )
    return records or None


def extract_analysis_messages(messages: list, *, reveals_rows=None) -> list[dict]:
    """把一条 Checkpointer 线程中的 LangChain 消息转换为历史消息列表。

    用户消息划分轮次，ToolMessage 只用于本轮证据提取。返回用户问题和最终
    助手回复，省略模型的中间工具调用消息。最终回复可解析且报告未超限时
    附带 report，供页面还原与 SSE 一致的结构化报告。

    reveals_rows 是按 turn_seq 排列的本线程揭示行：按用户消息轮次取对应行，
    用脱敏前的 payload 重建证据，并把正文与报告里的 SKU 别名还原为真实 SKU。
    """
    result: list[dict] = []
    tools: list[ToolMessage] = []
    current_query = ""
    turn_seq = 0
    reveals_by_turn = {
        int(_row_field(row, "turn_seq", 0)): row for row in (reveals_rows or ())
    }
    current_row = None
    for message in messages:
        if isinstance(message, HumanMessage):
            # 用户消息开启新一轮。即使上一轮中途停止，也不能沿用它的工具结果。
            tools.clear()
            current_query = message.text or ""
            turn_seq += 1
            current_row = reveals_by_turn.get(turn_seq)
            result.append({"type": "human", "content": message.text})
        elif isinstance(message, ToolMessage):
            # 工具结果参与证据提取，历史消息列表只展示用户问题和最终助手回复。
            tools.append(message)
        elif isinstance(message, AIMessage):
            if message.tool_calls:
                continue
            content = message.text or ""
            reveals = _row_field(current_row, "reveals") if current_row else None
            raw_payloads = (
                _row_field(current_row, "raw_payloads") if current_row else None
            )
            alias_map = _alias_map_from_reveals(reveals)
            report = None
            if content:
                # 与实时流共用解析与证据归属：证据 ID 由业务范围确定性推导，
                # 历史恢复不需要 ToolCallRecord 也能得到一致的报告。
                parsed = parse_draft(content, query=current_query)
                if parsed.draft is not None:
                    report = finalize_report(
                        parsed.draft,
                        tools,
                        query=current_query,
                        dropped=parsed.dropped,
                        records=_records_from_raw_payloads(raw_payloads),
                        reveals=reveals,
                    )
                if report is not None and not report.is_within_size_limit():
                    report = None
            if alias_map:
                content = hydrate_text(content, alias_map)
            tools.clear()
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
    view_all: bool = False,
):
    """查询当前认证用户拥有的分析会话，供执行、历史读取和删除共用。

    会话不存在或归属其他账号时统一返回 404，避免暴露其他账号的会话状态。
    view_all 仅由服务端根据认证用户的 is_superuser 传入，用于只读查看。
    """
    # 前端仅提供会话 ID。用认证上下文里的用户 ID 约束查询，避免跨账号读写。
    conditions = [AnalysisConversation.id == conversation_id]
    if not view_all:
        conditions.append(AnalysisConversation.owner_id == current_user.id)
    conversation = (
        await session.exec(select(AnalysisConversation).where(*conditions))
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
    """准备单次分析所需的会话、Checkpointer 和 LangGraph 线程 ID。

    先按认证用户限流并校验会话归属，再从应用状态获取 Checkpointer。
    Checkpointer 不可用时返回 503。
    """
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


def _session_target_from_conversation(
    sync_session: Session,
    conversation: AnalysisConversation,
    view_all: bool = False,
) -> SessionTarget | None:
    """把会话记录的绑定对象转为工具层目标；对象已删除时标记为不可用。"""
    if conversation.target_kind is None or conversation.target_id is None:
        return None
    if conversation.target_kind == "product":
        obj = sync_session.get(Product, conversation.target_id)
    else:
        obj = sync_session.get(CompetitorProduct, conversation.target_id)
    available = obj is not None and (
        view_all or obj.owner_id == conversation.owner_id
    )
    return SessionTarget(
        kind=conversation.target_kind,
        id=conversation.target_id,
        available=available,
        name=conversation.target_name,
    )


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
        target = _session_target_from_conversation(
            sync_session, conversation, view_all=current_user.is_superuser
        )
        result = await analysis_agent_service.ask(
            session=sync_session,
            owner_id=current_user.id,
            query=body.query,
            thread_id=thread_id,
            checkpointer=checkpointer,
            view_all=current_user.is_superuser,
            target=target,
        )

    conversation.updated_at = models.get_datetime_utc()
    session.add(conversation)
    await session.commit()

    return AnalysisAgentAskResponse(
        answer=result["answer"],
        report=result.get("report"),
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

    # 认证和会话校验的事务到此结束，模型等待期间不占请求连接。
    owner_id = current_user.id
    view_all = current_user.is_superuser
    conversation_id = conversation.id
    await session.close()

    def load_target():
        with Session(engine) as target_session:
            return _session_target_from_conversation(
                target_session, conversation, view_all=view_all
            )

    async def event_generator() -> AsyncIterator[str]:
        sync_session = Session(engine)
        try:
            target = await run_sync_complete(load_target)
            async for event in analysis_agent_service.stream(
                session=sync_session,
                owner_id=owner_id,
                query=body.query,
                thread_id=thread_id,
                checkpointer=checkpointer,
                view_all=view_all,
                target=target,
            ):
                if event["event"] == "done":
                    # 完成时短事务更新；删除的会话不会被重新插入。
                    async with async_session_maker() as completion_session:
                        await completion_session.execute(
                            update(AnalysisConversation)
                            .where(
                                AnalysisConversation.id == conversation_id,
                                AnalysisConversation.owner_id == owner_id,
                            )
                            .values(updated_at=models.get_datetime_utc())
                        )
                        await completion_session.commit()
                yield (
                    f"event: {event['event']}\n"
                    f"data: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                )
        except asyncio.CancelledError:
            logger.info("Analysis agent stream cancelled: thread_id=%s", thread_id)
            raise
        except Exception:
            logger.exception("Analysis agent streaming failed")
            yield (
                "event: error\n"
                "data: "
                + json.dumps({"message": "Agent execution failed"}, ensure_ascii=False)
                + "\n\n"
            )
        finally:
            await run_sync_complete(sync_session.close)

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
    statement = select(AnalysisConversation)
    if not current_user.is_superuser:
        statement = statement.where(AnalysisConversation.owner_id == current_user.id)
    rows = (
        await session.exec(
            statement.order_by(AnalysisConversation.updated_at.desc()).limit(100)
        )
    ).all()
    data = [
        AnalysisConversationPublic.model_validate(row, from_attributes=True)
        for row in rows
    ]
    return AnalysisConversationsPublic(data=data, count=len(data))


async def _resolve_conversation_target(
    *, session: AsyncSession, body: AnalysisConversationBase, current_user
) -> tuple[str | None, UUID | None, str | None]:
    """校验创建会话时选择的绑定对象，并返回名称快照。

    target_kind 与 target_id 必须同时提供或同时为空。普通用户只能绑定自己的
    对象，管理员沿用业务查询的跨账号只读权限；目标必须存在。会话归属仍为
    当前认证用户，target_name 只取库中名称，不信任请求体传入的值。
    """
    has_kind = body.target_kind is not None
    has_id = body.target_id is not None
    if has_kind != has_id:
        raise HTTPException(
            status_code=422, detail="target_kind and target_id must be provided together"
        )
    if not has_kind:
        return None, None, None
    if body.target_kind == "product":
        product = await session.get(Product, body.target_id)
        if product is None or (
            not current_user.is_superuser and product.owner_id != current_user.id
        ):
            raise HTTPException(status_code=422, detail="target not found")
        return body.target_kind, body.target_id, product.title
    competitor_product = await session.get(CompetitorProduct, body.target_id)
    if competitor_product is None or (
        not current_user.is_superuser and competitor_product.owner_id != current_user.id
    ):
        raise HTTPException(status_code=422, detail="target not found")
    return body.target_kind, body.target_id, competitor_product.display_name


@router.post(
    "/agent/analysis/conversations",
    response_model=AnalysisConversationPublic,
)
async def create_analysis_conversation(
    *,
    session: AsyncSessionDep,
    current_user: CurrentUserAsync,
    body: AnalysisConversationBase,
    request: Request,
):
    """创建一个分析会话；归属只来自认证上下文。"""
    try:
        with conversation_stage(request, "target_lookup"):
            target_kind, target_id, target_name = await _resolve_conversation_target(
                session=session, body=body, current_user=current_user
            )
        conversation = AnalysisConversation(
            title=body.title,
            owner_id=current_user.id,
            target_kind=target_kind,
            target_id=target_id,
            target_name=target_name,
        )
        session.add(conversation)
        with conversation_stage(request, "insert_flush"):
            await session.flush()
        with conversation_stage(request, "commit"):
            await session.commit()
        with conversation_stage(request, "refresh"):
            await session.refresh(conversation)
        return AnalysisConversationPublic.model_validate(conversation, from_attributes=True)
    finally:
        # 包括 422 在内的失败也记录归还连接（可能含回滚）的耗时。
        with conversation_stage(request, "db_cleanup"):
            await session.close()


@router.patch(
    "/agent/analysis/conversations/{conversation_id}",
    response_model=AnalysisConversationPublic,
)
async def update_analysis_conversation(
    *,
    session: AsyncSessionDep,
    current_user: CurrentUserAsync,
    conversation_id: UUID,
    body: AnalysisConversationUpdateRequest,
):
    """修改分析会话标题；归属校验与删除一致，不属于当前用户时 404。"""
    conversation = await _get_analysis_conversation(
        session=session,
        conversation_id=conversation_id,
        current_user=current_user,
    )
    conversation.title = body.title
    conversation.updated_at = models.get_datetime_utc()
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
        view_all=current_user.is_superuser,
    )

    checkpointer = getattr(request.app.state, "checkpointer", None)
    if checkpointer is None:
        raise HTTPException(status_code=503, detail="Checkpointer is not available")

    # 会话可能属于其他 owner（仅 superuser 只读查看）：线程与揭示表按会话所有者读取。
    conversation_owner_id = conversation.owner_id
    thread_id = build_analysis_thread_id(
        owner_id=conversation_owner_id,
        conversation_id=conversation.id,
    )
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}

    checkpoint_tuple = await checkpointer.aget_tuple(config)
    if checkpoint_tuple is None:
        return {"data": [], "count": 0}

    # 通过与实时分析相同的线程 ID 恢复已保存消息，再为每轮回复重建报告证据。
    raw_messages = checkpoint_tuple.checkpoint.get("channel_values", {}).get(
        "messages", []
    )
    reveal_rows = (
        await session.exec(
            select(AnalysisTurnReveal)
            .where(
                AnalysisTurnReveal.thread_id == thread_id,
                AnalysisTurnReveal.owner_id == conversation_owner_id,
            )
            .order_by(AnalysisTurnReveal.turn_seq)
        )
    ).all()
    reveals_rows = decrypt_turn_reveals(conversation_owner_id, list(reveal_rows))
    data = extract_analysis_messages(raw_messages, reveals_rows=reveals_rows)
    return {"data": data, "count": len(data)}
