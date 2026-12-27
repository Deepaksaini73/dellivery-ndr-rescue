"""Server-side tenant TMS credential reference resolver (Phase 5.3C-R1 Stage B).

Scope & honest GAP-05 boundary:
    - Resolves ``Tenant.tms_api_key_ref`` strictly as the NAME of a server-side
      environment variable matching BOTH:
        1. Prefix regex ``^TENANT_TMS_KEY_[A-Z0-9_]{1,48}$`` (prevents reading
           ``DATABASE_URL``, ``OPERATOR_AUTH_SECRET``, ``GEMINI_API_KEY``, etc.).
        2. Explicit server-side allowlist ``Settings.customer_chat_allowed_tms_key_refs``.
    - Never accepts arbitrary env-var names from user input.
    - Never stores, logs, or returns raw TMS API keys in DB, HTTP responses, or exceptions.
    - Fails closed with safe 503 errors whenever a tenant reference is absent,
      malformed, not allowlisted, or unset in the server environment.
    - Note: This is an env-ref pilot resolver only — it does NOT resolve GAP-05
      (full KMS/vault-backed per-tenant credential management for 2,000 brands)
      and does NOT enable the autonomous production background worker.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

from pydantic import SecretStr

from app.core.config import Settings
from app.core.exceptions import AppError
from app.models.tenant import Tenant

_ALLOWED_REF_RE = re.compile(r"^TENANT_TMS_KEY_[A-Z0-9_]{1,48}$")


def is_valid_tenant_tms_key_ref(ref: str | None) -> bool:
    """Return True iff ``ref`` matches the strict ``TENANT_TMS_KEY_*`` naming pattern."""
    return isinstance(ref, str) and bool(_ALLOWED_REF_RE.fullmatch(ref.strip()))


def resolve_tenant_tms_api_key(
    tenant: Tenant,
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
) -> SecretStr:
    """Resolve one non-eval tenant's TMS API key strictly from allowlisted server env."""
    if tenant.is_eval_tenant:
        raise AppError(
            "Evaluation tenants cannot be used with tenant-scoped customer chat.",
            code="eval_tenant_not_allowed",
            status_code=403,
        )

    raw_ref = (tenant.tms_api_key_ref or "").strip()
    if not raw_ref or not _ALLOWED_REF_RE.fullmatch(raw_ref):
        raise AppError(
            "Tenant TMS credentials are not configured.",
            code="tenant_tms_not_configured",
            status_code=503,
        )

    allowlist = settings.customer_chat_allowed_tms_key_refs_set
    if raw_ref not in allowlist:
        raise AppError(
            "Tenant TMS credential reference is not authorized.",
            code="tenant_tms_ref_not_allowlisted",
            status_code=503,
        )

    source = env if env is not None else os.environ
    secret_value = (source.get(raw_ref) or "").strip()
    if not secret_value:
        raise AppError(
            "Tenant TMS credentials are currently unavailable.",
            code="tenant_tms_not_configured",
            status_code=503,
        )

    return SecretStr(secret_value)
