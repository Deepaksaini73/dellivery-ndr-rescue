"""Operations dashboard summary and metrics contracts (is_eval=false scoped)."""

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from app.schemas.common import SafeResponseModel


class OperationalRates(SafeResponseModel):
    """Proposed operational metrics distinguishing volume ratios."""

    contact_rate: float = Field(ge=0.0, le=1.0)
    response_rate: float = Field(ge=0.0, le=1.0)
    recovery_rate: float = Field(ge=0.0, le=1.0)
    human_handoff_rate: float = Field(ge=0.0, le=1.0)
    opt_out_rate: float = Field(ge=0.0, le=1.0)
    failed_tms_action_rate: float = Field(ge=0.0, le=1.0)


class ClientTargetProgress(SafeResponseModel):
    """Client-stated KPI targets from client_brief.md & kickoff_transcript.md."""

    avg_first_contact_minutes: float | None = Field(default=None, ge=0.0)
    pilot_rto_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    reattempt_success_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    median_resolution_minutes: float | None = Field(default=None, ge=0.0)
    cost_per_rescued_shipment_inr: Decimal | None = Field(default=None, ge=0)
    cost_target_inr: Decimal = Decimal("10.00")


class DashboardMetricsResponse(SafeResponseModel):
    """Response body for GET /api/metrics (live pilot traffic only)."""

    generated_at: datetime
    total_ndrs: int = Field(ge=0)
    active_conversations: int = Field(ge=0)
    rescued_shipments: int = Field(ge=0)
    rto_confirmed: int = Field(ge=0)
    opted_out: int = Field(ge=0)
    human_handoff_queue: int = Field(ge=0)
    client_targets: ClientTargetProgress
    operational_rates: OperationalRates
