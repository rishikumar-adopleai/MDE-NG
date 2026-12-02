from http import HTTPStatus

from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from typing import LiteralString

from fastapi import HTTPException as FastAPIHTTPException
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.security.privacy import redact_text


class PublicError(FastAPIHTTPException):
    """An audited message safe to return to the authenticated or public caller."""

    def __init__(self, status_code: int, detail: LiteralString):
        super().__init__(status_code, detail)


class SecurityRejection(FastAPIHTTPException):
    def __init__(self, status_code: int, reason: str, detail: str, headers=None):
        super().__init__(status_code, detail, headers)
        self.reason = reason


_DEFAULT_DETAILS = {
    400: "The request could not be read.",
    401: "Sign in to continue.",
    403: "This request is not permitted.",
    409: "The request conflicts with the current record. Refresh and try again.",
    413: "The request is too large.",
    422: "The request could not be completed. Check the selected records and try again.",
    429: "Too many requests. Wait and try again.",
    500: "An unexpected server error occurred.",
    503: "The service is temporarily unavailable.",
}
_VALIDATION_MESSAGES = {
    "missing": "Required value is missing.",
    "json_invalid": "Invalid JSON.",
    "string_too_long": "Text is too long.",
    "string_too_short": "Text is too short.",
    "uuid_parsing": "Invalid identifier.",
}


async def http_error(request: Request, exc: HTTPException) -> Response:
    if isinstance(exc, SecurityRejection):
        request.state.security_reason = exc.reason
    if isinstance(exc, (PublicError, SecurityRejection)) and exc.status_code != 500:
        detail = redact_text(exc.detail)
    else:
        status = HTTPStatus._value2member_map_.get(exc.status_code)
        detail = _DEFAULT_DETAILS.get(
            exc.status_code, status.phrase if status else "Request failed."
        )
    headers = {
        key: value
        for key, value in (exc.headers or {}).items()
        if key.lower() in {"allow", "retry-after", "www-authenticate"}
    }
    if exc.status_code in (204, 304) or exc.status_code < 200:
        return Response(status_code=exc.status_code, headers=headers)
    return JSONResponse({"detail": detail}, exc.status_code, headers=headers)


async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    request.state.security_reason = "invalid_request_fields"
    if request.scope.get("path", "").rstrip("/") in {"/api/auth/login", "/api/auth/signup"}:
        return JSONResponse({"detail": "Check your email and password and try again."}, 422)
    errors = []
    for error in exc.errors():
        kind = error.get("type", "")
        location = (error.get("loc") or ("body",))[0]
        if location not in {"body", "query", "path", "header", "cookie"}:
            location = "body"
        errors.append(
            {
                "type": kind if kind in _VALIDATION_MESSAGES else "invalid_value",
                "loc": [location],
                "msg": _VALIDATION_MESSAGES.get(kind, "Invalid request value."),
            }
        )
    return JSONResponse({"detail": errors}, 422)


async def database_error(request: Request, exc: SQLAlchemyError) -> Response:
    from app.core.database import transient_transaction_conflict

    sqlstate = getattr(exc.orig, "sqlstate", None) if isinstance(exc, DBAPIError) else None
    conflict = isinstance(exc, IntegrityError) or transient_transaction_conflict(exc) or sqlstate == "55P03"
    if conflict:
        request.state.security_reason = "database_transaction_conflict"
        return JSONResponse({"detail": "The operation conflicts with a current record. Refresh and retry."}, 409)
    request.state.security_reason = "database_unavailable"
    return JSONResponse({"detail": "Database service is temporarily unavailable."}, 503)
