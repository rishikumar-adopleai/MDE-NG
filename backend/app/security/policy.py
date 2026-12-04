import re
from hashlib import sha256
from hmac import compare_digest
from hmac import new as hmac_new
from ipaddress import ip_address
from secrets import token_bytes, token_urlsafe
from time import time
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.requests import Request

from app.security.errors import SecurityRejection

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_COOKIE = "mde_csrf_nonce"
CSRF_HEADER = "X-CSRF-Token"
_NONCE = re.compile(r"[A-Za-z0-9_-]{43}")
_KEY = token_bytes(32)
_EPHEMERAL_CSRF_KEY = token_bytes(32)
_DNS_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def canonical_host(authority: str, *, allow_port: bool = True) -> str:
    if not authority or len(authority) > 260 or re.search(r"[^A-Za-z0-9.:[\]-]", authority):
        raise ValueError("Expected a host name or IP address.")
    url = urlsplit(f"//{authority}")
    port = url.port
    host = (url.hostname or "").lower()
    if (port is not None and (not allow_port or port == 0)) or authority.endswith(":"):
        raise ValueError("Unexpected host port.")
    if authority.startswith("["):
        if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", authority):
            raise ValueError("Expected a bracketed IPv6 host.")
        return ip_address(host).compressed
    host = host.removesuffix(".")
    if not host or not all(_DNS_NAME.fullmatch(label) for label in host.split(".")):
        raise ValueError("Invalid host name.")
    return host


def canonical_origin(value: str, *, referer: bool = False) -> str:
    if any(character.isspace() or ord(character) < 32 for character in value):
        raise ValueError("Invalid browser origin.")
    url = urlsplit(value)
    if url.scheme not in {"http", "https"} or not url.netloc:
        raise ValueError("An explicit HTTP(S) origin is required.")
    if not referer and (url.path not in ("", "/") or "?" in value or "#" in value):
        raise ValueError("Origins cannot contain a path, query or fragment.")
    host = canonical_host(url.netloc)
    if ":" in host:
        host = f"[{host}]"
    port = url.port
    return f"{url.scheme}://{host}" + (
        f":{port}" if port and port != {"http": 80, "https": 443}[url.scheme] else ""
    )


def is_loopback(value: str) -> bool:
    if value == "localhost" or value.endswith(".localhost"):
        return True
    try:
        address = ip_address(value)
        return (getattr(address, "ipv4_mapped", None) or address).is_loopback
    except ValueError:
        return False


def enforce_origin(headers: Headers, trusted: list[str]) -> None:
    origins = headers.getlist("origin")
    referers = headers.getlist("referer") if not origins else []
    observed = origins or referers
    try:
        approved = not observed or (
            len(observed) == 1 and canonical_origin(observed[0], referer=bool(referers)) in trusted
        )
    except ValueError:
        approved = False
    if not approved or (not observed and "cross-site" in headers.getlist("sec-fetch-site")):
        raise SecurityRejection(
            403, "origin_rejected", "Open the workspace directly and try again."
        )


def opaque_id(purpose: str, value: str) -> str:
    return hmac_new(_KEY, f"{purpose}\0{value}".encode(), sha256).hexdigest()


def csrf_signing_key(
    request: Request,
    configured: bytes | None,
    allow_ephemeral: bool,
    allow_dev_docker_http: bool = False,
) -> bytes:
    host = canonical_host(request.headers["host"])
    peer = getattr(request.state, "security_client", "")
    local = is_loopback(host) and is_loopback(peer)
    dev_docker_local = allow_dev_docker_http and is_loopback(host)
    if request.scope.get("scheme") != "https" and not (local or dev_docker_local):
        raise SecurityRejection(403, "insecure_auth_transport", "Sign-in requires HTTPS.")
    if configured is not None:
        return configured
    if (local or dev_docker_local) and allow_ephemeral:
        return _EPHEMERAL_CSRF_KEY
    raise SecurityRejection(503, "csrf_key_required", "The account service is unavailable.")


def _csrf_signature(issued: str, nonce: str, session_token: str, key: bytes) -> str:
    message = f"mde-ng:csrf:v1\0{issued}\0{nonce}\0{session_token}".encode()
    return hmac_new(key, message, sha256).hexdigest()


def csrf_token(nonce: str, session_token: str, key: bytes) -> str:
    issued = str(int(time()))
    return f"{issued}.{_csrf_signature(issued, nonce, session_token, key)}"


def csrf_nonce(request: Request, *, rotate: bool = False) -> tuple[str, bool]:
    nonce = request.cookies.get(CSRF_COOKIE, "")
    return (nonce, False) if not rotate and _NONCE.fullmatch(nonce) else (token_urlsafe(32), True)


def enforce_csrf(request: Request, session_token: str, key: bytes, ttl_seconds: int) -> None:
    nonce = request.cookies.get(CSRF_COOKIE, "")
    tokens = request.headers.getlist(CSRF_HEADER)
    if _NONCE.fullmatch(nonce) and len(tokens) == 1:
        match = re.fullmatch(r"([0-9]{1,12})\.([a-f0-9]{64})", tokens[0])
        if match:
            issued, signature = match.groups()
            age = int(time()) - int(issued)
            if 0 <= age < ttl_seconds and compare_digest(
                signature,
                _csrf_signature(issued, nonce, session_token, key),
            ):
                return
    raise SecurityRejection(403, "csrf_rejected", "Refresh the workspace and try again.")
