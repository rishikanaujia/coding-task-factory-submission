"""Tests for the scripted model that every other engine test relies on."""

from __future__ import annotations

import pytest

from task_factory.engine.errors import LLMError
from task_factory.engine.llm import FakeLLM, LLMClient
from task_factory.engine.models import StrictLLMOutputModel


class _First(StrictLLMOutputModel):
    text: str


class _Second(StrictLLMOutputModel):
    number: int


def test_answers_are_returned_in_order():
    """The script is consumed front to back, one answer per request."""
    llm = FakeLLM([_First(text="a"), _Second(number=2)])

    assert llm.generate("sys", "one", _First).text == "a"
    assert llm.generate("sys", "two", _Second).number == 2
    assert llm.remaining == 0


def test_asking_for_a_different_schema_than_scripted_is_an_error():
    """If the pipeline's call order drifts from the test's script, the test must
    fail rather than hand back an object of the wrong type.
    """
    llm = FakeLLM([_First(text="a")])

    with pytest.raises(LLMError, match="_Second"):
        llm.generate("sys", "prompt", _Second)


def test_asking_more_times_than_scripted_is_an_error():
    """An unexpected extra model call is a behaviour change worth noticing."""
    llm = FakeLLM([])

    with pytest.raises(LLMError, match="no answers left"):
        llm.generate("sys", "prompt", _First)


def test_a_scripted_error_is_raised_in_its_turn():
    """Lets a test simulate a model failure on a particular request."""
    llm = FakeLLM([LLMError("rate limited"), _First(text="after")])

    with pytest.raises(LLMError, match="rate limited"):
        llm.generate("sys", "one", _First)
    assert llm.generate("sys", "two", _First).text == "after"


def test_requests_are_recorded_for_assertions():
    """Tests check what the pipeline asked, such as repair feedback in a prompt."""
    llm = FakeLLM([_First(text="a")])

    llm.generate("system text", "prompt text", _First)

    assert llm.requests == [("system text", "prompt text", _First)]
    assert llm.describe() == {"provider": "fake", "model": "scripted", "requests": 1}


def test_fake_llm_satisfies_the_client_interface():
    """Stages are typed against LLMClient; the fake must be usable as one."""
    client: LLMClient = FakeLLM([_First(text="a")])

    assert client.generate("sys", "prompt", _First).text == "a"
