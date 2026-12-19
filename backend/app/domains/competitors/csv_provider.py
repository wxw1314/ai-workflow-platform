"""CSV Provider Adapter（EC-025）：合法数据来源的第一种实现。

将 CSV 文件转为符合 Provider 协议的单条查询接口：
- 构造时把整个 CSV 解析为内存索引；
- fetch() 按 external_id 查索引，查不到返回 missing；
- 完全复用 EC-023 的 CSV 解析能力，不重复造轮子；
- 不落盘、不写库、只返回观测值。

适用场景：用户提供 CSV 文件，或从授权 API 一次性导出的批量快照。
已知限制：数据在构造时已定，不实时；这是 CSV 静态快照的本质。
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from app.domains.competitors.import_schemas import TEMPLATE_COLUMNS
from app.domains.competitors.import_service import (
    ImportFileError,
    build_snapshot_write,
    decode_csv_bytes,
    parse_csv,
)
from app.domains.competitors.provider import ProviderConfig
from app.domains.competitors.provider_schemas import (
    ProviderObservation,
    ProviderRequest,
    ProviderSchemaError,
)
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.models_ecommerce import SnapshotStatus


@dataclass(frozen=True)
class CsvSourceManifest:
    """CSV 来源元数据：记录来源标识、授权说明、采集时间和字段映射。"""

    source_key: str
    authorization_description: str
    collected_at: datetime
    field_mapping: dict[str, str]  # 原始列名 → 标准字段说明


def _snapshot_to_observation(data: SnapshotWrite, collected_at: datetime) -> ProviderObservation:
    """SnapshotWrite → ProviderObservation，source_type 不入 Observation。"""
    return ProviderObservation(
        status=data.status,
        observed_at=data.observed_at,
        currency=data.currency,
        price=data.price,
        list_price=data.list_price,
        rating=data.rating,
        review_count=data.review_count,
        source_updated_at=data.source_updated_at,
        source_ref=data.source_ref or f"csv_collected_{collected_at.isoformat()}",
    )


class CsvProvider:
    """实现 CompetitorPriceProvider：构造时预解析整张 CSV 为索引，fetch() 按 key 查。"""

    def __init__(
        self,
        config: ProviderConfig,
        manifest: CsvSourceManifest,
        index: dict[str, ProviderObservation],
    ) -> None:
        if config.key != manifest.source_key:
            raise ValueError("config.key must match manifest.source_key")
        self._config = config
        self._manifest = manifest
        self._index = index

    @property
    def config(self) -> ProviderConfig:
        return self._config

    @property
    def manifest(self) -> CsvSourceManifest:
        return self._manifest

    async def fetch(self, request: ProviderRequest) -> ProviderObservation:
        if request.provider_key != self._config.key:
            raise ProviderSchemaError("provider key mismatch")
        obs = self._index.get(request.external_id)
        if obs is not None:
            return obs
        # 查不到返回 missing，不抛异常（符合 Provider 协议：404 → missing）
        return ProviderObservation(
            status=SnapshotStatus.missing,
            observed_at=self._manifest.collected_at,
            currency="USD",  # missing 时币种不重要，取默认值
            source_ref=f"csv_not_found_{self._manifest.collected_at.isoformat()}",
        )


def load_csv_provider(
    *,
    content: bytes,
    source_key: str,
    authorization_description: str,
    collected_at: datetime | None = None,
) -> CsvProvider:
    """工厂函数：把 CSV 字节流解析为 CsvProvider。

    复用 EC-023 的 decode_csv_bytes + parse_csv + build_snapshot_write，
    整批失败抛 ImportFileError 或 ProviderSchemaError。
    """
    if not source_key or len(source_key) > 64:
        raise ValueError("source_key required, max 64 chars")
    if not authorization_description:
        raise ValueError("authorization_description required")
    if collected_at is None:
        collected_at = datetime.now(UTC)
    if collected_at.tzinfo is None or collected_at.utcoffset() is None:
        raise ValueError("collected_at must be timezone-aware")

    try:
        text = decode_csv_bytes(content)
        header, rows = parse_csv(text)
    except ImportFileError as e:
        raise ProviderSchemaError(str(e)) from e

    index: dict[str, ProviderObservation] = {}
    for number, cells in rows:
        try:
            external_id, snapshot = build_snapshot_write(header, cells)
            if external_id in index:
                raise ProviderSchemaError(
                    f"duplicate external_id in CSV: {external_id}"
                )
            index[external_id] = _snapshot_to_observation(snapshot, collected_at)
        except Exception as e:
            raise ProviderSchemaError(
                f"row {number}: {str(e)[:100]}"
            ) from e

    field_mapping = {col: col for col in TEMPLATE_COLUMNS if col in header}
    manifest = CsvSourceManifest(
        source_key=source_key,
        authorization_description=authorization_description,
        collected_at=collected_at,
        field_mapping=field_mapping,
    )
    config = ProviderConfig(
        key=source_key,
        allowed_hosts=frozenset(),  # CSV 不涉及网络
        timeout_seconds=0.1,
        max_attempts=1,
    )
    return CsvProvider(config=config, manifest=manifest, index=index)
