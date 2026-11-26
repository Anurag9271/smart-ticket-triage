# Smart Customer Support Ticket Triage & Auto-Responder

An API-first, local AI engine that automatically classifies customer support tickets, determines urgency and sentiment, retrieves verified knowledge base FAQs using hybrid search, and drafts grounded response suggestions for human agent review.

Designed specifically for enterprise integration into existing CRM systems, web applications, and customer support helpdesks (e.g., Zendesk, Freshdesk, Salesforce Service Cloud, or internal portals) rather than functioning as a closed standalone support platform.

---

## Business Problem & Overview

Modern customer support organizations face overwhelming ticket volumes, leading to:
- **Delayed resolution times** for critical customer issues.
- **Inconsistent prioritization**, where urgent security or billing incidents wait behind routine inquiries.
- **Agent burnout and error**, resulting from repetitive manual triage and typing standard policy explanations.
- **Hallucination risks** when generic generative AI models invent refund promises, discounts, or unsupported technical claims.

**Smart Ticket Triage** solves this by providing:
1. **Instant, Local Triage**: Immediate classification of incoming emails by department (`billing`, `technical`, `account`, `other`), urgency (`low`, `medium`, `high`), and customer sentiment (`positive`, `neutral`, `negative`).
2. **Transparent Business Policies**: Deterministic rules that escalate security incidents, suspected fraud, and severe outages directly to senior personnel before AI generation.
3. **Grounded Hybrid Retrieval**: Dual-stage retrieval combining BM25 keyword matching with ChromaDB dense vector embeddings via Reciprocal Rank Fusion (RRF), guarded by strict semantic distance filtering.
4. **Draft-Only Safety Model**: A local LLM (Ollama `llama3.2:3b`) produces response drafts strictly grounded in verified company FAQ evidence. Automatic external sending is deliberately disabled; every response remains subject to human agent approval, rejection, or editing.

---

## Architecture & Triage Workflow

```
[Customer Support Email]
          │
          ▼
   POST /tickets/classify
          │
          ├──► Laya Local NLP Classifier ─────────────► Category & Sentiment
          │
          └──► Rule-Based Urgency Policy ─────────────► Urgency Level (Low/Med/High)
          │
          ▼
 [PostgreSQL: tickets table (Status: 'new')]
          │
          ▼
   POST /tickets/{id}/generate-draft
          │
          ├──► Escalation Policy Check ───────────────► If Fraud/Security/Outage:
          │                                              Flag Escalation Required (Stop)
          │
          ├──► Hybrid FAQ Retrieval (BM25 + Semantic)
          │         │
          │         ▼
          │    Reciprocal Rank Fusion (RRF k=60)
          │         │
          │         ▼
          │    Semantic Distance Adapter (max_dist <= 0.45)
          │         │
          │         ├──► If No Valid Evidence ────────► Flag Escalation Required (Stop)
          │         │
          │         └──► If Grounded Evidence Available:
          │                   │
          │                   ▼
          │              Ollama LLM (llama3.2:3b)
          │                   │
          │                   ▼
          │              Generate Grounded Draft
          │
          ▼
 [PostgreSQL: tickets table (ai_draft stored, review_status: 'pending')]
          │
          ▼
   PATCH /tickets/{id}/review
          │
     Human Agent Review (Streamlit Dashboard / Helpdesk Webhook)
          ├── Approve: Persist reviewed_response (Ready for sending)
          └── Reject: Discard AI draft for manual handling
```

---

## Technology Stack

- **Backend Framework**: Python 3.12, FastAPI, Uvicorn, Pydantic v2
- **NLP & Classification**: Local Laya model router, transparent Python rule engines
- **Vector Search & Embeddings**: ChromaDB (persistent embedded HNSW cosine index), Sentence-Transformers (`all-MiniLM-L6-v2`)
- **Keyword Retrieval**: `rank-bm25` (BM25Okapi)
- **Hybrid Fusion**: Reciprocal Rank Fusion (RRF $k=60$) with strict semantic distance adapter
- **Local LLM Inference**: Ollama (`llama3.2:3b` at temperature 0.2)
- **Database & Migrations**: PostgreSQL 16+, SQLAlchemy 2.0 ORM, Alembic migrations
- **Agent Dashboard**: Streamlit 1.67
- **Authentication**: Constant-time `X-API-Key` header authentication
- **Containerization**: Docker, Docker Compose

---

## Knowledge Base Inventory

The system includes 6 curated, domain-specific FAQ documents in `knowledge_base/documents/` containing 120 total structured FAQ chunks:
- `account_faq.md` (20 FAQs: password resets, MFA, profile management, lockout recovery)
- `billing_faq.md` (20 FAQs: duplicate charges, refunds, invoice downloads, subscription tiers)
- `technical_faq.md` (20 FAQs: report export crashes, browser support, latency, session errors)
- `integrations_faq.md` (20 FAQs: API keys, rate limits, CRM webhooks, Zapier)
- `privacy_faq.md` (20 FAQs: GDPR compliance, data deletion, SOC2, export rights)
- `product_faq.md` (20 FAQs: feature requests, plan capabilities, storage quotas)

---

## Empirical Retrieval Evaluation

Evaluated against the validated benchmark dataset (`evaluation/datasets/retrieval_eval.json`) containing **78 total customer queries** (60 answerable queries across all domains and 18 out-of-scope/unanswerable queries) with $K=3$ and distance threshold $\le 0.45$:

| Metric | BM25 Keyword Search | Semantic Search (`all-MiniLM-L6-v2`) | Hybrid Search (RRF $k=60$) |
| :--- | :---: | :---: | :---: |
| **Hit Rate@1** | 63.33% | **93.33%** | 68.33% |
| **Hit Rate@3** | 75.00% | **98.33%** | 93.33% |
| **Recall@3** | 75.00% | **98.33%** | 93.33% |
| **Precision@3** | 25.00% | **32.78%** | 31.11% |
| **MRR@3** | 0.6833 | **0.9583** | 0.7917 |
| **Average Latency** | **0.45 ms** | 17.61 ms | 16.50 ms |
| **Accepted Evidence Precision** | N/A (no distance) | 58.70% (54 / 92) | **60.00%** (51 / 85) |
| **Unanswerable Rejection Rate** | N/A (no distance) | 55.6% (10 / 18) | **61.1%** (11 / 18) |

### Key Evaluation Insights
1. **Semantic search excels at top-1 retrieval**: Because customer inquiries feature diverse colloquial phrasing, dense vector similarity achieves 93.33% Hit@1 and 98.33% Hit@3. Equal Reciprocal Rank Fusion with BM25 reduces Hit@1 to 68.33% because conversational queries lack exact keyword tokens.
2. **Hybrid search improves precision and safety**: By penalizing false-positive semantic matches that lack keyword overlap, Hybrid retrieval pruned accepted chunks from 92 down to 85, improving accepted evidence precision from 58.70% to **60.00%** and increasing correct rejection of unanswerable queries from 10/18 to **11/18 (61.1%)**.
3. **Score Separation**: RRF ranking scores and cosine distances remain strictly segregated. The `HybridRetrievalAdapter` uses only semantic cosine distance for downstream thresholding ($\le 0.45$).

---

## Local Installation & Setup

### Prerequisites
- Python 3.12.x
- PostgreSQL 16+ running locally
- Ollama running locally with `llama3.2:3b` installed (`ollama pull llama3.2:3b`)

### 1. Clone & Set Up Virtual Environment
```bash
git clone <repository_url>
cd smart-ticket-triage

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure Environment Variables
Copy `.env.example` to `.env` and fill in your database credentials and API key:
```bash
cp .env.example .env
```
Example `.env`:
```env
DB_HOST=localhost
DB_PORT=5432
DB_NAME=smart_ticket_db
DB_USER=ticket_app_user
DB_PASSWORD=smartticket

API_KEY=your-secure-api-key-here
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=llama3.2:3b
API_URL=http://localhost:8000
```

### 3. Run Database Migrations
```bash
alembic upgrade head
```

### 4. Index Knowledge Base
Index the markdown documents into ChromaDB:
```python
from rag.retriever import FAQRetriever
FAQRetriever().index_documents()
```

### 5. Start Backend & Dashboard
In Terminal 1 (Backend):
```bash
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```
In Terminal 2 (Dashboard):
```bash
streamlit run dashboard/app.py
```

---

## Docker Deployment

The application includes complete Docker and Docker Compose configuration supporting the FastAPI backend, PostgreSQL database, Streamlit dashboard, persistent ChromaDB storage, and connectivity to Ollama on the host.

### Architecture in Docker
- `db`: PostgreSQL 16 on internal network with persistent volume `ticket_triage_postgres_data`.
- `backend`: Runs migrations on startup and launches FastAPI on port 8000. Uses volume `ticket_triage_chroma_data` and communicates with host Ollama via `host.docker.internal:11434`.
- `dashboard`: Streamlit UI on port 8501 talking to `backend:8000`.

### Running with Docker Compose
```bash
# 1. Ensure Ollama is running on your host machine
ollama run llama3.2:3b

# 2. Launch all services
docker compose up --build
```
- FastAPI Docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`
- Streamlit Dashboard: `http://localhost:8501`

---

## Security & API Key Authentication

All ticket management endpoints are secured using `X-API-Key` header authentication.

- **Header**: `X-API-Key: <your-api-key>`
- **Configuration**: Set via `API_KEY` in `.env` or deployment environment.
- **Constant-Time Verification**: Uses `secrets.compare_digest` to prevent timing attacks.
- **Unprotected Endpoints**: `GET /health` remains public for load balancers and container health checks.
- **Local Dev Fallback**: If `API_KEY` is not set or empty in development, authentication is disabled to allow unhindered local testing.

---

## API Documentation & Example Requests

### 1. Health Check
`GET /health` (Public)

**Response `200 OK`**:
```json
{
  "status": "healthy",
  "message": "Ticket triage API is running"
}
```

### 2. Classify and Ingest Ticket
`POST /tickets/classify` (Requires `X-API-Key`)

**Request**:
```json
{
  "email": "I was charged twice for my subscription this month. Please check this."
}
```
**Response `201 Created`**:
```json
{
  "id": 12,
  "email": "I was charged twice for my subscription this month. Please check this.",
  "category": "billing",
  "urgency": "medium",
  "sentiment": "negative",
  "review_status": "pending",
  "status": "new",
  "created_at": "2026-11-24T15:21:03.196070+05:30",
  "updated_at": "2026-11-24T15:21:03.196070+05:30",
  "resolved_at": null
}
```

### 3. Generate Grounded AI Draft
`POST /tickets/{id}/generate-draft` (Requires `X-API-Key`)

Runs escalation policies, hybrid FAQ search, distance filtering ($\le 0.45$), and Ollama response generation.

**Response `200 OK` (Draft Generated)**:
```json
{
  "ticket_id": 12,
  "category": "billing",
  "urgency": "medium",
  "rag_status": "draft_generated",
  "draft": "Dear valued customer,\n\nThank you for reaching out regarding the duplicate charge on your subscription. To help us resolve this quickly, could you please provide the transaction dates and billing statement references for both charges?\n\nOnce received, our billing team will review the records and initiate any applicable refund.",
  "reason": null,
  "evidence": [
    {
      "source": "billing_faq.md",
      "category": "billing",
      "faq_number": 6,
      "distance": 0.2812
    }
  ],
  "review_status": "pending"
}
```

**Response `200 OK` (Escalation Triggered - e.g. Security / Fraud / Outage)**:
```json
{
  "ticket_id": 13,
  "category": "account",
  "urgency": "high",
  "rag_status": "escalation_required",
  "draft": null,
  "reason": "security_incident",
  "evidence": [],
  "review_status": "pending"
}
```

### 4. Human Agent Review
`PATCH /tickets/{id}/review` (Requires `X-API-Key`)

Allows an agent to approve (with optional edits) or reject an AI draft.

**Request (Approve)**:
```json
{
  "action": "approve",
  "response": "Edited or confirmed draft response text..."
}
```
**Response `200 OK`**:
```json
{
  "ticket_id": 12,
  "review_status": "approved",
  "rag_status": "draft_generated",
  "reviewed_response": "Edited or confirmed draft response text...",
  "status": "new"
}
```

### 5. Update Ticket Lifecycle Status
`PATCH /tickets/{id}/status` (Requires `X-API-Key`)

Enforces strict lifecycle state machine:
- `new` $\rightarrow$ `open`
- `open` $\rightarrow$ `in_progress`, `waiting_customer`, `resolved`
- `in_progress` $\rightarrow$ `waiting_customer`, `resolved`
- `waiting_customer` $\rightarrow$ `open`, `in_progress`, `resolved`
- `resolved` $\rightarrow$ `open`, `closed`

**Request**:
```json
{
  "status": "in_progress"
}
```

---

## Automated Test Suite

Run the full automated test suite:
```bash
pytest tests -v
```

### Active Test Results
- **Collected**: 96 tests
- **Passing**: 96 tests (100% pass rate)
- **Failing**: 0
- **Execution Time**: ~35 seconds

**Test Breakdown**:
- `tests/test_api_key.py`: 5 tests (API key validation, missing/invalid headers, health exemption, unconfigured fallback)
- `tests/test_api.py`: 18 tests (Endpoints, status transitions, lifecycle state machine, validation errors)
- `tests/test_database.py`: 1 test (PostgreSQL live connection and schema integrity)
- `tests/test_hybrid_retriever.py`: 4 tests (RRF scoring, distance preservation, adapter formatting)
- `tests/test_escalation_policy.py`: 6 tests (Security, fraud, critical outage keyword rules)
- `tests/test_classifier.py`: 5 tests (Laya category, urgency, sentiment classification)
- `tests/test_classifier_extended.py`: 10 tests (Extended customer ticket validation)
- `tests/test_urgency_policy.py`: 20 tests (Rule-based urgency classification)
- `tests/test_ingestion.py`: 4 tests (Markdown FAQ parsing and chunk metadata)
- `tests/test_retriever.py`: 5 tests (ChromaDB semantic retrieval and category filtering)
- `tests/test_vector_store.py`: 7 tests (Upsert, duplicate prevention, cosine search)
- `tests/test_embeddings.py`: 4 tests (SentenceTransformer embedding generation)
- `tests/test_response_generator.py`: 7 tests (Ollama generation, distance escalation, grounding rules)

---

## Helpdesk & CRM Integration Guide

This engine is designed to sit behind your existing customer touchpoints via lightweight webhooks:

### Inbound Flow
1. Customer submits a support form or sends an email to `support@yourcompany.com`.
2. Your CRM (Zendesk / Salesforce / custom backend) calls `POST /tickets/classify` with the raw text.
3. The response provides immediate triage data (`category`, `urgency`, `sentiment`) for routing to the proper queue.
4. Your CRM triggers `POST /tickets/{id}/generate-draft` to prepare a grounded response draft.

### Outbound Review Flow
1. Support agents view the ticket inside Zendesk or the provided Streamlit dashboard.
2. The agent inspects the AI draft and the exact FAQ chunk evidence used.
3. If approved, `PATCH /tickets/{id}/review` stores the verified response, which your CRM transmits to the customer.

---

## Safety Guarantees & Current Limitations

- **Draft-Only**: The system **never** sends emails directly to customers. Every generated response is stored as an `ai_draft` requiring human review.
- **Evidence Distance Guard**: Chunks with cosine distance $> 0.45$ are discarded. If zero chunks qualify, the system outputs `INSUFFICIENT_EVIDENCE` and flags the ticket for human escalation.
- **Unanswerable Query Limit**: Evaluation demonstrated that 7 of 18 unanswerable queries still receive false-positive chunks under a 0.45 distance threshold. Human review remains essential to prevent subtle misinformation on out-of-scope inquiries.
- **No Private Data Training**: Embeddings and models execute entirely on local compute; no customer emails or internal tickets are transmitted to external AI APIs.
