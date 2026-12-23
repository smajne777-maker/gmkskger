import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.cryptopay import CryptoPay


class Response:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def json(self, content_type=None):
        return {"ok": True, "result": {"check_id": 21, "bot_check_url": "https://t.me/send?start=check"}}


class Session:
    def __init__(self, **_kwargs):
        self.call = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def post(self, url, json, headers):
        self.call = (url, json, headers)
        return Response()


def test_username_check_uses_testnet_and_pins_recipient():
    session = Session()
    with patch("services.cryptopay.aiohttp.ClientSession", return_value=session):
        result = asyncio.run(CryptoPay("test-token", testnet=True).create_username_check("1.25", "@person"))
    assert result["check_id"] == 21
    assert session.call[0] == "https://testnet-pay.crypt.bot/api/createCheck"
    assert session.call[1] == {"asset": "USDT", "amount": "1.25", "pin_to_username": "person"}
    assert session.call[2] == {"Crypto-Pay-API-Token": "test-token"}
