"""Application-layer PII protection: AES-256-GCM encryption & HMAC-SHA256 phone hashing.

Design & security guarantees:
    - Uses ``cryptography`` AES-256-GCM (32-byte key, fresh 12-byte CSPRNG nonce
      per encryption, versioned envelope ``<key_version>:<base64url(nonce||ct||tag)>``).
    - Optional associated authenticated data (``aad``) binds ciphertext to tenant/column
      context so values cannot be swapped across tenants or fields.
    - Uses a **separate** environment-injected pepper for HMAC-SHA256 phone hashing
      with key-version prefix ``<version>:<64-lowercase-hex>``.
    - Phone normalization converts Indian 10/11/12-digit numbers and ``+91`` forms to
      canonical E.164 (``+91XXXXXXXXXX``), and accepts strict E.164 ``+[1-9]\\d{7,14}``.
    - Never logs or echoes plaintext PII, keys, peppers, nonces, or raw ciphertexts.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
from collections.abc import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings

AES_256_KEY_BYTES = 32
GCM_NONCE_BYTES = 12
MIN_HMAC_PEPPER_BYTES = 16

_KEY_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$", re.ASCII)
_SEPARATORS_PATTERN = re.compile(r"[\s().-]+")
_TEN_DIGIT_INDIAN = re.compile(r"^[0-9]{10}$", re.ASCII)
_ELEVEN_DIGIT_ZERO_INDIAN = re.compile(r"^0[0-9]{10}$", re.ASCII)
_TWELVE_DIGIT_91_INDIAN = re.compile(r"^91[0-9]{10}$", re.ASCII)
_E164_PATTERN = re.compile(r"^\+[1-9][0-9]{7,14}$", re.ASCII)


class CryptoError(ValueError):
    """Generic safe exception for crypto configuration, validation, or decryption errors."""


def _validate_version(version: str) -> str:
    if not isinstance(version, str):
        raise CryptoError("Key version must be a non-empty string.")
    cleaned = version.strip()
    if not _KEY_VERSION_PATTERN.fullmatch(cleaned):
        raise CryptoError("Key version format is invalid.")
    return cleaned


def _decode_base64_key(raw_value: str, *, expected_bytes: int, label: str) -> bytes:
    cleaned = raw_value.strip()
    if not cleaned:
        raise CryptoError(f"{label} must not be empty.")
    try:
        decoded = base64.urlsafe_b64decode(cleaned + "=" * (-len(cleaned) % 4))
    except (binascii.Error, ValueError) as exc:
        raise CryptoError(f"{label} must be valid base64.") from exc
    if len(decoded) != expected_bytes:
        raise CryptoError(f"{label} must decode to exactly {expected_bytes} bytes.")
    return decoded


def _parse_previous_keys(raw_spec: str | None) -> dict[str, bytes]:
    if not raw_spec or not raw_spec.strip():
        return {}
    parsed: dict[str, bytes] = {}
    for entry in raw_spec.split(","):
        item = entry.strip()
        if not item:
            continue
        if ":" not in item:
            raise CryptoError("Previous encryption key entry must use version:base64key format.")
        version_raw, key_raw = item.split(":", 1)
        version = _validate_version(version_raw)
        if version in parsed:
            raise CryptoError("Duplicate key version in previous encryption keys.")
        parsed[version] = _decode_base64_key(
            key_raw,
            expected_bytes=AES_256_KEY_BYTES,
            label="Previous encryption key",
        )
    return parsed


def normalize_phone(raw_phone: str) -> str:
    """Normalize a customer phone number into canonical E.164 format.

    Rules:
        1. Strip whitespace and remove spaces, hyphens, parentheses, and dots.
        2. Accept only optional leading ``+`` followed by ASCII digits.
        3. Normalize Indian local formats (``XXXXXXXXXX``, ``0XXXXXXXXXX``,
           ``91XXXXXXXXXX``, ``+91XXXXXXXXXX``) to ``+91XXXXXXXXXX``.
        4. Accept strict international E.164 ``+[1-9][0-9]{7,14}``.
        5. Reject blank, non-ASCII, or ambiguous formats without echoing input.
    """
    if not isinstance(raw_phone, str):
        raise CryptoError("Phone number must be a string.")
    compact = _SEPARATORS_PATTERN.sub("", raw_phone.strip())
    if not compact:
        raise CryptoError("Phone number must not be blank.")

    if _TEN_DIGIT_INDIAN.fullmatch(compact):
        return f"+91{compact}"
    if _ELEVEN_DIGIT_ZERO_INDIAN.fullmatch(compact):
        return f"+91{compact[1:]}"
    if _TWELVE_DIGIT_91_INDIAN.fullmatch(compact):
        return f"+{compact}"
    if _E164_PATTERN.fullmatch(compact):
        return compact

    raise CryptoError("Phone number format is invalid.")


class PIIEnvelopeCipher:
    """AES-256-GCM envelope cipher supporting key versioning and rotation."""

    def __init__(
        self,
        *,
        active_key: bytes,
        key_version: str = "v1",
        previous_keys: Mapping[str, bytes] | None = None,
    ) -> None:
        if not isinstance(active_key, bytes) or len(active_key) != AES_256_KEY_BYTES:
            raise CryptoError(f"AES-256-GCM active key must be exactly {AES_256_KEY_BYTES} bytes.")
        self._active_version = _validate_version(key_version)
        self._keys: dict[str, AESGCM] = {}

        if previous_keys:
            for ver, key_bytes in previous_keys.items():
                clean_ver = _validate_version(ver)
                if not isinstance(key_bytes, bytes) or len(key_bytes) != AES_256_KEY_BYTES:
                    raise CryptoError(
                        f"AES-256-GCM previous key must be exactly {AES_256_KEY_BYTES} bytes."
                    )
                self._keys[clean_ver] = AESGCM(key_bytes)

        self._keys[self._active_version] = AESGCM(active_key)

    @property
    def active_version(self) -> str:
        return self._active_version

    def encrypt(self, plaintext: str, *, aad: str | bytes | None = None) -> str:
        """Encrypt ``plaintext`` into ``<version>:<urlsafe_b64(nonce||ciphertext_with_tag)>``."""
        if not isinstance(plaintext, str):
            raise CryptoError("Plaintext must be a string.")
        nonce = os.urandom(GCM_NONCE_BYTES)
        aad_bytes = aad.encode("utf-8") if isinstance(aad, str) else aad
        ct = self._keys[self._active_version].encrypt(nonce, plaintext.encode("utf-8"), aad_bytes)
        token = base64.urlsafe_b64encode(nonce + ct).decode("ascii").rstrip("=")
        return f"{self._active_version}:{token}"

    def decrypt(self, envelope: str, *, aad: str | bytes | None = None) -> str:
        """Decrypt a versioned AES-256-GCM envelope, verifying authenticity tag and ``aad``."""
        if not isinstance(envelope, str) or ":" not in envelope:
            raise CryptoError("Encrypted value format is invalid.")
        version_raw, token = envelope.split(":", 1)
        version = _validate_version(version_raw)
        cipher = self._keys.get(version)
        if cipher is None:
            raise CryptoError("Unknown encryption key version.")
        try:
            blob = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        except (binascii.Error, ValueError) as exc:
            raise CryptoError("Encrypted payload encoding is invalid.") from exc
        if len(blob) <= GCM_NONCE_BYTES:
            raise CryptoError("Encrypted payload is truncated.")
        nonce, ct = blob[:GCM_NONCE_BYTES], blob[GCM_NONCE_BYTES:]
        aad_bytes = aad.encode("utf-8") if isinstance(aad, str) else aad
        try:
            plaintext = cipher.decrypt(nonce, ct, aad_bytes)
        except InvalidTag as exc:
            raise CryptoError("Encrypted payload failed authentication.") from exc
        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CryptoError("Decrypted payload is not valid UTF-8.") from exc

    @classmethod
    def from_settings(cls, settings: Settings) -> PIIEnvelopeCipher:
        """Construct cipher from environment-backed backend ``Settings``."""
        if settings.pii_encryption_key is None:
            raise CryptoError("PII encryption key is not configured.")
        active_key = _decode_base64_key(
            settings.pii_encryption_key.get_secret_value(),
            expected_bytes=AES_256_KEY_BYTES,
            label="PII encryption key",
        )
        previous_keys = _parse_previous_keys(settings.pii_encryption_previous_keys)
        return cls(
            active_key=active_key,
            key_version=settings.pii_encryption_key_version,
            previous_keys=previous_keys,
        )


class PhoneHasher:
    """Versioned HMAC-SHA256 phone hasher using a separate secret pepper.

    Supports pepper rotation via ``previous_peppers`` so suppression lookups
    continue matching historical ``<old_version>:<hex>`` rows.
    """

    def __init__(
        self,
        *,
        pepper: bytes,
        key_version: str = "v1",
        previous_peppers: Mapping[str, bytes] | None = None,
    ) -> None:
        if not isinstance(pepper, bytes) or len(pepper) < MIN_HMAC_PEPPER_BYTES:
            raise CryptoError(
                f"Phone HMAC pepper must be at least {MIN_HMAC_PEPPER_BYTES} bytes."
            )
        self._pepper = pepper
        self._key_version = _validate_version(key_version)
        self._all_peppers: dict[str, bytes] = {}
        if previous_peppers:
            for ver, prev_bytes in previous_peppers.items():
                clean_ver = _validate_version(ver)
                if not isinstance(prev_bytes, bytes) or len(prev_bytes) < MIN_HMAC_PEPPER_BYTES:
                    raise CryptoError(
                        f"Previous phone HMAC pepper must be at least {MIN_HMAC_PEPPER_BYTES} bytes."
                    )
                self._all_peppers[clean_ver] = prev_bytes
        self._all_peppers[self._key_version] = pepper

    @property
    def key_version(self) -> str:
        return self._key_version

    def hash_phone(self, raw_phone: str) -> str:
        """Normalize ``raw_phone`` and return ``<version>:<64-lowercase-hex-hmac-sha256>``."""
        normalized = normalize_phone(raw_phone)
        digest = hmac.new(self._pepper, normalized.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{self._key_version}:{digest}"

    def hash_phone_candidates(self, raw_phone: str) -> tuple[str, ...]:
        """Return active + rotated versioned HMAC hashes for suppression lookups."""
        normalized = normalize_phone(raw_phone).encode("utf-8")
        candidates: list[str] = []
        # Active version first, followed by any configured previous versions.
        ordered_versions = [self._key_version] + [
            v for v in self._all_peppers if v != self._key_version
        ]
        for ver in ordered_versions:
            digest = hmac.new(self._all_peppers[ver], normalized, hashlib.sha256).hexdigest()
            candidates.append(f"{ver}:{digest}")
        return tuple(candidates)

    @classmethod
    def from_settings(cls, settings: Settings) -> PhoneHasher:
        """Construct phone hasher from environment-backed backend ``Settings``."""
        if settings.phone_hmac_pepper is None:
            raise CryptoError("Phone HMAC pepper is not configured.")
        raw_pepper = settings.phone_hmac_pepper.get_secret_value().strip()
        if not raw_pepper:
            raise CryptoError("Phone HMAC pepper must not be blank.")
        # Accept raw UTF-8 secret (>=16 bytes); reject weak secrets.
        pepper_bytes = raw_pepper.encode("utf-8")
        if len(pepper_bytes) < MIN_HMAC_PEPPER_BYTES:
            raise CryptoError(
                f"Phone HMAC pepper must be at least {MIN_HMAC_PEPPER_BYTES} bytes."
            )
        previous_peppers: dict[str, bytes] = {}
        if settings.phone_hmac_previous_peppers and settings.phone_hmac_previous_peppers.strip():
            for entry in settings.phone_hmac_previous_peppers.split(","):
                item = entry.strip()
                if not item:
                    continue
                if ":" not in item:
                    raise CryptoError("Previous phone HMAC pepper entry must use version:pepper format.")
                ver_raw, pep_raw = item.split(":", 1)
                ver = _validate_version(ver_raw)
                pep_bytes = pep_raw.strip().encode("utf-8")
                if len(pep_bytes) < MIN_HMAC_PEPPER_BYTES:
                    raise CryptoError(
                        f"Previous phone HMAC pepper must be at least {MIN_HMAC_PEPPER_BYTES} bytes."
                    )
                previous_peppers[ver] = pep_bytes
        return cls(
            pepper=pepper_bytes,
            key_version=settings.phone_hmac_pepper_version,
            previous_peppers=previous_peppers or None,
        )
