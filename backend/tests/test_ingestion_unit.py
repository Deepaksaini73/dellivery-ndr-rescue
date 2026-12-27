"""Unit tests for NDR ingestion parsing, PII minimization, and fail-closed validation.

Zero database connection required; all data is strictly synthetic.
"""

from __future__ import annotations

import json
import logging
import os
import uuid

import pytest

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.logging import JsonLogFormatter
from app.models.enums import NdrSource
from app.services.ingestion import (
    IngestionOutcome,
    IngestionValidationError,
    NdrIngestionService,
    TenantContext,
    parse_tms_ndr_event,
)
from app.services.tms.read_models import TMSNdrItem


def _sample_event(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "ndr_id": "NDR-SYN-1001",
        "awb": "SYNAWB123456789",
        "brand": "BrandDemo",
        "payment_mode": "COD",
        "cod_amount": 899,
        "reason_code": "ADDRESS_ISSUE",
        "courier_remark": "Incomplete landmark",
        "attempt_no": 2,
        "attempted_at": "2026-12-22T08:30:00Z",
        "customer": {
            "name": "Synthetic Hidden Name",
            "phone": "098765-43210",
            "preferred_language": None,
        },
        "address": {
            "line1": "Flat 77 Secret Heights",
            "city": "Mumbai",
            "pincode": "400001",
        },
        "items": [
            {"sku": "SKU-1", "name": "Demo Item", "qty": 2, "secret_extra": "drop-me"}
        ],
    }
    base.update(overrides)
    return base


def _make_service() -> NdrIngestionService:
    return NdrIngestionService(
        phone_hasher=PhoneHasher(pepper=b"p" * 32, key_version="v1"),
        cipher=PIIEnvelopeCipher(active_key=os.urandom(32), key_version="v1"),
    )


def test_parse_valid_event_and_tms_ndr_item() -> None:
    parsed = parse_tms_ndr_event(_sample_event())
    assert parsed.ndr_id == "NDR-SYN-1001"
    assert parsed.awb == "SYNAWB123456789"
    assert parsed.customer_phone_normalized == "+919876543210"
    assert parsed.preferred_language is None
    assert parsed.attempted_at.tzinfo is not None
    # Extra non-allowlisted item keys stripped.
    assert parsed.items_json == [{"sku": "SKU-1", "name": "Demo Item", "qty": 2}]
    # Sensitive fields hidden from repr().
    rendered = repr(parsed)
    for secret in ["9876543210", "Secret Heights", "SYNAWB123456789", "NDR-SYN-1001", "Mumbai"]:
        assert secret not in rendered

    # Works directly on TMSNdrItem wrapper from Phase 1.3.
    item = TMSNdrItem.model_validate(_sample_event())
    assert parse_tms_ndr_event(item).awb == "SYNAWB123456789"


@pytest.mark.parametrize(
    ("field", "value", "expected_code"),
    [
        ("ndr_id", "", "invalid_ndr_id"),
        ("awb", "../evil", "invalid_awb"),
        ("brand", "   ", "invalid_brand"),
        ("payment_mode", None, "invalid_payment_mode"),
        ("cod_amount", -1, "invalid_cod_amount"),
        ("cod_amount", True, "invalid_cod_amount"),
        ("reason_code", "", "invalid_reason_code"),
        ("attempt_no", 0, "invalid_attempt_no"),
        ("attempt_no", False, "invalid_attempt_no"),
        ("attempted_at", "2026-12-22T08:30:00", "invalid_attempted_at"),  # naive timestamp
        ("attempted_at", "not-a-date", "invalid_attempted_at"),
        ("customer", None, "missing_customer"),
        ("customer", {"name": "No Phone"}, "missing_customer_phone"),
        ("customer", {"phone": "   "}, "missing_customer_phone"),
        ("customer", {"phone": "abc-12345"}, "invalid_customer_phone"),
        ("items", "not-a-list", "invalid_items"),
        ("items", [{"sku": "X", "qty": -2}], "invalid_items"),
    ],
)
def test_parse_invalid_events_fail_closed_without_echoing_pii(
    field: str,
    value: object,
    expected_code: str,
) -> None:
    event = _sample_event(**{field: value})
    with pytest.raises(IngestionValidationError) as exc_info:
        parse_tms_ndr_event(event)
    assert exc_info.value.code == expected_code
    assert "abc-12345" not in str(exc_info.value)
    assert "9876543210" not in str(exc_info.value)
    assert "Secret Heights" not in str(exc_info.value)


def test_ingest_event_missing_phone_rejects_without_touching_db(
    caplog: pytest.LogCaptureFixture,
) -> None:
    formatter = JsonLogFormatter()
    caplog.set_level(logging.WARNING, logger="app.services.ingestion.service")
    service = _make_service()

    class ExplodingSession:
        def in_transaction(self) -> bool:
            raise AssertionError("DB must not be touched for rejected invalid input")

    res = service.ingest_event(
        ExplodingSession(),  # type: ignore[arg-type]
        tenant=TenantContext(tenant_id=uuid.uuid4()),
        raw_event=_sample_event(customer={"name": "Hidden Name", "phone": ""}),
        source=NdrSource.POLL,
    )
    assert res.outcome == IngestionOutcome.REJECTED
    assert res.rejection_code == "missing_customer_phone"
    assert res.contact_eligible is False

    combined = "\n".join(formatter.format(r) for r in caplog.records)
    assert "Hidden Name" not in combined
    assert "Secret Heights" not in combined
    assert "SYNAWB123456789" not in combined
    assert json.loads(formatter.format(caplog.records[0]))["context"]["rejection_code"] == "missing_customer_phone"
