import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from aiogram.exceptions import (
    ClientDecodeError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiohttp import ClientConnectorError

logger = logging.getLogger(__name__)
T = TypeVar("T")


async def retry_telegram(
    request: Callable[[], Awaitable[T]], *, idempotent: bool = False
) -> T:
    delays = (1, 2, 4)
    for delay in delays:
        try:
            return await request()
        except TelegramRetryAfter as exc:
            wait = exc.retry_after
        except (ClientDecodeError, TelegramNetworkError, TelegramServerError) as exc:
            # Ошибка DNS/подключения возникает до отправки HTTP-запроса.
            if not idempotent and not isinstance(exc.__cause__, ClientConnectorError):
                raise
            wait = delay

        logger.info("Повтор запроса к Telegram через %s с", wait)
        await asyncio.sleep(wait)

    return await request()
