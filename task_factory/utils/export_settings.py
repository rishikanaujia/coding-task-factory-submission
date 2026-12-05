"""A workspace's export settings: what a download contains, in which format
it is offered first, and who may download (docs/PLATFORM_SLICES.md, P16).

The one place that says what the settings are and what they are when a
workspace has set none. Reading a stored record fails closed: one that is
not exactly the expected shape raises `SettingsInvalid`, and is never
patched up, because a download must not follow rules nobody chose.

What is stored is never changed by these settings. Parts are left out when a
download is built (`left_out`, used by `utils/task_package.py` and
`utils/swe_bench.py`; `utils/harbor.py` refuses a download without the
patch).
"""

from __future__ import annotations

from typing import Any

PACKAGES, SWE_BENCH, HARBOR = "packages", "swe-bench", "harbor"
FORMATS = (PACKAGES, SWE_BENCH, HARBOR)

RECOMMENDED: dict[str, Any] = {
    # Which download is offered first. The others stay one click away.
    "default_format": PACKAGES,
    # What a download holds besides the requirement and the new tests,
    # which are always there.
    "include_patch": True,
    "include_evidence": True,
    "include_models": True,
    # Off: an editor may also download a task the checks accepted that
    # nobody has reviewed yet. A task rejected in review is never downloaded.
    "only_approved": True,
    # On: a viewer may download what they can already read on the page.
    "viewers_can_download": False,
}

_SWITCHES = tuple(name for name in RECOMMENDED if name != "default_format")

# What a download can leave out, as its manifest and the audit log name it.
PATCH, EVIDENCE, MODELS = (
    "reference patch",
    "validation evidence",
    "models and settings",
)


class SettingsInvalid(ValueError):
    """A set of export settings is not usable. The message says which."""


def check(values: Any) -> dict[str, Any]:
    """The settings, checked: exactly the expected names, each of the right
    kind. Raises `SettingsInvalid` otherwise.
    """
    if not isinstance(values, dict) or set(values) != set(RECOMMENDED):
        raise SettingsInvalid("the set of export settings is not the expected one")
    if values["default_format"] not in FORMATS:
        raise SettingsInvalid("default_format must be one of " + ", ".join(FORMATS))
    for name in _SWITCHES:
        if not isinstance(values[name], bool):
            raise SettingsInvalid(f"{name} must be on or off")
    return {name: values[name] for name in RECOMMENDED}


def read(stored: Any) -> dict[str, Any]:
    """The settings in force for a workspace: its stored record, checked, or
    the recommended ones if it has stored none. Raises `SettingsInvalid`
    for a record that cannot be used.
    """
    return dict(RECOMMENDED) if stored is None else check(stored)


def left_out(settings: dict[str, Any]) -> list[str]:
    """What a download made under these settings leaves out, in words.

    The evidence goes whenever the patch does: it can show a solver's patch
    and how the reference change was judged, which would give the patch
    away.
    """
    parts = []
    if not settings["include_patch"]:
        parts.append(PATCH)
    if not settings["include_patch"] or not settings["include_evidence"]:
        parts.append(EVIDENCE)
    elif not settings["include_models"]:
        parts.append(MODELS)
    return parts
