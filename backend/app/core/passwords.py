"""Memory-hard password hashing & constant-time verification (Phase 4.2).

Uses Python 3.12 stdlib ``hashlib.scrypt`` (RFC 7914, OpenSSL-backed) with zero
extra third-party dependencies.

Format:
    ``scrypt$n=16384$r=8$p=1$<salt_b64url>$<derived_b64url>``
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16
SCRYPT_MAXMEM = 64 * 1024 * 1024

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 256


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(encoded: str) -> bytes:
    pad = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + pad)


def validate_new_password(password: str) -> None:
    """Validate minimum/maximum length for newly provisioned operator passwords."""
    if not isinstance(password, str):
        raise ValueError("Password must be a string.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters.")


def hash_password(password: str) -> str:
    """Hash a plaintext password using scrypt with a fresh CSPRNG salt."""
    validate_new_password(password)
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_DKLEN,
    )
    return f"scrypt$n={SCRYPT_N}$r={SCRYPT_R}$p={SCRYPT_P}${_b64e(salt)}${_b64e(derived)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of a password against a stored scrypt hash."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n = int(parts[1].removeprefix("n="))
        r = int(parts[2].removeprefix("r="))
        p = int(parts[3].removeprefix("p="))
        if n <= 1 or (n & (n - 1)) != 0 or r <= 0 or p <= 0:
            return False
        salt = _b64d(parts[4])
        expected = _b64d(parts[5])
        if len(salt) < 8 or len(expected) < 16:
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=SCRYPT_MAXMEM,
            dklen=len(expected),
        )
    except Exception:
        return False
    return hmac.compare_digest(derived, expected)


# Precomputed dummy hash to equalize timing on unknown-email login attempts.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(24))


def verify_dummy_password(password: str) -> None:
    """Burn equivalent scrypt work when an account does not exist."""
    verify_password(password, _DUMMY_HASH)
