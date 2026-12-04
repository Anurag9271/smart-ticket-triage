
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

import main
from database import get_db


client = TestClient(main.app)


# --------------------------------------------------
# Health endpoint tests
# --------------------------------------------------

def test_health_endpoint():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


# --------------------------------------------------
# Ticket classification endpoint tests
# --------------------------------------------------

def test_classify_ticket_saves_record(monkeypatch):
    fake_db = MagicMock()

    fake_db_ticket = MagicMock()
    fake_db_ticket.id = 123
    fake_db_ticket.email = "I was charged twice."
    fake_db_ticket.category = "billing"
    fake_db_ticket.urgency = "medium"
    fake_db_ticket.sentiment = "negative"
    fake_db_ticket.review_status = "pending"
    fake_db_ticket.status = "new"
    fake_db_ticket.created_at = datetime.now(timezone.utc)
    fake_db_ticket.updated_at = datetime.now(timezone.utc)
    fake_db_ticket.resolved_at = None

    def fake_add(ticket):
        fake_db_ticket.email = ticket.email
        fake_db_ticket.category = ticket.category
        fake_db_ticket.urgency = ticket.urgency
        fake_db_ticket.sentiment = ticket.sentiment

    def fake_refresh(ticket):
        ticket.id = 123
        ticket.review_status = "pending"
        ticket.status = "new"
        ticket.created_at = datetime.now(timezone.utc)
        ticket.updated_at = datetime.now(timezone.utc)
        ticket.resolved_at = None

    fake_db.add.side_effect = fake_add
    fake_db.refresh.side_effect = fake_refresh

    monkeypatch.setattr(
        main,
        "classify_ticket",
        lambda email: {
            "category": "billing",
            "urgency": "medium",
            "sentiment": "negative",
        },
    )

    def override_get_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_get_db

    try:
        response = client.post(
            "/tickets/classify",
            json={"email": "I was charged twice."},
        )
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 201
    assert response.json()["id"] == 123
    assert response.json()["category"] == "billing"
    assert response.json()["review_status"] == "pending"
    assert response.json()["status"] == "new"

    fake_db.add.assert_called_once()
    fake_db.commit.assert_called_once()
    fake_db.refresh.assert_called_once()


def test_missing_email_returns_422():
    response = client.post("/tickets/classify", json={})

    assert response.status_code == 422


def test_empty_email_returns_422():
    response = client.post(
        "/tickets/classify",
        json={"email": ""},
    )

    assert response.status_code == 422


def test_whitespace_email_returns_422():
    response = client.post(
        "/tickets/classify",
        json={"email": "   "},
    )

    assert response.status_code == 422


# --------------------------------------------------
# List tickets endpoint tests
# --------------------------------------------------

def test_list_tickets_returns_paginated_results(monkeypatch):
    fake_db = MagicMock()

    fake_ticket = MagicMock()
    fake_ticket.id = 1
    fake_ticket.email = "I was charged twice."
    fake_ticket.category = "billing"
    fake_ticket.urgency = "medium"
    fake_ticket.sentiment = "negative"
    fake_ticket.review_status = "pending"
    fake_ticket.status = "new"
    fake_ticket.created_at = datetime.now(timezone.utc)
    fake_ticket.updated_at = datetime.now(timezone.utc)
    fake_ticket.resolved_at = None

    fake_db.scalar.return_value = 1
    fake_db.scalars.return_value.all.return_value = [fake_ticket]

    def override_get_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_get_db

    try:
        response = client.get("/tickets?limit=10&offset=0")
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200

    data = response.json()

    assert data["total"] == 1
    assert data["limit"] == 10
    assert data["offset"] == 0
    assert len(data["tickets"]) == 1
    assert data["tickets"][0]["category"] == "billing"
    assert data["tickets"][0]["status"] == "new"


# --------------------------------------------------
# Ticket lifecycle test helpers
# --------------------------------------------------

def create_fake_ticket(status="new"):
    """Create a fake ticket with lifecycle fields."""

    now = datetime.now(timezone.utc)

    return SimpleNamespace(
        id=123,
        email="I was charged twice.",
        category="billing",
        urgency="medium",
        sentiment="negative",
        review_status="pending",
        status=status,
        created_at=now,
        updated_at=now,
        resolved_at=now if status == "resolved" else None,
    )


def make_status_request(ticket, new_status):
    """Send a status update request using a mocked database."""

    fake_db = MagicMock()
    fake_db.get.return_value = ticket

    def fake_refresh(refreshed_ticket):
        refreshed_ticket.updated_at = datetime.now(timezone.utc)

        # Simulate the database returning a resolution timestamp.
        if (
            refreshed_ticket.status == "resolved"
            and refreshed_ticket.resolved_at is not None
        ):
            refreshed_ticket.resolved_at = datetime.now(timezone.utc)

    fake_db.refresh.side_effect = fake_refresh

    def override_get_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_get_db

    try:
        response = client.patch(
            f"/tickets/{ticket.id}/status",
            json={"status": new_status},
        )
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    return response, fake_db


# --------------------------------------------------
# Ticket lifecycle endpoint tests
# --------------------------------------------------

def test_new_ticket_can_be_opened():
    ticket = create_fake_ticket(status="new")

    response, fake_db = make_status_request(ticket, "open")

    assert response.status_code == 200
    assert response.json()["status"] == "open"

    fake_db.commit.assert_called_once()
    fake_db.refresh.assert_called_once()


def test_open_ticket_can_be_in_progress():
    ticket = create_fake_ticket(status="open")

    response, fake_db = make_status_request(ticket, "in_progress")

    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"

    fake_db.commit.assert_called_once()


def test_ticket_can_be_resolved():
    ticket = create_fake_ticket(status="open")

    response, fake_db = make_status_request(ticket, "resolved")

    assert response.status_code == 200
    assert response.json()["status"] == "resolved"
    assert response.json()["resolved_at"] is not None

    fake_db.commit.assert_called_once()


def test_resolved_ticket_can_be_reopened():
    ticket = create_fake_ticket(status="resolved")

    response, fake_db = make_status_request(ticket, "open")

    assert response.status_code == 200
    assert response.json()["status"] == "open"
    assert response.json()["resolved_at"] is None

    fake_db.commit.assert_called_once()


def test_invalid_status_transition_returns_409():
    ticket = create_fake_ticket(status="new")

    response, fake_db = make_status_request(ticket, "resolved")

    assert response.status_code == 409

    fake_db.commit.assert_not_called()


def test_nonexistent_ticket_returns_404():
    fake_db = MagicMock()
    fake_db.get.return_value = None

    def override_get_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_get_db

    try:
        response = client.patch(
            "/tickets/999/status",
            json={"status": "open"},
        )
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 404

    fake_db.commit.assert_not_called()


def test_invalid_status_value_returns_422():
    response = client.patch(
        "/tickets/123/status",
        json={"status": "pending"},
    )

    assert response.status_code == 422


def test_same_status_update_is_idempotent():
    ticket = create_fake_ticket(status="new")

    response, fake_db = make_status_request(ticket, "new")

    assert response.status_code == 200
    assert response.json()["status"] == "new"

    fake_db.commit.assert_not_called()




# --------------------------------------------------
# ESCALATION AND HYBRID RAG SERVICE & API TESTS
# --------------------------------------------------

def create_rag_test_ticket(
    email,
    urgency="medium",
    category="account",
):
    """Create a ticket suitable for draft-generation tests."""

    ticket = create_fake_ticket(status="new")

    ticket.email = email
    ticket.urgency = urgency
    ticket.category = category

    ticket.queue_status = "not_queued"
    ticket.base_priority = None
    ticket.rag_status = None
    ticket.ai_draft = None
    ticket.rag_evidence = []
    ticket.reviewed_response = None

    return ticket


def make_rag_request(ticket):
    """
    Create a mocked database dependency for
    the generate-draft endpoint.
    """

    fake_db = MagicMock()
    fake_db.get.return_value = ticket

    def override_get_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_get_db

    try:
        response = client.post(
            f"/tickets/{ticket.id}/generate-draft"
        )
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    return response, fake_db


def test_generate_draft_enqueues_unprocessed_ticket():
    """
    Calling generate-draft on an unqueued ticket enqueues it for background processing.
    """
    ticket = create_rag_test_ticket(
        email="I need assistance with my monthly invoice.",
        urgency="medium",
        category="billing",
    )
    ticket.queue_status = "not_queued"

    response, fake_db = make_rag_request(ticket)

    assert response.status_code == 200
    data = response.json()
    assert data["ticket_id"] == ticket.id
    assert data["queue_status"] == "queued"
    assert "queued for background AI response generation" in data["message"]
    fake_db.commit.assert_called_once()


def test_generate_draft_idempotent_when_completed():
    """
    Calling generate-draft on an already completed ticket returns existing draft.
    """
    ticket = create_rag_test_ticket(
        email="I was charged twice.",
        urgency="medium",
        category="billing",
    )
    ticket.queue_status = "completed"
    ticket.rag_status = "draft_generated"
    ticket.ai_draft = "Refund initiated."
    ticket.rag_evidence = [{"source": "faq.md"}]

    response, fake_db = make_rag_request(ticket)

    assert response.status_code == 200
    data = response.json()
    assert data["queue_status"] == "completed"
    assert data["draft"] == "Refund initiated."
    fake_db.commit.assert_not_called()


def test_generate_draft_idempotent_when_escalated():
    """
    Calling generate-draft on an escalated ticket returns escalation status.
    """
    ticket = create_rag_test_ticket(
        email="Unauthorized transaction detected.",
        urgency="high",
        category="billing",
    )
    ticket.queue_status = "escalated"
    ticket.rag_status = "escalation_required"
    ticket.ai_draft = None

    response, fake_db = make_rag_request(ticket)

    assert response.status_code == 200
    data = response.json()
    assert data["queue_status"] == "escalated"
    assert data["rag_status"] == "escalation_required"
    assert data["draft"] is None
    fake_db.commit.assert_not_called()


def test_generate_draft_reports_active_processing():
    """
    Calling generate-draft while queued or processing returns active notification.
    """
    ticket = create_rag_test_ticket(
        email="Pending request.",
        urgency="low",
    )
    ticket.queue_status = "processing"

    response, fake_db = make_rag_request(ticket)

    assert response.status_code == 200
    data = response.json()
    assert data["queue_status"] == "processing"
    assert "currently queued or being processed" in data["message"]
    fake_db.commit.assert_not_called()


def test_security_ticket_escalates_without_rag_service(monkeypatch):
    """
    Security incidents must be flagged for specialist escalation and receive a
    safety-constrained acknowledgment draft without running hybrid retrieval.
    """
    import services.ticket_service as ts

    retriever_mock = MagicMock(
        side_effect=AssertionError("Hybrid retrieval must not run.")
    )
    generator_mock = MagicMock()
    generator_mock.generate_constrained_acknowledgment.return_value = None

    monkeypatch.setattr(ts, "get_hybrid_retriever", retriever_mock)
    monkeypatch.setattr(ts, "get_response_generator", lambda: generator_mock)

    result = ts.execute_rag_pipeline(
        email="Someone accessed my account without permission.",
        urgency="high",
    )

    assert result["requires_escalation"] is True
    assert result["escalation_reason"] == "security_incident"
    assert result["response_strategy"] == "safety_constrained"
    assert result["draft"] is not None
    assert "specialist review" in result["draft"].lower()

    retriever_mock.assert_not_called()


def test_critical_outage_escalates_without_rag_service(monkeypatch):
    """Critical outages must flag specialist escalation and generate safe acknowledgment."""
    import services.ticket_service as ts

    retriever_mock = MagicMock(
        side_effect=AssertionError("Hybrid retrieval must not run.")
    )
    generator_mock = MagicMock()
    generator_mock.generate_constrained_acknowledgment.return_value = None
    monkeypatch.setattr(ts, "get_hybrid_retriever", retriever_mock)
    monkeypatch.setattr(ts, "get_response_generator", lambda: generator_mock)

    result = ts.execute_rag_pipeline(
        email="Our entire service is down.",
        urgency="high",
    )

    assert result["requires_escalation"] is True
    assert result["escalation_reason"] == "critical_outage"
    assert result["response_strategy"] == "safety_constrained"
    assert result["draft"] is not None
    assert "technical review" in result["draft"].lower()

    retriever_mock.assert_not_called()


def test_normal_billing_ticket_generates_draft_service(monkeypatch):
    """
    Routine tickets should use hybrid retrieval,
    the adapter, and response generation in execute_rag_pipeline.
    """
    import services.ticket_service as ts

    hybrid_results = [
        {
            "id": "billing_faq.md_1",
            "content": "Contact support about duplicate charges.",
            "metadata": {
                "source": "billing_faq.md",
                "category": "billing",
                "question": "How are duplicate charges handled?",
            },
            "distance": 0.17,
            "rrf_score": 0.03,
            "bm25_score": 5.0,
            "sources": ["semantic", "bm25"],
        }
    ]

    retriever = MagicMock()
    retriever.retrieve.return_value = hybrid_results

    generator = MagicMock()
    generator.generate.return_value = {
        "status": "draft_generated",
        "draft": "Please contact support so we can investigate the duplicate charge.",
        "reason": None,
        "evidence": [
            {
                "content": hybrid_results[0]["content"],
                "source": "billing_faq.md",
                "category": "billing",
                "distance": 0.17,
            }
        ],
    }

    monkeypatch.setattr(ts, "get_hybrid_retriever", lambda: retriever)
    monkeypatch.setattr(ts, "get_response_generator", lambda: generator)

    result = ts.execute_rag_pipeline(
        email="I was charged twice for my subscription.",
        urgency="medium",
    )

    assert result["is_escalated"] is False
    assert result["rag_status"] == "draft_generated"
    assert result["draft"] is not None
    assert len(result["evidence"]) == 1

    retriever.retrieve.assert_called_once_with(
        query="I was charged twice for my subscription.",
        top_k=5,
        candidate_k=10,
    )
    generator.generate.assert_called_once()


def test_escalated_ticket_cannot_be_approved():
    """
    An escalated ticket without an AI draft
    must not be approved as a generated response.
    """

    ticket = create_rag_test_ticket(
        email="Our entire service is down.",
        urgency="high",
        category="technical",
    )

    ticket.rag_status = "escalation_required"

    fake_db = MagicMock()
    fake_db.get.return_value = ticket

    def override_get_db():
        yield fake_db

    main.app.dependency_overrides[get_db] = override_get_db

    try:
        response = client.patch(
            f"/tickets/{ticket.id}/review",
            json={"action": "approve"},
        )
    finally:
        main.app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 409
    fake_db.commit.assert_not_called()
