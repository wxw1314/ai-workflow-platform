"""独立回归仅使用虚构配置，禁止读取实际环境文件。"""

import os
from unittest.mock import patch

from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource

_TEST_ENV = {
    "PROJECT_NAME": "planning-regression",
    "SECRET_KEY": "test-value-only",
    "DATABASE_URL": "postgresql+psycopg://test:test@localhost/unused",
    "FIRST_SUPERUSER": "test@example.com",
    "FIRST_SUPERUSER_PASSWORD": "test-password-only",
    "DASHSCOPE_API_KEY": "unused",
    "DASHSCOPE_WORKSPACE_ID": "unused",
    "MILVUS_URI": "http://localhost:19530",
    "BAIYOU_API_KEY": "unused",
    "BAIYOU_BASE_URL": "http://localhost:9999/v1",
    "BAIYOU_MODEL": "mock-model",
}

with (
    patch.dict(os.environ, _TEST_ENV, clear=True),
    patch.object(
        DotEnvSettingsSource,
        "_read_env_files",
        return_value={},
    ),
):
    # 与应用一致先注册主模型；配置在本 pytest 进程中始终为虚构值。
    import app.core.config  # noqa: F401
    import app.models  # noqa: F401
