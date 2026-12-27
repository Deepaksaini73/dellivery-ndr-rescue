"""PostgreSQL 18 integration tests for Phase 4.3B.2 analytics API endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import (
    ROLE_PERMISSIONS,
    OperatorRole,
    get_auth_settings,
    get_auth_signing_secret,
    hash_opaque_token,
)
from app.core.config import Settings
from app.core.hashing import compute_payload_hash
from app.core.passwords import hash_password
from app.main import create_app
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
)
from app.models.operator import Operator, OperatorSession
from app.models.ops import AuditLog
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import Tenant

_AUTH_SECRET = "test-analytics-api-secret-key-min-32"
_ALLOWED_ORIGIN = "http://localhost:3000"
_PASSWORD = "AnalyticsTest!Password9"
_NOW = datetime.now(timezone.utc)

_ALL_ENDPOINTS = (
    "/api/v1/metrics",
    "/api/v1/metrics/overview",
    "/api/v1/metrics/performance",
    "/api/v1/metrics/trends",
    "/api/v1/metrics/breakdown",
    "/api/v1/metrics/activity",
)


@pytest.fixture()
def pg_session_factory():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        yield None
        return
    engine = create_engine(url, future=True)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _make_client(pg_session_factory) -> tuple[TestClient, Settings]:
    settings = Settings(app_env="test", cors_origins=_ALLOWED_ORIGIN)
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app), settings


def _seed_operator_and_login(
    pg_session_factory,
    *,
    tenant_id: uuid.UUID,
    role: OperatorRole,
) -> tuple[TestClient, Settings, str]:
    email = f"{role.value.lower()}-{uuid.uuid4().hex[:6]}@example.test"
    with pg_session_factory() as db:
        with db.begin():
            db.add(
                Operator(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    email=email,
                    full_name=f"Test {role.value}",
                    password_hash=hash_password(_PASSWORD),
                    role=role.value,
                    is_active=True,
                )
            )
    client, settings = _make_client(pg_session_factory)
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": _PASSWORD},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert resp.status_code == 200
    cookie = resp.cookies.get(settings.session_cookie_name)
    assert cookie
    return client, settings, cookie


def _seed_live_and_eval_data(pg_session_factory, tid_a: uuid.UUID, tid_b: uuid.UUID) -> str:
    start_a = _NOW - timedelta(days=2)
    attempted_a = start_a - timedelta(minutes=12)
    awb_live = f"AWBLIVE{uuid.uuid4().hex[:8].upper()}"

    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid_a, name=f"ma-{tid_a.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=tid_b, name=f"mb-{tid_b.hex[:8]}", is_eval_tenant=False))
            db.flush()

            # Tenant A live resolved case with verified reattempt, dispatched outreach, inbound after dispatch, priced AI turn.
            s1, n1, c1 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            db.add(
                Shipment(
                    id=s1,
                    tenant_id=tid_a,
                    awb=awb_live,
                    brand_name="LiveBrand",
                    payment_mode="COD",
                    cod_amount_inr=1200,
                    customer_phone_hash=uuid.uuid4().hex,
                )
            )
            db.flush()
            db.add(
                NdrEvent(
                    id=n1,
                    tenant_id=tid_a,
                    shipment_id=s1,
                    ndr_id=f"NDR-{awb_live}",
                    reason_code="ADDRESS_ISSUE",
                    attempt_no=1,
                    attempted_at=attempted_a,
                    source=NdrSource.WEBHOOK.value,
                )
            )
            db.flush()
            db.add(
                Conversation(
                    id=c1,
                    tenant_id=tid_a,
                    shipment_id=s1,
                    ndr_event_id=n1,
                    is_eval=False,
                    detected_language="hinglish",
                    started_at=start_a,
                    resolved_at=start_a + timedelta(minutes=25),
                )
            )
            db.flush()
            db.add(
                ConversationState(
                    conversation_id=c1,
                    state=ConversationStateCode.RESOLVED.value,
                    owner=ConversationOwner.AI.value,
                )
            )
            payload1 = {"date": (_NOW + timedelta(days=1)).date().isoformat(), "slot": "morning"}
            act1 = uuid.uuid4()
            db.add(
                ActionRequest(
                    id=act1,
                    tenant_id=tid_a,
                    ndr_event_id=n1,
                    conversation_id=c1,
                    action_type=ActionType.REATTEMPT.value,
                    business_intent_id=f"intent-{act1.hex}",
                    revision_no=1,
                    is_current=True,
                    payload_json=payload1,
                    payload_hash=compute_payload_hash(payload1),
                    idempotency_key=f"act-{act1.hex}",
                    status=ActionStatus.SUCCEEDED.value,
                    verification_status=ActionVerificationStatus.VERIFIED.value,
                )
            )
            db.add(
                Message(
                    id=uuid.uuid4(),
                    tenant_id=tid_a,
                    conversation_id=c1,
                    sender_type=MessageSenderType.AI.value,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                    dispatch_status=DispatchStatus.DISPATCHED.value,
                    created_at=start_a + timedelta(minutes=1),
                    dispatch_started_at=start_a + timedelta(minutes=2),
                )
            )
            db.add(
                Message(
                    id=uuid.uuid4(),
                    tenant_id=tid_a,
                    conversation_id=c1,
                    sender_type=MessageSenderType.CUSTOMER.value,
                    message_purpose=MessagePurpose.INBOUND.value,
                    dispatch_status=None,
                    created_at=start_a + timedelta(minutes=5),
                    ai_meta_json={"provider_outcome": "OK"},
                    token_cost_inr=Decimal("1.2500"),
                )
            )
            db.add(
                ShipmentTimeline(
                    tenant_id=tid_a,
                    shipment_id=s1,
                    ndr_event_id=n1,
                    event_type="ACTION_SUCCEEDED",
                    actor=TimelineActor.SYSTEM.value,
                    summary="SECRET_PHONE_9876543210_MUST_NOT_LEAK",
                    created_at=start_a + timedelta(minutes=10),
                )
            )
            db.add(
                AuditLog(
                    tenant_id=tid_a,
                    actor_type=TimelineActor.HUMAN.value,
                    actor_id="mgr-1",
                    action="resolve_unknown_action",
                    entity_type="action_request",
                    entity_id=str(act1),
                    diff_summary={"secret_payload": "DO_NOT_EXPOSE"},
                    created_at=start_a + timedelta(minutes=15),
                )
            )

            # Tenant A eval case (must NEVER appear anywhere).
            se, ne, ce = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            db.add(
                Shipment(
                    id=se,
                    tenant_id=tid_a,
                    awb=f"AWBEVAL{uuid.uuid4().hex[:8].upper()}",
                    brand_name="EvalBrand",
                    payment_mode="COD",
                    cod_amount_inr=500,
                    customer_phone_hash=uuid.uuid4().hex,
                )
            )
            db.flush()
            db.add(
                NdrEvent(
                    id=ne,
                    tenant_id=tid_a,
                    shipment_id=se,
                    ndr_id=f"NDR-EVAL-{uuid.uuid4().hex[:6]}",
                    reason_code="EVAL_ONLY",
                    attempt_no=1,
                    attempted_at=start_a,
                    source=NdrSource.EVAL.value,
                )
            )
            db.flush()
            db.add(
                Conversation(
                    id=ce,
                    tenant_id=tid_a,
                    shipment_id=se,
                    ndr_event_id=ne,
                    is_eval=True,
                    started_at=start_a,
                )
            )
            db.flush()
            db.add(
                ConversationState(
                    conversation_id=ce,
                    state=ConversationStateCode.RESOLVED.value,
                    owner=ConversationOwner.AI.value,
                )
            )
            db.add(
                ShipmentTimeline(
                    tenant_id=tid_a,
                    shipment_id=se,
                    ndr_event_id=ne,
                    event_type="ACTION_SUCCEEDED",
                    actor=TimelineActor.SYSTEM.value,
                    summary="eval timeline hidden",
                    created_at=start_a + timedelta(minutes=20),
                )
            )

            # Tenant B live case (must NEVER leak into Tenant A).
            sb, nb, cb = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            db.add(
                Shipment(
                    id=sb,
                    tenant_id=tid_b,
                    awb=f"AWBTB{uuid.uuid4().hex[:8].upper()}",
                    brand_name="OtherTenant",
                    payment_mode="COD",
                    cod_amount_inr=900,
                    customer_phone_hash=uuid.uuid4().hex,
                )
            )
            db.flush()
            db.add(
                NdrEvent(
                    id=nb,
                    tenant_id=tid_b,
                    shipment_id=sb,
                    ndr_id=f"NDR-TB-{uuid.uuid4().hex[:6]}",
                    reason_code="TENANT_B_ONLY",
                    attempt_no=1,
                    attempted_at=start_a,
                    source=NdrSource.WEBHOOK.value,
                )
            )
            db.flush()
            db.add(
                Conversation(
                    id=cb,
                    tenant_id=tid_b,
                    shipment_id=sb,
                    ndr_event_id=nb,
                    is_eval=False,
                    started_at=start_a,
                )
            )
            db.flush()
            db.add(
                ConversationState(
                    conversation_id=cb,
                    state=ConversationStateCode.RESOLVED.value,
                    owner=ConversationOwner.AI.value,
                )
            )

    return awb_live


def test_analytics_apis_auth_rbac_cache_isolation_validation_and_legacy(
    pg_session_factory,
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid_a, tid_b = uuid.uuid4(), uuid.uuid4()
    awb_live = _seed_live_and_eval_data(pg_session_factory, tid_a, tid_b)

    # 1. Unauthenticated requests rejected (401) across ALL 6 endpoints.
    anon, _ = _make_client(pg_session_factory)
    for ep in _ALL_ENDPOINTS:
        assert anon.get(ep).status_code == 401

    # 2. ADMIN, MANAGER, and OPERATOR can all access (VIEW_METRICS).
    adm_client, adm_settings, adm_cookie = _seed_operator_and_login(
        pg_session_factory, tenant_id=tid_a, role=OperatorRole.ADMIN
    )
    mgr_client, _, _ = _seed_operator_and_login(
        pg_session_factory, tenant_id=tid_a, role=OperatorRole.MANAGER
    )
    op_client, _, _ = _seed_operator_and_login(
        pg_session_factory, tenant_id=tid_a, role=OperatorRole.OPERATOR
    )
    for c in (adm_client, mgr_client, op_client):
        for ep in _ALL_ENDPOINTS:
            r = c.get(ep)
            assert r.status_code == 200, f"{ep} failed: {r.status_code} {r.text}"
            # Cache-Control: private, no-store enforced on EVERY endpoint!
            assert r.headers.get("cache-control") == "private, no-store"

    # 3. Client-supplied tenant_id query param CANNOT override principal tenant.
    spoof = op_client.get(f"/api/v1/metrics/overview?tenant_id={tid_b}")
    assert spoof.status_code == 200
    assert spoof.json()["total_ndrs"] == 1
    assert spoof.json()["verified_recovery_actions"] == 1

    # 4. Date validation (naive, inverted, >90d rejected with 422).
    naive_from = "2026-12-01T00:00:00"
    to_iso = _NOW.isoformat().replace("+00:00", "Z")
    from_ok = (_NOW - timedelta(days=7)).isoformat().replace("+00:00", "Z")
    from_91 = (_NOW - timedelta(days=91)).isoformat().replace("+00:00", "Z")

    for ep in (
        "/api/v1/metrics/overview",
        "/api/v1/metrics/performance",
        "/api/v1/metrics/trends",
        "/api/v1/metrics/breakdown",
    ):
        assert op_client.get(f"{ep}?from_at={naive_from}&to_at={to_iso}").status_code == 422
        assert op_client.get(f"{ep}?from_at={to_iso}&to_at={from_ok}").status_code == 422
        assert op_client.get(f"{ep}?from_at={from_91}&to_at={to_iso}").status_code == 422
        assert op_client.get(f"{ep}?from_at=not-a-date").status_code == 422

    # 5. Exact half-open boundary: exact to_at excludes records started at/after to_at.
    boundary_end = (_NOW - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    boundary_start = (_NOW - timedelta(days=5)).isoformat().replace("+00:00", "Z")
    r_bound = op_client.get(
        f"/api/v1/metrics/overview?from_at={boundary_start}&to_at={boundary_end}"
    )
    assert r_bound.status_code == 200
    assert r_bound.json()["total_ndrs"] == 0

    # 6. Overview, performance, trends (day + week), breakdown, and activity response semantics.
    r_ov = op_client.get(f"/api/v1/metrics/overview?from_at={from_ok}&to_at={to_iso}")
    ov = r_ov.json()
    assert ov["total_ndrs"] == 1
    assert ov["verified_recovery_actions"] == 1
    assert ov["physical_deliveries_confirmed"] is None
    assert "physical_deliveries_confirmed" in ov["unavailable_metrics"]

    r_pf = op_client.get(f"/api/v1/metrics/performance?from_at={from_ok}&to_at={to_iso}")
    pf = r_pf.json()
    assert pf["verified_recovery_action_rate_terminal"]["value"] == 1.0
    assert pf["verified_recovery_action_rate_terminal"]["denominator_definition"] == "eligible_terminal_ndrs"
    assert pf["reattempt_action_success_rate"]["value"] == 1.0
    assert pf["contact_rate"]["value"] == 1.0
    assert pf["response_rate"]["value"] == 1.0
    assert pf["response_rate"]["denominator_definition"] == "eligible_response_conversations"
    assert pf["avg_time_to_dispatch_initiation_minutes"] == 14.0
    assert pf["ai_cost"]["status"] == "complete"
    assert pf["ai_cost"]["pricing_coverage_pct"] == 100.0
    assert Decimal(str(pf["ai_cost"]["cost_per_verified_recovery_inr"])) == Decimal("1.25")
    assert len(pf["disclosures"]) >= 4

    r_tr_day = op_client.get(f"/api/v1/metrics/trends?granularity=day&from_at={from_ok}&to_at={to_iso}")
    assert r_tr_day.status_code == 200
    assert r_tr_day.json()["granularity"] == "day"
    assert sum(p["total_ndrs"] for p in r_tr_day.json()["points"]) == 1

    r_tr_week = op_client.get(f"/api/v1/metrics/trends?granularity=week&from_at={from_ok}&to_at={to_iso}")
    assert r_tr_week.status_code == 200
    assert r_tr_week.json()["granularity"] == "week"

    assert op_client.get("/api/v1/metrics/trends?granularity=month").status_code == 422

    r_br = op_client.get(f"/api/v1/metrics/breakdown?from_at={from_ok}&to_at={to_iso}")
    br = r_br.json()
    assert br["by_reason"] == [{"key": "ADDRESS_ISSUE", "count": 1}]
    assert br["by_language"] == [{"key": "hinglish", "count": 1}]
    assert br["by_shipment_status"]["available"] is False

    # Activity pagination, category filter, invalid params, zero PII/eval/raw metadata.
    r_act = op_client.get("/api/v1/metrics/activity?page=1&per_page=1&category=all")
    assert r_act.status_code == 200
    act_p1 = r_act.json()
    assert act_p1["pagination"]["total"] == 2
    assert act_p1["pagination"]["has_next"] is True
    assert len(act_p1["items"]) == 1

    r_act_op = op_client.get("/api/v1/metrics/activity?category=operator")
    assert r_act_op.status_code == 200
    assert r_act_op.json()["pagination"]["total"] == 1
    assert r_act_op.json()["items"][0]["event_type"] == "resolve_unknown_action"

    r_act_all_text = op_client.get("/api/v1/metrics/activity?page=1&per_page=20").text
    assert "SECRET_PHONE_9876543210_MUST_NOT_LEAK" not in r_act_all_text
    assert "DO_NOT_EXPOSE" not in r_act_all_text
    assert "eval timeline hidden" not in r_act_all_text
    assert awb_live in r_act_all_text

    assert op_client.get("/api/v1/metrics/activity?page=0").status_code == 422
    assert op_client.get("/api/v1/metrics/activity?per_page=51").status_code == 422
    assert op_client.get("/api/v1/metrics/activity?category=unknown").status_code == 422

    # 7. Legacy GET /api/v1/metrics preserves exact DashboardMetricsResponse schema via canonical helpers!
    r_leg = op_client.get("/api/v1/metrics")
    assert r_leg.status_code == 200
    leg = r_leg.json()
    assert set(leg.keys()) == {
        "generated_at",
        "total_ndrs",
        "active_conversations",
        "rescued_shipments",
        "rto_confirmed",
        "opted_out",
        "human_handoff_queue",
        "client_targets",
        "operational_rates",
    }
    assert leg["total_ndrs"] == 1
    assert leg["rescued_shipments"] == 1
    assert leg["rto_confirmed"] == 0
    assert leg["client_targets"]["avg_first_contact_minutes"] == 14.0
    assert leg["client_targets"]["reattempt_success_rate"] == 1.0
    assert leg["operational_rates"]["recovery_rate"] == 1.0
    assert leg["operational_rates"]["contact_rate"] == 1.0
    assert leg["operational_rates"]["response_rate"] == 1.0

    # 8. Expired session rejected (401) across endpoints.
    with pg_session_factory() as db:
        with db.begin():
            sess_row = db.execute(
                select(OperatorSession).where(
                    OperatorSession.token_hash == hash_opaque_token(adm_cookie)
                )
            ).scalar_one()
            sess_row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    for ep in _ALL_ENDPOINTS:
        assert adm_client.get(ep).status_code == 401


def test_analytics_apis_403_empty_dataset_error_shape_and_bounded_queries(
    pg_session_factory,
    monkeypatch,
) -> None:
    """Phase 4.3B.3: verify 403 w/o VIEW_METRICS, empty-tenant nulls, safe error JSON & zero N+1."""
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid_empty = uuid.uuid4()
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid_empty, name=f"empty-{tid_empty.hex[:8]}", is_eval_tenant=False))

    op_client, _, _ = _seed_operator_and_login(
        pg_session_factory, tenant_id=tid_empty, role=OperatorRole.OPERATOR
    )

    # 1. Error response structure on 401 & 422 (consistent {"error": {"code", "message"}}).
    anon, _ = _make_client(pg_session_factory)
    r401 = anon.get("/api/v1/metrics/overview")
    assert r401.status_code == 401
    assert set(r401.json().get("error", {}).keys()) >= {"code", "message"}

    r422 = op_client.get("/api/v1/metrics/overview?from_at=SECRET_PII_BAD_INPUT")
    assert r422.status_code == 422
    assert set(r422.json().get("error", {}).keys()) >= {"code", "message"}
    assert "SECRET_PII_BAD_INPUT" not in r422.text

    # 2. Exact 90-day boundary accepted; >90 days rejected with safe error body.
    to_dt = datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc)
    from_90 = to_dt - timedelta(days=90)
    from_90_plus = to_dt - timedelta(days=90, seconds=1)
    assert (
        op_client.get(
            f"/api/v1/metrics/overview?from_at={from_90.isoformat().replace('+00:00', 'Z')}"
            f"&to_at={to_dt.isoformat().replace('+00:00', 'Z')}"
        ).status_code
        == 200
    )
    r_too_large = op_client.get(
        f"/api/v1/metrics/overview?from_at={from_90_plus.isoformat().replace('+00:00', 'Z')}"
        f"&to_at={to_dt.isoformat().replace('+00:00', 'Z')}"
    )
    assert r_too_large.status_code == 422
    assert r_too_large.json()["error"]["code"] == "date_range_too_large"

    # 3. Empty-tenant contracts & null semantics across all 6 endpoints.
    ov = op_client.get("/api/v1/metrics/overview").json()
    assert ov["total_ndrs"] == 0
    assert ov["verified_recovery_actions"] == 0
    assert ov["confirmed_rtos"] == 0
    assert ov["unknown_actions"] == 0
    assert ov["physical_deliveries_confirmed"] is None

    pf = op_client.get("/api/v1/metrics/performance").json()
    for rate_key in (
        "verified_recovery_action_rate_terminal",
        "reattempt_action_success_rate",
        "contact_rate",
        "response_rate",
    ):
        assert pf[rate_key]["value"] is None
        assert pf[rate_key]["numerator"] == 0
        assert pf[rate_key]["denominator"] == 0
    assert pf["avg_chat_resolution_minutes"] is None
    assert pf["median_chat_resolution_minutes"] is None
    assert pf["avg_time_to_dispatch_initiation_minutes"] is None
    assert pf["ai_cost"]["status"] == "unavailable"
    assert pf["ai_cost"]["total_ai_token_cost_inr"] is None
    assert pf["ai_cost"]["cost_per_verified_recovery_inr"] is None
    assert pf["ai_cost"]["pricing_coverage_pct"] is None

    tr_day = op_client.get(
        f"/api/v1/metrics/trends?granularity=day&from_at={(to_dt - timedelta(days=3)).isoformat().replace('+00:00', 'Z')}"
        f"&to_at={to_dt.isoformat().replace('+00:00', 'Z')}"
    ).json()
    assert len(tr_day["points"]) == 3
    assert all(p["total_ndrs"] == 0 for p in tr_day["points"])

    br = op_client.get("/api/v1/metrics/breakdown").json()
    assert br["by_reason"] == []
    assert br["by_language"] == []
    assert br["by_conversation_state"] == []
    assert br["by_action_outcome"] == []
    assert br["by_shipment_status"]["available"] is False

    act = op_client.get("/api/v1/metrics/activity").json()
    assert act["items"] == []
    assert act["pagination"] == {"page": 1, "per_page": 20, "total": 0, "has_next": False}

    leg = op_client.get("/api/v1/metrics").json()
    assert leg["total_ndrs"] == 0
    assert leg["operational_rates"]["recovery_rate"] == 0.0
    assert leg["operational_rates"]["contact_rate"] == 0.0
    assert leg["operational_rates"]["response_rate"] == 0.0
    assert leg["client_targets"]["avg_first_contact_minutes"] is None
    assert leg["client_targets"]["cost_per_rescued_shipment_inr"] is None

    # 4. Bounded SQL query count (zero N+1) across all 6 endpoints.
    engine = pg_session_factory.kw["bind"]
    counts: dict[str, int] = {}
    active = {"n": 0}

    def _count_stmt(_conn, _cursor, _stmt, _params, _ctx, _many):
        active["n"] += 1

    event.listen(engine, "before_cursor_execute", _count_stmt)
    try:
        for ep in _ALL_ENDPOINTS:
            active["n"] = 0
            resp = op_client.get(ep)
            assert resp.status_code == 200
            counts[ep] = active["n"]
    finally:
        event.remove(engine, "before_cursor_execute", _count_stmt)

    # Exact bounded O(1) SQL statement counts (zero N+1), including 4 cookie-session auth statements
    # (SELECT session+operator, UPDATE last_seen_at, REFRESH session, REFRESH operator):
    #   /metrics=12 (4+2+5+1), /overview=6 (4+2), /performance=9 (4+5),
    #   /trends=5 (4+1), /breakdown=8 (4+4), /activity=6 (4+2).
    max_queries = {
        "/api/v1/metrics": 12,
        "/api/v1/metrics/overview": 6,
        "/api/v1/metrics/performance": 9,
        "/api/v1/metrics/trends": 5,
        "/api/v1/metrics/breakdown": 8,
        "/api/v1/metrics/activity": 6,
    }
    for ep, qcount in counts.items():
        limit = max_queries[ep]
        assert qcount <= limit, f"Unexpected query count for {ep}: {qcount} > {limit}"

    # 5. Authenticated principal WITHOUT Permission.VIEW_METRICS gets 403 on all 6 endpoints.
    monkeypatch.setitem(ROLE_PERMISSIONS, OperatorRole.OPERATOR, frozenset())
    for ep in _ALL_ENDPOINTS:
        r403 = op_client.get(ep)
        assert r403.status_code == 403
        assert set(r403.json().get("error", {}).keys()) >= {"code", "message"}


def test_analytics_apis_http_semantics_decoys_partial_cost_utc_and_activity_privacy(
    pg_session_factory,
) -> None:
    """Phase 4.3B.3: HTTP-level checks for UNKNOWN/UNVERIFIED, sender decoys, partial cost, UTC midnight & activity filtering."""
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid = uuid.uuid4()
    other_tid = uuid.uuid4()
    t_mid_prev = datetime(2026, 12, 17, 23, 59, 59, tzinfo=timezone.utc)
    t_mid_next = datetime(2026, 12, 18, 0, 0, 0, tzinfo=timezone.utc)
    win_from = "2026-12-17T00:00:00Z"
    win_to = "2026-12-19T00:00:00Z"

    def _add_case(db, tenant_id, *, attempted_at, started_at, state=ConversationStateCode.WAITING_FOR_CUSTOMER):
        sid, nid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        awb = f"AWBH{uuid.uuid4().hex[:8].upper()}"
        db.add(
            Shipment(
                id=sid, tenant_id=tenant_id, awb=awb, brand_name="HttpVerify",
                payment_mode="COD", cod_amount_inr=800, customer_phone_hash=uuid.uuid4().hex,
            )
        )
        db.flush()
        db.add(
            NdrEvent(
                id=nid, tenant_id=tenant_id, shipment_id=sid, ndr_id=f"NDR-{awb}",
                reason_code="CUSTOMER_UNAVAILABLE", attempt_no=1, attempted_at=attempted_at,
                source=NdrSource.WEBHOOK.value,
            )
        )
        db.flush()
        db.add(
            Conversation(
                id=cid, tenant_id=tenant_id, shipment_id=sid, ndr_event_id=nid,
                is_eval=False, detected_language="en", started_at=started_at,
            )
        )
        db.flush()
        db.add(ConversationState(conversation_id=cid, state=state.value, owner=ConversationOwner.AI.value))
        return sid, nid, cid

    def _add_act(db, tenant_id, nid, cid, *, action_type, status_, ver_status):
        aid = uuid.uuid4()
        payload = {"k": aid.hex[:8]}
        db.add(
            ActionRequest(
                id=aid, tenant_id=tenant_id, ndr_event_id=nid, conversation_id=cid,
                action_type=action_type.value, business_intent_id=f"bi-{aid.hex}",
                revision_no=1, is_current=True, payload_json=payload,
                payload_hash=compute_payload_hash(payload), idempotency_key=f"ik-{aid.hex}",
                status=status_.value, verification_status=ver_status.value,
            )
        )
        return aid

    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid, name=f"v3-{tid.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=other_tid, name=f"v3o-{other_tid.hex[:8]}", is_eval_tenant=False))
            db.flush()

            # Case A (Dec 17 23:59:59Z): unverified SUCCEEDED reattempt + decoy SYSTEM/CUSTOMER outbound + partial cost (1 priced + 1 unpriced).
            sa, na, ca = _add_case(db, tid, attempted_at=t_mid_prev, started_at=t_mid_prev)
            _add_act(
                db, tid, na, ca, action_type=ActionType.REATTEMPT,
                status_=ActionStatus.SUCCEEDED, ver_status=ActionVerificationStatus.UNVERIFIED,
            )
            db.add(Message(
                id=uuid.uuid4(), tenant_id=tid, conversation_id=ca,
                sender_type=MessageSenderType.SYSTEM.value, message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                dispatch_status=DispatchStatus.DISPATCHED.value,
                created_at=t_mid_prev + timedelta(minutes=1), dispatch_started_at=t_mid_prev + timedelta(minutes=2),
            ))
            db.add(Message(
                id=uuid.uuid4(), tenant_id=tid, conversation_id=ca,
                sender_type=MessageSenderType.CUSTOMER.value, message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                dispatch_status=DispatchStatus.DISPATCHED.value,
                created_at=t_mid_prev + timedelta(minutes=2), dispatch_started_at=t_mid_prev + timedelta(minutes=3),
            ))
            db.add(Message(
                id=uuid.uuid4(), tenant_id=tid, conversation_id=ca,
                sender_type=MessageSenderType.CUSTOMER.value, message_purpose=MessagePurpose.INBOUND.value,
                created_at=t_mid_prev + timedelta(minutes=4),
                ai_meta_json={"provider_outcome": "OK"}, token_cost_inr=Decimal("2.0000"),
            ))
            db.add(Message(
                id=uuid.uuid4(), tenant_id=tid, conversation_id=ca,
                sender_type=MessageSenderType.CUSTOMER.value, message_purpose=MessagePurpose.INBOUND.value,
                created_at=t_mid_prev + timedelta(minutes=5),
                ai_meta_json={"provider_outcome": "OK"}, token_cost_inr=None,
            ))

            # Case B (Dec 18 00:00:00Z): UNKNOWN RTO + genuine AI outbound (+15m) + decoy INBOUND HUMAN/AI/SYSTEM.
            _sb, nb, cb = _add_case(db, tid, attempted_at=t_mid_next, started_at=t_mid_next)
            _add_act(
                db, tid, nb, cb, action_type=ActionType.RTO,
                status_=ActionStatus.UNKNOWN, ver_status=ActionVerificationStatus.UNVERIFIED,
            )
            db.add(Message(
                id=uuid.uuid4(), tenant_id=tid, conversation_id=cb,
                sender_type=MessageSenderType.AI.value, message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                dispatch_status=DispatchStatus.DISPATCHED.value,
                created_at=t_mid_next + timedelta(minutes=14), dispatch_started_at=t_mid_next + timedelta(minutes=15),
            ))
            for idx, decoy_sender in enumerate((MessageSenderType.HUMAN, MessageSenderType.AI, MessageSenderType.SYSTEM)):
                db.add(Message(
                    id=uuid.uuid4(), tenant_id=tid, conversation_id=cb,
                    sender_type=decoy_sender.value, message_purpose=MessagePurpose.INBOUND.value,
                    created_at=t_mid_next + timedelta(minutes=16 + idx),
                ))

            # Activity-feed decoys that must NEVER appear.
            db.add(ShipmentTimeline(
                tenant_id=tid, shipment_id=sa, ndr_event_id=None,
                event_type="ACTION_SUCCEEDED", actor=TimelineActor.SYSTEM.value,
                summary="NULL_NDR_MUST_NOT_APPEAR", created_at=t_mid_next + timedelta(minutes=20),
            ))
            db.add(ShipmentTimeline(
                tenant_id=tid, shipment_id=sa, ndr_event_id=na,
                event_type="UNKNOWN_CUSTOM_EVENT", actor=TimelineActor.SYSTEM.value,
                summary="NON_ALLOWLISTED_EVENT", created_at=t_mid_next + timedelta(minutes=21),
            ))
            db.add(AuditLog(
                tenant_id=tid, actor_type=TimelineActor.SYSTEM.value, actor_id="sys",
                action="tms_opt_out_status_updated", entity_type="customer_suppression",
                entity_id=str(uuid.uuid4()), diff_summary={"phone": "9999999999"},
                created_at=t_mid_next + timedelta(minutes=22),
            ))
            db.add(AuditLog(
                tenant_id=tid, actor_type=TimelineActor.HUMAN.value, actor_id="op-x",
                action="operator_login_failed", entity_type="operator",
                entity_id=str(uuid.uuid4()), diff_summary={"email": "leak@example.test"},
                created_at=t_mid_next + timedelta(minutes=23),
            ))
            db.add(ShipmentTimeline(
                tenant_id=tid, shipment_id=sa, ndr_event_id=na,
                event_type="NDR_INGESTED", actor=TimelineActor.SYSTEM.value,
                summary="RAW_ADDRESS_PINCODE_560001_LEAK", created_at=t_mid_next + timedelta(minutes=24),
            ))

            # Cross-tenant case with allowlisted event (must NEVER appear for tid).
            so, no, _co = _add_case(db, other_tid, attempted_at=t_mid_next, started_at=t_mid_next)
            db.add(ShipmentTimeline(
                tenant_id=other_tid, shipment_id=so, ndr_event_id=no,
                event_type="NDR_INGESTED", actor=TimelineActor.SYSTEM.value,
                summary="OTHER_TENANT_EVENT", created_at=t_mid_next + timedelta(minutes=25),
            ))

    client, _, _ = _seed_operator_and_login(pg_session_factory, tenant_id=tid, role=OperatorRole.MANAGER)

    ov = client.get(f"/api/v1/metrics/overview?from_at={win_from}&to_at={win_to}").json()
    assert ov["total_ndrs"] == 2
    assert ov["verified_recovery_actions"] == 0
    assert ov["confirmed_rtos"] == 0
    assert ov["unknown_actions"] == 1

    pf = client.get(f"/api/v1/metrics/performance?from_at={win_from}&to_at={win_to}").json()
    assert pf["contact_rate"]["numerator"] == 1
    assert pf["contact_rate"]["denominator"] == 2
    assert pf["contact_rate"]["value"] == 0.5
    assert pf["response_rate"]["numerator"] == 0
    assert pf["response_rate"]["denominator"] == 1
    assert pf["response_rate"]["value"] == 0.0
    assert pf["avg_time_to_dispatch_initiation_minutes"] == 15.0
    assert pf["ai_cost"]["status"] == "partial"
    assert pf["ai_cost"]["priced_ai_turns"] == 1
    assert pf["ai_cost"]["unpriced_ai_turns"] == 1
    assert pf["ai_cost"]["pricing_coverage_pct"] == 50.0
    assert pf["ai_cost"]["cost_per_verified_recovery_inr"] is None

    tr = client.get(
        f"/api/v1/metrics/trends?granularity=day&from_at={win_from}&to_at={win_to}"
    ).json()
    assert [(p["bucket_start"], p["total_ndrs"]) for p in tr["points"]] == [
        ("2026-12-17T00:00:00Z", 1),
        ("2026-12-18T00:00:00Z", 1),
    ]

    act_resp = client.get("/api/v1/metrics/activity?page=1&per_page=20")
    assert act_resp.status_code == 200
    act = act_resp.json()
    assert act["pagination"]["total"] == 1
    assert len(act["items"]) == 1
    item = act["items"][0]
    assert set(item.keys()) == {
        "id", "occurred_at", "category", "event_type", "actor_type",
        "entity_type", "entity_ref", "summary",
    }
    assert item["event_type"] == "NDR_INGESTED"
    assert item["summary"] == "NDR event ingested."
    raw = act_resp.text
    for forbidden in (
        "NULL_NDR_MUST_NOT_APPEAR",
        "NON_ALLOWLISTED_EVENT",
        "9999999999",
        "leak@example.test",
        "RAW_ADDRESS_PINCODE_560001_LEAK",
        "OTHER_TENANT_EVENT",
    ):
        assert forbidden not in raw
