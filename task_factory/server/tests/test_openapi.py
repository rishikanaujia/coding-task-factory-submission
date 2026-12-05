"""The committed OpenAPI description must match the API."""

from __future__ import annotations

from pathlib import Path

from task_factory.server.openapi import openapi_document, render

COMMITTED = Path(__file__).resolve().parents[3] / "frontend" / "openapi.json"


def test_the_committed_description_is_up_to_date():
    """The frontend's types are generated from this file. If a route or a
    response changed without `make openapi`, the frontend would be compiled
    against a contract the API no longer honours.
    """
    assert COMMITTED.read_text(encoding="utf-8") == render(), (
        "frontend/openapi.json is out of date; run `make openapi`"
    )


def test_every_route_is_under_the_versioned_prefix():
    """Nothing is served outside /api/v1, which is what the proxy forwards."""
    paths = openapi_document()["paths"]

    assert paths
    assert all(path.startswith("/api/v1/") for path in paths)
