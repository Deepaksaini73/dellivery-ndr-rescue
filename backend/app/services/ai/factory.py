"""Dependency-injection factory for Phase 3.2 AI extraction (Checkpoint D).

Rules:
    - Consumers depend strictly on the typed :class:`AIExtractor` protocol,
      never directly on :class:`GeminiStructuredExtractor`.
    - Production builds :class:`GeminiStructuredExtractor` from ``Settings``
      without hardcoding a model ID or exposing credentials.
    - Tests inject :class:`FakeAIExtractor` (or any ``AIExtractor`` double).
"""

from __future__ import annotations

import httpx

from app.core.config import Settings
from app.services.ai.gemini_client import (
    AIExtractor,
    GeminiConfig,
    GeminiStructuredExtractor,
)


def create_ai_extractor(
    settings: Settings,
    *,
    override: AIExtractor | None = None,
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 10.0,
    max_repair_retries: int = 1,
) -> AIExtractor:
    """Return an injected ``AIExtractor`` or build ``GeminiStructuredExtractor`` from settings."""
    if override is not None:
        if not isinstance(override, AIExtractor):
            raise TypeError("override must implement AIExtractor protocol.")
        return override

    base_cfg = GeminiConfig.from_settings(settings)
    cfg = GeminiConfig(
        api_key=base_cfg.api_key,
        model=base_cfg.model,
        base_url=base_cfg.base_url,
        timeout_seconds=timeout_seconds,
        max_repair_retries=max_repair_retries,
        temperature=0.0,
        max_response_bytes=base_cfg.max_response_bytes,
    )
    return GeminiStructuredExtractor(cfg, client=http_client)
