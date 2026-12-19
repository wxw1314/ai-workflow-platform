
from collections.abc import AsyncGenerator, Generator
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jwt.exceptions import InvalidTokenError
from pydantic import ValidationError
from sqlmodel import Session
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import security
from app.core.config import settings
from app.core.db import async_session_maker, engine
from app.core.request_timing import conversation_stage, is_conversation_creation
from app.models import TokenPayload, User

# auto_error=False：浏览器会话走 httpOnly Cookie，缺少 Authorization 头不能直接 401
reusable_oauth2 = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/login/access-token",
    auto_error=False,
)


# ==========================================
# 同步数据库依赖：迁移期间暂时保留
# ==========================================

def get_db() -> Generator[Session]:
    with Session(engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_db)]


# ==========================================
# 异步数据库依赖：新模块逐步使用
# ==========================================

async def get_async_db() -> AsyncGenerator[AsyncSession]:
    async with async_session_maker() as session:
        yield session


AsyncSessionDep = Annotated[AsyncSession, Depends(get_async_db)]


def get_token(request: Request, bearer: str | None = Depends(reusable_oauth2)) -> str:
    """优先 Authorization: Bearer，其次 httpOnly Cookie。"""
    if bearer:
        return bearer

    token = request.cookies.get(settings.AUTH_COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token


TokenDep = Annotated[str, Depends(get_token)]


def _decode_token(token: str) -> TokenPayload:
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[security.ALGORITHM]
        )
        token_data = TokenPayload(**payload)

        if not token_data.sub:
            raise ValueError("Missing user ID in token")

        return token_data

    except (InvalidTokenError, ValidationError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Could not validate credentials",
        )


# ==========================================
# 同步用户认证：迁移期间暂时保留
# ==========================================

def get_current_user(session: SessionDep, token: TokenDep) -> User:
    token_data = _decode_token(token)
    user_id = UUID(token_data.sub)

    user = session.get(User, user_id)

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if token_data.ver != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Could not validate credentials",
        )

    if not user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")

    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


# ==========================================
# 异步用户认证：异步路由使用
# ==========================================

async def get_current_user_async(
    session: AsyncSessionDep,
    token: TokenDep,
    request: Request,
) -> User:
    token_data = _decode_token(token)
    user_id = UUID(token_data.sub)

    # 仅为创建会话分离连接获取与查询耗时，其他接口维持惰性获取连接。
    if is_conversation_creation(request):
        with conversation_stage(request, "connection_acquire"):
            await session.connection()
    with conversation_stage(request, "auth_user_query"):
        user = await session.get(User, user_id)

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if token_data.ver != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Could not validate credentials",
        )

    if not user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")

    return user


CurrentUserAsync = Annotated[User, Depends(get_current_user_async)]


def get_current_active_superuser(current_user: CurrentUser) -> User:
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=403, detail="The user doesn't have enough privileges"
        )
    return current_user


async def get_current_active_superuser_async(
    current_user: CurrentUserAsync,
) -> User:
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=403, detail="The user doesn't have enough privileges"
        )
    return current_user
