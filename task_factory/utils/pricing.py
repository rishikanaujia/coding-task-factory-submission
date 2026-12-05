"""Prices of models, and the cost worked out from them
(docs/PLATFORM_SLICES.md, P11).

Cost cannot be measured, only worked out: the tokens a model reports, times
a price somebody states. This module holds that arithmetic and the reading
of the prices of the server's own models, so the API and the worker read
them from the same environment in the same way.

Unknown stays unknown. A model with no price has no cost, and neither does
work whose token counts the model did not report: `cost` returns None, never
nought. A price that cannot be read is an error, not "no price": whoever
runs the server must not believe spending is counted when it is not.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Prices are stated for this many tokens, as providers state them.
PER_TOKENS = 1_000_000
# The most a price may be. Far above any published price; it keeps a typing
# mistake from being stored and keeps the arithmetic inside the columns.
PRICE_MAX = Decimal("100000")
# The most a monthly limit may be, for the same reasons.
LIMIT_MAX = Decimal("1000000000")
# Cost is kept to a millionth of the currency: one token at a price of one
# per million tokens is exactly that.
_COST_STEP = Decimal("0.000001")

DEFAULT_CURRENCY = "USD"


class PriceInvalid(ValueError):
    """A price, a limit or a currency that cannot be used. The message is
    written to be shown.
    """


@dataclass(frozen=True)
class Price:
    """What a model costs for `PER_TOKENS` tokens, in and out."""

    input: Decimal
    output: Decimal


def amount(value: object, most: Decimal = PRICE_MAX, what: str = "A price") -> Decimal:
    """`value` as an amount of money that is not negative, or `PriceInvalid`."""
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise PriceInvalid(f"{what} must be a number.") from None
    if not number.is_finite() or number < 0:
        raise PriceInvalid(f"{what} must be a number that is not negative.")
    if number > most:
        raise PriceInvalid(f"{what} can be at most {most:f}.")
    return number


def price_of(input_price: object | None, output_price: object | None) -> Price | None:
    """The price made of the two, or None if neither is given. One without
    the other is refused: half a price would give a cost that looks whole.
    """
    given = [value not in (None, "") for value in (input_price, output_price)]
    if not any(given):
        return None
    if not all(given):
        raise PriceInvalid(
            "Give both prices, for input and for output, or neither: a cost "
            "worked out from one of them would be wrong."
        )
    return Price(amount(input_price), amount(output_price))


def cost(
    input_tokens: int | None, output_tokens: int | None, price: Price | None
) -> Decimal | None:
    """What this many tokens cost at this price, or None if that cannot be
    known: there is no price, or the model did not report a count.
    """
    if price is None or input_tokens is None or output_tokens is None:
        return None
    total = (input_tokens * price.input + output_tokens * price.output) / PER_TOKENS
    return total.quantize(_COST_STEP, rounding=ROUND_HALF_UP)


def server_price(env: Mapping[str, str], role: str) -> Price | None:
    """The price of the server's own model for a role (`REASONING` or
    `NON_REASONING`), from `<ROLE>_PRICE_INPUT` and `<ROLE>_PRICE_OUTPUT`.

    The `DEFAULT_MODELS_` prices are used only when the role also takes its
    model's name from there: a price belongs to a model, and the default's
    price says nothing about a model the role names itself.
    """
    prefix = role if (env.get(f"{role}_MODEL") or "").strip() else "DEFAULT_MODELS"
    names = (f"{prefix}_PRICE_INPUT", f"{prefix}_PRICE_OUTPUT")
    values = [(env.get(name) or "").strip() for name in names]
    try:
        return price_of(*values)
    except PriceInvalid as exc:
        raise PriceInvalid(f"{names[0]} and {names[1]}: {exc}") from None


def currency(env: Mapping[str, str]) -> str:
    """The one currency every price and limit on this server is in
    (`PRICE_CURRENCY`): three letters, as in ISO 4217.
    """
    code = (env.get("PRICE_CURRENCY") or "").strip().upper() or DEFAULT_CURRENCY
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise PriceInvalid(
            f"PRICE_CURRENCY must be a three-letter currency code, not {code!r}"
        )
    return code


def month_of(moment: datetime) -> str:
    """The calendar month a moment falls in, in UTC, as "2026-11"."""
    return moment.astimezone(UTC).strftime("%Y-%m")


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """The first moment of a month written as "2026-11" and the first moment
    of the next, in UTC. Raises `ValueError` for anything else.
    """
    year_text, _, month_text = month.partition("-")
    if len(year_text) != 4 or len(month_text) != 2:
        raise ValueError(f"not a month: {month!r}")
    year, number = int(year_text), int(month_text)
    start = datetime(year, number, 1, tzinfo=UTC)
    end = datetime(year + number // 12, number % 12 + 1, 1, tzinfo=UTC)
    return start, end
