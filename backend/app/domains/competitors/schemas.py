"""竞品域 API Schema（EC-020）。

商品 URL 仅作来源元数据：这里只校验格式，保存后不会被服务端访问或抓取。
"""

import re
import uuid
from datetime import datetime
from urllib.parse import urlsplit

from pydantic import field_validator
from sqlmodel import SQLModel

from app.models_ecommerce import CompetitorStatus, LinkStatus, Platform

MAX_URL_LENGTH = 1000
ALLOWED_URL_SCHEMES = {"http", "https"}
# 控制字符（含换行、制表符、DEL）和空白一律拒绝
_FORBIDDEN_URL_CHARS = re.compile(r"[\x00-\x20\x7f]")


def validate_product_url(value: str | None) -> str | None:
    """校验商品 URL 格式；不发起任何网络请求。"""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > MAX_URL_LENGTH:
        raise ValueError(f"product_url must be at most {MAX_URL_LENGTH} characters")
    if _FORBIDDEN_URL_CHARS.search(value):
        raise ValueError("product_url must not contain whitespace or control characters")
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
    except ValueError as e:
        raise ValueError("product_url is not a valid URL") from e
    if parts.scheme.lower() not in ALLOWED_URL_SCHEMES:
        raise ValueError("product_url scheme must be http or https")
    if not hostname:
        raise ValueError("product_url must include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("product_url must not contain credentials")
    return value


def _clean_text(value: str | None, *, field: str, max_length: int) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if len(value) > max_length:
        raise ValueError(f"{field} must be at most {max_length} characters")
    return value


# ---------- 竞品 ----------


class CompetitorCreate(SQLModel):
    name: str
    platform: Platform
    note: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = _clean_text(v, field="name", max_length=255) or ""
        if not v:
            raise ValueError("name must not be empty")
        return v

    @field_validator("note")
    @classmethod
    def _note(cls, v: str | None) -> str | None:
        return _clean_text(v, field="note", max_length=1000)


class CompetitorUpdate(SQLModel):
    name: str | None = None
    note: str | None = None
    status: CompetitorStatus | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is None:
            raise ValueError("name must not be null")
        v = _clean_text(v, field="name", max_length=255) or ""
        if not v:
            raise ValueError("name must not be empty")
        return v

    @field_validator("note")
    @classmethod
    def _note(cls, v: str | None) -> str | None:
        return _clean_text(v, field="note", max_length=1000)

    @field_validator("status")
    @classmethod
    def _status(cls, v: CompetitorStatus | None) -> CompetitorStatus:
        if v is None:
            raise ValueError("status must not be null")
        return v


class CompetitorPublic(SQLModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    platform: Platform
    note: str | None
    status: CompetitorStatus
    is_demo: bool = False
    created_at: datetime
    updated_at: datetime


class CompetitorsPublic(SQLModel):
    data: list[CompetitorPublic]
    count: int


# ---------- 竞品商品 ----------


class CompetitorProductCreate(SQLModel):
    competitor_id: uuid.UUID
    external_id: str
    display_name: str
    product_url: str | None = None

    @field_validator("external_id")
    @classmethod
    def _external_id(cls, v: str) -> str:
        v = _clean_text(v, field="external_id", max_length=128) or ""
        if not v:
            raise ValueError("external_id must not be empty")
        return v

    @field_validator("display_name")
    @classmethod
    def _display_name(cls, v: str) -> str:
        v = _clean_text(v, field="display_name", max_length=255) or ""
        if not v:
            raise ValueError("display_name must not be empty")
        return v

    @field_validator("product_url")
    @classmethod
    def _product_url(cls, v: str | None) -> str | None:
        return validate_product_url(v)


class CompetitorProductUpdate(SQLModel):
    display_name: str | None = None
    product_url: str | None = None
    status: CompetitorStatus | None = None

    @field_validator("display_name")
    @classmethod
    def _display_name(cls, v: str | None) -> str:
        if v is None:
            raise ValueError("display_name must not be null")
        v = _clean_text(v, field="display_name", max_length=255) or ""
        if not v:
            raise ValueError("display_name must not be empty")
        return v

    @field_validator("product_url")
    @classmethod
    def _product_url(cls, v: str | None) -> str | None:
        return validate_product_url(v)

    @field_validator("status")
    @classmethod
    def _status(cls, v: CompetitorStatus | None) -> CompetitorStatus:
        if v is None:
            raise ValueError("status must not be null")
        return v


class CompetitorProductPublic(SQLModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    competitor_id: uuid.UUID
    external_id: str
    display_name: str
    product_url: str | None
    status: CompetitorStatus
    is_demo: bool = False
    created_at: datetime
    updated_at: datetime


class CompetitorProductsPublic(SQLModel):
    data: list[CompetitorProductPublic]
    count: int


# ---------- 关联 ----------


class CompetitorLinkCreate(SQLModel):
    product_id: uuid.UUID


class CompetitorLinkPublic(SQLModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    competitor_product_id: uuid.UUID
    product_id: uuid.UUID
    status: LinkStatus
    created_at: datetime
    updated_at: datetime


class CompetitorLinksPublic(SQLModel):
    data: list[CompetitorLinkPublic]
    count: int
