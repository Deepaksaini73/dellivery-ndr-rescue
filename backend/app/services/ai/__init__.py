"""Phase 3.2 AI Foundation (Checkpoints A, B, C & D)."""

from app.services.ai.contracts import (
    AIExtractionResponse,
    AIExtractionResult,
    AIIntent,
    AIProviderOutcome,
    CollectedFieldFlags,
    CustomerSentiment,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    LanguageDetectionResult,
    PIIGateOutcome,
    SafeAIInput,
    TokenUsage,
)
from app.services.ai.cost import (
    DEFAULT_PRICING_ASSUMPTIONS,
    CostStatus,
    ModelPricing,
    TurnCostResult,
    combine_token_usage,
    compute_response_cost_inr,
    compute_turn_cost_inr,
)
from app.services.ai.extractor import (
    DEFAULT_KNOWN_CITIES,
    DeterministicExtractionResult,
    extract_deterministic_fields,
)
from app.services.ai.factory import create_ai_extractor
from app.services.ai.gemini_client import (
    AIExtractor,
    FakeAIExtractor,
    GeminiConfig,
    GeminiConfigurationError,
    GeminiStructuredExtractor,
    build_extraction_json_schema,
)
from app.services.ai.language import detect_language
from app.services.ai.pii_gate import (
    ALLOWED_ENCRYPTED_DRAFT_FIELDS,
    PIIGateResult,
    build_encrypted_draft_updates,
    build_safe_ai_input,
    decrypt_draft_field,
    encrypt_draft_field,
    evaluate_pii_gate,
)

__all__ = [
    "AIExtractionResponse",
    "AIExtractionResult",
    "AIExtractor",
    "AIIntent",
    "AIProviderOutcome",
    "ALLOWED_ENCRYPTED_DRAFT_FIELDS",
    "CollectedFieldFlags",
    "CostStatus",
    "CustomerSentiment",
    "DEFAULT_KNOWN_CITIES",
    "DEFAULT_PRICING_ASSUMPTIONS",
    "DetectedLanguage",
    "DeterministicExtractionResult",
    "ExtractedNonPIIEntities",
    "FakeAIExtractor",
    "GeminiConfig",
    "GeminiConfigurationError",
    "GeminiStructuredExtractor",
    "LanguageDetectionResult",
    "ModelPricing",
    "PIIGateOutcome",
    "PIIGateResult",
    "SafeAIInput",
    "TokenUsage",
    "TurnCostResult",
    "build_encrypted_draft_updates",
    "build_extraction_json_schema",
    "build_safe_ai_input",
    "combine_token_usage",
    "compute_response_cost_inr",
    "compute_turn_cost_inr",
    "create_ai_extractor",
    "decrypt_draft_field",
    "detect_language",
    "encrypt_draft_field",
    "evaluate_pii_gate",
    "extract_deterministic_fields",
]
