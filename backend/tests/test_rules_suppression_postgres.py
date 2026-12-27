"""Real PostgreSQL integration tests for Subphase 2.3 suppression eligibility & HMAC rotation."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import PhoneHasher
from app.models.enums import TmsOptOutStatus
from app.models.tenant import CustomerSuppression, Tenant
from app.services.rules import RuleStatus, evaluate_contact_eligibility

TEST_DB_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL not set; suppression rotation/isolation tests require real PostgreSQL.",
)


@pytest.fixture()
def pg_conn_session():
    engine = create_engine(TEST_DB_URL, future=True)  # type: ignore[arg-type]
    with engine.connect() as conn:
        trans = conn.begin()
        with Session(bind=conn, future=True) as session:
            try:
                yield session
            finally:
                trans.rollback()
    engine.dispose()


def test_suppression_policy_rotation_and_cross_tenant_isolation(pg_conn_session: Session) -> None:
    t1 = uuid.uuid4()
    t2 = uuid.uuid4()
    pg_conn_session.add_all(
        [
            Tenant(id=t1, name=f"sup-t1-{t1}"),
            Tenant(id=t2, name=f"sup-t2-{t2}"),
        ]
    )
    pg_conn_session.flush()

    pepper_v1 = b"1" * 32
    pepper_v2 = b"2" * 32
    legacy_hasher = PhoneHasher(pepper=pepper_v1, key_version="v1")
    rotated_hasher = PhoneHasher(
        pepper=pepper_v2,
        key_version="v2",
        previous_peppers={"v1": pepper_v1},
    )

    # Seed legacy v1 suppression ONLY in tenant t1.
    legacy_hash = legacy_hasher.hash_phone("+91 98765-43210")
    assert legacy_hash.startswith("v1:")
    pg_conn_session.add(
        CustomerSuppression(
            id=uuid.uuid4(),
            tenant_id=t1,
            phone_hash=legacy_hash,
            source="stop_keyword",
            tms_opt_out_status=TmsOptOutStatus.PENDING.value,
        )
    )
    pg_conn_session.flush()

    # Rotated v2 hasher with previous_peppers={v1} MUST STILL block t1!
    d_t1 = evaluate_contact_eligibility(
        pg_conn_session,
        tenant_id=t1,
        raw_phone="09876543210",
        phone_hasher=rotated_hasher,
    )
    assert d_t1.allowed is False
    assert d_t1.status == RuleStatus.SUPPRESSED
    assert d_t1.reason_code == "customer_suppressed"

    # Cross-tenant isolation: t2 has NO suppression for that phone.
    d_t2 = evaluate_contact_eligibility(
        pg_conn_session,
        tenant_id=t2,
        raw_phone="09876543210",
        phone_hasher=rotated_hasher,
    )
    assert d_t2.allowed is True
    assert d_t2.status == RuleStatus.ALLOWED

    # Different phone in t1 is eligible.
    d_other = evaluate_contact_eligibility(
        pg_conn_session,
        tenant_id=t1,
        raw_phone="9123456789",
        phone_hasher=rotated_hasher,
    )
    assert d_other.allowed is True

    # Settings.from_settings rotation parsing works cleanly.
    settings = Settings(
        phone_hmac_pepper="2" * 32,
        phone_hmac_pepper_version="v2",
        phone_hmac_previous_peppers=f"v1:{'1' * 32}",
    )
    from_env_hasher = PhoneHasher.from_settings(settings)
    d_env = evaluate_contact_eligibility(
        pg_conn_session,
        tenant_id=t1,
        raw_phone="9876543210",
        phone_hasher=from_env_hasher,
    )
    assert d_env.allowed is False and d_env.status == RuleStatus.SUPPRESSED
    assert "222222" not in repr(settings)
