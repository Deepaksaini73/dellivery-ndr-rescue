# Phase 4.6D-R1 — Security & Reliability Review

**Status:** **`READY FOR INDEPENDENT REVIEW`** *(NOT a production readiness certification)*

---

## 1. Critical Reliability Fix — Single-Transaction Outbox Enqueue

- **Defect eliminated:** Previously, a crash or DB error between committing `Message` and calling `PostgresJobQueue.enqueue()` left an orphaned `READY_TO_DISPATCH` reply that subsequent same-key retries would replay without dispatching.
- **Fix verified:** `enqueue_in_session()` inserts `BackgroundJob` inside the exact same transaction as `Message`, `AuditLog`, and `ShipmentTimeline`. Any SQL failure rolls back all four records (`(0, 0, 0, 0)` verified on PG18).
- **Legacy orphan safety:** `find_orphaned_ready_operator_messages()` is strictly read-only — it never auto-enqueues or risks duplicating an external customer message.

---

## 2. Ambiguous Reply Safety & Anti-Duplication

- **Defect eliminated:** Previously, clicking `Start New Reply` immediately after a timeout could discard the unresolved reply's `Idempotency-Key` before reconciling whether the server had accepted it.
- **Fix verified:** `ReplyComposer` enforces a pure state machine blocking `Start New Reply` until a manual `Refresh Transcript` succeeds. Failed refreshes keep draft, key, and ambiguity locked. Successful refreshes never auto-submit or auto-retry. Confirmed `POST` success (including replay) clears draft and key even if the follow-up `GET` fails.
- **Honest delivery semantics:** UI explicitly distinguishes unknown outcome, queued (`READY_TO_DISPATCH`), dispatch started (`CLAIMED`/`DISPATCH_STARTED`), provider accepted (`DISPATCHED`), and unconfirmed customer delivery (delivery receipts unavailable).

---

## 3. Redaction Coverage & Explicit Limitations

### Covered (for `messages.body_redacted` only; `body_raw` untouched)
- Indian phones (`+91` / 10-digit) and international/separated phones (spaces, hyphens, parentheses, `>=10` digits).
- Email addresses.
- Labelled OTP/PIN/passcode/CVV/verification/2FA/MFA codes, reversed wording (`"918273 is your OTP"`), and conservative unlabelled 6-digit auth-context phrases (`enter/share/use/type/confirm/verify with`).
- Grouped 12/16-digit and contiguous 12–19-digit identifiers (card/Aadhaar-like).
- JWTs, known prefixed API keys (`sk_`/`pk_`, `AIza`, `AKIA`, `gh[pousr]_`, `glpat-`, `xox*`), inline secret pairs, and unlabelled mixed-alphanumeric tokens `>=32` chars.
- Fail-closed (`[REDACTED_SENSITIVE_CONTENT]`) on control characters and private-key/high-risk credential markers.

### Explicitly NOT Guaranteed (Limitations)
- Regex redaction is **not** exhaustive NLP DLP: free-form unlabelled names, street addresses, or novel secret formats outside these patterns may remain unmasked.
- Short unlabelled 4–5 digit codes without auth phrasing are intentionally left readable to avoid corrupting order IDs, amounts, dates, and quantities.
- `messages.body_raw` preserves exact outbound customer-facing text; strict DB role access control and retention TTL remain required operational controls before production launch.

---

## 4. Security Regression Summary

- **Tenant isolation & RBAC:** Cross-tenant mutations/reads denied (`404`); `OPERATOR` denied (`403`) on `release_takeover` & `resolve_unknown`.
- **CSRF & Cookies:** Unchanged; verified end-to-end in real Chrome against FastAPI.
- **Cache-Control:** `private, no-store` enforced on `/api/v1/shipments`, `/api/v1/conversations`, `/api/v1/actions`, and unhandled `500` responses; `/health` unaffected.
- **Audit/Timeline/Log privacy:** Zero raw message text, evidence refs, or release reasons in `audit_logs`, `shipment_timeline`, or error payloads.
- **Zero `.env` / secret exposure:** No `.env` files read, modified, or packaged in the review archive.
