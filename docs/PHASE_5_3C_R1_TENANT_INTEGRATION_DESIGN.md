# Phase 5.3C-R1 — Tenant-Scoped Customer Chat & Operator Console Integration Design

**Date:** 2026-12-27  
**Status:** **`STAGE A COMPLETE — STOP & AWAIT OWNER APPROVAL BEFORE STAGE B`**  
**Scope:** Design only. Zero authentication, credential, database, or route changes implemented yet.

---

## 1. The Exact Gap Being Solved

Today there are two completely disconnected flows:

| Flow | Endpoint | Tenant Used | `is_eval` | Visible in Operator Console? |
| --- | --- | --- | :---: | :---: |
| **A. Automated Evaluator Flow** *(must stay unchanged)* | `POST /api/eval/conversations` + `POST /api/eval/conversations/{id}/messages` | `eval-<sha256(tms_api_key)[:24]>` | `true` | **No** (by design — isolated from live KPIs and live operator tenant) |
| **B. Operator Console** | `GET /api/v1/shipments`, `GET /api/v1/conversations` | Operator's `principal.tenant_id` (e.g. `dellivery-pilot`) | `false` | Shows only live rows in that exact tenant |

Because **`/chat`** currently calls `POST /api/eval/conversations`, every real customer chat created in `/chat` lands inside an **isolated eval tenant** with `is_eval=true`. Logging in as `admin@example.com` (`dellivery-pilot`) correctly cannot see it, and `seed_local_demo.py` creates **separate synthetic rows**, not the same customer conversation.

We must fix this **without**:
- Weakening tenant isolation (`principal.tenant_id`).
- Changing the verbatim evaluator `POST /api/eval/*` contracts.
- Polluting live analytics/KPIs with automated evaluator runs.
- Exposing or storing raw TMS API keys in browser storage, URLs, or plaintext DB columns.
- Bypassing **`GAP-05`** (missing production per-tenant TMS credential vault resolver).

---

## 2. Two Distinct Flows Going Forward

### Flow A — Automated Evaluator Flow *(Unchanged)*
- Endpoints:
  - `POST /api/eval/conversations` (`{"awb","tms_api_key"}` → `{"conversation_id","messages":[{"text"}]}`)
  - `POST /api/eval/conversations/{id}/messages` (`{"text"}` → `{"messages":[{"text"}]}`)
  - `GET /api/eval/conversations/{id}/context` *(read-only UI card, eval-only)*
- Keeps evaluator-provided TMS key encrypted per conversation (`eval_tms_key_enc`), isolated `eval-*` tenant, `is_eval=true`, synchronous TMS execution.

### Flow B — Tenant-Scoped Customer Chat Flow *(New, Non-Evaluator)*
A customer conversation started in Flow B:
1. Belongs to an **explicit normal tenant** (e.g. `dellivery-pilot`, `is_eval_tenant=false`) with `is_eval=false` and `channel="web_chat"`.
2. Persists `shipments`, `ndr_events`, `conversations`, `conversation_state`, `messages`, `action_requests`, `shipment_timeline`, and `audit_logs` in that **exact tenant**.
3. Appears immediately as the **exact same `conversation_id` and transcript** in `/conversations`, `/conversations/[id]`, `/shipments`, and `/shipments/[awb]` when an authorized operator of that tenant signs in.
4. Supports atomic **Human Takeover**, **Operator Reply**, AI suppression while `owner == HUMAN`, **Release to AI**, and full audit/timeline logging on that **exact same row**.
5. **Never** requires the customer's browser to supply or store a TMS API key!

---

## 3. Core Architectural Question: TMS Credential Resolution (`GAP-05`)

For a non-evaluator Flow B chat to read NDRs and execute TMS writes inside a tenant, the backend must resolve that tenant's TMS API key **server-side**. Four options exist:

| Option | How TMS Key Is Resolved | Security | Effort / Migration | Suitable For | Trade-offs |
| --- | --- | :---: | :---: | --- | --- |
| **1. Server-side tenant credential reference (`Tenant.tms_api_key_ref` → env/secret map)** | `Tenant.tms_api_key_ref` stores a non-secret key name (e.g. `"TMS_KEY_PILOT"`), resolved strictly from server env/secret manager (`os.environ`). | **High** (zero key in DB or browser; existing column!) | **Low** (zero DB migration!) | **Local demo, single/few pilot tenants, Render env secrets** | Adding a new tenant requires adding an env var + restart; not self-serve SaaS scale (2,000 brands). |
| **2. Encrypted credential vault (KMS / Vault / encrypted DB table)** | External secret manager (AWS KMS/Secrets Manager, GCP Secret Manager, Vault) or dedicated encrypted tenant secret table with rotation & audit. | **Very High** | **High** (new infra/table + migration + rotation) | **Production multi-tenant (2,000 brands)** | Major infra scope; overkill before Stage B pilot verification. |
| **3. Explicit local-only sandbox credential config (`LOCAL_TENANT_TMS_API_KEY` / `dev` only)** | One env var allowed **only** when `APP_ENV in ("development", "test")` bound to a single named local tenant. | **Medium** (safe locally; **forbidden** in `staging`/`production`) | **Very Low** (zero migration) | **Localhost walkthrough only** | Does **not** work in deployed staging/production without Option 1 or 2. |
| **4. Temporary local demo mode (local DB / mocked TMS)** | Zero live TMS key — uses local DB NDR + deterministic offline/mock TMS adapter when `APP_ENV == "development"`. | **High** (zero external writes!) | **Very Low** | **Offline UI/takeover walkthrough only** | Clearly distinguished from live TMS integration; cannot prove real TMS write-back! |

---

## 4. Recommended Smallest Safe Design for Stage B (**Option 1 + Explicit Local Distinction**)

Use **Option 1 (`Tenant.tms_api_key_ref` → server env var lookup)** behind a small, typed `TenantCredentialResolver` boundary — keeping **`GAP-05`** honestly documented as *"env-ref pilot resolver only; full external vault deferred for 2,000-brand SaaS scale"*:

1. **Tenant Resolution (No Guessing, No Cross-Tenant Leakage):**
   - Route prefix: **`/api/v1/customer-chat/...`** (completely separate from `/api/eval/*`).
   - Request identifies the **tenant by non-secret `tenant_slug` / `tenant_name`** (or defaults only when `DEFAULT_CUSTOMER_CHAT_TENANT` is configured explicitly server-side) — **never** falls back to a different tenant or `eval-*` tenant.
   - Rejects any tenant where `is_eval_tenant == True` (`403`/`404`).
2. **TMS Credential Resolution (Server-Side Only):**
   - Reads `Tenant.tms_api_key_ref` (column **already exists** in `tenants` table — zero DB migration!).
   - Validates `tms_api_key_ref` matches a strict allowlist pattern (`^[A-Z][A-Z0-9_]{2,63}$`, e.g., `TENANT_TMS_KEY_PILOT`).
   - Resolves strictly from server env (`os.environ.get(ref)`). **Never** logs, returns, or accepts raw TMS keys from the customer browser in this flow.
   - **Fail closed:** If `tms_api_key_ref` is `NULL` or the env var is unset, returns safe HTTP `503` (`tenant_tms_not_configured`) — **never** fabricates credentials or falls back to a global key!
   - Keeps `build_background_worker()` / `run_worker_daemon()` fail-closed in `staging`/`production` unchanged until full `GAP-04` + vault-backed `GAP-05` are explicitly approved.
3. **Public Customer Session Auth (Opaque Signed Session Token — Not Bare UUID!):**
   - On `POST /api/v1/customer-chat/conversations` (`{"tenant_name", "awb"}`):
     - Fetches the real NDR from TMS using the server-resolved tenant key, ingests with **`is_eval=False`**, `channel="web_chat"`, **`source=NdrSource.POLL` (or `WEBHOOK`? Note: keep existing `NdrSource` enum — zero migration!)**.
     - Issues a short-lived **HMAC-signed opaque customer session token** scoped strictly to `(tenant_id, conversation_id)` (or opaque random token hashed in memory/cookie), **separate** from operator `ndr_session` cookies so customers can **never** call operator `/api/v1/conversations` or `/api/v1/shipments` endpoints!
   - Customer sends turns via `POST /api/v1/customer-chat/conversations/{id}/messages` and reads safe card/history via `GET /api/v1/customer-chat/conversations/{id}` — both requiring the matching customer-chat session token (preventing enumeration/IDOR across customers!).
   - Browser `/chat` tab offers **two clearly labelled modes**:
     - **Tenant Customer Chat (Live Operator Console):** enters `Tenant` + `AWB` (zero TMS key in browser!). Appears **live** in `/conversations` and `/shipments` for operators of that exact tenant!
     - **Evaluator Sandbox Mode (`/api/eval/*`):** existing `AWB` + `TMS API Key` flow preserved 100% verbatim for automated grading!
4. **Synchronous vs Async Processing:**
   - Because no autonomous production worker runs yet, Flow B executes the turn through the same `ConversationOrchestrator` (`STOP` gate → persistent workflow → deterministic date parser → PII gate → Gemini → rules → fenced `ActionExecutor` → `validate_outbound_safety()` → persisted `Message` + `ShipmentTimeline` + `AuditLog`).
   - Uses `is_eval=False` in DB rows, while passing an explicit `execute_sync=True` mode flag (to be added cleanly in Stage B) so Flow B executes TMS writes synchronously **only** when configured — **never** marking an unverified write as succeeded!
   - When an operator takes over (`owner == HUMAN`), Flow B persists the customer message, returns **zero AI reply** (`owner == HUMAN`), and surfaces the message directly to the operator in `/conversations/[id]`!
5. **Security & Privacy Invariants Preserved:**
   - Zero TMS keys in browser storage, URLs, or plaintext DB columns.
   - Zero cross-tenant reads or writes (`tenant_id` matched everywhere).
   - `STOP` suppression, `owner_version` takeover fencing, `Idempotency-Key`, immutable `action_requests`, `UNKNOWN` safety, and `PREPAID_PENDING` separation all reused unchanged.
   - Live metrics include Flow B (`is_eval=false`) and exclude Flow A (`is_eval=true`).
   - No DB migrations needed (`Tenant.tms_api_key_ref` and `conversation_state.collected_data["workflow"]` already exist!).

---

## 5. Exact Approval Decision Needed Before Stage B

Please confirm you approve **Option 1 (`Tenant.tms_api_key_ref` → server env var lookup + `/api/v1/customer-chat/*` + signed customer session token + `execute_sync=True` option)**, **or** tell me if you prefer:
- **Option 3 (local-only sandbox env var, forbidden in prod/staging)** for fastest localhost walkthrough, OR
- **Option 4 (local mock-TMS mode)** with zero live TMS calls in Flow B.

Once approved, I will implement **Stage B**, re-run the **single complete PostgreSQL 18.4 suite** (**Stage D**), and update all owner guides (**Stage E**).
