"""EC-025 CSV Provider Adapter 测试。

覆盖：
- CsvSourceManifest 字段完整性
- load_csv_provider 正常构建
- fetch() 命中 → 返回正确 ProviderObservation
- fetch() 未命中 → status=missing，无价格字段
- 空文件 / 格式错误 → ProviderSchemaError
- duplicate external_id → ProviderSchemaError
- 注册进 ProviderRegistry → fetch_observation 正常调用
- to_snapshot_write 映射 → source_type=provider
- 静态依赖：csv_provider 不 import app.api.*，不 import sqlmodel Session

项目未安装 pytest-asyncio，异步用例统一用 asyncio.run 驱动。
"""

import ast
import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.domains.competitors.csv_provider import (
    CsvProvider,
    CsvSourceManifest,
    load_csv_provider,
)
from app.domains.competitors.provider import (
    ProviderRegistry,
    fetch_observation,
    to_snapshot_write,
)
from app.domains.competitors.provider_schemas import (
    ProviderRequest,
    ProviderSchemaError,
)
from app.models_ecommerce import SnapshotStatus, SourceType

# ---------------------------------------------------------------------------
# 测试用 CSV 内容
# ---------------------------------------------------------------------------

VALID_CSV = (
    b"external_id,observed_at,currency,price,list_price,status,rating,review_count,source_ref,source_updated_at\n"
    b"SKU-001,2026-12-01T08:00:00+08:00,CNY,99.50,120.00,ok,4.5,128,csv,2026-12-01T07:30:00+08:00\n"
    b"SKU-002,2026-12-01T08:00:00+08:00,CNY,59.00,,ok,,,csv,\n"
)

MISSING_CSV = (
    b"external_id,observed_at,currency,price\n"
    b"SKU-001,2026-12-01T08:00:00+08:00,CNY,99.50\n"
)

DUPLICATE_CSV = (
    b"external_id,observed_at,currency,price\n"
    b"SKU-001,2026-12-01T08:00:00+08:00,CNY,99.50\n"
    b"SKU-001,2026-12-01T09:00:00+08:00,CNY,88.00\n"
)

COLLECTED_AT = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

SOURCE_KEY = "csv_upload"
AUTH_DESC = "用户授权上传的 CSV 文件，来源为自有系统导出"


# ---------------------------------------------------------------------------
# CsvSourceManifest
# ---------------------------------------------------------------------------

class TestCsvSourceManifest:
    def test_fields_present(self):
        m = CsvSourceManifest(
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
            field_mapping={"external_id": "external_id", "currency": "currency"},
        )
        assert m.source_key == SOURCE_KEY
        assert m.authorization_description == AUTH_DESC
        assert m.collected_at == COLLECTED_AT
        assert "external_id" in m.field_mapping

    def test_field_mapping_non_empty(self):
        m = CsvSourceManifest(
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
            field_mapping={"observed_at": "observed_at"},
        )
        assert len(m.field_mapping) >= 1


# ---------------------------------------------------------------------------
# load_csv_provider 正常路径
# ---------------------------------------------------------------------------

class TestLoadCsvProvider:
    def test_builds_provider(self):
        p = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        assert isinstance(p, CsvProvider)
        assert p.config.key == SOURCE_KEY

    def test_manifest_populated(self):
        p = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        m = p.manifest
        assert m.source_key == SOURCE_KEY
        assert m.authorization_description == AUTH_DESC
        assert m.collected_at == COLLECTED_AT
        assert len(m.field_mapping) > 0

    def test_field_mapping_contains_csv_columns(self):
        p = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        assert "external_id" in p.manifest.field_mapping
        assert "currency" in p.manifest.field_mapping

    def test_defaults_collected_at_to_now_when_omitted(self):
        before = datetime.now(UTC)
        p = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
        )
        after = datetime.now(UTC)
        assert before <= p.manifest.collected_at <= after

    def test_source_key_too_long_raises(self):
        with pytest.raises(ValueError, match="source_key"):
            load_csv_provider(
                content=VALID_CSV,
                source_key="x" * 65,
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )

    def test_empty_source_key_raises(self):
        with pytest.raises(ValueError, match="source_key"):
            load_csv_provider(
                content=VALID_CSV,
                source_key="",
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )

    def test_empty_auth_description_raises(self):
        with pytest.raises(ValueError, match="authorization_description"):
            load_csv_provider(
                content=VALID_CSV,
                source_key=SOURCE_KEY,
                authorization_description="",
                collected_at=COLLECTED_AT,
            )

    def test_naive_collected_at_raises(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            load_csv_provider(
                content=VALID_CSV,
                source_key=SOURCE_KEY,
                authorization_description=AUTH_DESC,
                collected_at=datetime(2026, 12, 1, 10, 0, 0),  # naive
            )


# ---------------------------------------------------------------------------
# 错误路径
# ---------------------------------------------------------------------------

class TestLoadCsvProviderErrors:
    def test_empty_file_raises_schema_error(self):
        with pytest.raises(ProviderSchemaError):
            load_csv_provider(
                content=b"",
                source_key=SOURCE_KEY,
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )

    def test_missing_required_column_raises(self):
        bad = b"external_id,price\nSKU-001,99.00\n"
        with pytest.raises(ProviderSchemaError):
            load_csv_provider(
                content=bad,
                source_key=SOURCE_KEY,
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )

    def test_no_data_rows_raises(self):
        header_only = b"external_id,observed_at,currency\n"
        with pytest.raises(ProviderSchemaError):
            load_csv_provider(
                content=header_only,
                source_key=SOURCE_KEY,
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )

    def test_duplicate_external_id_raises(self):
        with pytest.raises(ProviderSchemaError, match="duplicate"):
            load_csv_provider(
                content=DUPLICATE_CSV,
                source_key=SOURCE_KEY,
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )

    def test_invalid_price_raises(self):
        bad = b"external_id,observed_at,currency,price\nSKU-001,2026-12-01T08:00:00+08:00,CNY,not_a_number\n"
        with pytest.raises(ProviderSchemaError):
            load_csv_provider(
                content=bad,
                source_key=SOURCE_KEY,
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )

    def test_binary_file_raises(self):
        with pytest.raises(ProviderSchemaError):
            load_csv_provider(
                content=b"\xff\xd8\xff\xe0binary",
                source_key=SOURCE_KEY,
                authorization_description=AUTH_DESC,
                collected_at=COLLECTED_AT,
            )


# ---------------------------------------------------------------------------
# fetch() 命中路径
# ---------------------------------------------------------------------------

class TestCsvProviderFetchHit:
    @pytest.fixture
    def provider(self):
        return load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )

    def test_hit_returns_ok_status(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        assert obs.status == SnapshotStatus.ok

    def test_hit_price_matches_csv(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        assert obs.price == Decimal("99.50")

    def test_hit_list_price_matches_csv(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        assert obs.list_price == Decimal("120.00")

    def test_hit_currency_matches_csv(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        assert obs.currency == "CNY"

    def test_hit_rating_matches_csv(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        assert obs.rating == Decimal("4.5")

    def test_hit_review_count_matches_csv(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        assert obs.review_count == 128

    def test_hit_observed_at_timezone_aware(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        assert obs.observed_at.tzinfo is not None

    def test_hit_optional_fields_none_when_absent(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-002")
        obs = asyncio.run(provider.fetch(req))
        assert obs.list_price is None
        assert obs.rating is None
        assert obs.review_count is None

    def test_provider_key_mismatch_raises(self, provider):
        req = ProviderRequest(provider_key="other_source", external_id="SKU-001")
        with pytest.raises(ProviderSchemaError, match="mismatch"):
            asyncio.run(provider.fetch(req))


# ---------------------------------------------------------------------------
# fetch() 未命中路径
# ---------------------------------------------------------------------------

class TestCsvProviderFetchMiss:
    @pytest.fixture
    def provider(self):
        return load_csv_provider(
            content=MISSING_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )

    def test_miss_returns_missing_status(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="NONEXISTENT")
        obs = asyncio.run(provider.fetch(req))
        assert obs.status == SnapshotStatus.missing

    def test_miss_no_price_fields(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="NONEXISTENT")
        obs = asyncio.run(provider.fetch(req))
        assert obs.price is None
        assert obs.list_price is None

    def test_miss_observed_at_is_collected_at(self, provider):
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="NONEXISTENT")
        obs = asyncio.run(provider.fetch(req))
        assert obs.observed_at == COLLECTED_AT


# ---------------------------------------------------------------------------
# ProviderRegistry 集成
# ---------------------------------------------------------------------------

class TestProviderRegistryIntegration:
    def test_registered_provider_reachable_via_fetch_observation(self):
        provider = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        registry = ProviderRegistry()
        registry.register(provider)
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(fetch_observation(registry, req))
        assert obs.status == SnapshotStatus.ok
        assert obs.price == Decimal("99.50")

    def test_registered_key_is_source_key(self):
        provider = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        registry = ProviderRegistry()
        registry.register(provider)
        assert SOURCE_KEY in registry.keys()

    def test_unregistered_key_raises_unsupported(self):
        from app.domains.competitors.provider_schemas import ProviderUnsupportedError
        registry = ProviderRegistry()
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        with pytest.raises(ProviderUnsupportedError):
            asyncio.run(fetch_observation(registry, req))


# ---------------------------------------------------------------------------
# to_snapshot_write 映射
# ---------------------------------------------------------------------------

class TestToSnapshotWrite:
    def test_source_type_is_provider(self):
        provider = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        sw = to_snapshot_write(obs)
        assert sw.source_type == SourceType.provider

    def test_price_preserved_in_snapshot_write(self):
        provider = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="SKU-001")
        obs = asyncio.run(provider.fetch(req))
        sw = to_snapshot_write(obs)
        assert sw.price == Decimal("99.50")
        assert sw.currency == "CNY"

    def test_missing_obs_maps_to_missing_snapshot(self):
        provider = load_csv_provider(
            content=VALID_CSV,
            source_key=SOURCE_KEY,
            authorization_description=AUTH_DESC,
            collected_at=COLLECTED_AT,
        )
        req = ProviderRequest(provider_key=SOURCE_KEY, external_id="NOTFOUND")
        obs = asyncio.run(provider.fetch(req))
        sw = to_snapshot_write(obs)
        assert sw.status == SnapshotStatus.missing
        assert sw.price is None


# ---------------------------------------------------------------------------
# 静态依赖检查
# ---------------------------------------------------------------------------

class TestStaticDependencies:
    def _get_imports(self, module_path: Path) -> list[str]:
        """提取模块顶层 import 语句中的模块名。"""
        source = module_path.read_text()
        tree = ast.parse(source)
        names: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    names.append(node.module)
        return names

    def test_no_app_api_import(self):
        path = Path(__file__).parents[2] / "app" / "domains" / "competitors" / "csv_provider.py"
        imports = self._get_imports(path)
        api_imports = [n for n in imports if n.startswith("app.api")]
        assert api_imports == [], f"csv_provider imports app.api: {api_imports}"

    def test_no_sqlmodel_session_import(self):
        path = Path(__file__).parents[2] / "app" / "domains" / "competitors" / "csv_provider.py"
        source = path.read_text()
        # 只要没有从 sqlmodel 直接 import Session 就满足约束
        assert "from sqlmodel" not in source, "csv_provider must not import sqlmodel"
        assert "import sqlmodel" not in source, "csv_provider must not import sqlmodel"
