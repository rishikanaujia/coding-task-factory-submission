"""Rules for a Git address typed by a user, and a clone that keeps to them.

The server clones whatever address it is given, so the address is untrusted
input (docs/PLATFORM_SLICES.md, P2). Without these rules a user could make the
server fetch from machines on its own network, read local files, or run a
transport helper.

Used by the API, to refuse an address when it is submitted, and by the worker,
which checks again at the moment of cloning and pins the connection to the
address it checked.

A private repository is cloned with a credential (P2b). The address still
never holds one: the credential is given to the one Git process through its
environment, is sent only to the host it was saved for, and is removed from
anything Git prints.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

MAX_ADDRESS_CHARS = 500

# Seconds a clone may take, and the most it may put on disk. Both guard the
# server against a repository chosen to exhaust it. itsdangerous clones in
# about a second and click in about three; the limits are far above real use.
CLONE_TIMEOUT_S = 300
CLONE_MAX_BYTES = 2 * 1024**3

Resolver = Callable[[str], list[str]]


class AddressRefused(ValueError):
    """The address breaks a rule. The message is safe to show to the user."""


class CloneFailed(Exception):
    """The clone did not complete. The message is safe to show to the user."""


@dataclass(frozen=True)
class GitCredential:
    """An access token for one host, already decrypted, for one clone."""

    # Shown in messages, so the user knows which credential was refused.
    name: str
    host: str
    username: str
    # Kept out of `repr`, so it cannot reach a log line or a traceback by
    # being printed with the rest.
    secret: str = field(repr=False)


# The user name sent when a credential has none. Hosts that take a token as
# the password accept any user name; this one is what GitHub documents.
DEFAULT_USERNAME = "x-access-token"

# Environment variables the credential travels in. Read by the helper below,
# inside the Git process, and by nothing else.
_ENV_USERNAME = "TASK_FACTORY_GIT_USERNAME"
_ENV_PASSWORD = "TASK_FACTORY_GIT_PASSWORD"

# A Git credential helper that answers from the environment. Git calls it only
# when the host asks for credentials, and only for the host being cloned. It
# answers `get` and ignores `store` and `erase`, so nothing is ever written.
# Given to Git as configuration through the environment, so it is in no file
# and not on the command line.
_HELPER = (
    '!f() { test "$1" = get && '
    + r"printf 'username=%s\npassword=%s\n' "
    + f'"${_ENV_USERNAME}" "${_ENV_PASSWORD}"; '
    + "}; f"
)

REMOVED = "[removed]"


def scrub(text: str, credential: GitCredential | None) -> str:
    """`text` with the credential's secret taken out."""
    if credential is None or not credential.secret:
        return text
    return text.replace(credential.secret, REMOVED)


@dataclass(frozen=True)
class CheckedAddress:
    address: str
    host: str
    # The public addresses the host resolved to when it was checked.
    ips: tuple[str, ...]


def resolve_host(host: str) -> list[str]:
    """Every address a host name resolves to."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AddressRefused(f"The host {host} could not be found.") from exc
    return sorted({info[4][0] for info in infos})


def check_address(address: str, resolve: Resolver = resolve_host) -> CheckedAddress:
    """Return the address if it may be cloned, or raise `AddressRefused`.

    Fails closed: anything not positively allowed is refused.
    """
    address = address.strip()
    if not address:
        raise AddressRefused("Enter the repository's Git address.")
    if len(address) > MAX_ADDRESS_CHARS:
        raise AddressRefused("The address is too long.")
    if any(ord(ch) < 32 or ch in " \\\x7f" for ch in address):
        raise AddressRefused("The address contains characters that are not allowed.")

    parts = urlsplit(address)
    if parts.scheme != "https":
        raise AddressRefused(
            "Only https addresses are accepted, for example "
            "https://github.com/owner/repository."
        )
    if parts.username is not None or parts.password is not None:
        raise AddressRefused("The address must not contain a user name or password.")
    host = parts.hostname
    if not host:
        raise AddressRefused("The address has no host name.")
    try:
        port = parts.port
    except ValueError as exc:
        raise AddressRefused("The address has an invalid port.") from exc
    if port not in (None, 443):
        raise AddressRefused("Only the standard https port is accepted.")
    if parts.query or parts.fragment:
        raise AddressRefused("The address must not contain `?` or `#`.")
    if parts.path in ("", "/"):
        raise AddressRefused("The address must include the repository's path.")

    ips = resolve(host)
    if not ips:
        raise AddressRefused(f"The host {host} could not be found.")
    for ip in ips:
        # `is_global` is false for loopback, private, link-local, reserved and
        # the cloud metadata address: everything that is not the public
        # internet. One such address among several is enough to refuse.
        if not ipaddress.ip_address(ip).is_global:
            raise AddressRefused(
                f"The host {host} is not on the public internet, so it cannot be used."
            )
    return CheckedAddress(address=address, host=host, ips=tuple(ips))


def _size_of(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def clone_argv(checked: CheckedAddress, dest: Path) -> list[str]:
    """The `git clone` command for a checked address."""
    return [
        "git",
        # Only https, whatever the repository or its submodules ask for.
        "-c",
        "protocol.allow=never",
        "-c",
        "protocol.https.allow=always",
        # A redirect could lead to a host that was never checked.
        "-c",
        "http.followRedirects=false",
        # Connect to the address that was checked, not to whatever the name
        # resolves to a moment later.
        "-c",
        f"http.curloptResolve={checked.host}:443:{checked.ips[0]}",
        "clone",
        "--quiet",
        "--no-recurse-submodules",
        checked.address,
        str(dest),
    ]


def clone_env(
    checked: CheckedAddress, credential: GitCredential | None
) -> dict[str, str]:
    """The environment of the `git clone` process.

    Built from nothing, not copied from the worker's, so the clone sees none
    of the worker's own settings. Raises `AddressRefused` if the credential is
    for a different host than the address: fail closed, before Git runs.
    """
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/tmp"),
        # Never wait at a prompt: a repository that needs a password fails.
        "GIT_TERMINAL_PROMPT": "0",
        # Ignore configuration that could add credentials or rewrite addresses.
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    if credential is None:
        return env
    if credential.host.lower() != checked.host.lower():
        raise AddressRefused(
            f"The credential {credential.name} is for {credential.host}, not "
            f"{checked.host}, so it was not used."
        )
    env.update(
        {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": _HELPER,
            _ENV_USERNAME: credential.username or DEFAULT_USERNAME,
            _ENV_PASSWORD: credential.secret,
        }
    )
    return env


# Longest one look at a remote may take. It transfers a few lines.
LOOK_TIMEOUT_S = 60
_COMMIT = re.compile(r"^[0-9a-f]{40,64}$")


def is_commit(ref: str | None) -> bool:
    """Whether a ref is written as a full commit, which never changes."""
    return bool(ref and _COMMIT.match(ref.lower()))


def remote_commit(
    address: str,
    ref: str | None,
    credential: GitCredential | None = None,
    resolve: Resolver = resolve_host,
    timeout_s: int = LOOK_TIMEOUT_S,
) -> str:
    """The newest commit of a branch (or a tag) at `address`, asked of the
    host without cloning. No `ref` means the repository's default branch.

    Held to the rules a clone is held to: the address is checked again, only
    https to the address that was checked, no redirect, and a credential
    only to the host it was saved for, through this one process's
    environment. Raises `AddressRefused` or `CloneFailed`; Git's own message
    is included with the credential's secret removed.
    """
    checked = check_address(address, resolve)
    env = clone_env(checked, credential)
    # Names under refs/, so nothing a user wrote is read as an option.
    wanted = (
        [f"refs/heads/{ref}", f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}"]
        if ref
        else ["HEAD"]
    )
    # The options a clone is given, without the clone itself.
    options = clone_argv(checked, Path("unused"))
    argv = [*options[: options.index("clone")], "ls-remote", checked.address, *wanted]
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, env=env
        )
    except subprocess.TimeoutExpired as exc:
        raise CloneFailed(
            f"The host did not answer within {timeout_s} seconds."
        ) from exc
    if proc.returncode != 0:
        lines = scrub(proc.stderr, credential).strip().splitlines()
        said = lines[-1] if lines else "no message from git"
        raise CloneFailed(
            "The repository's branch could not be read. The repository may "
            "not exist, or it may be private and its credential no longer "
            f"work. Git said: {said}"
        )
    found: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        commit, _, name = line.partition("\t")
        if _COMMIT.match(commit) and name:
            found[name] = commit
    for name in wanted:
        if name in found:
            return found[name]
    raise CloneFailed(
        f"The repository has no branch or tag named {ref}."
        if ref
        else "The repository has no default branch."
    )


def safe_clone(
    address: str,
    dest: Path,
    credential: GitCredential | None = None,
    resolve: Resolver = resolve_host,
    timeout_s: int = CLONE_TIMEOUT_S,
    max_bytes: int = CLONE_MAX_BYTES,
) -> None:
    """Clone `address` into `dest`, keeping to the rules above.

    Raises `AddressRefused` if the address is not allowed and `CloneFailed` if
    the clone fails, takes too long or is too large. Git's own message is
    included, with the credential's secret removed from it.
    """
    checked = check_address(address, resolve)
    env = clone_env(checked, credential)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            clone_argv(checked, dest),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise CloneFailed(
            f"Cloning took longer than {timeout_s} seconds and was stopped."
        ) from exc
    if proc.returncode != 0:
        # Git names the destination in some messages. Where the server keeps
        # its working copies is not the user's business.
        output = scrub(proc.stderr, credential).replace(str(dest), "the working folder")
        lines = output.strip().splitlines()
        said = lines[-1] if lines else "no message from git"
        if credential is None:
            raise CloneFailed(
                "The repository could not be cloned. It may not exist, or it "
                "may be private; if it is private, choose a credential for it. "
                f"Git said: {said}"
            )
        # A host answers the same way for a wrong token, a token without
        # access to this repository, and a repository that is not there.
        raise CloneFailed(
            f"The repository could not be cloned with the credential "
            f"{credential.name}. The host refused it, or it cannot read this "
            f"repository, or the repository does not exist. Git said: {said}"
        )
    if _size_of(dest) > max_bytes:
        raise CloneFailed(
            f"The repository is larger than {max_bytes // 1024**3} GB, which is "
            "the limit."
        )
