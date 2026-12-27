# Phase 5.2A — Live TMS Sandbox Connectivity & Test Preparation *(Completed)*

**Date:** 2026-12-26  
**Status:** `COMPLETE, AWAITING REVIEW & APPROVAL FOR PHASE 5.2B`  
**Shipment Writes Executed:** **`0`** (tenant creation + read-only verification only)

---

## 1. Summary

- Provisioned one fresh sandbox tenant (`dellivery-ndr-rescue-phase52a`, `HTTP 201`, `2,000` seeded NDRs). API key stored strictly in gitignored `data/private/phase52a_sandbox_credentials.json` (never printed or committed).
- Verified live read-only endpoints via existing `TMSClient`, `TMSReadService`, and `PincodePolicy` (`backend/app/services/tms/`):
  - Open NDR pages 1 & 2 (`50 + 50`, `next_page=2 → 3`, `overlap_awbs=0`).
  - Closed NDR page (`0` records, `next_page=null`).
  - `5` distinct shipment details across all `5` NDR reason codes (`awb_exact_match=True`, `status='NDR'`, `payment_mode='COD'`, `opted_out=False`).
  - Pincode validation (`3` sandbox pincodes `valid=True, serviceable=True`; `400001` `valid=True, serviceable=False`; `40002` rejected locally before HTTP).
  - `2` transient upstream errors recovered cleanly by `TMSClient` bounded retry; `0` `429` events.
- Verified real evaluator HTTP contracts (`POST /api/eval/conversations` and `/messages`) against the real sandbox tenant + disposable local PG 18.4 DB with read-only write guard and `FakeAIExtractor(SHIPMENT_QUESTION)`:
  - Both returned `HTTP 200` with exact required schemas; `eval_tms_key_enc` encrypted (`v1:...`), `0` raw keys in DB/messages, `0` `ActionRequest` rows, `0` write attempts.
- Prepared sanitized 5-shipment candidate matrix and client-side response-drop `UNKNOWN` reconciliation test design for Phase 5.2B in [PHASE_5_2A_LIVE_TMS_REPORT.md](PHASE_5_2A_LIVE_TMS_REPORT.md).

---

## 2. Test Results (Distinct Categories)

| Category | Exact Command / Scope | Result | Exit Code |
| --- | --- | --- | :---: |
| Unit + mocked TMS + eval PG18 + security pytest | `pytest tests/test_tms_client.py tests/test_tms_resilience.py tests/test_tms_reads.py tests/test_tms_writes.py tests/test_api_phase3_postgres.py tests/test_security.py tests/test_crypto_and_hashing.py -q --tb=short -o addopts=""` *(disposable PG 18.4)* | **`174 passed, 1 warning`** in `3.85s` | `0` |
| Alembic upgrade head *(disposable PG 18.4)* | `.\.venv\Scripts\alembic.exe upgrade head` | Clean `0001 → 0007` | `0` |
| Live read-only `/api/eval/*` check *(disposable PG 18.4 + real TMS)* | `POST /api/eval/conversations` + neutral `/messages` (`ReadOnlyGuardClient`) | `EVAL_CREATE_HTTP=200`, `EVAL_MSG_HTTP=200`, `ACTION_REQUESTS=0`, `WRITE_ATTEMPTS=0` | `0` |
| Live read-only TMS probe | `1` tenant `POST` + `12` Step B read calls + `1` docs `GET /` + `1` Step D `GET /v1/ndr` | **`15` logical live calls, `0` writes** | `0` |
| Live TMS write tests (`verify_tms_sandbox.py --confirm-live`) | *Forbidden in Phase 5.2A* | **`NOT RUN`** | — |
| Live Gemini / WhatsApp calls | *Not executed in Phase 5.2A* | **`NONE MADE`** | — |

---

## 3. Deliverables

- [PHASE_5_2A_LIVE_TMS_REPORT.md](PHASE_5_2A_LIVE_TMS_REPORT.md)
- [PHASE_5_2A_COMPLETED.md](PHASE_5_2A_COMPLETED.md)
- Updated [PROJECT_STATUS.md](../PROJECT_STATUS.md)
- Review archive: `exports/Dellivery_NDR_Rescue_Phase5_2A_Review.zip` *(excludes `data/private/`, `.env*`, venvs, caches, build artifacts)*

**Stopped after Phase 5.2A. Zero shipment mutations executed. Waiting for explicit approval before Phase 5.2B.**
