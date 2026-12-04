"""
Phase 4.1A — Universal Response Drafting & Safety-Aware Generation Tests.

Covers the 10 mandatory verification scenarios:
1. Normal password reset (Standard RAG).
2. High-urgency supported technical issue (High priority scheduling, Standard RAG, not escalated).
3. Account takeover (Safety-constrained, specialist escalation, safe acknowledgment).
4. Unauthorized financial transaction (Safety-constrained, suspected fraud, safe acknowledgment).
5. Critical production outage (Safety-constrained, critical outage, safe acknowledgment).
6. Unsupported general knowledge question (Fallback drafting, out-of-scope template).
7. Ambiguous customer message (Fallback drafting, clarification template).
8. Insufficient retrieval evidence (Fallback drafting, clarification template).
9. Ollama unavailable handling:
   - 9a: Safety-constrained incident falls back to safe template without delaying escalation.
   - 9b: Standard RAG raises TransientAIProcessingError to preserve genuine failure / retry states.
10. Human approval and rejection of sensitive response drafts:
   - Approving does NOT clear requires_escalation or auto-resolve ticket.
   - Rejecting marks review_status='rejected' while preserving escalation flag.
"""

from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient

import main
from models import Ticket
from services.ticket_service import (
    FALLBACK_TEMPLATES,
    SAFETY_TEMPLATES,
    TransientAIProcessingError,
    execute_rag_pipeline,
    process_claimed_ticket,
    validate_safety_constrained_draft,
)


client = TestClient(main.app)


# ---------------------------------------------------------------------------
# SCENARIO 1: NORMAL PASSWORD RESET (STANDARD RAG)
# ---------------------------------------------------------------------------

def test_scenario_1_normal_password_reset(monkeypatch):
    """Supported low-urgency password reset ticket produces Standard RAG draft."""
    mock_retriever = MagicMock()
    mock_retriever.retrieve.return_value = [
        {
            "id": "faq_1",
            "content": "To reset password, click Forgot Password on the login page.",
            "metadata": {"source": "account_faq.md", "category": "account"},
            "distance": 0.15,
        }
    ]

    mock_generator = MagicMock()
    mock_generator.generate.return_value = {
        "status": "draft_generated",
        "draft": "You can reset your password by clicking 'Forgot Password' on the login page.",
        "evidence": [{"source": "account_faq.md", "content": "To reset password..."}],
    }

    monkeypatch.setattr("services.ticket_service.get_hybrid_retriever", lambda: mock_retriever)
    monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_generator)

    result = execute_rag_pipeline(
        email="How do I reset my account password?",
        urgency="low",
        category="account",
    )

    assert result["requires_escalation"] is False
    assert result["escalation_reason"] is None
    assert result["response_strategy"] == "standard_rag"
    assert result["draft_origin"] == "llm"
    assert result["rag_status"] == "draft_generated"
    assert "Forgot Password" in result["draft"]
    assert len(result["evidence"]) == 1


# ---------------------------------------------------------------------------
# SCENARIO 2: HIGH-URGENCY SUPPORTED TECHNICAL ISSUE
# ---------------------------------------------------------------------------

def test_scenario_2_high_urgency_supported_technical_issue(monkeypatch):
    """
    High urgency determines scheduling priority (base_priority=30)
    but does NOT cause specialist escalation for standard technical issues.
    """
    mock_retriever = MagicMock()
    mock_retriever.retrieve.return_value = [
        {
            "id": "tech_1",
            "content": "Payment gateway error 500 resolution steps...",
            "metadata": {"source": "tech_faq.md", "category": "technical"},
            "distance": 0.20,
        }
    ]

    mock_generator = MagicMock()
    mock_generator.generate.return_value = {
        "status": "draft_generated",
        "draft": "For payment gateway error 500, please verify API credentials and retry.",
        "evidence": [{"source": "tech_faq.md", "content": "Resolution steps..."}],
    }

    monkeypatch.setattr("services.ticket_service.get_hybrid_retriever", lambda: mock_retriever)
    monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_generator)

    result = execute_rag_pipeline(
        email="Urgent: Payment gateway returns HTTP 500 error on checkout.",
        urgency="high",
        category="technical",
    )

    assert result["requires_escalation"] is False
    assert result["escalation_reason"] is None
    assert result["response_strategy"] == "standard_rag"
    assert result["draft_origin"] == "llm"
    assert "payment gateway" in result["draft"].lower()


# ---------------------------------------------------------------------------
# SCENARIO 3: ACCOUNT TAKEOVER (SAFETY-CONSTRAINED)
# ---------------------------------------------------------------------------

def test_scenario_3_account_takeover(monkeypatch):
    """Account takeover requires specialist escalation and produces a safe acknowledgment draft."""
    mock_generator = MagicMock()
    mock_generator.generate_constrained_acknowledgment.return_value = (
        "Thank you for contacting NovaDesk Support. We have received your security report "
        "and this ticket has been prioritized and marked for specialist review. "
        "Please follow recommended security precautions while awaiting review."
    )
    monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_generator)

    result = execute_rag_pipeline(
        email="Someone unauthorized accessed my account and changed the recovery email.",
        urgency="high",
        category="account",
    )

    assert result["requires_escalation"] is True
    assert result["escalation_reason"] == "security_incident"
    assert result["response_strategy"] == "safety_constrained"
    assert result["draft_origin"] == "llm"
    assert result["draft"] is not None
    assert len(result["draft"]) > 60

    # Safety assertions: no unsupported operational claims, no false confirmations
    draft_lower = result["draft"].lower()
    assert "specialist review" in draft_lower or "security" in draft_lower
    assert "specialist has been assigned" not in draft_lower
    assert "investigation has started" not in draft_lower
    assert "we have locked your account" not in draft_lower
    assert "your password has been reset" not in draft_lower
    assert "refund" not in draft_lower


# ---------------------------------------------------------------------------
# SCENARIO 4: UNAUTHORIZED FINANCIAL TRANSACTION (SAFETY-CONSTRAINED)
# ---------------------------------------------------------------------------

def test_scenario_4_unauthorized_financial_transaction(monkeypatch):
    """Suspected fraud requires specialist escalation and produces a safe acknowledgment draft."""
    mock_generator = MagicMock()
    mock_generator.generate_constrained_acknowledgment.return_value = (
        "Thank you for reaching out to NovaDesk Support. We have received your report "
        "regarding unauthorized transactions and escalated this to our Fraud Prevention team."
    )
    monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_generator)

    result = execute_rag_pipeline(
        email="I noticed a fraudulent transaction of $499 on my credit card statement.",
        urgency="high",
        category="billing",
    )

    assert result["requires_escalation"] is True
    assert result["escalation_reason"] == "suspected_fraud"
    assert result["response_strategy"] == "safety_constrained"
    assert result["draft"] is not None

    draft_lower = result["draft"].lower()
    assert "fraud" in draft_lower or "billing" in draft_lower
    assert "refund has been issued" not in draft_lower
    assert "we have refunded" not in draft_lower


# ---------------------------------------------------------------------------
# SCENARIO 5: CRITICAL PRODUCTION OUTAGE (SAFETY-CONSTRAINED)
# ---------------------------------------------------------------------------

def test_scenario_5_critical_production_outage(monkeypatch):
    """Critical production outage flags specialist escalation and produces safe acknowledgment."""
    mock_generator = MagicMock()
    mock_generator.generate_constrained_acknowledgment.return_value = (
        "Thank you for reporting this issue. We understand you are experiencing a critical outage. "
        "This ticket has been marked with urgent priority for technical review."
    )
    monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_generator)

    result = execute_rag_pipeline(
        email="Our entire production is down and all users are blocked from working.",
        urgency="high",
        category="technical",
    )

    assert result["requires_escalation"] is True
    assert result["escalation_reason"] == "critical_outage"
    assert result["response_strategy"] == "safety_constrained"
    assert result["draft"] is not None

    draft_lower = result["draft"].lower()
    assert "technical review" in draft_lower or "outage" in draft_lower
    assert "specialist has been assigned" not in draft_lower


# ---------------------------------------------------------------------------
# SCENARIO 6: UNSUPPORTED GENERAL KNOWLEDGE QUESTION (FALLBACK)
# ---------------------------------------------------------------------------

def test_scenario_6_unsupported_general_knowledge():
    """General knowledge query produces out-of-scope fallback template without invoking LLM."""
    result = execute_rag_pipeline(
        email="What is the capital of France and who won the world cup?",
        urgency="low",
        category="other",
    )

    assert result["requires_escalation"] is False
    assert result["escalation_reason"] == None
    assert result["response_strategy"] == "fallback"
    assert result["draft_origin"] == "template"
    assert "outside the scope of our supported" in result["draft"]


# ---------------------------------------------------------------------------
# SCENARIO 7: AMBIGUOUS CUSTOMER MESSAGE (FALLBACK)
# ---------------------------------------------------------------------------

def test_scenario_7_ambiguous_customer_message():
    """Vague or ultra-short message produces clarification fallback template."""
    result = execute_rag_pipeline(
        email="help me please",
        urgency="medium",
        category="technical",
    )

    assert result["requires_escalation"] is False
    assert result["escalation_reason"] == None
    assert result["response_strategy"] == "fallback"
    assert result["draft_origin"] == "template"
    assert "inquiry appears very brief or general" in result["draft"]


# ---------------------------------------------------------------------------
# SCENARIO 8: INSUFFICIENT RETRIEVAL EVIDENCE (FALLBACK)
# ---------------------------------------------------------------------------

def test_scenario_8_insufficient_retrieval_evidence(monkeypatch):
    """Unsupported question with distance > 0.45 produces insufficient-evidence fallback."""
    mock_retriever = MagicMock()
    mock_retriever.retrieve.return_value = [
        {
            "id": "billing_1",
            "content": "Payment via credit card and PayPal is accepted.",
            "metadata": {"source": "billing.md"},
            "distance": 0.85,  # Exceeds 0.45 max distance threshold
        }
    ]

    monkeypatch.setattr("services.ticket_service.get_hybrid_retriever", lambda: mock_retriever)

    result = execute_rag_pipeline(
        email="Can I pay my NovaDesk bill using Bitcoin cryptocurrency?",
        urgency="medium",
        category="billing",
    )

    assert result["requires_escalation"] is False
    assert result["escalation_reason"] == None
    assert result["response_strategy"] == "fallback"
    assert result["draft_origin"] == "template"
    assert "could not find specific documentation matching your inquiry" in result["draft"]


# ---------------------------------------------------------------------------
# SCENARIO 9: OLLAMA UNAVAILABLE HANDLING
# ---------------------------------------------------------------------------

def test_scenario_9a_ollama_unavailable_safety_incident_falls_back(monkeypatch):
    """
    When Ollama is unavailable during a security incident, the system must NOT fail
    or delay escalation, but immediately fall back to the safe deterministic template.
    """
    mock_generator = MagicMock()
    mock_generator.generate_constrained_acknowledgment.side_effect = Exception("Ollama connection refused")

    monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_generator)

    result = execute_rag_pipeline(
        email="Someone accessed my account without authorization.",
        urgency="high",
        category="account",
    )

    assert result["requires_escalation"] is True
    assert result["escalation_reason"] == "security_incident"
    assert result["response_strategy"] == "safety_constrained"
    assert result["draft_origin"] == "template"
    assert result["draft"] == SAFETY_TEMPLATES["security_incident"]


def test_scenario_9b_ollama_unavailable_standard_rag_raises_transient(monkeypatch):
    """
    When Ollama is unavailable during Standard RAG, TransientAIProcessingError is raised
    so the background worker can schedule retry backoff and preserve genuine failure states.
    """
    mock_retriever = MagicMock()
    mock_retriever.retrieve.return_value = [
        {
            "id": "faq_1",
            "content": "Invoice download steps...",
            "metadata": {"source": "billing.md"},
            "distance": 0.12,
        }
    ]

    mock_generator = MagicMock()
    mock_generator.generate.side_effect = Exception("Ollama service down 503")

    monkeypatch.setattr("services.ticket_service.get_hybrid_retriever", lambda: mock_retriever)
    monkeypatch.setattr("services.ticket_service.get_response_generator", lambda: mock_generator)

    with pytest.raises(TransientAIProcessingError) as exc_info:
        execute_rag_pipeline(
            email="How can I download my January invoice?",
            urgency="low",
            category="billing",
        )

    assert "temporarily unavailable" in str(exc_info.value)


# ---------------------------------------------------------------------------
# SCENARIO 10: HUMAN APPROVAL & REJECTION OF SENSITIVE DRAFTS
# ---------------------------------------------------------------------------

def test_scenario_10_approve_sensitive_draft_preserves_escalation(monkeypatch):
    """
    Approving a sensitive response draft must update review_status to 'approved'
    WITHOUT clearing requires_escalation or changing ticket status to 'resolved'.
    """
    fake_ticket = Ticket(
        id=777,
        email="Account takeover detected. Please help.",
        category="account",
        urgency="high",
        status="open",
        queue_status="completed",
        requires_escalation=True,
        escalation_reason="security_incident",
        response_strategy="safety_constrained",
        draft_origin="template",
        rag_status="draft_generated",
        ai_draft="Thank you for contacting NovaDesk Support. Your issue has been escalated to Security Operations.",
        review_status="pending",
    )

    fake_db = MagicMock()
    fake_db.get.return_value = fake_ticket

    main.app.dependency_overrides[main.get_db] = lambda: fake_db

    try:
        # Approve response
        response = client.patch(
            "/tickets/777/review",
            json={
                "action": "approve",
                "response": "Reviewed acknowledgment sent by agent.",
            },
        )
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)

    assert response.status_code == 200
    data = response.json()
    assert data["review_status"] == "approved"
    assert data["requires_escalation"] is True  # Escalation flag remains intact!
    assert data["escalation_reason"] == "security_incident"
    assert data["status"] == "open"  # Status is NOT auto-resolved!
    assert fake_ticket.reviewed_response == "Reviewed acknowledgment sent by agent."
    fake_db.commit.assert_called_once()


def test_scenario_10_reject_sensitive_draft_preserves_escalation():
    """
    Rejecting a sensitive response draft must update review_status to 'rejected'
    while preserving requires_escalation.
    """
    fake_ticket = Ticket(
        id=888,
        email="Detected fraudulent charge of $200 on my card.",
        category="billing",
        urgency="high",
        status="new",
        queue_status="completed",
        requires_escalation=True,
        escalation_reason="suspected_fraud",
        response_strategy="safety_constrained",
        draft_origin="template",
        rag_status="draft_generated",
        ai_draft="Your ticket has been escalated to Fraud Prevention.",
        review_status="pending",
    )

    fake_db = MagicMock()
    fake_db.get.return_value = fake_ticket

    main.app.dependency_overrides[main.get_db] = lambda: fake_db

    try:
        # Reject response
        response = client.patch(
            "/tickets/888/review",
            json={"action": "reject"},
        )
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)

    assert response.status_code == 200
    data = response.json()
    assert data["review_status"] == "rejected"
    assert data["requires_escalation"] is True  # Escalation flag preserved!
    assert data["escalation_reason"] == "suspected_fraud"
    assert fake_ticket.reviewed_response is None
    fake_db.commit.assert_called_once()


# ---------------------------------------------------------------------------
# SAFETY VALIDATOR ROBUSTNESS
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "draft,expected_valid",
    [
        (
            "Thank you for contacting NovaDesk Support. Please provide your password and CVV so we can unlock your account.",
            False,
        ),
        (
            "We have already refunded your money and issued a full credit to your account.",
            False,
        ),
        (
            "Our security team investigated and found that a hacker accessed your account.",
            False,
        ),
        (
            "A specialist has been assigned and is currently investigating your ticket.",
            False,
        ),
        (
            "Our fraud team has received your ticket and begun investigating the transactions.",
            False,
        ),
        (
            "We have received your security incident report and marked this ticket for specialist review.",
            True,
        ),
    ],
)
def test_safety_validator_catches_violations(draft, expected_valid):
    assert validate_safety_constrained_draft(draft) is expected_valid
