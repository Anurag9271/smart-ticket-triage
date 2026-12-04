# Evaluation, Testing & Verification Ledger

This document records the verified empirical benchmarks, regression test runs, simulator experiments, and containerized verification results for **NovaDesk**.

> **Reporting Integrity Policy**: Overlapping full-suite and targeted regression runs are reported separately rather than summed into a combined count. Historical runs from earlier development phases are explicitly labeled alongside their configuration differences and measurement gaps. No additional tests or simulations were executed during Phase 5.3 documentation.

---

## 1. Retrieval Evaluation Datasets & Metric Definitions

### 1.1 Dataset Inventory (`evaluation/datasets/`)
- **[retrieval_eval.json](file:///c:/Users/anura/Desktop/smart-ticket-triage/evaluation/datasets/retrieval_eval.json)** *(primary benchmark, matching `retrieval_eval_v1.json`)*: **78 total customer queries**
  - **60 answerable queries** grounded in the 120-FAQ corpus (`knowledge_base/documents/*_faq.md`, 20 FAQs per domain across `account`, `billing`, `integrations`, `privacy`, `product`, `technical`; tracked in `evaluation/datasets/faq_inventory.json`).
  - **18 unanswerable / out-of-scope queries** with no matching FAQ document.
- **`retrieval_eval_v2_quality_report.json`**: Quality metadata for a 240-query draft expansion (40 queries/category, 120 unique FAQs covered, 0 validation errors, 488 review warnings). **Note**: The draft query file (`retrieval_eval_v2_draft.json`) referenced by `evaluation/build_dataset_v2.py` is not stored on disk and was not evaluated.

### 1.2 Metric Definitions (`evaluation/metrics.py`, `evaluation/evaluate_retrieval.py`)
- **`Hit Rate@K`**: Fraction of answerable queries with at least one relevant document in top `K` (`hit_rate_at_k`).
- **`Recall@K`**: Overlap `|retrieved[:K] ∩ relevant| / |relevant|` (`recall_at_k`; query-averaged in `compare_retrieval_methods()`).
- **`Precision@K`**: Fraction of top `K` slots that are relevant (`|retrieved[:K] ∩ relevant| / K`).
- **`MRR@K`**: Mean of `1 / rank` for the highest-ranked relevant hit in `retrieved[:K]` (`0.0` if absent).
- **`Accepted Evidence Precision`**: Among retrieved chunks passing cosine distance `<= 0.45`, the ratio `relevant_accepted / total_accepted_chunks`.
- **`Unanswerable Rejection Rate`**: Fraction of the 18 unanswerable queries where **zero** retrieved chunks satisfy cosine distance `<= 0.45`.

---

## 2. BM25 vs. Semantic vs. Hybrid (RRF) Retrieval

Executed against `evaluation/datasets/retrieval_eval.json` (`78` queries, `TOP_K = 3`, cosine distance gate `<= 0.45`):

| Metric | BM25 (`BM25Okapi`) | Semantic (`all-MiniLM-L6-v2`) | Hybrid (`BM25 + Semantic`, `RRF k=60`) |
| :--- | :---: | :---: | :---: |
| **Hit Rate@1** | 63.33% | **93.33%** | 68.33% |
| **Hit Rate@3** | 75.00% | **98.33%** | 93.33% |
| **Recall@3** | 75.00% | **98.33%** | 93.33% |
| **Precision@3** | 25.00% | **32.78%** | 31.11% |
| **MRR@3** | 0.6833 | **0.9583** | 0.7917 |
| **Avg. Latency** | **0.45 ms** | 17.61 ms | 16.50 ms |
| **Accepted Evidence Precision (`<= 0.45`)** | N/A *(no cosine score)* | 58.70% (`54 / 92`) | **60.00%** (`51 / 85`) |
| **Unanswerable Rejection (`18` queries)** | N/A *(no cosine score)* | 55.6% (`10 / 18`) | **61.1%** (`11 / 18`) |

### Key Retrieval Observations & Historical Metric Caveat
1. **Semantic vs. Hybrid Trade-off**: Pure semantic retrieval achieved higher top-1/top-3 recall (`93.33%` Hit@1, `98.33%` Hit@3) on conversational phrasing, whereas equal-weight RRF with BM25 dropped Hit@1 to `68.33%`. However, hybrid RRF pruned borderline false-positive matches (`92 -> 85` accepted chunks), improving accepted evidence precision (`58.70% -> 60.00%`) and unanswerable query rejection (`10/18 -> 11/18`).
2. **Unsupported-Query Gap**: Even with `<= 0.45` filtering and RRF, `7` of `18` (`38.9%`) unanswerable benchmark queries still cleared the distance threshold. Evidence filtering reduces but cannot guarantee elimination of false-positive matches; deterministic out-of-scope rules (`domain_policy.py`) and human review remain necessary safeguards.
3. **Inconsistent / Unstored Historical Measurements**:
   - An earlier single-retriever evaluation run (`evaluate_retrieval()` prior to the comparative table above) recorded Semantic `Recall@3 = 0.9462` (`Precision@3 = 0.3333`, `F1 = 0.4930`) with identical filtering counts (`54/92 = 58.70%`, `10/18` rejected), reflecting micro- vs. macro-averaged recall computation differences.
   - Pre-computed output files for `evaluation/evaluate_laya.py` (20-example classifier script), `evaluation/evaluate_thresholds.py`, and `evaluation/evaluate_rerank.py` (`cross-encoder/ms-marco-MiniLM-L-6-v2`) are not saved on disk and were not re-executed.

---

## 3. Priority Scheduling, Aging & Streaming Simulator Verification

### 3.1 Controlled Priority Aging Verification (`scripts/verify_low_to_high_aging.py`)
With the worker paused while accumulating queue wait time against default settings (`AGING_INTERVAL_SECONDS=30`, `AGING_STEP_POINTS=5`), a `low`-urgency ticket (`#136`, base priority `10`) stepped monotonically to match a newly submitted `high`-urgency ticket (`#137`, base priority `30`):

| Elapsed Time | Observed Wait | Aging Bonus Formula | Effective Priority |
| :--- | :--- | :--- | :---: |
| `T = 0.3s` | `0s` | `10 + floor(0 / 30) * 5` | **10** |
| `T = 31.5s` | `31s` | `10 + floor(31 / 30) * 5` | **15** |
| `T = 61.8s` | `61s` | `10 + floor(61 / 30) * 5` | **20** |
| `T = 92.0s` | `92s` | `10 + floor(92 / 30) * 5` | **25** |
| `T = 122.3s` | `122s` | `10 + floor(122 / 30) * 5` | **30** |

When resumed at `122.3s`, `#136` and `#137` held equal effective priority (`30`), and `#136` claimed first via earlier `queued_at` FIFO tie-breaking. *(Unit/PostgreSQL concurrency and aging logic is additionally verified in `tests/test_priority_scheduler.py` — 13 tests.)*

### 3.2 Historical Streaming Simulator Experiments (`scripts/ticket_streaming_simulator.py`)
Executed during Phase 4 against local PostgreSQL + single CPU worker + Ollama (`llama3.2:3b`):

| Metric | Burst Run (`--count 20 --concurrency 5`) | Stream Run (`--count 10 --interval 1.5`) | Aging Run (`verify_low_to_high_aging.py`) |
| :--- | :---: | :---: | :---: |
| **Acceptance Rate** | 100% (`20 / 20`) | 100% (`10 / 10`) | 100% (`2 / 2`) |
| **Failed / Timed Out** | `0` failed, `0` pending | `0` failed, `0` pending | `0` failed, `0` pending |
| **Avg. Wait (High)** | `6.72s` | N/A (`0` High in batch) | `0.00s` |
| **Avg. Wait (Medium)** | `33.49s` | `6.17s` | N/A |
| **Avg. Wait (Low)** | `59.78s` | `30.79s` | `123.00s` *(controlled pause)* |
| **Avg. Turnaround** | `29.77s` | `12.90s` | `63.58s` |
| **Measured Throughput** | `0.28 tickets/sec` | `0.23 tickets/sec` | `0.03 tickets/sec` |

> **Historical Scope Note**: Those simulator measurements were recorded prior to Phase 4.1A/4.1B universal drafting and Ollama token limits (`num_predict=256/180`, `num_ctx=2048`), when escalations bypassed Ollama. Simulator runs were not re-executed after Phase 4.1B, so end-to-end throughput under universal drafting should not be extrapolated from those Phase 4 numbers.

---

## 4. Security, Robustness, Universal Drafting & Synchronization Tests

### 4.1 Security & Input Robustness Audit History
- **Phase 1 Audit (`58` live Docker edge-case checks)**: `55 / 58` passed (`94.8%`), identifying 3 high-urgency fraud/account-takeover detection gaps and missing payload limits (`>4,000` chars).
- **Phase 2 Re-Verification (`14` targeted live Docker checks)**: Verified `422` rejection on symbol/emoji/arbitrary numeric inputs and `>4,000`-char payloads, `201` preservation of `"404"`, `"Refund"`, `"OTP"`, and `"Error 503"`, pre-persistence `[REDACTED_*]` masking, `401 Unauthorized` & preventive-question false-positive guards, and retests of the 3 prior misses (`TC49`, `TC50`, `TC52`).
- **Automated Robustness Suite**: Hardened into `tests/test_robustness_mvp.py` (`50` unit + integration tests).

### 4.2 Recorded Automated Regression Suites (Distinct Historical vs. Targeted Runs)

Do not add rows across milestones—later runs re-execute overlapping test files:

| Milestone | Scope | Command / Coverage | Result | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 3 Baseline** *(pre-worker)* | Full suite at time (`14` files) | `pytest tests -v` | `146 passed, 0 failed` | Before priority queue & universal drafting |
| **Phase 4** *(priority queue)* | Full suite at time (`16` files) | `pytest tests -v` | `182 passed, 0 failed` | Included `test_priority_scheduler.py` (`13`), `test_worker_pipeline.py` (`12`), `test_simulator_and_dashboard.py` (`7`) |
| **Phase 4.1C** *(safety & monitoring)* | Full suite at time (`19` files) | `pytest tests -v` | `220 passed, 0 failed` | Added `test_universal_drafting.py` (`18`), `test_phase41b_improvements.py` (`10`), `test_phase41c_corrections.py` (`10`) |
| **Phase 4.2** *(latest recorded full suite)* | **Full suite (`20` files at time)** | `pytest tests -v` | **`254 passed, 0 failed, 0 skipped`** | Added `test_phase42_fixes.py` (`34`) covering contextual outage detection, fallback cleanup, diagnostics, offline embedder cache |
| **Phase 4.3** *(consistency fixes)* | Targeted (`6` files) | `test_phase43_corrections.py` (`11`), `test_phase42_fixes.py` (`34`), `test_phase41c_corrections.py` (`10`), `test_universal_drafting.py` (`18`), `test_api.py` (`22`), `test_simulator_and_dashboard.py` (`7`) | `102 passed, 0 failed, 0 skipped` | Verified atomic reclassification before regeneration & dynamic dashboard escalation banners |
| **Phase 4.4** *(dashboard sync)* | **Affected regression suites (`4` files)** | `test_phase44_dashboard_sync.py` (`7`), `test_simulator_and_dashboard.py` (`7`), `test_phase43_corrections.py` (`11`), `test_phase41c_corrections.py` (`10`) | **`35 passed, 0 failed, 0 skipped`** (`29.25s`) | Verified `@st.fragment` auto-refresh (`AppTest` `rejected -> queued -> processing -> completed`) & unsaved edit preservation |

*Verification Caveat*: Phase 4.4's `tests/test_phase44_dashboard_sync.py` validated fragment rendering and state preservation using Streamlit's `AppTest` synchronous runner (which steps reruns explicitly rather than live browser WebSocket timers).

### 4.3 Component Latency Observations (Local CPU Hardware)
- **Phase 4.1B Profiling**: Retrieval + MiniLM embeddings completed in `< 35 ms`, whereas CPU Ollama token generation (`llama3.2:3b`) took ~`15–25s` per draft (up to `60s` constrained timeout fallback), making CPU LLM inference the sole throughput bottleneck (~`1–2` tickets/min per worker).
- **Phase 4.1C Constrained Fallback Probe**: An Ollama `62.52s` constrained timeout safely resolved via `SAFETY_TEMPLATES` in `0.02s` (`62.54s` total), and an insufficient-evidence fallback completed in `0.03s`.

---

## 5. Final Containerized Verification Results (Phase 5.2)

Executed against the built 4-service Docker Compose stack (`smart-ticket-triage:latest` + `postgres:16-alpine` on host port `DOCKER_DB_PORT=5433`, host Ollama `llama3.2:3b` at `http://host.docker.internal:11434`):

- **Service & Schema Status**:
  - **Four healthy Docker services**: `ticket_triage_db`, `ticket_triage_backend` (`:8000`), `ticket_triage_worker`, and `ticket_triage_dashboard` (`:8501`).
  - **Alembic revision**: Reached head **`e8f192b0347a`** (`alembic current`) prior to worker ticket claiming.
  - **Worker initialization & Ollama connectivity**: Worker logs confirmed `"Components initialized successfully."` and `"Priority background worker started. Entering claim loop..."`; worker verified HTTP `200` against `http://host.docker.internal:11434/api/tags` (`['llama3.2:3b']`).
  - **ChromaDB collection**: `novadesk_faqs` populated with **`120` indexed FAQ chunks** in `ticket_triage_chroma_data`.

- **Classification Cold vs. Warm Timings**:
  - **First cold classification request (`Ticket #110`)**: **`134.3s`** (included initial download of `convaiinnovations/laya` into `ticket_triage_hf_cache`).
  - **Subsequent cached classification requests (`Tickets #111`, `#112`)**: **`1.6s–1.9s`** (`1.9s` for `#111`, `1.6s` for `#112`).

- **Three Representative End-to-End Verification Tickets** *(submitted via `POST /tickets/classify`, zero manual `generate-draft` calls)*:
  1. **Ticket A (`#110` — Invoice download)**: Automatically completed with `category="billing"`, `urgency="low"`, `base_priority=10`, `queue_status="completed"`, `response_strategy="standard_rag"`, `draft_origin="llm"`, `rag_evidence=1` (`billing_faq.md`), `requires_escalation=False`, `review_status="pending"`, `status="new"`.
  2. **Ticket B (`#111` — Production service completely down)**: Automatically completed with `category="technical"`, `urgency="high"`, `base_priority=30`, `queue_status="completed"`, `response_strategy="safety_constrained"`, `draft_origin="llm"`, `requires_escalation=True`, `escalation_reason="critical_outage"`. Calling `PATCH /tickets/111/review` (`{"action": "approve"}`) updated `review_status="approved"` while preserving **`requires_escalation=True`**, **`escalation_reason="critical_outage"`**, and **`status="new"`**.
  3. **Ticket C (`#112` — Binary search in Python)**: Automatically completed with `category="other"`, `urgency="low"`, `base_priority=10`, `queue_status="completed"`, `response_strategy="fallback"`, `draft_origin="template"`, `requires_escalation=False`, `review_status="pending"`, `status="new"`.

- **Dashboard Verification**:
  - Verified HTTP `200 ok` on `:_stcore/health` and `200` on `:8501/`.
  - Executed [dashboard/app.py](file:///c:/Users/anura/Desktop/smart-ticket-triage/dashboard/app.py) inside `ticket_triage_dashboard` via `streamlit.testing.v1.AppTest` against live `http://backend:8000`: zero exceptions/errors, displaying all 5 rows and completed drafts (`chrome_devtools` MCP browser inspection was unavailable in the session).

- **Persistence Verification (`docker compose stop` -> `docker compose start`)**:
  - All **`5` Docker database records** (`#1`, `#2`, `#110`, `#111`, `#112`) and Ticket `#111`'s `approved` decision & `critical_outage` escalation remained intact.
  - All **`21` local Windows PostgreSQL records** remained completely untouched.
  - **`120` ChromaDB chunks** remained persisted without re-indexing.
  - **`2` Hugging Face models** (`models--sentence-transformers--all-MiniLM-L6-v2`, `models--convaiinnovations--laya`) were reused from `ticket_triage_hf_cache`; worker restarted directly into the claim loop in `< 1s` (`08:43:57.974 -> 08:43:58.806`).
