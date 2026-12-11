from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, delete, select

from app.core.config import settings
from app.core.db import engine, init_db
from app.core.security import get_password_hash
from app.main import app
from app.models import Item, User
from tests.utils.user import authentication_token_from_email
from tests.utils.utils import get_superuser_token_headers

# 测试套件会高频登录，关闭进程内限流；限流用例单独开启
settings.RATE_LIMIT_ENABLED = False


def _sync_superuser_password(session: Session) -> None:
    """让数据库中已存在的超管密码与当前配置一致。

    init_db 只在超管不存在时创建，密钥轮换后旧密码会让测试登录失败。
    """
    superuser = session.exec(
        select(User).where(User.email == settings.FIRST_SUPERUSER)
    ).first()

    if superuser is None:
        return

    superuser.hashed_password = get_password_hash(
        settings.FIRST_SUPERUSER_PASSWORD
    )
    superuser.is_active = True
    superuser.is_superuser = True
    session.add(superuser)
    session.commit()
    session.refresh(superuser)


@pytest.fixture(scope="session", autouse=True)
def db() -> Generator[Session]:
    with Session(engine) as session:
        init_db(session)
        _sync_superuser_password(session)

        # 记录测试前已存在的 ID，teardown 只清理测试新增数据，
        # 避免误删真实数据库中的用户和条目。
        pre_existing_user_ids = set(
            session.exec(select(User.id)).all()
        )
        pre_existing_item_ids = set(
            session.exec(select(Item.id)).all()
        )

        yield session

        session.exec(
            delete(Item).where(
                col(Item.id).not_in(pre_existing_item_ids)
            )
        )
        session.exec(
            delete(User).where(
                col(User.id).not_in(pre_existing_user_ids)
            )
        )
        session.commit()


@pytest.fixture(scope="module")
def client() -> Generator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="function", autouse=True)
def _reset_client_cookies(client: TestClient) -> Generator[None]:
    # 登录接口会写入 httpOnly Cookie，共享 client 会跨用例残留登录态
    client.cookies.clear()
    yield
    client.cookies.clear()


@pytest.fixture(scope="function")
def superuser_token_headers(client: TestClient) -> dict[str, str]:
    # 改密会递增 token_version 使旧 Token 失效，因此每次重新登录
    return get_superuser_token_headers(client)


@pytest.fixture(scope="function")
def normal_user_token_headers(client: TestClient, db: Session) -> dict[str, str]:
    return authentication_token_from_email(
        client=client, email=settings.EMAIL_TEST_USER, db=db
    )
