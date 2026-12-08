"""EC-036 经营分析会话 API 测试。

覆盖：
- DELETE /agent/analysis/conversations/{id}：ownership 校验、204 响应、跨租户 404
"""

import uuid

from fastapi.testclient import TestClient

CONV_API = "/api/v1/agent/analysis/conversations"


def _create_conversation(
    client: TestClient, headers: dict, title: str = "测试"
) -> dict:
    r = client.post(CONV_API, json={"title": title}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


class TestDeleteAnalysisConversation:
    def test_delete_own_conversation_returns_204(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        conv = _create_conversation(client, normal_user_token_headers)
        r = client.delete(f"{CONV_API}/{conv['id']}", headers=normal_user_token_headers)
        assert r.status_code == 204

    def test_deleted_conversation_not_in_list(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        conv = _create_conversation(client, normal_user_token_headers, "要删除的会话")
        r = client.delete(f"{CONV_API}/{conv['id']}", headers=normal_user_token_headers)
        assert r.status_code == 204, r.text
        r = client.get(CONV_API, headers=normal_user_token_headers)
        assert r.status_code == 200
        ids = [c["id"] for c in r.json()["data"]]
        assert conv["id"] not in ids

    def test_delete_another_users_conversation_returns_404(
        self,
        client: TestClient,
        normal_user_token_headers: dict,
        superuser_token_headers: dict,
    ) -> None:
        conv = _create_conversation(client, superuser_token_headers)
        r = client.delete(f"{CONV_API}/{conv['id']}", headers=normal_user_token_headers)
        assert r.status_code == 404

    def test_delete_nonexistent_conversation_returns_404(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        r = client.delete(
            f"{CONV_API}/{uuid.uuid4()}", headers=normal_user_token_headers
        )
        assert r.status_code == 404


class TestReadAnalysisConversationMessages:
    def test_read_messages_for_new_conversation_returns_empty(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        """新建会话尚未对话时，历史为空。"""
        conv = _create_conversation(client, normal_user_token_headers)
        r = client.get(
            f"{CONV_API}/{conv['id']}/messages", headers=normal_user_token_headers
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["data"] == []
        assert body["count"] == 0

    def test_read_messages_another_users_conversation_returns_404(
        self,
        client: TestClient,
        normal_user_token_headers: dict,
        superuser_token_headers: dict,
    ) -> None:
        conv = _create_conversation(client, superuser_token_headers)
        r = client.get(
            f"{CONV_API}/{conv['id']}/messages", headers=normal_user_token_headers
        )
        assert r.status_code == 404

    def test_read_messages_nonexistent_conversation_returns_404(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        r = client.get(
            f"{CONV_API}/{uuid.uuid4()}/messages", headers=normal_user_token_headers
        )
        assert r.status_code == 404


class TestMessageExtraction:
    """checkpoint 消息 → 前端消息列表的纯函数转换。"""

    def test_human_and_final_ai_messages_are_kept(self) -> None:
        from langchain_core.messages import AIMessage, HumanMessage

        from app.api.routes.analysis_agent import extract_analysis_messages

        messages = [
            HumanMessage(content="销售怎么样？"),
            AIMessage(content='{"query": "q", "status": "complete", '
                      '"conclusion": "增长", "metrics": [], "sections": []}'),
        ]
        result = extract_analysis_messages(messages)
        assert result[0] == {"type": "human", "content": "销售怎么样？"}
        assert result[1]["type"] == "ai"
        assert result[1]["report"]["conclusion"] == "增长"

    def test_tool_calling_ai_message_is_skipped(self) -> None:
        from langchain_core.messages import AIMessage, HumanMessage

        from app.api.routes.analysis_agent import extract_analysis_messages

        messages = [
            HumanMessage(content="q"),
            AIMessage(
                content="我先查一下。",
                tool_calls=[{"name": "query_products", "args": {}, "id": "1"}],
            ),
            AIMessage(content="结论：数据不足。"),
        ]
        result = extract_analysis_messages(messages)
        assert len(result) == 2
        assert result[1]["content"] == "结论：数据不足。"
        assert result[1]["report"] is None

    def test_plain_text_ai_message_has_no_report(self) -> None:
        from langchain_core.messages import AIMessage, HumanMessage

        from app.api.routes.analysis_agent import extract_analysis_messages

        messages = [
            HumanMessage(content="q"),
            AIMessage(content="纯文本结论"),
        ]
        result = extract_analysis_messages(messages)
        assert result[1]["report"] is None
        assert result[1]["structured"] is False
