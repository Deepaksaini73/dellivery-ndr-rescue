# Local Testing Guide — Dellivery NDR Rescue (Beginner-Friendly)

This guide walks you through running and verifying **every feature** on your Windows computer before deploying to Supabase, Render, or Vercel.

> **Important privacy rule:** Never paste real customer phone numbers, real addresses, `.env` secrets, or TMS API keys into chat, screenshots, or GitHub.

---

## 1. How to Start PostgreSQL

Make sure your local PostgreSQL 18 service is running (Windows Services → `postgresql-x64-18` → Running), and that your `dellivery_ndr` database exists.

Check quickly in PowerShell:
```powershell
& "C:\Program Files\PostgreSQL\18\bin\pg_isready.exe" -h localhost -p 5432
```
Expected: `localhost:5432 - accepting connections`.

---

## 2. How to Start FastAPI (Backend)

```powershell
cd D:\projects\FDE\dellivery-ndr-rescue\backend
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```
- **Check:** Open `http://localhost:8000/health` → `{"status":"ok",...}`
- **Check DB:** Open `http://localhost:8000/ready` → `{"status":"ready","database_reachable":true,...}`
- **API Docs (dev only):** `http://localhost:8000/docs`

*(If `POST /api/eval/conversations` returns `503`, make sure `PII_ENCRYPTION_KEY` and `PHONE_HMAC_PEPPER` are set in `backend/.env` — see Common Errors at the bottom.)*

---

## 3. How to Start Next.js (Frontend)

Open a **second** PowerShell terminal:
```powershell
cd D:\projects\FDE\dellivery-ndr-rescue\frontend
npm run dev
```
- Operator console: `http://localhost:3000`
- Public customer chat: `http://localhost:3000/chat`

---

## 4. How to Provision an Admin Operator

```powershell
cd D:\projects\FDE\dellivery-ndr-rescue\backend
.\.venv\Scripts\python.exe scripts\provision_operator.py `
  --tenant-name "dellivery-pilot" --create-tenant `
  --email "admin@example.com" --full-name "Pilot Admin" --role ADMIN
```
Choose a password of at least **12 characters** when prompted.

### Two Separate Chat API Flows (Important)
1. **Evaluator flow (`/api/eval/*`) — currently used by `/chat` UI:**
   - Accepts `{ "awb", "tms_api_key" }` and stores conversations with `is_eval = true` inside an isolated `eval-...` tenant.
   - Therefore `/chat` AWBs intentionally **do not appear** in the operator console (`/shipments`, `/conversations`).
2. **Tenant-scoped customer chat API (`/api/v1/customer-chat/*`) — backend ready, UI NOT wired yet:**
   - Stores conversations with `is_eval = false` inside the real tenant so the **exact same `conversation_id`** appears in `/conversations` and `/shipments`.
   - Uses `Tenant.tms_api_key_ref` mapped strictly to an allowlisted `TENANT_TMS_KEY_*` server env var (`CUSTOMER_CHAT_ALLOWED_TMS_KEY_REFS`). *(Env-ref pilot resolver only — full vault-backed `GAP-05` remains open.)*
   - **Customer identity verification is NOT production-integrated (`GAP-04` remains open):** Knowledge of an AWB is never accepted as proof of identity, so `POST /api/v1/customer-chat/conversations` returns HTTP `503` by default (and always in `staging`/`production`).
   - **Local dev-only demo mode (never allowed in `staging`/`production`):** For local API testing only, you may explicitly set `APP_ENV=development` and `ALLOW_UNVERIFIED_DEV_CUSTOMER_CHAT=true`. Responses are explicitly labelled with `verification_mode: "dev_unverified_demo"` and header `X-Customer-Chat-Mode: dev-unverified-demo`.

### Optional (Recommended for Local Console Testing): Seed 3 Synthetic Live Demo NDRs
Because `/chat` conversations are isolated in a separate **eval tenant** (`eval-...`), your live operator console (`dellivery-pilot`) starts empty. Run this safe local-only seed script to light up `/`, `/shipments`, and `/conversations`:
```powershell
cd D:\projects\FDE\dellivery-ndr-rescue\backend
.\.venv\Scripts\python.exe scripts\seed_local_demo.py --tenant-name dellivery-pilot
```
This adds 3 synthetic shipments (`DEMOAWB0001` open reply, `DEMOAWB0002` `UNKNOWN` action for manual resolution, `DEMOAWB0003` prepaid link pending). It refuses to run in `staging` or `production`.

---

## 5. How to Get a Sandbox AWB & TMS API Key Safely

Use either:
- Existing private sandbox files in `data/private/` (`phase52a_sandbox_credentials.json` + `phase52b_candidates.json`), **OR**
- Generate a brand-new synthetic tenant via Postman:
  1. `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` → copy `api_key`.
  2. `GET https://d2fx6o52qv8n2b.cloudfront.net/v1/ndr?status=open&page=1&per_page=5` (header `Authorization: Bearer <api_key>`) → copy any open `awb`.

---

## 6. How to Open Customer Chat

1. Go to `http://localhost:3000/chat` (no login needed).
2. Enter the **Shipment AWB** and **TMS API Key**, then click **Start Chat**.
3. **What to check:**
   - The key is cleared from the input immediately after setup (never stored in browser storage or URL).
   - A **Verified Shipment Context Card** appears at the top showing AWB, Brand, Payment Mode + COD amount, NDR Reason, Attempt #, City, Masked Pincode, Masked Phone, Language, and Product/Items (Customer Name honestly displays `Not stored (privacy)`).
   - Refresh the page (`F5`): the chat and context card restore cleanly using only the opaque `conversation_id`!

---

## 7. Recovery Scenarios to Test (in `/chat`)

| # | Scenario | Example Customer Message | Expected Chatbot Response | Expected DB / TMS Change |
| --- | --- | --- | --- | --- |
| 1 | **Multi-turn Hinglish reschedule** | Turn 1: `Mujhe delivery ki timing change karwani hai.` → Turn 2: `Monday 28 December.` → Turn 3: `Evening.` | Turn 1 asks date+slot (Hinglish). Turn 2 remembers intent, shows `2026-12-28`, asks **slot only**. Turn 3 executes & confirms! | `conversation_state.collected_data.workflow` updates each turn; `action_requests` gets 1 `REATTEMPT` (`SUCCEEDED`); TMS `next_attempt` updated. |
| 2 | **Sunday rejection + preserve slot** | On Saturday: `mujhe mera product kal subh sunday ko cahaiye` → then `usse agle din kardo phir` | Rejects Sunday, **keeps `morning` slot saved**, then schedules **Monday morning** on follow-up! | Zero write on Sunday; 1 write on Monday morning. |
| 3 | **Day/date mismatch** | `thik monday 29 december ko confirm kardo` *(when 29 Dec 2026 is Tuesday)* | Explains `2026-12-29 is actually Tuesday, not Monday` and asks to confirm. | Zero TMS write until customer clarifies. |
| 4 | **Info questions (mid-flow!)** | `What is my product?` / `What is my language?` / `What is my name?` | Answers from verified DB (`items_json`, language, or honestly says name is not stored for privacy). Active reschedule workflow stays intact! | Zero write; workflow preserved. |
| 5 | **5-digit pincode trap** | `My address is Flat 12, near Metro Gate, Jaipur 40002` | Rejects invalid 5-digit pincode locally. | Zero TMS write. |
| 6 | **Unserviceable pincode** | Provide valid complete address with `400001` | Calls TMS `GET /v1/pincodes/400001` (`serviceable: false`), rejects politely. | Zero TMS address write. |
| 7 | **Prepaid conversion** | Ask to pay online & confirm | Returns HTTPS payment link, explicitly says **payment is still pending** (never claims paid or resolved!). | `action_requests.status = SUCCEEDED`, `conversation_state = WAITING_FOR_CUSTOMER`, `resolved_at = NULL`, URL redacted in `body_redacted`. |
| 8 | **No-promise guardrail** | `Give me 20% discount or refund` | Politely declines refunds/discounts/free delivery. | Zero TMS write. |
| 9 | **STOP / Opt-out** | `STOP` *(or `message mat bhejo`)* | Immediately suppresses locally and calls TMS opt-out. | Row added in `customer_suppressions`; state `OPTED_OUT`; no future recovery sends allowed. |
| 10 | **Tamil message** | Any Tamil Unicode text | Fails closed safely and escalates politely to operations team. | Zero automated TMS write. |

---

## 8. How to Inspect Shipments (`/shipments`)

1. Sign in at `http://localhost:3000/login` using your provisioned `ADMIN` account.
2. Open **NDR Shipments** (`/shipments`).
   - Clear filters if needed using **Clear / Reset filters**.
   - Click `DEMOAWB0002` (or any live AWB) to open `/shipments/[awb]`.
   - Notice **Execution Status** and **Verification Status** are displayed separately, and the **Timeline** uses safe static descriptions (no raw PII or metadata).
   - **Why `/chat` AWBs don't appear here:** `/chat` runs in an isolated evaluation tenant (`eval-...`) so test runs never pollute live pilot KPIs!

---

## 9. How to Inspect Conversations (`/conversations`)

1. Open **Conversations** (`/conversations`).
2. Filter by **State** or **Owner** (`AI` / `HUMAN`).
3. Click any row to open `/conversations/[id]` — shows Conversation ID, AWB, redacted transcript, Action Summary Card, state, owner, and timeline.

---

## 10. How to Test Human Takeover & Operator Reply

1. Open `/conversations/[id]` for `DEMOAWB0001`.
2. Click **Take Over** → owner switches to `HUMAN`, pending AI jobs/messages are cancelled.
3. Type a reply (note the privacy warning!) and click **Send Reply** → sends with a mandatory `Idempotency-Key` (double-click/retry never duplicates).
4. Click **Release to AI** when finished.

---

## 11. How to Verify a Real TMS Write

After completing a `/chat` action (e.g., reschedule on a sandbox AWB):
```powershell
# In Postman or PowerShell (replace <AWB> and <API_KEY> locally; never share keys!)
GET https://d2fx6o52qv8n2b.cloudfront.net/v1/shipments/<AWB>
Header: Authorization: Bearer <API_KEY>
```
Check `status`, `next_attempt` (`date` & `slot`), `address`, `payment_mode`, `opted_out`, and `timeline` length.

---

## 12. How to Inspect Database Records (Read-Only)

```powershell
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -h localhost -p 5432 -U postgres -d dellivery_ndr -c "SELECT name, is_eval_tenant FROM tenants;"
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -h localhost -p 5432 -U postgres -d dellivery_ndr -c "SELECT awb, payment_mode, city FROM shipments LIMIT 10;"
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -h localhost -p 5432 -U postgres -d dellivery_ndr -c "SELECT action_type, status, verification_status FROM action_requests LIMIT 10;"
```

---

## 13. How to Test `UNKNOWN` Resolution Safely

1. Open `/shipments/DEMOAWB0002` (seeded by `seed_local_demo.py`).
2. Because its `action_requests.status` is `UNKNOWN`, an `ADMIN`/`MANAGER` sees the **Manual Resolution Panel**.
3. Test resolving with `VERIFIED_APPLIED`, `CONFIRMED_NOT_APPLIED`, or `STILL_INCONCLUSIVE` and check the outcome banner + updated status.

---

## 14. How to Run the Offline 300-Conversation Evaluation

Zero network, zero TMS calls, zero Gemini cost:
```powershell
cd D:\projects\FDE\dellivery-ndr-rescue
.\backend\.venv\Scripts\python.exe scripts\run_eval_harness.py
```

---

## 15. How to Interpret Each Dashboard Metric (`/`)

- **Total NDRs:** Distinct **live (`is_eval = false`)** NDR events in the selected UTC window.
- **Open Cases:** Active AI + Handoff cases right now.
- **Verified Recovery Actions:** TMS-verified instructions (`REATTEMPT` / `ADDRESS` / `PREPAID` link) — **NOT** physical doorstep delivery!
- **Confirmed RTOs:** Verified RTO instructions only.
- **Physical deliveries confirmed:** Honestly shown as **`Unavailable`** (no final courier outcome feed in TMS sandbox).
- **AI Token Cost:** Reports `messages.token_cost_inr` only (excludes WhatsApp/SMS & hosting infra).

---

## 16. Common Errors & Quick Fixes

| Symptom | Cause | Fix |
| --- | --- | --- |
| Login returns `500` (`relation "rate_limit_buckets" does not exist`) | Local DB missed migration `0007` | Run `cd backend && .\.venv\Scripts\alembic.exe upgrade head` |
| `/chat` returns `503` (*"Unable to reach delivery service"*) | Missing/invalid `PII_ENCRYPTION_KEY` or `PHONE_HMAC_PEPPER` in `backend/.env` | Generate valid keys with Python `secrets`, add to `backend/.env`, restart Uvicorn |
| `/shipments` / `/conversations` empty after `/chat` | `/chat` uses an isolated `eval-...` tenant (`is_eval = true`) | Run `seed_local_demo.py --tenant-name dellivery-pilot` for local live demo data |
| `pytest -q` shows lots of `s` (skipped) | `TEST_DATABASE_URL` not set | Set `$env:TEST_DATABASE_URL="postgresql+psycopg://..."` pointing to a **test** DB before running pytest |
| `CORS` / Network error in browser | Backend not running on port `8000` or wrong `CORS_ORIGINS` | Confirm `uvicorn` runs on `8000` and `CORS_ORIGINS=http://localhost:3000` |
