# Phase 3 Security & Safety Review

**Status:** **PASS (with documented external contract limitations)** · **Scope:** Phase 3.2D, 3.3, 3.4, 3.5

## Verified Controls
| Control | Status | Evidence |
| --- | --- | --- |
| No raw customer PII in Gemini prompts | **PASS** | `build_safe_ai_input()` enforces internal `evaluate_pii_gate()`; `AIExtractor` accepts strictly `SafeAIInput`; `city`/`pincode` excluded. |
| No raw customer PII in logs | **PASS** | `JsonLogFormatter` + `scrub_text()` + static operational contexts only in `gemini_client.py`, `orchestrator.py`, `handlers.py`, `eval.py`. |
| No API keys in URLs, logs, or plaintext DB | **PASS** | Gemini uses `x-goog-api-key` header + `SecretStr`; eval `tms_api_key` encrypted via AES-256-GCM (`aad=f"{tenant_id}:eval_tms_key_enc"`), decrypted strictly in memory. |
| No unredacted exception bodies in public responses | **PASS** | `exceptions.py` masks HTTP/500/validation details; `gemini_client.py` maps extra JSON keys to `unexpected_field`. |
| No arbitrary LLM tool calls or unrestricted TMS writes | **PASS** | Gemini requests have zero `tools`/`toolConfig`; `RecoveryPolicyPlanner` + Phase 2 `ActionRevisionCreator` & `ActionExecutor` own all writes. |
| No unverified customer-facing success claims | **PASS** | `validate_outbound_safety()` + templates confirm reattempt/address/prepaid/RTO/opt-out strictly after verified backend status across EN, HI, Hinglish, and TA. |
| Exact pincode `valid` / `serviceable` metadata | **PASS** | `PincodePolicy`, `ConversationOrchestrator`, and `WorkerJobHandlers` track `valid` and `serviceable` independently (`None` when unavailable/incomplete); never infer `valid=True` from `serviceable is not None`. |
| Tenant isolation & IDOR prevention | **PASS** | Operator routes scope strictly to `principal.tenant_id`; cross-tenant lookups return `404`. |
| Duplicate action & outbound prevention | **PASS** | Deterministic `business_intent_id`, `uq_action_requests_active_ndr_type`, `FOR UPDATE SKIP LOCKED`, `locked_at` job fencing, `claim_token`, `dispatch_claim_token`, and one-shot `DISPATCH_STARTED`. |
| STOP & human takeover enforcement | **PASS** | Immediate local suppression + advisory locks + `owner_version` checks before claim and dispatch-start. |
| No-promise enforcement (multilingual) | **PASS** | `validate_outbound_safety()` uses conjunction-aware subclause splitting (Indic-safe, preserving `https://`) and per-match `_is_match_directly_negated()` across EN/HI/Hinglish/TA so a decline only exempts its own negated claim—blocking `and`/`aur`/`और`/`மற்றும்`, contrastive, comma-splice, and `or` bypasses—while preserving legitimate declines and failing closed on unsupported scripts (`unsupported_outbound_script`). |
| Safe manual `UNKNOWN` resolution | **PASS** | Restricted to `MANAGER`/`ADMIN`; requires evidence ref & non-application attestation for `FAILED`; increments `claim_token`; writes zero-PII audit log. |
| Gemini destination & streaming limits | **PASS** | Origin pinned to `https://generativelanguage.googleapis.com`; shared `<= 10s` deadline; incremental streaming byte limit with guaranteed close. |
| Currency unambiguous | **PASS** | `ModelPricing` and `TurnCostResult` enforce `Literal["INR"] = "INR"`. |

## Honest Remaining Limitations
1. **Webhook signing `[UNVERIFIED]`:** Live TMS contract does not define signing/HMAC headers; `POST /api/v1/webhooks/tms` explicitly reports `signature_verified=False` and does NOT claim signature verification exists.
2. **Regex PII & outbound promise heuristics:** Helpers, not a mathematical guarantee; `AMBIGUOUS_FAIL_CLOSED` mitigates unlabelled PII at the cost of extra clarifications/handoffs, and deterministic outbound templates are the primary safeguard against paraphrased promises.
3. **Tamil input comprehension:** Conservatively fails closed as `AMBIGUOUS` (`HUMAN_HANDOFF`) until empirically validated.
4. **Live WhatsApp/SMS provider:** Not yet integrated (`LocalNoOpDispatcher` is local/test only).
5. **Live Gemini model/pricing/privacy:** Unconfigured (`DEFAULT_PRICING_ASSUMPTIONS == ()`); zero live Gemini calls executed.
6. **Live Supabase migrations:** Migrations `0001`–`0004` verified only on temporary local PostgreSQL 18.
7. **Static analyzers:** `ruff` and `mypy` are not installed in `backend/.venv`.
8. **Independent review:** Ready for independent review; **not yet approved**.
