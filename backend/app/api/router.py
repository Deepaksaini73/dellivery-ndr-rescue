"""Versioned API router mounted under settings.api_prefix (/api).

Routes:
    - Evaluator (exact assessment contracts): ``/api/eval/conversations`` & ``/api/eval/conversations/{id}/messages``
    - Versioned operator & webhook APIs: ``/api/v1/...``
"""

from fastapi import APIRouter

from app.api.v1 import (
    actions,
    auth as auth_routes,
    conversations,
    customer_chat,
    eval as eval_routes,
    metrics,
    operators,
    ops,
    shipments,
    webhooks,
)
from app.core.config import get_settings
from app.schemas.health import HealthResponse

api_router = APIRouter()
v1_router = APIRouter(prefix="/v1")


@v1_router.get("/health", response_model=HealthResponse, tags=["health"])
async def api_v1_health() -> HealthResponse:
    """Confirm the versioned /api/v1 router is wired and responding."""
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        environment=settings.app_env,
        api_version="v1",
    )


v1_router.include_router(auth_routes.router)
v1_router.include_router(operators.router)
v1_router.include_router(shipments.router)
v1_router.include_router(conversations.router)
v1_router.include_router(customer_chat.router)
v1_router.include_router(actions.router)
v1_router.include_router(webhooks.router)
v1_router.include_router(metrics.router)
v1_router.include_router(ops.router)

# Exact assessment evaluator routes directly under /api/eval/...
api_router.include_router(eval_routes.router)
api_router.include_router(v1_router)
