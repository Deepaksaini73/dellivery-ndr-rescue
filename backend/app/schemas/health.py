"""Health and readiness response contracts."""

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str
    service: str
    environment: str
    api_version: str | None = None


class ReadinessResponse(BaseModel):
    status: str
    database_reachable: bool
    worker_heartbeat_fresh: bool | None = None
    worker_heartbeat_age_seconds: float | None = None
    worker_required: bool = False
