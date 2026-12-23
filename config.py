from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    bot_token: str
    crypto_pay_token: str
    crypto_pay_testnet: bool
    master_admin_id: int
    db_path: Path
    rate_limit_seconds: float

    @classmethod
    def from_env(cls) -> "Config":
        admin_id = os.getenv("MASTER_ADMIN_ID", "").strip()
        if not admin_id.isdigit():
            raise ValueError("MASTER_ADMIN_ID must be the Telegram numeric ID of the owner")
        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            crypto_pay_token=os.getenv("CRYPTO_PAY_TOKEN", "").strip(),
            crypto_pay_testnet=os.getenv("CRYPTO_PAY_TESTNET", "true").lower() in {"1", "true", "yes"},
            master_admin_id=int(admin_id),
            db_path=Path(os.getenv("DB_PATH", "data/referral_bot.sqlite3")),
            rate_limit_seconds=max(0.5, float(os.getenv("RATE_LIMIT_SECONDS", "1.0"))),
        )


def load_config() -> Config:
    cfg = Config.from_env()
    if not cfg.bot_token:
        raise ValueError("BOT_TOKEN is required; copy .env.example to .env and configure it")
    return cfg
