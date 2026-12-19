"""隔离环境的真实路由回归，不读取凭据文件、不连接业务数据库。"""

import subprocess
import sys
from pathlib import Path


def test_monitoring_api_manages_database_without_a_scheduler(tmp_path):
    script = r"""
from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource
# 显式禁用配置文件读取，只使用父测试提供的虚构环境变量。
DotEnvSettingsSource._read_env_files = lambda self: {}
import app.models
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine
from app.models import User
from app.models_ecommerce import MonitoringTask, MonitoringTaskRun
from app.api.deps import get_db, get_current_user
from app.api.routes.monitoring_tasks import router
from uuid import uuid4

engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
metadata = MetaData()
for model in (User, MonitoringTask, MonitoringTaskRun):
    model.__table__.to_metadata(metadata)
metadata.create_all(engine)
with Session(engine) as session:
    user = User(email='router@example.com', hashed_password='unused')
    session.add(user)
    session.commit()
    session.refresh(user)
    session.expunge(user)

def session_dep():
    with Session(engine) as session:
        yield session
app = FastAPI()
app.include_router(router)
app.dependency_overrides[get_db] = session_dep
with TestClient(app) as client:
    assert client.get('/monitoring-tasks').status_code == 401
    app.dependency_overrides[get_current_user] = lambda: user
    response = client.post('/monitoring-tasks', json={
        'name': '独立进程测试', 'task_type': 'price_monitor',
        'target_id': str(uuid4()), 'frequency_minutes': 15,
    })
    assert response.status_code == 201, response.text
    task = response.json()
    assert task['next_run_at'] is not None
    url = '/monitoring-tasks/' + task['id']
    response = client.patch(url, json={'frequency_minutes': 30})
    assert response.status_code == 200, response.text
    assert response.json()['config_version'] == 2
    assert client.post(url + '/pause').json()['next_run_at'] is None
    assert client.post(url + '/resume').json()['next_run_at'] is not None
    assert client.get(url + '/runs').json()['count'] == 0
    stranger = User(id=uuid4(), email='stranger@example.com', hashed_password='unused')
    app.dependency_overrides[get_current_user] = lambda: stranger
    assert client.get(url).status_code == 404
    assert client.post(url + '/pause').status_code == 404
    app.dependency_overrides[get_current_user] = lambda: user
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404
engine.dispose()
"""
    # 使用全新环境，避免继承当前会话中的任何服务端凭据。
    env = {
        "PYTHONPATH": str(Path(__file__).parents[2]),
        "PROJECT_NAME": "isolated-worker-test",
        "SECRET_KEY": "isolated-test-value-only",
        "DATABASE_URL": "postgresql+psycopg://test:test@localhost/unused",
        "FIRST_SUPERUSER": "test@example.com",
        "FIRST_SUPERUSER_PASSWORD": "isolated-test-password",
        "DASHSCOPE_API_KEY": "unused",
        "DASHSCOPE_WORKSPACE_ID": "unused",
        "MILVUS_URI": "http://localhost:19530",
        "BAIYOU_API_KEY": "unused",
        "BAIYOU_BASE_URL": "http://localhost:9999",
        "BAIYOU_MODEL": "unused",
    }
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
