"""Authentication, server-side opaque sessions, CSRF & RBAC (Phase 3.5 + 4.2).

Security invariants:
    - Browser primary path: CSPRNG opaque ``ndr_session`` HttpOnly cookie backed
      by ``operator_sessions`` (SHA-256 digest only — raw tokens never stored).
    - CSRF protection for ALL cookie-authenticated state-changing requests
      (POST/PUT/PATCH/DELETE): Origin/Referer validation against explicit
      ``CORS_ORIGINS`` + constant-time session-bound ``X-CSRF-Token`` check.
    - Legacy HMAC-SHA256 Bearer tokens are strictly trusted non-browser/service
      API credentials (NOT browser operator sessions). Database role changes or
      deactivation do NOT automatically invalidate already-issued Bearer tokens
      until expiry or ``OPERATOR_AUTH_SECRET`` rotation. ``OPERATOR_AUTH_SECRET``
      must NEVER be exposed to frontend code. Phase 3.5 compatibility preserved.
    - Fail-closed: missing, malformed, revoked, expired, bad-signature, unknown-role,
      or inactive-operator identities always return HTTP 401.
    - Default-deny unknown permissions in ``has_permission()``.
    - Never trusts client-supplied ``tenant_id`` — all queries scope to ``principal.tenant_id``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from urllib.parse import urlparse
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.models.operator import Operator, OperatorSession

SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER_NAME = "X-CSRF-Token"


class OperatorRole(StrEnum):
    ADMIN = "ADMIN"
    MANAGER = "MANAGER"
    OPERATOR = "OPERATOR"


class Permission(StrEnum):
    VIEW_SHIPMENTS = "view_shipments"
    VIEW_CONVERSATIONS = "view_conversations"
    VIEW_METRICS = "view_metrics"
    VIEW_SUPPRESSIONS = "view_suppressions"
    TAKEOVER = "takeover"
    REPLY = "reply"
    RELEASE_TAKEOVER = "release_takeover"
    RESOLVE_UNKNOWN = "resolve_unknown"
    MANAGE_OPERATORS = "manage_operators"


ROLE_PERMISSIONS: dict[OperatorRole, frozenset[Permission]] = {
    OperatorRole.ADMIN: frozenset(Permission),
    OperatorRole.MANAGER: frozenset(
        {
            Permission.VIEW_SHIPMENTS,
            Permission.VIEW_CONVERSATIONS,
            Permission.VIEW_METRICS,
            Permission.VIEW_SUPPRESSIONS,
            Permission.TAKEOVER,
            Permission.REPLY,
            Permission.RELEASE_TAKEOVER,
            Permission.RESOLVE_UNKNOWN,
        }
    ),
    OperatorRole.OPERATOR: frozenset(
        {
            Permission.VIEW_SHIPMENTS,
            Permission.VIEW_CONVERSATIONS,
            Permission.VIEW_METRICS,
            Permission.TAKEOVER,
            Permission.REPLY,
        }
    ),
}


class OperatorPrincipal(BaseModel):
    """Verified authenticated operator identity (tenant-scoped)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operator_id: str
    tenant_id: UUID
    role: OperatorRole
    auth_method: str = "bearer"
    session_id: UUID | None = None

    def has_permission(self, permission: Permission | str) -> bool:
        if not isinstance(permission, Permission):
            try:
                permission = Permission(str(permission))
            except ValueError:
                return False
        return permission in ROLE_PERMISSIONS.get(self.role, frozenset())

    @property
    def sorted_permissions(self) -> list[str]:
        return sorted(p.value for p in ROLE_PERMISSIONS.get(self.role, frozenset()))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_opaque_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _extract_origin(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    try:
        parsed = urlparse(raw_url.strip())
    except Exception:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}".lower()


def validate_request_origin(request: Request, settings: Settings) -> None:
    """Reject cross-origin state-changing requests not listed in CORS_ORIGINS."""
    allowed = {o.rstrip("/").lower() for o in settings.cors_origins_list}
    origin = request.headers.get("origin")
    if origin is not None:
        normalized = _extract_origin(origin)
        if not normalized or normalized not in allowed:
            raise AppError(
                "Cross-origin request rejected.",
                code="csrf_origin_rejected",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        return

    referer = request.headers.get("referer")
    if referer is not None:
        normalized = _extract_origin(referer)
        if not normalized or normalized not in allowed:
            raise AppError(
                "Cross-origin request rejected.",
                code="csrf_origin_rejected",
                status_code=status.HTTP_403_FORBIDDEN,
            )


def validate_session_csrf(
    request: Request,
    *,
    session_csrf_hash: str,
    settings: Settings,
) -> None:
    """Enforce session-bound CSRF token + Origin/Referer defense-in-depth."""
    validate_request_origin(request, settings)

    header_token = request.headers.get(CSRF_HEADER_NAME.lower(), "").strip()
    if not header_token:
        raise AppError(
            "CSRF token missing.",
            code="csrf_token_missing",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    expected_hash = session_csrf_hash
    actual_hash = hash_opaque_token(header_token)
    if not hmac.compare_digest(actual_hash, expected_hash):
        raise AppError(
            "CSRF token invalid.",
            code="csrf_token_invalid",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    cookie_token = request.cookies.get(settings.csrf_cookie_name, "").strip()
    if cookie_token and not hmac.compare_digest(header_token, cookie_token):
        raise AppError(
            "CSRF token invalid.",
            code="csrf_token_invalid",
            status_code=status.HTTP_403_FORBIDDEN,
        )


def create_operator_session(
    session: Session,
    *,
    operator: Operator,
    ttl_seconds: int,
    now: datetime | None = None,
) -> tuple[OperatorSession, str, str]:
    """Create a fresh opaque session + bound CSRF token; return (row, raw_session, raw_csrf)."""
    ts = now or _utcnow()
    raw_session_token = secrets.token_urlsafe(32)
    raw_csrf_token = secrets.token_urlsafe(32)
    row = OperatorSession(
        tenant_id=operator.tenant_id,
        operator_id=operator.id,
        token_hash=hash_opaque_token(raw_session_token),
        csrf_token_hash=hash_opaque_token(raw_csrf_token),
        expires_at=ts + timedelta(seconds=int(ttl_seconds)),
        revoked_at=None,
        created_at=ts,
        last_seen_at=ts,
    )
    session.add(row)
    session.flush()
    return row, raw_session_token, raw_csrf_token


def revoke_session_by_raw_token(
    session: Session,
    raw_token: str | None,
    *,
    now: datetime | None = None,
) -> bool:
    if not raw_token:
        return False
    ts = now or _utcnow()
    token_hash = hash_opaque_token(raw_token)
    result = session.execute(
        update(OperatorSession)
        .where(
            OperatorSession.token_hash == token_hash,
            OperatorSession.revoked_at.is_(None),
        )
        .values(revoked_at=ts)
    )
    return (result.rowcount or 0) > 0


def revoke_all_operator_sessions(
    session: Session,
    *,
    tenant_id: UUID,
    operator_id: UUID,
    now: datetime | None = None,
) -> int:
    ts = now or _utcnow()
    result = session.execute(
        update(OperatorSession)
        .where(
            OperatorSession.tenant_id == tenant_id,
            OperatorSession.operator_id == operator_id,
            OperatorSession.revoked_at.is_(None),
        )
        .values(revoked_at=ts)
    )
    return int(result.rowcount or 0)


def set_auth_cookies(
    response: Response,
    *,
    raw_session_token: str,
    raw_csrf_token: str,
    settings: Settings,
) -> None:
    """Attach HttpOnly session cookie and readable double-submit CSRF cookie."""
    secure = settings.effective_session_cookie_secure
    max_age = int(settings.session_ttl_seconds)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_session_token,
        httponly=True,
        secure=secure,
        samesite=settings.session_cookie_samesite,
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=raw_csrf_token,
        httponly=False,
        secure=secure,
        samesite=settings.session_cookie_samesite,
        max_age=max_age,
        path="/",
    )
    response.headers[CSRF_HEADER_NAME] = raw_csrf_token


def clear_auth_cookies(response: Response, *, settings: Settings) -> None:
    secure = settings.effective_session_cookie_secure
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        secure=secure,
        samesite=settings.session_cookie_samesite,
    )
    response.delete_cookie(
        key=settings.csrf_cookie_name,
        path="/",
        httponly=False,
        secure=secure,
        samesite=settings.session_cookie_samesite,
    )


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    pad = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + pad)


def sign_operator_token(
    *,
    secret: str,
    operator_id: str,
    tenant_id: UUID,
    role: OperatorRole,
    ttl_seconds: int = 3600,
    now_epoch: int | None = None,
) -> str:
    """Create a signed compact operator bearer token (used in tests & trusted issuers)."""
    if not secret or len(secret) < 16:
        raise ValueError("Operator auth signing secret must be >= 16 characters.")
    iat = int(time.time()) if now_epoch is None else int(now_epoch)
    payload = {
        "sub": operator_id.strip(),
        "tid": str(tenant_id),
        "role": role.value,
        "iat": iat,
        "exp": iat + int(ttl_seconds),
    }
    body_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), body_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{body_b64}.{_b64url_encode(sig)}"


def verify_operator_token(
    token: str,
    *,
    secret: str,
    now_epoch: int | None = None,
) -> OperatorPrincipal:
    """Verify legacy HMAC-SHA256 Bearer service token (NOT a browser session).

    Trust boundary:
        These tokens are strictly trusted non-browser/service credentials signed
        by a backend-only ``OPERATOR_AUTH_SECRET`` (never exposed to frontend
        code). They trust the signed ``sub``/``tid``/``role`` claims directly and
        are NOT invalidated by ``operators`` table deactivation or role changes
        until expiry or signing-secret rotation. Browser clients MUST use opaque
        ``HttpOnly`` server-side ``operator_sessions`` cookies instead.
    """
    if not secret or len(secret) < 16:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    if not token or token.count(".") != 1:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    body_b64, sig_b64 = token.split(".", 1)
    expected_sig = _b64url_encode(
        hmac.new(secret.encode("utf-8"), body_b64.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    try:
        payload = json.loads(_b64url_decode(body_b64).decode("utf-8"))
        sub = str(payload["sub"]).strip()
        tid = UUID(str(payload["tid"]))
        role = OperatorRole(str(payload["role"]).upper())
        exp = int(payload["exp"])
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED) from exc
    now_ts = int(time.time()) if now_epoch is None else int(now_epoch)
    if not sub or exp <= now_ts:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return OperatorPrincipal(operator_id=sub, tenant_id=tid, role=role, auth_method="bearer")


def _authenticate_cookie_session(
    request: Request,
    *,
    raw_token: str,
    session_factory: sessionmaker[Session],
    settings: Settings,
    enforce_csrf: bool = True,
) -> tuple[OperatorPrincipal, Operator, OperatorSession]:
    """Validate opaque cookie session against PostgreSQL (fail closed on any mismatch)."""
    now = _utcnow()
    token_hash = hash_opaque_token(raw_token)
    with session_factory() as db:
        row = db.execute(
            select(OperatorSession, Operator)
            .join(Operator, Operator.id == OperatorSession.operator_id)
            .where(OperatorSession.token_hash == token_hash)
        ).one_or_none()
        if row is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
        sess_row, op_row = row
        if sess_row.revoked_at is not None or sess_row.expires_at <= now:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
        if not op_row.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
        if sess_row.tenant_id != op_row.tenant_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
        try:
            role = OperatorRole(op_row.role)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED) from exc

        if enforce_csrf and request.method.upper() not in SAFE_HTTP_METHODS:
            validate_session_csrf(
                request,
                session_csrf_hash=sess_row.csrf_token_hash,
                settings=settings,
            )

        sess_row.last_seen_at = now
        db.commit()
        db.refresh(sess_row)
        db.refresh(op_row)

        principal = OperatorPrincipal(
            operator_id=str(op_row.id),
            tenant_id=op_row.tenant_id,
            role=role,
            auth_method="cookie",
            session_id=sess_row.id,
        )
        return principal, op_row, sess_row


def get_auth_signing_secret() -> str:
    """Provider hook overridden in tests or loaded from ``OPERATOR_AUTH_SECRET`` env."""
    return os.environ.get("OPERATOR_AUTH_SECRET", "")


def get_auth_settings() -> Settings:
    return get_settings()


async def get_current_principal(
    request: Request,
    secret: str = Depends(get_auth_signing_secret),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    settings: Settings = Depends(get_auth_settings),
) -> OperatorPrincipal:
    # 1. Cookie session always takes precedence; never fall back to Bearer on bad cookie.
    raw_cookie = request.cookies.get(settings.session_cookie_name)
    if raw_cookie is not None:
        raw_cookie = raw_cookie.strip()
        if not raw_cookie:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
        principal, _op, _sess = _authenticate_cookie_session(
            request,
            raw_token=raw_cookie,
            session_factory=session_factory,
            settings=settings,
            enforce_csrf=True,
        )
        return principal

    # 2. Backward-compatible HMAC-SHA256 Bearer token for non-browser API callers.
    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    token = auth_header[7:].strip()
    return verify_operator_token(token, secret=secret)


def require_permission(permission: Permission):
    """Build a FastAPI dependency enforcing explicit RBAC permission (default-deny)."""

    async def _dependency(
        principal: OperatorPrincipal = Depends(get_current_principal),
    ) -> OperatorPrincipal:
        if not principal.has_permission(permission):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)
        return principal

    return _dependency
