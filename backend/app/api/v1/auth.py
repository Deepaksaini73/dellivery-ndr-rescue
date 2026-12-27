"""Browser session authentication endpoints (Phase 4.2).

Routes:
    - POST /api/v1/auth/login
    - POST /api/v1/auth/logout
    - GET  /api/v1/auth/me

Security invariants:
    - No public registration endpoint.
    - No session tokens ever returned in JSON bodies (strictly HttpOnly cookie).
    - Session rotation on every successful login.
    - CSRF validation enforced on logout and all cookie-authenticated writes.
    - Origin/Referer check on login rejects cross-origin login CSRF.
    - Dummy scrypt verification equalizes timing for unknown emails.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import (
    CSRF_HEADER_NAME,
    OperatorPrincipal,
    OperatorRole,
    ROLE_PERMISSIONS,
    _authenticate_cookie_session,
    clear_auth_cookies,
    create_operator_session,
    get_auth_settings,
    normalize_email,
    revoke_session_by_raw_token,
    set_auth_cookies,
    validate_request_origin,
)
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.passwords import verify_dummy_password, verify_password
from app.models.enums import TimelineActor
from app.models.operator import Operator
from app.models.ops import AuditLog
from app.schemas.auth import AuthUserResponse, LoginRequest, LogoutResponse
from app.services.ops.rate_limit import check_and_increment_rate_limit, hash_rate_limit_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_auth_user(op: Operator) -> AuthUserResponse:
    role = OperatorRole(op.role)
    return AuthUserResponse(
        id=op.id,
        tenant_id=op.tenant_id,
        email=op.email,
        full_name=op.full_name,
        role=role,
        is_active=op.is_active,
        permissions=sorted(p.value for p in ROLE_PERMISSIONS[role]),
        last_login_at=op.last_login_at,
    )


@router.post("/login", response_model=AuthUserResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    settings: Settings = Depends(get_auth_settings),
) -> AuthUserResponse:
    """Verify credentials, rotate any existing session, and set HttpOnly session cookie."""
    validate_request_origin(request, settings)
    normalized_email = normalize_email(payload.email)
    client_ip = request.client.host if request.client and request.client.host else "unknown"
    now = _utcnow()

    # GAP-10: Shared PostgreSQL rate limiting by hashed IP and hashed normalized email.
    # Commits independently so 429 counts persist and never enumerate account existence.
    with session_factory() as rl_db:
        with rl_db.begin():
            ip_dec = check_and_increment_rate_limit(
                rl_db,
                bucket_key=hash_rate_limit_key("login_ip", client_ip),
                limit=settings.login_rate_limit_ip_max,
                window_seconds=settings.login_rate_limit_window_seconds,
                now=now,
            )
            email_dec = check_and_increment_rate_limit(
                rl_db,
                bucket_key=hash_rate_limit_key("login_email", normalized_email),
                limit=settings.login_rate_limit_email_max,
                window_seconds=settings.login_rate_limit_window_seconds,
                now=now,
            )
    if not ip_dec.allowed or not email_dec.allowed:
        retry_after = max(ip_dec.retry_after_seconds, email_dec.retry_after_seconds, 1)
        logger.warning(
            "Login rate limit exceeded",
            extra={"context": {"retry_after_seconds": retry_after}},
        )
        raise AppError(
            "Too many login attempts. Please try again later.",
            code="rate_limit_exceeded",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )

    failed_auth = False

    with session_factory() as db:
        with db.begin():
            op = db.execute(
                select(Operator).where(Operator.email == normalized_email)
            ).scalar_one_or_none()
            if op is None:
                verify_dummy_password(payload.password)
                failed_auth = True
            elif not verify_password(payload.password, op.password_hash) or not op.is_active:
                # Commit the PII-safe failed-login audit row BEFORE raising 401.
                db.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=op.tenant_id,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id=str(op.id),
                        action="operator_login_failed",
                        entity_type="operator",
                        entity_id=str(op.id),
                        diff_summary={"reason": "inactive" if not op.is_active else "invalid_password"},
                        created_at=now,
                    )
                )
                failed_auth = True
            else:
                # Session rotation: revoke any prior cookie session before issuing a new one.
                prev_raw = request.cookies.get(settings.session_cookie_name)
                if prev_raw:
                    revoke_session_by_raw_token(db, prev_raw.strip(), now=now)

                _sess, raw_session_token, raw_csrf_token = create_operator_session(
                    db,
                    operator=op,
                    ttl_seconds=settings.session_ttl_seconds,
                    now=now,
                )
                op.last_login_at = now
                op.updated_at = now
                db.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=op.tenant_id,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id=str(op.id),
                        action="operator_login_succeeded",
                        entity_type="operator",
                        entity_id=str(op.id),
                        diff_summary={"role": op.role},
                        created_at=now,
                    )
                )
                user_dto = _to_auth_user(op)

    if failed_auth:
        raise AppError(
            "Invalid email or password.",
            code="invalid_credentials",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    set_auth_cookies(
        response,
        raw_session_token=raw_session_token,
        raw_csrf_token=raw_csrf_token,
        settings=settings,
    )
    logger.info(
        "Operator session created",
        extra={"context": {"tenant_id": str(user_dto.tenant_id), "role": user_dto.role.value}},
    )
    return user_dto


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    request: Request,
    response: Response,
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    settings: Settings = Depends(get_auth_settings),
) -> LogoutResponse:
    """Revoke server-side session (with CSRF check if active) and clear auth cookies."""
    raw_cookie = request.cookies.get(settings.session_cookie_name)
    if raw_cookie and raw_cookie.strip():
        now = _utcnow()
        # Enforce CSRF when an active cookie session is present; safely ignore already-dead cookies.
        principal: OperatorPrincipal | None = None
        try:
            principal, _op, _sess = _authenticate_cookie_session(
                request,
                raw_token=raw_cookie.strip(),
                session_factory=session_factory,
                settings=settings,
                enforce_csrf=True,
            )
        except AppError:
            raise
        except Exception:
            principal = None

        with session_factory() as db:
            with db.begin():
                revoked = revoke_session_by_raw_token(db, raw_cookie.strip(), now=now)
                if revoked and principal is not None:
                    db.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=principal.tenant_id,
                            actor_type=TimelineActor.HUMAN.value,
                            actor_id=principal.operator_id,
                            action="operator_logout",
                            entity_type="operator",
                            entity_id=principal.operator_id,
                            diff_summary={"revoked": True},
                            created_at=now,
                        )
                    )

    clear_auth_cookies(response, settings=settings)
    return LogoutResponse()


@router.get("/me", response_model=AuthUserResponse)
async def auth_me(
    request: Request,
    response: Response,
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    settings: Settings = Depends(get_auth_settings),
) -> AuthUserResponse:
    """Return the authenticated operator's safe identity and effective permissions."""
    raw_cookie = request.cookies.get(settings.session_cookie_name)
    if raw_cookie is None or not raw_cookie.strip():
        raise AppError(
            "Authentication required.",
            code="unauthenticated",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    _principal, op_row, _sess_row = _authenticate_cookie_session(
        request,
        raw_token=raw_cookie.strip(),
        session_factory=session_factory,
        settings=settings,
        enforce_csrf=False,
    )

    # Echo readable CSRF cookie value via response header so SPA memory stays hydrated on reload.
    csrf_cookie = request.cookies.get(settings.csrf_cookie_name, "").strip()
    if csrf_cookie:
        response.headers[CSRF_HEADER_NAME] = csrf_cookie
    return _to_auth_user(op_row)
