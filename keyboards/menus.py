from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from utils.emoji import icon

MENU_PROFILE = "👤 Профиль"
MENU_EARN = "🎁 Заработать"
MENU_WITHDRAW = "💸 Вывод"
MENU_HISTORY = "📜 История"
MENU_INFO = "ℹ️ Информация"
MENU_HELP = "❔ Помощь"
MENU_ADMIN = "🛠 Админка"

MAIN_MENU_ACTIONS = {
    MENU_PROFILE: "profile",
    MENU_EARN: "earn",
    MENU_WITHDRAW: "withdraw",
    MENU_HISTORY: "history",
    MENU_INFO: "info",
    MENU_HELP: "help",
    MENU_ADMIN: "admin",
}


def button(text: str, data: str, emoji: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data, icon_custom_emoji_id=icon(emoji))


def main_menu(is_admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=MENU_PROFILE), KeyboardButton(text=MENU_EARN)],
        [KeyboardButton(text=MENU_WITHDRAW), KeyboardButton(text=MENU_HISTORY)],
        [KeyboardButton(text=MENU_INFO), KeyboardButton(text=MENU_HELP)],
    ]
    if is_admin:
        rows.append([KeyboardButton(text=MENU_ADMIN)])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите раздел",
    )


def profile_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [button("Вывод", "user:withdraw", "withdraw"), button("История", "user:history", "history")],
        [button("В меню", "user:home", "back")],
    ])


def back_menu(is_admin: bool = False) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button("Назад", "user:home", "back")]])


def sponsor_keyboard(sponsors: list[dict]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=s.get("title") or s["chat_id"], url=s["invite_url"], icon_custom_emoji_id=icon("link"))] for s in sponsors]
    rows.append([button("Проверить подписку", "user:check_sub", "check")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_menu(is_master: bool = False) -> InlineKeyboardMarkup:
    specs = [
        ("Статистика", "admin:stats", "statistics"), ("Пользователи", "admin:users", "search"),
        ("Спонсоры", "admin:sponsors", "sponsors"), ("Рефералы", "admin:referrals", "referrals"),
        ("Балансы", "admin:balances", "wallet"), ("Выводы", "admin:withdrawals", "withdraw"),
        ("Настройки", "admin:settings", "settings"), ("Рассылка", "admin:broadcast", "broadcast"),
        ("Антифрод", "admin:fraud", "shield"),
    ]
    if is_master:
        specs.append(("Администраторы", "admin:admins", "users"))
    rows = [[button(text, data, emoji)] for text, data, emoji in specs]
    rows.append([button("В меню", "user:home", "back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_back() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button("В админ-панель", "admin:home", "back")]])
