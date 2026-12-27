"""Phase 5.3 deployment configuration & contract verification tests."""

from __future__ import annotations

import base64

import pytest
from fastapi import Response
from pydantic import ValidationError

from app.core.auth import set_auth_cookies
from app.core.config import Settings
from app.schemas.eval import (
    EvalConversationCreateRequest,
    EvalConversationCreateResponse,
    EvalMessageRequest,
    EvalMessageResponse,
)

_KEY_B64 = base64.urlsafe_b64encode(bytes([7]) * 32).decode("ascii")


def _prod_settings(**overrides) -> Settings:
    base = dict(
        app_env="production",
        database_url="postgresql+psycopg://user:pass@pooler.example:6543/postgres",
        db_use_transaction_pooler=True,
        operator_auth_secret="prod-auth-secret-at-least-32-chars",
        pii_encryption_key=_KEY_B64,
        pii_encryption_key_version="v1",
        phone_hmac_pepper="prod-phone-pepper-at-least-32-chars",
        phone_hmac_pepper_version="v1",
        cors_origins="https://dellivery-ndr.vercel.app",
        session_cookie_secure=True,
        session_cookie_samesite="none",
        ai_enabled=False,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_samesite_none_requires_secure_cookie() -> None:
    with pytest.raises(ValidationError, match="session_cookie_secure=True"):
        Settings(
            _env_file=None,
            app_env="development",
            session_cookie_samesite="none",
            session_cookie_secure=False,
        )


def test_prod_cross_origin_cookie_settings_and_headers() -> None:
    s = _prod_settings()
    s.validate_production_requirements()
    assert s.session_cookie_samesite == "none"
    assert s.effective_session_cookie_secure is True
    assert s.cors_origins_list == ["https://dellivery-ndr.vercel.app"]

    resp = Response()
    set_auth_cookies(
        resp,
        raw_session_token="opaque-session-token",
        raw_csrf_token="opaque-csrf-token",
        settings=s,
    )
    set_cookies = [v.decode("latin-1").lower() for k, v in resp.raw_headers if k.lower() == b"set-cookie"]
    assert len(set_cookies) == 2
    session_cookie = next(c for c in set_cookies if c.startswith("ndr_session="))
    csrf_cookie = next(c for c in set_cookies if c.startswith("ndr_csrf="))
    assert "httponly" in session_cookie and "secure" in session_cookie and "samesite=none" in session_cookie
    assert "httponly" not in csrf_cookie and "secure" in csrf_cookie and "samesite=none" in csrf_cookie


def test_wildcard_cors_still_rejected_in_prod() -> None:
    with pytest.raises(ValidationError, match="Wildcard"):
        _prod_settings(cors_origins="*")


def test_evaluator_contract_schemas_preserved_verbatim() -> None:
    assert set(EvalConversationCreateRequest.model_fields) == {"awb", "tms_api_key"}
    assert set(EvalConversationCreateResponse.model_fields) == {"conversation_id", "messages"}
    assert set(EvalMessageRequest.model_fields) == {"text"}
    assert set(EvalMessageResponse.model_fields) == {"messages"}
