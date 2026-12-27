"""Tests for Pydantic v2 API contract validation and sensitive-field exclusion.

All test inputs are strictly synthetic.
"""

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models.enums import (
    ActionStatus,
    ActionType,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
    OptOutConfirmationStatus,
)
from app.schemas import (
    ActionRequestSummary,
    ClientTargetProgress,
    ConversationDetailResponse,
    ConversationMessageResponse,
    ConversationStateSnapshot,
    DashboardMetricsResponse,
    EvalConversationCreateRequest,
    EvalConversationCreateResponse,
    EvalMessageItem,
    EvalMessageRequest,
    EvalMessageResponse,
    HumanTakeoverResponse,
    NdrEventSummary,
    OperationalRates,
    ShipmentDetailResponse,
)


def test_eval_conversation_create_contract_and_secret_masking() -> None:
    req = EvalConversationCreateRequest(awb="SYN-AWB-001", tms_api_key="synthetic-eval-key")
    assert req.awb == "SYN-AWB-001"
    assert "synthetic-eval-key" not in repr(req)
    assert "synthetic-eval-key" not in str(req)
    assert req.tms_api_key.get_secret_value() == "synthetic-eval-key"

    conv_id = uuid4()
    res = EvalConversationCreateResponse(
        conversation_id=conv_id,
        messages=[EvalMessageItem(text="Hello, please pick a delivery slot.")],
    )
    assert set(res.model_dump().keys()) == {"conversation_id", "messages"}
    assert res.model_dump()["messages"] == [{"text": "Hello, please pick a delivery slot."}]


def test_eval_message_contract() -> None:
    req = EvalMessageRequest(text="Tomorrow evening works")
    assert req.text == "Tomorrow evening works"

    res = EvalMessageResponse(messages=[EvalMessageItem(text="Confirmed for tomorrow evening.")])
    assert set(res.model_dump().keys()) == {"messages"}


def test_eval_requests_reject_blank_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        EvalConversationCreateRequest(awb="SYN-001", tms_api_key="   ")

    with pytest.raises(ValidationError):
        EvalConversationCreateRequest(awb="SYN-001", tms_api_key="k", extra_field="no")  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        EvalMessageRequest(text="")

    with pytest.raises(ValidationError):
        EvalMessageRequest(text="ok", is_eval=False)  # type: ignore[call-arg]


def test_response_schemas_exclude_sensitive_internal_fields() -> None:
    now = datetime.now(timezone.utc)
    raw_shipment = {
        "id": uuid4(),
        "awb": "SYN-AWB-100",
        "brand_name": "SampleBrand",
        "payment_mode": "COD",
        "cod_amount_inr": 899,
        "city": "Pune",
        "pincode_masked": "411***",
        "preferred_language": "en",
        "customer_phone_masked": "******3210",
        "customer_phone_enc": "SHOULD_NOT_LEAK_PHONE",
        "customer_phone_hash": "SHOULD_NOT_LEAK_HASH",
        "address_line1_enc": "SHOULD_NOT_LEAK_ADDR",
        "customer_name": "SHOULD_NOT_LEAK_NAME",
        "updated_at": now,
        "latest_ndr": NdrEventSummary(
            id=uuid4(),
            ndr_id="SYN-NDR-1",
            reason_code="CUSTOMER_NOT_REACHABLE",
            attempt_no=1,
            attempted_at=now,
            source=NdrSource.POLL,
        ),
        "latest_action": ActionRequestSummary(
            id=uuid4(),
            action_type=ActionType.REATTEMPT,
            revision_no=1,
            is_current=True,
            status=ActionStatus.SUCCEEDED,
            updated_at=now,
        ),
    }
    shipment = ShipmentDetailResponse.model_validate(raw_shipment)
    dumped_shipment = shipment.model_dump_json()
    for secret in [
        "SHOULD_NOT_LEAK_PHONE",
        "SHOULD_NOT_LEAK_HASH",
        "SHOULD_NOT_LEAK_ADDR",
        "SHOULD_NOT_LEAK_NAME",
    ]:
        assert secret not in dumped_shipment

    raw_msg = {
        "id": uuid4(),
        "sender_type": MessageSenderType.CUSTOMER,
        "message_purpose": MessagePurpose.INBOUND,
        "text": "<ADDRESS_LINE>, <PINCODE>",
        "body_raw": "SHOULD_NOT_LEAK_RAW_BODY",
        "suppression_id": uuid4(),
        "dispatch_status": DispatchStatus.DISPATCHED,
        "token_cost_inr": Decimal("0.0150"),
        "created_at": now,
    }
    msg = ConversationMessageResponse.model_validate(raw_msg)
    assert "SHOULD_NOT_LEAK_RAW_BODY" not in msg.model_dump_json()
    assert "suppression_id" not in msg.model_dump()

    detail = ConversationDetailResponse.model_validate(
        {
            "id": uuid4(),
            "awb": "SYN-AWB-100",
            "ndr_id": "SYN-NDR-1",
            "brand_name": "SampleBrand",
            "reason_code": "ADDRESS_ISSUE",
            "eval_tms_key_enc": "SHOULD_NOT_LEAK_EVAL_KEY",
            "state_snapshot": ConversationStateSnapshot(
                state=ConversationStateCode.HUMAN_HANDOFF,
                owner=ConversationOwner.HUMAN,
                owner_version=2,
                reminder_count=1,
                opt_out_confirmation_status=OptOutConfirmationStatus.NONE,
                updated_at=now,
            ),
            "messages": [msg],
            "started_at": now,
        }
    )
    assert "SHOULD_NOT_LEAK_EVAL_KEY" not in detail.model_dump_json()


def test_takeover_and_dashboard_contracts_validate_bounds() -> None:
    now = datetime.now(timezone.utc)
    takeover = HumanTakeoverResponse(
        conversation_id=uuid4(),
        owner=ConversationOwner.HUMAN,
        owner_version=3,
        state=ConversationStateCode.HUMAN_HANDOFF,
        cancelled_job_count=1,
        cancelled_outbox_message_count=1,
        in_flight_ai_message_warning=True,
        taken_over_at=now,
    )
    assert takeover.in_flight_ai_message_warning is True

    metrics = DashboardMetricsResponse(
        generated_at=now,
        total_ndrs=10,
        active_conversations=3,
        rescued_shipments=5,
        rto_confirmed=2,
        opted_out=1,
        human_handoff_queue=1,
        client_targets=ClientTargetProgress(cost_per_rescued_shipment_inr=Decimal("4.20")),
        operational_rates=OperationalRates(
            contact_rate=0.9,
            response_rate=0.7,
            recovery_rate=0.5,
            human_handoff_rate=0.1,
            opt_out_rate=0.1,
            failed_tms_action_rate=0.0,
        ),
    )
    assert metrics.client_targets.cost_target_inr == Decimal("10.00")

    with pytest.raises(ValidationError):
        OperationalRates(
            contact_rate=1.5,  # invalid > 1.0
            response_rate=0.5,
            recovery_rate=0.5,
            human_handoff_rate=0.1,
            opt_out_rate=0.0,
            failed_tms_action_rate=0.0,
        )
