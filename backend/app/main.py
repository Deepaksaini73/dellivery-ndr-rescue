"""FastAPI application entry point (Phase 4.7B hardened)."""

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.db.session import dispose_engine_if_initialized
from app.schemas.health import HealthResponse, ReadinessResponse
from app.services.ops.heartbeat import get_worker_heartbeat_status

logger = logging.getLogger(__name__)


def _check_database_and_worker_readiness(
    session_factory: sessionmaker[Session],
    *,
    stale_after_seconds: int,
) -> tuple[bool, bool | None, float | None]:
    """Run bounded ``SELECT 1`` plus honest worker-heartbeat check (never fabricated)."""
    try:
        with session_factory() as session:
            session.execute(text("SELECT 1")).scalar_one()
            try:
                hb = get_worker_heartbeat_status(
                    session, stale_after_seconds=stale_after_seconds
                )
                return True, hb.worker_heartbeat_fresh, hb.worker_heartbeat_age_seconds
            except Exception as hb_exc:
                logger.warning(
                    "Worker heartbeat readiness query failed",
                    extra={"context": {"exception_type": type(hb_exc).__name__}},
                )
                return True, None, None
    except Exception as exc:
        logger.warning(
            "Database readiness check failed",
            extra={"context": {"exception_type": type(exc).__name__}},
        )
        return False, None, None


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI application instance."""
    resolved = settings or get_settings()
    configure_logging(resolved.log_level)

    is_prod = resolved.app_env == "production"

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Validate production configuration before accepting traffic (GAP-08).
        resolved.validate_production_requirements()
        try:
            yield
        finally:
            dispose_engine_if_initialized()

    application = FastAPI(
        title=resolved.app_name,
        version="0.1.0",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Accept",
            "Authorization",
            "X-CSRF-Token",
            "X-Customer-Session",
            "X-Customer-Identity-Proof",
            "X-Request-ID",
            "Idempotency-Key",
        ],
        expose_headers=[
            "X-CSRF-Token",
            "X-Request-ID",
            "Idempotency-Replayed",
            "X-Customer-Chat-Mode",
        ],
    )

    # GAP-09: Cover every sensitive API prefix; keep /health and /ready outside.
    no_store_prefixes = (
        f"{resolved.api_prefix}/v1/shipments",
        f"{resolved.api_prefix}/v1/conversations",
        f"{resolved.api_prefix}/v1/customer-chat",
        f"{resolved.api_prefix}/v1/actions",
        f"{resolved.api_prefix}/v1/auth",
        f"{resolved.api_prefix}/v1/operators",
        f"{resolved.api_prefix}/v1/suppressions",
        f"{resolved.api_prefix}/v1/ops",
        f"{resolved.api_prefix}/eval",
    )

    @application.middleware("http")
    async def enforce_security_and_cache_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if any(path == prefix or path.startswith(f"{prefix}/") for prefix in no_store_prefixes):
            response.headers["Cache-Control"] = "private, no-store"

        # GAP-08: Safe HTTP security headers (CSP intentionally deferred for Next.js compatibility).
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if is_prod or request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response

    register_exception_handlers(application)
    application.include_router(api_router, prefix=resolved.api_prefix)

    @application.get("/health", response_model=HealthResponse, tags=["health"])
    async def health() -> HealthResponse:
        """Liveness check confirming the backend process is running (no DB dependency)."""
        return HealthResponse(
            status="ok",
            service=resolved.app_name,
            environment=resolved.app_env,
        )

    def _readiness_json(session_factory: sessionmaker[Session]) -> JSONResponse:
        db_ok, hb_fresh, hb_age = _check_database_and_worker_readiness(
            session_factory,
            stale_after_seconds=resolved.worker_heartbeat_stale_seconds,
        )
        worker_req = resolved.worker_required_for_readiness
        overall_ready = db_ok and (not worker_req or hb_fresh is True)
        payload = ReadinessResponse(
            status="ready" if overall_ready else "not_ready",
            database_reachable=db_ok,
            worker_heartbeat_fresh=hb_fresh,
            worker_heartbeat_age_seconds=hb_age,
            worker_required=worker_req,
        )
        return JSONResponse(
            status_code=200 if overall_ready else 503,
            content=payload.model_dump(),
        )

    @application.get("/ready", response_model=ReadinessResponse, tags=["health"])
    async def ready(
        session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    ) -> JSONResponse:
        """Readiness check verifying lightweight PostgreSQL connectivity."""
        return _readiness_json(session_factory)

    @application.get(
        f"{resolved.api_prefix}/v1/ready",
        response_model=ReadinessResponse,
        tags=["health"],
    )
    async def api_v1_ready(
        session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    ) -> JSONResponse:
        """Versioned readiness check verifying lightweight PostgreSQL connectivity."""
        return _readiness_json(session_factory)

    logger.info(
        "Application initialized",
        extra={"context": {"environment": resolved.app_env, "api_prefix": resolved.api_prefix}},
    )
    return application


app = create_app()
