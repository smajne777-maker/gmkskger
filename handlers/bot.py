from __future__ import annotations

import asyncio
import html
import json
import logging
import secrets
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from database import Database
from keyboards.menus import (
    MAIN_MENU_ACTIONS,
    admin_back,
    admin_menu,
    back_menu,
    button,
    main_menu,
    profile_menu,
    sponsor_keyboard,
)
from services.cryptopay import CryptoPay, CryptoPayError
from services.notifications import notify_admins
from utils.emoji import icon, tg_emoji
from utils.fraud import risk_score, withdrawal_risk
from utils.money import format_units, to_units

log = logging.getLogger(__name__)
router = Router()


class Flow(StatesGroup):
    waiting = State()


def get_admin_ids(db: Database) -> list[int]:
    return db.admin_ids()


def captcha_question() -> tuple[str, str]:
    a, b = secrets.randbelow(8) + 2, secrets.randbelow(8) + 2
    op = secrets.choice(("+", "×"))
    return f"{a} {op} {b} = ?", str(a + b if op == "+" else a * b)


async def issue_captcha(message: Message, db: Database) -> None:
    question, answer = captcha_question()
    db.save_captcha(message.from_user.id, answer)
    await message.answer(f"{tg_emoji('captcha')} <b>Проверка</b>\nРешите пример: <code>{question}</code>\nПри ошибке будет создан новый пример.", parse_mode="HTML")


async def welcome_text(bot: Bot) -> str:
    me = await bot.get_me()
    name = html.escape(me.first_name or me.username or "бот")
    return f"{tg_emoji('diamond')} <b>Добро пожаловать в {name}!</b>\nВыберите раздел в меню ниже."


def person_name(first_name: str | None) -> str:
    return (first_name or "").strip() or "Без имени"


def profile_text(user_id: int, user: dict) -> str:
    name = html.escape(user.get("first_name") or "Пользователь")
    username = f"@{html.escape(user['username'])}" if user.get("username") else "не указан"
    registered = html.escape(str(user.get("registered_at", ""))[:10])
    balance = format_units(user["balance_units"])
    earned = format_units(user["earned_units"])
    return (
        f"{tg_emoji('profile')} <b>Профиль</b>\n"
        f"{tg_emoji('star')} {name}\n"
        f"{tg_emoji('wallet')} <b>Баланс:</b> <code>{balance} USDT</code>\n"
        f"{tg_emoji('users')} Приглашено: <b>{user['invited']}</b> · квалифицировано: <b>{user['qualified']}</b>\n"
        f"{tg_emoji('gift')} Заработано: <b>{earned} USDT</b>\n"
        f"{tg_emoji('history')} Регистрация: {registered}\n"
        f"Telegram ID: <code>{user_id}</code> · Username: {username}"
    )


def history_text(db: Database, user_id: int) -> str:
    entries = db.history(user_id)
    if entries:
        body = "\n".join(
            f"{html.escape(e['created_at'][:10])} · {html.escape(e['kind'])} · "
            f"{format_units(e['amount_units'])} USDT · {html.escape(e.get('description') or '')}"
            for e in entries
        )
    else:
        body = "Операций пока нет."
    requests = db.withdrawal_history(user_id)
    if requests:
        labels = {
            "pending": "ожидает",
            "review": "проверка",
            "processing": "обрабатывается",
            "check_created": "чек создан",
            "paid": "выплачено",
            "rejected": "отклонено",
        }
        body += "\n\n<b>Заявки на вывод</b>\n" + "\n".join(
            f"#{w['id']} · {format_units(w['amount_units'])} USDT · {labels.get(w['status'], w['status'])}"
            for w in requests
        )
    return f"{tg_emoji('history')} <b>История операций</b>\n{body}"


async def subscription_status(bot: Bot, db: Database, user_id: int) -> tuple[bool, list[str]]:
    missing: list[str] = []
    for sponsor in db.sponsors():
        try:
            member = await bot.get_chat_member(sponsor["chat_id"], user_id)
            if member.status in {"left", "kicked"} or (member.status == "restricted" and not member.is_member):
                missing.append(sponsor["invite_url"])
        except TelegramAPIError as exc:
            log.warning("Sponsor membership check failed for sponsor %s: %s", sponsor["id"], exc)
            missing.append(sponsor["invite_url"])
    return not missing, missing


async def finish_onboarding(message: Message, user_id: int, username: str | None, db: Database, bot: Bot) -> None:
    user = db.user(user_id)
    if not user or not user["captcha_passed"]:
        await message.answer("Сначала решите текущую капчу, отправленную ботом.")
        return
    okay, missing = await subscription_status(bot, db, user_id)
    if not okay:
        await message.answer("Подпишитесь на все каналы, затем нажмите кнопку проверки.", reply_markup=sponsor_keyboard(db.sponsors()))
        return
    if not db.set_verified(user_id):
        await message.answer("Не удалось подтвердить проверку. Выполните /start и пройдите капчу ещё раз.")
        return
    referral = db.referral(user_id)
    if referral and referral["status"] == "pending":
        created = datetime.fromisoformat(referral["created_at"])
        age_seconds = max(0, int((datetime.now(timezone.utc) - created).total_seconds()))
        inviter_id = int(referral["inviter_id"])
        count = db.registrations_by_inviter_10m(inviter_id)
        previous_bad = db.previous_bad_referrals(inviter_id)
        score, reasons = risk_score(
            registrations_10m=count,
            username_missing=not bool(username),
            referral_age_seconds=age_seconds,
            previous_bad_referrals=previous_bad,
        )
        reward = int(db.setting("referral_reward"))
        status = db.qualify_referral(user_id, score, reasons, reward)
        referee_name = html.escape(person_name(user.get("first_name")))
        inviter = db.user(int(referral["inviter_id"]))
        inviter_name = html.escape(person_name((inviter or {}).get("first_name")))
        if status == "qualified":
            await notify_admins(
                bot,
                get_admin_ids(db),
                f"{tg_emoji('gift')} Новый квалифицированный реферал: <b>{referee_name}</b>. "
                f"Пригласил: <b>{inviter_name}</b>. Награда: {format_units(reward)} USDT.",
            )
        elif status == "review":
            reason_text = html.escape("; ".join(reasons))
            await notify_admins(
                bot,
                get_admin_ids(db),
                f"{tg_emoji('warning')} Реферал <b>{referee_name}</b> ожидает ручную проверку. "
                f"Risk Score {score}/100: {reason_text}. Оценка не является доказательством мошенничества.",
            )
    welcome = await welcome_text(bot)
    await message.answer(
        f"{tg_emoji('check')} Проверки пройдены.\n{welcome}",
        parse_mode="HTML",
        reply_markup=main_menu(db.is_admin(user_id)),
    )


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, db: Database, bot: Bot) -> None:
    if not message.from_user or message.chat.type != "private":
        return
    await state.clear()
    args = (message.text or "").split(maxsplit=1)
    inviter = None
    if len(args) > 1 and args[1].startswith("ref_") and args[1][4:].isdigit():
        inviter = int(args[1][4:])
    was_new = db.user(message.from_user.id) is None
    is_new_ref = db.upsert_user(message.from_user.id, message.from_user.username, message.from_user.first_name, inviter)
    if was_new:
        display_name = html.escape(person_name(message.from_user.first_name))
        label = "Новый реферал" if is_new_ref else "Новый пользователь"
        await notify_admins(bot, get_admin_ids(db), f"{tg_emoji('users')} {label}: <b>{display_name}</b>.")
    user = db.user(message.from_user.id)
    if user and user["verified"]:
        await message.answer(
            await welcome_text(bot),
            parse_mode="HTML",
            reply_markup=main_menu(db.is_admin(message.from_user.id)),
        )
        return
    await issue_captcha(message, db)


@router.message(Command("adminka"))
async def adminka(message: Message, state: FSMContext, db: Database, config) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        await message.answer("Нет доступа к панели администратора.")
        return
    await state.clear()
    await message.answer(
        f"{tg_emoji('settings')} <b>Панель администратора</b>",
        parse_mode="HTML",
        reply_markup=admin_menu(message.from_user.id == config.master_admin_id),
    )


@router.callback_query(F.data.startswith("user:"))
async def user_callbacks(callback: CallbackQuery, state: FSMContext, db: Database, bot: Bot, config, crypto: CryptoPay) -> None:
    await callback.answer()
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    user = db.user(user_id)
    action = callback.data.split(":", 1)[1]
    if action == "home":
        await state.clear()
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            await welcome_text(bot),
            parse_mode="HTML",
            reply_markup=main_menu(db.is_admin(user_id)),
        )
        return
    if action == "check_sub":
        await finish_onboarding(callback.message, user_id, callback.from_user.username, db, bot)
        return
    if not user or not user["verified"]:
        await callback.message.answer("Сначала пройдите проверку через /start.")
        return
    if action == "profile":
        await callback.message.edit_text(
            profile_text(user_id, user),
            parse_mode="HTML",
            reply_markup=profile_menu(),
        )
    elif action == "earn":
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start=ref_{user_id}"
        markup = InlineKeyboardMarkup(inline_keyboard=[[button("Мои приглашённые", "user:invitees", "users")], [button("Назад", "user:home", "back")]])
        await callback.message.edit_text(f"{tg_emoji('gift')} <b>Заработать</b>\nВаша ссылка:\n<code>{link}</code>\n\nПриглашено: {user['invited']}\nКвалифицировано: {user['qualified']}\nНаграда: {format_units(int(db.setting('referral_reward')))} USDT за прошедшего проверки пользователя.", parse_mode="HTML", reply_markup=markup)
    elif action == "invitees":
        rows = db.invitees(user_id)
        body = "\n".join(f"<code>{r['referee_id']}</code> · @{html.escape(r['username'] or '—')} · {html.escape(r['status'])}" for r in rows) or "Приглашённых пока нет."
        await callback.message.edit_text(f"{tg_emoji('users')} <b>Мои приглашённые</b>\n{body}", parse_mode="HTML", reply_markup=back_menu(db.is_admin(user_id)))
    elif action == "withdraw":
        if not callback.from_user.username:
            await callback.message.edit_text("Для получения выплаты установите Telegram username в настройках аккаунта.", reply_markup=back_menu(db.is_admin(user_id)))
            return
        await state.set_state(Flow.waiting)
        await state.update_data(action="withdraw")
        await callback.message.answer(
            f"Введите сумму в {tg_emoji('coin')} <b>USDT</b>. Минимум: "
            f"{format_units(int(db.setting('min_withdrawal')))} USDT. "
            f"Баланс: {format_units(user['balance_units'])} USDT.",
            parse_mode="HTML",
        )
    elif action == "history":
        await callback.message.edit_text(
            history_text(db, user_id),
            parse_mode="HTML",
            reply_markup=back_menu(db.is_admin(user_id)),
        )
    elif action == "info":
        await callback.message.edit_text(f"{tg_emoji('information')} Реферальный бот начисляет награду за одного прямого приглашённого после прохождения captcha и подписки на обязательные каналы. Пополнение баланса отключено.", parse_mode="HTML", reply_markup=back_menu(db.is_admin(user_id)))
    elif action == "help":
        await callback.message.edit_text(f"{tg_emoji('help')} Приглашайте пользователей по своей ссылке, проверяйте баланс и подавайте заявки на вывод. Для выплаты требуется Telegram username.", parse_mode="HTML", reply_markup=back_menu(db.is_admin(user_id)))


@router.callback_query(F.data == "admin:home")
async def admin_home(callback: CallbackQuery, db: Database, config) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await callback.message.edit_text(
        "<b>Панель администратора</b>",
        parse_mode="HTML",
        reply_markup=admin_menu(callback.from_user.id == config.master_admin_id),
    )


@router.callback_query(F.data.startswith("admin:"))
async def admin_callbacks(callback: CallbackQuery, state: FSMContext, db: Database, bot: Bot, config, crypto: CryptoPay) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    data = callback.data.split(":")
    action = data[1]
    if action == "home":
        await callback.message.edit_text(
            "<b>Панель администратора</b>",
            parse_mode="HTML",
            reply_markup=admin_menu(callback.from_user.id == config.master_admin_id),
        )
    elif action == "stats":
        s = db.admin_stats()
        await callback.message.edit_text(f"{tg_emoji('statistics')} <b>Статистика</b>\nПользователи: {s['users']}\nПрошли проверки: {s['verified']}\nКвалифицированные рефералы: {s['qualified']}\nНа антифрод-проверке: {s['review']}\nАктивные заявки: {s['withdrawals']}", parse_mode="HTML", reply_markup=admin_back())
    elif action in {"users", "referrals", "balances", "broadcast", "admin_add", "admin_remove", "sponsor_add"}:
        prompts = {
            "users": "Введите Telegram ID или @username для поиска.",
            "referrals": "Введите Telegram ID или @username пригласившего пользователя.",
            "balances": "Введите: Telegram ID/@username + сумма или Telegram ID/@username - сумма. Например: @user +2.5",
            "broadcast": "Введите текст рассылки.",
            "admin_add": "Введите Telegram ID или @username нового администратора. Username должен быть в базе бота.",
            "admin_remove": "Введите Telegram ID или @username для удаления администратора.",
            "sponsor_add": "Введите: chat_id | https://t.me/ссылка | Название (название необязательно). Бот должен быть администратором канала.",
        }
        await state.set_state(Flow.waiting)
        await state.update_data(action=f"admin_{action}")
        await callback.message.answer(prompts[action])
    elif action == "sponsors":
        sponsors = db.sponsors()
        rows = [[InlineKeyboardButton(text=f"Удалить #{s['id']} · {s['title'] or s['chat_id']}", callback_data=f"admin:sponsor_del:{s['id']}", icon_custom_emoji_id=icon("cross"))] for s in sponsors]
        rows.append([InlineKeyboardButton(text="Добавить канал", callback_data="admin:sponsor_add", icon_custom_emoji_id=icon("sponsors"))])
        rows.append([InlineKeyboardButton(text="Назад", callback_data="admin:home", icon_custom_emoji_id=icon("back"))])
        body = "\n".join(f"#{s['id']} · {html.escape(s['title'] or s['chat_id'])}" for s in sponsors) or "Список пуст."
        await callback.message.edit_text(f"{tg_emoji('sponsors')} <b>Спонсоры</b>\n{body}", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif action == "sponsor_del" and len(data) == 3 and data[2].isdigit():
        db.delete_sponsor(int(data[2]))
        await callback.message.answer("Спонсор удалён.")
    elif action == "settings":
        mode = db.setting("payout_mode")
        text = f"Награда: {format_units(int(db.setting('referral_reward')))} USDT\nМинимальный вывод: {format_units(int(db.setting('min_withdrawal')))} USDT\nРежим: {'автоматический' if mode == 'auto' else 'ручной'}"
        rows = [[InlineKeyboardButton(text="Награда за реферала", callback_data="admin:setreward", icon_custom_emoji_id=icon("gift"))],
                [InlineKeyboardButton(text="Минимум вывода", callback_data="admin:setmin", icon_custom_emoji_id=icon("withdraw"))],
                [InlineKeyboardButton(text="Автовыплаты", callback_data="admin:mode:auto", icon_custom_emoji_id=icon("check")), InlineKeyboardButton(text="Ручные", callback_data="admin:mode:manual", icon_custom_emoji_id=icon("settings"))],
                [InlineKeyboardButton(text="Назад", callback_data="admin:home", icon_custom_emoji_id=icon("back"))]]
        await callback.message.edit_text(f"{tg_emoji('settings')} <b>Настройки</b>\n{text}", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif action in {"setreward", "setmin"}:
        await state.set_state(Flow.waiting)
        await state.update_data(action=action)
        await callback.message.answer("Введите положительную сумму в USDT (до 6 знаков после точки).")
    elif action == "mode" and len(data) == 3 and data[2] in {"auto", "manual"}:
        db.set_setting("payout_mode", data[2], callback.from_user.id)
        await notify_admins(bot, get_admin_ids(db), f"{tg_emoji('settings')} Режим выплат изменён на {data[2]} администратором {callback.from_user.id}.")
        await callback.message.answer(f"Режим выплат установлен: {data[2]}.")
    elif action == "withdrawals":
        rows = []
        body = []
        for w in db.withdrawals():
            body.append(f"#{w['id']} · @{html.escape(w['username'])} · {format_units(w['amount_units'])} USDT · {w['status']}")
            if w["status"] in {"pending", "review"}:
                rows.append([InlineKeyboardButton(text=f"Одобрить #{w['id']}", callback_data=f"admin:approve:{w['id']}", icon_custom_emoji_id=icon("check")), InlineKeyboardButton(text=f"Отклонить #{w['id']}", callback_data=f"admin:reject:{w['id']}", icon_custom_emoji_id=icon("cross"))])
            if w["mode"] == "manual" and w["status"] == "processing":
                rows.append([InlineKeyboardButton(text=f"Отметить оплаченной #{w['id']}", callback_data=f"admin:manual_paid:{w['id']}", icon_custom_emoji_id=icon("check"))])
            if w["mode"] == "auto" and w["status"] == "processing":
                rows.append([InlineKeyboardButton(text=f"Сверить и вернуть #{w['id']}", callback_data=f"admin:resolve_refund:{w['id']}", icon_custom_emoji_id=icon("warning"))])
        rows.append([InlineKeyboardButton(text="Назад", callback_data="admin:home", icon_custom_emoji_id=icon("back"))])
        await callback.message.edit_text(f"{tg_emoji('withdraw')} <b>Заявки на вывод</b>\n" + ("\n".join(body) or "Заявок нет."), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif action in {"approve", "reject", "manual_paid", "resolve_refund"} and len(data) == 3 and data[2].isdigit():
        wid = int(data[2])
        row = db.withdrawal(wid)
        if not row:
            await callback.message.answer("Заявка не найдена.")
            return
        if action == "reject":
            ok = db.refund_withdrawal(wid, callback.from_user.id, "Отклонено администратором")
            if ok:
                await bot.send_message(row["user_id"], f"{tg_emoji('cross')} Заявка #{wid} отклонена, средства возвращены на внутренний баланс.")
                await notify_admins(bot, get_admin_ids(db), f"{tg_emoji('cross')} Заявка #{wid} отклонена; пользователю возвращено {format_units(row['amount_units'])} USDT.")
        elif action == "approve":
            if row["mode"] == "auto" and not crypto.token:
                await callback.message.answer("Для автоматического вывода сначала настройте CRYPTO_PAY_TOKEN. Заявка оставлена без изменений.")
                return
            ok = db.transition_withdrawal(wid, ("pending", "review"), "processing", callback.from_user.id)
            if not ok:
                await callback.message.answer("Статус заявки уже изменился.")
                return
            if row["mode"] == "manual":
                await bot.send_message(row["user_id"], f"Заявка #{wid} одобрена и ожидает ручной выплаты администратором.")
                await callback.message.answer(f"Заявка #{wid} одобрена. Выплатите {format_units(row['amount_units'])} USDT пользователю @{row['username']} вручную, затем отметьте выплату по кнопке. Учитывайте, что ручную выплату API подтвердить не может.")
            else:
                if not crypto.token:
                    await callback.message.answer("Автовыплата не выполнена: задайте CRYPTO_PAY_TOKEN. Заявка оставлена в processing для безопасной проверки.")
                    return
                try:
                    check = await crypto.create_username_check(format_units(row["amount_units"]), row["username"])
                    db.transition_withdrawal(wid, ("processing",), "check_created", callback.from_user.id, int(check["check_id"]), check["bot_check_url"], "Crypto Pay check created")
                    await bot.send_message(row["user_id"], f"Чек на {format_units(row['amount_units'])} USDT создан и закреплён за вашим username. Откройте и активируйте его в CryptoBot: {check['bot_check_url']}\nВыплата будет отмечена после подтверждения API.")
                    await notify_admins(bot, get_admin_ids(db), f"Чек Crypto Pay для заявки #{wid} создан. Ожидается активация пользователем; пока это не считается успешной выплатой.")
                except CryptoPayError as exc:
                    log.exception("Crypto Pay payout check creation failed for withdrawal %s", wid)
                    await callback.message.answer(f"Crypto Pay не подтвердил создание чека: {html.escape(str(exc))}. Заявка оставлена в processing; проверьте состояние в Crypto Pay перед повтором.", parse_mode="HTML")
        elif action == "resolve_refund":
            if row["mode"] != "auto" or row["status"] != "processing":
                await callback.message.answer("Для возврата подходит только заявка auto со статусом processing.")
                return
            await state.set_state(Flow.waiting)
            await state.update_data(action="resolve_refund", wid=wid)
            await callback.message.answer(f"Проверьте в Crypto Pay, что по заявке #{wid} не создан и не активирован чек. Только после сверки введите: NO_PAYOUT причина")
        else:
            await state.set_state(Flow.waiting)
            await state.update_data(action="manual_paid", wid=wid)
            await callback.message.answer(f"Введите комментарий или reference фактической ручной выплаты #{wid}.")
    elif action == "fraud":
        reviews = db.pending_reviews()
        rows = [[
            InlineKeyboardButton(text=f"Одобрить {person_name(r.get('first_name'))[:48]}", callback_data=f"admin:reviewok:{r['referee_id']}", icon_custom_emoji_id=icon("check")),
            InlineKeyboardButton(text=f"Отклонить {person_name(r.get('first_name'))[:48]}", callback_data=f"admin:reviewno:{r['referee_id']}", icon_custom_emoji_id=icon("cross")),
        ] for r in reviews]
        rows.append([InlineKeyboardButton(text="Назад", callback_data="admin:home", icon_custom_emoji_id=icon("back"))])
        body = "\n".join(
            f"{html.escape(person_name(r.get('first_name')))} · score {r['risk_score']}/100 · "
            f"{html.escape('; '.join(json.loads(r['risk_reasons'])))}"
            for r in reviews
        ) or "Подозрительных записей на проверке нет."
        await callback.message.edit_text(f"{tg_emoji('shield')} <b>Антифрод — ручная проверка</b>\nRisk Score — сигнал для проверки, не доказательство мошенничества.\n{body}", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif action == "reviewok" and len(data) == 3 and data[2].isdigit():
        referee_id = int(data[2])
        referral = db.referral(referee_id)
        referee = db.user(referee_id)
        referee_name = html.escape(person_name((referee or {}).get("first_name")))
        ok = db.approve_referral(referee_id)
        if ok and referral:
            await bot.send_message(
                referral["inviter_id"],
                f"Ваш реферал <b>{referee_name}</b> прошёл ручную проверку. Награда зачислена.",
                parse_mode="HTML",
            )
            await callback.message.answer(f"Реферал {referee_name} подтверждён.", parse_mode="HTML")
    elif action == "reviewno" and len(data) == 3 and data[2].isdigit():
        ok = db.reject_referral_review(int(data[2]), callback.from_user.id)
        await callback.message.answer("Реферал отклонён после ручной проверки." if ok else "Реферал уже обработан.")
    elif action == "admins":
        ids = get_admin_ids(db)
        rows = [[InlineKeyboardButton(text="Добавить администратора", callback_data="admin:admin_add", icon_custom_emoji_id=icon("users"))],
                [InlineKeyboardButton(text="Удалить администратора", callback_data="admin:admin_remove", icon_custom_emoji_id=icon("ban"))],
                [InlineKeyboardButton(text="Назад", callback_data="admin:home", icon_custom_emoji_id=icon("back"))]]
        body = "\n".join(f"<code>{i}</code>" for i in ids)
        await callback.message.edit_text(f"<b>Администраторы</b>\n{body}\nТолько главный администратор может управлять дополнительными администраторами.", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif action == "sponsor_add":
        await state.set_state(Flow.waiting)
        await state.update_data(action="admin_sponsor_add")
        await callback.message.answer("Введите: chat_id | https://t.me/ссылка | Название (необязательно).")
    elif action == "sponsor_del" and len(data) == 3 and data[2].isdigit():
        db.delete_sponsor(int(data[2]))
        await callback.message.answer("Спонсор удалён.")
    elif action == "ref_revoke" and len(data) == 3 and data[2].isdigit():
        ok, units = db.revoke_referral(int(data[2]), callback.from_user.id)
        await callback.message.answer(f"Реферал отозван, списано {format_units(units)} USDT." if ok else "Реферал нельзя отозвать: он не квалифицирован либо уже отозван.")


@router.message(F.text.in_(set(MAIN_MENU_ACTIONS)))
async def reply_menu_action(message: Message, state: FSMContext, db: Database, bot: Bot, config) -> None:
    if not message.from_user or not message.text:
        return
    action = MAIN_MENU_ACTIONS[message.text]
    user_id = message.from_user.id
    if action == "admin":
        if not db.is_admin(user_id):
            await message.answer("Нет доступа к панели администратора.")
            return
        await state.clear()
        await message.answer(
            f"{tg_emoji('settings')} <b>Панель администратора</b>",
            parse_mode="HTML",
            reply_markup=admin_menu(user_id == config.master_admin_id),
        )
        return
    user = db.user(user_id)
    if not user or not user["verified"]:
        await message.answer("Сначала пройдите проверку через /start.")
        return

    # Menu buttons also let users leave an unfinished text prompt such as withdrawal input.
    await state.clear()
    if action == "profile":
        await message.answer(profile_text(user_id, user), parse_mode="HTML", reply_markup=profile_menu())
    elif action == "earn":
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start=ref_{user_id}"
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [button("Мои приглашённые", "user:invitees", "users")],
            [button("В меню", "user:home", "back")],
        ])
        await message.answer(
            f"{tg_emoji('gift')} <b>Заработать</b>\nВаша ссылка:\n<code>{link}</code>\n\n"
            f"Приглашено: {user['invited']}\nКвалифицировано: {user['qualified']}\n"
            f"Награда: {format_units(int(db.setting('referral_reward')))} USDT за прошедшего проверки пользователя.",
            parse_mode="HTML",
            reply_markup=markup,
        )
    elif action == "withdraw":
        if not message.from_user.username:
            await message.answer("Для получения выплаты установите Telegram username в настройках аккаунта.")
            return
        await state.set_state(Flow.waiting)
        await state.update_data(action="withdraw")
        await message.answer(
            f"Введите сумму в {tg_emoji('coin')} <b>USDT</b>. Минимум: "
            f"{format_units(int(db.setting('min_withdrawal')))} USDT. "
            f"Баланс: {format_units(user['balance_units'])} USDT. Для отмены отправьте /cancel.",
            parse_mode="HTML",
        )
    elif action == "history":
        await message.answer(history_text(db, user_id), parse_mode="HTML", reply_markup=back_menu(db.is_admin(user_id)))
    elif action == "info":
        await message.answer(
            f"{tg_emoji('information')} Реферальный бот начисляет награду за прямого приглашённого после прохождения проверки и подписки на обязательные каналы. Пополнение баланса отключено.",
            parse_mode="HTML",
            reply_markup=back_menu(db.is_admin(user_id)),
        )
    elif action == "help":
        await message.answer(
            f"{tg_emoji('help')} Приглашайте пользователей по своей ссылке, проверяйте баланс и подавайте заявки на вывод. Для выплаты требуется Telegram username.",
            parse_mode="HTML",
            reply_markup=back_menu(db.is_admin(user_id)),
        )


@router.message(Flow.waiting)
async def process_input(message: Message, state: FSMContext, db: Database, bot: Bot, config, crypto: CryptoPay) -> None:
    if not message.text or not message.from_user:
        await message.answer("Отправьте текстовое значение.")
        return
    payload = await state.get_data()
    action = payload.get("action")
    text = message.text.strip()
    if text == "/cancel":
        await state.clear()
        await message.answer("Действие отменено.")
        return
    admin_input_actions = {
        "admin_users", "admin_referrals", "admin_balances", "admin_broadcast",
        "admin_admin_add", "admin_admin_remove", "admin_sponsor_add",
        "manual_paid", "resolve_refund",
    }
    if action in admin_input_actions and not db.is_admin(message.from_user.id):
        await state.clear()
        await message.answer("Нет доступа.")
        return
    if action == "withdraw":
        try:
            units = to_units(text)
            minimum = int(db.setting("min_withdrawal"))
            if units < minimum:
                raise ValueError(f"Минимальная сумма: {format_units(minimum)} USDT")
            recent = db.withdrawals_by_user_10m(message.from_user.id)
            score, reasons = withdrawal_risk(requests_10m=recent, amount_units=units, min_units=minimum)
            mode = db.setting("payout_mode")
            wid = db.request_withdrawal(message.from_user.id, units, message.from_user.username or "", mode, score, "; ".join(reasons))
        except ValueError as exc:
            await message.answer(f"Заявка не создана: {html.escape(str(exc))}. Введите сумму ещё раз.", parse_mode="HTML")
            return
        await state.clear()
        row = db.withdrawal(wid)
        result_text = f"{tg_emoji('withdraw')} Заявка #{wid} создана на сумму {format_units(units)} USDT."
        if row["status"] == "review":
            result_text += " Она отправлена на ручную проверку безопасности."
        elif mode == "auto" and crypto.token:
            # Claim the operation before the external call. If its result is ambiguous,
            # leave it for an administrator to reconcile instead of risking a second check.
            db.transition_withdrawal(wid, ("pending",), "processing")
            try:
                check = await crypto.create_username_check(format_units(units), message.from_user.username or "")
                db.transition_withdrawal(wid, ("processing",), "check_created", check_id=int(check["check_id"]), check_url=check["bot_check_url"], note="Crypto Pay check created")
                result_text += f"\n{tg_emoji('wallet')} Чек закреплён за вашим username: {check['bot_check_url']}\nАктивируйте его в CryptoBot. Выплата будет подтверждена после ответа API о его активации."
                await notify_admins(bot, get_admin_ids(db), f"Чек Crypto Pay для заявки #{wid} создан. Ожидается активация пользователем; успешной выплата пока не считается.")
            except CryptoPayError as exc:
                log.exception("Crypto Pay payout check creation failed for withdrawal %s", wid)
                result_text += " Автоматическая обработка требует проверки администратором."
                await notify_admins(bot, get_admin_ids(db), f"Ошибка Crypto Pay при обработке заявки #{wid}: {html.escape(str(exc))}. Статус processing; проверьте Crypto Pay до повтора.")
        else:
            result_text += f" Режим: {mode}. Заявка ожидает обработки администратором."
        await message.answer(result_text, reply_markup=main_menu(db.is_admin(message.from_user.id)))
        await notify_admins(bot, get_admin_ids(db), f"{tg_emoji('withdraw')} Новая заявка на вывод #{wid}: @{html.escape(message.from_user.username or '')}, {format_units(units)} USDT. Статус: {db.withdrawal(wid)['status']}.")
    elif action in {"setreward", "setmin"}:
        try:
            units = to_units(text, allow_zero=(action == "setreward"))
            db.set_setting("referral_reward" if action == "setreward" else "min_withdrawal", str(units), message.from_user.id)
        except ValueError:
            await message.answer("Некорректная сумма. Введите положительное число с максимум 6 знаками после точки.")
            return
        await state.clear()
        await notify_admins(bot, get_admin_ids(db), f"{tg_emoji('settings')} Настройка {action} изменена администратором {message.from_user.id}: {format_units(units)} USDT.")
        await message.answer("Настройка сохранена.", reply_markup=admin_menu(message.from_user.id == config.master_admin_id))
    elif action == "admin_users":
        user = db.search_user(text)
        if not user:
            await message.answer("Пользователь не найден.")
        else:
            name = html.escape(person_name(user.get("first_name")))
            username = f"@{html.escape(user['username'])}" if user.get("username") else "не указан"
            await message.answer(
                f"<b>{name}</b>\nID: <code>{user['user_id']}</code> · Username: {username}\n"
                f"Баланс: {format_units(user['balance_units'])} USDT\n"
                f"Приглашено: {user['invited']} · квалифицировано: {user['qualified']}\n"
                f"Регистрация: {html.escape(user['registered_at'])}",
                parse_mode="HTML",
            )
        await state.clear()
    elif action == "admin_referrals":
        inviter = db.search_user(text)
        if not inviter:
            await message.answer("Пользователь не найден. Введите его Telegram ID или @username из базы бота.")
            return
        rows = db.invitees(int(inviter["user_id"]))
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=f"Отозвать {person_name(r.get('first_name'))[:50]}",
                callback_data=f"admin:ref_revoke:{r['referee_id']}",
                icon_custom_emoji_id=icon("ban"),
            )]
            for r in rows if r["status"] == "qualified"
        ])
        body = "\n".join(
            f"{person_name(r.get('first_name'))} · {r['status']} · score {r['risk_score']}"
            for r in rows
        ) or "Приглашённых пока нет."
        await message.answer(body, reply_markup=keyboard if keyboard.inline_keyboard else None)
        await state.clear()
    elif action == "admin_balances":
        parts = text.split()
        if len(parts) != 2 or parts[1][0:1] not in {"+", "-"}:
            await message.answer("Формат: Telegram ID/@username +2.5 либо Telegram ID/@username -1. Введите ещё раз.")
            return
        user = db.search_user(parts[0])
        try:
            units = to_units(parts[1][1:]) * (1 if parts[1][0] == "+" else -1)
            if not user:
                raise ValueError("Пользователь не найден по ID или @username")
            target_id = int(user["user_id"])
            db.add_ledger(target_id, units, "admin_adjustment", "Корректировка администратором", f"admin:{message.from_user.id}:{secrets.token_hex(8)}", message.from_user.id)
        except ValueError as exc:
            await message.answer(html.escape(str(exc)), parse_mode="HTML")
            return
        await state.clear()
        await message.answer(f"Операция записана. Новый баланс @{user['username'] or target_id}: {format_units(db.user(target_id)['balance_units'])} USDT.")
    elif action == "admin_sponsor_add":
        parts = [p.strip() for p in text.split("|", 2)]
        if len(parts) < 2 or not (parts[1].startswith("https://t.me/") or parts[1].startswith("https://telegram.me/")):
            await message.answer("Формат должен быть: @channel | https://t.me/ссылка | Название")
            return
        chat_id = parts[0]
        try:
            chat = await bot.get_chat(chat_id)
            me = await bot.get_me()
            member = await bot.get_chat_member(chat.id, me.id)
            if member.status not in {"administrator", "creator"}:
                raise ValueError("Бот должен быть администратором канала для getChatMember")
            db.add_sponsor(str(chat.id), parts[1], parts[2] if len(parts) > 2 else (chat.title or chat.username or str(chat.id)))
        except (TelegramBadRequest, TelegramForbiddenError, ValueError, Exception) as exc:
            await message.answer(f"Не удалось добавить канал: {html.escape(str(exc))}", parse_mode="HTML")
            return
        await state.clear()
        await message.answer("Канал добавлен. Проверка подписки будет выполняться через Telegram Bot API.", reply_markup=admin_menu(message.from_user.id == config.master_admin_id))
    elif action == "admin_broadcast":
        await state.clear()
        with db.connect() as con:
            ids = [int(r[0]) for r in con.execute("SELECT user_id FROM users WHERE verified=1")]
        sent = 0
        for user_id in ids:
            try:
                await bot.send_message(user_id, html.escape(text))
                sent += 1
                await asyncio.sleep(0.04)
            except Exception:
                log.info("Broadcast skipped for user %s", user_id)
        await message.answer(f"Рассылка завершена: отправлено {sent} из {len(ids)}.", reply_markup=admin_menu(message.from_user.id == config.master_admin_id))
    elif action in {"admin_admin_add", "admin_admin_remove"}:
        if message.from_user.id != config.master_admin_id:
            await state.clear()
            await message.answer("Управление списком администраторов доступно только главному администратору.")
            return
        if text.isdigit():
            target = int(text)
        else:
            target_user = db.search_user(text)
            if not target_user:
                await message.answer("Username не найден в базе бота. Попросите пользователя открыть бота или укажите его числовой Telegram ID.")
                return
            target = int(target_user["user_id"])
        if action == "admin_admin_add":
            db.add_admin(target, message.from_user.id)
            await message.answer(f"Администратор {target} добавлен.")
        else:
            ok = db.remove_admin(target, message.from_user.id, config.master_admin_id)
            await message.answer("Администратор удалён." if ok else "Нельзя удалить главного администратора.")
        await state.clear()
    elif action == "manual_paid":
        wid = int(payload["wid"])
        ok = db.mark_manual_paid(wid, message.from_user.id, text)
        await state.clear()
        if ok:
            row = db.withdrawal(wid)
            await bot.send_message(row["user_id"], f"Ручная выплата по заявке #{wid} отмечена администратором. Reference: {html.escape(text)}", parse_mode="HTML")
            await notify_admins(bot, get_admin_ids(db), f"Заявка #{wid} отмечена оплаченной вручную. API Crypto Pay не подтверждает ручные выплаты.")
            await message.answer("Статус отмечен как выплаченный; подтверждение выполнено администратором, не Crypto Pay API.")
        else:
            await message.answer("Заявка не в ожидаемом ручном статусе.")
    elif action == "resolve_refund":
        if not text.startswith("NO_PAYOUT ") or len(text) <= len("NO_PAYOUT "):
            await message.answer("Сначала сверьте заявку в Crypto Pay, затем введите: NO_PAYOUT причина")
            return
        wid = int(payload["wid"])
        reason = text[len("NO_PAYOUT "):].strip()
        ok = db.refund_ambiguous_auto_withdrawal(wid, message.from_user.id, reason)
        await state.clear()
        if ok:
            row = db.withdrawal(wid)
            await bot.send_message(row["user_id"], f"{tg_emoji('cross')} Автоматическая заявка #{wid} остановлена после сверки Crypto Pay; сумма возвращена на баланс.")
            await notify_admins(bot, get_admin_ids(db), f"{tg_emoji('cross')} Заявка #{wid} возвращена на баланс после ручной сверки Crypto Pay: {html.escape(reason)}")
            await message.answer("Заявка отменена, баланс восстановлен, причина сверки записана в аудит.")
        else:
            await message.answer("Статус изменился или заявка уже обработана; возврат не выполнен.")
    else:
        await state.clear()
        await message.answer("Неизвестный шаг. Откройте нужный раздел заново.")


@router.message(F.text & ~F.text.startswith("/"))
async def text_or_captcha(message: Message, db: Database, bot: Bot) -> None:
    if not message.from_user or message.chat.type != "private":
        return
    user = db.user(message.from_user.id)
    if user is None:
        db.upsert_user(message.from_user.id, message.from_user.username, message.from_user.first_name, None)
    if user and user["verified"]:
        await message.answer("Используйте кнопки меню или /start.", reply_markup=main_menu(db.is_admin(message.from_user.id)))
        return
    with db.connect() as con:
        has_captcha = con.execute("SELECT 1 FROM captcha WHERE user_id=?", (message.from_user.id,)).fetchone()
    if not has_captcha:
        await issue_captcha(message, db)
        return
    if db.check_captcha(message.from_user.id, message.text or ""):
        await finish_onboarding(message, message.from_user.id, message.from_user.username, db, bot)
    else:
        await issue_captcha(message, db)


@router.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Действие отменено.")


@router.message(Command("paid"))
async def paid_help(message: Message, db: Database) -> None:
    if not db.is_admin(message.from_user.id):
        return
    await message.answer("Отметить ручную выплату можно кнопкой в разделе Выводы после подтверждённого внешнего перевода.")
