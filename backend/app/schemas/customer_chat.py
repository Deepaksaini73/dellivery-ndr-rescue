"""Schemas for tenant-scoped customer chat API (Phase 5.3C-R1 Stage B).

Separate from the verbatim evaluator contracts in ``app.schemas.eval``.
Never accepts or returns raw TMS API keys.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import StrictRequestModel
from app.schemas.eval import EvalMessageItem


class CustomerChatCreateRequest(StrictRequestModel):
    """Start or resume a tenant-scoped customer chat (requires verified identity or dev-only demo mode)."""

    tenant_name: str = Field(min_length=1, max_length=128)
    awb: str = Field(min_length=1, max_length=64)


class CustomerChatCreateResponse(BaseModel):
    """Returns opaque conversation ID & expiring HMAC-signed customer session token."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    customer_session_token: str
    expires_in_seconds: int
    verification_mode: Literal["verified", "dev_unverified_demo"]
    messages: list[EvalMessageItem] = Field(default_factory=list)


class CustomerChatMessageRequest(StrictRequestModel):
    """Single customer message in a tenant-scoped conversation."""

    text: str = Field(min_length=1, max_length=4000)


class CustomerChatMessageResponse(BaseModel):
    """Synchronous agent reply list (empty when human-owned or opted out)."""

    model_config = ConfigDict(extra="forbid")

    messages: list[EvalMessageItem] = Field(default_factory=list)
    owner: str
    state: str
