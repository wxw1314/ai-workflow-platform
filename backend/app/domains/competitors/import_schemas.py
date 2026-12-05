"""竞品 CSV 导入 Schema（EC-023）。

导入报告只回显本次上传者自己的行内容，且做长度截断与转义；
不包含其他租户的数据。CSV 内容一律视为不可信数据。
"""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_ROWS = 1000
MAX_COLUMNS = 12
MAX_ECHO_LENGTH = 64

REQUIRED_COLUMNS = ("external_id", "observed_at", "currency")
OPTIONAL_COLUMNS = (
    "price",
    "list_price",
    "status",
    "rating",
    "review_count",
    "source_ref",
    "source_updated_at",
)
TEMPLATE_COLUMNS = REQUIRED_COLUMNS + OPTIONAL_COLUMNS

# 行结果：valid（仅预览通过）/ rejected（校验失败，不写入）/
# inserted（已写入）/ skipped（幂等键已存在，未覆盖）
ROW_VALID = "valid"
ROW_REJECTED = "rejected"
ROW_INSERTED = "inserted"
ROW_SKIPPED = "skipped"


class ImportRowResult(BaseModel):
    row_number: int  # CSV 数据行号，表头为第 1 行，数据从第 2 行起
    external_id: str | None = None  # 已截断、已转义
    outcome: str
    # skipped 且已存在记录与本行价格口径不同时为 True（只标记，不覆盖）
    differs: bool = False
    errors: list[str] = Field(default_factory=list)


class CompetitorImportReport(BaseModel):
    dry_run: bool
    batch_id: uuid.UUID | None = None  # 预览不写库，无批次
    status: str  # preview / succeeded / partial / failed
    total_rows: int = 0
    valid_rows: int = 0
    rejected_rows: int = 0
    inserted: int = 0
    skipped: int = 0
    rows: list[ImportRowResult] = Field(default_factory=list)


class CompetitorImportBatchPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    competitor_id: uuid.UUID
    filename: str
    file_sha256: str
    status: str
    total_rows: int
    inserted: int
    skipped: int
    rejected: int
    created_at: datetime


class CompetitorImportBatchesPublic(BaseModel):
    data: list[CompetitorImportBatchPublic]
    count: int
