import json
import logging
from datetime import UTC, datetime
from ipaddress import ip_address, ip_network
from uuid import uuid4

from fastapi import params
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.security import authenticate_request, cookie_security, validate_origin
from app.security.audit.storage import observe
from app.security.errors import SecurityRejection, http_error
from app.security.policy import SAFE_METHODS, canonical_host, enforce_csrf, is_loopback, opaque_id
from app.security.rate_limiter import RateLimiter
from app.security.request_context import request_id
from app.security.request_limits import BodyStreamStopped, BoundedBody, declared_length
from app.services.accounts import SESSION_COOKIE

PUBLIC_API_PATHS = frozenset(
    {
        "/api/health",
        "/api/runtime",
        "/api/auth/csrf",
        "/api/auth/login",
        "/api/auth/signup",
    }
)
INTAKE_UPLOADS = frozenset(
    {
        "/api/intake/esrs",
        "/api/intake/esrs/inspect",
        "/api/intake/exam-management/esrs",
        "/api/intake/esrs/{esr_id}/documents",
        "/api/intake/esrs/{esr_id}/documents/{document_id}/reinspect",
    }
)
CLINICAL_UPLOADS = frozenset(
    {
        "/api/clinical/{dbq_id}/upload-dbq",
        "/api/clinical/{order_id}/upload-diagnostic",
    }
)
AI_ROUTES = CLINICAL_UPLOADS | {
    "/api/workspace/ai-review",
    "/api/triage/esrs/{esr_id}/prepare",
    "/api/clinical/{dbq_id}/validate-and-draft",
    "/api/qa/reviews/{review_id}/audit",
    "/api/intake/esrs/{esr_id}/document-review",
    "/api/intake/esrs/{esr_id}/documents/{document_id}/retry",
    "/api/intake/esrs",
    "/api/intake/exam-management/esrs",
    "/api/intake/esrs/{esr_id}/documents",
}
EVENTS = {
    400: ("malformed_request", "invalid_request"),
    401: ("authentication_failure", "authentication_required_or_invalid"),
    403: ("authorization_failure", "access_denied"),
    413: ("oversized_request", "body_limit_exceeded"),
    422: ("malformed_request", "invalid_request_fields"),
    429: ("rate_limit_violation", "rate_limit_exceeded"),
    500: ("application_error", "unexpected_exception"),
    503: ("application_error", "service_unavailable"),
}
API_CSP = "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
DOCS_CSP = (
    API_CSP + "; connect-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data: https://fastapi.tiangolo.com; "
    "worker-src 'self' blob:"
)
logger = logging.getLogger("mde_ng.request_security")


class RequestSecurityMiddleware:
    def __init__(
        self, app: ASGIApp, config: Settings, routes: tuple[APIRoute, ...], limiter: RateLimiter
    ):
        self.app = app
        self.config = config
        self.routes = routes
        self.limiter = limiter
        self.proxies = tuple(ip_network(value) for value in config.trusted_proxies)
        self.cors = CORSMiddleware(
            self.dispatch,
            allow_origins=config.trusted_origins,
            allow_credentials=True,
            allow_methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "If-Match",
                "X-CSRF-Token",
                "X-MDE-Workspace",
            ],
            expose_headers=["X-Request-ID", "Retry-After"],
        )

    def _trusted_proxy(self, address: str) -> bool:
        try:
            parsed = ip_address(address)
        except ValueError:
            return False
        return any(parsed in network for network in self.proxies)

    def _transport(self, scope: Scope, headers: Headers) -> str:
        peer = scope.get("client")
        address = peer[0] if peer else "unknown"
        if self._trusted_proxy(address):
            scheme = headers.getlist("x-forwarded-proto")
            if scheme in (["http"], ["https"]):
                scope["scheme"] = scheme[0]
            forwarded = headers.getlist("x-forwarded-for")
            if len(forwarded) == 1 and len(forwarded[0]) <= 1024:
                hops = forwarded[0].split(",")
                if len(hops) <= 16:
                    try:
                        ips = [str(ip_address(hop.strip())) for hop in hops]
                    except ValueError:
                        ips = []
                    address = next(
                        (ip for ip in reversed(ips) if not self._trusted_proxy(ip)), address
                    )
        try:
            client = ip_address(address)
            return str(getattr(client, "ipv4_mapped", None) or client)
        except ValueError:
            return "unknown"

    def _route(self, scope: Scope, path: str) -> APIRoute | None:
        candidates = {**scope, "path": path.removeprefix("/api"), "root_path": ""}
        return next(
            (route for route in self.routes if route.matches(candidates)[0] == Match.FULL), None
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        scope = dict(scope)
        state = scope["state"] = dict(scope.get("state", {}))
        headers = Headers(scope=scope)
        path = scope["path"]
        root = scope.get("root_path", "")
        if root and path.startswith(f"{root}/"):
            path = path[len(root) :]
        is_api = path == "/api" or path.startswith("/api/")
        preflight = (
            scope["method"] == "OPTIONS"
            and "origin" in headers
            and "access-control-request-method" in headers
        )
        route_scope = (
            {**scope, "method": headers["access-control-request-method"]} if preflight else scope
        )
        route = self._route(route_scope, path) if is_api else None
        template = f"/api{route.path}" if route else "unmatched"
        state.update(
            request_id=uuid4().hex,
            security_route=route,
            security_template=template,
            security_is_api=is_api,
        )
        state["security_client"] = self._transport(scope, headers)
        started = False
        host = ""

        async def secured_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                response_headers = MutableHeaders(scope=message)
                response_headers["X-Request-ID"] = state["request_id"]
                response_headers["X-Content-Type-Options"] = "nosniff"
                response_headers["X-Frame-Options"] = "DENY"
                response_headers["Referrer-Policy"] = "no-referrer"
                response_headers["Permissions-Policy"] = (
                    "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
                )
                docs_html = (
                    self.config.app_env == "dev"
                    and self.config.dev_api_docs
                    and path
                    in {
                        "/docs",
                        "/docs/oauth2-redirect",
                        "/redoc",
                    }
                )
                response_headers["Content-Security-Policy"] = DOCS_CSP if docs_html else API_CSP
                if is_api and response_headers.get("Cache-Control") != "private, no-store":
                    response_headers["Cache-Control"] = "no-store"
                if (
                    host
                    and scope.get("scheme") == "https"
                    and self.config.hsts_max_age
                    and not is_loopback(host)
                ):
                    response_headers["Strict-Transport-Security"] = (
                        f"max-age={self.config.hsts_max_age}"
                    )
                self._log(scope, message["status"])
                if is_api:
                    await run_in_threadpool(self._audit_decision, scope, message["status"])
            await send(message)

        request = Request(scope)
        context_token = request_id.set(state["request_id"])
        try:
            hosts = headers.getlist("host")
            try:
                host = canonical_host(hosts[0]) if len(hosts) == 1 else ""
            except ValueError:
                host = ""
            if host not in self.config.trusted_hosts:
                host = ""
                raise SecurityRejection(400, "invalid_host", "Invalid request host.")
            if preflight and is_api:
                ip = state["security_client"]
                self.limiter.check("client_ceiling", ip, self.config.client_rate_per_minute)
                self.limiter.check("anonymous", ip, self.config.api_rate_per_minute)
                limit = self._body_limit(template)
                body = BoundedBody(receive, limit, declared_length(headers, limit))
                try:
                    await body.discard()
                except BodyStreamStopped:
                    if body.rejection:
                        raise body.rejection from None
                    return
                try:
                    validate_origin(request)
                except SecurityRejection as exc:
                    raise SecurityRejection(
                        400, exc.reason, "The CORS preflight origin is not allowed."
                    ) from None
            await self.cors(scope, receive, secured_send)
        except HTTPException as exc:
            if started:
                self._log(scope, 500, "response_interrupted")
                return
            response = await http_error(request, exc)
            await response(scope, receive, secured_send)
        except Exception:
            if started:
                self._log(scope, 500, "response_interrupted")
                return
            response = await http_error(request, HTTPException(500))
            await response(scope, receive, secured_send)
        finally:
            request_id.reset(context_token)

    async def dispatch(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        route = request.state.security_route
        template = request.state.security_template
        body = None
        started = False

        async def checked_send(message: Message) -> None:
            nonlocal started
            if body is not None and (body.rejection or body.disconnected):
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            if request.state.security_is_api:
                limit = self._body_limit(template)
                body = BoundedBody(receive, limit, declared_length(request.headers, limit))
                await self._admit(request, template, route)
                field = route.body_field if route else None
                media_type = (
                    request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                )
                if not field or (
                    isinstance(field.field_info, params.Form)
                    and media_type
                    not in {
                        "multipart/form-data",
                        "application/x-www-form-urlencoded",
                    }
                ):
                    await body.discard()
            await self.app(scope, body if body and not body.finished else receive, checked_send)
        except BodyStreamStopped:
            pass
        except HTTPException as exc:
            if started:
                raise
            response = await http_error(request, exc)
            await response(scope, receive, send)
            return
        except Exception:
            if started:
                raise
            response = await http_error(
                request, body.rejection if body and body.rejection else HTTPException(500)
            )
            await response(scope, receive, send)
            return

        if body and body.rejection:
            response = await http_error(request, body.rejection)
            await response(scope, receive, send)

    def _body_limit(self, template: str) -> int:
        if template.startswith("/api/auth/"):
            return self.config.auth_body_limit_bytes
        if template in INTAKE_UPLOADS:
            return self.config.intake_upload_limit_bytes
        if template in CLINICAL_UPLOADS:
            return self.config.clinical_upload_limit_bytes
        return self.config.api_body_limit_bytes

    async def _admit(self, request: Request, template: str, route: APIRoute | None) -> None:
        config = self.config
        ip = request.state.security_client
        unsafe = request.method not in SAFE_METHODS
        if route and (unsafe or "origin" in request.headers):
            validate_origin(request)
        if template == "/api/health":
            self.limiter.check("health", ip, config.health_rate_per_minute)
            return

        self.limiter.check("client_ceiling", ip, config.client_rate_per_minute)
        auth_route = template.startswith("/api/auth/")
        if auth_route:
            if config.app_env != "dev":
                raise HTTPException(404)
            cookie_security(request)
        protected = route is not None and template not in PUBLIC_API_PATHS
        existing_csrf_session = (
            auth_route and not protected
            and SESSION_COOKIE in request.cookies
        )
        user = None
        if protected or existing_csrf_session:
            try:
                user = await run_in_threadpool(authenticate_request, request)
            except HTTPException as exc:
                if protected or exc.status_code != 401:
                    self.limiter.check("anonymous", ip, config.api_rate_per_minute)
                    raise

        if user is None:
            self.limiter.check("anonymous", ip, config.api_rate_per_minute)
        else:
            request.state.verified_user = user
            actor = opaque_id("actor", user.user_id)
            request.state.security_actor = actor
            self.limiter.check("api_user", actor, config.api_rate_per_minute)
            if template == "/api/workspace" and request.method == "GET":
                self.limiter.check("polling", actor, config.workspace_poll_rate_per_minute)

        if route and unsafe and config.app_env == "dev":
            token = request.cookies.get(SESSION_COOKIE, "") if user is not None else ""
            enforce_csrf(
                request, token, cookie_security(request), config.auth_csrf_token_ttl_seconds
            )
        if template == "/api/auth/login":
            self.limiter.check("login_client", ip, config.login_client_rate_per_minute)
        elif template == "/api/auth/signup":
            self.limiter.check("signup", ip, config.signup_rate_per_10_minutes, 600)
        if user is not None and unsafe:
            if template in (INTAKE_UPLOADS | CLINICAL_UPLOADS):
                self.limiter.check("upload", actor, config.upload_rate_per_minute)
            if template in AI_ROUTES and request.method == "POST":
                self.limiter.check("ai", actor, config.ai_rate_per_minute)
            self.limiter.check("mutation", actor, config.mutation_rate_per_minute)

    @staticmethod
    def _audit_decision(scope: Scope, status: int) -> None:
        state = scope["state"]
        reason = state.get("security_reason")
        template = state["security_template"]
        if template == "/api/auth/login" and status in {401, 429}:
            kind, reason = "authentication.denied", "login_rejected" if status == 401 else "login_limited"
        elif reason and reason.startswith(("document_", "archive_")) and status >= 400:
            kind = "document.denied"
        elif reason and reason.startswith("database_"):
            kind = "database.failure"
        elif status >= 400 and (state.get("workflow_operation") or (reason or "").startswith("qa_")):
            kind, reason = "workflow.denied", reason or "workflow_rejected"
        elif status in {401, 403} or reason == "case_access_denied":
            kind, reason = "authorization.denied", reason or "access_denied"
        elif status in {400, 413, 422, 429}:
            kind, reason = "system.request_rejected", reason or "request_rejected"
        else:
            return
        user = state.get("verified_user") or state.get("audit_verified_identity")
        operation = state.get("workflow_operation") or (template.strip("/").replace("/", ".")
                    .replace("{", "").replace("}", "").replace("-", "_"))
        observe(
            kind, operation[:120], actor=user.user_id if user else None,
            role=user.role if user else None, anonymous=user is None,
            reason=reason, count=status,
        )

    @staticmethod
    def _log(scope: Scope, status: int, override: str | None = None) -> None:
        state = scope["state"]
        event, default_reason = EVENTS.get(status, ("document_security_rejection", "invalid_document"))
        reason = override or state.get("security_reason", default_reason)
        document_event = reason.startswith(("document_", "archive_"))
        if status not in EVENTS and not document_event:
            return
        event = {
            "invalid_host": "invalid_host",
            "csrf_rejected": "csrf_rejected",
            "origin_rejected": "unauthorized_origin",
            "registration_disabled": "registration_rejected",
            "invalid_jwt_claims": "jwt_rejected",
            "invalid_jwt_credentials": "jwt_rejected",
            "csrf_key_required": "authentication_configuration_error",
        }.get(reason, event)
        if document_event:
            event = "document_security_rejection"
        method = scope["method"]
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "request_id": state["request_id"],
            "event": event,
            "method": method
            if method in {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}
            else "OTHER",
            "route": state["security_template"],
            "status": status,
            "outcome": "failure",
            "severity": "error" if status >= 500 else "warning",
            "reason": reason,
        }
        if state.get("workflow_operation"):
            record["operation"] = state["workflow_operation"]
            record["role"] = state["workflow_role"]
        if state.get("security_actor"):
            record["actor_id"] = state["security_actor"]
        logger.log(logging.ERROR if status >= 500 else logging.WARNING, "%s", json.dumps(record))
