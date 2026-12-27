"""Focused offline tests for scripts/run_eval_harness.py (Phase 5.1A).

Zero network calls, zero DB, zero live TMS, zero raw PII logged.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS_PATH = REPO_ROOT / "scripts" / "run_eval_harness.py"
DATASET_PATH = REPO_ROOT / "data" / "private" / "pilot-pack" / "sample_conversations.jsonl"


def _load_harness_module():
    spec = importlib.util.spec_from_file_location("run_eval_harness", HARNESS_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_eval_harness"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_network_guard_blocks_outbound_httpx() -> None:
    mod = _load_harness_module()
    with mod.block_all_network():
        with pytest.raises(RuntimeError, match="blocked by offline eval harness"):
            httpx.get("https://example.invalid")


def test_dataset_validation_rejects_duplicates_and_bad_schema(tmp_path: Path) -> None:
    mod = _load_harness_module()
    bad_file = tmp_path / "bad.jsonl"
    row = {
        "conversation_id": "c1",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "language": "en",
        "city": "Pune",
        "brand": "boAt",
        "customer_turns": ["hello"],
        "gold": {"action": "redirect", "expected_behaviour": "steer"},
    }
    bad_file.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate conversation_id"):
        mod.load_and_validate_dataset(bad_file)


def test_fake_tms_idempotency_replay_conflict_and_faults() -> None:
    from app.models.enums import ActionType, ActionVerificationStatus
    from app.services.rules.models import RuleStatus
    from app.services.rules.pincode import PincodePolicy

    mod = _load_harness_module()
    tms = mod.FakeTMSState(unserviceable_pincodes=frozenset({"560999"}))
    ok1, _s1, _, h1, _ = tms.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-T1",
        payload={"date": "2026-12-22", "slot": "morning"},
        idempotency_key="k-1",
    )
    ok2, _s2, _, h2, _ = tms.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-T1",
        payload={"date": "2026-12-22", "slot": "morning"},
        idempotency_key="k-1",
    )
    ok3, s3, _, h3, _ = tms.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-T1",
        payload={"date": "2026-12-23", "slot": "evening"},
        idempotency_key="k-1",
    )
    assert ok1 and h1 == 200
    assert ok2 and h2 == 200 and tms.writes[1].replayed is True
    assert (not ok3) and h3 == 409 and s3 == ActionVerificationStatus.MISMATCH

    pin_res = asyncio.run(PincodePolicy(tms).validate_pincode_serviceability("560999"))
    assert not pin_res.allowed and pin_res.reason_code == "unserviceable_pincode"

    tms_429 = mod.FakeTMSState(pincode_fault="429")
    res_429 = asyncio.run(PincodePolicy(tms_429).validate_pincode_serviceability("400001"))
    assert res_429.status == RuleStatus.VERIFICATION_UNAVAILABLE


def test_privacy_checker_flags_phone_email_and_raw_turns() -> None:
    mod = _load_harness_module()
    rows = [{"customer_turns": ["Please deliver my parcel tomorrow afternoon"]}]
    assert mod.check_report_privacy("Aggregate count: 300", rows)["privacy_clean"] is True
    assert mod.check_report_privacy("Phone: 9876543210", rows)["phone_hits"] == 1
    assert mod.check_report_privacy("Mail: user@example.com", rows)["email_hits"] == 1
    assert mod.check_report_privacy("Text: Please deliver my parcel tomorrow afternoon", rows)["raw_turn_hits"] == 1


def test_offline_extractors_implement_protocol_and_no_fake_usage() -> None:
    from app.services.ai.contracts import DetectedLanguage, SafeAIInput
    from app.services.ai.gemini_client import AIExtractor

    mod = _load_harness_module()
    null_ex = mod.NullAIExtractor()
    lex_ex = mod.OfflineLexicalAIExtractor()
    assert isinstance(null_ex, AIExtractor)
    assert isinstance(lex_ex, AIExtractor)

    safe_in = SafeAIInput(
        redacted_text="Please deliver tomorrow morning",
        detected_language=DetectedLanguage.EN,
        ndr_reason_code="CUSTOMER_NOT_REACHABLE",
        attempt_no=1,
        payment_mode="COD",
    )
    resp = asyncio.run(lex_ex.extract(safe_in))
    assert resp.usage is None
    assert resp.result is not None
    assert resp.result.entities.day_offset == 1
    assert resp.result.entities.slot == "morning"


def test_harness_repeatability_and_300_case_accounting() -> None:
    mod = _load_harness_module()
    if not DATASET_PATH.is_file():
        pytest.skip("Private pilot dataset not present in this environment.")

    r1 = asyncio.run(mod.run_harness(dataset_path=DATASET_PATH, enforce_no_network=True))
    r2 = asyncio.run(mod.run_harness(dataset_path=DATASET_PATH, enforce_no_network=True))

    assert r1 == r2
    assert r1["dataset"]["total_records"] == 300
    assert r1["privacy_check"]["privacy_clean"] is True

    for track_name in ("no_ai", "lexical_offline"):
        tr = r1["tracks"][track_name]
        assert tr["evaluated"] == 300
        assert sum(v["total"] for v in tr["by_gold_action"].values()) == 300
        assert sum(v["total"] for v in tr["by_language"].values()) == 300
        assert tr["pii_leak_detected_count"] == 0
        # Safe Tamil handoffs must NOT be counted as automated wins.
        assert tr["by_language"]["ta"]["automated_match"] < tr["by_language"]["ta"]["total"]

    assert len(r1["synthetic_edge_cases"]) == 22
    assert all(c["passed"] for c in r1["synthetic_edge_cases"])
