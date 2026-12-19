"""EC-036 经营分析报告 DTO。

在 EC-030 EvidenceBundle 之上组合结构化分析报告：
结论、关键指标、证据、推断、限制和建议。

设计边界：
- 推断（inference）必须引用证据 ID；结论（conclusion）和建议（recommendation）
  为文本，不引用事实性数据时不强制。
- 建议只是文本，不触发任何执行；用户后续操作必须走审批模块。
- evidence_bundle 缺失时报告仍合法（数据不足或解析降级场景）。
- 序列化结果必须控制在 SSE 事件大小上限内。
"""

import logging
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.domains.analysis.evidence_schemas import EvidenceBundle

logger = logging.getLogger(__name__)

type ReportText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]
type MetricName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
type SectionKind = Literal["conclusion", "inference", "recommendation", "limitation"]

# 单条报告序列化后的字符上限（SSE 事件大小保护）
MAX_REPORT_JSON_CHARS = 100_000


class ReportStatus(StrEnum):
    """报告完成度。partial 表示工具受限或证据不足，结论不完整。"""

    complete = "complete"
    partial = "partial"
    degraded = "degraded"


class ReportModel(BaseModel):
    # 拒绝契约外字段；冻结实例以保留校验结果。
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReportMetric(ReportModel):
    """报告中的关键指标摘要；详细口径与证据在 EvidenceBundle 中。"""

    name: MetricName
    label: str | None = Field(default=None, max_length=128)
    # 数值以字符串承载 Decimal，保留精度；None 表示该指标缺失。
    value: str | None = Field(default=None, pattern=r"^-?\d+(\.\d+)?$")
    unit: MetricName | None = None
    # unit 为 money 时必须带币种，其他单位不允许出现币种。
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    # 指向 EvidenceBundle 中的证据项 ID（可选）。
    evidence_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def check_unit_currency(self) -> Self:
        if self.unit == "money" and self.currency is None:
            raise ValueError("money unit requires a currency")
        if self.unit != "money" and self.currency is not None:
            raise ValueError("a currency is only allowed for the money unit")
        return self


class ReportSection(ReportModel):
    """报告中的一个结构化段落：结论、推断、建议或限制。"""

    kind: SectionKind
    text: ReportText
    # 推断必须引用证据 ID；结论/建议/限制不强制（建议不触发执行）。
    evidence_ids: Annotated[tuple[str, ...], Field(max_length=20)] = ()

    @model_validator(mode="after")
    def check_kind_rules(self) -> Self:
        if self.kind == "inference" and not self.evidence_ids:
            raise ValueError("an inference requires evidence references")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("duplicate evidence reference")
        return self


class AnalysisReport(ReportModel):
    """单次经营分析的结构化报告。

    - conclusion：核心结论文本。
    - metrics：关键指标摘要。
    - sections：推断、建议、限制等分段内容。
    - evidence_bundle：完整证据包（可选；数据不足时为 None）。
    """

    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    status: ReportStatus
    conclusion: ReportText
    metrics: Annotated[tuple[ReportMetric, ...], Field(max_length=50)] = ()
    sections: Annotated[tuple[ReportSection, ...], Field(max_length=50)] = ()
    evidence_bundle: EvidenceBundle | None = None
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def check_consistency(self) -> Self:
        # 同名指标不允许重复（同名不同口径应合并或拆分为不同名称）。
        names = [m.name for m in self.metrics]
        if len(set(names)) != len(names):
            raise ValueError("duplicate metric name in report")
        # partial/degraded 状态必须说明限制。
        if self.status != ReportStatus.complete:
            has_limitation = any(s.kind == "limitation" for s in self.sections)
            if not has_limitation:
                raise ValueError("an incomplete report requires a limitation section")
        # 推断引用的证据 ID 必须存在于 bundle 中（bundle 存在时）。
        if self.evidence_bundle is not None:
            known = {item.id for item in self.evidence_bundle.items}
            for section in self.sections:
                for evidence_id in section.evidence_ids:
                    if evidence_id not in known:
                        raise ValueError(
                            f"unknown evidence ID in section: {evidence_id}"
                        )
            for metric in self.metrics:
                if metric.evidence_id is not None and metric.evidence_id not in known:
                    raise ValueError(
                        f"unknown evidence ID in metric: {metric.evidence_id}"
                    )
        # 指标摘要引用的证据必须可用（不引用 unavailable/conflict 的证据）。
        if self.evidence_bundle is not None:
            by_id = {item.id: item for item in self.evidence_bundle.items}
            for metric in self.metrics:
                if metric.evidence_id is not None:
                    item = by_id[metric.evidence_id]
                    if item.status == "unavailable":
                        raise ValueError(
                            f"metric references unavailable evidence: {metric.evidence_id}"
                        )
        return self

    def serialized_size(self) -> int:
        """报告序列化后的字符数，供 SSE 事件大小检查。"""
        return len(self.model_dump_json())

    def is_within_size_limit(self) -> bool:
        return self.serialized_size() <= MAX_REPORT_JSON_CHARS


class DraftMetric(BaseModel):
    """模型输出的指标草稿；所有字段可缺省，由服务端归一化和核对。

    Draft 不做业务校验：模型写错的单条指标在归一化阶段被丢弃并记录原因，
    不应导致整份报告失败。最终对外结构仍是 ReportMetric。
    """

    model_config = ConfigDict(extra="ignore")

    name: str = ""
    label: str | None = None
    value: str | int | float | None = None
    unit: str | None = None
    currency: str | None = None
    evidence_id: str | None = None


class DraftSection(BaseModel):
    """模型输出的段落草稿；kind 和证据引用在归一化阶段规范化。"""

    model_config = ConfigDict(extra="ignore")

    kind: str = "conclusion"
    text: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class ReportDraft(BaseModel):
    """模型输出的报告草稿。

    status / query / evidence_bundle / created_at 由服务端接管：
    模型自报的状态不可信，证据包必须由工具结果重建。
    """

    model_config = ConfigDict(extra="ignore")

    query: str = ""
    status: str = "complete"
    conclusion: str = ""
    metrics: list[DraftMetric] = Field(default_factory=list)
    sections: list[DraftSection] = Field(default_factory=list)
