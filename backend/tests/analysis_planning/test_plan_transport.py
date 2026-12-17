"""使用真实 LangChain/SDK 和 HTTP Mock 验证 SSE 上下文中的规划请求。"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tracers._streaming import _StreamingCallbackHandler
from langchain_openai import ChatOpenAI

from app.domains.analysis.analysis_agent_service import (
    AnalysisAgentService,
    UsageTracker,
)


class StreamingCallback(BaseCallbackHandler, _StreamingCallbackHandler):
    """模拟 LangGraph messages 流式回调，触发隐式 streaming。"""

    def tap_output_iter(self, run_id, output):
        return output

    def tap_output_aiter(self, run_id, output):
        return output


def completion(content):
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-mock",
            "object": "chat.completion",
            "created": 0,
            "model": "mock-model",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )


@pytest.mark.parametrize("structured_supported", [True, False])
def test_planning_disables_transport_streaming_but_report_model_still_streams(
    structured_supported,
):
    async def run():
        requests = []

        def handler(request):
            payload = json.loads(request.content)
            requests.append(payload)
            # 没有修复时，SSE 回调会令本次调用传入 stream=True。
            assert payload.get("stream", False) is False
            if not structured_supported and "response_format" in payload:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "message": "structured output unsupported",
                            "type": "invalid_request_error",
                        }
                    },
                )
            text = json.dumps({"intent": "查询销量", "steps": []}, ensure_ascii=False)
            # 普通回退需能处理带围栏的完整响应，而非 SDK 的逐块 JSON 解析。
            return completion(
                text if "response_format" in payload else f"```json\n{text}\n```"
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = ChatOpenAI(
                model="mock-model",
                api_key="test-key",
                base_url="https://model.example/v1",
                http_async_client=client,
                max_retries=0,
                callbacks=[StreamingCallback()],
            )
            service = AnalysisAgentService.__new__(AnalysisAgentService)
            service.chat_model = model
            usage = UsageTracker()
            plan = await service._plan_once(
                [HumanMessage(content="销量如何")], usage=usage
            )
            assert plan.intent == "查询销量"
            assert usage.model_calls == 1
            assert usage.input_tokens == 10
            assert len(requests) == (1 if structured_supported else 2)
            # 只针对本次规划调用关闭流式；共用模型仍可为报告发送 token SSE。
            assert model.disable_streaming is False
            assert model._should_stream(async_api=True, stream=True)

    asyncio.run(run())


def test_sdk_parse_error_uses_nonstreaming_fallback_and_disables_structured_retry():
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    model = MagicMock()
    runnable = MagicMock()
    runnable.ainvoke = AsyncMock(
        side_effect=ValueError("expected ident at line 1 column 2")
    )
    model.with_structured_output.return_value = runnable
    model.ainvoke = AsyncMock(
        return_value=AIMessage(content='```json\n{"intent":"查询销量","steps":[]}\n```')
    )
    service.chat_model = model
    usage = UsageTracker()

    async def run():
        first = await service._plan_once([], usage=usage)
        second = await service._plan_once([], usage=usage)
        assert first.intent == second.intent == "查询销量"

    asyncio.run(run())
    runnable.ainvoke.assert_awaited_once_with([], stream=False)
    assert all(call.kwargs["stream"] is False for call in model.ainvoke.await_args_list)
    assert model.ainvoke.await_count == 2
    assert usage.model_calls == 2
