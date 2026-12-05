"""Tests for the OpenAI-compatible client, against a scripted stand-in for the
SDK client. No request leaves the machine.

One opt-in test at the end talks to the real endpoint in `.env`: set
TASK_FACTORY_LIVE_TESTS=1 to run it.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

import httpx2
import openai
import pytest

from task_factory.engine.config import REASONING, ModelSettings
from task_factory.engine.errors import ConfigError, LLMError
from task_factory.engine.llm.openai_compatible import (
    JSON_SCHEMA,
    TOOL,
    TOOL_AUTO,
    OpenAICompatibleClient,
    strict_json_schema,
)
from task_factory.engine.models import Implementation, StrictLLMOutputModel, TaskSpec

SETTINGS = ModelSettings(
    role=REASONING,
    endpoint="https://gateway.example.com/v1",
    model="test-model",
    api_key="secret-key",
)


class Answer(StrictLLMOutputModel):
    title: str
    count: int


# --- a scripted stand-in for the SDK client ----------------------------------


def _text(content: str, finish: str = "stop") -> SimpleNamespace:
    """A response whose answer is in the message content."""
    message = SimpleNamespace(content=content, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


def _call(arguments: str) -> SimpleNamespace:
    """A response whose answer is in a function call's arguments."""
    call = SimpleNamespace(function=SimpleNamespace(name="answer", arguments=arguments))
    message = SimpleNamespace(content=None, tool_calls=[call])
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="tool_calls")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


def _status_error(cls: type[openai.APIStatusError], status: int) -> Exception:
    request = httpx2.Request("POST", "https://gateway.example.com/v1/chat/completions")
    return cls(
        "simulated", response=httpx2.Response(status, request=request), body=None
    )


def _connection_error() -> Exception:
    request = httpx2.Request("POST", "https://gateway.example.com/v1/chat/completions")
    return openai.APIConnectionError(request=request)


class Scripted:
    """Stands in for `openai.OpenAI`: returns or raises scripted items in order
    and records the keyword arguments of every request.
    """

    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)
        self.calls: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self._items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _client(items: list[Any]) -> tuple[OpenAICompatibleClient, Scripted]:
    scripted = Scripted(items)
    return OpenAICompatibleClient(SETTINGS, client=scripted), scripted


# --- the plain case ----------------------------------------------------------


def test_a_valid_answer_is_returned_as_the_schema():
    """One request, a JSON-schema response format, a validated instance back."""
    client, scripted = _client([_text('{"title": "demo", "count": 3}')])

    answer = client.generate("system text", "prompt text", Answer)

    assert answer == Answer(title="demo", count=3)
    (call,) = scripted.calls
    assert call["model"] == "test-model"
    assert call["messages"] == [
        {"role": "system", "content": "system text"},
        {"role": "user", "content": "prompt text"},
    ]
    assert call["response_format"]["type"] == "json_schema"
    assert call["response_format"]["json_schema"]["strict"] is True
    assert "tools" not in call


def test_usage_is_counted_and_the_key_never_appears_in_describe():
    """`describe` goes into run reports, so it must never carry the key."""
    client, _ = _client([_text('{"title": "a", "count": 1}')] * 2)
    client.generate("s", "p", Answer)
    client.generate("s", "p", Answer)

    info = client.describe()

    assert info["requests"] == 2
    assert info["input_tokens"] == 20
    assert info["output_tokens"] == 10
    assert info["model"] == "test-model"
    assert info["structured_output"] == JSON_SCHEMA
    assert "secret-key" not in json.dumps(info)


def test_a_stray_provider_key_in_the_answer_is_tolerated():
    """Leaked tool-calling metadata must not fail an otherwise good answer."""
    client, scripted = _client(
        [_text('{"title": "demo", "count": 3, "$FUNCTION_NAME": "answer"}')]
    )

    assert client.generate("s", "p", Answer).count == 3
    assert len(scripted.calls) == 1


# --- moving along the chain of methods ----------------------------------------


def _forced(call: dict[str, Any]) -> bool:
    return call.get("tool_choice") == {
        "type": "function",
        "function": {"name": "answer"},
    }


def test_a_rejected_request_moves_to_the_next_method_and_stays_there():
    """Some gateways answer 400 to a JSON-schema response format. The client
    tries a forced function call, and from then on uses it straight away, so
    only the first request pays for finding out.
    """
    client, scripted = _client(
        [
            _status_error(openai.BadRequestError, 400),
            _call('{"title": "demo", "count": 3}'),
            _call('{"title": "again", "count": 4}'),
        ]
    )

    first = client.generate("s", "p", Answer)
    second = client.generate("s", "p", Answer)

    assert (first.title, second.title) == ("demo", "again")
    assert client.method == TOOL
    assert len(scripted.calls) == 3
    assert "response_format" in scripted.calls[0]
    for call in scripted.calls[1:]:
        assert "response_format" not in call
        assert call["tools"][0]["function"]["name"] == "answer"
        assert _forced(call)


def test_models_that_refuse_a_forced_call_get_an_unforced_one():
    """Seen on the development gateway: its newer models reject both the
    response format and a forced call with a 400. The third method leaves the
    call unforced and asks for it in the prompt.
    """
    client, scripted = _client(
        [
            _status_error(openai.BadRequestError, 400),
            _status_error(openai.BadRequestError, 400),
            _call('{"title": "demo", "count": 3}'),
        ]
    )

    answer = client.generate("s", "the prompt", Answer)

    assert answer.count == 3
    assert client.method == TOOL_AUTO
    last = scripted.calls[2]
    assert last["tool_choice"] == "auto"
    assert last["messages"][-1]["content"].startswith("the prompt")
    assert (
        "calling the `answer` function exactly once" in last["messages"][-1]["content"]
    )


def test_a_request_rejected_by_every_method_fails_the_task_only():
    """A 400 on all three is about this request (too long, say), so it is an
    LLMError, and the client does not change method on the strength of it.
    """
    client, scripted = _client([_status_error(openai.BadRequestError, 400)] * 3)

    with pytest.raises(LLMError, match="rejected the request"):
        client.generate("s", "p", Answer)
    assert client.method == JSON_SCHEMA
    assert len(scripted.calls) == 3


# --- answers that do not fit -------------------------------------------------


def test_an_unusable_answer_moves_to_the_next_method_with_the_reason():
    """The endpoint is not trusted to enforce the schema. An answer that does
    not fit is evidence this method does not work with this model, so the next
    request uses the next method, and tells the model what was wrong.
    """
    client, scripted = _client(
        [
            _text('{"title": "demo", "count": "three"}'),
            _call('{"title": "demo", "count": 3}'),
        ]
    )

    answer = client.generate("s", "the prompt", Answer)

    assert answer.count == 3
    assert client.method == TOOL
    retry = scripted.calls[1]
    assert _forced(retry)
    content = retry["messages"][-1]["content"]
    assert content.startswith("the prompt")
    assert "A previous answer was rejected" in content
    assert "count" in content
    assert "must be a JSON array" in content


def test_an_invented_field_is_reported_to_the_model():
    """Unknown fields are refused, not dropped, so the model is told about it."""
    client, scripted = _client(
        [
            _text('{"title": "demo", "count": 3, "confidence": "high"}'),
            _call('{"title": "demo", "count": 3}'),
        ]
    )

    client.generate("s", "p", Answer)

    assert "confidence" in scripted.calls[1]["messages"][-1]["content"]


def test_a_missing_function_call_is_an_unusable_answer():
    """Asked for a function call, the model replied in prose. That is not an
    answer; the next method is tried.
    """
    client, scripted = _client(
        [
            _status_error(openai.BadRequestError, 400),
            _text("Here is what I think..."),
            _call('{"title": "demo", "count": 3}'),
        ]
    )

    answer = client.generate("s", "p", Answer)

    assert answer.count == 3
    assert client.method == TOOL_AUTO
    assert (
        "did not make the function call" in scripted.calls[2]["messages"][-1]["content"]
    )


def test_one_call_can_walk_the_whole_chain_then_gives_up():
    """Three unusable answers, one per method: the task fails, the run goes on,
    and the client is left on the last method.
    """
    client, scripted = _client(
        [_text("not json at all"), _call('{"title": 1}'), _call('{"count": "x"}')]
    )

    with pytest.raises(LLMError, match="did not match the Answer schema after 3"):
        client.generate("s", "p", Answer)
    assert len(scripted.calls) == 3
    assert client.method == TOOL_AUTO


def test_an_answer_cut_off_at_the_token_limit_is_an_error_not_a_partial_result():
    """A truncated answer could parse as valid JSON by accident, or hold half a
    file. It is never used.
    """
    client, _ = _client([_text('{"title": "demo", "cou', finish="length")])

    with pytest.raises(LLMError, match="did not fit"):
        client.generate("s", "p", Answer)


def test_an_empty_answer_is_unusable():
    """No content and no function call: nothing to validate, so try again."""
    client, scripted = _client([_text(""), _call('{"title": "demo", "count": 3}')])

    assert client.generate("s", "p", Answer).count == 3
    assert "empty answer" in scripted.calls[1]["messages"][-1]["content"]


# --- failures of the endpoint ------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.RateLimitError, 429),
        _status_error(openai.InternalServerError, 500),
        _connection_error(),
    ],
)
def test_transient_endpoint_failures_fail_the_task_only(error: Exception):
    """Rate limits, server errors and dropped connections (after the SDK's own
    retries) fail this request. The run continues with the next task.
    """
    client, _ = _client([error])

    with pytest.raises(LLMError):
        client.generate("s", "p", Answer)


def test_a_rejected_key_stops_the_run_and_does_not_leak_the_key():
    """A bad key affects every request, so it is a ConfigError, and the message
    must not contain the key.
    """
    client, _ = _client([_status_error(openai.AuthenticationError, 401)])

    with pytest.raises(ConfigError, match="rejected the API key") as excinfo:
        client.generate("s", "p", Answer)
    assert "secret-key" not in str(excinfo.value)


def test_a_model_the_endpoint_does_not_serve_stops_the_run():
    """A mistyped model name affects every request too."""
    client, _ = _client([_status_error(openai.NotFoundError, 404)])

    with pytest.raises(ConfigError, match="does not serve 'test-model'"):
        client.generate("s", "p", Answer)


# --- the schema sent to the endpoint -----------------------------------------


def _objects(node: Any) -> list[dict[str, Any]]:
    """Every object schema inside `node`, at any depth."""
    found = []
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            found.append(node)
        for value in node.values():
            found += _objects(value)
    elif isinstance(node, list):
        for item in node:
            found += _objects(item)
    return found


@pytest.mark.parametrize("schema", [TaskSpec, Implementation])
def test_every_object_in_a_strict_schema_requires_all_its_properties(schema):
    """Strict structured output needs every property listed as required and
    extras forbidden, at every level. Fields with defaults (an Implementation's
    `edits`, a TaskSpec's `target_definitions`) are the ones Pydantic leaves out.
    """
    objects = _objects(strict_json_schema(schema))

    assert objects
    for obj in objects:
        assert sorted(obj["required"]) == sorted(obj["properties"])
        assert obj["additionalProperties"] is False


def test_a_strict_schema_keeps_descriptions_and_drops_defaults():
    """Descriptions guide the model; defaults mean nothing once a field is required."""
    text = json.dumps(strict_json_schema(TaskSpec))

    assert "Short imperative title" in text
    assert '"default"' not in text


# --- the real endpoint, opt-in -----------------------------------------------


@pytest.mark.skipif(
    os.environ.get("TASK_FACTORY_LIVE_TESTS") != "1",
    reason="set TASK_FACTORY_LIVE_TESTS=1 to send requests to the endpoint in .env",
)
def test_the_configured_endpoint_returns_a_valid_implementation():
    """Sends one small request with the largest real schema, to prove the
    configured endpoint and model can produce it. Costs a few hundred tokens.
    """
    from dotenv import dotenv_values

    from task_factory.engine.llm.roles import client_for_role

    env = {k: v for k, v in dotenv_values(".env").items() if v is not None}
    client = client_for_role(REASONING, env)

    answer = client.generate(
        "You prepare tiny software tasks.",
        "The file calc.py contains exactly:\n\ndef add(a, b):\n    return a + b\n\n"
        "Prepare a task that adds a subtract(a, b) function to calc.py, with one "
        "edit to calc.py and one new test file tests/test_subtract.py.",
        Implementation,
    )

    assert answer.instruction
    assert answer.test_files
    assert answer.edits or answer.new_files
