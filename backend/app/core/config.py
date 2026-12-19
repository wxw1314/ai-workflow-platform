import warnings
from typing import Literal, Self

from pydantic import (
    EmailStr,
    HttpUrl,
    PostgresDsn,
    SecretStr,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Use top level .env file (one level above ./backend/)
        env_file="../.env",
        env_ignore_empty=True,
        extra="ignore",
    )
        # Langfuse observability
    LANGFUSE_TRACING_ENABLED: bool = False
    LANGFUSE_PUBLIC_KEY: str | None = None
    LANGFUSE_SECRET_KEY: str | None = None
    LANGFUSE_BASE_URL: str = "https://jp.cloud.langfuse.com"
    DASHSCOPE_API_KEY: str
    DASHSCOPE_WORKSPACE_ID: str
    MILVUS_URI: str
    MILVUS_TOKEN: str | None = None
    BAIYOU_API_KEY: str
    BAIYOU_BASE_URL: str
    BAIYOU_MODEL: str
    API_V1_STR: str = "/api/v1"
    SECRET_KEY: str
    # 60 minutes * 24 hours = 1 day
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24
    FRONTEND_HOST: str = "http://localhost:5173"
    # 业务日归属时区（日指标 metric_date 按此换算，时间仍存 UTC）
    SHOP_TIMEZONE: str = "Asia/Shanghai"

    # 经营分析 Agent 执行模式：
    # plan  —— 先出计划，再由代码执行工具，最后成文（默认，减少模型调用与输入 token）；
    # react —— 模型每一轮自行决定调哪个工具（保留用于需要中间结果自适应的场景）。
    # 非法值在服务启动时按 react 处理，避免配置错误导致分析不可用。
    ANALYSIS_AGENT_MODE: str = "plan"

    # 淘宝官方 TOP，只由部署方配置；密钥不经过前端或任务参数。
    TAOBAO_COLLECTION_ENABLED: bool = False
    TAOBAO_APP_KEY: SecretStr | None = None
    TAOBAO_APP_SECRET: SecretStr | None = None
    TAOBAO_SESSION: SecretStr | None = None

    # 浏览器会话使用 httpOnly Cookie，避免 Token 暴露给 JS
    AUTH_COOKIE_NAME: str = "access_token"
    # HTTPS 部署时必须置为 true
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    FASTAPI_ENV: Literal["development"] | None = None

    # 进程内限流（单进程部署有效；多实例需共享存储）
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_LOGIN_PER_MINUTE: int = 20
    RATE_LIMIT_SIGNUP_PER_MINUTE: int = 5
    RATE_LIMIT_PASSWORD_RECOVERY_PER_MINUTE: int = 5
    RATE_LIMIT_AGENT_PER_MINUTE: int = 30

    # EC-041 审批：默认有效期与上限。
    # 本部署由管理者兼任审批人，用户 2026-12-09 确认允许本人自批；
    # 自批仍强制写审计（approval_actions.self_approved=true）。
    APPROVAL_REQUEST_TTL_HOURS: int = 72
    APPROVAL_MAX_TTL_HOURS: int = 24 * 30
    APPROVAL_ALLOW_SELF_APPROVAL: bool = True

    # EC-042 受控执行：默认只启用 Demo Adapter，真实平台适配器需单独配置与验收
    EXECUTION_ADAPTER: str = "demo"
    EXECUTION_TIMEOUT_SECONDS: float = 10.0
    EXECUTION_RATE_LIMIT_PER_MINUTE: int = 10

    PROJECT_NAME: str
    SENTRY_DSN: HttpUrl | None = None
    DATABASE_URL: PostgresDsn

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def _use_psycopg_driver(cls, value: str | PostgresDsn) -> str:
        database_url = str(value)
        for scheme in ("postgres://", "postgresql://"):
            if database_url.startswith(scheme):
                return database_url.replace(scheme, "postgresql+psycopg://", 1)
        return database_url

    SMTP_TLS: bool = True
    SMTP_SSL: bool = False
    SMTP_PORT: int = 587
    SMTP_HOST: str | None = None
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    EMAILS_FROM_EMAIL: EmailStr | None = None
    EMAILS_FROM_NAME: str | None = None

    @model_validator(mode="after")
    def _set_default_emails_from(self) -> Self:
        if not self.EMAILS_FROM_NAME:
            self.EMAILS_FROM_NAME = self.PROJECT_NAME
        return self

    @model_validator(mode="after")
    def _validate_langfuse_config(self) -> Self:
        if self.LANGFUSE_TRACING_ENABLED:
            if not self.LANGFUSE_PUBLIC_KEY or not self.LANGFUSE_SECRET_KEY:
                raise ValueError(
                    "Langfuse tracing requires PUBLIC_KEY and SECRET_KEY"
                )
        return self

    EMAIL_RESET_TOKEN_EXPIRE_HOURS: int = 48

    @computed_field  # type: ignore[prop-decorator]
    @property
    def emails_enabled(self) -> bool:
        return bool(self.SMTP_HOST and self.EMAILS_FROM_EMAIL)

    EMAIL_TEST_USER: EmailStr = "test@example.com"
    FIRST_SUPERUSER: EmailStr
    FIRST_SUPERUSER_PASSWORD: str

    def _check_default_secret(self, var_name: str, value: str | None) -> None:
        if value == "changethis":
            message = (
                f'The value of {var_name} is "changethis", '
                "for security, please change it, at least for deployments."
            )
            if self.FASTAPI_ENV == "development":
                warnings.warn(message, stacklevel=1)
            else:
                raise ValueError(message)

    @model_validator(mode="after")
    def _enforce_non_default_secrets(self) -> Self:
        self._check_default_secret("SECRET_KEY", self.SECRET_KEY)
        for host in self.DATABASE_URL.hosts():
            self._check_default_secret("DATABASE_URL password", host["password"])
        self._check_default_secret(
            "FIRST_SUPERUSER_PASSWORD", self.FIRST_SUPERUSER_PASSWORD
        )

        return self


settings = Settings()  # type: ignore # ty: ignore[unused-ignore-comment]
