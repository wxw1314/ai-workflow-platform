"""向量库客户端的惰性初始化测试。

Milvus 只是知识库功能的依赖，不应在导入期建连——否则 Milvus 不可达时
整个 API（含监控任务、告警等无关功能）都无法启动。
"""

from app.services import vector_store_service


def test_vector_store_does_not_connect_until_first_use(monkeypatch) -> None:
    created: list[dict] = []

    class FakeClient:
        def __init__(self, **kwargs):
            created.append(kwargs)

    monkeypatch.setattr(vector_store_service, "MilvusClient", FakeClient)

    store = vector_store_service.MilvusVectorStore()
    assert created == [], "构造实例时不应建立 Milvus 连接"

    _ = store.client
    assert len(created) == 1, "首次访问时才建立连接"

    _ = store.client
    assert len(created) == 1, "连接应复用，不重复建立"


def test_module_level_singleton_is_not_connected() -> None:
    """模块级单例在导入阶段不持有已建立的连接。"""
    store = vector_store_service.milvus_vector_store
    assert store._client is None
