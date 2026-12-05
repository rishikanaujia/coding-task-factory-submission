"""Thin wrappers over the git command line.

The engine shells out to git instead of using a library: the commands are few,
their behaviour is exactly what a person reproducing a task would see, and it
avoids a dependency.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from task_factory.engine.errors import GitError


def git(
    args: list[str], cwd: Path, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run `git <args>` in `cwd`. Raises `GitError` on failure unless `check` is off."""
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed in {cwd}:\n{proc.stderr.strip()}")
    return proc


def strip_credentials(address: str) -> str:
    """A repository address with any user name and password removed.

    An address such as `https://user:token@host/org/repo` is a common way to
    clone a private repository. Addresses are written into packages and reports,
    which are meant to be shared, so the secret part must never reach them.
    `ssh://` addresses and the `git@host:path` form are left alone: the user
    name there is part of the address, and neither can carry a password that
    git would use.
    """
    parts = urlsplit(address)
    if parts.scheme in ("", "ssh", "file") or "@" not in parts.netloc:
        return address
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit(parts._replace(netloc=host))


def origin_url(repo: Path) -> str:
    """The address `repo` was cloned from, without credentials. Empty if none."""
    proc = git(["remote", "get-url", "origin"], repo, check=False)
    return strip_credentials(proc.stdout.strip()) if proc.returncode == 0 else ""


def head_commit(repo: Path) -> str:
    """The full hash of the commit checked out in `repo`."""
    return git(["rev-parse", "HEAD"], repo).stdout.strip()


def resolve_commit(repo: Path, ref: str) -> str:
    """The full hash a branch, tag or abbreviated commit refers to.

    Raises `GitError` if `ref` does not name a commit in `repo`.
    """
    return git(["rev-parse", "--verify", f"{ref}^{{commit}}"], repo).stdout.strip()


def clone_at(source: Path | str, dest: Path, commit: str | None = None) -> Path:
    """Clone `source` (a path or an address) into `dest`, at `commit` if given.

    The checkout is detached, so nothing later can move it by accident.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    git(["clone", "--quiet", str(source), str(dest)], dest.parent)
    if commit:
        git(
            [
                "-c",
                "advice.detachedHead=false",
                "checkout",
                "--quiet",
                "--detach",
                commit,
            ],
            dest,
        )
    return dest


def tracked_files(repo: Path) -> list[str]:
    """Repository-relative paths of every file git tracks."""
    return [line for line in git(["ls-files"], repo).stdout.splitlines() if line]


def staged_diff(repo: Path) -> str:
    """Stage everything in the working tree and return the diff against HEAD.

    Staging first is what makes new files appear in the diff.
    """
    git(["add", "--all"], repo)
    return git(["diff", "--cached", "--binary", "--no-color"], repo).stdout


def staged_diff_reversed(repo: Path) -> str:
    """The diff from the staged working tree back to HEAD: the exact reverse of
    `staged_diff`. Call after it, on the same tree.
    """
    return git(["diff", "--cached", "-R", "--binary", "--no-color"], repo).stdout


def apply_patch(repo: Path, patch_file: Path) -> tuple[bool, str]:
    """Apply `patch_file` to the working tree of `repo`.

    Returns (applied, error message). Never raises for a patch that does not
    apply: that is an answer the caller reports, not a fault.
    """
    proc = git(["apply", "--whitespace=nowarn", str(patch_file)], repo, check=False)
    return proc.returncode == 0, proc.stderr.strip()
