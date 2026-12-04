# Architecture & Technical Design

This document details the runtime architecture, classification policies, PostgreSQL priority queue, single-worker processing lifecycle, hybrid RAG retrieval, safety-constrained generation, dashboard synchronization, and Docker topology of **NovaDesk (Smart Customer Support Ticket Triage & Auto-Responder)**.

---

## 1. System & Docker Service Topology

In containerized deployment, four services run on Docker Compose ([docker-compose.yml](file:///c:/Users/anura/Desktop/smart-ticket-triage/docker-compose.yml)), sharing a single application image (`smart-ticket-triage:latest` built from [Dockerfile](file:///c:/Users/anura/Desktop/smart-ticket-triage/Dockerfile)) for `backend`, `worker`, and `dashboard`, alongside PostgreSQL `16-alpine` and Ollama running on the host machine.

```mermaid
flowchart TB
    Client["External Client / CRM / Browser"] -->|":8000 (X-API-Key)"| Backend["FastAPI Backend (ticket_triage_backend)"]
    Client -->|":8501"| Dashboard["Streamlit Dashboard (ticket_triage_dashboard)"]
    Dashboard -->|"http://backend:8000 (X-API-Key)"| Backend

    Backend -->|"alembic upgrade head -> TCP :5432"| DB[("PostgreSQL 16 (ticket_triage_db :5433->5432)")]
    Worker["Background Worker (ticket_triage_worker)"] -->|"depends_on: backend healthy -> TCP :5432"| DB

    Backend <-->|"Read/Write Classifier Cache"| HFCache[("Volume: ticket_triage_hf_cache (/app/.cache/huggingface)")]
    Worker <-->|"Read/Write Embedder Cache"| HFCache
    Worker <-->|"Single-Writer Embedded HNSW Index"| ChromaVol[("Volume: ticket_triage_chroma_data (/app/data/chroma_db)")]
    DB <--> PGVol[("Volume: ticket_triage_postgres_data (/var/lib/postgresql/data)")]

    Worker -->|"http://host.docker.internal:11434/api/chat"| Ollama["Host Ollama Server (llama3.2:3b)"]
```

### Container Coordination & Startup Sequence
1. **`db` (`postgres:16-alpine`)**: Starts first and exposes `pg_isready` healthchecks (`postgres_data` persistent volume). Mapped to host `${DOCKER_DB_PORT:-5432}` (`5433` when host port `5432` is occupied by local development PostgreSQL).
2. **`backend`**: Waits for `db` `service_healthy`, executes `alembic upgrade head` once (preventing concurrent migration races), and launches `uvicorn main:app --host 0.0.0.0 --port 8000`. Exposes HTTP healthcheck on `GET /health`.
3. **`worker` (`python -m worker.ticket_worker`)**: Waits for both `db` and `backend` `service_healthy`, guaranteeing migrations have reached head `e8f192b0347a` before claiming rows. Runs as a single default container with exclusive runtime access to `chroma_data`.
4. **`dashboard`**: Waits for `backend` `service_healthy` and launches headless Streamlit on port `8501`, talking internally to `http://backend:8000`.

---

## 2. End-to-End Ticket Processing Sequence

```mermaid
sequenceDiagram
    participant C as Client / CRM
    participant API as FastAPI (main.py)
    participant DB as PostgreSQL (tickets)
    participant W as Worker (ticket_worker.py)
    participant HB as HeartbeatThread (15s)
    participant R as Hybrid RAG + Ollama
    participant UI as Streamlit Agent UI

    C->>API: POST /tickets/classify (email, optional Idempotency-Key)
    API->>API: validate_ticket_content() & mask_sensitive_data()
    API->>DB: Lookup idempotency_key (200 replay / 409 payload mismatch)
    API->>API: classify_ticket() (Laya + Category Policy + Urgency Policy)
    API->>DB: INSERT ticket (queue_status='queued', base_priority=10|20|30)
    API-->>C: 201 Created (ticket metadata)

    loop Non-preemptive claim loop (1s idle sleep)
        W->>DB: CTE + FOR UPDATE SKIP LOCKED (aged priority DESC, queued_at ASC)
        DB-->>W: Claimed ticket (queue_status='processing', attempts+=1, locked_by)
        activate HB
        W->>R: execute_rag_pipeline() outside DB write lock
        HB-->>DB: UPDATE locked_at=NOW() every 15s while processing
        R-->>W: Draft, strategy (standard_rag|safety_constrained|fallback), escalation
        deactivate HB
        W->>DB: Conditional UPDATE WHERE locked_by=worker_id AND attempts=claimed
    end

    UI->>API: Auto-refresh fragment (every 5s) GET /tickets & GET /tickets/queue/status
    API-->>UI: Queue counts, frozen claim-time wait, completed ai_draft
    UI->>API: PATCH /tickets/{id}/review (approve/reject) [never resolves ticket]
    UI->>API: PATCH /tickets/{id}/status (new -> open -> ... -> resolved -> closed)
```

---

## 3. Synchronous Intake, Validation, Masking & Classification

Handled synchronously in `POST /tickets/classify` ([main.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/main.py)):

### 3.1 Input Validation & Sensitive Data Masking ([sanitization.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/sanitization.py))
- **`validate_ticket_content(text, max_length=4000)`**:
  - Rejects empty/whitespace strings, inputs `> 4,000` characters, pure symbols/emojis/punctuation (zero alphanumeric characters), and arbitrary pure integers (`stripped.isdigit()`), raising HTTP `422`.
  - Preserves legitimate short queries (`"OTP"`, `"2FA"`, `"Refund"`, `"help"`, `"why?"`) and `RECOGNIZED_NUMERIC_ERROR_CODES` (`400, 401, 402, 403, 404, 405, 408, 409, 410, 413, 422, 429, 500, 501, 502, 503, 504`).
- **`mask_sensitive_data(text)`** runs prior to PostgreSQL persistence, classification, RAG retrieval, and LLM prompts:
  - 15/16-digit payment cards -> `[REDACTED_CARD]`
  - `CVV`/`CVC`/`security code` digits -> `CVV: [REDACTED_CVV]`
  - Card expiration dates -> `exp: [REDACTED_EXP]`
  - Explicit password assignments (`password/passwd/pwd is|= <secret>`) -> `<keyword> is [REDACTED_PASSWORD]`
  - US SSN format (`NNN-NN-NNNN`) -> `[REDACTED_SSN]`

### 3.2 Hybrid ML + Policy Classification ([ticket_classifier.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/ticket_classifier.py))
1. **Hugging Face Offline Cache Check (`_configure_hf_hub_environment`)**: Sets `HF_HUB_DISABLE_SYMLINKS_WARNING="1"`. If `HF_HUB_OFFLINE` is unset and `<HF_HOME>/hub/models--convaiinnovations--laya` exists locally, sets `HF_HUB_OFFLINE="1"` to eliminate remote Hub startup roundtrips while still permitting first-run downloads on an empty volume.
2. **Laya Model Router (`laya==0.4.13`, `Router()`)**: Automatically selects `convaiinnovations/laya` (English ModernBERT-large, 512 tokens) for English Latin text or `convaiinnovations/laya` (`"multilingual"` variant, mmBERT-base, 1024 tokens) for non-English text, predicting two categorical fields:
   - `category`: `billing | technical | account | other`
   - `sentiment`: `positive | neutral | negative`
3. **Deterministic Category Override ([category_policy.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/category_policy.py))**: Evaluates strict precedence over Laya's raw prediction:
   1. `is_clearly_out_of_scope(email)` ([domain_policy.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/domain_policy.py)) -> `"other"`
   2. `account_signals` (25 phrases covering account takeover, hacks, unauthorized login, lockouts, password/recovery changes) -> `"account"`
   3. `detect_critical_outage(email)` -> `"technical"`
   4. `technical_signals` (crashes, freezes, error messages, broken flows) -> `"technical"`
   5. Positive feedback signals without `specific_issue_signals` -> `"other"`
   6. Otherwise retains Laya's predicted `category`.
4. **Deterministic Urgency Engine ([urgency_policy.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/urgency_policy.py))**: Laya is **not** used for urgency; rules run in strict precedence:
   1. `detect_security_incident(email)` ([security_policy.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/security_policy.py)) -> `"high"`
   2. `detect_critical_outage(email)` ([outage_policy.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/outage_policy.py)) -> `"high"`
   3. `high_signals` (`"security breach"`, `"cannot access the system"`, `"account takeover"`) -> `"high"`
   4. `active_issue_signals` (duplicate charges, failed transactions, crashes, error codes, `"failed to"`) -> `"medium"` (checked before low signals)
   5. `routine_inquiry_signals` & invoice download inquiries -> `"low"`
   6. `low_signals` & `is_clearly_out_of_scope(email)` -> `"low"`
   7. Default fallback -> `"medium"`.
5. **Security & Outage False-Positive Guards**:
   - `security_policy.py` normalizes HTTP `401 Unauthorized` technical errors (`TECHNICAL_401_PATTERN`) so API auth errors are not flagged as breaches, and exempts purely preventive questions (e.g., *"How do I set up 2FA?"*) unless active breach indicators are present.
   - `outage_policy.py` checks `RESOLVED_OUTAGE_PATTERNS` before `CRITICAL_OUTAGE_PATTERNS` so historical/resolved incident references do not trigger `critical_outage` (and generic HTTP `500` errors without widespread outage context are not automatically treated as critical outages).

---

## 4. PostgreSQL Durable Priority Queue & Scheduling

### 4.1 Schema & Indexes ([models.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/models.py))
The `tickets` table stores 30 columns across 6 Alembic migrations (`a2dfeaec9b49` -> `521419be03b5` -> `262be8624c63` -> `c4b1897e6f30` -> `d7e8f192b034` -> `e8f192b0347a`), backed by key indexes:
- **`idx_tickets_queue_claim`**: Partial composite index on `(queue_status, next_retry_at, base_priority, queued_at)` `WHERE queue_status = 'queued'`
- **`idx_tickets_idempotency_key`**: Unique partial index on `(idempotency_key)` `WHERE idempotency_key IS NOT NULL`
- **`idx_tickets_queue_status`**: Index on `queue_status`

### 4.2 Priority Weights, Stepped Aging & FIFO Ordering ([worker/scheduler.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/worker/scheduler.py))
- **Base Priority Mapping (`URGENCY_PRIORITY_MAP`)**:
  - `high`: `30`
  - `medium`: `20`
  - `low`: `10` (also `DEFAULT_BASE_PRIORITY`)
- **Stepped Aging Formula** (defaults: `AGING_INTERVAL_SECONDS=30`, `AGING_STEP_POINTS=5`):
  $$\text{Effective Priority} = \text{base\_priority} + \left\lfloor \frac{\max(0,\; t_{\text{eval}} - t_{\text{queued}})}{\text{aging\_interval\_seconds}} \right\rfloor \times \text{aging\_step\_points}$$
- **FIFO Tie-Breaking & Atomic Claim (`CLAIM_TICKET_SQL`)**:
  ```sql
  WITH candidate AS (
      SELECT id
      FROM tickets
      WHERE queue_status = 'queued'
        AND queued_at IS NOT NULL
        AND attempts < max_attempts
        AND (next_retry_at IS NULL OR next_retry_at <= NOW())
      ORDER BY
        (base_priority + FLOOR(GREATEST(0.0, EXTRACT(EPOCH FROM (NOW() - queued_at))) / :aging_interval) * :aging_step) DESC,
        queued_at ASC,
        id ASC
      LIMIT 1
      FOR UPDATE SKIP LOCKED
  )
  UPDATE tickets
  SET queue_status = 'processing',
      processing_started_at = NOW(),
      locked_by = :worker_id,
      locked_at = NOW(),
      attempts = attempts + 1
  FROM candidate
  WHERE tickets.id = candidate.id
  RETURNING ...
  ```
  Committing right after claim releases PostgreSQL row locks immediately so long LLM calls never hold open row locks.

### 4.3 Worker Ownership, Heartbeats, Retries & Stale Lock Recovery ([worker/ticket_worker.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/worker/ticket_worker.py))
- **Non-Preemptive Single Worker**: Executes one claimed job sequentially to completion before querying the queue again (`WORKER_POLL_INTERVAL=1.0`s sleep only when idle/erroring).
- **Lease Heartbeat (`HeartbeatThread`)**: Background daemon thread updates `locked_at = NOW()` every `WORKER_HEARTBEAT_INTERVAL=15`s scoped to `(id, locked_by, attempts, queue_status='processing')`.
- **Ownership-Verified Completion (`process_claimed_ticket`)**: Updates `queue_status='completed'` only if `WHERE id == ticket_id AND locked_by == worker_id AND attempts == claimed_attempts`. If `rowcount == 0`, raises `JobOwnershipLostError` and discards results cleanly.
- **Abandoned Lease Recovery (`recover_abandoned_jobs`)**: Runs on worker startup and every `60.0`s using `WORKER_LEASE_TIMEOUT=120`s (`cutoff = now_utc - 120s`). Re-queues expired processing rows when `attempts < max_attempts`, or marks them `failed` when `attempts >= max_attempts`. *(Note: `SchedulerConfig` exposes `LOCK_TIMEOUT_SECONDS=300` as config metadata, while `TicketWorker` enforces `WORKER_LEASE_TIMEOUT=120` for stale lease recovery.)*
- **Exponential Retry Backoff**: Transient processing errors with `attempts < max_attempts` (`3`) re-queue the row with `next_retry_at = now_utc + base_retry_delay_seconds * 2^(attempts - 1)` (`5s` after attempt 1, `10s` after attempt 2 with default `WORKER_BASE_RETRY_DELAY=5`). Exhausted attempts transition to `queue_status = 'failed'`.

---

## 5. Hybrid RAG & Universal Drafting Strategies

```mermaid
flowchart TD
    Claim["Worker Claimed Ticket"] --> Esc{"evaluate_escalation(email, urgency)?"}

    Esc -->|"security_incident / suspected_fraud / critical_outage"| SafeGen["Ollama Constrained Acknowledgment (num_predict=180, timeout=60s)"]
    SafeGen --> SafeVal{"inspect_safety_constrained_draft() passes?"}
    SafeVal -->|"Yes"| OutSafeLLM["strategy='safety_constrained', draft_origin='llm', requires_escalation=True"]
    SafeVal -->|"No / Timeout / ConnectError"| OutSafeTpl["strategy='safety_constrained', draft_origin='template' (SAFETY_TEMPLATES)"]

    Esc -->|"No escalation"| AmbOrScope{"is_ambiguous_query() or is_out_of_scope_query()?"}
    AmbOrScope -->|"Yes"| OutFallScope["strategy='fallback', draft_origin='template' (ambiguous / out_of_scope)"]
    AmbOrScope -->|"No"| Hyb["HybridFAQRetriever: BM25 (top_k=5) + ChromaDB Semantic (candidate_k=10) + RRF (k=60)"]

    Hyb --> DistGate{"Any adapted chunk distance <= 0.45?"}
    DistGate -->|"No"| OutFallNoEv["strategy='fallback', draft_origin='template' (insufficient_evidence / out_of_scope)"]
    DistGate -->|"Yes"| RagGen["Ollama Grounded RAG (temperature=0.2, num_predict=256, num_ctx=2048)"]
    RagGen --> RagCheck{"Non-empty and != INSUFFICIENT_EVIDENCE?"}
    RagCheck -->|"Yes"| OutRag["strategy='standard_rag', draft_origin='llm', requires_escalation=False"]
    RagCheck -->|"No"| OutFallLLM["strategy='fallback', draft_origin='template' (insufficient_evidence)"]
```

### 5.1 Knowledge Base Ingestion & Vector Store
- **`DocumentIngestion` ([rag/ingestion.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/rag/ingestion.py))**: Parses `knowledge_base/documents/*_faq.md` (6 files, 120 FAQ sections split on `^##\s+`) into `Question: ... / Answer: ...` chunks with `{source, category, question, faq_number}` metadata.
- **`FAQEmbedder` ([rag/embeddings.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/rag/embeddings.py))**: Encodes queries and chunks with `sentence-transformers/all-MiniLM-L6-v2` (CPU, normalized embeddings), enabling `local_files_only=True` when a complete HF snapshot exists locally.
- **`FAQVectorStore` ([rag/vector_store.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/rag/vector_store.py))**: Persistent ChromaDB (`chromadb.PersistentClient`) collection `novadesk_faqs` configured with `"hnsw:space": "cosine"`.
- **Startup Empty-Collection Check**: During `TicketWorker.__init__`, if `retriever.vector_store.count() == 0`, the worker indexes all 120 parsed chunks once before entering the claim loop. If the collection is already populated (`count() > 0`), ingestion is skipped (preserving persistence across restarts, but requiring manual re-indexing if FAQ files are edited later).

### 5.2 Hybrid RRF & Distance Gate Separation
- **`HybridFAQRetriever` ([rag/hybrid_retriever.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/rag/hybrid_retriever.py))**: Runs `BM25Okapi` regex tokenization (`\b\w+\b`) alongside ChromaDB cosine search (`candidate_k=10` in runtime pipeline) and fuses rankings via Reciprocal Rank Fusion (`rrf_k=60`):
  $$\text{RRF}(d) = \sum_{r \in \{\text{semantic}, \text{bm25}\}} \frac{1}{60 + \text{rank}_r(d)}$$
- **`HybridRetrievalAdapter` ([rag/retrieval_adapter.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/rag/retrieval_adapter.py))**: Strictly isolates RRF fusion scores from cosine vector distance. Downstream evidence acceptance checks **only** semantic cosine distance `<= 0.45`; BM25-only hits lacking a distance within `candidate_k` (`distance is None`) are excluded.

### 5.3 Safety Validation & Deterministic Fallback ([services/ticket_service.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/services/ticket_service.py))
- For `safety_constrained` drafts (`security_incident`, `suspected_fraud`, `critical_outage`), `inspect_safety_constrained_draft()` rejects drafts under `40` characters or matching `FORBIDDEN_SAFETY_PATTERNS`:
  - `SAFETY_VIOLATION_PATTERNS` (12 regexes banning refund/reimbursement promises, billing conclusions, fault admissions, DIY security/password instructions, escalation contradiction).
  - `UNSUPPORTED_OPERATIONAL_CLAIM_PATTERNS` (12 regexes banning unverified claims of specialist assignment, active investigation/monitoring, team awareness, or status update channels).
- Rejected or timed-out constrained generations seamlessly fall back to curated `SAFETY_TEMPLATES` (`draft_origin="template"`) without failing or delaying the ticket.
- Any transient error in `standard_rag` retrieval/generation raises `TransientAIProcessingError` so `TicketWorker` retries with backoff; if retries exhaust (`attempts >= max_attempts`), `queue_status` becomes `failed`.

---

## 6. Independent Ticket State Model

NovaDesk separates four orthogonal operational states per ticket:

```mermaid
flowchart LR
    subgraph Q["1. Worker Queue (queue_status)"]
        Q_NQ["not_queued (historical)"] --> Q_Q["queued"]
        Q_Q --> Q_P["processing"]
        Q_P -->|"Success"| Q_C["completed"]
        Q_P -->|"Retryable Error (< max)"| Q_Q
        Q_P -->|"Exhausted"| Q_F["failed"]
    end

    subgraph R["2. Human Draft Review (review_status)"]
        R_P["pending"] -->|"PATCH /review (approve)"| R_A["approved"]
        R_P -->|"PATCH /review (reject)"| R_R["rejected"]
        R_R -->|"POST /generate-draft (reclassify & requeue)"| R_P
    end

    subgraph E["3. Specialist Escalation (requires_escalation)"]
        E_F["false"] -->|"security_incident / suspected_fraud / critical_outage"| E_T["true (sticky across regeneration)"]
    end

    subgraph S["4. Customer Lifecycle (status)"]
        S_N["new"] --> S_O["open"] --> S_IP["in_progress / waiting_customer"] --> S_RES["resolved"] --> S_CL["closed"]
    end
```

- **Queue Completion vs. Approval vs. Resolution**: A `completed` AI draft sets `queue_status="completed"` with `review_status="pending"` and `status="new"`. Approving a draft sets `review_status="approved"` and stores `reviewed_response`, while leaving `requires_escalation` and customer `status` completely unchanged.
- **Sticky Mandatory Escalation**: Reclassifying a ticket during `POST /tickets/{id}/generate-draft` updates `category`, `urgency`, and `base_priority` atomically (`critical_outage` receives `high` / `30`), while preserving `requires_escalation = prior_escalation or new_escalation`.

---

## 7. Dashboard Synchronization & Live Metrics ([dashboard/app.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/dashboard/app.py), [dashboard/queue_helpers.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/dashboard/queue_helpers.py))

- **Fragment Auto-Refresh**: Both `Live Queue & Overview` (`render_live_queue_section`) and `All Tickets` (`render_all_tickets_live_section`) use `@st.fragment(run_every=refresh_interval if auto_refresh else None)` (default `5s`, selectable `[3, 5, 10, 15, 30]`). No `@st.cache_data` or `@st.cache_resource` caches stale API results.
- **Frozen Claim-Time Metrics (`/tickets/queue/status`)**: While a ticket has `queue_status == "processing"`, `wait_time_seconds` and `effective_priority` evaluate against `claim_time = processing_started_at or locked_at`, freezing queue wait and priority while `processing_duration_seconds` counts `now_utc - claim_time` separately. Internal fields like `is_aged` are excluded from the rendered table.
- **Excluded Historical Progress**: `workflow_total = total - not_queued`; progress completion ratio computes `(completed + escalated + failed) / workflow_total` so historical `not_queued` records do not distort live processing progress.
- **Selection & Unsaved Edit Preservation**:
  - `resolve_preserved_ticket_selection()` maintains `selected_ticket_id` across background polling ticks.
  - `should_refresh_review_editor()` tracks a source fingerprint `(ai_draft, processing_completed_at)` per ticket (`review_src_{id}`). Unsaved typing in `review_input_{id}` is preserved across auto-refresh ticks until a genuinely new draft or completion timestamp arrives (or after Reject/Regenerate clears both keys).

---

## 8. Architectural Limitations & Constraints

- **Single Worker & Non-Preemptive Execution**: One background worker claims one ticket at a time; a slow CPU LLM draft cannot be preempted by a newly arrived urgent outage, and multi-worker scaling requires migrating from embedded ChromaDB to a client/server vector database.
- **No Strict Maximum Latency SLA**: Discrete aging prevents starvation, yet cannot guarantee bounded wait time under arbitrary arrival bursts.
- **Advisory Drafting Only**: Outbound email/webhook transmission is omitted by design; human approval marks readiness in PostgreSQL (`reviewed_response`) for external CRM pickup.
- **Latest Draft Only**: Regeneration overwrites `ai_draft` upon worker completion rather than retaining multi-version draft history.
- **Host Ollama & Static Index Constraints**: Container inference depends on host Ollama availability, and `novadesk_faqs` is auto-indexed only when empty at startup.
