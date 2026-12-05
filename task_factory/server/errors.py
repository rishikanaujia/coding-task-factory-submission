"""One error format for every failed request (docs/TDD.md, 6.1).

    {"error": {"code": "...", "message": "...", "reference": "req_..."}}

`reference` identifies the request in the logs, so a user can quote it. An
unexpected failure returns a fixed message: what went wrong is logged, never
sent to the caller, because exception text can contain internals.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

REFERENCE_HEADER = "X-Request-Id"


class ApiError(Exception):
    """A failure the caller is told about, with a stable code."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


def not_found() -> ApiError:
    """The one answer for something that does not exist and for something in a
    workspace the caller does not belong to, so the two cannot be told apart
    (ACC-08).
    """
    return ApiError(404, "not_found", "Not found.")


def not_signed_in() -> ApiError:
    return ApiError(401, "not_signed_in", "Sign in to continue.")


def new_reference() -> str:
    return "req_" + secrets.token_hex(8)


def reference_of(request: Request) -> str:
    return getattr(request.state, "reference", "") or new_reference()


def _body(code: str, message: str, reference: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "reference": reference}}


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    reference = reference_of(request)
    return JSONResponse(
        _body(code, message, reference),
        status_code=status,
        headers={REFERENCE_HEADER: reference, **(headers or {})},
    )


_STATUS_CODES = {
    400: "bad_request",
    401: "not_signed_in",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    429: "too_many_requests",
}


def install(app: FastAPI) -> None:
    """Register the handlers that turn every failure into the error format."""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(request, exc.status, exc.code, exc.message, exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "error")
        message = "Not found." if exc.status_code == 404 else str(exc.detail)
        return error_response(request, exc.status_code, code, message)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Field names only. The rejected values are left out: on the sign-in
        # route they would include the password.
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) for e in exc.errors()})
        message = "Invalid request" + (f": {', '.join(fields)}." if fields else ".")
        return error_response(request, 422, "invalid_request", message)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error, reference %s", reference_of(request))
        return error_response(
            request, 500, "internal_error", "Something went wrong on our side."
        )
