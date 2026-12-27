"""Unit tests for canonical JSON payload hashing, AES-256-GCM encryption, and HMAC phone hashing.

All keys, peppers, phone numbers, and plaintexts are strictly synthetic.
"""

from __future__ import annotations

import base64
import os

import pytest

from app.core.config import Settings
from app.core.crypto import (
    CryptoError,
    PIIEnvelopeCipher,
    PhoneHasher,
    normalize_phone,
)
from app.core.hashing import (
    canonical_payload_json,
    compute_payload_hash,
    is_valid_sha256_hex,
)


def _b64_key(seed: int) -> str:
    raw = bytes([seed]) * 32
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def test_canonical_payload_json_and_sha256_determinism() -> None:
    p1 = {"slot": "morning", "date": "2026-12-23", "nested": {"b": 2, "a": "नमस्ते"}}
    p2 = {"nested": {"a": "नमस्ते", "b": 2}, "date": "2026-12-23", "slot": "morning"}

    assert canonical_payload_json(p1) == canonical_payload_json(p2)
    assert "नमस्ते" in canonical_payload_json(p1)  # ensure_ascii=False
    h1 = compute_payload_hash(p1)
    h2 = compute_payload_hash(p2)
    assert h1 == h2
    assert is_valid_sha256_hex(h1) is True
    assert is_valid_sha256_hex(h1.upper()) is False
    assert is_valid_sha256_hex("short") is False

    # Changing any value produces a different digest.
    p3 = {"slot": "evening", "date": "2026-12-23", "nested": {"a": "नमस्ते", "b": 2}}
    assert compute_payload_hash(p3) != h1


def test_canonical_payload_json_rejects_non_mapping_and_nan() -> None:
    with pytest.raises(TypeError):
        canonical_payload_json(["not", "a", "dict"])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        canonical_payload_json({"bad": float("nan")})
    with pytest.raises(ValueError):
        canonical_payload_json({"bad": float("inf")})


def test_normalize_phone_indian_and_e164_rules() -> None:
    assert normalize_phone("9876543210") == "+919876543210"
    assert normalize_phone(" 098765-43210 ") == "+919876543210"
    assert normalize_phone("91 98765 43210") == "+919876543210"
    assert normalize_phone("+91 (98765) 43210") == "+919876543210"
    assert normalize_phone("+1-415-555-0199") == "+14155550199"

    for bad in ["", "   ", "12345", "98765abcde", "98765432101234", "+0123456789", "९८७६५४३२१०"]:
        with pytest.raises(CryptoError) as exc_info:
            normalize_phone(bad)
        if bad.strip():
            assert bad.strip() not in str(exc_info.value)


def test_phone_hasher_versioned_hmac_and_separate_pepper() -> None:
    h1 = PhoneHasher(pepper=b"a" * 32, key_version="v1")
    h2 = PhoneHasher(pepper=b"b" * 32, key_version="v1")
    h3 = PhoneHasher(pepper=b"a" * 32, key_version="v2")

    d_local = h1.hash_phone("9876543210")
    d_formatted = h1.hash_phone("+91 98765-43210")
    assert d_local == d_formatted
    assert d_local.startswith("v1:")
    assert is_valid_sha256_hex(d_local.split(":", 1)[1]) is True

    # Different pepper or key version yields distinct stored hash.
    assert h2.hash_phone("9876543210") != d_local
    assert h3.hash_phone("9876543210").startswith("v2:")

    with pytest.raises(CryptoError):
        PhoneHasher(pepper=b"too-short")

    settings = Settings(phone_hmac_pepper="syn-pepper-value-at-least-32-chars!!")
    assert PhoneHasher.from_settings(settings).hash_phone("9876543210").startswith("v1:")
    assert "syn-pepper-value" not in repr(settings)


def test_aes_256_gcm_roundtrip_nonce_uniqueness_aad_and_rotation() -> None:
    k1 = bytes([1]) * 32
    k2 = bytes([2]) * 32
    c1 = PIIEnvelopeCipher(active_key=k1, key_version="v1")

    pt = "Flat 42, नमस्ते Tower, தமிழ்நகர்"
    ct_a = c1.encrypt(pt, aad="tenant-1:address_line1_enc")
    ct_b = c1.encrypt(pt, aad="tenant-1:address_line1_enc")
    assert ct_a.startswith("v1:")
    assert ct_a != ct_b  # Fresh CSPRNG nonce each time.
    assert pt not in ct_a
    assert c1.decrypt(ct_a, aad="tenant-1:address_line1_enc") == pt

    # Wrong AAD or tampered ciphertext MUST fail authentication.
    with pytest.raises(CryptoError):
        c1.decrypt(ct_a, aad="tenant-2:address_line1_enc")
    tampered = ct_a[:-2] + ("AA" if not ct_a.endswith("AA") else "BB")
    with pytest.raises(CryptoError):
        c1.decrypt(tampered, aad="tenant-1:address_line1_enc")

    # Key rotation: active key v2 encrypts new rows while decrypting old v1 rows.
    c2 = PIIEnvelopeCipher(active_key=k2, key_version="v2", previous_keys={"v1": k1})
    assert c2.decrypt(ct_a, aad="tenant-1:address_line1_enc") == pt
    ct_v2 = c2.encrypt(pt, aad="tenant-1:address_line1_enc")
    assert ct_v2.startswith("v2:")
    assert c2.decrypt(ct_v2, aad="tenant-1:address_line1_enc") == pt
    # Old cipher cannot decrypt v2 ciphertext.
    with pytest.raises(CryptoError):
        c1.decrypt(ct_v2, aad="tenant-1:address_line1_enc")


def test_aes_256_gcm_settings_validation_and_bad_keys() -> None:
    with pytest.raises(CryptoError):
        PIIEnvelopeCipher(active_key=b"short-key")

    settings = Settings(
        pii_encryption_key=_b64_key(9),
        pii_encryption_key_version="v2",
        pii_encryption_previous_keys=f"v1:{_b64_key(3)}",
    )
    cipher = PIIEnvelopeCipher.from_settings(settings)
    assert cipher.active_version == "v2"
    assert _b64_key(9) not in repr(settings)
    token = cipher.encrypt("synthetic-pii")
    assert cipher.decrypt(token) == "synthetic-pii"

    # Decrypting a v1 envelope from the rotated settings works.
    old_cipher = PIIEnvelopeCipher(active_key=bytes([3]) * 32, key_version="v1")
    old_token = old_cipher.encrypt("legacy-pii")
    assert cipher.decrypt(old_token) == "legacy-pii"

    # Missing config fails safely.
    with pytest.raises(CryptoError):
        PIIEnvelopeCipher.from_settings(Settings(pii_encryption_key=None))
    with pytest.raises(CryptoError):
        PhoneHasher.from_settings(Settings(phone_hmac_pepper=None))

    # Avoid unused import lint notice for os (verify random 32-byte key compatibility).
    rand_key = os.urandom(32)
    assert PIIEnvelopeCipher(active_key=rand_key).decrypt(
        PIIEnvelopeCipher(active_key=rand_key).encrypt("ok")
    ) == "ok"
