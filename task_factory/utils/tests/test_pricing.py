"""Tests for prices and the cost worked out from them."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from task_factory.utils.pricing import (
    Price,
    PriceInvalid,
    cost,
    currency,
    month_bounds,
    month_of,
    price_of,
    server_price,
)

PRICE = Price(Decimal("3"), Decimal("15"))


def test_cost_is_tokens_times_the_price_for_a_million():
    """A million in at 3 and a million out at 15 is 18; one token at a
    price of one is a millionth, kept exactly.
    """
    assert cost(1_000_000, 1_000_000, PRICE) == Decimal("18")
    assert cost(1200, 300, PRICE) == Decimal("0.0081")
    assert cost(1, 0, Price(Decimal("1"), Decimal("1"))) == Decimal("0.000001")
    assert cost(0, 0, PRICE) == Decimal("0")


@pytest.mark.parametrize(
    "tokens_in, tokens_out, price",
    [(100, 10, None), (None, 10, PRICE), (100, None, PRICE), (None, None, PRICE)],
)
def test_a_cost_that_cannot_be_known_is_none_and_never_nought(
    tokens_in, tokens_out, price
):
    """No price, or a count the model did not report."""
    assert cost(tokens_in, tokens_out, price) is None


def test_a_price_is_both_halves_or_neither():
    """Half a price would give a cost that looks whole."""
    assert price_of(None, None) is None
    assert price_of("", "") is None
    assert price_of("3", "15.5") == Price(Decimal("3"), Decimal("15.5"))
    assert price_of(0, 0) == Price(Decimal("0"), Decimal("0"))
    with pytest.raises(PriceInvalid, match="both prices"):
        price_of("3", None)
    with pytest.raises(PriceInvalid, match="both prices"):
        price_of("", "15")


@pytest.mark.parametrize("value", ["-1", "abc", "NaN", "Infinity", "100001"])
def test_a_price_that_is_not_a_usable_amount_is_refused(value):
    """Negative, not a number, not finite, or beyond the most allowed."""
    with pytest.raises(PriceInvalid):
        price_of(value, "1")


def test_the_servers_price_is_read_for_the_role_that_names_its_model():
    """A role with its own model has its own price or none: the default's
    price says nothing about a model the default does not name.
    """
    env = {
        "DEFAULT_MODELS_MODEL": "shared",
        "DEFAULT_MODELS_PRICE_INPUT": "1",
        "DEFAULT_MODELS_PRICE_OUTPUT": "2",
        "REASONING_MODEL": "bigger",
    }

    assert server_price(env, "NON_REASONING") == Price(Decimal("1"), Decimal("2"))
    assert server_price(env, "REASONING") is None
    priced = {**env, "REASONING_PRICE_INPUT": "3", "REASONING_PRICE_OUTPUT": "15"}
    assert server_price(priced, "REASONING") == PRICE
    assert server_price({}, "REASONING") is None


def test_a_server_price_that_cannot_be_read_is_an_error_not_no_price():
    """Fail closed: whoever runs the server must not believe spending is
    counted when it is not. The message names the settings.
    """
    with pytest.raises(PriceInvalid, match="REASONING_PRICE_INPUT"):
        server_price(
            {"REASONING_MODEL": "m", "REASONING_PRICE_INPUT": "three"}, "REASONING"
        )
    with pytest.raises(PriceInvalid, match="DEFAULT_MODELS_PRICE_OUTPUT"):
        server_price({"DEFAULT_MODELS_PRICE_OUTPUT": "2"}, "REASONING")


def test_the_currency_is_three_letters_and_dollars_by_default():
    """One for the whole server."""
    assert currency({}) == "USD"
    assert currency({"PRICE_CURRENCY": " eur "}) == "EUR"
    for bad in ("EURO", "E1R", "€"):
        with pytest.raises(PriceInvalid):
            currency({"PRICE_CURRENCY": bad})


def test_a_month_is_the_calendar_month_in_utc():
    """Its first moment and the next month's, across a year's end; and the
    month a moment falls in.
    """
    assert month_bounds("2026-11") == (
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert month_bounds("2026-12")[1] == datetime(2027, 1, 1, tzinfo=UTC)
    assert month_of(datetime(2026, 11, 30, 23, 59, tzinfo=UTC)) == "2026-11"
    for bad in ("2026-13", "2026", "26-11", "2026-1", "month"):
        with pytest.raises(ValueError):
            month_bounds(bad)
