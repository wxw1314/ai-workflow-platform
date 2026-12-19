"""工具执行前的时间边界；日期未确定时，工具函数及数据库均不会被调用。"""

import asyncio
import json
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.prebuilt import ToolNode

from app.domains.analysis.date_context import QueryDateContext, TimeRangeRequired


def time_clarification(messages: list[BaseMessage]) -> dict | None:
    """仅检查本轮连续工具结果，避免旧轮次的澄清阻塞用户补充日期后的查询。"""
    for message in reversed(messages):
        if not isinstance(message, ToolMessage):
            break
        try:
            payload = json.loads(message.content)
        except ValueError, TypeError:
            continue
        if isinstance(payload, dict) and payload.get("code") == "time_range_required":
            return payload
    return None


def date_checked_tools(
    tools: list[Any], context: Callable[[list[BaseMessage]], QueryDateContext]
):
    node = ToolNode(tools)

    async def invoke_tools(state: dict) -> dict:
        # 取消 SSE 时仍等待工具线程结束，避免 Session 被提前关闭或复用。
        task = asyncio.create_task(node.ainvoke(state))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await task
            finally:
                raise

    async def execute(state: dict) -> dict:
        messages = state["messages"]
        request = messages[-1]
        if not isinstance(request, AIMessage):
            return await invoke_tools(state)
        dates = context(messages)
        allowed = []
        responses = {}
        for call in request.tool_calls:
            try:
                args = dates.normalize_args(call["name"], call["args"])
                allowed.append({**call, "args": args})
            except TimeRangeRequired as exc:
                responses[call["id"]] = ToolMessage(
                    content=json.dumps(exc.payload(), ensure_ascii=False),
                    tool_call_id=call["id"],
                    name=call["name"],
                    status="error",
                )
        if allowed:
            # 保留原始会话；仅向真正的 ToolNode 传入允许执行的调用。
            runnable_state = {
                **state,
                "messages": [
                    *messages[:-1],
                    request.model_copy(update={"tool_calls": allowed}),
                ],
            }
            result = await invoke_tools(runnable_state)
            responses.update(
                {message.tool_call_id: message for message in result["messages"]}
            )
        # 每个模型 tool_call 都有对应的 ToolMessage，保证后续消息协议完整。
        return {"messages": [responses[call["id"]] for call in request.tool_calls]}

    return execute
