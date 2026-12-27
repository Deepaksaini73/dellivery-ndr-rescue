"""Configuration model for the Dellivery TMS HTTP client."""

from __future__ import annotations

import math
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.core.config import Settings
from app.services.tms.rate_limiter import RateLimiterConfig
from app.services.tms.retry import RetryPolicy

DEFAULT_TMS_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


class TMSClientConfig(BaseModel):
    """Immutable, validated configuration for :class:`TMSClient`.

    Security notes:
        - ``api_key`` uses Pydantic ``SecretStr`` so ``repr()`` / ``str()`` never
          reveal the bearer token.
        - Timeouts align with ARCHITECTURE.md §9.2 (connect=3s, read=12s, total=15s).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = DEFAULT_TMS_BASE_URL
    api_key: SecretStr
    connect_timeout_seconds: float = Field(default=3.0)
    read_timeout_seconds: float = Field(default=12.0)
    total_timeout_seconds: float = Field(default=15.0)
    rate_limit: RateLimiterConfig = Field(default_factory=RateLimiterConfig)
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)

    @field_validator("connect_timeout_seconds", "read_timeout_seconds", "total_timeout_seconds")
    @classmethod
    def validate_positive_finite_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("timeout values must be finite and greater than zero")
        return value

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url must be a valid http or https URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url must not contain credentials, query params, or fragments")
        return normalized

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("TMS API key must not be empty or blank")
        return value

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        api_key: str | SecretStr | None,
    ) -> TMSClientConfig:
        """Build a client config using backend ``Settings`` plus an explicit key."""
        secret = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key or "")
        return cls(
            base_url=settings.tms_base_url or DEFAULT_TMS_BASE_URL,
            api_key=secret,
        )
