# NovaDesk — Smart Customer Support Ticket Triage & Auto-Responder

An API-first, local-first AI engine that classifies incoming customer support tickets, scores scheduling priority using deterministic policies and queue aging, retrieves grounded FAQ knowledge using Hybrid RAG, drafts safety-checked agent responses asynchronously via a dedicated PostgreSQL-backed worker, and provides a real-time Streamlit review dashboard.

NovaDesk is built to sit behind existing CRM and helpdesk platforms (such as Zendesk, Freshdesk, Salesforce Service Cloud, or custom portals). **It prepares, prioritizes, and manages AI response drafts for human review—outbound email or ticket delivery to customers remains strictly outside this MVP and is handled by the integrating CRM after approval.**

---

## Business Problem & Solution

### Business Problem
Support organizations handling growing ticket volumes experience:
- **Delayed critical incident handling**: Severe outages, security breaches, and unauthorized charge reports wait behind routine inquiries in flat FIFO queues.
- **Unpredictable manual triage**: Repetitive categorization and policy explanations drain support agent capacity.
- **Unsafe AI auto-replies**: Unconstrained generative models can invent refund commitments, claim nonexistent active investigations, or leak ungrounded technical advice directly to customers.

### NovaDesk AI Solution
1. **Synchronous Classification & Safe Intake (`POST /tickets/classify`)**:
   - Validates payloads (length `1–4,000` characters, rejects meaningless symbols/emojis/arbitrary numbers while preserving short valid queries and recognized HTTP error codes).
   - Masks recognizable sensitive data (`[REDACTED_CARD]`, `CVV: [REDACTED_CVV]`, `exp: [REDACTED_EXP]`, `[REDACTED_PASSWORD]`, `[REDACTED_SSN]`) before persistence, classification, retrieval, or LLM calls.
   - Predicts `category` and `sentiment` locally via the `laya` model router (`convaiinnovations/laya`) combined with deterministic rule overrides (`category_policy.py`), and determines `urgency` via `urgency_policy.py` (`high`, `medium`, `low`).
   - Enqueues valid tickets atomically into PostgreSQL (`queue_status = "queued"`) with idempotent replay support (`Idempotency-Key` / `idempotency_key`).
2. **Priority Queue with Aging & Single-Worker Execution (`worker.ticket_worker`)**:
   - Claims queued jobs using PostgreSQL `FOR UPDATE SKIP LOCKED`, prioritizing `high` (`30` pts), `medium` (`20` pts), and `low` (`10` pts) tickets plus `+5` points every `30` seconds of queue wait time, with FIFO ordering (`queued_at ASC, id ASC`) on ties.
   - Processes one ticket at a time non-preemptively while renewing a heartbeat lease (`15s` interval) and supporting exponential retry backoff (`max_attempts = 3`) and abandoned-lease recovery.
3. **Universal Response Drafting & Specialist Escalation Decoupling**:
   - **Mandatory Escalation Policy (`escalation_policy.py`)**: Independently flags active security incidents (`security_incident`), payment fraud (`suspected_fraud`), and widespread service disruptions (`critical_outage`) with `requires_escalation = True`.
   - **Three Guaranteed Response Strategies**:
     - `safety_constrained`: Generates a constrained acknowledgment via Ollama (`llama3.2:3b`) checked against deterministic regex safety & honest-claim validators, automatically falling back to vetted `SAFETY_TEMPLATES` (`draft_origin = "template"`) if blocked or unavailable.
     - `standard_rag`: Combines `BM25Okapi` keyword search and ChromaDB semantic vector search (`sentence-transformers/all-MiniLM-L6-v2`) using Reciprocal Rank Fusion (`RRF k=60`), enforces a strict cosine distance gate (`<= 0.45`), and drafts a grounded answer with Ollama (`llama3.2:3b`, `temperature = 0.2`).
     - `fallback`: Returns honest template responses (`ambiguous`, `out_of_scope`, or `insufficient_evidence`) without hallucinating answers when queries are vague, outside domain scope, or lack evidence within `<= 0.45`.
4. **Human-in-the-Loop Dashboard (`dashboard/app.py`)**:
   - Streamlit agent UI with live 5-second auto-refresh fragments, separate tracking of historical `not_queued` records, frozen claim-time wait metrics for active processing jobs, independent counters for AI drafts vs. specialist escalations vs. human approvals vs. customer resolutions, and unsaved edit preservation during auto-refresh.

---

## Key Features & Technology Stack

| Layer | Technology / Library | Purpose |
| :--- | :--- | :--- |
| **API & Validation** | FastAPI `0.162.0`, Uvicorn `0.54.0`, Pydantic `2.14.1` | REST API (`X-API-Key` auth), OpenAPI docs, payload schemas |
| **Database & Migrations** | PostgreSQL `16` (`postgres:16-alpine`), SQLAlchemy `2.1.6`, `psycopg` `3.3.6`, Alembic `1.20.1` | Durable priority queue, row-level locking (`SKIP LOCKED`), 6-revision schema |
| **Classification & Policies** | `laya` `0.4.13` (`convaiinnovations/laya`), pure-Python rule modules | Local category/sentiment classification + deterministic urgency/escalation policies |
| **Hybrid Retrieval** | `chromadb` `1.5.9`, `sentence-transformers` `6.3.0` (`all-MiniLM-L6-v2`), `rank-bm25` `0.2.2` | Cosine vector index (`novadesk_faqs`, 120 chunks) + BM25 + RRF (`k=60`) |
| **LLM Response Drafting** | Ollama (`llama3.2:3b`) via `httpx` `0.28.1` | Local grounded RAG drafting & safety-constrained acknowledgments |
| **Dashboard UI** | Streamlit `1.67.0` | Live queue monitor, ticket inspection, draft review & status transitions |
| **Testing & Packaging** | `pytest` `9.1.1`, Docker, Docker Compose | Unit/integration suites & 4-service container stack |

---

## System Architecture

```mermaid
flowchart TB
    CRM["External CRM / Simulator / Agent Browser"] -->|"HTTP X-API-Key"| API["FastAPI Backend :8000"]
    CRM -->|"HTTP :8501"| UI["Streamlit Dashboard :8501"]
    UI -->|"HTTP X-API-Key"| API

    subgraph Intake["Synchronous Intake Pipeline"]
        API --> SAN["Validation & PII Masking (sanitization.py)"]
        SAN --> CLF["Laya Classifier + Policy Engines"]
        CLF --> ENQ["Idempotency Check & Priority Enqueue"]
    end

    ENQ -->|"SQLAlchemy / psycopg"| DB[("PostgreSQL :5432 / Docker :5433")]
    API -->|"Poll Status / Review / Lifecycle"| DB

    subgraph Worker["Dedicated Background Worker (python -m worker.ticket_worker)"]
        CLAIM["Atomic Claim (FOR UPDATE SKIP LOCKED + Aging)"]
        HB["Heartbeat Thread (15s) & Stale Recovery (120s)"]
        ESC["Escalation Check (security / fraud / critical_outage)"]
        RAG["Hybrid Retrieval (BM25 + ChromaDB MiniLM + RRF k=60)"]
        GATE{"Distance <= 0.45?"}
        STRAT_RAG["standard_rag (Ollama llama3.2:3b)"]
        STRAT_SAFE["safety_constrained (Ollama + Regex Validator / Template Fallback)"]
        STRAT_FALL["fallback (Ambiguous / Out-of-Scope / Insufficient Evidence Template)"]
    end

    DB <-->|"Claim / Heartbeat / Persist Draft"| CLAIM
    CLAIM --- HB
    CLAIM --> ESC
    ESC -->|"Escalation Triggered"| STRAT_SAFE
    ESC -->|"Standard Query"| RAG
    RAG --> GATE
    GATE -->|"Yes"| STRAT_RAG
    GATE -->|"No / Ambiguous / Out-of-Scope"| STRAT_FALL
    RAG <--> CHROMA[("ChromaDB Persistent Store (novadesk_faqs)")]
    STRAT_RAG <-->|"http://host.docker.internal:11434"| OLLAMA["Host Ollama (llama3.2:3b)"]
    STRAT_SAFE <-->|"http://host.docker.internal:11434"| OLLAMA
```

---

## Ticket Processing Workflow

1. **Ticket Submission (`POST /tickets/classify`)**: Validates input, masks credentials/cards/SSNs, classifies `category`, `urgency`, and `sentiment`, assigns `base_priority` (`high=30`, `medium=20`, `low=10`), and writes the ticket to PostgreSQL with `queue_status="queued"`, `review_status="pending"`, and `status="new"`.
2. **Background Claiming (`worker/ticket_worker.py`)**: A single non-preemptive worker polls PostgreSQL and claims the highest-priority eligible row (`base_priority + floor(wait_seconds / 30) * 5`, broken by `queued_at ASC, id ASC`) via `FOR UPDATE SKIP LOCKED`, incrementing `attempts` and recording `locked_by`/`locked_at`.
3. **Draft Preparation & Escalation Tagging (`services/ticket_service.py`)**:
   - Runs outside long database write locks while `HeartbeatThread` refreshes `locked_at`.
   - Evaluates mandatory escalation (`security_incident`, `suspected_fraud`, `critical_outage`) separately from urgency, prepares a response under `safety_constrained`, `standard_rag`, or `fallback`, and atomically commits the completed draft (`queue_status="completed"`) only if lock ownership still matches.
4. **Human Agent Review & Resolution Lifecycle**:
   - **Review (`PATCH /tickets/{id}/review`)**: Agents inspect drafts and FAQ evidence on the **All Tickets** page, then `approve` (optionally edited) or `reject` the draft. Approving updates `review_status="approved"` and saves `reviewed_response`; it **never** sends customer emails, clears `requires_escalation`, or auto-resolves the ticket.
   - **Regeneration (`POST /tickets/{id}/generate-draft`)**: Re-evaluates classification, urgency, and escalation rules on the stored message before requeuing (`not_queued`, `failed`, or `rejected` tickets), preserving `ai_draft` until replacement succeeds and keeping existing mandatory escalation flags intact.
   - **Customer Ticket Status (`PATCH /tickets/{id}/status`)**: Independently manages ticket resolution (`new` -> `open` -> `in_progress` / `waiting_customer` -> `resolved` -> `closed`).

---

## Repository Structure

```text
smart-ticket-triage/
├── main.py                        # FastAPI app, X-API-Key auth, REST endpoints
├── models.py                      # SQLAlchemy 2.0 Ticket ORM model, constraints, partial indexes
├── database.py                    # PostgreSQL SQLAlchemy engine & session dependency
├── sanitization.py                # Input validation (<=4000 chars) & regex PII/credential masking
├── ticket_classifier.py           # Laya classifier integration + HF offline cache detection
├── category_policy.py             # Deterministic category override policies
├── urgency_policy.py              # Deterministic urgency scoring rules
├── security_policy.py             # Active security incident & suspected fraud rules + guards
├── outage_policy.py               # Contextual critical outage detection + resolved-outage guard
├── domain_policy.py               # Product context & out-of-scope query detection
├── escalation_policy.py           # Mandatory escalation policy (security, fraud, critical_outage)
├── services/
│   └── ticket_service.py          # Universal drafting pipeline, safety validators, ownership persistence
├── worker/
│   ├── scheduler.py               # Priority weights, stepped aging, FOR UPDATE SKIP LOCKED SQL
│   └── ticket_worker.py           # Background claim loop, heartbeat thread, stale lock recovery, retries
├── rag/
│   ├── embeddings.py              # all-MiniLM-L6-v2 embedder with local HF cache detection
│   ├── ingestion.py               # Markdown FAQ parser (120 chunks across 6 files)
│   ├── vector_store.py            # Persistent ChromaDB cosine collection ("novadesk_faqs")
│   ├── retriever.py               # Semantic FAQRetriever + explicit ChromaDB indexing
│   ├── hybrid_retriever.py        # BM25Okapi + semantic search + Reciprocal Rank Fusion (k=60)
│   ├── retrieval_adapter.py       # Semantic cosine distance filter (max_distance <= 0.45)
│   └── response_generator.py      # Ollama llama3.2:3b standard RAG & safety-constrained prompts
├── dashboard/
│   ├── app.py                     # Streamlit 3-page dashboard with auto-refresh fragments
│   └── queue_helpers.py           # Queue sorting, frozen wait formatting, progress & sync helpers
├── knowledge_base/documents/      # 6 domain FAQ markdown files (120 FAQs total)
├── migrations/                    # Alembic config and 6 versioned schema migrations
├── evaluation/                    # Retrieval, threshold, rerank, and Laya evaluation scripts & datasets
├── scripts/                       # Streaming simulator & controlled aging experiment scripts
├── tests/                         # 23 pytest unit & integration test suites
├── docs/                          # Detailed Architecture, API, Evaluation, and Deployment docs
├── Dockerfile                     # Shared Python 3.12-slim container image
├── docker-compose.yml             # 4-service stack (db, backend, worker, dashboard)
├── .env.example                   # Environment variable template
└── requirements.txt               # Pinned runtime & test dependencies
```

---

## Quick Start: Local Execution (Windows PowerShell)

For full setup, PostgreSQL setup, and troubleshooting, see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

1. **Prerequisites**: Python `3.12.x`, local PostgreSQL `16+`, and Ollama with `llama3.2:3b` pulled (`ollama pull llama3.2:3b`).
2. **Environment & dependencies**:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   Copy-Item .env.example .env
   ```
   Edit `.env` with your PostgreSQL credentials and set `API_KEY` (leave `API_KEY` empty only for unauthenticated local development).
3. **Migrate database & run services (3 separate terminals)**:
   ```powershell
   alembic upgrade head
   ```
   - **Terminal 1 — FastAPI Backend**:
     ```powershell
     uvicorn main:app --host 127.0.0.1 --port 8000
     ```
   - **Terminal 2 — Background Ticket Worker** *(automatically indexes `knowledge_base/documents` into ChromaDB on first startup if empty)*:
     ```powershell
     python -m worker.ticket_worker
     ```
   - **Terminal 3 — Streamlit Dashboard**:
     ```powershell
     streamlit run dashboard/app.py --server.port 8501
     ```

---

## Quick Start: Docker Compose Deployment

Docker Compose runs four services sharing one built application image (`smart-ticket-triage:latest`): `db`, `backend`, a single `worker` (`python -m worker.ticket_worker`), and `dashboard`, connecting to Ollama on the host at `http://host.docker.internal:11434`.

If port `5432` is already used by a local PostgreSQL instance on Windows, set `DOCKER_DB_PORT=5433`:

```powershell
$env:DOCKER_DB_PORT = "5433"
docker compose config --quiet
docker compose build
docker compose up -d
```

- **FastAPI Docs**: `http://127.0.0.1:8000/docs`
- **Health Check**: `http://127.0.0.1:8000/health`
- **Streamlit Dashboard**: `http://127.0.0.1:8501`
- **Docker PostgreSQL**: `localhost:5433` (internal container hostname `db:5432`)

> **Data Safety Warning**: Never run `docker compose down -v` in environments where database records, ChromaDB vectors, or cached Hugging Face models should be preserved. Use `docker compose stop` and `docker compose start` instead. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Environment Variable Configuration

Key variables defined in [`.env.example`](.env.example) and [docker-compose.yml](docker-compose.yml):

| Variable | Local Default | Docker Default / Override | Description |
| :--- | :--- | :--- | :--- |
| `DB_HOST` / `DB_PORT` | `localhost` / `5432` | `db` / `5432` | PostgreSQL connection host & port used by app/alembic |
| `DOCKER_DB_PORT` | `5432` | `${DOCKER_DB_PORT:-5432}` | Host port mapped to container PostgreSQL (use `5433` if local PG uses `5432`) |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` | `smart_ticket_db`, `ticket_app_user`, `smartticket` | Same (via `.env`) | PostgreSQL database name and credentials |
| `API_KEY` | `""` (empty = auth disabled) | `${API_KEY:-}` | Secret expected in `X-API-Key` header (`backend` & `dashboard`) |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | `http://host.docker.internal:11434` | Ollama API base URL |
| `OLLAMA_MODEL` | `llama3.2:3b` | `llama3.2:3b` | Ollama model used for generation |
| `API_URL` | `http://localhost:8000` | `http://backend:8000` | Backend base URL used by Streamlit & scripts |
| `AGING_INTERVAL_SECONDS` / `AGING_STEP_POINTS` | `30` / `5` | `30` / `5` | Priority aging interval and increment |
| `DEFAULT_MAX_ATTEMPTS` / `LOCK_TIMEOUT_SECONDS` | `3` / `300` | `3` / `300` | Max worker retries & `SchedulerConfig` lock timeout setting |
| `WORKER_POLL_INTERVAL` / `WORKER_LEASE_TIMEOUT` | `1.0` / `120` | `1.0` / `120` | Empty-queue sleep (sec) & stale-lock recovery cutoff (sec) |
| `WORKER_HEARTBEAT_INTERVAL` / `WORKER_BASE_RETRY_DELAY` | `15` / `5` | `15` / `5` | Lease renewal period (sec) & retry backoff base delay (sec) |

---

## API Endpoint Summary & Authentication

All `/tickets*` routes enforce constant-time `X-API-Key` validation when `API_KEY` is configured (`401 Unauthorized` if missing or invalid). `GET /health` is public. Full schemas and examples are documented in [docs/API_REFERENCE.md](docs/API_REFERENCE.md).

| Method & Path | Auth | Description |
| :--- | :--- | :--- |
| `GET /health` | Public | Container/service liveness probe (`200 OK`) |
| `POST /tickets/classify` | `X-API-Key` | Validate, mask PII, classify, assign priority, and enqueue ticket (`201` new / `200` idempotent replay / `409` key mismatch) |
| `GET /tickets` | `X-API-Key` | Paginated ticket listing (`limit` 1–100, `offset >= 0`) ordered newest-first |
| `GET /tickets/queue/status` | `X-API-Key` | Queue summary counters, scheduler config, and up to 50 active items with frozen claim-time wait metrics |
| `GET /tickets/{ticket_id}` | `X-API-Key` | Full 30-field ticket record including `ai_draft`, `rag_evidence`, strategy, escalation, and queue metadata |
| `POST /tickets/{ticket_id}/generate-draft` | `X-API-Key` | Re-evaluates policies & requeues eligible `not_queued`, `failed`, or `rejected` tickets for background drafting |
| `PATCH /tickets/{ticket_id}/review` | `X-API-Key` | Submit human review (`approve` with optional edited text, or `reject`) without changing ticket resolution status |
| `PATCH /tickets/{ticket_id}/status` | `X-API-Key` | Validate and apply customer ticket status transitions (`new` -> `open` -> ... -> `resolved` -> `closed`) |

---

## Ticket Streaming Simulator

Use [scripts/ticket_streaming_simulator.py](scripts/ticket_streaming_simulator.py) to test end-to-end intake, priority scheduling, and queue metrics against a running backend and worker using `20` built-in synthetic tickets (it submits solely via `POST /tickets/classify` with `Idempotency-Key` headers):

```powershell
# Burst mode (concurrent intake)
python scripts/ticket_streaming_simulator.py --mode burst --count 20 --concurrency 5 --timeout 180.0

# Continuous arrival stream mode
python scripts/ticket_streaming_simulator.py --mode stream --count 10 --interval 1.5 --timeout 120.0

# Built-in short aging demonstration
python scripts/ticket_streaming_simulator.py --mode aging --timeout 120.0

# Controlled low-to-high priority aging verification (pauses 121s before high-urgency arrival)
python scripts/verify_low_to_high_aging.py
```

*(Note: Simulator runs insert synthetic tickets into the active database configured by `API_URL`.)*

---

## Testing & Evaluation Summary

Full methodology, historical vs. targeted regression distinctions, and caveats are documented in [docs/EVALUATION.md](docs/EVALUATION.md).

- **Hybrid Retrieval Benchmark** (`evaluation/datasets/retrieval_eval.json`, `78` queries: `60` answerable + `18` unanswerable, `K=3`, distance threshold `<= 0.45`):
  - Semantic Search (`all-MiniLM-L6-v2`): `93.33%` Hit@1, `98.33%` Hit@3, `58.70%` accepted evidence precision (`54/92`), `55.6%` (`10/18`) unanswerable rejection.
  - Hybrid Search (`BM25 + Semantic`, `RRF k=60`): `68.33%` Hit@1, `93.33%` Hit@3, **`60.00%`** accepted evidence precision (`51/85`), **`61.1%` (`11/18`)** unanswerable rejection.
- **Automated Regression Suites**:
  - Latest full-suite run on record (Phase 4.2): `254 passed, 0 failed, 0 skipped`.
  - Phase 4.4 affected regression suites: `35 passed, 0 failed, 0 skipped` (`test_phase44_dashboard_sync.py`, `test_simulator_and_dashboard.py`, `test_phase43_corrections.py`, `test_phase41c_corrections.py`).
- **Final Containerized Verification (Phase 5.2)**:
  - All `4` Docker services healthy (`alembic` head `e8f192b0347a`), ChromaDB `novadesk_faqs` populated with `120` chunks, `2` HF models cached in `ticket_triage_hf_cache`.
  - All `3` representative synthetic verification tickets (`standard_rag`, `safety_constrained` critical outage, and out-of-scope `fallback`) completed automatically; approving the critical outage response preserved `requires_escalation=True` and `status="new"`.
  - Cold first classification request (`134.3s` including model download) improved to `1.6s–1.9s` on subsequent cached requests; controlled `stop`/`start` restart preserved all `5` Docker DB records, `21` local DB records, `120` ChromaDB vectors, and cached models (`worker` warm startup `< 1s`).

---

## Known Limitations & Future Improvements

- **Single-Worker Non-Preemptive Architecture**: One worker processes one ticket to completion before claiming the next. A long-running CPU LLM call cannot be preempted by a newly arrived high-urgency ticket, and horizontal scaling across multiple workers would encounter concurrent embedded ChromaDB writes unless replaced by a client/server vector service.
- **Aging Fairness Without Hard SLA Bounds**: Discrete stepped aging (`+5` points every `30s`) prevents indefinite starvation, but does not enforce a strict maximum waiting-time guarantee.
- **Draft Preparation Only (No Customer Delivery)**: Human approval sets `review_status = "approved"` and stores `reviewed_response`; actual outbound email/webhook delivery must be implemented by an integrating CRM.
- **Host-Based Ollama Dependency**: Containerized deployment relies on Ollama running on the host (`host.docker.internal:11434`) with `llama3.2:3b`.
- **Imperative AI & Retrieval Accuracy**: Cosine distance filtering (`<= 0.45`) reduces but does not eliminate false-positive retrieval (`7/18` unanswerable queries still accepted chunks in the `78`-query benchmark), and small local LLMs can generate imperfect wording—requiring human agent review before use.
- **Regex Masking Scope**: Regex redaction in `sanitization.py` targets recognizable card numbers, CVVs, expiration dates, explicit passwords, and SSNs; it is not an enterprise PII/DLP engine (e.g., Presidio) and does not guarantee regulatory compliance on free-form PII.
- **Latest Draft Storage Only**: `ai_draft` overwrites any previous draft upon successful worker regeneration (`reviewed_response` holds the latest approved text); full multi-version draft history is not retained.
- **Static Knowledge Base Sync**: Automatic ingestion into ChromaDB occurs only when `novadesk_faqs` is empty (`count() == 0`). Subsequent edits to Markdown FAQ files require explicit re-indexing (`FAQRetriever().index_documents()`).
- **Production Hardening Needed**: Production deployment requires reverse-proxy TLS, HTTP body-size limits, rate limiting, strong secrets management, log/audit governance, and multi-worker scaling adjustments. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Detailed Documentation

- [Architecture & Pipeline Internals](docs/ARCHITECTURE.md)
- [REST API Reference & CRM Integration](docs/API_REFERENCE.md)
- [Evaluation, Benchmarks & Verification Ledger](docs/EVALUATION.md)
- [Local & Docker Deployment Guide](docs/DEPLOYMENT.md)
