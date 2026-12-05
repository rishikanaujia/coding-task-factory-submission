"""Settings, read from the environment.

Everything specific to one repository or one deployment is a setting here, never
a constant somewhere else. Two groups:

- `ModelSettings`: where to reach a model, per role. See docs/TDD.md, 4.1.
- `EngineSettings`: how the pipeline behaves.

Loading a `.env` file is the command line's job, not this module's: the engine
reads only the process environment, so it behaves the same under a test, a
worker or a shell.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlparse

from task_factory.engine.errors import ConfigError

# The two roles a model can play. The task author and the solver need the most
# capable model; the designer, reviewer and environment fixer do lighter work.
REASONING = "REASONING"
NON_REASONING = "NON_REASONING"
ROLES = (REASONING, NON_REASONING)

_MODEL_FIELDS = ("ENDPOINT", "MODEL", "API_KEY")


@dataclass(frozen=True)
class ModelSettings:
    """Where to reach the model for one role."""

    role: str
    endpoint: str
    model: str
    # Never shown: excluded from repr so it cannot end up in a log or a traceback.
    api_key: str = field(repr=False)

    @property
    def host(self) -> str:
        return urlparse(self.endpoint).hostname or ""

    def describe(self) -> dict[str, str]:
        """What may be written into a report: everything except the key."""
        return {"role": self.role, "endpoint": self.endpoint, "model": self.model}


def resolve_model_settings(
    role: str, env: Mapping[str, str] | None = None
) -> ModelSettings:
    """Read `<ROLE>_ENDPOINT`, `<ROLE>_MODEL` and `<ROLE>_API_KEY`.

    A field left unset or empty falls back to the matching `DEFAULT_MODELS_`
    value, so one default triplet can supply every role. A field missing from
    both is an error naming the variables to set: there is no built-in endpoint,
    model or key.
    """
    if role not in ROLES:
        raise ConfigError(f"unknown model role {role!r}; expected one of {ROLES}")
    env = os.environ if env is None else env

    values: dict[str, str] = {}
    missing: list[str] = []
    for name in _MODEL_FIELDS:
        # Strip before falling back: a blank or whitespace-only value in a .env
        # file (`REASONING_MODEL=`) means "unset", not "an empty model name".
        own = (env.get(f"{role}_{name}") or "").strip()
        value = own or (env.get(f"DEFAULT_MODELS_{name}") or "").strip()
        if not value:
            missing.append(f"{role}_{name} (or DEFAULT_MODELS_{name})")
        values[name] = value
    if missing:
        raise ConfigError("model settings are incomplete; set " + ", ".join(missing))
    return ModelSettings(
        role=role,
        endpoint=values["ENDPOINT"],
        model=values["MODEL"],
        api_key=values["API_KEY"],
    )


def openai_compatible_hosts(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Hosts listed in `OPENAI_COMPATIBLE_HOSTS` (comma separated, case-insensitive)."""
    env = os.environ if env is None else env
    raw = env.get("OPENAI_COMPATIBLE_HOSTS", "")
    return frozenset(h.strip().lower() for h in raw.split(",") if h.strip())


@dataclass(frozen=True)
class EngineSettings:
    """How the pipeline behaves. Defaults are the values in docs/SRS.md."""

    # Where runs and task packages are written.
    out_dir: Path = Path("runs")
    # Python version of the container a target repository is tested in.
    python_version: str = "3.12"
    test_cmd: str = "python -m pytest"
    # None means "detect from the repository's packaging files" (ENG-02).
    install_cmd: str | None = None
    # Times the untouched repository is tested, to find reliably passing tests
    # (ENG-05). Two is the fewest that can reveal a flaky test.
    baseline_runs: int = 2
    # Times a candidate is tested in the after state (ENG-22).
    validation_runs: int = 2
    # Extra attempts after a validation failure before a task is rejected (ENG-26).
    max_repairs: int = 2
    # Seconds one test run may take before it is killed and counted as a failure.
    test_timeout_s: int = 900
    # Limits on one test container. Generated code runs here, so a runaway test
    # must not be able to exhaust the host. Values are the SRS's proposed
    # defaults (STG-08) and are not yet tuned.
    container_memory: str = "4g"
    container_cpus: float = 2.0
    # Word overlap at or above which a proposal is a duplicate of a kept one (ENG-11).
    duplicate_threshold: float = 0.6
    # A target file up to this many bytes is shown to the task author in full;
    # above it, an outline plus the named definitions (ENG-41). A starting guess
    # that needs tuning against real runs.
    large_file_bytes: int = 60_000
    # The two advisory checks, run only on tasks that passed every hard check.
    # Unlike the six hard checks they may be switched off: blind solve costs
    # two model requests and a run of the whole suite per accepted task, and
    # partial patch one run of the new tests per hunk of the patch.
    blind_solve: bool = True
    partial_patch: bool = True
    # When an accepted task fails partial patch, ask the author once more for
    # tests that cover the untested parts (ENG-58). Kept only if the new
    # candidate passes every hard check and partial patch; otherwise the task
    # stays as it was accepted. Has no effect when partial patch is off.
    repair_untested: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> EngineSettings:
        """Read `TASK_FACTORY_<NAME>` per field; unset fields keep their default."""
        env = os.environ if env is None else env
        defaults = cls()
        values: dict[str, object] = {}
        for f in fields(cls):
            raw = env.get(f"TASK_FACTORY_{f.name.upper()}")
            if raw is None or not raw.strip():
                continue
            default = getattr(defaults, f.name)
            try:
                if isinstance(default, Path):
                    values[f.name] = Path(raw)
                elif isinstance(default, bool):
                    values[f.name] = raw.strip().lower() in ("1", "true", "yes")
                elif isinstance(default, int):
                    values[f.name] = int(raw)
                elif isinstance(default, float):
                    values[f.name] = float(raw)
                else:
                    values[f.name] = raw
            except ValueError as exc:
                raise ConfigError(
                    f"TASK_FACTORY_{f.name.upper()}={raw!r} is not a valid "
                    f"{type(default).__name__}"
                ) from exc
        return cls(**values)  # type: ignore[arg-type]
