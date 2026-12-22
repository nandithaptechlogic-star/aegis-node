from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import secrets
import socket
import threading
import time
import uuid
from urllib.parse import urlparse

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from . import config
from .db import get_db
from .errors import (
    AGENT_AUTH_INVALID,
    AUTH_RATE_LIMITED,
    AUTH_TOKEN_INVALID,
    ENROLL_KEY_INVALID,
    NODE_NOT_FOUND,
    OWNERSHIP_DENIED,
    WEBHOOK_SSRF_BLOCKED,
    WS_TICKET_EXPIRED,
    AegisError,
)
from .models import EnrollmentToken, Node, User

ph = PasswordHasher()
DUMMY_HASH = ph.hash("aegis-dummy")
bearer = HTTPBearer(auto_error=False)

_LOGIN_LOCK = threading.Lock()
_LOGIN_ATTEMPTS: dict[str, deque[float]] = defaultdict(deque)

_WS_LOCK = threading.Lock()
_WS_TICKETS: dict[str, tuple[int, float]] = {}


def reset_security_state():
    """Clear in-memory rate-limit and WS ticket stores (for testing)."""
    with _LOGIN_LOCK:
        _LOGIN_ATTEMPTS.clear()
    with _WS_LOCK:
        _WS_TICKETS.clear()


def check_login_rate_limit(key: str):
    now = time.monotonic()
    with _LOGIN_LOCK:
        q = _LOGIN_ATTEMPTS[key]
        while q and (now - q[0]) > config.LOGIN_WINDOW_S:
            q.popleft()
        if len(q) >= config.LOGIN_MAX_ATTEMPTS:
            raise AegisError(
                AUTH_RATE_LIMITED,
                "aegis_server.auth",
                "Too many login attempts; please wait before retrying.",
                f"Wait {config.LOGIN_WINDOW_S} seconds or verify credentials before trying again.",
                status_code=429,
            )


def record_login_failure(key: str):
    now = time.monotonic()
    with _LOGIN_LOCK:
        q = _LOGIN_ATTEMPTS[key]
        while q and (now - q[0]) > config.LOGIN_WINDOW_S:
            q.popleft()
        q.append(now)


def clear_login_failures(key: str):
    with _LOGIN_LOCK:
        _LOGIN_ATTEMPTS.pop(key, None)


def hash_password(p: str) -> str:
    return ph.hash(p)


def verify_password(h: str, p: str) -> bool:
    try:
        return ph.verify(h, p)
    except (VerifyMismatchError, InvalidHashError):
        return False


def make_token(sub: str, typ: str, ttl: timedelta, **extra) -> tuple[str, str, datetime]:
    jti, exp = str(uuid.uuid4()), datetime.now(timezone.utc) + ttl
    tok = jwt.encode({"sub": sub, "typ": typ, "jti": jti, "exp": exp, **extra}, config.SECRET_KEY, algorithm="HS256")
    return tok, jti, exp


def decode(token: str, typ: str) -> dict:
    try:
        p = jwt.decode(token, config.SECRET_KEY, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise AegisError(
            AUTH_TOKEN_INVALID,
            "aegis_server.auth",
            "Invalid or expired token.",
            "Sign in again or refresh your access token.",
            status_code=401,
        )
    if p.get("typ") != typ:
        raise AegisError(
            AUTH_TOKEN_INVALID,
            "aegis_server.auth",
            "Wrong token type provided.",
            "Ensure an access token is sent in Authorization and a refresh token is sent to /auth/refresh.",
            status_code=401,
        )
    return p


def create_ws_ticket(user_id: int) -> str:
    ticket = "wst_" + secrets.token_urlsafe(32)
    exp = time.monotonic() + config.WS_TICKET_TTL_SEC
    now = time.monotonic()
    with _WS_LOCK:
        for k in [k for k, (_, t) in _WS_TICKETS.items() if t < now]:
            del _WS_TICKETS[k]
        _WS_TICKETS[ticket] = (user_id, exp)
    return ticket


def consume_ws_ticket(ticket: str) -> int:
    now = time.monotonic()
    with _WS_LOCK:
        entry = _WS_TICKETS.pop(ticket, None)
    if not entry or entry[1] < now:
        raise AegisError(
            WS_TICKET_EXPIRED,
            "aegis_server.ws",
            "WebSocket auth ticket is invalid, expired, or already used.",
            "Request a fresh ticket from POST /api/v1/auth/ws-ticket before connecting.",
            status_code=401,
        )
    return entry[0]


def new_api_key() -> str:
    return "ak_" + secrets.token_urlsafe(32)


def hash_api_key(k: str) -> str:
    return hashlib.sha256(k.encode()).hexdigest()


def current_user(
    cred: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if not cred or not cred.credentials:
        raise AegisError(
            AUTH_TOKEN_INVALID,
            "aegis_server.auth",
            "Authentication required.",
            "Provide a valid Bearer access token in the Authorization header.",
            status_code=401,
        )
    u = db.get(User, int(decode(cred.credentials, "access")["sub"]))
    if not u or not u.is_active:
        raise AegisError(
            AUTH_TOKEN_INVALID,
            "aegis_server.auth",
            "User account not found or inactive.",
            "Sign in with an active operator account.",
            status_code=401,
        )
    return u


def require_admin(u: User = Depends(current_user)) -> User:
    if u.role != "admin":
        raise AegisError(
            OWNERSHIP_DENIED,
            "aegis_server.auth",
            "Administrator privileges required.",
            "Sign in with an admin account to perform this operation.",
            status_code=403,
        )
    return u


def require_node_access(node: Node | None, user: User) -> Node:
    if not node:
        raise AegisError(
            NODE_NOT_FOUND,
            "aegis_server.nodes",
            "Requested node does not exist.",
            "Verify the node UUID via GET /api/v1/nodes.",
            status_code=404,
        )
    if user.role != "admin" and node.owner_id != user.id:
        raise AegisError(
            OWNERSHIP_DENIED,
            "aegis_server.nodes",
            "Access denied for this node.",
            "Only the node owner or an administrator may access this node's telemetry or exports.",
            status_code=403,
        )
    return node


def node_auth(
    x_node_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Node:
    if not x_node_id or not x_api_key:
        raise AegisError(
            AGENT_AUTH_INVALID,
            "aegis_server.ingest",
            "Missing X-Node-Id or X-Api-Key headers.",
            "Verify agent.json credentials or re-run first-time enrollment.",
            status_code=401,
        )
    n = db.get(Node, x_node_id)
    if not n or not hmac.compare_digest(n.api_key_hash, hash_api_key(x_api_key)):
        raise AegisError(
            AGENT_AUTH_INVALID,
            "aegis_server.ingest",
            "Invalid node_id or X-Api-Key.",
            "Verify agent.json credentials or re-run first-time enrollment.",
            status_code=401,
        )
    return n


def create_enrollment_token(db: Session, issued_by_user_id: int, ttl_minutes: int | None = None, max_uses: int | None = None) -> str:
    """Create a short-lived, bounded-use signed enrollment token for ZIP bundle deployment."""
    ttl = ttl_minutes if ttl_minutes is not None else config.BUNDLE_TOKEN_TTL_MIN
    uses = max_uses if max_uses is not None else config.BUNDLE_TOKEN_MAX_USES
    tok, jti, exp = make_token(str(issued_by_user_id), "enroll", timedelta(minutes=ttl), max_uses=uses)
    db.add(EnrollmentToken(jti=jti, issued_by=issued_by_user_id, expires_at=exp, max_uses=uses))
    db.commit()
    return tok


def verify_enroll_key(
    x_enroll_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> int | None:
    """
    Validate agent enrollment via either:
      1. A short-lived, bounded-use signed enrollment token (from /api/v1/agent/bundle.zip), or
      2. The configured static AEGIS_ENROLL_KEY (for automated CLI/env provisioning).
    Returns the issuing owner_id when an EnrollmentToken is used, else None.
    """
    if not x_enroll_key:
        raise AegisError(
            ENROLL_KEY_INVALID,
            "aegis_server.enroll",
            "Missing X-Enroll-Key header on /api/v1/nodes/register.",
            "Download a fresh Agent ZIP from the dashboard or configure AEGIS_ENROLL_KEY.",
            status_code=401,
        )

    # First check if it's a signed short-lived enrollment token
    if "." in x_enroll_key:
        try:
            payload = decode(x_enroll_key, "enroll")
        except AegisError:
            raise AegisError(
                ENROLL_KEY_INVALID,
                "aegis_server.enroll",
                "Enrollment token is invalid or expired.",
                "Download a fresh Agent ZIP bundle from the dashboard and re-run installation.",
                status_code=401,
            )
        row = db.get(EnrollmentToken, payload["jti"])
        now = datetime.now(timezone.utc)
        exp = row.expires_at.replace(tzinfo=timezone.utc) if row and row.expires_at.tzinfo is None else (row.expires_at if row else None)
        if not row or row.revoked or (exp is not None and exp < now) or row.uses_count >= row.max_uses:
            raise AegisError(
                ENROLL_KEY_INVALID,
                "aegis_server.enroll",
                "Enrollment token is expired, revoked, or has reached its maximum device limit.",
                "Download a fresh Agent ZIP bundle from the dashboard.",
                status_code=401,
            )
        row.uses_count += 1
        db.commit()
        return row.issued_by

    if not config.ENROLL_KEY:
        raise AegisError(
            ENROLL_KEY_INVALID,
            "aegis_server.enroll",
            "Static node enrollment is disabled (AEGIS_ENROLL_KEY not configured) and token is not a signed bundle token.",
            "Download an Agent ZIP bundle from the dashboard or set AEGIS_ENROLL_KEY.",
            status_code=503,
        )
    if not hmac.compare_digest(config.ENROLL_KEY, x_enroll_key):
        raise AegisError(
            ENROLL_KEY_INVALID,
            "aegis_server.enroll",
            "Invalid X-Enroll-Key header on /api/v1/nodes/register.",
            "Verify AEGIS_ENROLL_KEY matches between the agent and server.",
            status_code=401,
        )
    return None


def validate_webhook_url(url: str) -> str:
    """Prevent SSRF by rejecting non-HTTP(S) schemes and private/loopback/metadata IP targets."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise AegisError(
            WEBHOOK_SSRF_BLOCKED,
            "aegis_server.alerts",
            "Webhook URL must be a valid http(s) URL.",
            "Provide a public HTTPS webhook endpoint such as Slack or Discord.",
            status_code=400,
        )
    if config.ALLOW_PRIVATE_WEBHOOKS:
        return url.strip()
    host = parsed.hostname.lower()
    if host in ("localhost", "localhost.localdomain"):
        raise AegisError(
            WEBHOOK_SSRF_BLOCKED,
            "aegis_server.alerts",
            "Webhook target resolves to disallowed local address.",
            "Use a public webhook endpoint (or set AEGIS_ALLOW_PRIVATE_WEBHOOKS=true for local testing).",
            status_code=400,
        )
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        raise AegisError(
            WEBHOOK_SSRF_BLOCKED,
            "aegis_server.alerts",
            "Unable to resolve webhook hostname.",
            "Check DNS resolution and webhook URL spelling.",
            status_code=400,
        )
    for _, _, _, _, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise AegisError(
                WEBHOOK_SSRF_BLOCKED,
                "aegis_server.alerts",
                f"Webhook target resolves to blocked IP range ({ip}).",
                "Private, loopback, and cloud metadata IP addresses are blocked to prevent SSRF.",
                status_code=400,
            )
    return url.strip()
