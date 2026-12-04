# REST API Reference & CRM Integration Guide

**Service Version**: `1.3.0` (`Smart Customer Support Ticket Triage`)  
**Default Local Base URL**: `http://127.0.0.1:8000`  
**Docker Internal URL**: `http://backend:8000`  
**Interactive OpenAPI Docs**: `GET /docs` (Swagger UI) and `GET /openapi.json`

All schemas, status codes, headers, and error responses below match the implemented routes in [main.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/main.py) and [sanitization.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/sanitization.py).

---

## 1. Authentication

Every `/tickets*` endpoint requires `verify_api_key` using the `X-API-Key` HTTP header:
- **Configured `API_KEY` (Recommended / Container Default)**: Compared against `os.getenv("API_KEY")` using constant-time `secrets.compare_digest`. Missing or mismatched keys return HTTP `401 Unauthorized`:
  ```json
  { "detail": "Invalid or missing API Key." }
  ```
- **Unconfigured `API_KEY` (Empty / Unset)**: Allowed **only** for local development convenience; requests proceed without header verification.
- **Public Exemption**: `GET /health` requires no authentication.

---

## 2. Endpoint Summary

| Method | Path | Auth | Success Status | Purpose |
| :--- | :--- | :--- | :---: | :--- |
| `GET` | `/health` | Public | `200` | Service health check |
| `POST` | `/tickets/classify` | `X-API-Key` | `201` / `200` | Validate, mask PII, classify, and enqueue ticket |
| `GET` | `/tickets` | `X-API-Key` | `200` | Paginated ticket list |
| `GET` | `/tickets/queue/status` | `X-API-Key` | `200` | Queue summary metrics, config & active jobs |
| `GET` | `/tickets/{ticket_id}` | `X-API-Key` | `200` | Full 30-field ticket record |
| `POST` | `/tickets/{ticket_id}/generate-draft` | `X-API-Key` | `200` | Re-evaluate policy & requeue eligible tickets |
| `PATCH` | `/tickets/{ticket_id}/review` | `X-API-Key` | `200` | Approve (with optional edits) or reject AI draft |
| `PATCH` | `/tickets/{ticket_id}/status` | `X-API-Key` | `200` | Transition customer ticket resolution lifecycle |

---

## 3. Endpoints

### 3.1 `GET /health`

Container and load-balancer liveness probe.

**Response `200 OK`**:
```json
{
  "status": "healthy",
  "message": "Ticket triage API is running"
}
```

---

### 3.2 `POST /tickets/classify`

Validates the customer email, masks recognizable sensitive data, classifies `category`, `urgency`, and `sentiment`, checks optional idempotency, and enqueues the ticket in PostgreSQL (`queue_status="queued"`). Draft generation occurs asynchronously in the background worker.

**Headers**:
- `X-API-Key`: Required when `API_KEY` is configured.
- `Idempotency-Key` (optional, max `64` chars): Takes precedence over `body.idempotency_key`. Whitespace-trimmed; blank resolves to `null`.

**Request Body (`TicketRequest`)**:
| Field | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `email` | `string` | Required, `min_length=1`, `max_length=4000` | Raw customer inquiry text |
| `idempotency_key` | `string \| null` | Optional, `max_length=64` | Client deduplication token |

**Validation & Masking Rules (`sanitization.py`)**:
- Rejects empty/whitespace strings, strings `> 4000` characters, symbol/emoji-only strings with zero alphanumeric characters, and arbitrary pure numbers not in `RECOGNIZED_NUMERIC_ERROR_CODES` (`400, 401, 402, 403, 404, 405, 408, 409, 410, 413, 422, 429, 500, 501, 502, 503, 504`).
- Masks recognizable cards (`[REDACTED_CARD]`), CVV/CVC (`CVV: [REDACTED_CVV]`), expiration dates (`exp: [REDACTED_EXP]`), explicit password assignments (`password is [REDACTED_PASSWORD]`), and US SSNs (`[REDACTED_SSN]`) before DB insertion or classification.

**Example Request**:
```bash
curl -X POST "http://127.0.0.1:8000/tickets/classify" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-api-key>" \
  -H "Idempotency-Key: crm-msg-10042" \
  -d '{
    "email": "I would like to know how to download my monthly billing invoice from my account."
  }'
```

**Response `201 Created` (or `200 OK` on matching idempotent replay)**:
```json
{
  "id": 110,
  "idempotency_key": "crm-msg-10042",
  "email": "I would like to know how to download my monthly billing invoice from my account.",
  "category": "billing",
  "urgency": "low",
  "sentiment": "neutral",
  "review_status": "pending",
  "status": "new",
  "queue_status": "queued",
  "base_priority": 10,
  "queued_at": "2026-12-03T08:38:50.010615+00:00",
  "attempts": 0,
  "max_attempts": 3,
  "created_at": "2026-12-03T08:38:50.098914+00:00",
  "updated_at": "2026-12-03T08:38:50.098914+00:00",
  "resolved_at": null
}
```

**Error Responses**:
- `401 Unauthorized`: Invalid or missing `X-API-Key`.
- `409 Conflict`: `{"detail": "Idempotency key has already been used with a different request payload."}`
- `422 Unprocessable Content`: Pydantic validation failure (`email` bounds / `idempotency_key` max length) or `validate_ticket_content` rejection (`"Email cannot be empty or whitespace only."`, `"Ticket message cannot consist entirely of symbols, punctuation, or emojis."`, `"Ticket message cannot consist solely of arbitrary numbers."`).
- `500 Internal Server Error`: Database commit conflict or classification failure.

---

### 3.3 `GET /tickets`

Returns paginated tickets ordered by `created_at DESC, id DESC`.

**Query Parameters**:
- `limit`: integer (`1 <= limit <= 100`, default `20`)
- `offset`: integer (`offset >= 0`, default `0`)

**Response `200 OK`**:
```json
{
  "total": 5,
  "limit": 20,
  "offset": 0,
  "tickets": [
    {
      "id": 111,
      "email": "Our production service is completely down. All our employees are unable to access the application, and our business operations have stopped.",
      "category": "technical",
      "urgency": "high",
      "sentiment": "negative",
      "review_status": "approved",
      "status": "new",
      "requires_escalation": true,
      "escalation_reason": "critical_outage",
      "response_strategy": "safety_constrained",
      "draft_origin": "llm",
      "queue_status": "completed",
      "base_priority": 30,
      "queued_at": "2026-12-03T08:38:52.126167+00:00",
      "processing_started_at": "2026-12-03T08:39:01.391000+00:00",
      "processing_completed_at": "2026-12-03T08:39:05.330000+00:00",
      "attempts": 1,
      "max_attempts": 3,
      "next_retry_at": null,
      "last_error": null,
      "created_at": "2026-12-03T08:38:52.130961+00:00",
      "updated_at": "2026-12-03T08:39:05.330000+00:00",
      "resolved_at": null
    }
  ]
}
```
*(Note: Full `ai_draft`, `reviewed_response`, `rag_evidence`, `rag_status`, `locked_by`, `locked_at`, and `idempotency_key` are returned by `GET /tickets/{ticket_id}` rather than the list endpoint.)*

---

### 3.4 `GET /tickets/queue/status`

Returns queue counts, independent lifecycle counts, scheduler configuration, and up to `50` active (`queued` / `processing`) items ordered by `base_priority DESC, queued_at ASC`.

For `processing` tickets, `wait_time_seconds` and `effective_priority` are **frozen at claim time** (`processing_started_at` or `locked_at`), while `processing_duration_seconds` measures elapsed execution time separately.

**Response `200 OK`**:
```json
{
  "summary": {
    "queued": 0,
    "processing": 0,
    "completed": 4,
    "escalated": 0,
    "failed": 0,
    "not_queued": 1,
    "total": 5,
    "specialist_escalated": 1,
    "human_approved": 1,
    "customer_resolved": 0
  },
  "scheduler_config": {
    "priority_weights": { "high": 30, "medium": 20, "low": 10 },
    "aging_interval_seconds": 30,
    "aging_step_points": 5,
    "default_max_attempts": 3
  },
  "active_queue_count": 0,
  "active_items": []
}
```
When active items exist, each element in `active_items` contains: `id`, `category`, `urgency`, `queue_status`, `base_priority`, `effective_priority`, `wait_time_seconds`, `processing_duration_seconds`, `is_aged`, `attempts`, `max_attempts`, `queued_at`, `processing_started_at`, `next_retry_at`, `locked_by`.

---

### 3.5 `GET /tickets/{ticket_id}`

Returns the complete 30-field ticket record, including generated draft text and retrieved FAQ chunks.

**Response `200 OK`**:
```json
{
  "id": 110,
  "idempotency_key": null,
  "email": "I would like to know how to download my monthly billing invoice from my account.",
  "category": "billing",
  "urgency": "low",
  "sentiment": "neutral",
  "rag_status": "draft_generated",
  "requires_escalation": false,
  "escalation_reason": null,
  "response_strategy": "standard_rag",
  "draft_origin": "llm",
  "ai_draft": "You can download your monthly billing invoice from your account by following these steps: ...",
  "rag_evidence": [
    {
      "source": "billing_faq.md",
      "category": "billing",
      "faq_number": 4,
      "question": "How can I download my subscription invoice?",
      "distance": 0.3412
    }
  ],
  "review_status": "pending",
  "reviewed_response": null,
  "queue_status": "completed",
  "base_priority": 10,
  "queued_at": "2026-12-03T08:38:50.010615+00:00",
  "processing_started_at": "2026-12-03T08:38:50.695000+00:00",
  "processing_completed_at": "2026-12-03T08:39:01.385000+00:00",
  "attempts": 1,
  "max_attempts": 3,
  "locked_by": null,
  "locked_at": null,
  "next_retry_at": null,
  "last_error": null,
  "status": "new",
  "created_at": "2026-12-03T08:38:50.098914+00:00",
  "updated_at": "2026-12-03T08:39:01.385000+00:00",
  "resolved_at": null
}
```
- `404 Not Found`: `{"detail": "Ticket not found."}`

---

### 3.6 `POST /tickets/{ticket_id}/generate-draft`

Requeues eligible tickets (`not_queued`, `failed`, or `review_status == "rejected"`) for asynchronous background processing. Before requeuing, re-evaluates `classify_ticket()` and `evaluate_escalation()` against the stored customer message atomically, updating `category`, `urgency`, `sentiment`, `base_priority`, and preserving prior `requires_escalation` flags (`prior or new`). Existing `ai_draft` stays readable until the worker commits a replacement.

**Request Body**: None.

**Behavior by Current Ticket State**:
| Condition | Status Code | Behavior |
| :--- | :---: | :--- |
| Ticket missing | `404` | `{"detail": "Ticket not found."}` |
| `review_status == "approved"` | `409` | `{"detail": "This ticket has already been approved and cannot be overwritten."}` |
| `queue_status in ("queued", "processing")` | `200` | Returns existing state (duplicate enqueue prevented) |
| `queue_status in ("completed", "escalated")` and `review_status != "rejected"` | `200` | Returns existing state without re-enqueueing |
| `not_queued`, `failed`, or `review_status == "rejected"` | `200` | Reclassifies atomically, resets `attempts=0`, `review_status="pending"` (if rejected), `reviewed_response=null`, sets `queue_status="queued"` |

**Example Response `200 OK` (Rejected Ticket Requeued)**:
```json
{
  "ticket_id": 3,
  "category": "technical",
  "urgency": "high",
  "sentiment": "negative",
  "base_priority": 30,
  "queue_status": "queued",
  "rag_status": "draft_generated",
  "requires_escalation": true,
  "escalation_reason": "critical_outage",
  "response_strategy": "fallback",
  "draft_origin": "template",
  "draft": "Previous draft preserved until replacement finishes...",
  "evidence": [],
  "review_status": "pending",
  "message": "Rejected ticket has been reclassified and queued for background response regeneration."
}
```

---

### 3.7 `PATCH /tickets/{ticket_id}/review`

Records human agent review (`approve` or `reject`). **This endpoint only validates and stores `reviewed_response`; it does not transmit messages to the customer, clear `requires_escalation`, or change customer `status`.**

**Request Body (`TicketReviewRequest`)**:
| Field | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `action` | `Literal["approve", "reject"]` | Required | Human decision |
| `response` | `string \| null` | Optional (used on `approve`) | Agent-edited text; if omitted, copies `ai_draft` |

**Guards & Errors**:
- `404 Not Found`: Ticket missing.
- `409 Conflict` (`"This ticket has already been reviewed."`): `review_status != "pending"`.
- `409 Conflict` (`"Cannot submit review while response regeneration is in progress."`): `queue_status in ("queued", "processing")`.
- `409 Conflict` (`"No AI draft is available for approval."`): `action == "approve"` when `ai_draft` is empty/null.
- `422 Unprocessable Content` (`"Approved response cannot be empty."`): `action == "approve"` with whitespace-only `response`.

**Example Request (Approve)**:
```json
{
  "action": "approve"
}
```

**Response `200 OK`**:
```json
{
  "ticket_id": 111,
  "review_status": "approved",
  "rag_status": "draft_generated",
  "requires_escalation": true,
  "escalation_reason": "critical_outage",
  "response_strategy": "safety_constrained",
  "draft_origin": "llm",
  "reviewed_response": "Thank you for contacting NovaDesk Support regarding the critical outage of your production service...",
  "status": "new"
}
```
*(When `action == "reject"`, `review_status` becomes `"rejected"` and `reviewed_response` becomes `null`.)*

---

### 3.8 `PATCH /tickets/{ticket_id}/status`

Updates customer ticket resolution status according to an explicit state machine.

**Request Body (`TicketStatusUpdate`)**:
```json
{
  "status": "open"
}
```
Allowed values: `"new"`, `"open"`, `"in_progress"`, `"waiting_customer"`, `"resolved"`, `"closed"`.

**Transition Rules (`allowed_transitions`)**:
| Current `status` | Allowed Target `status` Values | Timestamp Side Effect |
| :--- | :--- | :--- |
| `new` | `open` | — |
| `open` | `in_progress`, `waiting_customer`, `resolved` | Sets `resolved_at` when `resolved` |
| `in_progress` | `waiting_customer`, `resolved` | Sets `resolved_at` when `resolved` |
| `waiting_customer` | `open`, `in_progress`, `resolved` | Sets `resolved_at` when `resolved` |
| `resolved` | `open`, `closed` | Clears `resolved_at = null` if reopened to `open` |
| `closed` | *(none)* | — |

Submitting the current status is idempotent (`200 OK`). Invalid transitions return `409 Conflict`:
`{"detail": "Cannot transition ticket from 'new' to 'resolved'."}`

---

## 4. Integrating an External CRM or Support Platform

NovaDesk acts as an **AI triage and response-preparation microservice** rather than a customer email sender. External helpdesks (Zendesk, Freshdesk, Salesforce, Jira Service Management, or custom backends) integrate via the following pattern:

1. **Inbound Triage & Queue Insertion**:
   - When a customer submits a ticket, the CRM calls `POST /tickets/classify` with `Idempotency-Key` (e.g., CRM ticket/message UUID) and `X-API-Key`.
   - Use the immediate `201` metadata (`category`, `urgency`, `base_priority`, `sentiment`) for initial CRM routing tags.
2. **Draft Polling**:
   - Because drafting runs asynchronously in `worker.ticket_worker`, poll `GET /tickets/{ticket_id}` (or `GET /tickets/queue/status`) until `queue_status == "completed"` (or `"failed"`).
   - *(Note: Outbound webhook callbacks from NovaDesk to the CRM on completion are not implemented in this MVP.)*
3. **Human Review & Escalation Routing**:
   - Surface `ai_draft`, `response_strategy`, `draft_origin`, `rag_evidence`, and `requires_escalation` / `escalation_reason` in your CRM agent sidebar (or use NovaDesk's Streamlit dashboard).
   - Route tickets where `requires_escalation == true` (`security_incident`, `suspected_fraud`, `critical_outage`) to specialist queues regardless of `queue_status == "completed"`.
4. **Approval vs. Actual Customer Delivery**:
   - When an agent approves (or edits and approves) the draft, call `PATCH /tickets/{ticket_id}/review` with `{"action": "approve", "response": "..."}`.
   - **Important**: `review_status == "approved"` records *agent sign-off on draft text*; **NovaDesk does not send emails, post Slack/CRM replies, or mark customer tickets resolved**. Your CRM application is responsible for transmitting `reviewed_response` through its own outbound email/chat gateway and subsequently advancing customer status via `PATCH /tickets/{ticket_id}/status`.
