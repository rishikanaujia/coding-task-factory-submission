"""Tests for the agent-to-model mapping and the model connection check."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from task_factory.engine.config import NON_REASONING, REASONING
from task_factory.engine.errors import ConfigError, LLMError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.llm.check import _Ping, check_role
from task_factory.engine.llm.openai_compatible import OpenAICompatibleClient
from task_factory.engine.llm.roles import (
    AGENT_ROLE,
    client_for_agent,
    client_for_role,
)

ENV = {
    "OPENAI_COMPATIBLE_HOSTS": "gateway.example.com",
    "REASONING_ENDPOINT": "https://gateway.example.com/v1",
    "REASONING_MODEL": "big-model",
    "REASONING_API_KEY": "key-one",
    "NON_REASONING_ENDPOINT": "https://gateway.example.com/v1",
    "NON_REASONING_MODEL": "small-model",
    "NON_REASONING_API_KEY": "key-two",
}


def test_the_author_and_solver_use_the_reasoning_model():
    """The work that needs the most capable model (docs/TDD.md, 4.1)."""
    assert AGENT_ROLE["author"] == REASONING
    assert AGENT_ROLE["solver"] == REASONING


def test_the_designer_reviewer_and_fixer_use_the_non_reasoning_model():
    """Lighter work that can use a cheaper model."""
    for agent in ("designer", "reviewer", "environment_fixer"):
        assert AGENT_ROLE[agent] == NON_REASONING


def test_a_client_is_built_from_the_agents_settings():
    """Each agent gets a client pointed at its own model."""
    author = client_for_agent("author", ENV)
    designer = client_for_agent("designer", ENV)

    assert isinstance(author, OpenAICompatibleClient)
    assert author.describe()["model"] == "big-model"
    assert designer.describe()["model"] == "small-model"


def test_a_host_not_listed_as_openai_compatible_is_refused():
    """The protocol is named, not assumed: a mistyped endpoint is caught before
    any request is sent.
    """
    env = {**ENV, "REASONING_ENDPOINT": "https://other.example.com/v1"}

    with pytest.raises(ConfigError, match="other.example.com"):
        client_for_role(REASONING, env)


def test_the_host_comparison_ignores_case():
    """Hostnames are case-insensitive."""
    env = {**ENV, "REASONING_ENDPOINT": "https://Gateway.Example.COM/v1"}

    assert isinstance(client_for_role(REASONING, env), OpenAICompatibleClient)


def test_an_unknown_agent_is_refused():
    """Only the five defined agents exist."""
    with pytest.raises(ConfigError, match="planner"):
        client_for_agent("planner", ENV)


# --- the connection check ----------------------------------------------------


def _factory(llm: FakeLLM):
    def make(role: str, env: Mapping[str, str] | None) -> FakeLLM:
        return llm

    return make


def test_a_working_model_is_reported_ok():
    """One structured request, answered: the role is usable."""
    llm = FakeLLM([_Ping(reply="ok", number=3)])

    result = check_role(REASONING, ENV, make_client=_factory(llm))

    assert result.ok is True
    assert result.error == ""
    assert result.info["provider"] == "fake"
    assert len(llm.requests) == 1


def test_a_model_that_cannot_answer_is_reported_not_raised():
    """The check reports every role, so one failing must not abort the rest."""
    llm = FakeLLM([LLMError("could not reach the model endpoint")])

    result = check_role(REASONING, ENV, make_client=_factory(llm))

    assert result.ok is False
    assert "could not reach" in result.error


def test_missing_settings_are_reported_without_a_request():
    """A role with no settings is a result too, with the variables to set."""
    result = check_role(REASONING, {})

    assert result.ok is False
    assert result.seconds == 0.0
    assert "REASONING_ENDPOINT" in result.error


def test_the_check_request_contains_no_repository_content():
    """It goes to an external endpoint before anything else has been agreed to."""
    llm = FakeLLM([_Ping(reply="ok", number=3)])

    check_role(REASONING, ENV, make_client=_factory(llm))

    system, prompt, _ = llm.requests[0]
    assert len(system) + len(prompt) < 200
