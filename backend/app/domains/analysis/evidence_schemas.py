"""Evidence contract for authorized, minimized inputs to business analysis."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

type EvidenceId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
type EvidenceText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]
type Limitations = Annotated[tuple[EvidenceText, ...], Field(max_length=20)]


class EvidenceModel(BaseModel):
    # 拒绝契约外字段，避免原始数据混入证据。冻结实例以保留校验结果。
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidencePeriod(EvidenceModel):
    """Half-open observation interval, or a point when the endpoints are equal."""

    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.end < self.start:
            raise ValueError("evidence period end precedes start")
        return self


class RagEvidenceSource(EvidenceModel):
    kind: Literal["rag_chunk"]
    document_id: UUID
    chunk_id: UUID

    @classmethod
    def from_chunk(cls, chunk: Mapping[str, object]) -> Self:
        """Project identifiers from an already-authorized retrieval result."""
        # 文档归属由检索调用方校验。证据只保存引用所需的两个 ID。
        return cls.model_validate(
            {
                "kind": "rag_chunk",
                "document_id": chunk.get("document_id"),
                "chunk_id": chunk.get("chunk_id"),
            }
        )


class SalesEvidenceSource(EvidenceModel):
    """Order and order-item aggregate. Evidence subject_id identifies the product."""

    kind: Literal["sales_orders"]


class CompetitorEvidenceSource(EvidenceModel):
    kind: Literal["competitor_snapshot"]
    snapshot_id: UUID


class PricingEvidenceSource(EvidenceModel):
    """Cost and fee snapshot effective at query time. Evidence subject_id is the product."""

    kind: Literal["pricing_cost"]


type EvidenceSource = Annotated[
    RagEvidenceSource | SalesEvidenceSource | CompetitorEvidenceSource | PricingEvidenceSource,
    Field(discriminator="kind"),
]


class EvidenceItem(EvidenceModel):
    # id 在包内唯一。metric 标识指标，subject_id 标识指标所属对象。
    id: EvidenceId
    metric: EvidenceId | None = None
    subject_id: UUID | None = None
    # definition 记录计算口径，例如按退款后净额统计。None 表示值缺失，0 是有效值。
    definition: EvidenceText | None = None
    value: Annotated[Decimal, Field(allow_inf_nan=False)] | None = None
    unit: EvidenceId | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    # period 是数据对应的业务时段。collected_at 是来源实际采集数据的时间。
    period: EvidencePeriod | None = None
    source: EvidenceSource | None = None
    collected_at: AwareDatetime | None = None
    # 覆盖率为 0 到 1 的比例，未知时留空。覆盖率的计算口径记入 limitations。
    coverage: Annotated[Decimal, Field(ge=0, le=1)] | None = None
    status: Literal["available", "partial", "stale", "conflict", "unavailable"]
    limitations: Limitations = ()

    @model_validator(mode="after")
    def check_availability(self) -> Self:
        if self.status != "available" and not self.limitations:
            raise ValueError("limited evidence requires a limitation")
        if self.status == "unavailable":
            if self.value is not None:
                raise ValueError("unavailable evidence cannot have a metric value")
        elif self.source is None:
            raise ValueError("evidence requires a traceable source")
        elif (
            isinstance(self.source, CompetitorEvidenceSource)
            and self.collected_at is None
        ):
            raise ValueError("competitor snapshot evidence requires a collection time")
        if (
            self.coverage is not None
            and self.coverage < 1
            and self.status == "available"
        ):
            raise ValueError(
                "incomplete coverage requires an explicit evidence limitation"
            )
        return self

    @model_validator(mode="after")
    def check_metric(self) -> Self:
        if (self.unit == "money") != (self.currency is not None):
            raise ValueError("a currency is required exactly for the money unit")
        if self.metric is None:
            # 知识库文本可仅凭分块引用提供依据。销售和竞品数据必须具名。
            if any(
                field is not None for field in (self.value, self.unit, self.definition)
            ):
                raise ValueError("metric fields require a metric name")
            if isinstance(
                self.source,
                (SalesEvidenceSource, CompetitorEvidenceSource, PricingEvidenceSource),
            ):
                raise ValueError("business data sources require a metric name")
        elif self.status != "unavailable" and (
            self.value is None
            or not all((self.unit, self.subject_id, self.definition, self.period))
        ):
            raise ValueError(
                "a measured metric requires value, unit, subject, definition and period"
            )
        return self


class EvidenceClaim(EvidenceModel):
    id: EvidenceId
    kind: Literal["fact", "inference", "assumption"]
    text: EvidenceText
    # 引用同一个 EvidenceBundle 中的证据项 ID。假设可以暂时没有引用。
    evidence_ids: Annotated[tuple[EvidenceId, ...], Field(max_length=50)] = ()

    @model_validator(mode="after")
    def check_references(self) -> Self:
        if self.kind != "assumption" and not self.evidence_ids:
            raise ValueError("a fact or inference requires evidence references")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("duplicate evidence reference")
        return self


class EvidenceBundle(EvidenceModel):
    items: Annotated[tuple[EvidenceItem, ...], Field(max_length=200)] = ()
    claims: Annotated[tuple[EvidenceClaim, ...], Field(max_length=100)] = ()
    limitations: Limitations = ()

    @model_validator(mode="after")
    def check_claim_evidence(self) -> Self:
        items = {item.id: item for item in self.items}
        if len(items) != len(self.items):
            raise ValueError("duplicate evidence item ID")
        if len({claim.id for claim in self.claims}) != len(self.claims):
            raise ValueError("duplicate claim ID")

        # 检查包内同指标、同对象、同时段的观测，避免只引用其中一条来掩盖冲突。
        observations: dict[
            tuple[str, UUID | None, EvidencePeriod | None],
            set[tuple[str | None, str | None, str | None, Decimal | None]],
        ] = {}
        reported_conflicts: set[tuple[str, UUID | None, EvidencePeriod | None]] = set()
        for item in self.items:
            if item.metric is not None and item.status in {
                "available",
                "partial",
                "conflict",
            }:
                key = (item.metric, item.subject_id, item.period)
                observations.setdefault(key, set()).add(
                    (item.definition, item.unit, item.currency, item.value)
                )
                if item.status == "conflict":
                    reported_conflicts.add(key)

        for claim in self.claims:
            definitions: dict[str, tuple[str | None, str | None, str | None]] = {}
            for evidence_id in claim.evidence_ids:
                item = items.get(evidence_id)
                if item is None:
                    raise ValueError(f"unknown evidence ID: {evidence_id}")
                if claim.kind == "assumption":
                    continue
                if item.status not in {"available", "partial"}:
                    raise ValueError(
                        f"evidence is unusable for a fact or inference: {evidence_id}"
                    )
                if item.metric is None:
                    continue
                key = (item.metric, item.subject_id, item.period)
                if key in reported_conflicts or len(observations[key]) > 1:
                    raise ValueError(
                        f"conflicting observations for evidence: {evidence_id}"
                    )
                # 同一结论可比较不同时段或对象，但同一指标必须使用一致口径。
                definition = (item.definition, item.unit, item.currency)
                if definitions.setdefault(item.metric, definition) != definition:
                    raise ValueError(
                        f"incompatible definitions, units or currencies: {evidence_id}"
                    )
        return self
