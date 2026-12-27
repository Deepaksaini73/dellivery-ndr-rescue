"""Tests for SQLAlchemy 2 metadata, 14 tables, constraints, and Alembic discovery.

All checks run offline without requiring a live PostgreSQL/Supabase instance.
"""

from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

import app.models  # noqa: F401
from app.core.exceptions import AppError
from app.db.base import Base
from app.db.session import get_engine

EXPECTED_TABLES = {
    "tenants",
    "shipments",
    "ndr_events",
    "conversations",
    "conversation_state",
    "messages",
    "action_requests",
    "action_attempts",
    "shipment_timeline",
    "human_assignments",
    "customer_suppressions",
    "background_jobs",
    "webhook_events",
    "audit_logs",
    # Phase 4.2 authentication & session tables
    "operators",
    "operator_sessions",
    # Phase 4.7C runtime controls & worker heartbeat tables
    "rate_limit_buckets",
    "worker_heartbeats",
}


def _unique_col_sets(table_name: str) -> set[tuple[str, ...]]:
    table = Base.metadata.tables[table_name]
    result: set[tuple[str, ...]] = set()
    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint):
            result.add(tuple(col.name for col in constraint.columns))
    return result


def _composite_fk_pairs(table_name: str) -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    table = Base.metadata.tables[table_name]
    pairs: set[tuple[tuple[str, ...], str, tuple[str, ...]]] = set()
    for constraint in table.constraints:
        if isinstance(constraint, ForeignKeyConstraint) and len(constraint.elements) > 1:
            local_cols = tuple(elem.parent.name for elem in constraint.elements)
            ref_table = constraint.elements[0].column.table.name
            ref_cols = tuple(elem.column.name for elem in constraint.elements)
            pairs.add((local_cols, ref_table, ref_cols))
    return pairs


def test_exactly_fourteen_approved_tables_registered() -> None:
    actual = set(Base.metadata.tables.keys())
    assert actual == EXPECTED_TABLES
    assert "brands" not in actual


def test_tenant_scoped_composite_unique_constraints_exist() -> None:
    assert ("tenant_id", "awb") in _unique_col_sets("shipments")
    assert ("awb",) not in _unique_col_sets("shipments")

    assert ("tenant_id", "ndr_id") in _unique_col_sets("ndr_events")
    assert ("ndr_id",) not in _unique_col_sets("ndr_events")

    assert ("tenant_id", "phone_hash") in _unique_col_sets("customer_suppressions")
    assert ("phone_hash",) not in _unique_col_sets("customer_suppressions")

    # Single-column global uniqueness preserved only where approved.
    assert ("name",) in _unique_col_sets("tenants")
    assert ("ndr_event_id",) in _unique_col_sets("conversations")
    assert ("idempotency_key",) in _unique_col_sets("action_requests")


def test_action_request_revision_constraints_and_partial_index() -> None:
    uqs = _unique_col_sets("action_requests")
    assert ("ndr_event_id", "action_type", "revision_no") in uqs
    assert ("ndr_event_id", "business_intent_id") in uqs
    assert ("ndr_event_id", "action_type") not in uqs

    table = Base.metadata.tables["action_requests"]
    idx_map = {idx.name: idx for idx in table.indexes}
    active_idx = idx_map["uq_action_requests_active_ndr_type"]
    assert active_idx.unique is True
    assert "PENDING" in str(active_idx.dialect_options["postgresql"]["where"])
    assert "IN_PROGRESS" in str(active_idx.dialect_options["postgresql"]["where"])
    assert "UNKNOWN" in str(active_idx.dialect_options["postgresql"]["where"])


def test_tenant_scoped_composite_foreign_keys_enforced() -> None:
    assert (("tenant_id", "shipment_id"), "shipments", ("tenant_id", "id")) in _composite_fk_pairs(
        "ndr_events"
    )
    assert (
        ("tenant_id", "shipment_id", "ndr_event_id"),
        "ndr_events",
        ("tenant_id", "shipment_id", "id"),
    ) in _composite_fk_pairs("conversations")
    assert (("tenant_id", "shipment_id"), "shipments", ("tenant_id", "id")) in _composite_fk_pairs(
        "conversations"
    )
    assert ("tenant_id", "ndr_event_id", "id") in _unique_col_sets("conversations")
    assert (("tenant_id", "ndr_event_id"), "ndr_events", ("tenant_id", "id")) in _composite_fk_pairs(
        "action_requests"
    )
    assert (
        ("tenant_id", "ndr_event_id", "conversation_id"),
        "conversations",
        ("tenant_id", "ndr_event_id", "id"),
    ) in _composite_fk_pairs("action_requests")
    assert (
        ("tenant_id", "supersedes_action_id"),
        "action_requests",
        ("tenant_id", "id"),
    ) in _composite_fk_pairs("action_requests")
    assert (
        ("tenant_id", "action_request_id"),
        "action_requests",
        ("tenant_id", "id"),
    ) in _composite_fk_pairs("action_attempts")
    assert ("tenant_id", "id", "payload_hash") in _unique_col_sets("action_requests")
    assert (
        ("tenant_id", "action_request_id", "payload_hash"),
        "action_requests",
        ("tenant_id", "id", "payload_hash"),
    ) in _composite_fk_pairs("action_attempts")
    assert (("tenant_id", "shipment_id"), "shipments", ("tenant_id", "id")) in _composite_fk_pairs(
        "shipment_timeline"
    )
    assert (
        ("tenant_id", "conversation_id"),
        "conversations",
        ("tenant_id", "id"),
    ) in _composite_fk_pairs("human_assignments")
    assert (
        ("tenant_id", "conversation_id"),
        "conversations",
        ("tenant_id", "id"),
    ) in _composite_fk_pairs("background_jobs")
    assert (
        ("tenant_id", "conversation_id"),
        "conversations",
        ("tenant_id", "id"),
    ) in _composite_fk_pairs("messages")
    assert (
        ("tenant_id", "suppression_id"),
        "customer_suppressions",
        ("tenant_id", "id"),
    ) in _composite_fk_pairs("messages")
    assert (
        ("tenant_id", "shipment_id", "ndr_event_id"),
        "ndr_events",
        ("tenant_id", "shipment_id", "id"),
    ) in _composite_fk_pairs("shipment_timeline")


def test_human_assignment_and_current_revision_and_job_dedup_indexes() -> None:
    ha_idx = {idx.name: idx for idx in Base.metadata.tables["human_assignments"].indexes}
    active_ha = ha_idx["uq_human_assignments_active_conversation"]
    assert active_ha.unique is True
    assert [c.name for c in active_ha.columns] == ["conversation_id"]
    assert "released_at IS NULL" in str(active_ha.dialect_options["postgresql"]["where"])

    ar_idx = {idx.name: idx for idx in Base.metadata.tables["action_requests"].indexes}
    curr_ar = ar_idx["uq_action_requests_current_ndr_type"]
    assert curr_ar.unique is True
    assert [c.name for c in curr_ar.columns] == ["ndr_event_id", "action_type"]
    assert "is_current = true" in str(curr_ar.dialect_options["postgresql"]["where"])

    bj_idx = {idx.name: idx for idx in Base.metadata.tables["background_jobs"].indexes}
    job_dedup = bj_idx["uq_background_jobs_tenant_active_dedup_key"]
    assert job_dedup.unique is True
    assert [c.name for c in job_dedup.columns] == ["tenant_id", "dedup_key"]

    cs_idx = {idx.name: idx for idx in Base.metadata.tables["customer_suppressions"].indexes}
    assert "ix_customer_suppressions_tenant_phone_hash" not in cs_idx


def test_range_and_nullability_check_constraints_present() -> None:
    aa_checks = [
        str(c.sqltext)
        for c in Base.metadata.tables["action_attempts"].constraints
        if isinstance(c, CheckConstraint)
    ]
    assert any("http_status" in t and "100" in t and "599" in t for t in aa_checks)
    assert any("latency_ms" in t and ">= 0" in t for t in aa_checks)
    assert any("payload_hash" in t and "0-9a-f" in t for t in aa_checks)

    ar_checks = [
        str(c.sqltext)
        for c in Base.metadata.tables["action_requests"].constraints
        if isinstance(c, CheckConstraint)
    ]
    assert any("payload_hash" in t and "0-9a-f" in t for t in ar_checks)
    assert any("verification_status" in t and "RECONCILED_FROM_READ" in t and "MANUALLY_VERIFIED" in t for t in ar_checks)
    assert any("reconciliation_attempts" in t and ">= 0" in t for t in ar_checks)
    assert any("claim_token" in t and ">= 0" in t for t in ar_checks)

    ar_idx = {idx.name: idx for idx in Base.metadata.tables["action_requests"].indexes}
    assert "ix_action_requests_reconcile_due" in ar_idx
    assert "UNKNOWN" in str(ar_idx["ix_action_requests_reconcile_due"].dialect_options["postgresql"]["where"])
    assert "ix_action_requests_expired_lease" in ar_idx
    assert "IN_PROGRESS" in str(ar_idx["ix_action_requests_expired_lease"].dialect_options["postgresql"]["where"])

    bj_checks = [
        str(c.sqltext)
        for c in Base.metadata.tables["background_jobs"].constraints
        if isinstance(c, CheckConstraint)
    ]
    assert any("attempts <= max_attempts" in t for t in bj_checks)

    msg_checks = [
        str(c.sqltext)
        for c in Base.metadata.tables["messages"].constraints
        if isinstance(c, CheckConstraint)
    ]
    assert any("INBOUND" in t and "dispatch_status IS NULL" in t for t in msg_checks)


def test_messages_stop_confirmation_invariant_and_partial_unique_index() -> None:
    table = Base.metadata.tables["messages"]
    idx_map = {idx.name: idx for idx in table.indexes}
    opt_idx = idx_map["uq_messages_single_opt_out_confirmation"]
    assert opt_idx.unique is True
    assert "OPT_OUT_CONFIRMATION" in str(opt_idx.dialect_options["postgresql"]["where"])

    check_texts = [
        str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)
    ]
    assert any("OPT_OUT_CONFIRMATION" in t and "suppression_id" in t for t in check_texts)
    assert any("DISPATCH_STARTED" in t for t in check_texts)
    assert any("dispatch_claim_token" in t and ">= 0" in t for t in check_texts)
    assert "ix_messages_inflight_lease" in idx_map
    assert "DISPATCH_STARTED" in str(idx_map["ix_messages_inflight_lease"].dialect_options["postgresql"]["where"])


def test_all_timestamp_columns_are_timezone_aware() -> None:
    for table_name, table in Base.metadata.tables.items():
        for col in table.columns:
            if col.name.endswith("_at"):
                assert getattr(col.type, "timezone", False) is True, (
                    f"{table_name}.{col.name} must be timezone-aware"
                )


def test_alembic_discovers_migration_chain() -> None:
    backend_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_root / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    revs = [rev.revision for rev in script.walk_revisions()]
    assert revs == [
        "20261226_0007",
        "20261226_0006",
        "20261225_0005",
        "20261222_0004",
        "20261222_0003",
        "20261222_0002",
        "20261222_0001",
    ]


def test_get_engine_fails_safely_without_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings, get_settings

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("app.db.session.get_settings", lambda: Settings(_env_file=None))
    get_engine.cache_clear()
    get_settings.cache_clear()
    try:
        with pytest.raises(AppError) as exc_info:
            get_engine()
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "database_not_configured"
    finally:
        get_settings.cache_clear()
        get_engine.cache_clear()
