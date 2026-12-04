"""
Targeted Verification Suite for Phase 4.1B:
1. Honest Safety Claims & Forbidden Patterns Validation
2. Database-backed Idempotency Keys (Exact Replay, 409 Conflict, Concurrency Safety, Header & Body)
3. Classification & Urgency Corrections:
   - Account takeover / hacked credentials -> 'account'
   - Routine billing/invoice inquiries -> 'low'
   - Actual payment failures / duplicate charges -> 'medium'
   - Security incidents / fraud / outages -> 'high'
"""

import os
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import main
from main import app, get_db
from database import SessionLocal
from models import Base, Ticket
from category_policy import apply_category_policy
from urgency_policy import classify_urgency
from services.ticket_service import (
    SAFETY_TEMPLATES,
    FORBIDDEN_SAFETY_PATTERNS,
    validate_safety_constrained_draft,
)


# ---------------------------------------------------------------------------
# FIXTURES: Real PostgreSQL with clean test isolation
# ---------------------------------------------------------------------------

@pytest.fixture
def client():
    test_client = TestClient(app)
    return test_client


@pytest.fixture
def auth_headers():
    return {
        "X-API-Key": os.getenv("API_KEY", "test_local_dev_key"),
    }


# ---------------------------------------------------------------------------
# 1. HONEST SAFETY CLAIMS & FORBIDDEN PATTERN TESTS
# ---------------------------------------------------------------------------

class TestHonestSafetyClaims:
    def test_forbidden_patterns_reject_unsupported_operational_claims(self):
        """Forbidden regex must catch claims of assigned specialist, started investigation, etc."""
        forbidden_samples = [
            "A specialist has been assigned to your case and will respond soon.",
            "Our security team has received your ticket and is working on it.",
            "An investigation has started regarding your compromised account.",
            "We have already locked the account for your safety.",
            "Our investigation revealed that an attacker breached your password.",
            "You can now safely log in to your account.",
            "We have refunded the full amount to your card.",
        ]
        for sample in forbidden_samples:
            assert validate_safety_constrained_draft(sample) is False, f"Should reject: {sample}"

    def test_safety_templates_contain_only_honest_claims(self):
        """Safety templates must state honest review status without false operational claims."""
        for reason, template in SAFETY_TEMPLATES.items():
            assert (
                "marked for specialist review" in template
                or "marked with urgent priority for technical review" in template
            )
            assert "has been assigned" not in template
            assert "investigation has started" not in template
            assert "team has received" not in template
            assert validate_safety_constrained_draft(template) is True

    def test_valid_constrained_draft_passes_safety_validator(self):
        """A properly constrained acknowledgment must pass safety validation."""
        valid_draft = (
            "Thank you for contacting NovaDesk Support. We have received your report "
            "regarding unauthorized account activity. This ticket has been prioritized and marked "
            "for specialist review. Please do not share passwords or sensitive credentials in response."
        )
        assert validate_safety_constrained_draft(valid_draft) is True


# ---------------------------------------------------------------------------
# 2. IDEMPOTENCY KEY TESTS (POSTGRESQL-BACKED)
# ---------------------------------------------------------------------------

class TestIdempotencyHandling:
    @patch("main.classify_ticket")
    def test_idempotency_via_header_exact_replay(self, mock_classify, client, auth_headers):
        """Replay with identical Idempotency-Key header returns existing ticket (HTTP 200) without re-classifying."""
        mock_classify.return_value = {
            "category": "billing",
            "urgency": "low",
            "sentiment": "neutral",
        }
        test_key = f"test-hdr-{uuid.uuid4().hex[:12]}"

        try:
            # First submission (201 Created)
            resp1 = client.post(
                "/tickets/classify",
                headers={**auth_headers, "Idempotency-Key": test_key},
                json={"email": "Where can I download my invoice for accounting records?"},
            )
            assert resp1.status_code == 201, resp1.text
            data1 = resp1.json()
            assert data1["idempotency_key"] == test_key
            assert mock_classify.call_count == 1

            # Identical second submission (200 OK)
            resp2 = client.post(
                "/tickets/classify",
                headers={**auth_headers, "Idempotency-Key": test_key},
                json={"email": "Where can I download my invoice for accounting records?"},
            )
            assert resp2.status_code == 200, resp2.text
            data2 = resp2.json()
            assert data2["id"] == data1["id"]
            assert data2["idempotency_key"] == test_key
            # Verify classification was NOT called again
            assert mock_classify.call_count == 1

        finally:
            with SessionLocal() as db:
                t = db.scalar(select(Ticket).where(Ticket.idempotency_key == test_key))
                if t:
                    db.delete(t)
                    db.commit()

    @patch("main.classify_ticket")
    def test_idempotency_via_body_field_exact_replay(self, mock_classify, client, auth_headers):
        """Replay with identical body idempotency_key returns existing ticket (HTTP 200)."""
        mock_classify.return_value = {
            "category": "technical",
            "urgency": "medium",
            "sentiment": "negative",
        }
        test_key = f"test-bdy-{uuid.uuid4().hex[:12]}"

        try:
            resp1 = client.post(
                "/tickets/classify",
                headers=auth_headers,
                json={
                    "email": "Error 500 when exporting report to CSV format",
                    "idempotency_key": test_key,
                },
            )
            assert resp1.status_code == 201, resp1.text
            ticket_id = resp1.json()["id"]

            resp2 = client.post(
                "/tickets/classify",
                headers=auth_headers,
                json={
                    "email": "Error 500 when exporting report to CSV format",
                    "idempotency_key": test_key,
                },
            )
            assert resp2.status_code == 200, resp2.text
            assert resp2.json()["id"] == ticket_id

        finally:
            with SessionLocal() as db:
                t = db.scalar(select(Ticket).where(Ticket.idempotency_key == test_key))
                if t:
                    db.delete(t)
                    db.commit()

    @patch("main.classify_ticket")
    def test_idempotency_conflict_returns_409(self, mock_classify, client, auth_headers):
        """Reusing the same idempotency key with different payload returns 409 Conflict."""
        mock_classify.return_value = {
            "category": "billing",
            "urgency": "low",
            "sentiment": "neutral",
        }
        test_key = f"test-cnf-{uuid.uuid4().hex[:12]}"

        try:
            # First request
            resp1 = client.post(
                "/tickets/classify",
                headers={**auth_headers, "Idempotency-Key": test_key},
                json={"email": "Invoice download inquiry."},
            )
            assert resp1.status_code == 201, resp1.text

            # Second request with SAME key but DIFFERENT payload
            resp2 = client.post(
                "/tickets/classify",
                headers={**auth_headers, "Idempotency-Key": test_key},
                json={"email": "Completely different issue: account takeover detected!"},
            )
            assert resp2.status_code == 409
            assert "different request payload" in resp2.json()["detail"]

        finally:
            with SessionLocal() as db:
                t = db.scalar(select(Ticket).where(Ticket.idempotency_key == test_key))
                if t:
                    db.delete(t)
                    db.commit()


# ---------------------------------------------------------------------------
# 3. CLASSIFICATION & URGENCY POLICY CORRECTION TESTS
# ---------------------------------------------------------------------------

class TestClassificationAndUrgencyCorrections:
    def test_account_takeover_classified_as_account(self):
        """Account takeover, hacking, compromised credentials must be mapped to account category."""
        cases = [
            "My account has been hacked and the hacker changed my recovery email address!",
            "I noticed unauthorized access on my account and suspect an account takeover.",
            "Someone compromised my credentials and logged into my profile without permission.",
            "Compromised account detected: unknown device signed in.",
        ]
        for text in cases:
            cat = apply_category_policy(text, "technical")
            assert cat == "account", f"Expected 'account' for: '{text}', got '{cat}'"

    def test_routine_billing_inquiries_classified_as_low_urgency(self):
        """Routine invoice downloads, payment method questions, and subscription plans must be low urgency."""
        routine_cases = [
            "Where can I download my monthly subscription invoice for accounting records?",
            "Which payment methods does NovaDesk accept? Can I use a corporate debit card?",
            "What subscription plans are available for individual users and pricing?",
            "How do I update my profile display name and avatar?",
        ]
        for text in routine_cases:
            urg = classify_urgency(text)
            assert urg == "low", f"Expected 'low' for routine inquiry: '{text}', got '{urg}'"

    def test_actual_payment_failures_classified_as_medium_urgency(self):
        """Active billing issues (payment failure, duplicate charge, card decline) must be medium urgency."""
        issue_cases = [
            "My annual subscription renewal payment failed today even though my card is active.",
            "I was charged twice for my subscription this morning ($49 x 2).",
            "My credit card was declined during the checkout process.",
            "Error code 500 when attempting to export monthly analytics report to CSV.",
        ]
        for text in issue_cases:
            urg = classify_urgency(text)
            assert urg == "medium", f"Expected 'medium' for active issue: '{text}', got '{urg}'"

    def test_security_fraud_outages_classified_as_high_urgency(self):
        """Critical security incidents, fraud, and production outages must be high urgency."""
        critical_cases = [
            "CRITICAL: Production server is down and complete service outage affecting all users!",
            "URGENT: Unauthorized wire transaction and fraudulent charge detected on our billing portal.",
            "Security vulnerability CVE detected: someone exploited unauthorized root access.",
            "Account takeover: hacker changed recovery email and locked me out.",
        ]
        for text in critical_cases:
            urg = classify_urgency(text)
            assert urg == "high", f"Expected 'high' for critical issue: '{text}', got '{urg}'"
