from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

SCALE = 1_000_000


def to_units(value: str | int | Decimal, *, allow_zero: bool = False) -> int:
    try:
        amount = Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("invalid amount") from exc
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero) or amount.as_tuple().exponent < -6:
        raise ValueError("amount must be non-negative and have at most 6 decimal places" if allow_zero else "amount must be positive and have at most 6 decimal places")
    return int((amount * SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_units(units: int) -> str:
    value = Decimal(units) / SCALE
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def api_amount(units: int) -> str:
    return f"{Decimal(units) / SCALE:.6f}".rstrip("0").rstrip(".")
