"""Safe Pydantic v2 request/response contracts for auth & operator management (Phase 4.2)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.core.auth import OperatorRole
from app.schemas.common import SafeResponseModel, StrictRequestModel


class LoginRequest(StrictRequestModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class AuthUserResponse(SafeResponseModel):
    """Safe authenticated operator identity (NEVER includes password_hash or session tokens)."""

    id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    role: OperatorRole
    is_active: bool
    permissions: list[str]
    last_login_at: datetime | None = None


class LogoutResponse(SafeResponseModel):
    status: str = "logged_out"


class OperatorSummaryResponse(SafeResponseModel):
    """Admin-only safe operator record (zero password hashes or session secrets)."""

    id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    role: OperatorRole
    is_active: bool
    last_login_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class OperatorListResponse(SafeResponseModel):
    items: list[OperatorSummaryResponse]


class CreateOperatorRequest(StrictRequestModel):
    email: str = Field(min_length=3, max_length=254)
    full_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=256)
    role: OperatorRole


class UpdateOperatorRequest(StrictRequestModel):
    role: OperatorRole | None = None
    is_active: bool | None = None
    full_name: str | None = Field(default=None, min_length=1, max_length=120)
