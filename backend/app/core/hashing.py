"""Canonical JSON serialization and SHA-256 payload hashing.

Security & determinism contract:
    - Produces deterministic UTF-8 canonical JSON using ``sort_keys=True``,
      compact separators ``(",", ":")``, ``ensure_ascii=False``, and
      ``allow_nan=False`` (non-finite floats are rejected).
    - Never assume PostgreSQL ``jsonb::text`` matches Python canonical JSON:
      always backfill and verify payload hashes using these exact functions.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$", re.ASCII)


def canonical_payload_json(payload: Mapping[str, Any]) -> str:
    """Serialize a mapping into canonical UTF-8 JSON for stable hashing."""
    if not isinstance(payload, Mapping):
        raise TypeError("Payload must be a JSON object mapping.")
    try:
        return json.dumps(
            dict(payload),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Payload is not valid canonical JSON.") from exc


def compute_payload_hash(payload: Mapping[str, Any]) -> str:
    """Return lowercase 64-character hex SHA-256 digest of canonical payload JSON."""
    encoded = canonical_payload_json(payload).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def is_valid_sha256_hex(value: str) -> bool:
    """Return True if ``value`` is a lowercase 64-character hexadecimal SHA-256 digest."""
    return isinstance(value, str) and bool(_SHA256_HEX_PATTERN.fullmatch(value))
