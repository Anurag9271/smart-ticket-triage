# Final Project Demonstration Guide (NovaDesk MVP)

Practical live-review walkthrough for **NovaDesk — Smart Customer Support Ticket Triage & Auto-Responder** running on the verified 4-service Docker Compose stack.

> **Database Record Notice**: Every valid ticket submitted via the Streamlit **Submit Ticket** tab, Swagger UI `POST /tickets/classify`, simulator commands, or aging scripts creates **permanent synthetic rows** in the active Docker PostgreSQL database (`localhost:5433`). Meaningless/invalid inputs rejected with HTTP `422` create **zero** database records.

---

## 1. Pre-Demonstration Checklist

Verify every prerequisite before starting the live presentation (~2–3 minutes):

### 1.1 Host Services & Environment
1. **Docker Desktop**: Confirm Docker Engine is running.
2. **Host Ollama**: Confirm Ollama is running and `llama3.2:3b` is available locally:
   ```powershell
   ollama list
   Invoke-RestMethod http://127.0.0.1:11434/api/tags | Select-Object -ExpandProperty models | Select-Object name
   ```
3. **No Local App Port Conflicts**: Confirm local Python `uvicorn`, `streamlit`, and `worker.ticket_worker` processes are stopped so ports `8000` and `8501` belong exclusively to Docker (keeping local Windows PostgreSQL on `5432` untouched if installed).
4. **Port Isolation & API Key**: Confirm `.env` has a non-empty `API_KEY` (never print or share the secret on screen) and set `DOCKER_DB_PORT=5433` in your demo terminal:
   ```powershell
   $env:DOCKER_DB_PORT = "5433"
   .\.venv\Scripts\python.exe -c "from dotenv import dotenv_values; k = dotenv_values('.env').get('API_KEY', ''); print('API_KEY_CONFIGURED:', bool(k.strip()))"
   ```

### 1.2 Container Health, Migrations, ChromaDB & Model Cache
```powershell
docker compose ps
docker compose exec -T backend alembic current
docker compose logs worker --tail 25
```
Confirm before presenting:
- All **4 containers** report `Up` / `healthy`: `ticket_triage_db` (`:5433->5432`), `ticket_triage_backend` (`:8000`), `ticket_triage_worker` (single instance), `ticket_triage_dashboard` (`:8501`).
- Alembic head is **`e8f192b0347a (head)`**.
- Worker logs end with `"Components initialized successfully."` and `"Priority background worker started. Entering claim loop..."`.
- Check HTTP endpoints without exposing keys:
  ```powershell
  Invoke-RestMethod http://127.0.0.1:8000/health
  Invoke-RestMethod http://127.0.0.1:8501/_stcore/health
  ```
- **Cold-Start Check**: On an empty Hugging Face cache volume, the first `/tickets/classify` call took `134.3s` to download `convaiinnovations/laya`, whereas cached calls run in `1.6s–1.9s`. If the stack was freshly wiped, submit one warm-up ticket before the audience arrives.

---

## 2. Project Introduction (Talking Points)

- **Business Problem**: Customer support teams struggle with flat FIFO ticket queues where critical production outages and account takeovers sit behind routine billing questions, manual triage drains agent time, and unguarded generative AI risks promising unauthorized refunds or hallucinating nonexistent fixes.
- **Proposed AI Solution (NovaDesk)**: An API-first, local-first triage and response-preparation engine combining fast ML classification (`laya`) with deterministic safety/urgency policies, a durable PostgreSQL priority queue with discrete aging, Hybrid RAG retrieval (`BM25 + MiniLM + RRF`) over `120` curated FAQ chunks, local LLM drafting (`Ollama llama3.2:3b`), and a real-time Streamlit agent review UI.
- **Intended CRM Integration Use Case**: NovaDesk operates as an intelligent microservice behind Zendesk, Freshdesk, Salesforce Service Cloud, or custom helpdesks. **Response preparation is automated, but actual customer response delivery is not implemented**—every draft stops at human agent review (`review_status = "approved"`) so the integrating CRM decides when and how to dispatch `reviewed_response`.

---

## 3. Step-by-Step System Architecture Walkthrough

Use this 5-step narrative when walking reviewers through [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md):

1. **Synchronous Intake (`POST /tickets/classify` in `main.py`)**:
   - Validates length (`1–4,000` chars) and blocks symbol/emoji/arbitrary-integer spam (`HTTP 422`) via `sanitization.py` while preserving short valid tokens (`"OTP"`, `"404"`, `"503"`).
   - Redacts card numbers, CVVs, expirations, passwords, and SSNs before DB insertion or model calls.
   - **Laya predicts `category` and `sentiment`; deterministic policies (`category_policy.py`, `urgency_policy.py`) compute overrides and final `urgency`** (`high`, `medium`, `low`).
   - Enforces optional `Idempotency-Key` deduplication and writes the ticket to PostgreSQL with `queue_status="queued"` and `base_priority` (`high=30`, `medium=20`, `low=10`).
2. **PostgreSQL Durable Queue & Atomic Claiming (`worker/scheduler.py`)**:
   - Single dedicated background worker (`python -m worker.ticket_worker`) executes **non-preemptively** (claims one ticket and finishes it before polling again).
   - Claims via `FOR UPDATE SKIP LOCKED` ordered by `effective_priority DESC` (`base_priority + floor(wait_seconds / 30) * 5`), tie-broken deterministically by FIFO (`queued_at ASC, id ASC`).
   - Maintains a `15s` lease heartbeat (`HeartbeatThread`), recovers stale leases after `120s`, and retries transient failures up to `3` times with exponential backoff (`5s`, `10s`).
3. **Escalation Decoupling & Universal Drafting (`services/ticket_service.py`)**:
   - `escalation_policy.py` flags `security_incident`, `suspected_fraud`, and `critical_outage` independently of urgency/queue status (`requires_escalation=True`).
   - Every valid ticket receives an appropriate draft across three strategies: `safety_constrained` (LLM constrained acknowledgment validated by 24 regex rules with deterministic `SAFETY_TEMPLATES` fallback), `standard_rag` (`BM25Okapi` + ChromaDB cosine search fused via `RRF k=60`, filtered at semantic distance `<= 0.45`, drafted by `llama3.2:3b`), or `fallback` (`ambiguous`, `out_of_scope`, or `insufficient_evidence` templates).
4. **Human-in-the-Loop Dashboard (`dashboard/app.py`)**:
   - `Live Queue & Overview` and `All Tickets` auto-refresh every `5s` via `@st.fragment`, isolating historical `not_queued` records, freezing wait/priority at claim time, separating AI completion from human approval and customer resolution, and preserving unsaved agent edits across refresh ticks.
5. **Container Isolation (`docker-compose.yml`)**:
   - 4 containers (`db`, `backend`, `worker`, `dashboard`) share one image (`smart-ticket-triage:latest`); `backend` runs `alembic upgrade head` once before `worker` starts, persisting data across `postgres_data`, `chroma_data`, and `hf_cache`.

---

## 4. Ready-to-Copy Synthetic Support Tickets

Open `http://127.0.0.1:8501` -> **Submit Ticket** (creates **1 synthetic DB record** per valid ticket) or use Swagger UI for invalid input tests (**0 DB records created**).

### Ticket 1 — Normal Billing Support (`standard_rag`)
> **Creates**: `1` DB record in Docker PostgreSQL.
```text
I would like to know how to download my monthly billing invoice from my account.
```
- **Expected Outcome**: `category="billing"`, `urgency="low"`, `base_priority=10`, `response_strategy="standard_rag"`, `draft_origin="llm"`, `requires_escalation=False`, grounded FAQ evidence (`billing_faq.md`), `review_status="pending"`.

### Ticket 2 — Critical Production Outage (`safety_constrained` + Escalation)
> **Creates**: `1` DB record in Docker PostgreSQL.
```text
Our production service is completely down. All our employees are unable to access the application, and our business operations have stopped. Please help us urgently.
```
- **Expected Outcome**: `category="technical"`, `urgency="high"`, `base_priority=30`, `requires_escalation=True`, `escalation_reason="critical_outage"`, `response_strategy="safety_constrained"`, redacted/honest acknowledgment (no fabricated ETA or team-awareness claims).

### Ticket 3 — Account Security Incident (`safety_constrained` + Escalation)
> **Creates**: `1` DB record in Docker PostgreSQL.
```text
CRITICAL: Someone accessed my account without permission and changed my registered recovery email and password.
```
- **Expected Outcome**: `category="account"`, `urgency="high"`, `base_priority=30`, `requires_escalation=True`, `escalation_reason="security_incident"`, `response_strategy="safety_constrained"`, safe incident acknowledgment without DIY security guesses.

### Ticket 4 — Out-of-Scope Query (`fallback`)
> **Creates**: `1` DB record in Docker PostgreSQL.
```text
Can you explain how to implement a binary search algorithm in Python with an example?
```
- **Expected Outcome**: `category="other"`, `urgency="low"`, `base_priority=10`, `response_strategy="fallback"`, `draft_origin="template"`, `requires_escalation=False`, honest scope-boundary template without hallucinated code tutorials.

### Ticket 5 — Invalid / Meaningless Input (`HTTP 422`, Zero DB Records)
> **Creates**: `0` DB records (blocked before database insertion). Test via Swagger `POST /tickets/classify` (recommended) or Submit Ticket:
```text
??????????!!!!!!
```
Alternative invalid payload (`arbitrary pure digits`):
```text
1234567890
```
- **Expected Outcome**: FastAPI returns `422 Unprocessable Content` (`"Ticket message cannot consist entirely of symbols, punctuation, or emojis."` / `"Ticket message cannot consist solely of arbitrary numbers."`). Compare against `"Error 503"` (`201 Created`, valid technical error ticket).

*(Optional PII Masking Add-On — creates `1` DB record)*: Submitting `"My card 4111-2222-3333-4444 was charged twice and CVV: 123"` stores `[REDACTED_CARD]` and `CVV: [REDACTED_CVV]` cleanly in `email`.

---

## 5. Ticket Streaming Simulator Commands (Docker Environment)

All commands below invoke [scripts/ticket_streaming_simulator.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/scripts/ticket_streaming_simulator.py) or [scripts/verify_low_to_high_aging.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/scripts/verify_low_to_high_aging.py). Both scripts call `load_dotenv()`, automatically reading `API_KEY` from `.env` cleanly without exposing it on the command line, and target the Dockerized FastAPI backend at `--api-url http://127.0.0.1:8000`.

### 5.1 Burst Mode (10 Synthetic Tickets — `~60–120s`)
> **DB Impact**: Creates **10** synthetic tickets via `POST /tickets/classify`.
```powershell
.\.venv\Scripts\python.exe scripts/ticket_streaming_simulator.py --mode burst --count 10 --concurrency 5 --timeout 180.0 --api-url http://127.0.0.1:8000
```

### 5.2 Burst Mode (20 Synthetic Tickets — `~2–4 minutes`)
> **DB Impact**: Creates **20** synthetic tickets across all 20 built-in scenarios (`concurrency=5`). Timeout set to `240.0s` for CPU Ollama headroom.
```powershell
.\.venv\Scripts\python.exe scripts/ticket_streaming_simulator.py --mode burst --count 20 --concurrency 5 --timeout 240.0 --api-url http://127.0.0.1:8000
```

### 5.3 Continuous Streaming Mode (`~60–120s`)
> **DB Impact**: Creates **10** synthetic tickets arriving every `1.5s` concurrently while the worker drains them.
```powershell
.\.venv\Scripts\python.exe scripts/ticket_streaming_simulator.py --mode stream --count 10 --interval 1.5 --timeout 180.0 --api-url http://127.0.0.1:8000
```

### 5.4 Controlled Priority Aging Demonstrations
Because [scripts/ticket_streaming_simulator.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/scripts/ticket_streaming_simulator.py) `--mode aging` submits `4` low + `2` high tickets (`6` DB records) with only a `5.0s` internal sleep (which an active worker drains faster than the `30s` aging interval), use the simulator CLI command for quick queue runs **or** the controlled 121-second script for genuine `10 -> 30` aging proof:

- **Simulator CLI Aging Mode** *(creates **6** DB records)*:
  ```powershell
  .\.venv\Scripts\python.exe scripts/ticket_streaming_simulator.py --mode aging --timeout 120.0 --api-url http://127.0.0.1:8000
  ```
- **Genuine Controlled Low-to-High Aging & FIFO Tie-Breaking (`~125s`)** *(creates **2** DB records; verifies full `10 -> 15 -> 20 -> 25 -> 30` progression)*:
  ```powershell
  # 1. Pause only the background worker so wait time accumulates cleanly
  docker compose stop worker

  # 2. Submit low-urgency ticket, observe 0s/31s/61s/91s/121s boosts, then submit high-urgency ticket
  .\.venv\Scripts\python.exe scripts/verify_low_to_high_aging.py

  # 3. Resume the worker and watch Live Queue & Overview claim the aged low ticket FIRST
  $env:DOCKER_DB_PORT = "5433"
  docker compose start worker
  ```

---

## 6. Demonstrating Scheduling, FIFO, Aging, Auto-Drafting & Monitoring

Open `http://127.0.0.1:8501` and stay on **Page 1: `Live Queue & Overview`** while running Burst (10/20) or Controlled Aging:

1. **Auto-Refresh & Overview Metrics**: Confirm `🔄 Auto-refresh live data` (`5s`) is enabled in the sidebar. Point out:
   - **Row 1**: `Total Tickets`, `Historical Unqueued` (isolated from live progress), `Queued`, `Processing`, `AI Draft Completed`.
   - **Row 2**: `Specialist Escalated`, `Human Approved`, `Customer Resolved`, `Failed Processing` (showing AI preparation does not imply human sign-off or ticket resolution).
   - **Completion Progress Bar**: Computes `(Completed + Escalated + Failed) / (Total - Historical Unqueued)`.
2. **Priority Scheduling & Non-Preemptive Execution**: Under Burst Mode, point out that `High (30)` outage/security tickets jump ahead of waiting `Medium (20)` and `Low (10)` items as soon as the single worker finishes its current ticket—without interrupting the in-flight ticket mid-generation.
3. **Frozen Wait Time vs. Processing Duration**: For any row showing `⚙️ Processing`, `Wait Time` and `Effective Priority` freeze at worker claim time while `Processing Duration` ticks independently.
4. **Priority Aging & FIFO Tie-Breaking**: During the `verify_low_to_high_aging.py` pause, watch the low-urgency row display `30 (Base: 10 | 🔥 +20 aged)` at `121s`. When `worker` restarts, observe the aged ticket claimed *before* the fresh `High (30)` ticket due to earlier `queued_at` timestamp tie-breaking.

---

## 7. Demonstrating Review, Regeneration, Escalation Preservation & Auto-Refresh

Switch to **Page 2: `All Tickets`** on `http://127.0.0.1:8501`:

1. **Draft Inspection**: Under `"Select a ticket to review or manage"`, open **Ticket 1** (normal billing). Show `"Prepared Response Draft"`, `Strategy: standard_rag | Draft Origin: llm`, and `"Supporting FAQ Evidence"` (`billing_faq.md`).
2. **Unsaved Agent Edit Preservation Across Auto-Refresh**: Click into `"Review or edit the response before approval"`, type a custom edit (e.g., `[Agent note: verified invoice portal]`), and wait `> 5s` for a background refresh tick. Confirm neither selection nor unsaved text is lost (`resolve_preserved_ticket_selection` + `(ai_draft, processing_completed_at)` signature).
3. **Human Approval vs. Escalation & Customer Status**:
   - Select **Ticket 2** (critical outage). Highlight the red specialist escalation banner (`requires_escalation=True`, `escalation_reason="critical_outage"`).
   - Click **Approve Response**. Point out that `review_status` updates to `approved`, **yet the specialist escalation banner remains active and customer `status` stays `new`** (not auto-resolved).
   - Demonstrate manual ticket lifecycle progression using `"Change status to"` -> `open` -> click **Update Ticket Status**.
4. **Rejection, Automatic Reclassification & Live Fragment Sync**:
   - Select a `pending` ticket and click **Reject Response**.
   - Click **🔄 Regenerate Response** (`POST /tickets/{id}/generate-draft`). Do **not** refresh the browser manually.
   - Within `~5–20s`, watch the selected ticket stay selected and transition automatically through `Queued` -> `Processing` (`Previous Response Draft (Preserved During Regeneration)` still visible) -> `Completed`, automatically updating classification/priority/escalation metadata and seeding the review editor with the new draft.

---

## 8. Swagger API Demonstration (Without Exposing `API_KEY`)

1. Open **`http://127.0.0.1:8000/docs`** in your browser.
2. **Authenticate Safely Without Typing the Secret on Screen**:
   - Copy the key silently to your clipboard before sharing your screen (never print it in terminal):
     ```powershell
     .\.venv\Scripts\python.exe -c "import subprocess; from dotenv import dotenv_values; subprocess.run('clip', input=dotenv_values('.env')['API_KEY'].encode(), check=True); print('API_KEY copied to clipboard')"
     ```
   - In Swagger UI, click **Authorize** (top-right lock icon), paste (`Ctrl+V`) into `X-API-Key (apiKey)`, click **Authorize**, then **Close**. *(Or pause screen share briefly while pasting.)*
3. **Suggested Live API Sequence**:
   - `GET /health` *(public)* -> shows `{"status": "healthy"}`.
   - `POST /tickets/classify` -> send `Idempotency-Key: demo-key-001` with a sample email -> `201 Created`; repeat identical call -> **`200 OK` replay** (same `id`); change email with same key -> **`409 Conflict`**. *(Creates 1 DB record for the first call.)*
   - `POST /tickets/classify` -> submit `"??????????!!!!!!"` -> **`422 Unprocessable Content`** (0 DB records).
   - `GET /tickets/{ticket_id}` -> inspect `ai_draft`, `response_strategy`, `draft_origin`, `requires_escalation`, and `rag_evidence`.
   - `PATCH /tickets/{ticket_id}/review` -> `{"action": "approve"}` -> updates `review_status="approved"`, keeps `status="new"`.
   - `PATCH /tickets/{ticket_id}/status` -> `{"status": "open"}` -> demonstrates allowed state machine transitions.

---

## 9. Concise Summary of Evaluation, Testing & Docker Verification

Cite these verified facts from [docs/EVALUATION.md](docs/EVALUATION.md) cleanly:

- **Hybrid Retrieval Benchmark (`78` queries: `60` answerable + `18` unanswerable, `K=3`, distance `<= 0.45`)**:
  - Semantic (`all-MiniLM-L6-v2`) led recall metrics (**`93.33%` Hit@1**, **`98.33%` Hit@3**, `17.61 ms` avg), while BM25 was fastest (`0.45 ms`, `63.33%` Hit@1).
  - **Hybrid (`BM25 + Semantic`, `RRF k=60`)** did *not* beat semantic on Hit@1 (`68.33%`) or Hit@3 (`93.33%`), **but improved safety/precision**: raising accepted evidence precision from `58.70%` (`54/92`) to **`60.00%` (`51/85`)** and unanswerable query rejection from `10/18` (`55.6%`) to **`11/18` (`61.1%`)**.
- **Automated Regression Testing (Historical vs. Targeted)**:
  - Latest full-suite run on record (Phase 4.2): **`254 passed, 0 failed, 0 skipped`**.
  - Subsequent targeted regression runs (not summed with full-suite totals): Phase 4.3 (`102 passed` across 6 files) and **Phase 4.4 affected regression suites (`35 passed, 0 failed, 0 skipped`** across `test_phase44_dashboard_sync.py`, `test_simulator_and_dashboard.py`, `test_phase43_corrections.py`, `test_phase41c_corrections.py`).
- **Docker Verification (Phase 5.2)**:
  - All `4` services healthy, Alembic at `e8f192b0347a`, `120` indexed FAQ chunks, all `3` representative verification tickets (`standard_rag`, `safety_constrained` outage, out-of-scope `fallback`) completed automatically, outage escalation preserved after approval.
  - Cold first classification took **`134.3s`** (including `convaiinnovations/laya` download into `ticket_triage_hf_cache`); cached requests ran in **`1.6s–1.9s`**. Controlled `stop`/`start` preserved all `5` Docker records, `21` local DB records, `120` ChromaDB vectors, and both cached HF models (`worker` warm restart `< 1s`).

---

## 10. Top 25 Reviewer Questions & Technically Accurate Answers

1. **What exact role does the Laya model play vs. your rule modules?**
   `laya.Router` (`convaiinnovations/laya`) predicts only `category` and `sentiment` (routing English vs. multilingual checkpoints). `category_policy.py` applies deterministic overrides (`account_signals`, outages, out-of-scope), and `urgency_policy.py` computes `urgency` (`high`/`medium`/`low`) purely deterministically.
2. **Why not let the LLM or Laya decide urgency and escalation too?**
   Security incidents, payment fraud, and outages carry high business risk. Deterministic regex policies with explicit false-positive guards make urgency and escalation 100% auditable, instant (`<1 ms`), and reproducible across software updates.
3. **Is priority scheduling preemptive if a critical outage arrives mid-draft?**
   No. Scheduling is **non-preemptive**: the single worker finishes its claimed job before querying PostgreSQL for the next highest-priority ticket.
4. **Does priority aging guarantee a strict maximum SLA wait time?**
   No. Stepped aging (`+5` points every `30s`) prevents indefinite starvation of low-urgency tickets, but total wait still depends on burst size and sequential CPU LLM generation duration.
5. **How do you guarantee atomic job claiming without race conditions?**
   `worker/scheduler.py` uses a PostgreSQL CTE with `ORDER BY effective_priority DESC, queued_at ASC, id ASC LIMIT 1 FOR UPDATE SKIP LOCKED`, commits the `processing` state + `locked_by` immediately, and validates `(id, locked_by, attempts)` on completion (`JobOwnershipLostError` if stolen).
6. **What happens if the worker crashes mid-LLM call?**
   The `HeartbeatThread` stops updating `locked_at` (`15s` interval). Once `locked_at` ages past `WORKER_LEASE_TIMEOUT` (`120s`), `recover_abandoned_jobs()` re-queues the ticket (`attempts < max_attempts`) or marks it `failed`.
7. **Why did Hybrid RAG not beat Semantic Search on Hit@1 (`68.33%` vs. `93.33%`)?**
   Conversational tickets often paraphrase FAQs without exact keywords, so equal-weight RRF boosts BM25 partial keyword matches above strong semantic hits. Its benefit was filtering false positives: accepted evidence precision rose from `58.70%` to `60.00%` and unanswerable rejection improved to `11/18`.
8. **How do you keep RRF ranking scores from breaking the `<= 0.45` distance gate?**
   `HybridRetrievalAdapter` strictly decouples RRF score from cosine distance: ranking uses RRF, while evidence acceptance evaluates *only* ChromaDB semantic cosine distance (`<= 0.45`), dropping BM25-only hits lacking cosine scores.
9. **What prevents false-positive RAG answers on unanswerable queries when `7/18` still clear `0.45`?**
   `domain_policy.py` pre-filters clear non-product topics (math, cooking, coding tutorials), `is_ambiguous_query()` catches vague prompts (`<15` chars or single words), `response_generator.py` enforces strict prompt grounding + `INSUFFICIENT_EVIDENCE`, and human review gates all replies.
10. **Why did `HTTP 500` errors not always trigger `critical_outage`?**
    Single-action `500` errors (like exporting a CSV report) are isolated technical bugs, not organization-wide outages. `outage_policy.py` requires contextual widespread impact (all users/employees affected, production down, operations halted) and exempts resolved historical outages.
11. **How do you prevent `401 Unauthorized` API errors or "How do I enable 2FA?" from escalating as security breaches?**
    `security_policy.py` neutralizes `401 Unauthorized` tokens before matching and runs `_is_purely_preventive()` so educational/setup questions get `low` urgency and normal FAQ RAG unless active compromise markers appear.
12. **How do you prevent `llama3.2:3b` from hallucinating refund promises or fake investigation claims?**
    `inspect_safety_constrained_draft()` enforces `>= 40` chars and zero matches across `12` safety violation regexes + `12` unsupported operational claim regexes (no team awareness, specialist assignment, or status-channel claims). Any violation drops immediately to deterministic `SAFETY_TEMPLATES`.
13. **Are customer emails actually sent when an agent clicks Approve?**
    No. Clicking **Approve Response** writes `reviewed_response` and `review_status="approved"` to PostgreSQL for audit/CRM pickup. Customer delivery belongs to the downstream CRM.
14. **Why doesn't approving an outage/security draft resolve the ticket or clear escalation?**
    Communication draft review, specialist escalation, queue execution, and customer issue resolution are four independent state axes. Approving an initial acknowledgment does not mean the outage or compromise is fixed.
15. **What happens if a rejected ticket was originally misclassified before a policy fix?**
    `POST /tickets/{id}/generate-draft` re-runs `classify_ticket()` and `evaluate_escalation()` atomically against the stored email before requeuing, preserving `id`, `status`, existing `ai_draft` (until replaced), and sticky `requires_escalation`.
16. **How does the Streamlit dashboard avoid losing unsaved agent edits during 5-second auto-refresh?**
    `dashboard/queue_helpers.py` tracks `(ai_draft, processing_completed_at)` in `review_src_{id}`. `should_refresh_review_editor()` keeps `review_input_{id}` untouched until a genuinely new draft or completion timestamp arrives.
17. **Why do historical `not_queued` tickets have their own card on Overview?**
    Tickets created prior to priority queue deployment (`not_queued`) never entered the worker queue. Isolating them keeps progress (`(completed + escalated + failed) / workflow_total`) accurate for active queued work.
18. **Why does the worker wait time freeze when a ticket enters `processing`?**
    Once claimed, wait time represents actual queue latency (`claim_time - queued_at`), while `processing_duration_seconds` measures active inference execution (`now - claim_time`). Freezing both wait and priority keeps metrics consistent.
19. **How is duplicate ticket submission prevented under client retries?**
    `POST /tickets/classify` accepts `Idempotency-Key` (header or body) backed by a unique partial PostgreSQL index (`idx_tickets_idempotency_key`), returning `200` on identical sanitized payload replay and `409` on payload mismatch.
20. **How does sensitive data masking work, and is it PCI/GDPR compliant?**
    `sanitization.py` runs regex substitution for 15/16-digit cards, CVVs, expirations, passwords, and SSNs before DB persistence or LLM inference. It is defense-in-depth only, not a replacement for enterprise DLP engines like Microsoft Presidio.
21. **Why mount `chroma_data` only on `worker` and limit Docker to one worker?**
    Embedded `chromadb.PersistentClient` writes local SQLite/HNSW files on disk; multiple concurrent worker writers risk file corruption or duplicate ingestion. Scaling horizontally requires switching to a networked vector database service.
22. **How do you prevent `worker` from claiming tickets before Alembic migrations finish?**
    `backend` runs `alembic upgrade head` prior to Uvicorn startup and healthcheck (`/health`), while `worker` specifies `depends_on: backend: condition: service_healthy`.
23. **Why did Docker use `DOCKER_DB_PORT=5433` instead of `5432`?**
    On Windows development hosts running local PostgreSQL on `5432`, mapping Docker PostgreSQL to `5433` prevents host port collisions while preserving the `21` local dev DB records separately from Docker (`5` records).
24. **What happens if someone edits a FAQ markdown file after startup?**
    `TicketWorker` only runs ingestion when `novadesk_faqs.count() == 0`. Updated Markdown files require an explicit `FAQRetriever().index_documents()` re-index run.
25. **Why are `254` (Phase 4.2) and `35` (Phase 4.4) test counts not added together?**
    Phase 4.2 (`254`) covered the entire pytest suite at that milestone, while Phase 4.4 (`35`) re-executed 4 targeted regression files (`test_phase44_dashboard_sync.py` plus 3 overlapping suites). Adding them would double-count overlapping tests.

---

## 11. Closing Summary: Business Value, Limitations & Roadmap

- **Business Value**: Demonstrates a privacy-first, locally hosted customer support automation core that triages urgent outages/breaches ahead of routine tickets, grounds answers in verifiable company FAQs without hallucinating policies, eliminates stale queue waits via discrete aging, and keeps human agents firmly in control of customer communication.
- **Current MVP Limitations**: Single non-preemptive worker bottlenecked by CPU Ollama throughput; discrete aging improves fairness without hard SLA bounds; `7/18` unanswerable benchmark queries still pass `<= 0.45` cosine distance; regex PII masking is basic; `ai_draft` stores only the latest draft rather than version history; automated KB re-sync on file edit is manual; actual email/CRM webhook dispatch is external.
- **Production Roadmap**: GPU-accelerated LLM serving + client/server vector DB (`pgvector` or Chroma server) for multi-worker horizontal scaling; reverse-proxy TLS, WAF body caps, and rate limiting; secrets manager + agent SSO/RBAC; Presidio DLP integration; async CRM webhook notifications and outbound delivery adapter; and automated KB incremental re-indexing.

---

## 12. Demonstration Troubleshooting Playbook

| Issue During Demo | Root Cause | Quick Resolution |
| :--- | :--- | :--- |
| **`5432` port conflict on `docker compose start/up`** | Local Windows PostgreSQL occupies `5432` | Run `$env:DOCKER_DB_PORT = "5433"` before `docker compose` commands |
| **Slow draft generation (`20–60s` per ticket)** | CPU-bound `llama3.2:3b` token generation | Expected on CPU; use `--count 10` bursts or wait calmly on `Live Queue & Overview` |
| **Worker logs connection errors to `11434`** | Host Ollama stopped or `OLLAMA_BASE_URL` wrong | Start Ollama on Windows (`ollama serve` / tray app) and verify `http://127.0.0.1:11434/api/tags` returns `llama3.2:3b` |
| **First `/tickets/classify` request takes `~2 min`** | Cold HF cache downloading `convaiinnovations/laya` | Warm up with 1 pre-demo ticket so cached calls stay at `1.6s–1.9s` |
| **`HTTP 401` in Swagger or Scripts** | Missing `API_KEY` header or `.env` mismatch | Authorize in `/docs` using clipboard copy of `.env` `API_KEY`, or verify `.env` matches running containers |
| **Worker exits on startup or sits idle** | Backend migrations failed or DB unhealthy | Inspect `docker compose logs backend --tail 40` and `docker compose logs worker --tail 40` |
| **Need to pause/stop demo without losing data** | Safe shutdown required | Run `docker compose stop` (**NEVER** run `docker compose down -v`) |
