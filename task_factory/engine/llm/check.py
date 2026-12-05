"""Check that the configured models are usable, with one tiny request per role.

Run before generating anything, so a wrong key, a model the endpoint does not
serve, or an endpoint that cannot produce structured output is found in a
second and not halfway through a run (ENG-42). The request contains no
repository content.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from task_factory.engine.config import ROLES
from task_factory.engine.errors import EngineError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.llm.roles import client_for_role
from task_factory.engine.models import StrictLLMOutputModel

_SYSTEM = "You are a connection check."
_PROMPT = (
    'Reply with the word "ok" in the reply field and the number 3 in the number field.'
)


class _Ping(StrictLLMOutputModel):
    reply: str
    number: int


@dataclass(frozen=True)
class ModelCheck:
    role: str
    ok: bool
    # Seconds the request took; 0 when no request could be made.
    seconds: float
    # Provider, endpoint, model and structured-output method. Never a key.
    info: dict[str, Any]
    # What went wrong, when `ok` is false.
    error: str = ""


def check_role(
    role: str,
    env: Mapping[str, str] | None = None,
    make_client: Callable[[str, Mapping[str, str] | None], LLMClient] = client_for_role,
) -> ModelCheck:
    """Send one structured request for `role` and report whether it worked.

    Never raises for an expected failure: the point is to report every role,
    including the ones that are misconfigured.
    """
    started = time.monotonic()
    try:
        client = make_client(role, env)
    except EngineError as exc:
        return ModelCheck(role=role, ok=False, seconds=0.0, info={}, error=str(exc))
    try:
        client.generate(_SYSTEM, _PROMPT, _Ping)
    except EngineError as exc:
        return ModelCheck(
            role=role,
            ok=False,
            seconds=round(time.monotonic() - started, 2),
            info=client.describe(),
            error=str(exc),
        )
    return ModelCheck(
        role=role,
        ok=True,
        seconds=round(time.monotonic() - started, 2),
        info=client.describe(),
    )


def check_models(env: Mapping[str, str] | None = None) -> list[ModelCheck]:
    """Check every role, in a fixed order."""
    return [check_role(role, env) for role in ROLES]
