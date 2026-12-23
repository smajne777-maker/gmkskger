from __future__ import annotations

from typing import Any

import aiohttp


class CryptoPayError(RuntimeError):
    pass


class CryptoPay:
    def __init__(self, token: str, testnet: bool = True, timeout: int = 20):
        self.token = token
        self.base_url = "https://testnet-pay.crypt.bot/api" if testnet else "https://pay.crypt.bot/api"
        self.timeout = aiohttp.ClientTimeout(total=timeout)

    async def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if not self.token:
            raise CryptoPayError("CRYPTO_PAY_TOKEN is not configured")
        try:
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.post(f"{self.base_url}/{method}", json=params or {}, headers={"Crypto-Pay-API-Token": self.token}) as response:
                    payload = await response.json(content_type=None)
                    if response.status >= 400 or not payload.get("ok"):
                        raise CryptoPayError(f"Crypto Pay {method} failed: {payload.get('error', response.status)}")
                    return payload.get("result")
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise CryptoPayError(f"Crypto Pay {method} request failed: {type(exc).__name__}") from exc

    async def get_me(self) -> dict[str, Any]:
        return await self.call("getMe")

    async def create_username_check(self, amount: str, username: str) -> dict[str, Any]:
        return await self.call("createCheck", {"asset": "USDT", "amount": amount, "pin_to_username": username.lstrip("@")})

    async def get_checks(self, check_ids: list[int]) -> list[dict[str, Any]]:
        if not check_ids:
            return []
        return await self.call("getChecks", {"asset": "USDT", "check_ids": ",".join(map(str, check_ids)), "count": len(check_ids)})
