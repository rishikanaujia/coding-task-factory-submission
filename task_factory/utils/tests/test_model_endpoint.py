"""Tests for the rules a model endpoint must keep."""

from __future__ import annotations

import pytest

from task_factory.utils.git_address import AddressRefused
from task_factory.utils.model_endpoint import (
    EndpointRefused,
    allowed_hosts,
    check_endpoint,
    host_of,
)

HOSTS = {
    "api.example.com": ["93.184.215.14"],
    "internal.example.com": ["10.0.0.5"],
    "mixed.example.com": ["93.184.215.14", "127.0.0.1"],
    "metadata.example.com": ["169.254.169.254"],
    "ollama": ["172.20.0.9"],
}


def _resolve(host: str) -> list[str]:
    return HOSTS.get(host, [])


def test_a_public_https_endpoint_is_accepted_as_typed_without_its_spaces():
    """The usual case, with a path, which most endpoints have."""
    assert (
        check_endpoint("  https://api.example.com/v1 ", _resolve)
        == "https://api.example.com/v1"
    )


@pytest.mark.parametrize(
    "endpoint, reason",
    [
        ("", "Enter the model's endpoint"),
        ("http://api.example.com/v1", "Only https"),
        ("ftp://api.example.com/v1", "Only https"),
        ("file:///etc/passwd", "must be an address"),
        ("api.example.com/v1", "must be an address"),
        ("https://user:pass@api.example.com/v1", "user name or password"),
        ("https://key@api.example.com/v1", "user name or password"),
        ("https://api.example.com:8443/v1", "standard https port"),
        ("https://api.example.com/v1?key=x", "`?` or `#`"),
        ("https://api.example.com/v1#x", "`?` or `#`"),
        ("https://api.example.com/v 1", "characters that are not allowed"),
        ("https://" + "a" * 500 + ".example.com", "too long"),
        ("https://nowhere.example.com/v1", "could not be found"),
    ],
)
def test_every_other_form_is_refused_saying_why(endpoint, reason):
    """Fail closed: only what is positively allowed gets through."""
    with pytest.raises(EndpointRefused, match=reason.replace("?", r"\?")):
        check_endpoint(endpoint, _resolve)


@pytest.mark.parametrize(
    "host",
    ["internal.example.com", "mixed.example.com", "metadata.example.com", "ollama"],
)
def test_a_host_that_is_not_wholly_public_is_refused(host):
    """Private, loopback and the cloud metadata address: the worker must not
    be made to send requests into its own network. One such address among
    several is enough to refuse.
    """
    with pytest.raises(EndpointRefused, match="not on the public internet"):
        check_endpoint(f"https://{host}/v1", _resolve)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1/v1",
        "https://10.1.2.3/v1",
        "https://169.254.169.254/latest",
        "https://[::1]/v1",
        "https://localhost/v1",
    ],
)
def test_a_literal_private_address_is_refused(endpoint):
    """Typed as an address, not a name. The resolver returns an address for
    itself, as the real one does.
    """

    def literal(host: str) -> list[str]:
        return [host] if host[0].isdigit() or ":" in host else ["127.0.0.1"]

    with pytest.raises(EndpointRefused, match="not on the public internet"):
        check_endpoint(endpoint, literal)


def test_an_operator_can_allow_a_host_inside_their_own_network():
    """STG-02's private endpoint. The person running the server names it;
    then http and another port are accepted for it, and it is not resolved.
    Only that host: another private one is still refused.
    """

    def must_not_resolve(host: str) -> list[str]:
        raise AssertionError("an allowed host is not looked up")

    allowed = allowed_hosts(" Ollama , models.internal ")

    assert allowed == {"ollama", "models.internal"}
    assert (
        check_endpoint("http://ollama:11434/v1", must_not_resolve, allowed)
        == "http://ollama:11434/v1"
    )
    assert check_endpoint("https://OLLAMA/v1", must_not_resolve, allowed)
    with pytest.raises(EndpointRefused, match="not on the public internet"):
        check_endpoint("https://internal.example.com/v1", _resolve, allowed)


def test_an_allowed_host_still_keeps_the_other_rules():
    """No credentials in the address and no strange scheme, whoever allowed
    the host.
    """
    allowed = {"ollama"}

    with pytest.raises(EndpointRefused, match="user name or password"):
        check_endpoint("http://user:pass@ollama/v1", _resolve, allowed)
    with pytest.raises(EndpointRefused, match="http or https"):
        check_endpoint("gopher://ollama/v1", _resolve, allowed)


def test_a_host_that_cannot_be_looked_up_is_refused_not_an_error():
    """The resolver's own refusal becomes the endpoint's."""

    def failing(host: str) -> list[str]:
        raise AddressRefused(f"The host {host} could not be found.")

    with pytest.raises(EndpointRefused, match="could not be found"):
        check_endpoint("https://api.example.com/v1", failing)


def test_the_host_of_an_endpoint():
    """Lower-case, and empty for something that names none."""
    assert host_of("https://API.Example.com/v1") == "api.example.com"
    assert host_of("not an address") == ""
    assert allowed_hosts(None) == frozenset()
