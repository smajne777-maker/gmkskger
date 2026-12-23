from __future__ import annotations

import time
from collections import defaultdict
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject


class RateLimitMiddleware(BaseMiddleware):
    def __init__(self, interval: float):
        self.interval = interval
        self.last: dict[int, float] = defaultdict(float)

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]], event: TelegramObject,
                       data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        if user:
            current = time.monotonic()
            if current - self.last[user.id] < self.interval:
                return None
            self.last[user.id] = current
        return await handler(event, data)
