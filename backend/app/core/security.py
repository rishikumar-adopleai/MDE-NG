import re
from time import time
from typing import Annotated

from fastapi import Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from pydantic import BaseModel

from app.core.config import settings
from app.security.errors import PublicError, SecurityRejection
from app.security.policy import SAFE_METHODS, csrf_signing_key, enforce_origin
from app.security.roles import AccountRole, WORKSPACE_MODE_HEADER, workspace_modes, workspace_permissions
from app.services.accounts import ACCOUNT_ROLES, SESSION_COOKIE, account_permissions, session_account

ALGORITHM = "HS256"
bearer = HTTPBearer(auto_error=False)


class CurrentUser(BaseModel):
    user_id: str
    display_name: str
    role: AccountRole
    permissions: frozenset[str] = frozenset()
    workspace_modes: tuple[str, ...] = ()


def has_permission(user: CurrentUser, permission: str) -> bool:
    return permission in user.permissions


def validate_origin(request: Request) -> None:
    enforce_origin(request.headers, settings.trusted_origins)


def cookie_security(request: Request) -> bytes:
    if not hasattr(request.state, "csrf_key"):
        request.state.csrf_key = csrf_signing_key(
            request,
            settings.csrf_signing_key,
            settings.auth_allow_ephemeral_csrf,
            settings.auth_allow_dev_docker_http and settings.app_env == "dev",
        )
    return request.state.csrf_key


def _text_claim(claim: object, limit: int = 254) -> bool:
    return (
        isinstance(claim, str)
        and 0 < len(claim) <= limit
        and claim.strip() == claim
        and not re.search(r"[\x00-\x1f\x7f]", claim)
    )


def authenticate_request(request: Request) -> CurrentUser:
    if settings.app_env == "dev":
        cookie_security(request)
        token = request.cookies.get(SESSION_COOKIE)
        account = session_account(token) if token else None
        if account is None:
            raise PublicError(401, "Sign in to continue.")
        permissions = account_permissions(account["id"])
        role = account["role"]
        modes = workspace_modes(role, permissions)
        selected = request.headers.getlist(WORKSPACE_MODE_HEADER)
        if selected:
            if len(selected) != 1 or selected[0] not in modes:
                request.state.audit_verified_identity = CurrentUser(
                    user_id=account["id"], display_name="Workspace user", role=role,
                )
                raise SecurityRejection(403, "workspace_mode_denied", "This workspace mode is not assigned.")
            role = selected[0]
            permissions = workspace_permissions(role, permissions)
        return CurrentUser(user_id=account["id"], display_name="Workspace user",
                           role=role, permissions=permissions, workspace_modes=modes)
    headers = request.headers.getlist("authorization")
    if not headers:
        raise PublicError(status.HTTP_401_UNAUTHORIZED, "Bearer token required.")
    parts = headers[0].split() if len(headers) == 1 else []
    if (
        len(parts) != 2
        or parts[0].casefold() != "bearer"
        or len(parts[1]) > 16_384
        or not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", parts[1])
    ):
        raise SecurityRejection(401, "invalid_jwt_credentials", "Invalid or expired token.")
    try:
        claims = jwt.decode(
            parts[1],
            settings.jwt_secret,
            algorithms=[ALGORITHM],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={
                "require_exp": True,
                "require_sub": True,
                "require_iss": True,
                "require_aud": True,
                "leeway": settings.auth_jwt_clock_skew_seconds,
            },
        )
        exp = claims["exp"]
        skew = settings.auth_jwt_clock_skew_seconds
        now = time()
        if type(exp) is not int or exp <= now - skew:
            raise ValueError
        for name in ("iat", "nbf"):
            if name in claims and (
                type(claims[name]) is not int
                or not 0 <= claims[name] < exp
                or claims[name] > now + skew
            ):
                raise ValueError
        if (
            not _text_claim(claims["sub"])
            or not _text_claim(claims["name"])
            or not isinstance(claims["role"], str)
            or claims["role"] not in ACCOUNT_ROLES
        ):
            raise ValueError
        return CurrentUser(user_id=claims["sub"], display_name=claims["name"], role=claims["role"])
    except (JWTError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise SecurityRejection(401, "invalid_jwt_claims", "Invalid or expired token.") from None


def get_current_user(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)] = None,
) -> CurrentUser:
    user = getattr(request.state, "verified_user", None)
    if user is not None:
        return user
    if settings.app_env == "dev" and request.method not in SAFE_METHODS:
        validate_origin(request)
    return authenticate_request(request)


def require_roles(*roles: str):
    def dependency(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
        if user.role not in roles:
            raise PublicError(
                status.HTTP_403_FORBIDDEN, "This demo role cannot perform that action."
            )
        return user

    return dependency
