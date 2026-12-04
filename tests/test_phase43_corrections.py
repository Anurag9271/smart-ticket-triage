"""
Phase 4.3 Targeted Verification Suite:
1. Reclassification before response regeneration (rejected outage -> high urgency, priority 30, critical_outage).
2. Normal rejected ticket regeneration & preservation of prior mandatory escalation flags.
3. Protection of approved tickets & blocking duplicate active regeneration requests.
4. Incident-specific dashboard escalation warnings (security_incident, suspected_fraud, critical_outage, unknown).
5. Removal of unsupported outage notification/status-channel promises & safety validator enforcement.
6. Human approval remaining independent of specialist escalation and customer ticket resolution.
"""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import main
from dashboard.queue_helpers import format_escalation_warning_banner
from models import Ticket
from services.ticket_service import (
    SAFETY_TEMPLATES,
    inspect_safety_constrained_draft,
    validate_safety_constrained_draft,
)


client = TestClient(main.app)


# ===========================================================================
# 1-4. RECLASSIFICATION ON REGENERATION, ATOMICITY & PROTECTIONS
# ===========================================================================

class TestRegenerationReclassification:
    def test_rejected_outage_ticket_reclassifies_to_high_priority_and_escalates(self, monkeypatch):
        """
        Simulate Ticket #3 originally classified as technical/medium/priority=20/requires_escalation=False
        and rejected. Requesting regeneration must reevaluate classification, urgency, priority,
        and escalation atomically before requeuing, while preserving ID, email, status, and old draft.
        """
        outage_email = (
            "Our production service is completely down. All our employees are unable to access "
            "the application, and our business operations have stopped. Please help us urgently."
        )
        ticket = Ticket(
            id=3001,
            email=outage_email,
            category="technical",
            urgency="medium",
            sentiment="negative",
            base_priority=20,
            review_status="rejected",
            reviewed_response=None,
            queue_status="completed",
            ai_draft="Old rejected fallback draft",
            rag_status="draft_generated",
            requires_escalation=False,
            escalation_reason=None,
            response_strategy="fallback",
            draft_origin="template",
            status="new",
            attempts=1,
            max_attempts=3,
        )

        # Avoid invoking full transformer checkpoint; real policy rules run through classify_ticket
        monkeypatch.setattr(
            "main.classify_ticket",
            lambda email: {
                "category": "technical",
                "urgency": "high",
                "sentiment": "negative",
            },
        )

        fake_db = MagicMock()
        fake_db.get.return_value = ticket
        main.app.dependency_overrides[main.get_db] = lambda: fake_db

        try:
            resp = client.post("/tickets/3001/generate-draft")
            assert resp.status_code == 200
            data = resp.json()

            assert data["ticket_id"] == 3001
            assert data["category"] == "technical"
            assert data["urgency"] == "high"
            assert data["base_priority"] == 30
            assert data["requires_escalation"] is True
            assert data["escalation_reason"] == "critical_outage"
            assert data["review_status"] == "pending"
            assert data["queue_status"] == "queued"
            # Preserved previous draft, ID, customer message, and lifecycle status
            assert data["draft"] == "Old rejected fallback draft"
            assert ticket.id == 3001
            assert ticket.email == outage_email
            assert ticket.status == "new"
            assert ticket.attempts == 0
            fake_db.commit.assert_called_once()

            # Duplicate active regeneration request is blocked cleanly
            dup_resp = client.post("/tickets/3001/generate-draft")
            assert dup_resp.status_code == 200
            assert "currently queued or being processed" in dup_resp.json()["message"]
            fake_db.commit.assert_called_once()

            # Reviewing while queued is blocked
            rev_resp = client.patch("/tickets/3001/review", json={"action": "approve"})
            assert rev_resp.status_code == 409

        finally:
            main.app.dependency_overrides.pop(main.get_db, None)

    def test_normal_rejected_ticket_regenerates_and_preserves_prior_escalation(self, monkeypatch):
        """
        Normal rejected tickets can be regenerated cleanly, and any existing mandatory escalation flag
        on a ticket is never silently cleared during reevaluation.
        """
        ticket = Ticket(
            id=3002,
            email="Please explain how to update my profile display name.",
            category="account",
            urgency="low",
            sentiment="neutral",
            base_priority=10,
            review_status="rejected",
            queue_status="completed",
            ai_draft="Rejected normal draft",
            requires_escalation=True,
            escalation_reason="security_incident",
            status="open",
        )

        monkeypatch.setattr(
            "main.classify_ticket",
            lambda email: {"category": "account", "urgency": "low", "sentiment": "neutral"},
        )

        fake_db = MagicMock()
        fake_db.get.return_value = ticket
        main.app.dependency_overrides[main.get_db] = lambda: fake_db

        try:
            resp = client.post("/tickets/3002/generate-draft")
            assert resp.status_code == 200
            data = resp.json()
            assert data["review_status"] == "pending"
            assert data["queue_status"] == "queued"
            assert data["requires_escalation"] is True
            assert data["escalation_reason"] == "security_incident"
            assert data["draft"] == "Rejected normal draft"
            assert ticket.status == "open"
            fake_db.commit.assert_called_once()
        finally:
            main.app.dependency_overrides.pop(main.get_db, None)

    def test_regeneration_rolls_back_atomically_on_classification_error(self, monkeypatch):
        """If reevaluation fails before requeuing, DB rolls back and review_status/queue_status stay unchanged."""
        ticket = Ticket(
            id=3003,
            email="My production service is down.",
            category="technical",
            urgency="medium",
            base_priority=20,
            review_status="rejected",
            queue_status="completed",
            ai_draft="Preserved draft",
        )
        monkeypatch.setattr(
            "main.classify_ticket",
            MagicMock(side_effect=RuntimeError("Classifier failure")),
        )

        fake_db = MagicMock()
        fake_db.get.return_value = ticket
        main.app.dependency_overrides[main.get_db] = lambda: fake_db

        try:
            resp = client.post("/tickets/3003/generate-draft")
            assert resp.status_code == 500
            fake_db.rollback.assert_called_once()
            fake_db.commit.assert_not_called()
            assert ticket.review_status == "rejected"
            assert ticket.queue_status == "completed"
        finally:
            main.app.dependency_overrides.pop(main.get_db, None)

    def test_approved_ticket_remains_protected(self):
        ticket = Ticket(
            id=3004,
            email="Invoice question",
            review_status="approved",
            reviewed_response="Approved text",
            queue_status="completed",
            ai_draft="Draft",
        )
        fake_db = MagicMock()
        fake_db.get.return_value = ticket
        main.app.dependency_overrides[main.get_db] = lambda: fake_db

        try:
            resp = client.post("/tickets/3004/generate-draft")
            assert resp.status_code == 409
            fake_db.commit.assert_not_called()
        finally:
            main.app.dependency_overrides.pop(main.get_db, None)


# ===========================================================================
# 5. INCIDENT-SPECIFIC DASHBOARD ESCALATION WARNINGS
# ===========================================================================

class TestEscalationWarningBanners:
    def test_escalation_warnings_match_incident_types(self):
        sec_banner = format_escalation_warning_banner("security_incident")
        assert "`security_incident`" in sec_banner
        assert "underlying security incident" in sec_banner
        assert "does not clear this escalation flag" in sec_banner

        fraud_banner = format_escalation_warning_banner("suspected_fraud")
        assert "`suspected_fraud`" in fraud_banner
        assert "suspected fraudulent activity" in fraud_banner
        assert "does not clear this escalation flag" in fraud_banner

        outage_banner = format_escalation_warning_banner("critical_outage")
        assert "`critical_outage`" in outage_banner
        assert "underlying service disruption" in outage_banner
        assert "security incident" not in outage_banner.lower()
        assert "does not clear this escalation flag" in outage_banner

        unknown_banner = format_escalation_warning_banner("custom_policy_trigger")
        assert "`custom_policy_trigger`" in unknown_banner
        assert "escalated issue" in unknown_banner
        assert "security_incident" not in unknown_banner
        assert "does not clear this escalation flag" in unknown_banner

        missing_banner = format_escalation_warning_banner(None)
        assert "`specialist_review`" in missing_banner
        assert "does not clear this escalation flag" in missing_banner


# ===========================================================================
# 6. HONEST OUTAGE TEMPLATE & SAFETY VALIDATION
# ===========================================================================

class TestOutageResponseHonesty:
    def test_outage_template_has_no_unsupported_promises(self):
        tpl = SAFETY_TEMPLATES["critical_outage"]
        lower = tpl.lower()

        forbidden_substrings = [
            "service status channels",
            "status updates will be communicated",
            "team is aware",
            "working toward resolution",
            "specialist has been assigned",
            "investigation has started",
            "as soon as possible",
        ]
        for s in forbidden_substrings:
            assert s not in lower, f"Outage template must not contain '{s}'"

        assert "marked with urgent priority for technical review" in lower
        assert "passwords or sensitive credentials" in lower
        assert validate_safety_constrained_draft(tpl) is True

    @pytest.mark.parametrize(
        "unsafe_draft",
        [
            "Status updates will be communicated through our standard service status channels shortly.",
            "We have received your report and we will notify you once resolved as soon as possible.",
            "Our engineering team is actively working toward a resolution for your outage.",
            "A specialist has been assigned and an investigation has started.",
        ],
    )
    def test_validator_rejects_unsupported_notification_and_operational_promises(self, unsafe_draft):
        is_valid, diag, _ = inspect_safety_constrained_draft(unsafe_draft)
        assert is_valid is False
        assert diag == "unsupported_operational_claim"


# ===========================================================================
# 7. APPROVAL INDEPENDENCE FROM ESCALATION & RESOLUTION
# ===========================================================================

class TestApprovalIndependence:
    def test_approving_outage_response_preserves_escalation_and_status(self):
        ticket = Ticket(
            id=3005,
            email="Our entire production service is down.",
            category="technical",
            urgency="high",
            base_priority=30,
            status="in_progress",
            queue_status="completed",
            requires_escalation=True,
            escalation_reason="critical_outage",
            response_strategy="safety_constrained",
            draft_origin="template",
            rag_status="draft_generated",
            ai_draft=SAFETY_TEMPLATES["critical_outage"],
            review_status="pending",
        )
        fake_db = MagicMock()
        fake_db.get.return_value = ticket
        main.app.dependency_overrides[main.get_db] = lambda: fake_db

        try:
            resp = client.patch(
                "/tickets/3005/review",
                json={"action": "approve"},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["review_status"] == "approved"
            assert data["requires_escalation"] is True
            assert data["escalation_reason"] == "critical_outage"
            assert data["status"] == "in_progress"  # Not auto-resolved!
            fake_db.commit.assert_called_once()
        finally:
            main.app.dependency_overrides.pop(main.get_db, None)
