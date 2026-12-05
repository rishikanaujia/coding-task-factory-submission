"""Tests for the clone command and its limits. The address rules themselves
are tested through the API in `server/tests/test_repositories.py`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from task_factory.utils import git_address
from task_factory.utils.git_address import (
    AddressRefused,
    CheckedAddress,
    CloneFailed,
    GitCredential,
    check_address,
    clone_argv,
    clone_env,
    safe_clone,
)

PUBLIC = ["140.82.112.3"]


def _resolve(host: str) -> list[str]:
    return {"github.com": PUBLIC, "inside.example.com": ["192.168.1.10"]}.get(host, [])


def test_the_clone_allows_only_https_follows_no_redirect_and_pins_the_address():
    """Each option closes a way around the address check: another protocol
    (asked for by the repository or a submodule), a redirect to an unchecked
    host, and the name resolving to something else a moment later.
    """
    checked = CheckedAddress("https://github.com/acme/shop", "github.com", ("1.2.3.4",))

    argv = clone_argv(checked, Path("/work/shop"))

    assert argv[0] == "git"
    assert "protocol.allow=never" in argv
    assert "protocol.https.allow=always" in argv
    assert "http.followRedirects=false" in argv
    assert "http.curloptResolve=github.com:443:1.2.3.4" in argv
    assert "--no-recurse-submodules" in argv
    assert argv[-2:] == ["https://github.com/acme/shop", "/work/shop"]


def test_an_address_that_is_refused_is_never_handed_to_git(tmp_path, monkeypatch):
    """The worker checks again at the moment of cloning. A host that now
    resolves to a private address stops there.
    """
    ran: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: ran.append(argv))

    with pytest.raises(AddressRefused, match="not on the public internet"):
        safe_clone(
            "https://inside.example.com/team/repo", tmp_path / "x", resolve=_resolve
        )
    assert ran == []


def test_git_runs_without_prompts_and_without_the_machines_git_configuration(
    tmp_path, monkeypatch
):
    """A repository that needs a password must fail, not wait at a prompt, and
    configuration on the worker must not be able to add credentials or
    rewrite the address.
    """
    seen: dict = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        (tmp_path / "x").mkdir()
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)

    safe_clone("https://github.com/acme/shop", tmp_path / "x", resolve=_resolve)

    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert seen["env"]["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert seen["env"]["GIT_CONFIG_NOSYSTEM"] == "1"
    assert seen["timeout"] == git_address.CLONE_TIMEOUT_S
    assert set(seen["env"]) <= {
        "PATH",
        "HOME",
        "GIT_TERMINAL_PROMPT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
    }


def test_a_failed_clone_says_why_in_words_a_user_can_act_on(tmp_path, monkeypatch):
    """Not found and private look the same from outside; the message says
    both, with git's own last line.
    """

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 128, "", "Cloning...\nfatal: repository not found\n"
        )

    monkeypatch.setattr(subprocess, "run", run)

    with pytest.raises(CloneFailed) as failed:
        safe_clone("https://github.com/acme/nope", tmp_path / "x", resolve=_resolve)
    message = str(failed.value)
    assert "may not exist, or it may be private" in message
    assert "choose a credential" in message
    assert "fatal: repository not found" in message


def test_a_clone_that_takes_too_long_or_is_too_large_is_refused(tmp_path, monkeypatch):
    """Both limits protect the server from a repository chosen to exhaust it."""

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(CloneFailed, match="took longer than 5 seconds"):
        safe_clone(
            "https://github.com/a/b", tmp_path / "a", resolve=_resolve, timeout_s=5
        )

    def big(argv, **kwargs):
        (tmp_path / "b").mkdir()
        (tmp_path / "b" / "blob").write_bytes(b"x" * 2048)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", big)
    with pytest.raises(CloneFailed, match="larger than"):
        safe_clone(
            "https://github.com/a/b", tmp_path / "b", resolve=_resolve, max_bytes=1024
        )


def test_a_checked_address_carries_the_addresses_it_resolved_to():
    """So the clone can connect to exactly what was checked."""
    checked = check_address(" https://github.com/acme/shop ", resolve=_resolve)

    assert checked == CheckedAddress(
        "https://github.com/acme/shop", "github.com", ("140.82.112.3",)
    )


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.9",
        "192.168.0.1",
        "169.254.169.254",
        "::1",
        "fc00::1",
        "0.0.0.0",
        "100.64.0.1",
    ],
)
def test_every_kind_of_non_public_address_is_refused(ip: str):
    """Loopback, the three private ranges, link-local (which includes the
    cloud metadata address), their IPv6 forms, unspecified and carrier NAT.
    """
    with pytest.raises(AddressRefused, match="not on the public internet"):
        check_address("https://host.example.com/a/b", lambda host: [ip])


def test_a_failed_clone_does_not_show_where_the_server_keeps_working_copies(
    tmp_path, monkeypatch
):
    """Mirrors a real message: git named the destination folder, and the path
    on the server was shown to the user on the run's page.
    """
    dest = tmp_path / "sandbox" / "run-1" / "shop"

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv,
            128,
            "",
            f"fatal: destination path '{dest}' already exists and is not an "
            "empty directory.\n",
        )

    monkeypatch.setattr(subprocess, "run", run)

    with pytest.raises(CloneFailed) as failed:
        safe_clone("https://github.com/acme/shop", dest, resolve=_resolve)
    message = str(failed.value)
    assert str(tmp_path) not in message
    assert "destination path 'the working folder' already exists" in message


# --- cloning with a credential (P2b) -------------------------------------------

SECRET = "tkn-value-used-only-in-tests"
CREDENTIAL = GitCredential(
    name="Acme read-only", host="github.com", username="", secret=SECRET
)
CHECKED = CheckedAddress("https://github.com/acme/shop", "github.com", tuple(PUBLIC))


def test_the_secret_is_in_the_git_process_environment_and_not_in_the_command(
    tmp_path, monkeypatch
):
    """The command line of a process can be read by others on the machine;
    its environment cannot. The address stays free of credentials too.
    """
    seen: dict = {}

    def run(argv, **kwargs):
        seen.update(kwargs, argv=argv)
        (tmp_path / "x").mkdir()
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)

    safe_clone(
        "https://github.com/acme/shop", tmp_path / "x", CREDENTIAL, resolve=_resolve
    )

    assert SECRET in seen["env"].values()
    assert not any(SECRET in part for part in seen["argv"])
    assert "https://github.com/acme/shop" in seen["argv"]
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "credential.helper"
    # The helper names the variables; it does not contain the secret.
    assert SECRET not in seen["env"]["GIT_CONFIG_VALUE_0"]


def test_git_gets_the_credential_from_the_helper_and_nothing_is_written(tmp_path):
    """Runs real git, with no network: `git credential fill` asks the
    configured helper exactly as a clone does when the host wants a password.
    """
    env = clone_env(CHECKED, CREDENTIAL)
    env["HOME"] = str(tmp_path)

    filled = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
    )
    # What git does after a successful request. The helper must ignore it.
    subprocess.run(
        ["git", "credential", "approve"],
        input=filled.stdout,
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
    )

    assert filled.returncode == 0, filled.stderr
    assert "username=x-access-token" in filled.stdout
    assert f"password={SECRET}" in filled.stdout
    assert list(tmp_path.iterdir()) == []


def test_a_user_name_saved_with_the_credential_is_the_one_sent():
    """Some hosts need the account's user name with a token."""
    named = GitCredential(name="n", host="github.com", username="ada", secret=SECRET)

    assert clone_env(CHECKED, named)["TASK_FACTORY_GIT_USERNAME"] == "ada"


def test_a_credential_for_another_host_is_refused_before_git_runs(
    tmp_path, monkeypatch
):
    """Fail closed: a token is never offered to a host it was not saved for,
    whatever the record says. The host is compared without regard to case.
    """
    other = GitCredential(name="GitLab", host="gitlab.com", username="", secret=SECRET)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("git must not run")
    )

    with pytest.raises(AddressRefused, match="is for gitlab.com, not github.com"):
        safe_clone(
            "https://github.com/acme/shop", tmp_path / "x", other, resolve=_resolve
        )
    upper = GitCredential(name="n", host="GitHub.com", username="", secret=SECRET)
    assert SECRET in clone_env(CHECKED, upper).values()


def test_a_refused_credential_is_named_and_its_secret_is_removed_from_the_output(
    tmp_path, monkeypatch
):
    """A host does not say whether the token was wrong or lacks access, so the
    message says both. Whatever git printed is stored without the secret.
    """

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 128, "", f"fatal: Authentication failed for {SECRET}@github.com\n"
        )

    monkeypatch.setattr(subprocess, "run", run)

    with pytest.raises(CloneFailed) as failed:
        safe_clone(
            "https://github.com/acme/shop", tmp_path / "x", CREDENTIAL, resolve=_resolve
        )
    message = str(failed.value)
    assert "with the credential Acme read-only" in message
    assert "refused it, or it cannot read this repository" in message
    assert SECRET not in message
    assert "[removed]@github.com" in message


def test_a_credential_does_not_show_its_secret_when_printed():
    """So it cannot reach a log line or traceback with the rest of the record."""
    assert SECRET not in repr(CREDENTIAL)


# --- asking a host for a branch's newest commit ------------------------------------

ONE = "1" * 40
TWO = "2" * 40
THREE = "3" * 40


def _answers(monkeypatch, stdout: str = "", code: int = 0, stderr: str = "") -> list:
    """Git, replaced: records how it was run and answers as given."""
    ran: list = []

    def run(argv, **kwargs):
        ran.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", run)
    return ran


def _public(host: str) -> list[str]:
    return ["140.82.112.3"]


def test_a_branch_is_asked_for_without_cloning_and_by_the_rules_of_a_clone(
    monkeypatch,
):
    """`ls-remote`, with the options a clone is given: only https, no
    redirect, the address that was checked. The branch is asked for by its
    full name, so nothing a user wrote can be read as an option.
    """
    ran = _answers(monkeypatch, f"{ONE}\trefs/heads/main\n")

    commit = git_address.remote_commit(
        "https://github.com/pallets/itsdangerous", "main", resolve=_public
    )

    argv, kwargs = ran[0]
    assert commit == ONE
    assert "clone" not in argv
    assert argv[argv.index("ls-remote") :] == [
        "ls-remote",
        "https://github.com/pallets/itsdangerous",
        "refs/heads/main",
        "refs/tags/main^{}",
        "refs/tags/main",
    ]
    assert "protocol.allow=never" in argv and "http.followRedirects=false" in argv
    assert "http.curloptResolve=github.com:443:140.82.112.3" in argv
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert kwargs["timeout"] == git_address.LOOK_TIMEOUT_S


def test_no_branch_named_means_the_default_branch(monkeypatch):
    """Asked for as HEAD."""
    ran = _answers(monkeypatch, f"{TWO}\tHEAD\n")

    commit = git_address.remote_commit(
        "https://github.com/pallets/itsdangerous", None, resolve=_public
    )

    assert commit == TWO
    assert ran[0][0][-1] == "HEAD"


def test_a_branch_comes_before_a_tag_and_a_tag_is_followed_to_its_commit(monkeypatch):
    """An annotated tag names a tag object; the commit it points at is the
    one that changes when the tag is moved.
    """
    both = f"{THREE}\trefs/tags/v1\n{TWO}\trefs/tags/v1^{{}}\n{ONE}\trefs/heads/v1\n"
    _answers(monkeypatch, both)
    assert (
        git_address.remote_commit("https://github.com/a/b", "v1", resolve=_public)
        == ONE
    )

    _answers(monkeypatch, f"{THREE}\trefs/tags/v1\n{TWO}\trefs/tags/v1^{{}}\n")
    assert (
        git_address.remote_commit("https://github.com/a/b", "v1", resolve=_public)
        == TWO
    )


def test_a_branch_that_is_not_there_is_said_to_be_missing(monkeypatch):
    """Git answers with nothing and no error. Not a commit made up."""
    _answers(monkeypatch, "")

    with pytest.raises(CloneFailed, match="no branch or tag named gone"):
        git_address.remote_commit("https://github.com/a/b", "gone", resolve=_public)


def test_a_host_that_refuses_is_reported_without_the_secret(monkeypatch):
    """Git's own last line, with the credential's secret taken out."""
    credential = GitCredential(
        name="Deploy", host="github.com", username="", secret="tok-made-up-123"
    )
    _answers(
        monkeypatch,
        code=128,
        stderr=(
            "remote: bad credentials for tok-made-up-123\n"
            "fatal: Authentication failed\n"
        ),
    )

    with pytest.raises(CloneFailed) as raised:
        git_address.remote_commit(
            "https://github.com/a/b", "main", credential, resolve=_public
        )

    assert "Authentication failed" in str(raised.value)
    assert "tok-made-up-123" not in str(raised.value)


def test_an_address_or_a_credential_that_is_refused_never_reaches_git(monkeypatch):
    """A private address, and a credential saved for another host: both
    refused before Git runs, as for a clone.
    """
    ran = _answers(monkeypatch)
    elsewhere = GitCredential(name="Other", host="gitlab.com", username="", secret="s")

    with pytest.raises(AddressRefused):
        git_address.remote_commit(
            "https://internal.example/a/b", "main", resolve=lambda host: ["10.0.0.5"]
        )
    with pytest.raises(AddressRefused, match="is for gitlab.com"):
        git_address.remote_commit(
            "https://github.com/a/b", "main", elsewhere, resolve=_public
        )
    assert ran == []


def test_a_look_that_takes_too_long_is_stopped(monkeypatch):
    """A host that does not answer does not hold the worker."""

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)

    with pytest.raises(CloneFailed, match="did not answer within"):
        git_address.remote_commit("https://github.com/a/b", "main", resolve=_public)


def test_a_full_commit_is_told_from_a_branch_name():
    """A repository pinned to a commit cannot be watched: it never changes."""
    assert git_address.is_commit(ONE) and git_address.is_commit("A" * 40)
    assert not git_address.is_commit("main")
    assert not git_address.is_commit("abc1234")
    assert not git_address.is_commit(None)
