import pytest

import click
from click.types import Tuple


def test_default_not_multiple():
    t = Tuple([int, str])
    assert t.multiple is False
    assert t.convert(("1", "a"), None, None) == (1, "a")


def test_default_wrong_length_fails():
    with pytest.raises(click.BadParameter):
        Tuple([int, str]).convert([("1", "a")], None, None) if False else Tuple(
            [int, str]
        ).convert(("1",), None, None)


def test_multiple_converts_each():
    t = Tuple([int, str], multiple=True)
    assert t.multiple is True
    rv = t.convert([("1", "a"), ("2", "b")], None, None)
    assert rv == ((1, "a"), (2, "b"))


def test_multiple_positional():
    assert Tuple([int], True).multiple is True


def test_multiple_empty():
    assert Tuple([int, str], multiple=True).convert([], None, None) == ()


def test_multiple_bad_length():
    t = Tuple([int, str], multiple=True)
    with pytest.raises(click.BadParameter):
        t.convert([("1", "a"), ("2",)], None, None)


def test_multiple_bad_item():
    t = Tuple([int, str], multiple=True)
    with pytest.raises(click.BadParameter):
        t.convert([("x", "a")], None, None)


def test_arity_and_info_unchanged():
    t = Tuple([int, str], multiple=True)
    assert t.arity == 2
    assert set(t.to_info_dict()) == set(Tuple([int, str]).to_info_dict())
