from __future__ import annotations

import logging

from aiogram import Bot

from utils.emoji import tg_emoji

log = logging.getLogger(__name__)


async def notify_admins(bot: Bot, admin_ids: list[int], text: str) -> None:
    for admin_id in admin_ids:
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML")
        except Exception:
            log.exception("Could not notify admin %s", admin_id)
