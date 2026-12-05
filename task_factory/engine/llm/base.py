"""The interface every model client implements.

Stages depend on this, never on a concrete client, so the provider is a setting
and tests can substitute a scripted model.
"""

from __future__ import annotations

from typing import Any, Protocol, TypeVar

from task_factory.engine.models import StrictLLMOutputModel

T = TypeVar("T", bound=StrictLLMOutputModel)


class LLMClient(Protocol):
    def generate(self, system: str, prompt: str, schema: type[T]) -> T:
        """Return the model's answer as a validated instance of `schema`.

        Raises `LLMError` when no usable answer could be obtained. An
        implementation must validate the answer itself and never return
        something that merely looks like `schema`.
        """
        ...

    def describe(self) -> dict[str, Any]:
        """Provider, model, settings and usage so far, for reports. Never a key."""
        ...
