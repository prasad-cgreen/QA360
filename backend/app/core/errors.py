"""Uniform API errors. Raw database / SSH exceptions are never sent to clients."""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import request_id_var

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        field: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field = field
        self.retry_after = retry_after


class DataSourceUnavailable(ApiError):
    def __init__(self, message: str = "The customer database is temporarily unavailable. Please retry shortly.") -> None:
        super().__init__(503, "data_source_unavailable", message)


def _body(code: str, message: str, **extra: object) -> dict:
    err: dict[str, object] = {"code": code, "message": message, "request_id": request_id_var.get()}
    err.update({k: v for k, v in extra.items() if v is not None})
    return {"error": err}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return JSONResponse(
            _body(exc.code, exc.message, field=exc.field, retry_after=exc.retry_after),
            status_code=exc.status,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = first.get("loc", ())
        field = str(loc[-1]) if loc else None
        # Do not echo the submitted input back (it may be PII).
        return JSONResponse(
            _body("validation_error", first.get("msg", "Invalid request"), field=field), status_code=422
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {401: "unauthenticated", 403: "forbidden", 404: "not_found", 405: "method_not_allowed"}.get(
            exc.status_code, "http_error"
        )
        msg = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return JSONResponse(_body(code, msg), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("Unhandled error: %s", type(exc).__name__)
        return JSONResponse(
            _body("internal_error", "Something went wrong. The error has been logged."), status_code=500
        )
