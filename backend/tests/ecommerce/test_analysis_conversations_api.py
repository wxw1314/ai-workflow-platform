"""EC-036 经营分析会话 API 测试。

覆盖：
- DELETE /agent/analysis/conversations/{id}：ownership 校验、204 响应、跨租户 404
"""

import uuid
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlmodel import Session, select

CONV_API = "/api/v1/agent/analysis/conversations"


def _test_user(db: Session):
    from app.core.config import settings
    from app.models import User

    user = db.exec(select(User).where(User.email == settings.EMAIL_TEST_USER)).first()
    assert user is not None
    return user


def _make_product(db: Session, owner_id, title: str = "商品A"):
    from app.models_ecommerce import Platform, Product, ProductStatus

    product = Product(
        owner_id=owner_id,
        sku=f"SKU-{uuid.uuid4().hex[:8]}",
        platform=Platform.taobao,
        title=title,
        status=ProductStatus.active,
        list_price=Decimal("10"),
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def _make_competitor_product(db: Session, owner_id, name: str = "竞品A"):
    from app.models_ecommerce import (
        Competitor,
        CompetitorProduct,
        CompetitorStatus,
        Platform,
    )

    competitor = Competitor(
        owner_id=owner_id,
        name=f"竞品店-{uuid.uuid4().hex[:8]}",
        platform=Platform.taobao,
        status=CompetitorStatus.active,
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)
    cp = CompetitorProduct(
        owner_id=owner_id,
        competitor_id=competitor.id,
        external_id=f"EXT-{uuid.uuid4().hex[:8]}",
        display_name=name,
        status=CompetitorStatus.active,
    )
    db.add(cp)
    db.commit()
    db.refresh(cp)
    return cp


def _cleanup(db: Session, *rows) -> None:
    for row in rows:
        db.delete(row)
    db.commit()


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


class TestCreateAnalysisConversationTarget:
    def test_create_without_target(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        r = client.post(
            CONV_API, json={"title": "全局分析"}, headers=normal_user_token_headers
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["title"] == "全局分析"
        assert body["target_kind"] is None
        assert body["target_id"] is None
        assert body["target_name"] is None

    def test_create_with_product_target_snapshots_name(
        self,
        client: TestClient,
        db: Session,
        normal_user_token_headers: dict,
    ) -> None:
        user = _test_user(db)
        product = _make_product(db, user.id, "商品A")
        try:
            r = client.post(
                CONV_API,
                json={
                    "title": "商品A的分析",
                    "target_kind": "product",
                    "target_id": str(product.id),
                    "target_name": "伪造名称",
                },
                headers=normal_user_token_headers,
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["target_kind"] == "product"
            assert body["target_id"] == str(product.id)
            assert body["target_name"] == "商品A"
        finally:
            _cleanup(db, product)

    def test_create_with_competitor_product_target(
        self,
        client: TestClient,
        db: Session,
        normal_user_token_headers: dict,
    ) -> None:
        user = _test_user(db)
        cp = _make_competitor_product(db, user.id, "竞品A")
        try:
            r = client.post(
                CONV_API,
                json={
                    "title": "竞品A的分析",
                    "target_kind": "competitor_product",
                    "target_id": str(cp.id),
                },
                headers=normal_user_token_headers,
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["target_kind"] == "competitor_product"
            assert body["target_name"] == "竞品A"
        finally:
            _cleanup(db, cp)

    def test_create_kind_without_id_returns_422(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        r = client.post(
            CONV_API,
            json={"title": "缺ID", "target_kind": "product"},
            headers=normal_user_token_headers,
        )
        assert r.status_code == 422

    def test_create_id_without_kind_returns_422(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        r = client.post(
            CONV_API,
            json={"title": "缺类型", "target_id": str(uuid.uuid4())},
            headers=normal_user_token_headers,
        )
        assert r.status_code == 422

    def test_create_with_nonexistent_target_returns_422(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        r = client.post(
            CONV_API,
            json={
                "title": "不存在",
                "target_kind": "product",
                "target_id": str(uuid.uuid4()),
            },
            headers=normal_user_token_headers,
        )
        assert r.status_code == 422

    def test_create_with_other_users_target_returns_422(
        self,
        client: TestClient,
        db: Session,
        normal_user_token_headers: dict,
        superuser_token_headers: dict,
    ) -> None:
        from app.core.config import settings
        from app.models import User

        superuser = db.exec(
            select(User).where(User.email == settings.FIRST_SUPERUSER)
        ).first()
        assert superuser is not None
        product = _make_product(db, superuser.id, "别人的商品")
        try:
            r = client.post(
                CONV_API,
                json={
                    "title": "越权",
                    "target_kind": "product",
                    "target_id": str(product.id),
                },
                headers=normal_user_token_headers,
            )
            assert r.status_code == 422
        finally:
            _cleanup(db, product)


class TestRenameAnalysisConversation:
    def test_rename_own_conversation(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        conv = _create_conversation(client, normal_user_token_headers, "旧标题")
        r = client.patch(
            f"{CONV_API}/{conv['id']}",
            json={"title": "新标题"},
            headers=normal_user_token_headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["title"] == "新标题"
        r = client.get(CONV_API, headers=normal_user_token_headers)
        titles = {c["id"]: c["title"] for c in r.json()["data"]}
        assert titles[conv["id"]] == "新标题"

    def test_rename_another_users_conversation_returns_404(
        self,
        client: TestClient,
        normal_user_token_headers: dict,
        superuser_token_headers: dict,
    ) -> None:
        conv = _create_conversation(client, superuser_token_headers)
        r = client.patch(
            f"{CONV_API}/{conv['id']}",
            json={"title": "越权"},
            headers=normal_user_token_headers,
        )
        assert r.status_code == 404

    def test_rename_nonexistent_returns_404(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        r = client.patch(
            f"{CONV_API}/{uuid.uuid4()}",
            json={"title": "x"},
            headers=normal_user_token_headers,
        )
        assert r.status_code == 404

    def test_rename_empty_title_returns_422(
        self, client: TestClient, normal_user_token_headers: dict
    ) -> None:
        conv = _create_conversation(client, normal_user_token_headers)
        r = client.patch(
            f"{CONV_API}/{conv['id']}",
            json={"title": ""},
            headers=normal_user_token_headers,
        )
        assert r.status_code == 422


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
