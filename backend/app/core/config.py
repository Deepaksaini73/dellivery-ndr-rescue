"""Application settings loaded from environment variables via Pydantic v2."""

from functools import lru_cache
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-backed backend configuration.

    Development and test environments allow optional credentials for local
    boot and dependency-injected tests. Production startup validation is
    enforced via :meth:`validate_production_requirements`.
    """

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Dellivery NDR Rescue API"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    api_prefix: str = "/api"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    cors_origins: str = "http://localhost:3000"

    # Integration settings (validated strictly when app_env == "production")
    database_url: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    ai_enabled: bool = False
    tms_base_url: str | None = None

    # Webhook safety gate (GAP-01): disabled by default; forbidden in staging/production
    # until the real TMS signing contract is verified and implemented.
    allow_unverified_webhooks: bool = False

    # Operator legacy Bearer signing secret (backend-only service credential)
    operator_auth_secret: SecretStr | None = None

    # Database pool & timeout settings (GAP-11)
    # Total max connections = (api_replicas + worker_replicas) * (db_pool_size + db_max_overflow).
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_pool_timeout_seconds: float = Field(default=10.0, gt=0.0, le=120.0)
    db_pool_recycle_seconds: int = Field(default=1800, ge=60)
    db_connect_timeout_seconds: int = Field(default=10, ge=1, le=60)
    db_statement_timeout_ms: int = Field(default=15000, ge=0, le=300000)
    # Set True when connecting through Supabase Supavisor transaction-mode pooler (port 6543),
    # which rejects startup `options=-c statement_timeout=...` parameters.
    db_use_transaction_pooler: bool = False

    # Phase 4.7C (GAP-10): PostgreSQL-backed rate limiting & bounded cleanup
    login_rate_limit_ip_max: int = Field(default=20, ge=1, le=1000)
    login_rate_limit_email_max: int = Field(default=10, ge=1, le=1000)
    login_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    eval_create_rate_limit_ip_max: int = Field(default=60, ge=1, le=5000)
    eval_message_rate_limit_ip_max: int = Field(default=120, ge=1, le=10000)
    eval_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    cleanup_batch_size: int = Field(default=500, ge=1, le=5000)
    cleanup_interval_seconds: float = Field(default=300.0, gt=0.0, le=86400.0)
    eval_key_retention_hours: int = Field(default=24, ge=1, le=720)
    session_cleanup_grace_hours: int = Field(default=24, ge=1, le=720)

    # Phase 4.7C (GAP-08 / GAP-14): Worker heartbeat & readiness
    worker_heartbeat_interval_seconds: float = Field(default=30.0, gt=0.0, le=600.0)
    worker_heartbeat_stale_seconds: int = Field(default=120, ge=10, le=3600)
    # False by default so the synchronous assessment website-chat API remains ready without a separate worker.
    worker_required_for_readiness: bool = False

    # PII protection secrets (Phase 2.1; rotation wired via GAP-02)
    pii_encryption_key: SecretStr | None = None
    pii_encryption_key_version: str = "v1"
    pii_encryption_previous_keys: str | None = None
    phone_hmac_pepper: SecretStr | None = None
    phone_hmac_pepper_version: str = "v1"
    phone_hmac_previous_peppers: str | None = None

    # Browser session & cookie configuration (Phase 4.2)
    session_ttl_seconds: int = 28800  # 8 hours
    session_cookie_name: str = "ndr_session"
    csrf_cookie_name: str = "ndr_csrf"
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    session_cookie_secure: bool | None = None  # Defaults to True when app_env == "production"

    # Phase 5.3D-R2: Platform-level allowlist for global is_eval=true eval viewer endpoints.
    # Comma-separated operator UUIDs. Defaults to empty (fail-closed: ordinary tenant ADMIN
    # access is NOT sufficient; both MANAGE_OPERATORS and allowlist membership are required).
    eval_viewer_operator_ids: str = ""

    # Phase 5.3C-R1 Stage B: Tenant-scoped customer chat (server-side env-ref allowlist).
    # Only env var names listed here (AND matching TENANT_TMS_KEY_[A-Z0-9_]+) may be resolved.
    # Customer identity verification is fail-closed until GAP-04 provides a real verified channel.
    # Setting allow_unverified_dev_customer_chat=True is forbidden in staging/production.
    customer_chat_allowed_tms_key_refs: str = ""
    customer_chat_session_secret: SecretStr | None = None
    customer_chat_session_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    customer_chat_create_rate_limit_ip_max: int = Field(default=60, ge=1, le=5000)
    customer_chat_message_rate_limit_ip_max: int = Field(default=120, ge=1, le=10000)
    allow_unverified_dev_customer_chat: bool = False

    @field_validator("cors_origins")
    @classmethod
    def forbid_wildcard_cors_with_credentials(cls, value: str) -> str:
        origins = [origin.strip() for origin in value.split(",") if origin.strip()]
        if "*" in origins:
            raise ValueError("Wildcard '*' CORS origin is forbidden when credentials are enabled.")
        return value

    @field_validator("session_ttl_seconds")
    @classmethod
    def validate_session_ttl(cls, value: int) -> int:
        if value < 60 or value > 7 * 24 * 3600:
            raise ValueError("session_ttl_seconds must be between 60 and 604800 seconds.")
        return value

    @property
    def effective_session_cookie_secure(self) -> bool:
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return self.app_env == "production"

    @field_validator("api_prefix")
    @classmethod
    def normalize_api_prefix(cls, value: str) -> str:
        prefix = value.strip().rstrip("/")
        if not prefix.startswith("/"):
            prefix = f"/{prefix}"
        return prefix

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        return value.strip().upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def forbid_unsafe_staging_or_prod_flags(self) -> "Settings":
        if self.app_env in ("production", "staging") and self.allow_unverified_webhooks:
            raise ValueError(
                "allow_unverified_webhooks cannot be enabled in staging or production."
            )
        if self.app_env in ("production", "staging") and self.allow_unverified_dev_customer_chat:
            raise ValueError(
                "allow_unverified_dev_customer_chat cannot be enabled in staging or production."
            )
        if self.app_env == "production" and self.session_cookie_secure is False:
            raise ValueError(
                "session_cookie_secure cannot be disabled in production."
            )
        if self.session_cookie_samesite == "none" and not self.effective_session_cookie_secure:
            raise ValueError(
                "session_cookie_samesite='none' requires session_cookie_secure=True."
            )
        return self

    def validate_production_requirements(self) -> None:
        """Fail fast at startup when ``app_env == 'production'`` and required config is missing/invalid."""
        if self.app_env != "production":
            return

        if not self.database_url or not self.database_url.strip():
            raise ValueError("DATABASE_URL is required in production.")
        if self.allow_unverified_webhooks:
            raise ValueError("allow_unverified_webhooks is forbidden in production.")
        if self.allow_unverified_dev_customer_chat:
            raise ValueError("allow_unverified_dev_customer_chat is forbidden in production.")
        if not self.effective_session_cookie_secure:
            raise ValueError("HTTPS-only session cookies are required in production.")

        if self.operator_auth_secret is None or len(
            self.operator_auth_secret.get_secret_value().strip()
        ) < 16:
            raise ValueError("OPERATOR_AUTH_SECRET (>= 16 chars) is required in production.")

        # Lazy imports avoid circular dependency with core.crypto and services.ai.
        from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher

        try:
            PIIEnvelopeCipher.from_settings(self)
        except CryptoError as exc:
            raise ValueError(f"Invalid PII encryption configuration: {exc}") from exc
        try:
            PhoneHasher.from_settings(self)
        except CryptoError as exc:
            raise ValueError(f"Invalid phone HMAC configuration: {exc}") from exc

        if self.ai_enabled:
            from app.services.ai.gemini_client import GeminiConfig, GeminiConfigurationError

            try:
                GeminiConfig.from_settings(self)
            except GeminiConfigurationError as exc:
                raise ValueError(f"Invalid Gemini configuration while ai_enabled=True: {exc}") from exc

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def eval_viewer_operator_ids_set(self) -> frozenset[str]:
        """Strict canonical UUID allowlist for platform-level eval viewer access.

        Fails closed (returns empty set) when blank or when ANY entry is malformed.
        """
        raw = self.eval_viewer_operator_ids.strip()
        if not raw:
            return frozenset()
        parsed: set[str] = set()
        for token in raw.split(","):
            cleaned = token.strip()
            if not cleaned:
                continue
            try:
                parsed.add(str(UUID(cleaned)))
            except (ValueError, AttributeError):
                return frozenset()
        return frozenset(parsed)

    @property
    def customer_chat_allowed_tms_key_refs_set(self) -> frozenset[str]:
        """Strict allowlist of server-side env var names permitted for Tenant.tms_api_key_ref."""
        return frozenset(
            item.strip()
            for item in self.customer_chat_allowed_tms_key_refs.split(",")
            if item.strip()
        )

    @property
    def is_unverified_dev_customer_chat_allowed(self) -> bool:
        """True strictly in development/test when explicitly opted in for local demos."""
        return (
            self.app_env in ("development", "test")
            and self.allow_unverified_dev_customer_chat is True
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
