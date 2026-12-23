"""Premium emoji IDs supplied by the bot owner; №22 (Admin) is intentionally absent."""

EMOJI_IDS = {
    "diamond": "5296739315093619710",
    "wallet": "5830459301646311051",
    "gift": "5352585958799712039",
    "users": "5258513401784573443",
    "profile": "5267014542222723292",
    "withdraw": "5963087934696459905",
    "history": "6041858511078432449",
    "help": "5228868704283962338",
    "information": "6025936783844319405",
    "settings": "5850332476102153487",
    "statistics": "5938444692252269370",
    "sponsors": "5278467510604160626",
    "referrals": "5258513401784573443",
    "broadcast": "5940301844700994857",
    "shield": "5940637818517724491",
    "check": "5206607081334906820",
    "cross": "5210952531676504517",
    "back": "5960671702059848143",
    "refresh": "5776148688569114659",
    "warning": "5940637818517724491",
    "star": "5940724005626454004",
    "captcha": "5291873529464122510",
    "coin": "5345889288741461772",
    "clock": "5269734356032697304",
    "search": "5231012545799666522",
    "ban": "5809750481173487458",
    "link": "5352585958799712039",
}

# Telegram requires a real emoji as the text inside each <tg-emoji> tag.
# These are plain emoji alternatives for clients that cannot show the custom ID.
EMOJI_FALLBACKS = {
    "diamond": "💎",
    "wallet": "💰",
    "gift": "🎁",
    "users": "👥",
    "profile": "👤",
    "withdraw": "⬇️",
    "history": "🕒",
    "help": "❓",
    "information": "ℹ️",
    "settings": "⚙️",
    "statistics": "📊",
    "sponsors": "💰",
    "referrals": "👥",
    "broadcast": "📣",
    "shield": "🛡",
    # Warning uses the same custom emoji ID as shield in the supplied list.
    "warning": "🛡",
    "check": "✔️",
    "cross": "❌",
    "back": "⬅️",
    "refresh": "🔄",
    "star": "⭐️",
    "captcha": "🔓",
    "coin": "🪙",
    "clock": "🕒",
    "search": "🔍",
    "ban": "🚫",
    # Gift and link share an ID in the supplied list, so keep the same fallback.
    "link": "🎁",
}


def icon(name: str) -> str:
    return EMOJI_IDS[name]


def tg_emoji(name: str, fallback: str | None = None) -> str:
    alternative = fallback if fallback is not None else EMOJI_FALLBACKS[name]
    return f'<tg-emoji emoji-id="{icon(name)}">{alternative}</tg-emoji>'
