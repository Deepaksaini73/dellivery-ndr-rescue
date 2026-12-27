"""Seed rich, strictly synthetic pilot demo NDR records into a non-eval tenant.

Usage (from backend/):
    python scripts/seed_local_demo.py --tenant-name dellivery-pilot

For an isolated Supabase/Render pilot-demo deployment ONLY (never an eval or
real-customer tenant), pass ``--allow-demo-in-production`` explicitly:
    python scripts/seed_local_demo.py --tenant-name dellivery-pilot --allow-demo-in-production

Safety invariants:
    - Refuses to run when APP_ENV is 'staging' or 'production' unless
      ``--allow-demo-in-production`` is explicitly supplied.
    - ALWAYS refuses to seed into an ``is_eval_tenant=true`` tenant.
    - Strictly synthetic placeholder data — zero real customer PII, zero TMS
      calls, zero Gemini calls.
    - Idempotent via deterministic synthetic NDR IDs / AWBs.
    - Uses accurate message purposes/sender types/timestamps so every analytics
      card (Contact Rate, Response Rate, Resolution Time, Dispatch Latency,
      AI Token Cost, Trends, Breakdowns, Activity Feed) reflects real SQL
      aggregations over the seeded cohort.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from app.core.config import get_settings
from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.hashing import compute_payload_hash
from app.db.session import get_session_factory
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
    TimelineActor,
    TmsOptOutStatus,
)
from app.models.shipment import ShipmentTimeline
from app.models.tenant import CustomerSuppression, Tenant
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService

IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _next_non_sunday_ist(base_utc: datetime, offset_days: int) -> str:
    d = base_utc.astimezone(IST_TZ).date() + timedelta(days=offset_days)
    if d.weekday() == 6:
        d = d + timedelta(days=1)
    return d.isoformat()


def _build_demo_scenarios(now: datetime) -> list[dict[str, Any]]:
    """18 strictly synthetic pilot scenarios across all states, languages & reasons."""
    return [
        # --- 5 RESOLVED verified recoveries (reattempt + address_update) ---
        {
            "ndr_id": "DEMO-NDR-001",
            "awb": "DEMOAWB0001",
            "brand": "UrbanStyle",
            "city": "Jaipur",
            "pincode": "302001",
            "line1": "Flat 101 Demo Lane",
            "cod_amount": 899,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Customer did not answer call",
            "attempt_no": 1,
            "age_hours": 14,
            "language": "hinglish",
            "item": ("Cotton Kurta", 1, "SKU-DEMO-01"),
            "scenario": "resolved_reattempt",
            "customer_msg": "Kal evening deliver kar do please",
            "ai_reply": "Aapka delivery reattempt schedule ho gaya hai.",
            "token_cost_inr": Decimal("0.2100"),
            "dispatch_delay_min": 4,
            "resolve_min": 9,
        },
        {
            "ndr_id": "DEMO-NDR-002",
            "awb": "DEMOAWB0002",
            "brand": "HomeNest",
            "city": "Pune",
            "pincode": "411001",
            "line1": "House 22 Sample Rd",
            "cod_amount": 1249,
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Landmark missing",
            "attempt_no": 2,
            "age_hours": 36,
            "language": "en",
            "item": ("Ceramic Mug Set", 1, "SKU-DEMO-02"),
            "scenario": "resolved_address",
            "customer_msg": "Updated address: Flat 8, Sample Plaza, near Metro Gate, Pune 411001",
            "ai_reply": "Your updated delivery address has been verified and saved in the delivery system.",
            "token_cost_inr": Decimal("0.2900"),
            "dispatch_delay_min": 6,
            "resolve_min": 14,
        },
        {
            "ndr_id": "DEMO-NDR-003",
            "awb": "DEMOAWB0003",
            "brand": "FitPulse",
            "city": "Bengaluru",
            "pincode": "560001",
            "line1": "Apt 4B Demo Heights",
            "cod_amount": 1999,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Phone switched off",
            "attempt_no": 1,
            "age_hours": 60,
            "language": "en",
            "item": ("Running Socks Pack", 2, "SKU-DEMO-03"),
            "scenario": "resolved_reattempt",
            "customer_msg": "Please deliver tomorrow morning",
            "ai_reply": "Your delivery reattempt has been scheduled for the morning slot.",
            "token_cost_inr": Decimal("0.1800"),
            "dispatch_delay_min": 3,
            "resolve_min": 7,
        },
        {
            "ndr_id": "DEMO-NDR-004",
            "awb": "DEMOAWB0004",
            "brand": "GlowKart",
            "city": "Lucknow",
            "pincode": "226001",
            "line1": "Plot 7 Demo Colony",
            "cod_amount": 649,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Call not picked",
            "attempt_no": 1,
            "age_hours": 96,
            "language": "hi",
            "item": ("Herbal Face Wash", 2, "SKU-DEMO-04"),
            "scenario": "resolved_reattempt",
            "customer_msg": "कल दोपहर में डिलीवरी कर दीजिए",
            "ai_reply": "आपकी डिलीवरी पुनः प्रयास के लिए दोपहर के स्लॉट में शेड्यूल कर दी गई है।",
            "token_cost_inr": Decimal("0.2400"),
            "dispatch_delay_min": 5,
            "resolve_min": 11,
        },
        {
            "ndr_id": "DEMO-NDR-005",
            "awb": "DEMOAWB0005",
            "brand": "DesiCraft",
            "city": "Delhi",
            "pincode": "110001",
            "line1": "Block C Demo Nagar",
            "cod_amount": 1599,
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Incomplete house number",
            "attempt_no": 1,
            "age_hours": 144,
            "language": "hinglish",
            "item": ("Block Print Dupatta", 1, "SKU-DEMO-05"),
            "scenario": "resolved_address",
            "customer_msg": "Flat 14, Block C, near Shiv Mandir, Delhi 110001",
            "ai_reply": "Aapka updated delivery address verify hokar delivery system mein save ho gaya hai.",
            "token_cost_inr": Decimal("0.2700"),
            "dispatch_delay_min": 7,
            "resolve_min": 16,
        },
        # --- 2 WAITING_FOR_CUSTOMER (PREPAID_PENDING — payment link issued, still pending) ---
        {
            "ndr_id": "DEMO-NDR-006",
            "awb": "DEMOAWB0006",
            "brand": "GlowKart",
            "city": "Mumbai",
            "pincode": "400001",
            "line1": "Room 12 Demo Residency",
            "cod_amount": 749,
            "reason_code": "COD_NOT_READY",
            "courier_remark": "Asked for online payment link",
            "attempt_no": 1,
            "age_hours": 18,
            "language": "hinglish",
            "item": ("Vitamin C Serum", 1, "SKU-DEMO-06"),
            "scenario": "prepaid_pending",
            "customer_msg": "Online payment link bhej do",
            "ai_reply": "Aapka payment link generate ho gaya hai. Payment abhi pending hai.",
            "token_cost_inr": Decimal("0.2200"),
            "dispatch_delay_min": 4,
            "resolve_min": None,
        },
        {
            "ndr_id": "DEMO-NDR-007",
            "awb": "DEMOAWB0007",
            "brand": "UrbanStyle",
            "city": "Ahmedabad",
            "pincode": "380001",
            "line1": "House 9 Demo Society",
            "cod_amount": 1199,
            "reason_code": "COD_NOT_READY",
            "courier_remark": "Cash unavailable at doorstep",
            "attempt_no": 1,
            "age_hours": 72,
            "language": "en",
            "item": ("Linen Shirt", 1, "SKU-DEMO-07"),
            "scenario": "prepaid_pending",
            "customer_msg": "Yes, please send the prepaid payment link",
            "ai_reply": "Your payment link has been generated. Payment is still pending.",
            "token_cost_inr": Decimal("0.2000"),
            "dispatch_delay_min": 5,
            "resolve_min": None,
        },
        # --- 2 Open AI cases (COLLECTING_INFORMATION — ready for human takeover test) ---
        {
            "ndr_id": "DEMO-NDR-008",
            "awb": "DEMOAWB0008",
            "brand": "HomeNest",
            "city": "Hyderabad",
            "pincode": "500001",
            "line1": "Villa 5 Demo Enclave",
            "cod_amount": 1899,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Busy tone on delivery call",
            "attempt_no": 1,
            "age_hours": 4,
            "language": "hinglish",
            "item": ("Bamboo Desk Organizer", 1, "SKU-DEMO-08"),
            "scenario": "open_collecting",
            "customer_msg": "Kal shaam ko available rahunga",
            "ai_reply": "Badhiya — kal ka din note kar liya! Afternoon ya Evening slot confirm karein?",
            "token_cost_inr": Decimal("0.1900"),
            "dispatch_delay_min": 3,
            "resolve_min": None,
        },
        {
            "ndr_id": "DEMO-NDR-009",
            "awb": "DEMOAWB0009",
            "brand": "TechLite",
            "city": "Noida",
            "pincode": "201301",
            "line1": "Sector 18 Demo Park",
            "cod_amount": 2199,
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Gate closed / missing landmark",
            "attempt_no": 1,
            "age_hours": 22,
            "language": "en",
            "item": ("USB-C Hub", 1, "SKU-DEMO-09"),
            "scenario": "open_collecting",
            "customer_msg": "I want to update my delivery address",
            "ai_reply": "To update your delivery address, please provide house/flat line, landmark, city, and 6-digit pincode.",
            "token_cost_inr": Decimal("0.1700"),
            "dispatch_delay_min": 4,
            "resolve_min": None,
        },
        # --- 1 UNKNOWN action (ACTION_IN_PROGRESS — ready for MANAGER/ADMIN manual resolution!) ---
        {
            "ndr_id": "DEMO-NDR-010",
            "awb": "DEMOAWB0010",
            "brand": "HomeNest",
            "city": "Pune",
            "pincode": "411004",
            "line1": "House 31 Demo Marg",
            "cod_amount": 1399,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Customer requested evening callback",
            "attempt_no": 2,
            "age_hours": 10,
            "language": "en",
            "item": ("Steel Water Bottle", 2, "SKU-DEMO-10"),
            "scenario": "unknown_action",
            "customer_msg": "Please reschedule for tomorrow evening",
            "ai_reply": "Your delivery update request is currently being processed. We will confirm once it is verified.",
            "token_cost_inr": Decimal("0.2300"),
            "dispatch_delay_min": 5,
            "resolve_min": None,
        },
        # --- 1 FAILED reattempt write (keeps Reattempt Action Success Rate realistic!) ---
        {
            "ndr_id": "DEMO-NDR-011",
            "awb": "DEMOAWB0011",
            "brand": "FitPulse",
            "city": "Indore",
            "pincode": "452001",
            "line1": "Plot 19 Demo Avenue",
            "cod_amount": 1499,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Unreachable on both attempts",
            "attempt_no": 2,
            "age_hours": 120,
            "language": "hi",
            "item": ("Resistance Bands Kit", 1, "SKU-DEMO-11"),
            "scenario": "failed_reattempt",
            "customer_msg": "कृपया कल सुबह डिलीवरी भेजें",
            "ai_reply": "हम यह अपडेट स्वतः पूरा नहीं कर सके। हमारी टीम इसकी समीक्षा कर आपकी सहायता करेगी।",
            "token_cost_inr": Decimal("0.2500"),
            "dispatch_delay_min": 6,
            "resolve_min": None,
        },
        # --- 2 HUMAN_HANDOFF (1 Tamil fail-closed + 1 customer requested human) ---
        {
            "ndr_id": "DEMO-NDR-012",
            "awb": "DEMOAWB0012",
            "brand": "DesiCraft",
            "city": "Chennai",
            "pincode": "600001",
            "line1": "Door 11 Demo Street",
            "cod_amount": 949,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Regional language requested",
            "attempt_no": 1,
            "age_hours": 8,
            "language": "ta",
            "item": ("Handloom Towel Set", 1, "SKU-DEMO-12"),
            "scenario": "human_handoff_ta",
            "customer_msg": "நாளை மாலை டெலிவரி செய்யவும்",
            "ai_reply": "உங்கள் செய்தியைத் துல்லியமாகக் கையாள தானியங்கி பதில்களை நிறுத்தி எங்கள் குழுவிற்கு மாற்றியுள்ளேன்.",
            "token_cost_inr": None,  # Safely skipped Gemini (Tamil fail-closed!)
            "dispatch_delay_min": 4,
            "resolve_min": None,
        },
        {
            "ndr_id": "DEMO-NDR-013",
            "awb": "DEMOAWB0013",
            "brand": "UrbanStyle",
            "city": "Jaipur",
            "pincode": "302017",
            "line1": "Lane 3 Demo Colony",
            "cod_amount": 1649,
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Customer asked for discount/callback",
            "attempt_no": 2,
            "age_hours": 48,
            "language": "hinglish",
            "item": ("Denim Jacket", 1, "SKU-DEMO-13"),
            "scenario": "human_handoff_customer",
            "customer_msg": "I want to talk to a human agent please",
            "ai_reply": "Bilkul — maine automated replies rok diye hain aur yeh chat humari operations team ko handover kar di hai.",
            "token_cost_inr": Decimal("0.1800"),
            "dispatch_delay_min": 4,
            "resolve_min": None,
        },
        # --- 2 RTO_CONFIRMED ---
        {
            "ndr_id": "DEMO-NDR-014",
            "awb": "DEMOAWB0014",
            "brand": "TechLite",
            "city": "Surat",
            "pincode": "395001",
            "line1": "Flat 404 Demo Residency",
            "cod_amount": 2599,
            "reason_code": "CONSIGNEE_REFUSED",
            "courier_remark": "Customer denied placing order",
            "attempt_no": 1,
            "age_hours": 168,
            "language": "en",
            "item": ("Bluetooth Earbuds", 1, "SKU-DEMO-14"),
            "scenario": "rto_confirmed",
            "customer_msg": "I never ordered this, please confirm RTO",
            "ai_reply": "Your shipment has been marked for Return to Origin (RTO) as requested.",
            "token_cost_inr": Decimal("0.2000"),
            "dispatch_delay_min": 5,
            "resolve_min": 12,
        },
        {
            "ndr_id": "DEMO-NDR-015",
            "awb": "DEMOAWB0015",
            "brand": "UrbanStyle",
            "city": "Kanpur",
            "pincode": "208001",
            "line1": "House 6 Demo Lane",
            "cod_amount": 799,
            "reason_code": "CONSIGNEE_REFUSED",
            "courier_remark": "Refused at doorstep",
            "attempt_no": 2,
            "age_hours": 216,
            "language": "hi",
            "item": ("Printed T-Shirt", 1, "SKU-DEMO-15"),
            "scenario": "rto_confirmed",
            "customer_msg": "मुझे यह ऑर्डर नहीं चाहिए, वापस भेज दें",
            "ai_reply": "आपके अनुरोध के अनुसार शिपमेंट को Return to Origin (RTO) चिह्नित कर दिया गया है।",
            "token_cost_inr": Decimal("0.2200"),
            "dispatch_delay_min": 6,
            "resolve_min": 15,
        },
        # --- 2 OPTED_OUT (STOP suppression active) ---
        {
            "ndr_id": "DEMO-NDR-016",
            "awb": "DEMOAWB0016",
            "brand": "GlowKart",
            "city": "Patna",
            "pincode": "800001",
            "line1": "House 15 Demo Road",
            "cod_amount": 549,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Customer requested no messages",
            "attempt_no": 1,
            "age_hours": 84,
            "language": "en",
            "item": ("Lip Balm Duo", 1, "SKU-DEMO-16"),
            "scenario": "opted_out",
            "customer_msg": "STOP",
            "ai_reply": "You have been opted out of automated delivery messages.",
            "token_cost_inr": None,  # Handled deterministically before Gemini!
            "dispatch_delay_min": 2,
            "resolve_min": None,
        },
        {
            "ndr_id": "DEMO-NDR-017",
            "awb": "DEMOAWB0017",
            "brand": "HomeNest",
            "city": "Bhopal",
            "pincode": "462001",
            "line1": "Plot 3 Demo Park",
            "cod_amount": 999,
            "reason_code": "COD_NOT_READY",
            "courier_remark": "Opt-out requested via Hinglish",
            "attempt_no": 1,
            "age_hours": 264,
            "language": "hinglish",
            "item": ("Table Lamp", 1, "SKU-DEMO-17"),
            "scenario": "opted_out",
            "customer_msg": "Msg bhejna band karo",
            "ai_reply": "Aapko automated delivery messages se unsubscribe kar diya gaya hai.",
            "token_cost_inr": None,
            "dispatch_delay_min": 3,
            "resolve_min": None,
        },
        # --- 1 NO_REPLY escalated after single reminder ---
        {
            "ndr_id": "DEMO-NDR-018",
            "awb": "DEMOAWB0018",
            "brand": "FitPulse",
            "city": "Nagpur",
            "pincode": "440001",
            "line1": "Flat 2 Demo Court",
            "cod_amount": 1099,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "No response after outreach and reminder",
            "attempt_no": 2,
            "age_hours": 300,
            "language": "en",
            "item": ("Yoga Strap", 1, "SKU-DEMO-18"),
            "scenario": "no_reply",
            "customer_msg": None,
            "ai_reply": "Quick reminder: please share your preferred delivery date and slot, or reply STOP to opt out.",
            "token_cost_inr": None,
            "dispatch_delay_min": 8,
            "resolve_min": None,
        },
        # --- 2 CONTACT_PENDING (freshly ingested, outreach not yet dispatched -> organic Contact Rate!) ---
        {
            "ndr_id": "DEMO-NDR-019",
            "awb": "DEMOAWB0019",
            "brand": "TechLite",
            "city": "Kolkata",
            "pincode": "700001",
            "line1": "Floor 2 Demo Complex",
            "cod_amount": 1449,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "First attempt missed; queued for outreach",
            "attempt_no": 1,
            "age_hours": 1,
            "language": "en",
            "item": ("Wireless Mouse", 1, "SKU-DEMO-19"),
            "scenario": "contact_pending",
            "customer_msg": None,
            "ai_reply": None,
            "token_cost_inr": None,
            "dispatch_delay_min": 0,
            "resolve_min": None,
        },
        {
            "ndr_id": "DEMO-NDR-020",
            "awb": "DEMOAWB0020",
            "brand": "DesiCraft",
            "city": "Jaipur",
            "pincode": "302004",
            "line1": "House 18 Demo Enclave",
            "cod_amount": 849,
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Pending initial WhatsApp outreach",
            "attempt_no": 1,
            "age_hours": 2,
            "language": "hinglish",
            "item": ("Handcrafted Notebook Set", 2, "SKU-DEMO-20"),
            "scenario": "contact_pending",
            "customer_msg": None,
            "ai_reply": None,
            "token_cost_inr": None,
            "dispatch_delay_min": 0,
            "resolve_min": None,
        },
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed synthetic NDR pilot demo records.")
    parser.add_argument("--tenant-name", required=True, help="Existing non-eval tenant name (e.g. dellivery-pilot)")
    parser.add_argument(
        "--allow-demo-in-production",
        action="store_true",
        help="Explicit opt-in for seeding an isolated pilot-demo tenant in staging/production.",
    )
    args = parser.parse_args()

    settings = get_settings()
    if settings.app_env in ("staging", "production") and not args.allow_demo_in_production:
        print(
            "Refusing to seed synthetic demo data in staging or production "
            "(pass --allow-demo-in-production explicitly only for an isolated demo tenant).",
            file=sys.stderr,
        )
        return 1

    cipher = PIIEnvelopeCipher.from_settings(settings)
    hasher = PhoneHasher.from_settings(settings)
    sf = get_session_factory()
    now = datetime.now(timezone.utc)

    with sf() as session:
        tenant = session.execute(select(Tenant).where(Tenant.name == args.tenant_name)).scalar_one_or_none()
        if tenant is None:
            print(f"Tenant '{args.tenant_name}' not found. Provision an admin first.", file=sys.stderr)
            return 1
        if tenant.is_eval_tenant:
            print("Refusing to seed live demo records into an eval tenant.", file=sys.stderr)
            return 1
        tid = tenant.id

    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    scenarios = _build_demo_scenarios(now)

    created = 0
    skipped = 0
    for idx, sc in enumerate(scenarios, start=1):
        attempted_at = now - timedelta(hours=sc["age_hours"])
        phone = f"90000000{idx:02d}"
        item_name, item_qty, item_sku = sc["item"]
        raw_event = {
            "ndr_id": sc["ndr_id"],
            "awb": sc["awb"],
            "brand": sc["brand"],
            "payment_mode": "COD",
            "cod_amount": sc["cod_amount"],
            "reason_code": sc["reason_code"],
            "courier_remark": sc["courier_remark"],
            "attempt_no": sc["attempt_no"],
            "attempted_at": attempted_at.isoformat(),
            "customer": {"phone": phone, "preferred_language": sc["language"]},
            "address": {"city": sc["city"], "pincode": sc["pincode"], "line1": sc["line1"]},
            "items": [{"name": item_name, "qty": item_qty, "sku": item_sku}],
        }

        with sf() as session:
            ir = ing.ingest_event(
                session,
                tenant=TenantContext(tenant_id=tid, is_eval=False, channel="whatsapp_sim"),
                raw_event=raw_event,
                source=NdrSource.POLL,
            )
            if not (ir.conversation_id and ir.ndr_event_id and ir.shipment_id and ir.outcome.value == "INGESTED"):
                skipped += 1
                continue

            created += 1
            kind = sc["scenario"]
            dispatch_started_at = attempted_at + timedelta(minutes=sc["dispatch_delay_min"])
            inbound_at = dispatch_started_at + timedelta(minutes=3)
            reply_at = inbound_at + timedelta(minutes=1)
            resolved_at = (
                attempted_at + timedelta(minutes=sc["resolve_min"])
                if sc["resolve_min"] is not None
                else None
            )

            with session.begin():
                conv = session.execute(
                    select(Conversation).where(Conversation.id == ir.conversation_id)
                ).scalar_one()
                st = session.execute(
                    select(ConversationState).where(ConversationState.conversation_id == ir.conversation_id)
                ).scalar_one()

                conv.started_at = attempted_at + timedelta(minutes=1)
                conv.detected_language = sc["language"]
                conv.resolved_at = resolved_at

                # Initial outbound AI greeting (skipped for CONTACT_PENDING so Contact Rate is organic!).
                if kind != "contact_pending":
                    session.add(
                        Message(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            conversation_id=ir.conversation_id,
                            sender_type=MessageSenderType.AI.value,
                            message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                            body_raw="Hi! Sorry we missed you on your recent delivery attempt. How would you like to proceed?",
                            body_redacted="Hi! Sorry we missed you on your recent delivery attempt. How would you like to proceed?",
                            language=sc["language"],
                            dispatch_status=DispatchStatus.DISPATCHED.value,
                            dispatch_started_at=dispatch_started_at,
                            created_at=dispatch_started_at,
                        )
                    )

                # Customer inbound reply (carries ai_meta_json & token_cost_inr for AI Cost widget).
                if sc["customer_msg"] is not None:
                    ai_meta = (
                        {
                            "provider_outcome": "OK",
                            "language": sc["language"],
                            "demo_seed": True,
                        }
                        if sc["token_cost_inr"] is not None
                        else {"demo_seed": True}
                    )
                    session.add(
                        Message(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            conversation_id=ir.conversation_id,
                            sender_type=MessageSenderType.CUSTOMER.value,
                            message_purpose=MessagePurpose.INBOUND.value,
                            body_raw=sc["customer_msg"],
                            body_redacted=sc["customer_msg"] if kind not in ("resolved_address",) else "[ADDRESS]",
                            language=sc["language"],
                            dispatch_status=None,
                            ai_meta_json=ai_meta,
                            token_cost_inr=sc["token_cost_inr"],
                            created_at=inbound_at,
                        )
                    )

                # For OPT_OUT_CONFIRMATION, create/find CustomerSuppression FIRST so
                # ck_messages_suppression_id_scoped_to_opt_out_conf is always satisfied.
                opt_out_suppression_id: uuid.UUID | None = None
                if kind == "opted_out":
                    phone_hash = hasher.hash_phone(phone)
                    existing_sup = session.execute(
                        select(CustomerSuppression).where(
                            CustomerSuppression.tenant_id == tid,
                            CustomerSuppression.phone_hash == phone_hash,
                        )
                    ).scalar_one_or_none()
                    if existing_sup is None:
                        existing_sup = CustomerSuppression(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            phone_hash=phone_hash,
                            source="stop_keyword",
                            awb=sc["awb"],
                            tms_opt_out_status=TmsOptOutStatus.SUCCEEDED.value,
                            created_at=inbound_at,
                        )
                        session.add(existing_sup)
                        session.flush()
                    opt_out_suppression_id = existing_sup.id

                # Follow-up AI/SYSTEM response (skipped when ai_reply is None, e.g. CONTACT_PENDING).
                if sc["ai_reply"] is not None:
                    reply_purpose = (
                        MessagePurpose.REMINDER.value
                        if kind == "no_reply"
                        else (
                            MessagePurpose.OPT_OUT_CONFIRMATION.value
                            if kind == "opted_out"
                            else MessagePurpose.NORMAL_RECOVERY.value
                        )
                    )
                    session.add(
                        Message(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            conversation_id=ir.conversation_id,
                            sender_type=(
                                MessageSenderType.SYSTEM.value
                                if kind == "opted_out"
                                else MessageSenderType.AI.value
                            ),
                            message_purpose=reply_purpose,
                            suppression_id=opt_out_suppression_id,
                            body_raw=sc["ai_reply"],
                            body_redacted=sc["ai_reply"],
                            language=sc["language"],
                            dispatch_status=DispatchStatus.DISPATCHED.value,
                            dispatch_started_at=reply_at,
                            created_at=reply_at,
                        )
                    )

                # Base allowlisted timeline event.
                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=tid,
                        shipment_id=ir.shipment_id,
                        ndr_event_id=ir.ndr_event_id,
                        event_type="NDR_INGESTED",
                        actor=TimelineActor.TMS.value,
                        summary="Synthetic pilot NDR ingested.",
                        metadata_json={"demo": True},
                        created_at=attempted_at,
                    )
                )

                def _add_action(
                    action_type: ActionType,
                    status: ActionStatus,
                    ver_status: ActionVerificationStatus,
                    payload: dict[str, Any],
                    error_code: str | None = None,
                    action_ts: datetime | None = None,
                ) -> None:
                    ts = action_ts or reply_at
                    session.add(
                        ActionRequest(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            ndr_event_id=ir.ndr_event_id,
                            conversation_id=ir.conversation_id,
                            action_type=action_type.value,
                            business_intent_id=f"demo-{action_type.value}-{ir.ndr_event_id.hex}",
                            revision_no=1,
                            is_current=True,
                            payload_json=payload,
                            payload_hash=compute_payload_hash(payload),
                            idempotency_key=f"demo-idem-{action_type.value}-{ir.ndr_event_id.hex}",
                            status=status.value,
                            verification_status=ver_status.value,
                            error_code=error_code,
                            created_at=ts,
                            updated_at=ts,
                        )
                    )

                def _add_timeline(event_type: str, actor: TimelineActor, summary: str, ts: datetime) -> None:
                    session.add(
                        ShipmentTimeline(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            shipment_id=ir.shipment_id,
                            ndr_event_id=ir.ndr_event_id,
                            event_type=event_type,
                            actor=actor.value,
                            summary=summary,
                            metadata_json={"demo": True},
                            created_at=ts,
                        )
                    )

                if kind == "resolved_reattempt":
                    st.state = ConversationStateCode.RESOLVED.value
                    payload = {"date": _next_non_sunday_ist(now, 1), "slot": "evening" if sc["language"] == "hinglish" else "morning"}
                    _add_action(ActionType.REATTEMPT, ActionStatus.SUCCEEDED, ActionVerificationStatus.VERIFIED, payload, action_ts=resolved_at)
                    _add_timeline("ACTION_REVISION_CREATED", TimelineActor.AI, "Synthetic reattempt queued.", inbound_at + timedelta(seconds=30))
                    _add_timeline("ACTION_SUCCEEDED", TimelineActor.TMS, "Synthetic reattempt verified.", resolved_at or reply_at)

                elif kind == "resolved_address":
                    st.state = ConversationStateCode.RESOLVED.value
                    payload = {
                        "line1": sc["line1"],
                        "landmark": "Near Demo Gate",
                        "city": sc["city"],
                        "pincode": sc["pincode"],
                    }
                    _add_action(ActionType.ADDRESS_UPDATE, ActionStatus.SUCCEEDED, ActionVerificationStatus.VERIFIED, payload, action_ts=resolved_at)
                    _add_timeline("ACTION_REVISION_CREATED", TimelineActor.AI, "Synthetic address update queued.", inbound_at + timedelta(seconds=30))
                    _add_timeline("ACTION_SUCCEEDED", TimelineActor.TMS, "Synthetic address update verified.", resolved_at or reply_at)

                elif kind == "prepaid_pending":
                    st.state = ConversationStateCode.WAITING_FOR_CUSTOMER.value
                    _add_action(ActionType.PREPAID, ActionStatus.SUCCEEDED, ActionVerificationStatus.VERIFIED, {"mode": "prepaid"})
                    _add_timeline("ACTION_SUCCEEDED", TimelineActor.TMS, "Synthetic prepaid payment link issued.", reply_at)

                elif kind == "open_collecting":
                    st.state = ConversationStateCode.COLLECTING_INFORMATION.value

                elif kind == "unknown_action":
                    st.state = ConversationStateCode.ACTION_IN_PROGRESS.value
                    payload = {"date": _next_non_sunday_ist(now, 2), "slot": "evening"}
                    _add_action(
                        ActionType.REATTEMPT,
                        ActionStatus.UNKNOWN,
                        ActionVerificationStatus.UNVERIFIED,
                        payload,
                        error_code="simulated_ambiguous_timeout",
                    )
                    _add_timeline("ACTION_OUTCOME_UNKNOWN", TimelineActor.TMS, "Synthetic ambiguous timeout awaiting reconciliation.", reply_at)

                elif kind == "failed_reattempt":
                    st.state = ConversationStateCode.HUMAN_HANDOFF.value
                    payload = {"date": _next_non_sunday_ist(now, 1), "slot": "morning"}
                    _add_action(
                        ActionType.REATTEMPT,
                        ActionStatus.FAILED,
                        ActionVerificationStatus.UNVERIFIED,
                        payload,
                        error_code="simulated_tms_500_terminal",
                    )
                    _add_timeline("ACTION_FAILED", TimelineActor.TMS, "Synthetic reattempt failed; escalated.", reply_at)

                elif kind in ("human_handoff_ta", "human_handoff_customer"):
                    st.state = ConversationStateCode.HUMAN_HANDOFF.value
                    st.owner = ConversationOwner.HUMAN.value
                    _add_timeline("HUMAN_TAKEOVER", TimelineActor.AI, "Synthetic escalation to operations team.", reply_at)

                elif kind == "rto_confirmed":
                    st.state = ConversationStateCode.RTO_CONFIRMED.value
                    _add_action(
                        ActionType.RTO,
                        ActionStatus.SUCCEEDED,
                        ActionVerificationStatus.VERIFIED,
                        {"reason": sc["courier_remark"]},
                        action_ts=resolved_at,
                    )
                    _add_timeline("ACTION_SUCCEEDED", TimelineActor.TMS, "Synthetic RTO instruction verified.", resolved_at or reply_at)

                elif kind == "opted_out":
                    st.state = ConversationStateCode.OPTED_OUT.value
                    _add_timeline("CUSTOMER_OPTED_OUT", TimelineActor.CUSTOMER, "Synthetic customer opted out via STOP.", inbound_at)

                elif kind == "no_reply":
                    st.state = ConversationStateCode.NO_REPLY.value
                    st.reminder_count = 1
                    _add_timeline("NO_REPLY_ESCALATED", TimelineActor.SYSTEM, "Synthetic no-reply escalated after single reminder.", reply_at)

                elif kind == "contact_pending":
                    st.state = ConversationStateCode.CONTACT_PENDING.value

    print(
        f"Seeded {created} new synthetic pilot demo NDR record(s) into tenant '{args.tenant_name}' "
        f"(skipped {skipped} already present)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
