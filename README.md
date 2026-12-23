# Telegram Referral Bot

Telegram referral bot written for Python 3.12+ and aiogram 3. It includes a one-level referral system, captcha and sponsor-channel checks, a SQLite ledger, an admin menu, anti-fraud review, and USDT withdrawal requests through Crypto Pay username-pinned checks.

## Install on a Linux VPS

1. Install Python 3.12 or newer and create a dedicated account for the service.
2. Copy the project to the VPS and run:

   ```bash
   cd telegram_referral_bot
   python3.12 -m venv .venv
   . .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   nano .env
   ```

3. Set `BOT_TOKEN` from `@BotFather` and `MASTER_ADMIN_ID` to the owner's numeric Telegram ID. Keep `.env` private.
4. First use the Crypto Pay test app from `@CryptoTestnetBot`: create an app, put its token in `CRYPTO_PAY_TOKEN`, and leave `CRYPTO_PAY_TESTNET=true`. Run `python main.py` and check `getMe` succeeds in the service log. For production, create a separate app in `@CryptoBot` and set `CRYPTO_PAY_TESTNET=false`.
5. Test a payout with testnet funds before switching to mainnet. For check payouts, enable `createCheck` in the Crypto Pay app's Security settings. The recipient activates the check in CryptoBot; the service polls `getChecks` and only then marks the withdrawal paid.
6. Run `python main.py` to start polling. On the first startup, the master admin ID is inserted into the admin list.

### systemd example

Create `/etc/systemd/system/referral-bot.service` and adjust the paths and account:

```ini
[Unit]
Description=Telegram Referral Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=referralbot
WorkingDirectory=/opt/telegram_referral_bot
ExecStart=/opt/telegram_referral_bot/.venv/bin/python /opt/telegram_referral_bot/main.py
Restart=on-failure
RestartSec=5
ProtectSystem=strict
ReadWritePaths=/opt/telegram_referral_bot/data /opt/telegram_referral_bot/backups /opt/telegram_referral_bot/logs
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Then enable it with `sudo systemctl daemon-reload && sudo systemctl enable --now referral-bot` and inspect logs with `journalctl -u referral-bot -f`.

## Sponsor channels

Add the bot as an administrator in each required channel. In Admin → Sponsors, add a channel using `@public_name | https://t.me/invite_link | Display name` or a numeric chat ID for a private channel. Telegram `getChatMember` is used for each membership check; Telegram requires the bot to be an administrator for reliable checks. If Telegram denies a check, the bot keeps the user in onboarding and logs the API failure.

## Admin menu

The main user menu is a persistent reply keyboard. The profile button opens a profile card with the balance and premium emoji; its inline buttons open withdrawal and history. The admin panel is available with `/adminka` and through the admin-only reply-keyboard button. Referral notifications and referral lists display users' first names. Admin search, referral lookup, balance adjustments, and administrator management accept a Telegram ID or `@username` when that account is already in the bot's database. The master administrator has full access. Other admins can manage users, sponsors, referrals, balances, payouts, settings, broadcasts, and anti-fraud reviews, but only the master can add or remove admins. Every admin action checks the ID in SQLite on the server.

Admin → Withdrawals offers these paths:

- **Automatic mode:** eligible requests create a Crypto Pay check pinned to the user's Telegram username. The user must activate it. A background `getChecks` poll confirms activation before the bot marks it paid. API failures leave the request in `processing` for review so an ambiguous response cannot trigger a duplicate check.
- **Manual mode:** an admin approves the request, sends the USDT externally, then records a reference. This status is an admin attestation; Crypto Pay cannot verify a manual transfer.
- Rejections refund the reserved amount through a separate ledger entry.

The user must have a Telegram username to request a payout. The username is read from the Telegram update and is not typed into the bot.
Automatic requests that were still `pending` during a service restart are resumed by the payout worker when a Crypto Pay token is configured.
If an automatic API response was ambiguous, an admin must check Crypto Pay before using the explicit “Сверить и вернуть” action. The service requires an audit note and refuses to release funds through the regular reject action while the request is processing.

## Ledger and anti-fraud

USDT is stored as integer micro-units (six decimal places). Balance equals the sum of ledger entries. Withdrawal requests reserve funds with a negative ledger entry; rejection adds a refund entry. Referral reversals can create a negative balance, and later credits naturally reduce that debt. Idempotency keys protect reward, withdrawal, and refund writes.

Risk score reasons are shown to admins and sent for manual review; they are signals, not proof of fraud. In addition to registration bursts, missing usernames, and unusually fast verification, the bot now flags inviters with previously rejected or revoked referrals. Prior cases add 15 points for one or two cases and 40 points for three or more; reaching 40 points sends a referral to manual review. Self-referrals are rejected when the Telegram IDs match. Duplicate Telegram registrations cannot create a second referral record. Bursts and repeated withdrawal attempts are flagged, but this cannot prove that multiple accounts belong to the same person.

## Premium Emoji

The supplied Premium Emoji IDs are used in message `<tg-emoji>` tags and in inline-button `icon_custom_emoji_id` fields. Message tags include valid standard emoji alternatives, which Telegram requires even when a custom emoji is available. Admin icon №22 is not included. Telegram only displays custom emoji in buttons when the bot meets Telegram's current eligibility rules (for example, owner Premium or additional bot usernames purchased through Fragment). Client support can also vary.
Telegram clients control their own light/dark theme; the Bot API does not let this bot force a dark chat theme. Its interface uses compact HTML formatting and the requested custom emoji within that client-selected theme.

## Tests and backup

Run the local automated tests with:

```bash
pip install pytest
pytest -q
```

Tests cover money precision, referral qualification and repeat protection, debt accounting, referral revocation, withdrawal reservation/refund, and fraud scoring. They do not call Telegram or Crypto Pay. Live API behavior must be checked with real test credentials in the Crypto Pay test environment; no API token was supplied with this project request.

SQLite uses WAL and transactions. The service writes daily SQLite online backups under `backups/` and keeps the latest 14 days. Logs rotate under `logs/`. Include both directories in the VPS's separate backup plan if you need off-server recovery.

## Files

```text
main.py
config.py
database.py
handlers/bot.py
keyboards/menus.py
services/cryptopay.py
services/notifications.py
services/payouts.py
middlewares/rate_limit.py
utils/emoji.py
utils/fraud.py
utils/money.py
tests/test_core.py
.env.example
requirements.txt
```


## Загрузка в Bothost

Загружайте проект с сохранением каталогов. В корне `/app` должны лежать `main.py`, `database.py`, `config.py`, `requirements.txt`, а рядом — каталоги `handlers/`, `keyboards/`, `middlewares/`, `services/`, `utils/` с их Python-файлами. Например, нужный модуль должен быть по пути `/app/utils/money.py`, а не `/app/money.py`. Не загружайте файлы по одному способом, который сплющивает папки.

В настройках проекта укажите команду запуска `python main.py`, установку зависимостей из `requirements.txt` и переменные из `.env.example`. `BOT_TOKEN` и `MASTER_ADMIN_ID` обязательны. Для тестовых выплат используйте токен тестового Crypto Pay приложения и `CRYPTO_PAY_TESTNET=true`. После обновления репозитория запустите обновление Git и проверьте логи приложения.
