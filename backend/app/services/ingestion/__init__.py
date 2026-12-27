"""NDR ingestion & tenant-scoped deduplication service (Subphase 2.2)."""

from app.services.ingestion.models import (
    IngestionOutcome,
    IngestionResult,
    IngestionValidationError,
    NormalizedNdrPayload,
    TenantContext,
    parse_tms_ndr_event,
)
from app.services.ingestion.service import INITIATE_CONTACT_JOB_TYPE, NdrIngestionService

__all__ = [
    "INITIATE_CONTACT_JOB_TYPE",
    "IngestionOutcome",
    "IngestionResult",
    "IngestionValidationError",
    "NdrIngestionService",
    "NormalizedNdrPayload",
    "TenantContext",
    "parse_tms_ndr_event",
]
