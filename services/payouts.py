from __future__ import annotations

import asyncio
import logging

from aiogram import Bot

from database import Database
from services.cryptopay import CryptoPay, CryptoPayError
from utils.money import format_units

log = logging.getLogger(__name__)


async def reconcile_checks(db: Database, crypto: CryptoPay, bot: Bot) -> None:
    """Poll only checks created by this application and confirm activated checks via API."""
    active = [w for w in db.withdrawals(("check_created",), 100)]
    ids = [int(w["check_id"]) for w in active if w["check_id"]]
    if not ids:
        return
    checks = await crypto.get_checks(ids)
    by_id = {int(check["check_id"]): check for check in checks}
    for row in active:
        check = by_id.get(int(row["check_id"] or 0))
        if check and check.get("status") == "activated" and db.check_activated(int(row["id"])):
            await bot.send_message(int(row["user_id"]), f"<tg-emoji emoji-id=\"5206607081334906820\">✓</tg-emoji> Выплата <b>#{row['id']}</b> подтверждена CryptoBot: {format_units(row['amount_units'])} USDT.", parse_mode="HTML")
            for admin_id in db.admin_ids():
                await bot.send_message(admin_id, f"Выплата #{row['id']} активирована пользователем. Статус подтверждён Crypto Pay API.")


async def auto_payout_loop(db: Database, crypto: CryptoPay, bot: Bot) -> None:
    """Resume eligible automatic requests left pending across service restarts."""
    while True:
        try:
            for row in db.withdrawals(("pending",), 100):
                if row["mode"] != "auto":
                    continue
                if not db.transition_withdrawal(int(row["id"]), ("pending",), "processing"):
                    continue
                try:
                    check = await crypto.create_username_check(format_units(row["amount_units"]), row["username"])
                    db.transition_withdrawal(int(row["id"]), ("processing",), "check_created", check_id=int(check["check_id"]), check_url=check["bot_check_url"], note="Crypto Pay check created")
                    await bot.send_message(int(row["user_id"]), f"Чек по заявке #{row['id']} на {format_units(row['amount_units'])} USDT создан и закреплён за вашим username: {check['bot_check_url']}\nАктивируйте его в CryptoBot. Выплата будет подтверждена после ответа API о его активации.")
                    for admin_id in db.admin_ids():
                        await bot.send_message(admin_id, f"Чек Crypto Pay для заявки #{row['id']} создан. Ожидается активация пользователем; успешной выплата пока не считается.")
                except CryptoPayError as exc:
                    log.exception("Crypto Pay payout check creation failed for withdrawal %s", row["id"])
                    for admin_id in db.admin_ids():
                        await bot.send_message(admin_id, f"Ошибка Crypto Pay при обработке заявки #{row['id']}: {exc}. Статус processing; проверьте Crypto Pay до повтора.")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Automatic payout worker failed")
        await asyncio.sleep(30)


async def check_reconciler(db: Database, crypto: CryptoPay, bot: Bot) -> None:
    if not crypto.token:
        return
    while True:
        try:
            await reconcile_checks(db, crypto, bot)
        except CryptoPayError:
            log.exception("Crypto Pay check reconciliation failed")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Unexpected check reconciliation error")
        await asyncio.sleep(30)
