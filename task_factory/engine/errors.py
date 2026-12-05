"""Named errors that callers of the engine are expected to handle.

Each one marks a failure with a known cause and a sensible response, as opposed
to a bug. Code that catches them should catch the specific class, never a bare
`Exception`.
"""

from __future__ import annotations


class EngineError(Exception):
    """Base class, so a caller can catch every expected engine failure at once."""


class ConfigError(EngineError):
    """A required setting is missing or unusable. Nothing can run until it is fixed."""


class LLMError(EngineError):
    """The model could not produce a usable answer for one request.

    Fails the task that made the request, not the run.
    """


class RunnerError(EngineError):
    """A test environment could not be built, or produced nothing that can be trusted.

    Stops the run: no later result would mean anything.
    """


class GitError(EngineError):
    """A git command failed: a repository could not be cloned, a commit could not
    be found, or a patch could not be applied.
    """


class UnsafePathError(EngineError):
    """A path does not stay inside the repository it is supposed to be in.

    Paths returned by a model are data to be checked: an absolute path, one that
    climbs out with `..`, or one inside `.git` is refused, never written.
    """


class PackageError(EngineError):
    """A task package could not be written, or was asked for a task that may not
    be packaged (one that did not pass every hard check)."""
