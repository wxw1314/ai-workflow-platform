"""独立测试：不加载应用凭据、不访问真实接口或业务数据库。"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import CheckConstraint, MetaData
from sqlmodel import Session, create_engine, select

from app.domains.competitors.collection_service import collect_price
from app.domains.competitors.provider import ProviderConfig, ProviderRegistry
from app.domains.competitors.provider_schemas import (
    ProviderBlockedError,
    ProviderObservation,
    ProviderRequest,
    ProviderSchemaError,
)
from app.domains.competitors.service import CompetitorProductNotFoundError
from app.domains.competitors.taobao_provider import TaobaoProvider, sign_top
from app.models import User  # noqa: I001
from app.models_ecommerce import (
    CollectionRun,
    Competitor,
    CompetitorProduct,
    CompetitorSnapshot,
    Platform,
    SnapshotStatus,
    SourceType,
)


async def public_dns(_host):
    return ["8.8.8.8"]


def test_official_hmac_vector():
    # Python 标准库 HMAC-MD5 RFC 2202 向量；同时验证键排序及排除 sign。
    assert (
        sign_top({"Hi ": "There", "sign": "ignored"}, "\x0b" * 16)
        == "9294727A3638BB1C13F48EF8158BFC9D"
    )
    assert sign_top({"b": "2", "a": "1"}, "secret") == sign_top(
        {"a": "1", "b": "2"}, "secret"
    )


def test_signed_post_and_decimal_mapping():
    def handler(req):
        assert req.method == "POST"
        assert str(req.url) == "https://eco.taobao.com/router/rest"
        params = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        assert params["method"] == "taobao.item.get"
        assert params["num_iid"] == "12345"
        assert params["session"] == "test-session"
        assert params["sign"] == sign_top(params, "test-secret")
        return httpx.Response(
            200,
            json={"item_get_response": {"item": {"num_iid": 12345, "price": "29.90"}}},
        )

    provider = TaobaoProvider(
        app_key="test-key",
        app_secret="test-secret",
        session="test-session",
        transport=httpx.MockTransport(handler),
        resolver=public_dns,
    )
    obs = asyncio.run(
        provider.fetch(ProviderRequest(provider_key="taobao_top", external_id="12345"))
    )
    assert obs.price == Decimal("29.90")
    assert obs.currency == "CNY"
    assert obs.source_updated_at is None
    assert obs.list_price is None


@pytest.mark.parametrize(
    "item",
    [
        None,
        {},
        {"num_iid": 999, "price": "12"},
        {"num_iid": 12345},
        {"num_iid": 12345, "price": True},
        {"num_iid": 12345, "price": "0"},
        {"num_iid": 12345, "price": "NaN"},
    ],
)
def test_reject_invalid_items(item):
    provider = TaobaoProvider(app_key="test-key", app_secret="test-secret")
    with pytest.raises(ProviderSchemaError):
        provider._parse_safe(
            {"item_get_response": {"item": item}},
            ProviderRequest(provider_key="taobao_top", external_id="12345"),
        )


def test_error_does_not_expose_response():
    provider = TaobaoProvider(app_key="test-key", app_secret="test-secret")
    with pytest.raises(ProviderBlockedError) as exc:
        provider.parse(
            {"error_response": {"msg": "secret-value"}},
            ProviderRequest(provider_key="taobao_top", external_id="12345"),
        )
    assert "secret-value" not in str(exc.value)


@pytest.fixture
def store():
    engine = create_engine("sqlite://")
    tables = [
        User.__table__,
        Competitor.__table__,
        CompetitorProduct.__table__,
        CollectionRun.__table__,
        CompetitorSnapshot.__table__,
    ]
    # SQLite 验证业务编排；PostgreSQL 正则约束在副本中替换，原模型不变。
    metadata = MetaData()
    for table in tables:
        copied = table.to_metadata(metadata)
        for constraint in list(copied.constraints):
            if isinstance(constraint, CheckConstraint) and " ~ " in str(
                constraint.sqltext
            ):
                copied.constraints.remove(constraint)
                copied.append_constraint(CheckConstraint("length(currency) = 3"))
    metadata.create_all(engine)
    owner = uuid4()
    with Session(engine) as session:
        session.add(
            User(id=owner, email="collection@example.com", hashed_password="unused")
        )
        competitor = Competitor(
            owner_id=owner,
            name="test",
            platform=Platform.taobao,
            source_type=SourceType.manual,
        )
        session.add(competitor)
        session.flush()
        item = CompetitorProduct(
            owner_id=owner,
            competitor_id=competitor.id,
            external_id="12345",
            display_name="test",
            source_type=SourceType.manual,
        )
        session.add(item)
        session.commit()
        item_id = item.id
    yield engine, owner, item_id
    engine.dispose()


class FakeProvider:
    config = ProviderConfig(key="taobao_top")

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    async def fetch(self, _request):
        self.calls += 1
        if self.fail:
            raise ProviderBlockedError("test failure")
        return ProviderObservation(
            status=SnapshotStatus.ok,
            price="29.90",
            currency="CNY",
            observed_at=datetime(2026, 12, 1, tzinfo=UTC),
            source_ref="test",
        )


def registry_for(provider):
    registry = ProviderRegistry()
    registry.register(provider)
    return registry


def test_collection_persists_batch_and_deduplicates(store):
    engine, owner, item_id = store
    registry = registry_for(FakeProvider())

    async def run():
        for _ in range(2):
            await collect_price(
                session_factory=lambda: Session(engine),
                owner_id=owner,
                competitor_product_id=item_id,
                registry=registry,
            )

    asyncio.run(run())
    with Session(engine) as session:
        snapshots = session.exec(select(CompetitorSnapshot)).all()
        assert len(snapshots) == 1
        assert snapshots[0].collection_run_id is not None
        assert snapshots[0].price == Decimal("29.90")
        runs = session.exec(select(CollectionRun)).all()
        assert len(runs) == 2
        assert all(r.status.value == "succeeded" for r in runs)


def test_cross_owner_never_fetches(store):
    engine, _, item_id = store
    provider = FakeProvider()
    with pytest.raises(CompetitorProductNotFoundError):
        asyncio.run(
            collect_price(
                session_factory=lambda: Session(engine),
                owner_id=uuid4(),
                competitor_product_id=item_id,
                registry=registry_for(provider),
            )
        )
    assert provider.calls == 0


def test_failure_marks_batch_and_does_not_write_price(store):
    engine, owner, item_id = store
    with pytest.raises(ProviderBlockedError):
        asyncio.run(
            collect_price(
                session_factory=lambda: Session(engine),
                owner_id=owner,
                competitor_product_id=item_id,
                registry=registry_for(FakeProvider(True)),
            )
        )
    with Session(engine) as session:
        assert session.exec(select(CompetitorSnapshot)).all() == []
        assert session.exec(select(CollectionRun)).one().status.value == "failed"


@pytest.mark.parametrize("fail", [False, True])
def test_scheduler_collects_before_evaluation_and_stops_on_failure(monkeypatch, fail):
    from types import SimpleNamespace

    from app.domains.competitors import collection_service
    from app.domains.monitoring import rules, scheduler, service
    from app.models_ecommerce import MonitoringTaskStatus, MonitoringTaskType

    calls = []
    active = []
    task = SimpleNamespace(
        status=MonitoringTaskStatus.active,
        owner_id=uuid4(),
        task_type=MonitoringTaskType.price_monitor,
        target_id=uuid4(),
        threshold_config={},
        config_version=1,
    )

    class FakeSession:
        def __enter__(self):
            active.append(self)
            return self

        def __exit__(self, *_args):
            active.remove(self)

        def get(self, *_args):
            return task

    async def collect(**_kwargs):
        assert active == []
        calls.append("collect")
        if fail:
            raise ProviderBlockedError("failure")
        return "inserted"

    def evaluate(**_kwargs):
        calls.append("evaluate")
        return []

    def finish(**kwargs):
        calls.append("succeeded" if kwargs["succeeded"] else "failed")

    monkeypatch.setattr(collection_service, "collect_price", collect)
    monkeypatch.setattr(
        service,
        "start_run",
        lambda **_kw: SimpleNamespace(
            id=uuid4(), status=SimpleNamespace(value="running")
        ),
    )
    monkeypatch.setattr(service, "finish_run", finish)
    monkeypatch.setattr(rules, "evaluate_price", evaluate)
    asyncio.run(scheduler._dispatch(uuid4(), FakeSession))
    assert calls == (
        ["collect", "failed"] if fail else ["collect", "evaluate", "succeeded"]
    )


def test_collection_closes_session_during_network(store):
    engine, owner, item_id = store
    active = []

    class TrackedSession(Session):
        def __enter__(self):
            active.append(self)
            return super().__enter__()

        def __exit__(self, *args):
            active.remove(self)
            return super().__exit__(*args)

    class CheckingProvider(FakeProvider):
        async def fetch(self, request):
            assert active == []
            return await super().fetch(request)

    asyncio.run(
        collect_price(
            session_factory=lambda: TrackedSession(engine),
            owner_id=owner,
            competitor_product_id=item_id,
            registry=registry_for(CheckingProvider()),
        )
    )


def test_target_changed_during_request_rejects_write(store):
    engine, owner, item_id = store

    class ChangingProvider(FakeProvider):
        async def fetch(self, request):
            with Session(engine) as session:
                item = session.get(CompetitorProduct, item_id)
                item.external_id = "99999"
                session.add(item)
                session.commit()
            return await super().fetch(request)

    with pytest.raises(ProviderBlockedError):
        asyncio.run(
            collect_price(
                session_factory=lambda: Session(engine),
                owner_id=owner,
                competitor_product_id=item_id,
                registry=registry_for(ChangingProvider()),
            )
        )
    with Session(engine) as session:
        assert session.exec(select(CompetitorSnapshot)).all() == []
