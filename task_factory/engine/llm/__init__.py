"""Model clients. The pipeline depends only on the `LLMClient` interface."""

from task_factory.engine.llm.base import LLMClient
from task_factory.engine.llm.fake import FakeLLM

__all__ = ["FakeLLM", "LLMClient"]
