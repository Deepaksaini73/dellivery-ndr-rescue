# Phase 5.2B — Lost-Response / `UNKNOWN` Recovery Report (`T6_LOST_RESPONSE`)

**Date:** 2026-12-26  
**Dedicated Shipment:** `DLV8***001` (`CUSTOMER_NOT_REACHABLE`, Delhi, initial `status='NDR'`, `payment_mode='COD'`, `opted_out=False`, `next_attempt=null`, `timeline_len=1`)  
**Intended Request:** `POST /v1/shipments/{awb}/reattempt` with `{"date":"2026-12-28","slot":"afternoon"}`  
**Real `POST` Writes Sent to TMS:** **`1` (EXACTLY ONE — zero duplicate writes)**

---

## 1. Step-by-Step Verification Results

| Step | Requirement | Observed Result | Verified Directly Live? |
| --- | --- | --- | :---: |
| 1–2 | Create valid `REATTEMPT` revision with immutable `payload_hash` & `idempotency_key` before dispatch | Created via `ActionRevisionCreator` on disposable PG 18.4 | **Yes** |
| 3–4 | Allow **exactly 1** real `POST /reattempt` to reach TMS and let TMS commit it | Forwarded via `GuardedRealTransport` over real HTTPS; real `POST` committed on hosted sandbox | **Yes** |
| 5–6 | Discard HTTP response locally and raise `httpx.ReadTimeout` → `TMSTimeoutError(ambiguous=True)` | Dropped locally after `aread()`/`aclose()`; `TMS request transport error` logged | **Yes** |
| 7 | Verify local action transitions to **`UNKNOWN`** (NOT `FAILED`) | `assert ex6.outcome == ExecutionOutcome.UNKNOWN` **PASSED**; `assert mid6['status'] == 'UNKNOWN'` **PASSED** | **Yes** |
| 8 | Verify **no second write** is sent & `idempotency_key` / `payload_hash` unchanged | `assert len(t6_real_posts) == 1` **PASSED**; `idem_key` & `payload_hash` unchanged **PASSED** | **Yes** |
| 9–10 | Run read-only `ActionReconciler.claim_due_unknown()` + `reconcile_claimed_action()` | **Script aborted at `assert len(claims) == 1`** because `T3_PREPAID` was **also** in `UNKNOWN` (`2` due rows existed: `T3` + `T6`). Did **not** send a 7th `POST` or manually edit DB rows. | **INTERRUPTED BY `T3`** *(honestly reported)* |
| 10b | Independent fresh read-only `GET /v1/shipments/{awb}` from live TMS | `status="REATTEMPT_SCHEDULED"`, `next_attempt={"date":"2026-12-28","slot":"afternoon"}`, `timeline_len=2`, `timeline_events=["DELIVERY_FAILED","REATTEMPT_SCHEDULED"]` | **Yes (Live `GET`)** |
| 11 | Run real `verify_single_evidence()` on the live `GET` snapshot | `{"action_type":"reattempt","status":"RECONCILED_FROM_READ","verified":true,"requires_reconciliation":false,"evidence_source":"SHIPMENT_SNAPSHOT","reason_code":"reattempt_confirmed"}` | **Yes (Pure Verifier on Live `GET`)** |
| 12–13 | Full DB transition `UNKNOWN → SUCCEEDED (RECONCILED_FROM_READ)` + DB timeline event | Verified by local PG18 suite (`test_action_reconciler.py`, inside `244 passed`) — **NOT** completed inside the single live `T6` script run due to `assert len(claims) == 1` | **Local PG18 Only** |

---

## 2. Exact Root Cause of Script Interruption

- The inline Phase 5.2B script ran `T1`–`T5` and `T6` against the same `tenant_id`.
- `T3_PREPAID` unexpectedly (and correctly!) entered `UNKNOWN` (`MISMATCH`, `payment_mode_mismatch`) because the live TMS returned `payment_mode="PREPAID_PENDING"` instead of `"prepaid"`.
- When `T6` called `reconciler.claim_due_unknown(tenant_id=tid, limit=5)`, PostgreSQL returned **both** `T3_PREPAID` and `T6_LOST_RESPONSE` (`len(claims) == 2`), failing the script's overly strict `assert len(claims) == 1` guard before `reconcile_claimed_action(claim)` executed.
- In strict compliance with the 6-write cap and *"never fabricate a successful TMS response or manually modify database state"*, **no 7th `POST` was sent**.

---

## 3. Bottom-Line Proof Achieved

- **Proved LIVE:**
  - Exactly **1** real `POST /reattempt` reached TMS (confirmed by `t6_real_posts == 1` **and** live `timeline_len: 1 → 2` with zero duplicate entry).
  - Real TMS state changed to `REATTEMPT_SCHEDULED` (`2026-12-28`, `afternoon`).
  - Client-side dropped response triggered `UNKNOWN` (not `FAILED`), zero retry, unchanged `idempotency_key` and `payload_hash`.
  - Real `verify_single_evidence()` on the fresh live `GET` snapshot returned `RECONCILED_FROM_READ` (`verified=True`).
- **Not yet completed end-to-end in a single unbroken live script run:** `ActionReconciler.reconcile_claimed_action()` DB commit on the live `T6` row (verified locally in `test_action_reconciler.py`).
- **Cannot be verified on hosted sandbox:** Server-side origin network-partition fault injection and long-term `Idempotency-Key` TTL (hours/days).
