"""Rules for a model endpoint typed by a member.

A saved model makes the worker send requests to whatever host its endpoint
names (docs/PLATFORM_SLICES.md, P6c). Without these rules a member could
point it at machines on the server's own network. The same reasoning, and the
same test of what is public, as for a Git address (`git_address.py`).

Used by the API when a model is saved, and by the worker again each time a
model is used.

One thing this cannot do: hold the connection to the address it checked. A
host's address could change between the check and the request. A Git clone is
pinned to the checked address; the model client offers no way to. A
deployment that needs that guarantee restricts where the worker may connect
at the network level.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Collection
from urllib.parse import urlsplit

from task_factory.utils.git_address import AddressRefused, Resolver, resolve_host

MAX_ENDPOINT_CHARS = 500


class EndpointRefused(ValueError):
    """The endpoint breaks a rule. The message is safe to show to the user."""


def allowed_hosts(text: str | None) -> frozenset[str]:
    """Host names from a comma-separated setting, lower-case."""
    return frozenset(h.strip().lower() for h in (text or "").split(",") if h.strip())


def host_of(endpoint: str) -> str:
    """The host an endpoint names, lower-case, or "" if it names none."""
    try:
        return (urlsplit(endpoint.strip()).hostname or "").lower()
    except ValueError:
        return ""


def check_endpoint(
    endpoint: str,
    resolve: Resolver = resolve_host,
    operator_allowed: Collection[str] = (),
) -> str:
    """Return the endpoint if a model may be reached at it, or raise
    `EndpointRefused`.

    Fails closed: anything not positively allowed is refused. An endpoint
    must be `https` on the standard port, with no user name or password, on
    a host that resolves only to public addresses.

    `operator_allowed` holds host names the person running the server has
    allowed although they are not public: a model served inside their own
    network. For those, `http` and any port are accepted too, since such
    servers are commonly reached that way. A member cannot add to this list.
    """
    endpoint = endpoint.strip()
    if not endpoint:
        raise EndpointRefused("Enter the model's endpoint.")
    if len(endpoint) > MAX_ENDPOINT_CHARS:
        raise EndpointRefused("The endpoint is too long.")
    if any(ord(ch) < 32 or ch in " \\\x7f" for ch in endpoint):
        raise EndpointRefused("The endpoint contains characters that are not allowed.")

    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError as exc:
        raise EndpointRefused("The endpoint is not a usable address.") from exc
    host = (parts.hostname or "").lower()
    if not host:
        raise EndpointRefused(
            "The endpoint must be an address such as https://api.example.com/v1."
        )
    if parts.username is not None or parts.password is not None:
        raise EndpointRefused(
            "The endpoint must not contain a user name or password. The key is "
            "entered separately."
        )
    if parts.query or parts.fragment:
        raise EndpointRefused("The endpoint must not contain `?` or `#`.")

    if host in {h.lower() for h in operator_allowed}:
        if parts.scheme not in ("http", "https"):
            raise EndpointRefused("The endpoint must be an http or https address.")
        return endpoint

    if parts.scheme != "https":
        raise EndpointRefused("Only https endpoints are accepted.")
    if port not in (None, 443):
        raise EndpointRefused("Only the standard https port is accepted.")
    try:
        ips = resolve(host)
    except AddressRefused as exc:
        raise EndpointRefused(str(exc)) from exc
    if not ips:
        raise EndpointRefused(f"The host {host} could not be found.")
    for ip in ips:
        # `is_global` is false for loopback, private, link-local, reserved
        # and the cloud metadata address. One such address is enough.
        if not ipaddress.ip_address(ip).is_global:
            raise EndpointRefused(
                f"The host {host} is not on the public internet, so it cannot "
                "be used as a model endpoint."
            )
    return endpoint
