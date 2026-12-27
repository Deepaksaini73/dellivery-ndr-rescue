# Phase 4.2 — Authentication & RBAC Security Review

**Status:** **PASS (ready for independent review; live Supabase & production domain cookie deployment not yet executed)**

## Verified Security Controls
| Control | Status | Evidence |
| --- | --- | --- |
| Password hashing | **PASS** | Python stdlib `hashlib.scrypt` (`n=16384, r=8, p=1, dklen=32`, 16B CSPRNG salt, OpenSSL-backed); constant-time `hmac.compare_digest`; dummy verification for unknown emails. |
| No plaintext passwords or hash exposure | **PASS** | `AuthUserResponse` and `OperatorSummaryResponse` structurally omit `password_hash`; `password_hash` redacted in `REDACTED_KEYS`. |
| Server-side opaque sessions | **PASS** | 256-bit CSPRNG token (`secrets.token_urlsafe(32)`); only SHA-256 `token_hash` stored in `operator_sessions`. Raw tokens never stored or returned in JSON. |
| Cookie attributes | **PASS** | `ndr_session` is `HttpOnly`, `SameSite=lax` (configurable), `Secure=true` in `production` (`effective_session_cookie_secure`), `Path=/`, `Max-Age=28800`. |
| Session rotation, expiry & revocation | **PASS** | Prior cookie revoked on every login; expired/revoked/inactive sessions fail closed with `401`; deactivating or changing role immediately revokes all active cookie sessions for that operator. |
| Failed-login audit durability | **PASS** | `POST /api/v1/auth/login` commits PII-safe `operator_login_failed` (`reason: invalid_password \| inactive`) before raising the identical generic `401 invalid_credentials` response (no password, hash, email, or token logged). Verified on PG18. |
| No fallback on invalid cookie | **PASS** | Sending an invalid session cookie alongside a valid Bearer token still fails closed with `401`. |
| CSRF protection | **PASS** | Cookie-authenticated `POST`/`PUT`/`PATCH`/`DELETE` enforce `Origin`/`Referer` allowlist validation + session-bound constant-time `X-CSRF-Token` check against `csrf_token_hash` and `ndr_csrf` cookie. Safe `GET`/`HEAD`/`OPTIONS` exempt. |
| Wildcard CORS forbidden | **PASS** | `Settings.forbid_wildcard_cors_with_credentials` rejects `"*"` when credentials are enabled; explicit `allow_methods`, `allow_headers`, and `expose_headers`. |
| RBAC & default-deny | **PASS** | `ADMIN` / `MANAGER` / `OPERATOR` matrix enforced server-side via `require_permission()`; `has_permission()` returns `False` for unknown permissions; inactive accounts rejected (`401`). |
| No public registration / self-lockout | **PASS** | `POST /api/v1/auth/register` returns `404`; provisioning uses controlled CLI (`getpass` or `--password-stdin`, no `--password` flag); admins cannot deactivate or demote themselves (`409`). |
| Tenant isolation (IDOR) | **PASS** | `/api/v1/operators` scopes strictly to `principal.tenant_id`; cross-tenant updates return `404`. |
| Zero browser token storage | **PASS** | Static scan confirmed zero `localStorage`/`sessionStorage` code usage (comment only in `client.ts`); CSRF token lives strictly in React memory. |
| Zero sensitive auth logs | **PASS** | `password`, `password_hash`, `token_hash`, `session_token`, `csrf_token`, `csrf_token_hash`, `x-csrf-token`, `ndr_session`, `ndr_csrf` included in `REDACTED_KEYS`. |

## Honest Remaining Limitations
1. **Production cross-origin cookies:** Separate-domain Vercel + Render deployments require either a shared parent domain (e.g. `app.domain` + `api.domain` with `SameSite=None; Secure`) or same-origin Next.js `/api/*` rewrite proxying.
2. **No login rate limiting / lockout yet:** Adding per-IP/per-email brute-force throttling in production is recommended before public exposure.
3. **No server-side Next.js middleware guard:** Route protection currently runs via `ProtectedRoute` + server-verified `GET /api/v1/auth/me` (never renders protected content while unresolved). Same-origin deployments can add Edge cookie presence checks as an optimization.
4. **No automated visual browser check:** Chrome remote debugging (`DevToolsActivePort`) is unavailable in this environment; visually inspect `/login`, header Sign Out, and role-filtered sidebar once in a browser.
5. **No email password reset / MFA:** Explicitly out of scope for Phase 4.2.
6. **Live Supabase migrations:** Migration `20261225_0005` verified only on temporary local PostgreSQL 18, not live Supabase.
7. **Backend `ruff` / `mypy`:** Not installed in `backend/.venv`.
8. **Legacy HMAC Bearer service tokens:** `verify_operator_token()` accepts trusted non-browser/service credentials signed by backend-only `OPERATOR_AUTH_SECRET` (never exposed to frontend code) and preserves Phase 3.5 compatibility. Because it trusts signed claims directly without querying `operators`, DB deactivation or role changes do **not** automatically revoke already-issued Bearer tokens until expiry or secret rotation. Browser clients MUST use opaque `HttpOnly` `operator_sessions` cookies only.
