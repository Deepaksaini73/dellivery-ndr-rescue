# Architecture Review Checklist — Phase 0.2 (Post-Correction)

Use this checklist to give final approval on [ARCHITECTURE.md](../ARCHITECTURE.md) before starting Phase 0.3.

## 1. Business Requirement Coverage
- [x] Customer contact SLA (≤30 min) addressed via ingestion → transactional job enqueue → worker outreach.
- [x] Four languages supported (`en`, `hi`, `hinglish`, `ta`) with dynamic per-turn detection (covers 30.65% null `preferred_language` and 29.33% Hinglish gap).
- [x] All recovery actions covered: re-attempt (0–3 days IST, no Sunday, 3 slots), address correction (house no. + landmark + pincode + city), COD→prepaid.
- [x] Non-rescue paths covered: RTO refusal/"never ordered" (no arguing), abusive `close_politely` (no write-back), `redirect` (off-topic), `no_promise` (no discounts/refunds/free delivery).
- [x] Maximum 1 reminder enforced by DB constraint (`CHECK reminder_count <= 1`) and send-boundary state check.
- [x] Pilot metrics tracked: RTO, re-attempt success, median resolution, contact/response/recovery/handoff/opt-out/failed-write rates, and ₹10/rescue unit cost.
- [x] Eval brand gap (5 of 10 brands in sample conversations) noted; brand-agnostic prompting planned.

## 2. Reliability & TMS Resilience
- [x] Dual ingestion (webhook + paginated `50/page` polling) handles dropped webhooks.
- [x] Shared rate limiter stays below **30 req/min/key** (24–26 rpm ceiling) across API and worker.
- [x] `429` handling respects `Retry-After`; `5xx` uses bounded exponential backoff + jitter.
- [x] Short connect/read timeouts prevent slow TMS responses from blocking API threads.
- [x] Background worker persists heartbeat; `/health/ready` checks DB + worker health.

## 3. Idempotency & Action Revisions *(Corrected)*
- [x] Both webhook and polling ingestion use tenant-scoped `ON CONFLICT (tenant_id, ndr_id) DO NOTHING` matching `UNIQUE (tenant_id, ndr_id)` (no global uniqueness implied for `ndr_id`).
- [x] Rigid `UNIQUE (ndr_event_id, action_type)` replaced by **`business_intent_id` + `revision_no` + `supersedes_action_id` + `is_current` + `SUPERSEDED` status**.
- [x] Partial unique index `(ndr_event_id, action_type) WHERE status IN ('PENDING','IN_PROGRESS','UNKNOWN')` blocks concurrent/ambiguous duplicates while allowing genuinely new customer-authorized revisions after completion.
- [x] Retries and `UNKNOWN` ambiguous timeouts reuse the **exact same `Idempotency-Key`**; duplicate messages blocked by `external_msg_id` / `business_intent_id`.
- [x] Explicitly avoids claiming TMS exactly-once guarantees until actual `Idempotency-Key` TTL/replay semantics are verified `[VERIFY]`.

## 4. AI Safety & Fail-Closed PII Policy *(Final Correction)*
- [x] LLM has **zero** direct TMS write access or tool execution authority.
- [x] Explicit confidence-based **Fail-Closed PII Gate** (`SAFE_TO_SEND` vs `AMBIGUOUS_FAIL_CLOSED`); ambiguous raw turns **never** reach Gemini (fallback: deterministic field-by-field prompt or `HUMAN_HANDOFF`).
- [x] Regex explicitly documented as a **helper, not a guarantee** of PII detection.
- [x] `city` and `pincode` **excluded from outbound LLM payloads by default**.
- [x] Raw customer names, phone numbers, and raw address lines/landmarks are never sent to the LLM; five-layer PII data separation documented.
- [x] Logs, traces, exception messages, and model-provider error reports explicitly scrub raw message content & secrets.
- [x] Confidence is **never** the sole safety gate; local 6-digit regex catches 5-digit `must_reject_pincode` traps before TMS serviceability check.
- [x] Post-generation guard blocks forbidden discount/refund/free-delivery promises and fabricated URLs.

## 5. STOP Confirmation Semantics & Transactional Outbox Takeover *(Final Correction)*
- [x] Explicit **7-step STOP sequence**; local suppression and TMS opt-out status (`PENDING | SUCCEEDED | UNKNOWN | FAILED_NEEDS_REVIEW`) tracked **independently**.
- [x] Approved STOP confirmation wording **never falsely claims TMS opt-out succeeded** while pending, unknown, or failed.
- [x] `opt_out_confirmation_status` (`NONE | CLAIMED | DISPATCHED | DELIVERY_FAILED | UNKNOWN_DISPATCH`) guarantees **at-most-one send attempt**, **not** guaranteed external delivery; `DISPATCHED` means accepted by the external messaging provider (not guaranteed device delivery). Failed confirmation dispatch is logged without duplicate retry.
- [x] **Scoped `OPT_OUT_CONFIRMATION` exception** follows the exact atomic outbox claim order: row inserted as `READY_TO_DISPATCH` → lock `conversation_state` → verify all 5 conditions (`message_purpose == 'OPT_OUT_CONFIRMATION'`, `opt_out_confirmation_status == 'NONE'`, matching `conversation_id` + `suppression_id`, accurate wording matching `tms_opt_out_status`, `dispatch_status == 'READY_TO_DISPATCH'` with zero prior attempts) → atomically transition both to `CLAIMED` → commit → only then call external provider.
- [x] All other outbound messages (`NORMAL_RECOVERY`, `REMINDER`, `HUMAN_REPLY`, `SYSTEM_NOTICE`, marketing, retries) remain unconditionally blocked after STOP (even during TMS outage).
- [x] **Transactional outbox on `messages`** (`dispatch_status`: `DRAFT → READY_TO_DISPATCH → CLAIMED → DISPATCHED | DISPATCH_FAILED | CANCELLED_BY_TAKEOVER | CANCELLED_BY_OPT_OUT | UNKNOWN_DISPATCH`) atomically verifies `owner`, `owner_version`, suppression, and eligibility **before** releasing the DB lock.
- [x] Takeover cancels both pending `background_jobs` **and** unclaimed `READY_TO_DISPATCH` outbox rows inside one transaction.
- [x] Already-`CLAIMED`/in-flight external dispatch race documented honestly: PostgreSQL **cannot atomically roll back external HTTP calls**; UI/timeline surfaces `in_flight_ai_message_warning` and zero follow-up AI messages are allowed.

## 6. Database Consistency & Diagram Parity *(Corrected)*
- [x] All 14 pilot tables (`tenants`, `shipments`, `ndr_events`, `conversations`, `conversation_state`, `messages`, `action_requests`, `action_attempts`, `shipment_timeline`, `human_assignments`, `customer_suppressions`, `background_jobs`, `webhook_events`, `audit_logs`) match between table specs and Mermaid `erDiagram` (optional `brands` stays `[FUTURE]`).
- [x] `customer_suppressions` uniqueness scope clearly defined: `UNIQUE (tenant_id, phone_hash)`.
- [x] ER diagram does **not** label `shipments.awb`, `ndr_events.ndr_id`, or `customer_suppressions.phone_hash` as standalone `UK`; composite and partial uniqueness constraints match table specs verbatim (with ER legend).
- [x] `action_requests` self-referencing `supersedes_action_id` and revision columns shown in ER diagram.
- [x] Evaluator credential isolation captured via `conversations.eval_tms_key_enc` (nullable secret, encrypted, never logged/returned) and `tenants.is_eval_tenant`.

## 7. Evaluation Compatibility *(CRITICAL CORRECTION)*
- [x] Exact endpoint paths preserved verbatim: `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`.
- [x] `POST /api/eval/conversations` accepts evaluator-supplied **`tms_api_key`** and reads the **real** NDR & shipment from TMS (no hardcoded AWBs or sample JSONLs).
- [x] `POST /api/eval/conversations/{id}/messages` executes **real TMS write-backs synchronously** using the supplied key **before** returning the completed agent response.
- [x] `is_eval=true` provides logical dashboard/metrics isolation **only** — never skips TMS operations.
- [ ] **Open:** Verify remaining exact JSON request/response field names against official assessment spec before coding.

## 8. Deployment Readiness
- [x] Practical unattended live demo stack: Vercel (FE) + Render/Railway (API + Worker) + Supabase (Postgres), zero Redis dependency.
- [x] Explicit CORS, HTTPS, `/health`, `/health/ready`, and Incognito access testing planned.
- [ ] **Open:** Confirm selected hosting plan avoids sleep/spin-down during assessment window.

## 9. Unresolved Assumptions & Verification Items (`[VERIFY]`)
- [ ] Inspect authenticated TMS response JSON shapes (`GET /v1/ndr`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`, `POST /v1/shipments/{awb}/payment-mode`) and verify whether TMS allows updating a previously succeeded `reattempt`/`address`.
- [ ] Confirm TMS `Idempotency-Key` TTL/replay behavior (do not assume exactly-once guarantees beforehand), webhook payload schema, and signing/verification headers.
- [ ] Confirm exact assessment spec schemas for both `/api/eval/...` endpoints and TTL for purging `eval_tms_key_enc`.
- [ ] Confirm Gemini Flash-tier model ID, zero-training/paid-tier API privacy terms, and measured cost vs ₹10/rescue benchmark.
- [ ] Confirm Attempt 2 vs 3 cutoff, hub RTO cutoffs, non-Sunday holidays, ops contact for `close_politely`, reminder delay, cross-tenant `STOP` sharing vs tenant-scoped suppression, and PII retention period.
- [ ] Confirm outbound messaging provider idempotency keys & delivery receipts for `UNKNOWN_DISPATCH` / `opt_out_confirmation_status`.
- [ ] Confirm omitting `city`/`pincode` from Gemini prompts preserves EN/HI/Hinglish/TA accuracy during Phase 0.3 eval prototyping.
- [ ] Confirm SDK/platform telemetry disables prompt/body capture in Gemini error reports and trace exporters.
