"""Tests for the git wrappers, against repositories built in a temp folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from task_factory.engine import gitutil
from task_factory.engine.errors import GitError


def test_clone_at_checks_out_the_requested_commit(
    shop_repo: Path, commit_files, tmp_path: Path
):
    """Tasks are pinned to a commit, so a clone must land on exactly that one
    even when the source has moved on.
    """
    first = gitutil.head_commit(shop_repo)
    commit_files(shop_repo, {"src/shop/cart.py": "def total(prices):\n    return 0\n"})

    clone = gitutil.clone_at(shop_repo, tmp_path / "clone", first)

    assert gitutil.head_commit(clone) == first
    assert "sum(prices)" in (clone / "src/shop/cart.py").read_text()


def test_clone_at_without_a_commit_takes_the_head(shop_repo: Path, tmp_path: Path):
    """No commit given means whatever the source currently has checked out."""
    clone = gitutil.clone_at(shop_repo, tmp_path / "clone")

    assert gitutil.head_commit(clone) == gitutil.head_commit(shop_repo)


def test_resolve_commit_turns_a_branch_or_short_hash_into_a_full_hash(shop_repo: Path):
    """The recorded commit is always the full hash, whatever the user typed."""
    full = gitutil.head_commit(shop_repo)

    assert gitutil.resolve_commit(shop_repo, "main") == full
    assert gitutil.resolve_commit(shop_repo, full[:8]) == full
    assert len(full) == 40


def test_resolve_commit_rejects_a_ref_that_does_not_exist(shop_repo: Path):
    """A mistyped branch must stop the run with a clear error, not fall back to
    the head.
    """
    with pytest.raises(GitError, match="no-such-branch"):
        gitutil.resolve_commit(shop_repo, "no-such-branch")


def test_cloning_a_path_that_is_not_a_repository_raises_git_error(tmp_path: Path):
    """Callers catch GitError, so git failures must not surface as anything else."""
    empty = tmp_path / "empty"
    empty.mkdir()

    with pytest.raises(GitError):
        gitutil.clone_at(empty, tmp_path / "clone")


def test_tracked_files_lists_committed_files_only(shop_repo: Path):
    """Untracked files (build output, editor files) are not part of the repository."""
    (shop_repo / "scratch.txt").write_text("not committed")

    files = gitutil.tracked_files(shop_repo)

    assert "src/shop/cart.py" in files
    assert "tests/test_cart.py" in files
    assert "scratch.txt" not in files


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        (
            "https://user:secret@example.com/org/repo.git",
            "https://example.com/org/repo.git",
        ),
        ("https://token@example.com/org/repo", "https://example.com/org/repo"),
        ("https://example.com:8443/org/repo", "https://example.com:8443/org/repo"),
        ("ssh://git@example.com/org/repo", "ssh://git@example.com/org/repo"),
        ("git@example.com:org/repo.git", "git@example.com:org/repo.git"),
        ("../some/local/repo", "../some/local/repo"),
    ],
)
def test_credentials_are_removed_from_repository_addresses(address, expected):
    """Addresses are written into packages and reports, which are shared. A
    token in a clone address must never reach them.
    """
    assert gitutil.strip_credentials(address) == expected


def test_origin_url_is_empty_for_a_repository_with_no_remote(make_repo):
    """A repository created locally has nowhere it was cloned from."""
    assert gitutil.origin_url(make_repo({"a.py": "x = 1\n"})) == ""


def test_origin_url_never_returns_credentials(make_repo):
    """The remote of a private clone often embeds a token."""
    repo = make_repo({"a.py": "x = 1\n"})
    gitutil.git(
        ["remote", "add", "origin", "https://me:secret@example.com/org/repo.git"], repo
    )

    assert gitutil.origin_url(repo) == "https://example.com/org/repo.git"
