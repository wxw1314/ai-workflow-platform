"""EC-057 端到端安全与可靠性验收（第三组：故障注入与降级语义）。

这一组回答一个问题：外部依赖坏掉的时候，系统是"安静地给出错误答案"，
还是"明确地告诉你哪里坏了"？前者比宕机更危险，因为决策会建立在假数据上。

覆盖：

1. 数据库不可用：查询层把 DBAPI 错误映射为 database_unavailable，
   工具层输出结构化错误信封，不返回空列表冒充"没有数据"。
2. 知识库检索服务不可用：必须与"检索成功但没命中"区分开。
3. 执行 Adapter 未启用：审批保持 approved，不产生执行记录，可稍后重试。
4. 执行 Adapter 超时：记为 unknown 并停在 executing，绝不自动重投。
5. 环境故障与产品缺陷的边界：错误码是契约，不是随手抛的异常文本。
"""

import json
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlmodel import Session, func, select

from app import crud
from app.domains.analysis import query_service
from app.domains.analysis.agent_tools import build_analysis_tools
from app.domains.analysis.query_schemas import QueryContext, QueryError, QueryErrorCode
from app.domains.approvals import execution_service
from app.domains.approvals.schemas import ApprovalPayload, ApprovalRequestCreate
from app.domains.approvals.service import (
    approve_request,
    create_approval_request,
)
from app.models import User, UserCreate
from app.models_approval import (
    ActionExecution,
    ApprovalActionType,
    ApprovalStatus,
    ApprovalTargetType,
    ExecutionStatus,
)
from app.models_ecommerce import (
    Platform,
    Product,
    ProductStatus,
    SourceType,
)


# --------------------------------------------------------------------------
# 夹具与数据构造
# --------------------------------------------------------------------------


@pytest.fixture()
def owner(db: Session) -> Generator[User]:
    """单账号即可：故障注入不涉及跨租户，只关心降级行为。"""
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec057-fault-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    yield user


@pytest.fixture()
def approver(db: Session) -> Generator[User]:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec057-fault-approver-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    user.is_approver = True
    db.add(user)
    db.commit()
    db.refresh(user)
    yield user


def make_product(db: Session, owner: User, *, price: str = "100.00") -> Product:
    product = Product(
        owner_id=owner.id,
        sku=f"SKU-{uuid.uuid4().hex[:8]}",
        platform=Platform.taobao,
        title="故障注入商品",
        status=ProductStatus.active,
        list_price=Decimal(price),
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def make_approved_request(
    db: Session, requester: User, approver: User, product: Product
) -> "object":
    """构造一条已批准的调价请求。"""
    request = create_approval_request(
        session=db,
        viewer=requester,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": str(product.list_price)},
                after={"price": "95.00"},
                note="EC-057 故障注入",
            ),
        ),
    )
    return approve_request(
        session=db, viewer=approver, request_id=request.id, reason=None
    )


def db_operational_error() -> OperationalError:
    """构造一个真实的 DBAPI 操作错误对象，模拟数据库断连。"""
    return OperationalError(
        "SELECT 1", {}, Exception("server closed the connection unexpectedly")
    )


# --------------------------------------------------------------------------
# 1. 数据库不可用
# --------------------------------------------------------------------------


def test_db_unavailable_maps_to_structured_query_error(
    db: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """数据库断连 → database_unavailable，而不是 500 或空列表。

    为什么必须单独成码：前端和 Agent 需要据此决定"提示稍后重试"，
    而不是得出"这个商品没有数据"的结论。两者语义完全不同。
    """
    def boom(**_kwargs):
        # 注意：这里是 raise，不是 return。返回异常对象会被当成查询结果，
        # 反而绕过错误映射——故障注入最容易写错的地方就在这。
        raise db_operational_error()

    monkeypatch.setattr(query_service, "get_products", boom)

    with pytest.raises(QueryError) as excinfo:
        query_service.list_products(
            db, QueryContext.for_owner(owner.id), limit=10
        )

    assert excinfo.value.code is QueryErrorCode.database_unavailable


def test_connection_error_maps_to_database_unavailable(
    db: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """连接层错误（InterfaceError）与操作错误同等对待。"""

    def boom(**_kwargs):
        # SQLAlchemy 的 DBAPI 异常构造签名是 (statement, params, orig)，
        # 只传 message 会先抛 TypeError，故障注入就变成测自己的 bug 了。
        raise InterfaceError(
            "SELECT 1", {}, Exception("connection already closed")
        )

    monkeypatch.setattr(query_service, "get_products", boom)

    with pytest.raises(QueryError) as excinfo:
        query_service.list_products(
            db, QueryContext.for_owner(owner.id), limit=10
        )

    assert excinfo.value.code is QueryErrorCode.database_unavailable


def test_tool_reports_db_unavailable_instead_of_empty_data(
    db: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工具层遇到数据库故障，必须返回 ok=false，不能返回空列表。

    这是"不编造数据"红线在工具边界的落地：空列表会被模型解读成
    "确实没有商品"，从而给出错误结论。
    """

    def boom(**_kwargs):
        raise OperationalError("SELECT 1", {}, Exception("timeout"))

    monkeypatch.setattr(query_service, "get_products", boom)

    tools = {
        item.name: item
        for item in build_analysis_tools(
            session=db, context=QueryContext.for_owner(owner.id)
        )
    }
    envelope = json.loads(tools["query_products"].invoke({"limit": 5}))

    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "database_unavailable"
    # 不得夹带空 data 字段，避免调用方误读成"没有数据"
    assert "data" not in envelope


def test_tool_does_not_leak_internal_exception_detail(
    db: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非契约异常只回通用错误，不把连接串、SQL、堆栈细节喂给模型。"""

    def boom(**_kwargs):
        raise RuntimeError("psycopg2.OperationalError: password=secret host=10.0.0.1")

    monkeypatch.setattr(query_service, "get_products", boom)

    tools = {
        item.name: item
        for item in build_analysis_tools(
            session=db, context=QueryContext.for_owner(owner.id)
        )
    }
    raw = tools["query_products"].invoke({"limit": 5})

    assert "secret" not in raw
    assert "10.0.0.1" not in raw
    assert json.loads(raw)["error"]["code"] == "internal_error"


# --------------------------------------------------------------------------
# 2. 知识库检索失败 ≠ 没有资料
# --------------------------------------------------------------------------


def test_retrieval_failure_is_distinguishable_from_no_hit(
    db: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """检索服务挂掉时返回错误码；检索成功但无命中时返回 is_empty=True。

    两条路径必须产出不同的信封，否则模型会把"服务不可用"写成
    "知识库里没有相关规定"，这就是用故障冒充事实。
    """
    from app.domains.analysis.knowledge_service import search_business_knowledge
    from app.domains.analysis.knowledge_tools import build_knowledge_tools
    from app.models import KnowledgeBase, KnowledgeBaseCategory
    from app.services.retrieval_service import RetrievalServiceError

    # 建一个知识库，确保走"有库、去检索"的分支
    knowledge_base = KnowledgeBase(
        owner_id=owner.id,
        name=f"故障库-{uuid.uuid4().hex[:8]}",
        category=KnowledgeBaseCategory.business_rules,
    )
    db.add(knowledge_base)
    db.commit()

    def boom(**_kwargs):
        # 必须抛检索层自己的异常类型：knowledge_service 只把
        # RetrievalServiceError 映射为可解释错误码，其他异常会被当成内部缺陷。
        raise RetrievalServiceError(
            "MILVUS_UNAVAILABLE", "milvus timeout", retryable=True
        )

    monkeypatch.setattr(
        "app.domains.analysis.knowledge_service.retrieve_chunks_sync", boom
    )

    tools = build_knowledge_tools(
        session=db, context=QueryContext.for_owner(owner.id)
    )
    tool = next(item for item in tools if item.name == "search_business_knowledge")
    envelope = json.loads(tool.invoke({"query": "返利规则"}))

    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "database_unavailable"
    # 与"没有命中"区分：不得出现 is_empty=True 这种误导性字段
    assert "is_empty" not in envelope
    assert search_business_knowledge is not None


# --------------------------------------------------------------------------
# 3. 执行 Adapter 不可用
# --------------------------------------------------------------------------


def test_unavailable_adapter_keeps_request_approved(
    db: Session, owner: User, approver: User
) -> None:
    """Adapter 未启用时拒绝执行，但审批状态保持 approved，可稍后重试。

    关键点：这是"环境没配好"，不是"审批作废"。如果这里把请求置为 failed，
    运维修好配置后也无法再执行，等于把环境故障写成了业务失败。
    """
    product = make_product(db, owner)
    request = make_approved_request(db, owner, approver, product)

    with pytest.raises(Exception) as excinfo:
        execution_service.execute_approved_action(
            session=db, viewer=owner, request_id=request.id, adapter_key="not-enabled"
        )
    assert "未启用" in str(excinfo.value)

    db.refresh(request)
    assert request.status is ApprovalStatus.approved
    assert (
        db.exec(
            select(func.count())
            .select_from(ActionExecution)
            .where(ActionExecution.request_id == request.id)
        ).one()
        == 0
    )


# --------------------------------------------------------------------------
# 4. Adapter 超时：状态未知且不自动重投
# --------------------------------------------------------------------------


def test_adapter_timeout_is_unknown_and_not_retried(
    db: Session, owner: User, approver: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """外部平台超时 → 结果未知，停在 executing，再调用只返回原记录。

    为什么不能记成 failed：请求可能已经在对方系统生效，
    自动重投会导致一次调价执行两遍。宁可人工核对，也不自动补偿。
    """
    import time

    from app.core.config import settings
    from app.domains.approvals.execution_adapters import ExecutionResult, registry
    from app.domains.approvals.execution_schemas import ExecutionRequest

    unique = uuid.uuid4().hex[:6]

    class SlowAdapter:
        key = f"test-slow-{unique}"

        def supports(self, action_type) -> bool:
            return True

        def execute(self, request: ExecutionRequest) -> ExecutionResult:
            time.sleep(0.4)
            return ExecutionResult.succeeded(external_ref="too-late")

    registry.register(SlowAdapter())
    monkeypatch.setattr(settings, "EXECUTION_TIMEOUT_SECONDS", 0.05)

    product = make_product(db, owner)
    request = make_approved_request(db, owner, approver, product)

    first = execution_service.execute_approved_action(
        session=db,
        viewer=owner,
        request_id=request.id,
        adapter_key=SlowAdapter.key,
    )

    assert first.status is ExecutionStatus.unknown
    assert first.error_code == "timeout"
    db.refresh(request)
    assert request.status is ApprovalStatus.executing

    # 再次调用：命中幂等键，返回同一条记录，不会重放 Adapter
    second = execution_service.execute_approved_action(
        session=db,
        viewer=owner,
        request_id=request.id,
        adapter_key=SlowAdapter.key,
    )
    assert second.id == first.id
    assert (
        db.exec(
            select(func.count())
            .select_from(ActionExecution)
            .where(ActionExecution.request_id == request.id)
        ).one()
        == 1
    )
