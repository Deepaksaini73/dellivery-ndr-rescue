# API Contracts Documentation (Phase 0.4)

**Status:** Pydantic v2 schemas implemented in [backend/app/schemas/](../backend/app/schemas/). **No business, evaluator, TMS, or dashboard endpoints are wired yet** (only `GET /health` and `GET /api/v1/health` exist).  
**Source of truth:** [ARCHITECTURE.md](../ARCHITECTURE.md) §11 and assessment specification.

---

## 1. Common Rules

- **Strict request validation:** Request schemas use `extra="forbid"` and `str_strip_whitespace=True`.
- **Safe responses:** Response schemas use `extra="ignore"` with explicit allowlisted fields — internal DB columns (`customer_phone_enc`, `customer_phone_hash`, `address_line1_enc`, `customer_name`, `body_raw`, `eval_tms_key_enc`, `tms_api_key_ref`, `idempotency_key`, `suppression_id`) are **never** serialized.
- **Error shape:** All errors follow `{"error": {"code": str, "message": str, "request_id"?: str}}` without echoing raw input values or stack traces.

---

## 2. Health & Readiness

| Method & Path | Status | Response Schema |
| --- | --- | --- |
| `GET /health` | **Implemented (Phase 0.3)** | `HealthResponse` (`status`, `service`, `environment`, `api_version?`) |
| `GET /api/v1/health` | **Implemented (Phase 0.3)** | `HealthResponse` (`api_version="v1"`) |
| `GET /health/ready` | Planned | `ReadinessResponse` (`status`, `database_reachable`, `worker_heartbeat_fresh`) |

---

## 3. Evaluator Endpoints *(Exact Assessment Contract — Contracts Only)*

> **Important:** When implemented in later phases, evaluator endpoints **MUST execute real TMS reads and synchronous write-backs** using the evaluator-supplied `tms_api_key` (`is_eval=true` isolates dashboard/metrics only).

### `POST /api/eval/conversations`
- **Request (`EvalConversationCreateRequest`):**
  ```json
  { "awb": "string", "tms_api_key": "string (SecretStr, never logged/returned)" }
  ```
- **Response (`EvalConversationCreateResponse`):**
  ```json
  { "conversation_id": "uuid", "messages": [{ "text": "string" }] }
  ```

### `POST /api/eval/conversations/{id}/messages`
- **Request (`EvalMessageRequest`):**
  ```json
  { "text": "string" }
  ```
- **Response (`EvalMessageResponse`):**
  ```json
  { "messages": [{ "text": "string" }] }
  ```

---

## 4. Operations & Dashboard Contracts *(Planned)*

| Method & Path | Request Schema | Response Schema | Notes |
| --- | --- | --- | --- |
| `GET /api/shipments` | query params | `ShipmentListResponse` | `is_eval=false`; masked pincode only |
| `GET /api/shipments/{awb}` | — | `ShipmentDetailResponse` | Masked phone/pincode; no encrypted fields |
| `GET /api/shipments/{awb}/timeline` | — | `list[ShipmentTimelineItem]` | Append-only PII-safe summaries |
| `GET /api/conversations` | query params | `ConversationListResponse` | `is_eval=false`; queue view |
| `GET /api/conversations/{id}` / `/messages` | — | `ConversationDetailResponse` | Redacted/safe `text`; never `body_raw` |
| `POST /api/conversations/{id}/messages` | `OperatorMessageRequest` | `ConversationMessageResponse` | Requires `owner=HUMAN` & not suppressed |
| `POST /api/conversations/{id}/takeover` | `HumanTakeoverRequest` | `HumanTakeoverResponse` | Includes `in_flight_ai_message_warning` |
| `POST /api/conversations/{id}/release` | `HumanReleaseRequest` | `HumanReleaseResponse` | Atomic `HUMAN → AI` release |
| `GET /api/metrics` | — | `DashboardMetricsResponse` | Client targets + operational rates (`is_eval=false`) |

## 5. Sensitive-Field Exclusion Matrix

| Sensitive Field / Secret | Excluded From Public Schemas? | Protection |
| --- | --- | --- |
| `tms_api_key` (eval input) | Yes | Typed as `SecretStr`; never echoed or logged |
| `eval_tms_key_enc`, `tms_api_key_ref` | Yes | Internal DB columns only |
| `customer_phone_enc`, `customer_phone_hash` | Yes | Only `customer_phone_masked` exposed |
| `address_line1_enc`, `customer_name` | Yes | Only `city` + `pincode_masked` exposed |
| `messages.body_raw` | Yes | Only safe `text` field exposed |
| `action_requests.idempotency_key` | Yes | Internal retry control only |
| `messages.suppression_id` | Yes | Internal `STOP` exception link only |
