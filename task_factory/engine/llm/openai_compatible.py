"""A model client for OpenAI-compatible endpoints.

Models are reached through a gateway that speaks the OpenAI chat-completions
API, whatever model sits behind it. This client asks for an answer that matches
a schema and returns a validated instance of it.

It does not trust the endpoint to guarantee the shape of the answer. Gateways
differ in what they support and in how faithfully they translate to the model
behind them, so every answer is validated here against the Pydantic schema
(docs/TDD.md, section 4.1).

There are three ways to ask, tried in this order:

1. `json_schema`: a strict JSON-schema response format.
2. `tool`: a single function call the model is forced to make.
3. `tool_auto`: the same function, not forced, with an instruction to call it.

The client moves to the next method, and stays there, when the endpoint rejects
a request (HTTP 400) or when an answer does not fit the schema. Both happen in
practice. Measured against the development gateway on 28 November 2026: it
implements the first two as a forced function call, which its newer models
reject outright, and with which its smallest model returns list fields as
malformed text and stops early. Only the third method worked on every model.

An `LLMError` fails the task that made the request, not the run. Failures that
would affect every request (a rejected key, a model the endpoint does not
serve) raise `ConfigError` instead, so the run stops.
"""

from __future__ import annotations

import logging
from typing import Any

import openai
from pydantic import ValidationError

from task_factory.engine.config import ModelSettings
from task_factory.engine.errors import ConfigError, LLMError
from task_factory.engine.llm.base import T
from task_factory.engine.models import StrictLLMOutputModel

logger = logging.getLogger(__name__)

# Seconds one request may take. Generating a change plus its tests is the
# longest request the engine makes; this is generous for that and still bounds
# a hung connection.
REQUEST_TIMEOUT_S = 600

# Retries the SDK makes for rate limits, server errors and dropped connections
# before the failure reaches this module. Small and fixed: a task that still
# fails is rejected and reported, which is cheaper than waiting indefinitely.
MAX_RETRIES = 2

# The most output one answer may use. An answer holds a requirement, edits and
# test files; whole existing files are never returned (docs/TDD.md, 4.6), so
# this is ample. An answer cut off at the limit is an error, never used.
MAX_OUTPUT_TOKENS = 16_000

JSON_SCHEMA = "json_schema"
TOOL = "tool"
TOOL_AUTO = "tool_auto"

# The ways of asking for a structured answer, in the order they are tried.
METHODS = (JSON_SCHEMA, TOOL, TOOL_AUTO)

# Answers requested for one `generate` call before giving up. One per method, so
# a single call can walk the whole chain when each method's answer is unusable.
ATTEMPTS = len(METHODS)

# Added to the prompt when the function call is not forced. Without it a model
# may answer in prose.
_CALL_THE_FUNCTION = (
    "\n\nReturn your answer by calling the `answer` function exactly once. "
    "Do not reply with plain text."
)


class _Unusable(Exception):
    """An answer came back but cannot be used: wrong shape, or no function call."""


# The name given to the schema in a response format, and to the function in
# tool mode. It has no meaning to the engine; some endpoints require one.
_ANSWER_NAME = "answer"


def strict_json_schema(schema: type[StrictLLMOutputModel]) -> dict[str, Any]:
    """The JSON schema for `schema`, in the form strict structured output needs.

    Strict mode requires every object to list all of its properties as required
    and to forbid others. Pydantic leaves fields with defaults out of
    `required`; here they are added, so the model must state them explicitly
    (an empty list, say) instead of omitting them. Descriptions are kept: they
    are the model's guide to each field.
    """
    result = schema.model_json_schema()

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            # A default is meaningless once the field is required, and some
            # endpoints reject the keyword in strict mode.
            node.pop("default", None)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(result)
    return result


class OpenAICompatibleClient:
    def __init__(
        self,
        settings: ModelSettings,
        *,
        client: Any | None = None,
        max_output_tokens: int = MAX_OUTPUT_TOKENS,
    ) -> None:
        """`client` replaces the SDK client, for tests; it is built from
        `settings` otherwise.
        """
        self.settings = settings
        self.max_output_tokens = max_output_tokens
        self._client = client or openai.OpenAI(
            base_url=settings.endpoint,
            api_key=settings.api_key,
            timeout=REQUEST_TIMEOUT_S,
            max_retries=MAX_RETRIES,
        )
        # Which structured-output method the endpoint accepts. Starts with the
        # JSON-schema response format and moves to a function call, once, if
        # the endpoint rejects it.
        self.method = JSON_SCHEMA
        self._requests = 0
        self._input_tokens = 0
        self._output_tokens = 0

    # --- the interface -------------------------------------------------------

    def generate(self, system: str, prompt: str, schema: type[T]) -> T:
        note = ""
        problem = ""
        for attempt in range(1, ATTEMPTS + 1):
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt + note},
            ]
            try:
                raw = self._ask(messages, schema)
                return schema.model_validate_json(raw)
            except ValidationError as exc:
                problem = _summarise(exc)
            except _Unusable as exc:
                problem = str(exc)
            logger.warning(
                "answer %d for %s (%s) was unusable: %s",
                attempt,
                schema.__name__,
                self.method,
                problem,
            )
            # An unusable answer is evidence this way of asking does not work
            # with this model. Use the next one from now on, if there is one.
            self._advance()
            note = (
                "\n\nA previous answer was rejected because it did not match the "
                f"required schema: {problem}\nGive every field. A field that is a "
                "list must be a JSON array, never text containing one."
            )
        raise LLMError(
            f"the model's answer did not match the {schema.__name__} schema after "
            f"{ATTEMPTS} attempts: {problem}"
        )

    def _advance(self) -> None:
        """Move to the next method, if there is one, and stay on it."""
        index = METHODS.index(self.method)
        if index + 1 < len(METHODS):
            self.method = METHODS[index + 1]

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "openai-compatible",
            **self.settings.describe(),
            "structured_output": self.method,
            "requests": self._requests,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
        }

    # --- one request ---------------------------------------------------------

    def _ask(self, messages: list[dict[str, Any]], schema: type[T]) -> str:
        """Send one request and return the raw JSON text of the answer.

        Starts with the current method. If the endpoint rejects the request
        (HTTP 400), tries each later method in turn, and keeps the first that
        is accepted, so only this one request pays for finding out. If every
        remaining method is rejected the request itself is at fault (too long,
        say): that fails the task, and the method is left as it was.
        """
        last: openai.BadRequestError | None = None
        for method in METHODS[METHODS.index(self.method) :]:
            try:
                answer = self._send(messages, schema, method)
            except openai.BadRequestError as exc:
                logger.warning("endpoint rejected a %s request: %s", method, exc)
                last = exc
                continue
            except _Unusable:
                # The endpoint accepted this method; it is the answer that was
                # no good. Remember the method, so the caller advances from it
                # and not from one the endpoint had already rejected.
                self.method = method
                raise
            self.method = method
            return answer
        raise LLMError(f"the model endpoint rejected the request: {last}") from last

    def _send(
        self, messages: list[dict[str, Any]], schema: type[T], method: str
    ) -> str:
        json_schema = strict_json_schema(schema)
        kwargs: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "max_tokens": self.max_output_tokens,
        }
        tool = {
            "type": "function",
            "function": {
                "name": _ANSWER_NAME,
                "description": f"Return the {schema.__name__}.",
                "parameters": json_schema,
            },
        }
        if method == JSON_SCHEMA:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": _ANSWER_NAME,
                    "schema": json_schema,
                    "strict": True,
                },
            }
        elif method == TOOL:
            kwargs["tools"] = [tool]
            # Forcing the call guarantees an answer in this shape, where the
            # model allows it. Some newer models reject a forced call.
            kwargs["tool_choice"] = {
                "type": "function",
                "function": {"name": _ANSWER_NAME},
            }
        else:
            kwargs["tools"] = [tool]
            kwargs["tool_choice"] = "auto"
            last = dict(messages[-1])
            last["content"] = f"{last['content']}{_CALL_THE_FUNCTION}"
            kwargs["messages"] = [*messages[:-1], last]

        try:
            response = self._client.chat.completions.create(**kwargs)
        # A BadRequestError is deliberately not caught here: `_ask` decides
        # whether it means "try the next method" or "this request is unusable".
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise ConfigError(
                f"the model endpoint for {self.settings.role} rejected the API key: "
                f"{exc}"
            ) from exc
        except openai.NotFoundError as exc:
            raise ConfigError(
                f"the model endpoint for {self.settings.role} does not serve "
                f"{self.settings.model!r}: {exc}"
            ) from exc
        except openai.RateLimitError as exc:
            raise LLMError(f"rate limited after {MAX_RETRIES} retries: {exc}") from exc
        except openai.APIConnectionError as exc:
            # Includes timeouts.
            raise LLMError(f"could not reach the model endpoint: {exc}") from exc
        except openai.InternalServerError as exc:
            raise LLMError(
                f"model endpoint error after {MAX_RETRIES} retries: {exc}"
            ) from exc

        self._requests += 1
        usage = getattr(response, "usage", None)
        if usage is not None:
            self._input_tokens += getattr(usage, "prompt_tokens", 0) or 0
            self._output_tokens += getattr(usage, "completion_tokens", 0) or 0

        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise LLMError(
                f"the answer did not fit in {self.max_output_tokens} output tokens"
            )

        message = choice.message
        if method == JSON_SCHEMA:
            if not message.content:
                raise _Unusable("the model returned an empty answer")
            return message.content
        calls = getattr(message, "tool_calls", None) or []
        if not calls:
            raise _Unusable("the model did not make the function call it was asked for")
        return calls[0].function.arguments or ""


def _summarise(exc: ValidationError) -> str:
    """A short, readable account of what was wrong with an answer.

    Kept compact because it goes back to the model, and into the `LLMError`
    a person may read. Input values are left out: they can be large.
    """
    if exc.errors() and exc.errors()[0]["type"] == "json_invalid":
        return f"not valid JSON: {exc.errors()[0]['msg']}"
    lines = []
    for error in exc.errors()[:10]:
        where = ".".join(str(part) for part in error["loc"]) or "(top level)"
        lines.append(f"{where}: {error['msg']}")
    if len(exc.errors()) > 10:
        lines.append(f"and {len(exc.errors()) - 10} more")
    return "; ".join(lines)
