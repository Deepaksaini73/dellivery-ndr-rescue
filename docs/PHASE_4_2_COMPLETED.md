# Phase 4.2 — Authentication & RBAC (Completed)

**Status:** **`COMPLETE — READY FOR REVIEW`**  
**Database Migration:** `20261225_0005_operators_and_sessions.py` *(reversible; preserves `0001`–`0004`)*  
**Dependencies Added:** **None** *(reuses stdlib `hashlib.scrypt`, existing FastAPI/SQLAlchemy, and Node 22 `node:test`)*  
**Next Phase:** **Phase 4.3 (`NOT STARTED`)**

---

## 1. Deliverables Implemented
- **Design:** [PHASE_4_2_DESIGN.md](PHASE_4_2_DESIGN.md)
- **Security review:** [PHASE_4_2_SECURITY_REVIEW.md](PHASE_4_2_SECURITY_REVIEW.md)
- **Backend:**
  - Password hashing (`scrypt`, constant-time verify, dummy timing work): [passwords.py](../backend/app/core/passwords.py)
  - SQLAlchemy models (`Operator`, `OperatorSession`): [operator.py](../backend/app/models/operator.py), registered in [__init__.py](../backend/app/models/__init__.py)
  - Alembic migration `20261225_0005`: [20261225_0005_operators_and_sessions.py](../backend/alembic/versions/20261225_0005_operators_and_sessions.py)
  - Config & logging hardening (cookie settings, no wildcard CORS, auth/CSRF keys redacted): [config.py](../backend/app/core/config.py), [logging.py](../backend/app/core/logging.py), [main.py](../backend/app/main.py)
  - Auth core (opaque cookie sessions, session rotation/revocation, CSRF + Origin/Referer validation, `MANAGE_OPERATORS` permission, default-deny `has_permission()`, Bearer backward compatibility): [auth.py](../backend/app/core/auth.py)
  - Pydantic schemas: [auth.py](../backend/app/schemas/auth.py)
  - Endpoints: [auth.py](../backend/app/api/v1/auth.py) (`POST /api/v1/auth/login`, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me`) and [operators.py](../backend/app/api/v1/operators.py) (`GET`/`POST` `/api/v1/operators`, `PATCH /api/v1/operators/{id}`), wired in [router.py](../backend/app/api/router.py)
  - Controlled provisioning CLI: [provision_operator.py](../backend/scripts/provision_operator.py)
- **Frontend:**
  - Types: [auth.ts](../frontend/src/types/auth.ts), updated [navigation.ts](../frontend/src/types/navigation.ts) & [index.ts](../frontend/src/types/index.ts)
  - Auth helpers: [permissions.ts](../frontend/src/lib/auth/permissions.ts), [validation.ts](../frontend/src/lib/auth/validation.ts), [session-state.ts](../frontend/src/lib/auth/session-state.ts)
  - Extended API client (`credentials: "include"`, in-memory `X-CSRF-Token`, `onUnauthorized`, `post`/`patch`/`delete`): [client.ts](../frontend/src/lib/api/client.ts), [auth.ts](../frontend/src/lib/api/auth.ts), [index.ts](../frontend/src/lib/api/index.ts)
  - Auth UI & route protection: [auth-provider.tsx](../frontend/src/components/auth/auth-provider.tsx), [protected-route.tsx](../frontend/src/components/auth/protected-route.tsx), [page.tsx](../frontend/src/app/login/page.tsx) (`/login`)
  - Updated shell: [nav-config.ts](../frontend/src/components/layout/nav-config.ts), [sidebar.tsx](../frontend/src/components/layout/sidebar.tsx), [header.tsx](../frontend/src/components/layout/header.tsx), [app-shell.tsx](../frontend/src/components/layout/app-shell.tsx), [layout.tsx](../frontend/src/app/layout.tsx), [page.tsx](../frontend/src/app/page.tsx)
- **Tests:**
  - Backend (PG18): [test_auth_rbac_csrf_postgres.py](../backend/tests/test_auth_rbac_csrf_postgres.py), updated [test_db_models.py](../backend/tests/test_db_models.py)
  - Frontend (Node built-in `node:test`): [auth-foundation.test.cjs](../frontend/tests/auth-foundation.test.cjs), [tsconfig.test.json](../frontend/tsconfig.test.json)

## 2. Environment Variables
Backend (`backend/.env.example`):
- `DATABASE_URL` — PostgreSQL connection string
- `CORS_ORIGINS` — explicit comma-separated origins (wildcard `*` rejected; default `http://localhost:3000`)
- `SESSION_TTL_SECONDS` (default `28800`), `SESSION_COOKIE_NAME` (`ndr_session`), `CSRF_COOKIE_NAME` (`ndr_csrf`), `SESSION_COOKIE_SAMESITE` (`lax`), `SESSION_COOKIE_SECURE` (defaults `true` when `APP_ENV=production`)
- `OPERATOR_AUTH_SECRET` — optional, for trusted non-browser HMAC Bearer callers

Frontend (`frontend/.env.local`):
- `NEXT_PUBLIC_API_BASE_URL` (public URL only, default `http://localhost:8000` — **must match hostname** of frontend, e.g. both `localhost`, so browser sends cookies)

## 3. First Administrator Provisioning
```powershell
cd D:\projects\FDE\dellivery-ndr-rescue\backend
.\.venv\Scripts\python.exe scripts\provision_operator.py `
  --tenant-name "dellivery-pilot" --create-tenant `
  --email "admin@example.com" --full-name "Pilot Admin" --role ADMIN
```
Prompts securely for password via `getpass` (minimum 12 characters). Never pass a password as a CLI argument.

## 4. Verification Results
- **Alembic round-trip (temporary local PostgreSQL 18, `127.0.0.1:55432`):**
  - `upgrade head` (`0001 → 0005`): **PASS**
  - `downgrade -1` (`0005 → 0004`): **PASS**
  - `upgrade head` (`0004 → 0005`): **PASS**
  - `alembic check`: **`No new upgrade operations detected.`**
- **Full backend suite (PG18, incl. 4 new Phase 4.2 auth/RBAC/CSRF/CLI tests):** **`592 passed, 1 warning in 22.71s`** (`0 failed`, `0 skipped`; pre-existing `StarletteDeprecationWarning`)
- **Frontend `typecheck` (`tsc --noEmit`):** **PASS** (0 errors)
- **Frontend `lint` (`next lint`):** **PASS** (`✔ No ESLint warnings or errors`)
- **Frontend `build` (`next build`, Next.js 15.5.31):** **PASS** (`/` `3.33 kB`, `/login` `2.9 kB`, statically prerendered)
- **Frontend unit tests (`node:test` on compiled TS):** **`9 passed, 0 failed, 0 skipped`**
- **Static security hygiene scan:** **PASS** (0 real hits for `localStorage`, `sessionStorage`, `dangerouslySetInnerHTML`, `innerHTML`, `eval(`, secrets, `@ts-ignore`, `any`, or `console.log`)
- **Not run:** `ruff`/`mypy` not installed in `backend/.venv`; automated Chrome DevTools visual check unavailable (`DevToolsActivePort` missing).

## 5. Final Security Review Corrections
- **Correction A — Failed-login audit persistence:** [auth.py](../backend/app/api/v1/auth.py) now commits the PII-safe `operator_login_failed` `AuditLog` record (`reason: invalid_password | inactive`) before raising the identical generic `401 invalid_credentials` response. Unknown emails still receive the identical generic `401` after dummy `scrypt` verification and create no orphan failure row. Verified with explicit PG18 assertions in [test_auth_rbac_csrf_postgres.py](../backend/tests/test_auth_rbac_csrf_postgres.py).
- **Correction B — Legacy Bearer token trust boundary:** Explicitly documented in [auth.py](../backend/app/core/auth.py), [PHASE_4_2_DESIGN.md](PHASE_4_2_DESIGN.md), and [PHASE_4_2_SECURITY_REVIEW.md](PHASE_4_2_SECURITY_REVIEW.md) that HMAC-SHA256 Bearer tokens are strictly trusted non-browser/service credentials (not browser operator sessions), are not revoked automatically by DB deactivation/role changes until expiry or `OPERATOR_AUTH_SECRET` rotation, and must never expose `OPERATOR_AUTH_SECRET` to frontend code. Phase 3.5 compatibility preserved verbatim.

## 6. Known Limitations
See [PHASE_4_2_SECURITY_REVIEW.md](PHASE_4_2_SECURITY_REVIEW.md) — notably cross-origin cookie setup for Vercel+Render, login rate limiting, legacy Bearer token non-revocation semantics, MFA/password reset (out of scope), and live Supabase migration.
