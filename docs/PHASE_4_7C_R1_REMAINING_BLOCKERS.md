# Phase 4.7C-R1 — Remaining Blockers

**Date:** 2026-12-26

1. **Live TMS sandbox verification through `/chat` (`NOT VERIFIED`):**
   - Requires an evaluator-authorized sandbox TMS API key and open synthetic NDR AWB. (Not read from `.env` and never mocked as live verification.)
2. **Live cloud deployment (`NOT DEPLOYED`):**
   - Supabase PostgreSQL provisioning (`0001`–`0007`), append-only DB grants on `audit_logs`/`shipment_timeline`, Render API deployment, and Vercel frontend deployment remain pending operator execution using [PHASE_4_7C_R1_DEPLOYMENT_GUIDE.md](PHASE_4_7C_R1_DEPLOYMENT_GUIDE.md).
3. **Cross-site operator cookie check in production hosting:**
   - Separate `*.vercel.app` and `*.onrender.com` domains may require a shared parent domain or Next.js rewrite proxy for `SameSite=Lax` `HttpOnly` cookies (does **not** affect public `/chat`, which uses `credentials: "omit"`).
4. **Deferred production gaps (unchanged from Phase 4.7C):**
   - `GAP-04` (real WhatsApp provider — deferred external dependency)
   - `GAP-05` (per-tenant TMS credential vault resolver & scheduled `GET /v1/ndr` poller — `OPEN`; keeps `staging`/`production` worker blocked)
   - `GAP-01` (verified TMS webhook signing contract) & `GAP-12` (remaining `[UNVERIFIED]` live TMS behaviors)
   - `GAP-13` (Gemini paid-tier DPA, model ID, eval accuracy & INR cost vs ₹10 target)
   - `GAP-03`/`GAP-08`/`GAP-11` staging checks (POSIX `SIGTERM` drain, TLS/HSTS, `CSP`, live Supavisor `port 6543` role-level `statement_timeout`)
