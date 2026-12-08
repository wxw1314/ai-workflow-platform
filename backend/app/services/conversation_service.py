from uuid import UUID


def build_conversation_thread_id(
    *,
    owner_id: UUID,
    knowledge_base_id: UUID,
    conversation_id: UUID,
) -> str:
    """
    构造知识库 Agent LangGraph Checkpointer 使用的 thread_id。

    同一个用户、知识库和会话组合，
    始终对应唯一的 LangGraph thread。
    """
    return (
        f"user:{owner_id}:"
        f"kb:{knowledge_base_id}:"
        f"session:{conversation_id}"
    )


def build_analysis_thread_id(
    *,
    owner_id: UUID,
    conversation_id: UUID,
) -> str:
    """构造经营分析 Agent LangGraph Checkpointer 使用的 thread_id。

    命名空间前缀 ``analysis:`` 与知识库 Agent 的 ``kb:`` 隔离，
    两种 Agent 不会共用 Checkpointer 历史记录。
    """
    return f"user:{owner_id}:analysis:{conversation_id}"
