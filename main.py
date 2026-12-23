from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ErrorEvent

from config import load_config
from database import Database
from handlers.bot import router
from middlewares.rate_limit import RateLimitMiddleware
from services.cryptopay import CryptoPay, CryptoPayError
from services.payouts import auto_payout_loop, check_reconciler


def configure_logging() -> None:
    import os
    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(), RotatingFileHandler("logs/bot.log", maxBytes=3_000_000, backupCount=5, encoding="utf-8")])
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def backup_loop(db: Database) -> None:
    import time
    from pathlib import Path
    backup_dir = Path("backups")
    while True:
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            target = backup_dir / f"referral_bot_{datetime.now(timezone.utc).strftime('%Y%m%d')}.sqlite3"
            db.backup(target)
            cutoff = time.time() - 14 * 86400
            for path in backup_dir.glob("referral_bot_*.sqlite3"):
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
        except Exception:
            logging.getLogger(__name__).exception("SQLite backup failed")
        await asyncio.sleep(6 * 60 * 60)


async def main() -> None:
    configure_logging()
    log = logging.getLogger(__name__)
    config = load_config()
    db = Database(config.db_path)
    db.ensure_admin(config.master_admin_id)
    crypto = CryptoPay(config.crypto_pay_token, config.crypto_pay_testnet)
    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage(), db=db, config=config, crypto=crypto)
    dp.include_router(router)
    rate_limit = RateLimitMiddleware(config.rate_limit_seconds)
    router.message.middleware(rate_limit)
    router.callback_query.middleware(rate_limit)
    tasks: list[asyncio.Task] = []

    async def on_startup() -> None:
        log.info("Starting referral bot. Crypto Pay testnet=%s", config.crypto_pay_testnet)
        if crypto.token:
            try:
                app = await crypto.get_me()
                log.info("Crypto Pay API authenticated: app_id=%s", app.get("app_id"))
            except CryptoPayError:
                log.exception("Crypto Pay startup check failed; automatic payouts will not work until fixed")
        else:
            log.warning("CRYPTO_PAY_TOKEN is empty; check creation is disabled")
        tasks.append(asyncio.create_task(backup_loop(db), name="sqlite-backup"))
        if crypto.token:
            tasks.append(asyncio.create_task(check_reconciler(db, crypto, bot), name="check-reconciler"))
            tasks.append(asyncio.create_task(auto_payout_loop(db, crypto, bot), name="auto-payouts"))

    async def on_shutdown() -> None:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await bot.session.close()

    @dp.errors()
    async def global_error(event: ErrorEvent) -> bool:
        log.error("Unhandled Telegram update error", exc_info=(type(event.exception), event.exception, event.exception.__traceback__))
        return True

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
