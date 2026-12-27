"""Domain-separated HMAC-signed customer chat session tokens (Phase 5.3C-R1 Stage B).

Security invariants:
    - Completely isolated from operator authentication & RBAC (never accepted by
      ``get_current_principal``; uses its own ``X-Customer-Session`` header).
    - Uses a domain-separated HMAC-SHA256 signing key derived from
      ``CUSTOMER_CHAT_SESSION_SECRET`` (or ``OPERATOR_AUTH_SECRET`` with explicit
      purpose separation ``ndr:customer_chat_session:v1``) so a customer token
      can NEVER verify as an operator Bearer token and vice versa.
    - Scoped strictly to ``(tenant_id, conversation_id)`` with expiry ``exp`` and
      an explicit ``ver`` verification-mode claim (``"verified"`` or
      ``"dev_unverified_demo"``).
    - Knowledge of an AWB is NEVER treated as proof of customer identity. No
      production customer identity/OTP delivery provider exists yet (GAP-04);
      ``dev_unverified_demo`` tokens are rejected fail-closed outside explicit
      development/test demo mode.
    - Never embeds TMS API keys, phone numbers, addresses, or customer PII.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError

CUSTOMER_SESSION_HEADER = "X-Customer-Session"
CUSTOMER_IDENTITY_PROOF_HEADER = "X-Customer-Identity-Proof"
CUSTOMER_CHAT_MODE_HEADER = "X-Customer-Chat-Mode"
_TOKEN_TYPE = "cust_chat"
_KEY_DERIVATION_LABEL = b"ndr:customer_chat_session:v1"

CustomerVerificationMode = Literal["verified", "dev_unverified_demo"]
_VALID_VERIFICATION_MODES: frozenset[str] = frozenset({"verified", "dev_unverified_demo"})


@dataclass(frozen=True)
class VerifiedCustomerIdentity:
    """Result from a real customer identity verification provider (GAP-04 boundary)."""

    tenant_id: UUID
    awb: str
    subject_hash: str
    method: str


class CustomerIdentityVerificationProvider(Protocol):
    """Typed boundary for proving shipment ownership via a real verified channel.

    No production adapter exists yet (GAP-04: DEFERRED_EXTERNAL_DEPENDENCY).
    Implementations must never treat knowledge of an AWB alone as proof of
    identity and must raise ``AppError(..., status_code=403)`` on failure.
    """

    def verify_shipment_access(
        self,
        *,
        tenant_id: UUID,
        awb: str,
        proof: str | None,
    ) -> VerifiedCustomerIdentity: ...


@dataclass(frozen=True)
class CustomerChatPrincipal:
    """Verified public customer-chat session scoped strictly to one thread."""

    tenant_id: UUID
    conversation_id: UUID
    verification_mode: CustomerVerificationMode


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    pad = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + pad)


def _derive_signing_key(raw_secret: str) -> bytes:
    return hmac.new(raw_secret.encode("utf-8"), _KEY_DERIVATION_LABEL, hashlib.sha256).digest()


def resolve_customer_session_secret(settings: Settings) -> str:
    """Resolve the customer-session signing secret (>= 16 chars) or fail closed 503."""
    if settings.customer_chat_session_secret is not None:
        val = settings.customer_chat_session_secret.get_secret_value().strip()
        if len(val) >= 16:
            return val
    if settings.operator_auth_secret is not None:
        val = settings.operator_auth_secret.get_secret_value().strip()
        if len(val) >= 16:
            return val
    raise AppError(
        "Customer chat session signing is not configured.",
        code="customer_session_not_configured",
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def issue_customer_session_token(
    *,
    secret: str,
    tenant_id: UUID,
    conversation_id: UUID,
    verification_mode: CustomerVerificationMode,
    ttl_seconds: int = 3600,
    now_epoch: int | None = None,
) -> str:
    """Issue an expiring HMAC-SHA256 token bound to ``(tenant_id, conversation_id, ver)``."""
    if not secret or len(secret.strip()) < 16:
        raise ValueError("Customer session signing secret must be >= 16 characters.")
    if ttl_seconds < 60 or ttl_seconds > 86400:
        raise ValueError("ttl_seconds must be between 60 and 86400.")
    if verification_mode not in _VALID_VERIFICATION_MODES:
        raise ValueError("Invalid customer session verification_mode.")
    iat = int(time.time()) if now_epoch is None else int(now_epoch)
    payload = {
        "typ": _TOKEN_TYPE,
        "tid": str(tenant_id),
        "cid": str(conversation_id),
        "ver": verification_mode,
        "iat": iat,
        "exp": iat + int(ttl_seconds),
    }
    body_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    key = _derive_signing_key(secret.strip())
    sig = hmac.new(key, body_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{body_b64}.{_b64url_encode(sig)}"


def verify_customer_session_token(
    token: str | None,
    *,
    secret: str,
    expected_conversation_id: UUID | None = None,
    allow_unverified_demo: bool = False,
    now_epoch: int | None = None,
) -> CustomerChatPrincipal:
    """Validate token integrity, expiry, type, verification mode, and conversation binding."""
    if not secret or len(secret.strip()) < 16:
        raise AppError(
            "Customer chat session signing is not configured.",
            code="customer_session_not_configured",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if not token or not isinstance(token, str):
        raise AppError(
            "Customer session token is required.",
            code="invalid_customer_session",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    cleaned = token.strip()
    if cleaned.count(".") != 1:
        raise AppError(
            "Invalid customer session token.",
            code="invalid_customer_session",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    body_b64, sig_b64 = cleaned.split(".", 1)
    key = _derive_signing_key(secret.strip())
    expected_sig = _b64url_encode(
        hmac.new(key, body_b64.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise AppError(
            "Invalid customer session token.",
            code="invalid_customer_session",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    try:
        payload = json.loads(_b64url_decode(body_b64).decode("utf-8"))
        if payload.get("typ") != _TOKEN_TYPE:
            raise ValueError("wrong token type")
        tid = UUID(str(payload["tid"]))
        cid = UUID(str(payload["cid"]))
        ver = payload.get("ver")
        if ver not in _VALID_VERIFICATION_MODES:
            raise ValueError("missing or invalid verification mode")
        exp = int(payload["exp"])
    except Exception as exc:
        raise AppError(
            "Invalid customer session token.",
            code="invalid_customer_session",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc

    now_ts = int(time.time()) if now_epoch is None else int(now_epoch)
    if exp <= now_ts:
        raise AppError(
            "Customer session token has expired.",
            code="customer_session_expired",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    if ver != "verified" and not allow_unverified_demo:
        raise AppError(
            "Unverified customer chat sessions are not permitted in this environment.",
            code="unverified_customer_session_rejected",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if expected_conversation_id is not None and cid != expected_conversation_id:
        raise AppError(
            "Customer session does not match this conversation.",
            code="customer_session_mismatch",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return CustomerChatPrincipal(
        tenant_id=tid,
        conversation_id=cid,
        verification_mode=ver,
    )
