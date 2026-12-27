"""Exact evaluator API contracts (contracts only — no endpoints wired in Phase 0.4).

Preserved verbatim from assessment specification:
    POST /api/eval/conversations
        Request:  { "awb": str, "tms_api_key": str }
        Response: { "conversation_id": UUID, "messages": [{ "text": str }] }

    POST /api/eval/conversations/{id}/messages
        Request:  { "text": str }
        Response: { "messages": [{ "text": str }] }

Security:
    - tms_api_key uses Pydantic SecretStr so repr()/str() never expose it.
    - Responses expose ONLY conversation_id (on create) and messages[].text.
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.schemas.common import StrictRequestModel


class EvalMessageItem(BaseModel):
    """Single agent message returned by evaluator endpoints."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)


class EvalConversationCreateRequest(StrictRequestModel):
    """Request body for POST /api/eval/conversations."""

    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: SecretStr

    @field_validator("tms_api_key")
    @classmethod
    def reject_blank_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("tms_api_key must not be blank")
        return value


class EvalConversationCreateResponse(BaseModel):
    """Response body for POST /api/eval/conversations."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    messages: list[EvalMessageItem] = Field(default_factory=list)


class EvalMessageRequest(StrictRequestModel):
    """Request body for POST /api/eval/conversations/{id}/messages."""

    text: str = Field(min_length=1, max_length=4000)


class EvalMessageResponse(BaseModel):
    """Response body for POST /api/eval/conversations/{id}/messages."""

    model_config = ConfigDict(extra="forbid")

    messages: list[EvalMessageItem] = Field(default_factory=list)


# --- Phase 5.3C: Additive read-only context schema for public /chat UI ---
# Does NOT alter the verbatim POST evaluator contracts above.


class EvalShipmentItemContext(BaseModel):
    """Safe non-PII product item summary when provided by TMS."""

    model_config = ConfigDict(extra="forbid")

    name: str
    qty: int | None = None


class EvalWorkflowContext(BaseModel):
    """Non-PII structured workflow state displayed in /chat."""

    model_config = ConfigDict(extra="forbid")

    active_intent: str | None = None
    workflow_state: str | None = None
    collected_date: str | None = None
    collected_slot: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    last_successful_action: str | None = None


class EvalHistoryMessageItem(BaseModel):
    """Single redacted message returned for /chat refresh restoration."""

    model_config = ConfigDict(extra="forbid")

    id: str
    role: str  # "customer" | "agent" | "system"
    text: str
    created_at: str


class EvalConversationContextResponse(BaseModel):
    """Safe, PII-minimized verified context returned by GET /api/eval/conversations/{id}/context.

    Security invariants:
        - NEVER includes tms_api_key, eval_tms_key_enc, full phone numbers,
          raw address lines, or internal exception details.
    """

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    awb: str
    brand_name: str | None = None
    customer_name: str | None = None
    customer_phone_masked: str | None = None
    city: str | None = None
    pincode_masked: str | None = None
    ndr_reason_code: str
    courier_remark: str | None = None
    attempt_no: int
    payment_mode: str
    cod_amount_inr: int | None = None
    items: list[EvalShipmentItemContext] = Field(default_factory=list)
    detected_language: str | None = None
    state: str
    owner: str
    workflow: EvalWorkflowContext = Field(default_factory=EvalWorkflowContext)
    messages: list[EvalHistoryMessageItem] = Field(default_factory=list)
