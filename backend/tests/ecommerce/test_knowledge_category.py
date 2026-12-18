"""知识库分类在服务端同时约束列表、总数与归属。"""

import uuid

from sqlmodel import Session, create_engine

from app import crud
from app.models import KnowledgeBase, KnowledgeBaseCategory, User


def test_category_pagination_and_owner_isolation():
    # 仅建立直接依赖的表，测试无需外部数据库和向量服务。
    engine = create_engine("sqlite://")
    User.__table__.create(engine)
    KnowledgeBase.__table__.create(engine)
    first, second = uuid.uuid4(), uuid.uuid4()
    with Session(engine) as session:
        for owner, name, category in [
            (first, "规则", "business_rules"),
            (first, "定价一", "pricing_strategy"),
            (first, "定价二", "pricing_strategy"),
            (second, "其他账号定价", "pricing_strategy"),
        ]:
            session.add(KnowledgeBase(owner_id=owner, name=name, category=category))
        session.commit()
        result = crud.get_knowledge_bases(
            session=session,
            owner_id=first,
            category=KnowledgeBaseCategory.pricing_strategy,
            skip=1,
            limit=1,
        )
        assert result.count == 2
        assert len(result.data) == 1
        assert result.data[0].name in {"定价一", "定价二"}
        assert result.data[0].owner_id == first


def test_resource_routes_reject_other_owner():
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.deps import get_current_user, get_db
    from app.api.routes import alerts, monitoring_tasks

    viewer_id = uuid.uuid4()
    foreign_resource = SimpleNamespace(owner_id=uuid.uuid4())
    app = FastAPI()
    app.include_router(alerts.router)
    app.include_router(monitoring_tasks.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=viewer_id, is_superuser=False
    )
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(
        get=lambda *_: foreign_resource,
        exec=lambda *_: SimpleNamespace(first=lambda: foreign_resource),
    )
    with TestClient(app) as client:
        resource = uuid.uuid4()
        for url in [
            f"/monitoring-tasks/{resource}",
            f"/monitoring-tasks/{resource}/runs",
            f"/alerts/{resource}",
        ]:
            assert client.get(url).status_code == 404
        for url in [
            f"/monitoring-tasks/{resource}/pause",
            f"/monitoring-tasks/{resource}/resume",
            f"/alerts/{resource}/acknowledge",
            f"/alerts/{resource}/resolve",
        ]:
            assert client.post(url).status_code == 404


def test_knowledge_list_validates_pagination_and_category():
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.deps import get_current_user, get_db
    from app.api.routes import knowledge_bases

    app = FastAPI()
    app.include_router(knowledge_bases.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=uuid.uuid4()
    )
    app.dependency_overrides[get_db] = lambda: None
    with TestClient(app) as client:
        for query in ["limit=101", "skip=-1", "category=invalid"]:
            assert client.get(f"/knowledge-bases/?{query}").status_code == 422
    app.dependency_overrides.clear()
    with TestClient(app) as client:
        assert client.get("/knowledge-bases/").status_code == 401
