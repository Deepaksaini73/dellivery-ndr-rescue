"""Real PostgreSQL regression tests for partial unique indexes, composite FKs, and CHECKs.

Executed automatically when TEST_DATABASE_URL points to a live PostgreSQL database
(skipped otherwise — never fakes PostgreSQL invariants with SQLite).
All test data is strictly synthetic.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app.core.hashing import compute_payload_hash

TEST_HASH_1 = compute_payload_hash({})
TEST_HASH_2 = compute_payload_hash({"slot": "morning"})

TEST_DB_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL not set; PostgreSQL constraint invariants require real PostgreSQL.",
)


@pytest.fixture()
def pg_conn():
    engine = create_engine(TEST_DB_URL, future=True)  # type: ignore[arg-type]
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            yield conn
        finally:
            trans.rollback()
    engine.dispose()


def _seed_core(conn) -> dict[str, uuid.UUID]:
    now = datetime.now(timezone.utc)
    ids = {
        "t1": uuid.uuid4(),
        "t2": uuid.uuid4(),
        "s1": uuid.uuid4(),
        "s2": uuid.uuid4(),
        "s_t2": uuid.uuid4(),
        "n1": uuid.uuid4(),
        "n2": uuid.uuid4(),
        "n_t2": uuid.uuid4(),
        "c1": uuid.uuid4(),
        "c_t2": uuid.uuid4(),
        "sup_t1": uuid.uuid4(),
        "sup_t2": uuid.uuid4(),
    }
    conn.execute(
        text("INSERT INTO tenants (id, name) VALUES (:id1, :n1), (:id2, :n2)"),
        {"id1": ids["t1"], "n1": f"t1-{ids['t1']}", "id2": ids["t2"], "n2": f"t2-{ids['t2']}"},
    )
    conn.execute(
        text(
            "INSERT INTO shipments (id, tenant_id, awb, brand_name, payment_mode, cod_amount_inr, customer_phone_hash) "
            "VALUES (:s1, :t1, 'AWB-1', 'BrandA', 'COD', 500, 'hash1'), "
            "(:s2, :t1, 'AWB-2', 'BrandA', 'COD', 600, 'hash2'), "
            "(:st2, :t2, 'AWB-1', 'BrandA', 'COD', 500, 'hash1')"
        ),
        {"s1": ids["s1"], "s2": ids["s2"], "st2": ids["s_t2"], "t1": ids["t1"], "t2": ids["t2"]},
    )
    conn.execute(
        text(
            "INSERT INTO ndr_events (id, tenant_id, shipment_id, ndr_id, reason_code, attempt_no, attempted_at, source) "
            "VALUES (:n1, :t1, :s1, 'NDR-1', 'CUSTOMER_NOT_REACHABLE', 1, :now, 'poll'), "
            "(:n2, :t1, :s2, 'NDR-2', 'ADDRESS_ISSUE', 1, :now, 'poll'), "
            "(:nt2, :t2, :st2, 'NDR-1', 'CUSTOMER_NOT_REACHABLE', 1, :now, 'poll')"
        ),
        {
            "n1": ids["n1"],
            "n2": ids["n2"],
            "nt2": ids["n_t2"],
            "s1": ids["s1"],
            "s2": ids["s2"],
            "st2": ids["s_t2"],
            "t1": ids["t1"],
            "t2": ids["t2"],
            "now": now,
        },
    )
    conn.execute(
        text(
            "INSERT INTO conversations (id, tenant_id, ndr_event_id, shipment_id) "
            "VALUES (:c1, :t1, :n1, :s1), (:ct2, :t2, :nt2, :st2)"
        ),
        {
            "c1": ids["c1"],
            "ct2": ids["c_t2"],
            "n1": ids["n1"],
            "nt2": ids["n_t2"],
            "s1": ids["s1"],
            "st2": ids["s_t2"],
            "t1": ids["t1"],
            "t2": ids["t2"],
        },
    )
    conn.execute(
        text(
            "INSERT INTO customer_suppressions (id, tenant_id, phone_hash, source) "
            "VALUES (:sup1, :t1, 'hash1', 'stop'), (:sup2, :t2, 'hash1', 'stop')"
        ),
        {"sup1": ids["sup_t1"], "sup2": ids["sup_t2"], "t1": ids["t1"], "t2": ids["t2"]},
    )
    return ids


def test_human_assignments_single_active_and_released_history(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    now = datetime.now(timezone.utc)
    # Released historical assignment allowed (multiple).
    for _ in range(2):
        pg_conn.execute(
            text(
                "INSERT INTO human_assignments (id, tenant_id, conversation_id, operator_id, released_at) "
                "VALUES (:id, :t1, :c1, 'op-1', :now)"
            ),
            {"id": uuid.uuid4(), "t1": ids["t1"], "c1": ids["c1"], "now": now},
        )
    # First active assignment allowed.
    pg_conn.execute(
        text(
            "INSERT INTO human_assignments (id, tenant_id, conversation_id, operator_id, released_at) "
            "VALUES (:id, :t1, :c1, 'op-2', NULL)"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "c1": ids["c1"]},
    )
    # Second concurrent active assignment MUST be rejected.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO human_assignments (id, tenant_id, conversation_id, operator_id, released_at) "
                    "VALUES (:id, :t1, :c1, 'op-3', NULL)"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "c1": ids["c1"]},
            )


def test_messages_cross_tenant_suppression_rejected(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    # Same-tenant OPT_OUT_CONFIRMATION succeeds.
    pg_conn.execute(
        text(
            "INSERT INTO messages (id, tenant_id, conversation_id, sender_type, message_purpose, suppression_id, dispatch_status) "
            "VALUES (:id, :t1, :c1, 'system', 'OPT_OUT_CONFIRMATION', :sup1, 'READY_TO_DISPATCH')"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "c1": ids["c1"], "sup1": ids["sup_t1"]},
    )
    # Cross-tenant suppression_id MUST be rejected by composite FK.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO messages (id, tenant_id, conversation_id, sender_type, message_purpose, suppression_id, dispatch_status) "
                    "VALUES (:id, :t2, :ct2, 'system', 'OPT_OUT_CONFIRMATION', :sup1, 'READY_TO_DISPATCH')"
                ),
                {"id": uuid.uuid4(), "t2": ids["t2"], "ct2": ids["c_t2"], "sup1": ids["sup_t1"]},
            )
    # INBOUND with non-NULL dispatch_status rejected.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO messages (id, tenant_id, conversation_id, sender_type, message_purpose, dispatch_status) "
                    "VALUES (:id, :t1, :c1, 'customer', 'INBOUND', 'READY_TO_DISPATCH')"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "c1": ids["c1"]},
            )
    # Outbound with NULL dispatch_status rejected.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO messages (id, tenant_id, conversation_id, sender_type, message_purpose, dispatch_status) "
                    "VALUES (:id, :t1, :c1, 'ai', 'NORMAL_RECOVERY', NULL)"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "c1": ids["c1"]},
            )


def test_shipment_timeline_ndr_must_match_shipment_and_null_allowed(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    # Timeline entry without NDR allowed.
    pg_conn.execute(
        text(
            "INSERT INTO shipment_timeline (id, tenant_id, shipment_id, ndr_event_id, event_type, actor, summary) "
            "VALUES (:id, :t1, :s1, NULL, 'NOTE', 'system', 'no ndr')"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "s1": ids["s1"]},
    )
    # Matching (tenant_id, shipment_id, ndr_event_id) allowed.
    pg_conn.execute(
        text(
            "INSERT INTO shipment_timeline (id, tenant_id, shipment_id, ndr_event_id, event_type, actor, summary) "
            "VALUES (:id, :t1, :s1, :n1, 'NDR_INGESTED', 'system', 'matched')"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "s1": ids["s1"], "n1": ids["n1"]},
    )
    # Same tenant, WRONG shipment for n2 (n2 belongs to s2, not s1) MUST be rejected!
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO shipment_timeline (id, tenant_id, shipment_id, ndr_event_id, event_type, actor, summary) "
                    "VALUES (:id, :t1, :s1, :n2, 'MISMATCH', 'system', 'wrong shipment')"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "s1": ids["s1"], "n2": ids["n2"]},
            )


def test_action_requests_single_current_revision_and_history_allowed(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    r1 = uuid.uuid4()
    # Revision 1 superseded (is_current=false).
    pg_conn.execute(
        text(
            "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
            "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status) "
            "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'intent-1', 1, false, '{}'::jsonb, :h, 'key-1', 'SUPERSEDED')"
        ),
        {"id": r1, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_1},
    )
    # Revision 2 current (is_current=true).
    pg_conn.execute(
        text(
            "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
            "business_intent_id, revision_no, supersedes_action_id, is_current, payload_json, payload_hash, idempotency_key, status) "
            "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'intent-2', 2, :sup, true, '{}'::jsonb, :h, 'key-2', 'SUCCEEDED')"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "sup": r1, "h": TEST_HASH_1},
    )
    # Second current revision (is_current=true) for same (ndr_event_id, action_type) MUST fail!
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
                    "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status) "
                    "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'intent-3', 3, true, '{}'::jsonb, :h, 'key-3', 'FAILED')"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_1},
            )


def test_background_jobs_tenant_scoped_dedup_and_attempts_bound(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    # Identical active dedup_key allowed across different tenants.
    pg_conn.execute(
        text(
            "INSERT INTO background_jobs (id, tenant_id, job_type, dedup_key, payload_json, status, attempts, max_attempts) "
            "VALUES (:id1, :t1, 'poll', 'poll_open_ndrs', '{}'::jsonb, 'PENDING', 0, 5), "
            "(:id2, :t2, 'poll', 'poll_open_ndrs', '{}'::jsonb, 'RUNNING', 1, 5)"
        ),
        {"id1": uuid.uuid4(), "id2": uuid.uuid4(), "t1": ids["t1"], "t2": ids["t2"]},
    )
    # Duplicate active dedup_key within SAME tenant MUST fail.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO background_jobs (id, tenant_id, job_type, dedup_key, payload_json, status) "
                    "VALUES (:id, :t1, 'poll', 'poll_open_ndrs', '{}'::jsonb, 'PENDING')"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"]},
            )
    # attempts > max_attempts MUST fail.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO background_jobs (id, tenant_id, job_type, dedup_key, payload_json, status, attempts, max_attempts) "
                    "VALUES (:id, :t1, 'poll', 'other_job', '{}'::jsonb, 'FAILED', 6, 5)"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"]},
            )


def test_action_attempts_http_status_and_latency_checks(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    ar_id = uuid.uuid4()
    pg_conn.execute(
        text(
            "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
            "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status) "
            "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'intent-att', 1, true, '{}'::jsonb, :h, 'key-att', 'PENDING')"
        ),
        {"id": ar_id, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_1},
    )
    # Invalid HTTP status 999 rejected.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_attempts (id, tenant_id, action_request_id, attempt_no, payload_hash, http_status, outcome, latency_ms) "
                    "VALUES (:id, :t1, :ar, 1, :h, 999, 'RETRYABLE', 50)"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "ar": ar_id, "h": TEST_HASH_1},
            )
    # Negative latency rejected.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_attempts (id, tenant_id, action_request_id, attempt_no, payload_hash, http_status, outcome, latency_ms) "
                    "VALUES (:id, :t1, :ar, 1, :h, 500, 'RETRYABLE', -1)"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "ar": ar_id, "h": TEST_HASH_1},
            )
    # Valid attempt succeeds.
    pg_conn.execute(
        text(
            "INSERT INTO action_attempts (id, tenant_id, action_request_id, attempt_no, payload_hash, http_status, outcome, latency_ms) "
            "VALUES (:id, :t1, :ar, 1, :h, 200, 'SUCCEEDED', 120)"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "ar": ar_id, "h": TEST_HASH_1},
    )


def test_conversation_ndr_must_belong_to_referenced_shipment(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    # n2 belongs to s2, NOT s1 (same tenant t1) -> MUST raise IntegrityError!
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO conversations (id, tenant_id, ndr_event_id, shipment_id) "
                    "VALUES (:cid, :t1, :n2, :s1)"
                ),
                {"cid": uuid.uuid4(), "t1": ids["t1"], "n2": ids["n2"], "s1": ids["s1"]},
            )
    # Matching (t1, s2, n2) succeeds!
    pg_conn.execute(
        text(
            "INSERT INTO conversations (id, tenant_id, ndr_event_id, shipment_id) "
            "VALUES (:cid, :t1, :n2, :s2)"
        ),
        {"cid": uuid.uuid4(), "t1": ids["t1"], "n2": ids["n2"], "s2": ids["s2"]},
    )


def test_action_request_conversation_must_belong_to_referenced_ndr(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    c2 = uuid.uuid4()
    pg_conn.execute(
        text(
            "INSERT INTO conversations (id, tenant_id, ndr_event_id, shipment_id) "
            "VALUES (:cid, :t1, :n2, :s2)"
        ),
        {"cid": c2, "t1": ids["t1"], "n2": ids["n2"], "s2": ids["s2"]},
    )
    # Action request references n1 + c2 (c2 belongs to n2, NOT n1!) -> MUST raise IntegrityError!
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
                    "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status) "
                    "VALUES (:id, :t1, :n1, :c2, 'reattempt', 'mismatch-intent', 1, true, '{}'::jsonb, :h, 'key-mismatch', 'PENDING')"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "n1": ids["n1"], "c2": c2, "h": TEST_HASH_1},
            )
    # Correct pair (t1, n2, c2) succeeds!
    pg_conn.execute(
        text(
            "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
            "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status) "
            "VALUES (:id, :t1, :n2, :c2, 'address_update', 'valid-intent-n2', 1, true, '{}'::jsonb, :h, 'key-valid-n2', 'SUCCEEDED')"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "n2": ids["n2"], "c2": c2, "h": TEST_HASH_1},
    )


def test_action_attempts_payload_hash_bound_and_checks(pg_conn) -> None:
    ids = _seed_core(pg_conn)
    ar_id = uuid.uuid4()
    # Invalid payload_hash format rejected by CHECK constraint.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
                    "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status) "
                    "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'bad-hash-intent', 1, true, '{}'::jsonb, 'NOT_HEX', 'key-bad-hash', 'PENDING')"
                ),
                {"id": ar_id, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"]},
            )
    # Invalid verification_status rejected by CHECK constraint.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
                    "business_intent_id, revision_no, is_current, payload_json, payload_hash, verification_status, idempotency_key, status) "
                    "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'bad-ver-intent', 1, true, '{}'::jsonb, :h, 'GUESSED', 'key-bad-ver', 'PENDING')"
                ),
                {"id": ar_id, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_1},
            )
    # Negative reconciliation_attempts rejected by CHECK constraint.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
                    "business_intent_id, revision_no, is_current, payload_json, payload_hash, reconciliation_attempts, idempotency_key, status) "
                    "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'bad-rec-intent', 1, true, '{}'::jsonb, :h, -1, 'key-bad-rec', 'PENDING')"
                ),
                {"id": ar_id, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_1},
            )

    # Insert valid parent with TEST_HASH_1.
    pg_conn.execute(
        text(
            "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
            "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status) "
            "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'hash-bind-intent', 1, true, '{}'::jsonb, :h, 'key-hash-bind', 'PENDING')"
        ),
        {"id": ar_id, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_1},
    )
    # Attempt with MISMATCHED payload_hash MUST be rejected by composite FK!
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_attempts (id, tenant_id, action_request_id, attempt_no, payload_hash, http_status, outcome, latency_ms) "
                    "VALUES (:id, :t1, :ar, 1, :h_wrong, 200, 'SUCCEEDED', 50)"
                ),
                {"id": uuid.uuid4(), "t1": ids["t1"], "ar": ar_id, "h_wrong": TEST_HASH_2},
            )
    # Attempt with MATCHING payload_hash succeeds!
    pg_conn.execute(
        text(
            "INSERT INTO action_attempts (id, tenant_id, action_request_id, attempt_no, payload_hash, http_status, outcome, latency_ms) "
            "VALUES (:id, :t1, :ar, 1, :h_ok, 200, 'SUCCEEDED', 50)"
        ),
        {"id": uuid.uuid4(), "t1": ids["t1"], "ar": ar_id, "h_ok": TEST_HASH_1},
    )


def test_action_leases_manually_verified_and_immutable_trigger(pg_conn) -> None:
    from datetime import timedelta

    ids = _seed_core(pg_conn)
    now = datetime.now(timezone.utc)
    c2 = uuid.uuid4()
    pg_conn.execute(
        text(
            "INSERT INTO conversations (id, tenant_id, ndr_event_id, shipment_id) "
            "VALUES (:cid, :t1, :n2, :s2)"
        ),
        {"cid": c2, "t1": ids["t1"], "n2": ids["n2"], "s2": ids["s2"]},
    )

    # Confirm new partial indexes exist in PostgreSQL catalog.
    idx_names = {
        row[0]
        for row in pg_conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename = 'action_requests'")
        ).fetchall()
    }
    assert "ix_action_requests_reconcile_due" in idx_names
    assert "ix_action_requests_expired_lease" in idx_names

    ar_id = uuid.uuid4()
    # Negative claim_token rejected.
    with pytest.raises(IntegrityError):
        with pg_conn.begin_nested():
            pg_conn.execute(
                text(
                    "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
                    "business_intent_id, revision_no, is_current, payload_json, payload_hash, claim_token, idempotency_key, status) "
                    "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'neg-tok', 1, true, '{}'::jsonb, :h, -1, 'key-neg-tok', 'PENDING')"
                ),
                {"id": ar_id, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_1},
            )

    # Insert valid action request row.
    pg_conn.execute(
        text(
            "INSERT INTO action_requests (id, tenant_id, ndr_event_id, conversation_id, action_type, "
            "business_intent_id, revision_no, is_current, payload_json, payload_hash, idempotency_key, status, verification_status, created_at) "
            "VALUES (:id, :t1, :n1, :c1, 'reattempt', 'imm-intent', 1, true, '{\"slot\":\"morning\"}'::jsonb, :h, 'key-imm-1', 'UNKNOWN', 'UNVERIFIED', :now)"
        ),
        {"id": ar_id, "t1": ids["t1"], "n1": ids["n1"], "c1": ids["c1"], "h": TEST_HASH_2, "now": now},
    )

    # EVERY SINGLE one of the 12 immutable defining columns MUST reject UPDATE.
    other_ar_id = uuid.uuid4()
    immutable_updates = [
        ("id", "id = :v", {"v": uuid.uuid4()}),
        ("tenant_id", "tenant_id = :v", {"v": ids["t2"]}),
        ("ndr_event_id", "ndr_event_id = :v", {"v": ids["n2"]}),
        ("conversation_id", "conversation_id = :v", {"v": c2}),
        ("action_type", "action_type = :v", {"v": "rto"}),
        ("business_intent_id", "business_intent_id = :v", {"v": "tampered-intent"}),
        ("revision_no", "revision_no = :v", {"v": 2}),
        ("supersedes_action_id", "supersedes_action_id = :v", {"v": other_ar_id}),
        ("payload_json", "payload_json = CAST(:v AS jsonb)", {"v": '{"slot":"evening"}'}),
        ("payload_hash", "payload_hash = :v", {"v": TEST_HASH_1}),
        ("idempotency_key", "idempotency_key = :v", {"v": "tampered-key"}),
        ("created_at", "created_at = :v", {"v": now - timedelta(days=1)}),
    ]
    assert len(immutable_updates) == 12
    for col_name, set_sql, params in immutable_updates:
        params["id"] = ar_id
        with pytest.raises(IntegrityError, match="immutable"):
            with pg_conn.begin_nested():
                pg_conn.execute(
                    text(f"UPDATE action_requests SET {set_sql} WHERE id = :id"),
                    params,
                )

    # ALL 12 permitted lifecycle fields MUST update cleanly (incl. MANUALLY_VERIFIED).
    pg_conn.execute(
        text(
            "UPDATE action_requests SET "
            "status = 'SUCCEEDED', "
            "verification_status = 'MANUALLY_VERIFIED', "
            "is_current = false, "
            "reconciliation_attempts = 3, "
            "last_reconciled_at = :later, "
            "next_reconcile_at = :later2, "
            "claimed_by = 'worker-1', "
            "claim_expires_at = :later3, "
            "claim_token = 7, "
            "error_code = 'resolved_by_ops', "
            "tms_ref = 'TMS-REF-1', "
            "updated_at = :later4 "
            "WHERE id = :id"
        ),
        {
            "id": ar_id,
            "later": now + timedelta(seconds=10),
            "later2": now + timedelta(seconds=20),
            "later3": now + timedelta(seconds=90),
            "later4": now + timedelta(seconds=100),
        },
    )
    row = pg_conn.execute(
        text("SELECT status, verification_status, claim_token, claimed_by FROM action_requests WHERE id = :id"),
        {"id": ar_id},
    ).one()
    assert row == ("SUCCEEDED", "MANUALLY_VERIFIED", 7, "worker-1")
