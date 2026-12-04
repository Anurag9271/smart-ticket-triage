# Deployment & Operations Guide

Operational guide for running **NovaDesk (Smart Customer Support Ticket Triage & Auto-Responder)** locally on Windows PowerShell or via Docker Compose.

---

## 1. Prerequisites

- **OS Tested**: Windows 10/11 (PowerShell) or Linux/macOS
- **Python**: `3.12.x` (required for local execution; Docker uses `python:3.12-slim`)
- **PostgreSQL**: `16+` (for local execution; Docker runs `postgres:16-alpine`)
- **Ollama**: Installed on the host machine with `llama3.2:3b` pulled
- **Docker**: Docker Desktop (`Docker Compose v2`) for containerized execution

---

## 2. Ollama Setup (Required for Both Local & Docker)

NovaDesk runs LLM generation locally against an Ollama server (`llama3.2:3b`) rather than shipping an Ollama container:

```powershell
# Verify Ollama service and pull the default model
ollama pull llama3.2:3b
ollama list
```

- **Local Mode**: Backend/worker connect to `OLLAMA_BASE_URL=http://localhost:11434`.
- **Docker Mode**: Containers connect to host Ollama via `OLLAMA_BASE_URL=http://host.docker.internal:11434` (`extra_hosts: host.docker.internal:host-gateway` in [docker-compose.yml](file:///c:/Users/anura/Desktop/smart-ticket-triage/docker-compose.yml)). Ensure Ollama on Windows is running and listening cleanly before starting containers.

---

## 3. Environment & API Key Configuration

1. Create `.env` from [`.env.example`](file:///c:/Users/anura/Desktop/smart-ticket-triage/.env.example):
   ```powershell
   Copy-Item .env.example .env
   ```
2. Configure database credentials and generate a strong secret `API_KEY` (without committing `.env` to Git):
   ```powershell
   # Generate a cryptographically random 32-byte URL-safe API key in PowerShell (do not paste real keys into VCS)
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   Set `API_KEY=<generated-secret>` inside `.env`.

### Environment Variable Reference

| Variable | Description | Default / Container Override |
| :--- | :--- | :--- |
| `DB_HOST`, `DB_PORT` | PostgreSQL host & port | Local: `localhost` / `5432`; Docker override: `db` / `5432` |
| `DOCKER_DB_PORT` | Host port mapped to container PostgreSQL | `${DOCKER_DB_PORT:-5432}` (set `5433` when local PG uses `5432`) |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` | PostgreSQL database & user | Must match target database (`smart_ticket_db` / `ticket_app_user`) |
| `API_KEY` | Secret checked via `X-API-Key` | Must match across `backend`, `dashboard`, and API clients; empty disables auth in local dev only |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | Ollama endpoint & model | Docker: `http://host.docker.internal:11434`, `llama3.2:3b` |
| `API_URL` | API target for Streamlit & scripts | Docker override: `http://backend:8000` |
| `HF_HOME` | Hugging Face model cache directory | Docker: `/app/.cache/huggingface` |
| `AGING_INTERVAL_SECONDS` | Wait seconds per priority step | `30` |
| `AGING_STEP_POINTS` | Priority increment per aging interval | `5` |
| `DEFAULT_MAX_ATTEMPTS` | Maximum processing retries per ticket | `3` |
| `LOCK_TIMEOUT_SECONDS` | `SchedulerConfig` lock timeout config field | `300` |
| `WORKER_POLL_INTERVAL` | Idle queue sleep duration (sec) | `1.0` |
| `WORKER_LEASE_TIMEOUT` | Stale processing lease recovery threshold (sec) | `120` |
| `WORKER_HEARTBEAT_INTERVAL` | Worker lock renewal interval (sec) | `15` |
| `WORKER_BASE_RETRY_DELAY` | Exponential backoff base delay (`base * 2^(attempts-1)`) | `5` |

> **Important Security Note**: Never print `.env` contents or `API_KEY` values into logs, terminals, or documentation.

---

## 4. Local Setup & Execution (Windows PowerShell)

### 4.1 Virtual Environment & Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 4.2 PostgreSQL & Alembic Migrations
Ensure your local PostgreSQL `16+` service is running on `localhost:5432` with the database and role defined in `.env`, then apply all 6 Alembic revisions (`a2dfeaec9b49` -> `521419be03b5` -> `262be8624c63` -> `c4b1897e6f30` -> `d7e8f192b034` -> `e8f192b0347a`):

```powershell
alembic upgrade head
alembic current
# Expected output includes: e8f192b0347a (head)
```

*(Note: [database.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/database.py) reads `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `DB_PASSWORD` at import time and raises `RuntimeError` if any are empty.)*

### 4.3 Run Local Processes (Three Separate Terminals)
Ensure local processes do **not** run simultaneously with Docker containers bound to ports `8000` or `8501`.

1. **Terminal 1 — FastAPI Backend**:
   ```powershell
   .\.venv\Scripts\Activate.ps1
   uvicorn main:app --host 127.0.0.1 --port 8000
   ```
2. **Terminal 2 — Dedicated Background Worker (Single Instance)**:
   ```powershell
   .\.venv\Scripts\Activate.ps1
   python -m worker.ticket_worker
   ```
   *(On startup, if the `novadesk_faqs` ChromaDB collection in `data/chroma_db` is empty, `TicketWorker` automatically ingests and indexes all 120 FAQ chunks from `knowledge_base/documents/` before entering the claim loop.)*
3. **Terminal 3 — Streamlit Dashboard**:
   ```powershell
   .\.venv\Scripts\Activate.ps1
   streamlit run dashboard/app.py --server.port 8501
   ```

---

## 5. Docker Compose Deployment

### 5.1 Port Isolation (`DOCKER_DB_PORT=5433`)
When running Docker alongside a local Windows PostgreSQL service (which binds `5432`), always expose Docker PostgreSQL on port `5433` so local and containerized databases stay isolated and conflict-free:

```powershell
$env:DOCKER_DB_PORT = "5433"
```

### 5.2 Validate, Build & Launch
```powershell
$env:DOCKER_DB_PORT = "5433"
docker compose config --quiet
docker compose build
docker compose up -d
```

What happens on startup:
1. `ticket_triage_db` starts with persistent volume `ticket_triage_postgres_data`.
2. `ticket_triage_backend` runs `alembic upgrade head` once, then starts Uvicorn and passes `GET /health`.
3. `ticket_triage_worker` starts only after `db` and `backend` report `healthy` (preventing concurrent migrations or premature claiming), mounts `ticket_triage_chroma_data` (`/app/data/chroma_db`) and `ticket_triage_hf_cache` (`/app/.cache/huggingface`), indexes `novadesk_faqs` if empty, and logs `Priority background worker started. Entering claim loop...`.
4. `ticket_triage_dashboard` starts once `backend` is healthy on `http://127.0.0.1:8501`.

### 5.3 Verify Health & Logs
```powershell
docker compose ps
docker compose logs worker --tail 40
docker compose exec -T backend alembic current
```

### 5.4 Controlled Stop & Start (Preserving Data)
Always keep `$env:DOCKER_DB_PORT = "5433"` set when managing containers:

```powershell
# Safe stop (keeps containers & all persistent volumes intact)
docker compose stop

# Safe start (reuses DB records, ChromaDB vectors, and cached HF models)
$env:DOCKER_DB_PORT = "5433"
docker compose start
```

> **CRITICAL — Volume Preservation**: **Never** run `docker compose down -v` unless you intentionally want to wipe `ticket_triage_postgres_data`, `ticket_triage_chroma_data`, and `ticket_triage_hf_cache`.

---

## 6. Persistent Volumes & Cold-Start Behavior

### 6.1 Persistent Docker Volumes
- **`ticket_triage_postgres_data`** (`/var/lib/postgresql/data` on `db`): Persists all tickets, queue metadata, idempotency keys, and human review decisions.
- **`ticket_triage_chroma_data`** (`/app/data/chroma_db` on `worker`): Persists the `novadesk_faqs` HNSW cosine vector index (`120` chunks). Mounted exclusively on `worker` so only one process writes to embedded ChromaDB.
- **`ticket_triage_hf_cache`** (`/app/.cache/huggingface` on `backend` and `worker`): Shares downloaded Hugging Face models (`convaiinnovations/laya` used by `backend` and `sentence-transformers/all-MiniLM-L6-v2` used by `worker`).

### 6.2 Model Cold-Start Considerations
- **Dynamic Cache Detection**: Both [ticket_classifier.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/ticket_classifier.py) and [rag/embeddings.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/rag/embeddings.py) inspect `/app/.cache/huggingface/hub` dynamically. When cached model directories are missing on a fresh volume, downloads proceed automatically over HTTPS; once present, offline local loading (`HF_HUB_OFFLINE=1` / `local_files_only=True`) avoids hub network stalls.
- **Measured First-Run Impact**: In Phase 5.2 verification on a fresh HF cache volume, initial worker startup downloaded `all-MiniLM-L6-v2`, and the first cold `POST /tickets/classify` request took `134.3s` while `backend` downloaded `convaiinnovations/laya`; subsequent requests ran in `1.6s–1.9s`. On restart (`docker compose stop` / `start`), `worker` restarted from cache in `< 1s`.

### 6.3 Updating the Knowledge Base
Automatic FAQ indexing runs **only when the ChromaDB collection is empty** (`count() == 0`). Editing files under `knowledge_base/documents/` afterward will not automatically re-index existing chunks. To ingest updated FAQs explicitly:
```powershell
# Local or inside worker container (ensure worker loop is stopped before modifying embedded ChromaDB)
python -c "from rag.retriever import FAQRetriever; FAQRetriever().index_documents()"
```

---

## 7. Troubleshooting

| Symptom | Likely Cause | Resolution |
| :--- | :--- | :--- |
| **`5432` port conflict on `docker compose up`** | Local Windows PostgreSQL is bound to port `5432` | Export `$env:DOCKER_DB_PORT = "5433"` before `docker compose up -d` / `start` |
| **HTTP `401 Unauthorized` in Dashboard or API** | `API_KEY` mismatch or empty key sent against configured backend | Ensure `.env` has matching `API_KEY`, recreate `backend` & `dashboard`, and include `X-API-Key` header |
| **Worker logs connection errors to `localhost:11434`** | Container using `localhost` instead of host bridge, or host Ollama stopped | Confirm Ollama is running on host and `OLLAMA_BASE_URL=http://host.docker.internal:11434` inside containers |
| **Tickets stay `queued` in Docker or local mode** | `worker` container/process not running or `alembic` incomplete | Check `docker compose ps` and `docker compose logs worker`; verify exactly 1 worker is running |
| **First `/tickets/classify` call times out (`> 120s`)** | Cold HF download of `convaiinnovations/laya` into empty `hf_cache` | Increase client timeout (`>= 180s`–`300s`) for the very first call; wait for cache population |
| **Crash leaves ticket stuck in `processing`** | Worker died mid-job | Wait `WORKER_LEASE_TIMEOUT` (`120s`) for `recover_abandoned_jobs()` watchdog to re-queue automatically |
| **Dashboard fails to update after rejecting draft** | Old Streamlit version or cached browser tab | Hard-reload browser tab (`Ctrl+F5`) and verify `🔄 Auto-refresh live data` is enabled in sidebar |

---

## 8. Data Preservation & Backup Notes

- Existing repository backups live in `data/backups/` (`tickets_backup_20261201_1318.json` and `.sql` — excluded from Docker builds via [`.dockerignore`](file:///c:/Users/anura/Desktop/smart-ticket-triage/.dockerignore)).
- Always distinguish which PostgreSQL database you are inspecting:
  - Local development DB (`localhost:5432`)
  - Containerized Docker DB (`localhost:5433` when `DOCKER_DB_PORT=5433`)
- Before resetting or migrating schemas in non-demo environments, back up PostgreSQL with `pg_dump`.

---

## 9. Production Deployment Considerations

NovaDesk is delivered as an MVP demonstration package. Moving into enterprise production requires the following infrastructure and operational hardening:

1. **Network Security, Body Limits & Rate Limiting**: Deploy FastAPI and Streamlit behind a TLS-terminating reverse proxy / API gateway enforcing strict HTTP body limits (e.g., Nginx `client_max_body_size 1m`), per-client rate limiting, and IP allowlisting.
2. **Authentication & Secrets**: Replace static shared `API_KEY` env vars with a secrets manager (Vault, AWS/GCP/Azure Secrets), key rotation, and agent identity authentication (`SSO` / `OAuth2` / RBAC) in front of the Streamlit review console.
3. **Worker & Vector Store Scalability**: Because embedded ChromaDB (`PersistentClient`) does not safely support concurrent multi-process writes and CPU Ollama inference processes one ticket at a time non-preemptively (~`15–25s` per draft), horizontal scaling requires GPU-backed inference and migrating from embedded ChromaDB to a networked vector database (e.g., Chroma client/server mode or `pgvector`), along with tuning `WORKER_LEASE_TIMEOUT` and `LOCK_TIMEOUT_SECONDS`.
4. **Enterprise PII & Compliance**: Replace or supplement regex redaction in `sanitization.py` with dedicated DLP / NER PII engines (e.g., Microsoft Presidio) if operating under GDPR, PCI-DSS, or HIPAA obligations.
5. **Human-in-the-Loop & Delivery Separation**: Keep `review_status == "approved"` gated behind trained agents, route `requires_escalation == true` tickets to senior responders, and implement reliable CRM delivery + audit logging downstream of `reviewed_response`.
6. **Draft Versioning & KB Sync**: Add an audit table for historical draft iterations if full revision history is required, and automate ChromaDB re-indexing pipelines whenever FAQ markdown documents change.
