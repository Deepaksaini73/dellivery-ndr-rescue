# Phase 4.2 — Authentication, Sessions, CSRF & RBAC Design

**Status:** Design verified against existing Phase 0–4.1 architecture  
**Backend Compatibility:** Preserves existing Phase 3.5 HMAC-SHA256 Bearer auth while adding server-side opaque `HttpOnly` cookie sessions for browser clients  
**Database Migration:** `20261225_0005_operators_and_sessions.py` (additive, reversible, preserves `0001`–`0004`)

---

## 1. Repository Discovery Summary
- No `operators` or `operator_sessions` tables existed in the 14-table Phase 0.4 schema.
- `backend/app/core/auth.py` already defines:
  - Roles: `ADMIN`, `MANAGER`, `OPERATOR`
  - Permissions: `VIEW_SHIPMENTS`, `VIEW_CONVERSATIONS`, `VIEW_METRICS`, `VIEW_SUPPRESSIONS`, `TAKEOVER`, `REPLY`, `RELEASE_TAKEOVER`, `RESOLVE_UNKNOWN`
  - Fail-closed `require_permission()` dependency enforced across all Phase 3.5 operator APIs.
- No login, logout, session, or `/auth/me` endpoints existed.
- `frontend/src/lib/api/client.ts` (Phase 4.1) provides centralized `fetch` handling, `AbortSignal`, timeouts, and normalized `ApiError` objects without credentials or auth state.
- `cryptography 46.0.7` and Python 3.12 stdlib `hashlib.scrypt` are available (`argon2-cffi` is not installed).

---

## 2. User Identity & Persistence
Two new tenant-scoped tables (no modifications to existing 14 tables):

### `operators`
| Column | Type | Constraints |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `tenant_id` | `UUID` | `NOT NULL`, FK → `tenants.id` (`ON DELETE RESTRICT`) |
| `email` | `TEXT` | `NOT NULL`, `UNIQUE`, `CHECK (email = lower(btrim(email)) AND length(email) >= 3)` |
| `full_name` | `TEXT` | `NOT NULL`, `CHECK (length(btrim(full_name)) >= 1)` |
| `password_hash` | `TEXT` | `NOT NULL` (versioned `scrypt$...`; never exposed via API or logs) |
| `role` | `TEXT` | `NOT NULL`, `CHECK (role IN ('ADMIN','MANAGER','OPERATOR'))` |
| `is_active` | `BOOLEAN` | `NOT NULL DEFAULT true` |
| `last_login_at` | `TIMESTAMPTZ` | `NULL` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` |

Additional constraints/indexes: `UNIQUE (tenant_id, id)` (for composite FK), `ix_operators_tenant_role_active`.

### `operator_sessions`
| Column | Type | Constraints |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `tenant_id` | `UUID` | `NOT NULL` |
| `operator_id` | `UUID` | `NOT NULL` |
| `token_hash` | `TEXT` | `NOT NULL`, `UNIQUE` (SHA-256 hex of raw opaque session token) |
| `csrf_token_hash` | `TEXT` | `NOT NULL` (SHA-256 hex of raw CSRF token bound to this session) |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` |
| `revoked_at` | `TIMESTAMPTZ` | `NULL` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` |
| `last_seen_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` |

Composite FK: `(tenant_id, operator_id) → operators(tenant_id, id) ON DELETE CASCADE`.  
Partial index: `ix_operator_sessions_active_expiry (expires_at) WHERE revoked_at IS NULL`.

---

## 3. Password Hashing
- Algorithm: **Python stdlib `hashlib.scrypt`** (RFC 7914 memory-hard KDF, OpenSSL-backed, zero extra dependencies).
- Parameters: `n=16384`, `r=8`, `p=1`, `dklen=32`, 16-byte CSPRNG salt (`secrets.token_bytes(16)`), `maxmem=64 MiB`.
- Format: `scrypt$n=16384$r=8$p=1$<salt_b64url>$<derived_b64url>`.
- Verification: constant-time `hmac.compare_digest`. Unknown email executes a dummy `scrypt` verification against a precomputed hash to minimize timing side channels.
- Minimum password policy on provisioning/creation: `>= 12` characters, max `256` characters.

---

## 4. Session Lifecycle, Cookies & Rotation
- Opaque token: `secrets.token_urlsafe(32)` (256 bits entropy). Only SHA-256 hash stored in `operator_sessions.token_hash`.
- Login (`POST /api/v1/auth/login`):
  1. Validates `Origin`/`Referer` (if present) against explicit `CORS_ORIGINS`.
  2. Looks up operator by normalized lowercase email.
  3. Verifies password (`scrypt` constant-time; dummy verify on unknown email).
  4. Rejects invalid credentials and inactive accounts with generic `401` (no enumeration).
  5. **Session rotation:** if a previous `ndr_session` cookie exists, revokes that session immediately in the same transaction.
  6. Creates a brand-new `operator_sessions` row with fresh session token + fresh CSRF token (`ttl = SESSION_TTL_SECONDS`, default `28800` = 8h).
  7. Updates `operators.last_login_at` and writes zero-PII `AuditLog` (`operator_login_succeeded`).
  8. Sets cookies + returns safe `AuthUserResponse` JSON (**no session token in JSON!**) and `X-CSRF-Token` response header (in-memory frontend use only).
- Logout (`POST /api/v1/auth/logout`):
  - Enforces CSRF for cookie-authenticated callers.
  - Marks session `revoked_at = now` and writes zero-PII `AuditLog` (`operator_logout`).
  - Clears both `ndr_session` and `ndr_csrf` cookies.
- Session lookup (`GET /api/v1/auth/me` and protected endpoints):
  - Rejects missing, unknown, revoked, expired sessions and inactive operators with `401`.
  - When an operator is deactivated or their role changes via `/api/v1/operators/{id}`, all active sessions for that operator are immediately revoked.

### Cookie Attributes
| Cookie | `HttpOnly` | `SameSite` | `Secure` | `Path` | Purpose |
| --- | --- | --- | --- | --- | --- |
| `ndr_session` | `true` | `lax` (configurable) | `true` in `production` (configurable) | `/` | Opaque server-side session token |
| `ndr_csrf` | `false` | `lax` (configurable) | `true` in `production` (configurable) | `/` | Double-submit CSRF defense-in-depth token |

---

## 5. CSRF Protection Strategy
Cookie-authenticated state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) require **all** of:
1. **Origin/Referer defense-in-depth:** If `Origin` (or `Referer` origin) is present, it must match an explicit origin in `CORS_ORIGINS` (never wildcard `*` with credentials).
2. **Session-bound CSRF token validation:** `X-CSRF-Token` request header must be non-empty, its SHA-256 hex digest must match `operator_sessions.csrf_token_hash` via `hmac.compare_digest`, and if the `ndr_csrf` cookie is also present it must match `X-CSRF-Token` via `hmac.compare_digest`.
3. **Exempt safe methods:** `GET`, `HEAD`, `OPTIONS` do not require `X-CSRF-Token`.
- **Bearer-header callers (legacy trusted service credentials):** Non-browser HMAC-SHA256 Bearer tokens (`verify_operator_token()`) are strictly trusted backend/service credentials signed by the backend-only `OPERATOR_AUTH_SECRET` — **NOT** browser operator sessions. They are exempt from browser CSRF, preserve Phase 3.5 compatibility, and trust the signed payload claims directly (`sub`/`tid`/`role`) without querying the `operators` table. Consequently, DB deactivation or role changes do **not** automatically revoke an already-issued Bearer token until expiry or signing-secret rotation. `OPERATOR_AUTH_SECRET` must **never** be exposed to frontend code. Browser users authenticate strictly via opaque `HttpOnly` server-side `operator_sessions` cookies.
- **Failed-login audit persistence:** `POST /api/v1/auth/login` commits PII-safe `operator_login_failed` `AuditLog` records (`reason: invalid_password | inactive`) before raising the generic `401 invalid_credentials` response so authentication failures are durably audited without leaking account existence.

The frontend stores the CSRF token **strictly in React memory** (received from the `X-CSRF-Token` response header on `/login` and `/me`, never in `localStorage` or `sessionStorage`).

---

## 6. RBAC Permission Matrix
Exact existing role names preserved (`ADMIN`, `MANAGER`, `OPERATOR`); unknown permissions always default-deny (`False`).

| Permission | `ADMIN` | `MANAGER` | `OPERATOR` |
| --- | :---: | :---: | :---: |
| `view_shipments` | Yes | Yes | Yes |
| `view_conversations` | Yes | Yes | Yes |
| `view_metrics` (dashboard KPIs) | Yes | Yes | Yes |
| `takeover` | Yes | Yes | Yes |
| `reply` | Yes | Yes | Yes |
| `release_takeover` | Yes | Yes | No |
| `view_suppressions` | Yes | Yes | No |
| `resolve_unknown` | Yes | Yes | No |
| `manage_operators` | Yes | No | No |

Additional rules:
- Backend `require_permission()` is mandatory on every protected route; frontend gating is supplementary.
- `GET /api/v1/operators`, `POST /api/v1/operators`, `PATCH /api/v1/operators/{id}` are strictly `ADMIN`-only and scoped to `principal.tenant_id`.
- No public registration endpoint exists.
- Admins cannot deactivate or demote themselves via `PATCH /api/v1/operators/{id}` (prevents accidental lockout).

---

## 7. Account Provisioning
Controlled CLI script: `backend/scripts/provision_operator.py`
- Supports `--email`, `--full-name`, `--role`, `--tenant-name` (with optional `--create-tenant`).
- Reads password securely via `getpass.getpass()` or `--password-stdin` (never a `--password` CLI flag).
- Rejects duplicate emails, short passwords (`< 12` chars), and invalid roles.
- Writes zero-PII `AuditLog` (`operator_provisioned`) and never prints passwords or hashes.

---

## 8. Frontend Architecture & Protected Routes
- Extend existing `ApiClient` with `credentials: "include"`, in-memory `X-CSRF-Token` header injection on non-safe methods, and an `onUnauthorized` callback.
- `AuthProvider` hydrates session via `GET /api/v1/auth/me` on mount; exposes `status` (`loading` | `authenticated` | `unauthenticated` | `error`), `user`, `login`, `logout`, `refreshSession`.
- `ProtectedRoute` renders a `Skeleton` while unresolved (never flashes protected content), redirects unauthenticated users cleanly to `/login` (no loops), and optionally checks `Permission`.
- `/login` page provides Dellivery branding, email/password inputs, show/hide password toggle, validation, loading state, safe error display, and redirects authenticated users to `/`.
- `Sidebar` and `Header` display the authenticated user identity/role, working Sign Out button, and hide unauthorized navigation entries (e.g. `Settings` gated to `manage_operators`).

---

## 9. Testing Strategy
- **Backend (PostgreSQL 18):**
  - Auth: valid login, invalid password, unknown account, inactive account, logout, revoked session, expired session, session rotation, `/auth/me` unauthenticated, password hash never returned, plaintext password never stored.
  - CSRF: missing token, invalid token, valid token, cross-origin rejection, safe read-only GET allowed without CSRF.
  - RBAC: unauthenticated (`401`), authorized (`200`), unauthorized (`403`), inactive user (`401`), unknown permission default-deny, `resolve-unknown` & `manage_operators` isolation, cross-tenant IDOR (`404`), self-lockout prevention.
  - Migrations: `upgrade head → downgrade -1 → upgrade head → alembic check`.
  - Full Phase 0–3 regression suite.
- **Frontend:**
  - `npm run typecheck`, `npm run lint`, `npm run build`.
  - Executable behavioral tests (`node --test`) verifying login validation, RBAC permission/navigation helpers, `ApiClient` credentials/CSRF/401/403/`AbortSignal` handling, and session state controller (hydration, login, logout, expiry, redirect guard).
