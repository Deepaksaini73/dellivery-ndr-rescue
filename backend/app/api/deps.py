"""Injectable FastAPI runtime dependencies for Phase 3.5 endpoints."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import status
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.exceptions import AppError
from app.db.session import get_session_factory
from app.services.ai import AIExtractor, create_ai_extractor
from app.services.tms.client import TMSClient
from app.services.tms.config import DEFAULT_TMS_BASE_URL, TMSClientConfig
from app.services.tms.retry import RetryPolicy


@dataclass(frozen=True)
class RuntimeCrypto:
    cipher: PIIEnvelopeCipher
    phone_hasher: PhoneHasher


def get_runtime_session_factory() -> sessionmaker[Session]:
    return get_session_factory()


def get_runtime_crypto() -> RuntimeCrypto:
    """Construct versioned cipher & phone hasher including previous keys/peppers (GAP-02)."""
    settings: Settings = get_settings()
    try:
        cipher = PIIEnvelopeCipher.from_settings(settings)
        hasher = PhoneHasher.from_settings(settings)
    except CryptoError as exc:
        raise AppError(
            "Cryptographic configuration is unavailable or invalid.",
            code="crypto_not_configured",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc
    return RuntimeCrypto(cipher=cipher, phone_hasher=hasher)


def get_runtime_ai_extractor() -> AIExtractor:
    settings = get_settings()
    return create_ai_extractor(settings)


def get_runtime_model_name() -> str:
    return get_settings().gemini_model or "unconfigured"


def get_tms_client_builder() -> Callable[[str], TMSClient]:
    """Return a factory constructing a single-attempt TMSClient scoped to one eval key."""
    settings = get_settings()
    base_url = settings.tms_base_url or DEFAULT_TMS_BASE_URL

    def _build(api_key: str) -> TMSClient:
        cfg = TMSClientConfig(
            base_url=base_url,
            api_key=api_key,
            retry_policy=RetryPolicy(max_attempts=1),
        )
        return TMSClient(cfg)

    return _build
