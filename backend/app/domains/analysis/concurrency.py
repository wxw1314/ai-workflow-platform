"""同步数据库操作离开事件循环；取消时等线程退出后再清理资源。"""

import asyncio
from collections.abc import Callable
from typing import Any


async def run_sync_complete(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        finally:
            raise
