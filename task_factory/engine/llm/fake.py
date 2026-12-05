"""A scripted model, for tests and offline demonstrations.

It returns pre-set answers in order. It is strict on purpose: asking for a
schema the next answer does not match, or asking once more than was scripted, is
an `LLMError`, so a test that drifts from the pipeline's real call sequence
fails instead of passing by accident.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from task_factory.engine.errors import LLMError
from task_factory.engine.llm.base import T
from task_factory.engine.models import StrictLLMOutputModel


class FakeLLM:
    def __init__(self, answers: Iterable[StrictLLMOutputModel | LLMError]) -> None:
        """`answers` are returned in order. An `LLMError` in the list is raised."""
        self._answers = list(answers)
        # Every request made, so a test can assert on what the pipeline asked.
        self.requests: list[tuple[str, str, type[StrictLLMOutputModel]]] = []

    def generate(self, system: str, prompt: str, schema: type[T]) -> T:
        self.requests.append((system, prompt, schema))
        if not self._answers:
            raise LLMError(
                f"FakeLLM has no answers left (request {len(self.requests)} "
                f"asked for {schema.__name__})"
            )
        answer = self._answers.pop(0)
        if isinstance(answer, LLMError):
            raise answer
        if not isinstance(answer, schema):
            raise LLMError(
                f"FakeLLM was asked for {schema.__name__} but the next scripted "
                f"answer is {type(answer).__name__}"
            )
        return answer

    @property
    def remaining(self) -> int:
        """Scripted answers not yet used. A finished test usually expects 0."""
        return len(self._answers)

    def describe(self) -> dict[str, Any]:
        return {"provider": "fake", "model": "scripted", "requests": len(self.requests)}
