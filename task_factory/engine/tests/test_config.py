"""Tests for settings: model triplets with their fallback, and engine settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from task_factory.engine.config import (
    NON_REASONING,
    REASONING,
    EngineSettings,
    openai_compatible_hosts,
    resolve_model_settings,
)
from task_factory.engine.errors import ConfigError

_FULL = {
    "REASONING_ENDPOINT": "https://gateway.example.com/v1",
    "REASONING_MODEL": "big-model",
    "REASONING_API_KEY": "key-reasoning",
}


def test_model_settings_are_read_from_the_role_triplet():
    """The plain case: all three fields set for the role."""
    settings = resolve_model_settings(REASONING, _FULL)

    assert settings.endpoint == "https://gateway.example.com/v1"
    assert settings.model == "big-model"
    assert settings.api_key == "key-reasoning"
    assert settings.host == "gateway.example.com"


def test_unset_fields_fall_back_to_the_default_triplet():
    """One DEFAULT_MODELS_ triplet can supply a role that sets nothing itself."""
    env = {
        "DEFAULT_MODELS_ENDPOINT": "https://default.example.com/v1",
        "DEFAULT_MODELS_MODEL": "default-model",
        "DEFAULT_MODELS_API_KEY": "key-default",
    }

    settings = resolve_model_settings(NON_REASONING, env)

    assert settings.endpoint == "https://default.example.com/v1"
    assert settings.model == "default-model"
    assert settings.api_key == "key-default"


def test_a_role_field_overrides_the_default_field_by_field():
    """Fallback is per field: a role may override only the model, say."""
    env = {
        "DEFAULT_MODELS_ENDPOINT": "https://default.example.com/v1",
        "DEFAULT_MODELS_MODEL": "default-model",
        "DEFAULT_MODELS_API_KEY": "key-default",
        "REASONING_MODEL": "big-model",
    }

    settings = resolve_model_settings(REASONING, env)

    assert settings.model == "big-model"
    assert settings.endpoint == "https://default.example.com/v1"


def test_an_empty_role_field_counts_as_unset():
    """`REASONING_MODEL=` in a .env file must fall back, not become an empty model."""
    env = {**_FULL, "REASONING_MODEL": "  ", "DEFAULT_MODELS_MODEL": "default-model"}

    assert resolve_model_settings(REASONING, env).model == "default-model"


def test_missing_settings_raise_an_error_naming_the_variables():
    """There is no built-in endpoint, model or key; the error says what to set."""
    with pytest.raises(ConfigError) as excinfo:
        resolve_model_settings(REASONING, {"REASONING_MODEL": "big-model"})

    message = str(excinfo.value)
    assert "REASONING_ENDPOINT" in message
    assert "REASONING_API_KEY" in message
    assert "DEFAULT_MODELS_ENDPOINT" in message
    assert "REASONING_MODEL" not in message


def test_an_unknown_role_is_rejected():
    """Only the two defined roles exist."""
    with pytest.raises(ConfigError):
        resolve_model_settings("EMBED", _FULL)


def test_the_api_key_never_appears_in_repr_or_describe():
    """A settings object can end up in a log line or a report; the key must not."""
    settings = resolve_model_settings(REASONING, _FULL)

    assert "key-reasoning" not in repr(settings)
    assert "key-reasoning" not in str(settings.describe())
    assert settings.describe() == {
        "role": "REASONING",
        "endpoint": "https://gateway.example.com/v1",
        "model": "big-model",
    }


def test_openai_compatible_hosts_are_split_trimmed_and_lowercased():
    """The list is typed by hand, so tolerate spaces, case and a trailing comma."""
    env = {"OPENAI_COMPATIBLE_HOSTS": " Gateway.Example.com, other.example.com ,"}

    assert openai_compatible_hosts(env) == {"gateway.example.com", "other.example.com"}


def test_openai_compatible_hosts_default_to_none():
    """Unset means no host is treated as OpenAI-compatible."""
    assert openai_compatible_hosts({}) == frozenset()


def test_engine_settings_defaults_match_the_requirements():
    """The defaults are the values docs/SRS.md states: ENG-05, -11, -22, -26."""
    settings = EngineSettings()

    assert settings.baseline_runs == 2
    assert settings.validation_runs == 2
    assert settings.max_repairs == 2
    assert settings.duplicate_threshold == 0.6
    assert settings.install_cmd is None


def test_engine_settings_are_overridden_from_the_environment():
    """Each field reads TASK_FACTORY_<NAME>, converted to the field's type."""
    settings = EngineSettings.from_env(
        {
            "TASK_FACTORY_OUT_DIR": "/tmp/out",
            "TASK_FACTORY_MAX_REPAIRS": "0",
            "TASK_FACTORY_DUPLICATE_THRESHOLD": "0.5",
            "TASK_FACTORY_TEST_CMD": "python -m pytest -x",
            "TASK_FACTORY_INSTALL_CMD": "pip install -e .",
        }
    )

    assert settings.out_dir == Path("/tmp/out")
    assert settings.max_repairs == 0
    assert settings.duplicate_threshold == 0.5
    assert settings.test_cmd == "python -m pytest -x"
    assert settings.install_cmd == "pip install -e ."
    # Untouched fields keep their defaults.
    assert settings.baseline_runs == 2


def test_engine_settings_reject_a_value_of_the_wrong_type():
    """A typo in a number must stop the run, not silently use the default."""
    with pytest.raises(ConfigError) as excinfo:
        EngineSettings.from_env({"TASK_FACTORY_MAX_REPAIRS": "two"})

    assert "TASK_FACTORY_MAX_REPAIRS" in str(excinfo.value)
