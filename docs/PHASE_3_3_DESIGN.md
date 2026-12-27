# Phase 3.3 — Conversation Intelligence Design

**Modules:** `backend/app/services/conversation/{__init__,recovery_planner,templates,safety_guard,orchestrator}.py`

## 1. Dependency Map (Reusing Approved Phase 2 & 3.2 Services)
- **AI Foundation (Phase 3.2):** `detect_language()`, `extract_deterministic_fields()`, `build_encrypted_draft_updates()`, `decrypt_draft_field()`, `build_safe_ai_input()`, `AIExtractor`, `compute_response_cost_inr()`.
- **Suppression (Phase 2.5):** `SuppressionService.process_inbound_message()`, `sync_tms_opt_out_status()`, `enqueue_opt_out_confirmation()`, `build_opt_out_confirmation_text()`.
- **Rules (Phase 2.3):** `validate_reattempt_policy()`, `PincodePolicy`, `evaluate_promise_guard()`.
- **Actions (Phase 2.4):** `ActionRevisionCreator.create_revision()`, `ActionExecutor.execute_action()`.
- **Outbox (Phase 2.5):** `TransactionalOutboxService.create_outbound_message()`.

## 2. Exact 15 Recovery Scenarios (`RecoveryScenario`)
1. `REATTEMPT_SCHEDULING` — IST today..`+3` non-Sunday, slot `morning`/`afternoon`/`evening`.
2. `AVAILABILITY_CONFIRMATION` — asks missing date/slot; executes `REATTEMPT` when valid.
3. `ADDRESS_CORRECTION_PINCODE` — requires `line1`, `landmark`, `city`, 6-digit pincode + TMS `valid=true AND serviceable=true`; rejects 5-digit traps locally.
4. `PREPAID_CONVERSION` — explicit confirmation required → `{"mode": "prepaid"}`; link shared only when verified by TMS.
5. `NEVER_ORDERED` — never reattempts; confirmation → `RTO`.
6. `WRONG_CUSTOMER_OR_ORDER` — pauses automation, discloses zero order details, `HUMAN_HANDOFF`.
7. `EXPLICIT_STOP` — immediate local suppression, `OPTED_OUT`, cancels pending jobs/pre-start messages, `OPT_OUT` revision, single honest `OPT_OUT_CONFIRMATION`.
8. `AMBIGUOUS_OPT_OUT` — fail closed, skips Gemini, `HUMAN_HANDOFF`.
9. `ABUSIVE_MESSAGE` — zero TMS writes, single polite close (`close_politely_abuse`), `HUMAN_HANDOFF`.
10. `UNCLEAR_OR_OFF_TOPIC` — off-topic redirect; 2 unclear turns → `HUMAN_HANDOFF`.
11. `NO_REPLY_SINGLE_REMINDER` — `reminder_count <= 1`; escalates `WAITING_FOR_CUSTOMER → HUMAN_HANDOFF`.
12. `HUMAN_TAKEOVER` — `owner == HUMAN` pauses AI completely.
13. `UNSUPPORTED_LANGUAGE` — Tamil Unicode / Romanized Tamil / unknown scripts fail closed (`HUMAN_HANDOFF`, zero Gemini call).
14. `INVALID_OR_CONTRADICTORY_AI` — schema failures or contradictory intent+slots fail safe without actions; active/`UNKNOWN` actions block duplicate creation.
15. `PROMISE_DEMAND_REFUND_DISCOUNT` — strictly declined via `no_promise_decline` + `validate_outbound_safety()`.

## 3. Sync Eval vs Live Mode
- **`is_eval=True`:** executes full pipeline synchronously including real TMS action execution & verification before returning.
- **`is_eval=False`:** `enqueue_inbound_message()` runs hard safety gates synchronously and enqueues `PROCESS_INBOUND`; worker completes turn and enqueues `EXECUTE_ACTION` + `DISPATCH_OUTBOX`.
