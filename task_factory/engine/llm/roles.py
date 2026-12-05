"""Which model settings each agent uses, and how to build its client.

There are two sets of model settings (docs/TDD.md, section 4.1). The task
author and the solver need the most capable model; the designer, reviewer and
environment fixer do lighter work and can use a cheaper one.
"""

from __future__ import annotations

from collections.abc import Mapping

from task_factory.engine.config import (
    NON_REASONING,
    REASONING,
    openai_compatible_hosts,
    resolve_model_settings,
)
from task_factory.engine.errors import ConfigError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.llm.openai_compatible import OpenAICompatibleClient

DESIGNER = "designer"
AUTHOR = "author"
SOLVER = "solver"
REVIEWER = "reviewer"
ENVIRONMENT_FIXER = "environment_fixer"

AGENT_ROLE: dict[str, str] = {
    DESIGNER: NON_REASONING,
    AUTHOR: REASONING,
    SOLVER: REASONING,
    REVIEWER: NON_REASONING,
    ENVIRONMENT_FIXER: NON_REASONING,
}


def client_for_role(role: str, env: Mapping[str, str] | None = None) -> LLMClient:
    """A client for the `REASONING` or `NON_REASONING` settings.

    The endpoint's host must be listed in `OPENAI_COMPATIBLE_HOSTS`. Naming the
    protocol explicitly, instead of assuming it, means a mistyped endpoint is
    caught here and not as a confusing failure on the first request.
    """
    settings = resolve_model_settings(role, env)
    hosts = openai_compatible_hosts(env)
    if settings.host.lower() not in hosts:
        raise ConfigError(
            f"no model client for host {settings.host!r} ({role}_ENDPOINT). "
            "Add it to OPENAI_COMPATIBLE_HOSTS if it speaks the OpenAI-compatible "
            "API; no other kind of endpoint is supported yet."
        )
    return OpenAICompatibleClient(settings)


def client_for_agent(agent: str, env: Mapping[str, str] | None = None) -> LLMClient:
    """A client for one of the five agents."""
    if agent not in AGENT_ROLE:
        raise ConfigError(
            f"unknown agent {agent!r}; expected one of {sorted(AGENT_ROLE)}"
        )
    return client_for_role(AGENT_ROLE[agent], env)
