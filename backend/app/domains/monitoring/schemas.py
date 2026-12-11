"""EC-044 监控任务公开 Schema。"""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.models_ecommerce import (
    MonitoringTaskRunStatus,
    MonitoringTaskStatus,
    MonitoringTaskType,
)

MIN_FREQUENCY = 15
MAX_FREQUENCY = 1440
MAX_ACTIVE_TASKS = 20
MAX_RESULT_SUMMARY = 500


class MonitoringTaskCreate(BaseModel):
    task_type: MonitoringTaskType
    target_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    frequency_minutes: int = Field(ge=MIN_FREQUENCY, le=MAX_FREQUENCY)
    threshold_config: dict | None = None

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("name must not be blank")
        return v


class MonitoringTaskUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    frequency_minutes: int | None = Field(default=None, ge=MIN_FREQUENCY, le=MAX_FREQUENCY)
    threshold_config: dict | None = None

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("name must not be blank")
        return v


class MonitoringTaskPublic(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    task_type: MonitoringTaskType
    target_id: uuid.UUID
    name: str
    status: MonitoringTaskStatus
    frequency_minutes: int
    threshold_config: dict | None
    config_version: int
    last_run_at: datetime | None
    next_run_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class MonitoringTasksPublic(BaseModel):
    data: list[MonitoringTaskPublic]
    count: int


class MonitoringTaskRunPublic(BaseModel):
    id: uuid.UUID
    task_id: uuid.UUID
    owner_id: uuid.UUID
    status: MonitoringTaskRunStatus
    triggered_at: datetime
    finished_at: datetime | None
    result_summary: str | None

    model_config = {"from_attributes": True}


class MonitoringTaskRunsPublic(BaseModel):
    data: list[MonitoringTaskRunPublic]
    count: int
