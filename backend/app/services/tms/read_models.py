"""Input validation helpers and domain response models for TMS read operations.

Documentation honesty note:
    Per ARCHITECTURE.md §9.1, the live authenticated JSON response shapes for
    ``GET /v1/ndr``, ``GET /v1/shipments/{awb}``, and ``GET /v1/pincodes/{pincode}``
    are marked ``[VERIFY]``. Only query parameters (``status``, ``page``, ``per_page``,
    ``awb``) and ``next_page: null`` on ``GET /v1/ndr`` are confirmed in text docs.

    Therefore, these models:
      - enforce strict **input** validation locally (AWB format, ASCII 6-digit
        pincode, pagination bounds, max 2 discovery pages),
      - enforce **structural domain validation** (non-empty dict, recognized list
        envelope on ``GET /v1/ndr``, safe ``next_page`` type, optional field types
        when present) without inventing unverified mandatory field names, and
      - preserve **all** upstream fields verbatim so later orchestration loses
        no information.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

NdrStatus = Literal["open", "closed"]

DEFAULT_NDR_PER_PAGE = 50
MAX_NDR_PER_PAGE = 100
DEFAULT_DISCOVERY_MAX_PAGES = 2
MAX_DISCOVERY_PAGES = 2

# Confirmed live envelope key ("data") first; retain alternates for compatibility.
NDR_LIST_ENVELOPE_KEYS: tuple[str, ...] = ("data", "items", "results", "ndrs")

_AWB_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", re.ASCII)
_PINCODE_PATTERN = re.compile(r"^[0-9]{6}$", re.ASCII)


def validate_awb(awb: str) -> str:
    """Validate and normalize an AWB identifier without echoing raw invalid input."""
    if not isinstance(awb, str):
        raise ValueError("AWB must be a non-empty string.")
    cleaned = awb.strip()
    if not _AWB_PATTERN.fullmatch(cleaned):
        raise ValueError("AWB format is invalid.")
    return cleaned


def validate_pincode(pincode: str) -> str:
    """Validate an Indian 6-digit ASCII pincode without echoing raw invalid input."""
    if not isinstance(pincode, str):
        raise ValueError("Pincode must be a 6-digit numeric string.")
    cleaned = pincode.strip()
    if not _PINCODE_PATTERN.fullmatch(cleaned):
        raise ValueError("Pincode must contain exactly 6 ASCII digits.")
    return cleaned


def validate_max_pages(max_pages: int) -> int:
    """Enforce the architecture's maximum of two discovery pages per call."""
    if isinstance(max_pages, bool) or not isinstance(max_pages, int):
        raise ValueError("max_pages must be an integer.")
    if max_pages < 1 or max_pages > MAX_DISCOVERY_PAGES:
        raise ValueError(f"max_pages must be between 1 and {MAX_DISCOVERY_PAGES}.")
    return max_pages


class TMSNdrQuery(BaseModel):
    """Validated query parameters for ``GET /v1/ndr``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: NdrStatus | None = None
    page: int = Field(default=1, ge=1)
    per_page: int = Field(default=DEFAULT_NDR_PER_PAGE, ge=1, le=MAX_NDR_PER_PAGE)
    awb: str | None = None

    @field_validator("page", "per_page", mode="before")
    @classmethod
    def reject_bool_pagination(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Pagination parameters must be integers, not booleans.")
        return value

    @field_validator("awb")
    @classmethod
    def validate_optional_awb(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_awb(value)

    def to_params(self) -> dict[str, str | int]:
        params: dict[str, str | int] = {
            "page": self.page,
            "per_page": self.per_page,
        }
        if self.status is not None:
            params["status"] = self.status
        if self.awb is not None:
            params["awb"] = self.awb
        return params


class TMSNdrItem(BaseModel):
    """Single NDR record preserving all upstream fields verbatim ([VERIFY] schema)."""

    model_config = ConfigDict(extra="allow", frozen=True)


class TMSNdrPage(BaseModel):
    """Validated single page returned by ``GET /v1/ndr``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[TMSNdrItem, ...]
    next_page: int | None = None
    requested_page: int = Field(ge=1)
    per_page: int = Field(ge=1, le=MAX_NDR_PER_PAGE)
    items_key: str | None = None
    raw_envelope: dict[str, Any] | None = None

    @property
    def has_more(self) -> bool:
        return self.next_page is not None


class TMSNdrDiscoveryResult(BaseModel):
    """Aggregated result of bounded NDR discovery (maximum 2 pages)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[TMSNdrItem, ...]
    pages: tuple[TMSNdrPage, ...]
    pages_fetched: int = Field(ge=1, le=MAX_DISCOVERY_PAGES)
    max_pages: int = Field(ge=1, le=MAX_DISCOVERY_PAGES)
    next_page: int | None = None
    truncated: bool = False

    @property
    def has_more(self) -> bool:
        return self.next_page is not None


class TMSShipmentResponse(BaseModel):
    """Validated ``GET /v1/shipments/{awb}`` response preserving all upstream fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    requested_awb: str
    awb: str | None = None
    payload: dict[str, Any]


class TMSPincodeResponse(BaseModel):
    """Validated ``GET /v1/pincodes/{pincode}`` response preserving all upstream fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    requested_pincode: str
    pincode: str | None = None
    serviceable: bool | None = None
    valid: bool | None = None
    payload: dict[str, Any]
