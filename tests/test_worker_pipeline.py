"""
Targeted Verification Tests for Phase 2:
Automated Background Ticket Processing & Persistent Priority Queue.

Covers:
1. Automatic Ticket Enqueuing on POST /tickets/classify.
2. Input validation prevention (invalid inputs never enter queue).
3. Background worker processing and draft generation.
4. Mandatory security escalation bypassing Ollama.
5. Bounded exponential retry backoff without blocking other queue items.
6. Max attempt exhaustion transitioning tickets to 'failed'.
7. Crash recovery watchdog (recover_abandoned_jobs).
8. Strict job ownership protection (JobOwnershipLostError on expired lease).
9. Controlled enqueue/retry endpoint (POST /tickets/{id}/generate-draft).
10. Queue monitoring endpoint (GET /tickets/queue/status).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient

import main
from database import get_db
from models import Ticket
from services.ticket_service import (
    JobOwnershipLostError,
    TicketAlreadyReviewedError,
    TicketNotFoundError,
    TransientAIProcessingError,
    execute_rag_pipeline,
    process_claimed_ticket,
)
from worker.scheduler import (
    SchedulerConfig,
    calculate_effective_priority,
    get_base_priority_for_urgency,
)
from worker.ticket_worker import (
    HeartbeatThread,
    TicketWorker,
    recover_abandoned_jobs,
)


client = TestClient(main.app)


# ---------------------------------------------------------------------------
# 1. AUTOMATIC TICKET ENQUEUING (POST /tickets/classify)
# ---------------------------------------------------------------------------

def test_classify_automatically_enqueues_ticket(monkeypatch):
    """
    POST /tickets/classify must automatically save the ticket as 'queued'
    with base_priority mapped from urgency, queued_at set, attempts=0, and max_attempts=3.
    """
    fake_db = MagicMock()
    saved_tickets = []

    def fake_add(ticket):
        saved_tickets.append(ticket)

    def fake_refresh(ticket):
        ticket.id = 9901

    fake_db.add.side_effect = fake_add
    fake_db.refresh.side_effect = fake_refresh

    monkeypatch.setattr(
        main,
        "classify_ticket",
        lambda email: {
            "category": "billing",
            "urgency": "high",
            "sentiment": "negative",
        },
    )

    def override_get_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_get_db

    try:
        response = client.post(
            "/tickets/classify",
            json={"email": "I have an urgent billing dispute about an unauthorized transaction."},
        )
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 201
    data = response.json()

    assert data["id"] == 9901
    assert data["queue_status"] == "queued"
    assert data["base_priority"] == 30  # High urgency -> 30
    assert data["attempts"] == 0
    assert data["max_attempts"] == 3
    assert data["queued_at"] is not None

    assert len(saved_tickets) == 1
    t = saved_tickets[0]
    assert t.queue_status == "queued"
    assert t.base_priority == 30
    assert t.attempts == 0
    assert t.max_attempts == 3
    fake_db.commit.assert_called_once()


def test_invalid_input_never_enqueued():
    """
    Inputs failing validation (e.g. empty, whitespace, meaningless characters)
    must return 422 and must never enter the database queue.
    """
    # Empty
    res1 = client.post("/tickets/classify", json={"email": ""})
    assert res1.status_code == 422

    # Whitespace only
    res2 = client.post("/tickets/classify", json={"email": "   \n\t   "})
    assert res2.status_code == 422

    # Meaningless gibberish / symbols
    res3 = client.post("/tickets/classify", json={"email": "@#$%^&*()"})
    assert res3.status_code == 422


# ---------------------------------------------------------------------------
# 2. WORKER PROCESSING & DRAFT GENERATION
# ---------------------------------------------------------------------------

def test_process_claimed_ticket_success(monkeypatch):
    """
    Worker processes an eligible claimed ticket, executes hybrid retrieval & LLM,
    and commits queue_status='completed' with draft and evidence.
    """
    fake_db = MagicMock()
    fake_ticket = Ticket(
        id=501,
        email="How do I update my billing email?",
        category="billing",
        urgency="low",
        review_status="pending",
        queue_status="processing",
        locked_by="worker-1",
        attempts=1,
    )
    fake_db.get.return_value = fake_ticket

    # Mock execute_rag_pipeline to avoid external dependencies
    monkeypatch.setattr(
        "services.ticket_service.execute_rag_pipeline",
        lambda email, urgency, category="other": {
            "requires_escalation": False,
            "is_escalated": False,
            "escalation_reason": None,
            "response_strategy": "standard_rag",
            "draft_origin": "llm",
            "rag_status": "draft_generated",
            "draft": "You can update your billing email in account settings.",
            "evidence": [{"source": "billing_faq.md", "content": "Update email in settings."}],
        },
    )

    update_exec_mock = MagicMock()
    update_exec_mock.rowcount = 1
    fake_db.execute.return_value = update_exec_mock

    result = process_claimed_ticket(
        db=fake_db,
        ticket_id=501,
        worker_id="worker-1",
        claimed_attempts=1,
    )

    assert result["ticket_id"] == 501
    assert result["queue_status"] == "completed"
    assert result["rag_status"] == "draft_generated"
    assert "billing email" in result["draft"]
    fake_db.commit.assert_called_once()


# ---------------------------------------------------------------------------
# 3. MANDATORY SECURITY ESCALATION
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "email,urgency,expected_reason",
    [
        (
            "Someone accessed my account without permission and changed my password.",
            "high",
            "security_incident",
        ),
        (
            "Detected unauthorized transactions on my company credit card.",
            "high",
            "suspected_fraud",
        ),
        (
            "Account takeover detected; urgent assistance needed.",
            "high",
            "security_incident",
        ),
    ],
)
def test_mandatory_security_escalation_bypasses_ollama(
    monkeypatch, email, urgency, expected_reason
):
    """
    Security and fraud incidents (TC49, TC50, TC52) must be recognized by escalation policy
    and transition with mandatory specialist escalation and a safety-constrained acknowledgment draft.
    """
    retriever_mock = MagicMock(side_effect=AssertionError("Retriever must not run"))

    monkeypatch.setattr("services.ticket_service.get_hybrid_retriever", retriever_mock)

    result = execute_rag_pipeline(email=email, urgency=urgency)

    assert result["requires_escalation"] is True
    assert result["escalation_reason"] == expected_reason
    assert result["response_strategy"] == "safety_constrained"
    assert result["draft"] is not None
    assert len(result["draft"]) > 50

    retriever_mock.assert_not_called()


# ---------------------------------------------------------------------------
# 4. BOUNDED EXPONENTIAL RETRY BACKOFF & MAX ATTEMPTS
# ---------------------------------------------------------------------------

def test_worker_transient_failure_schedules_retry(monkeypatch):
    """
    When processing fails before max_attempts, the worker schedules a bounded retry
    with next_retry_at without blocking other tickets.
    """
    worker = TicketWorker(
        worker_id="test-worker",
        base_retry_delay_seconds=10,
        initialize_components=False,
    )

    # Mock process_claimed_ticket to raise transient error
    monkeypatch.setattr(
        "worker.ticket_worker.process_claimed_ticket",
        MagicMock(side_effect=TransientAIProcessingError("Ollama timeout")),
    )

    release_mock = MagicMock()
    monkeypatch.setattr("worker.ticket_worker.release_failed_ticket", release_mock)

    ticket_claim = {
        "id": 701,
        "category": "technical",
        "urgency": "medium",
        "base_priority": 20,
        "attempts": 1,
        "max_attempts": 3,
    }

    # Process single ticket
    success = worker.process_single_ticket(ticket_claim)

    assert success is False
    release_mock.assert_called_once()
    kwargs = release_mock.call_args.kwargs
    assert kwargs["ticket_id"] == 701
    assert "Processing error" in kwargs["error_message"]
    assert kwargs["next_retry_at"] is not None
    # 10 * 2^(1-1) = 10s delay
    expected_delay = 10
    delta = (kwargs["next_retry_at"] - datetime.now(timezone.utc)).total_seconds()
    assert abs(delta - expected_delay) < 2


def test_worker_exhausted_attempts_marks_failed(monkeypatch):
    """
    When attempts >= max_attempts, worker marks ticket as 'failed' with next_retry_at=None.
    """
    worker = TicketWorker(
        worker_id="test-worker",
        initialize_components=False,
    )

    monkeypatch.setattr(
        "worker.ticket_worker.process_claimed_ticket",
        MagicMock(side_effect=RuntimeError("Permanent inference failure")),
    )

    release_mock = MagicMock()
    monkeypatch.setattr("worker.ticket_worker.release_failed_ticket", release_mock)

    ticket_claim = {
        "id": 702,
        "category": "technical",
        "urgency": "high",
        "base_priority": 30,
        "attempts": 3,
        "max_attempts": 3,
    }

    success = worker.process_single_ticket(ticket_claim)

    assert success is False
    release_mock.assert_called_once()
    kwargs = release_mock.call_args.kwargs
    assert kwargs["ticket_id"] == 702
    assert "Max attempts (3) exhausted" in kwargs["error_message"]
    assert kwargs["next_retry_at"] is None


# ---------------------------------------------------------------------------
# 5. WATCHDOG CRASH RECOVERY
# ---------------------------------------------------------------------------

def test_recover_abandoned_jobs():
    """
    recover_abandoned_jobs recovers tickets abandoned in 'processing' by crashed workers.
    """
    fake_db = MagicMock()
    exec_mock = MagicMock()
    # First query (requeue) returns IDs [801]
    # Second query (fail) returns IDs [802]
    exec_mock.scalars.side_effect = [
        MagicMock(all=lambda: [801]),
        MagicMock(all=lambda: [802]),
    ]
    fake_db.execute.return_value = exec_mock

    recovered = recover_abandoned_jobs(fake_db, lease_timeout_seconds=120)

    assert recovered == 2
    fake_db.commit.assert_called_once()


# ---------------------------------------------------------------------------
# 6. JOB OWNERSHIP PROTECTION
# ---------------------------------------------------------------------------

def test_job_ownership_lost_prevents_persistence(monkeypatch):
    """
    If a worker tries to persist a ticket whose lease expired or was re-claimed
    (rowcount == 0), JobOwnershipLostError is raised and changes are rolled back.
    """
    fake_db = MagicMock()
    fake_ticket = Ticket(
        id=901,
        email="Test request",
        category="account",
        urgency="low",
        review_status="pending",
        queue_status="processing",
        locked_by="worker-1",
        attempts=1,
    )
    fake_db.get.return_value = fake_ticket

    monkeypatch.setattr(
        "services.ticket_service.execute_rag_pipeline",
        lambda email, urgency, category="other": {
            "requires_escalation": False,
            "is_escalated": False,
            "escalation_reason": None,
            "response_strategy": "standard_rag",
            "draft_origin": "llm",
            "rag_status": "draft_generated",
            "draft": "Test response",
            "evidence": [],
        },
    )

    # Simulate zero rows updated because lease was stolen
    exec_mock = MagicMock()
    exec_mock.rowcount = 0
    fake_db.execute.return_value = exec_mock

    with pytest.raises(JobOwnershipLostError):
        process_claimed_ticket(
            db=fake_db,
            ticket_id=901,
            worker_id="worker-1",
            claimed_attempts=1,
        )

    fake_db.rollback.assert_called_once()


# ---------------------------------------------------------------------------
# 7. CONTROLLED ENQUEUE / RETRY ENDPOINT
# ---------------------------------------------------------------------------

def test_generate_draft_endpoint_idempotency_and_retry():
    """
    Verify POST /tickets/{id}/generate-draft behavior across all queue statuses.
    """
    fake_db = MagicMock()

    # Case 1: Already reviewed -> 409
    t_reviewed = Ticket(id=1, review_status="approved", queue_status="completed")
    fake_db.get.return_value = t_reviewed

    def override_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_db

    try:
        res1 = client.post("/tickets/1/generate-draft")
        assert res1.status_code == 409

        # Case 2: Already completed -> 200 with draft
        t_completed = Ticket(
            id=2,
            review_status="pending",
            queue_status="completed",
            rag_status="draft_generated",
            ai_draft="Existing draft",
            category="billing",
            urgency="low",
            rag_evidence=[],
        )
        fake_db.get.return_value = t_completed
        res2 = client.post("/tickets/2/generate-draft")
        assert res2.status_code == 200
        assert res2.json()["draft"] == "Existing draft"

        # Case 3: Already escalated -> 200 with escalation notice
        t_escalated = Ticket(
            id=3,
            review_status="pending",
            queue_status="escalated",
            rag_status="escalation_required",
            ai_draft=None,
            category="technical",
            urgency="high",
            rag_evidence=[],
        )
        fake_db.get.return_value = t_escalated
        res3 = client.post("/tickets/3/generate-draft")
        assert res3.status_code == 200
        assert res3.json()["queue_status"] == "escalated"

        # Case 4: Queued / Processing -> 200 with active message
        t_queued = Ticket(
            id=4,
            review_status="pending",
            queue_status="queued",
            category="account",
            urgency="medium",
            rag_status=None,
            ai_draft=None,
            rag_evidence=[],
        )
        fake_db.get.return_value = t_queued
        res4 = client.post("/tickets/4/generate-draft")
        assert res4.status_code == 200
        assert "currently queued" in res4.json()["message"]

        # Case 5: Failed -> re-enqueues ticket
        t_failed = Ticket(
            id=5,
            review_status="pending",
            queue_status="failed",
            category="account",
            urgency="high",
            base_priority=30,
            rag_status=None,
            ai_draft=None,
            rag_evidence=[],
            attempts=3,
        )
        fake_db.get.return_value = t_failed
        res5 = client.post("/tickets/5/generate-draft")
        assert res5.status_code == 200
        assert res5.json()["queue_status"] == "queued"
        assert t_failed.queue_status == "queued"
        assert t_failed.attempts == 0

    finally:
        main.app.dependency_overrides.pop(get_db, None)


# ---------------------------------------------------------------------------
# 8. QUEUE MONITORING ENDPOINT (GET /tickets/queue/status)
# ---------------------------------------------------------------------------

def test_queue_status_monitoring_endpoint():
    """
    GET /tickets/queue/status returns aggregated queue metrics and active queue items.
    """
    fake_db = MagicMock()

    # Mock count queries
    fake_counts = [
        ("queued", 5),
        ("processing", 2),
        ("completed", 10),
        ("escalated", 1),
        ("failed", 0),
        ("not_queued", 0),
    ]
    exec_mock = MagicMock()
    exec_mock.all.return_value = fake_counts
    fake_db.execute.return_value = exec_mock

    # Mock active tickets
    now = datetime.now(timezone.utc)
    t1 = Ticket(
        id=101,
        category="billing",
        urgency="high",
        base_priority=30,
        queue_status="queued",
        queued_at=now - timedelta(minutes=5),
        attempts=0,
        max_attempts=3,
        locked_by=None,
        next_retry_at=None,
    )
    fake_db.scalars.return_value.all.return_value = [t1]

    def override_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_db

    try:
        response = client.get("/tickets/queue/status")
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    data = response.json()

    assert "summary" in data
    assert data["summary"]["queued"] == 5
    assert data["summary"]["processing"] == 2
    assert data["summary"]["completed"] == 10
    assert data["summary"]["total"] == 18

    assert "scheduler_config" in data
    assert data["scheduler_config"]["priority_weights"] == {"high": 30, "medium": 20, "low": 10}
    assert data["scheduler_config"]["aging_interval_seconds"] == 30
    assert data["scheduler_config"]["aging_step_points"] == 5
    assert data["scheduler_config"]["default_max_attempts"] == 3

    assert data["active_queue_count"] == 1
    assert data["active_items"][0]["id"] == 101
    assert data["active_items"][0]["effective_priority"] >= 30
