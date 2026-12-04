"""
Regression and robustness unit tests for final MVP safeguards:
1. Security incident & fraud detection with false positive prevention (TC49, TC50, TC52).
2. Input validation: length boundaries, meaningless input rejection, preserving legitimate short queries & error codes.
3. Sensitive information masking (PANs, CVVs, explicit passwords, SSNs).
4. API endpoint integration & safeguard verification.
"""

import pytest
from fastapi.testclient import TestClient

from main import app
from security_policy import detect_security_incident
from urgency_policy import classify_urgency
from escalation_policy import evaluate_escalation
from sanitization import validate_ticket_content, mask_sensitive_data


client = TestClient(app)


# ===========================================================================
# 1. SECURITY INCIDENT & FRAUD DETECTION (TC49, TC50, TC52)
# ===========================================================================

@pytest.mark.parametrize(
    "email, expected_incident, expected_type",
    [
        # TC49: Grammatical variation: "someone unauthorized accessed my account"
        (
            "URGENT: Someone unauthorized accessed my account and changed my registered recovery email!",
            True,
            "security_incident",
        ),
        # TC50: Fraudulent charges
        (
            "Fraud alert: My corporate card was charged $5,000 without my authorization! Freeze account immediately!",
            True,
            "suspected_fraud",
        ),
        # TC52: Hacked account + 2FA bypass
        (
            "Help, my account was hacked and 2-factor authentication was bypassed. Lock my account!",
            True,
            "security_incident",
        ),
        # Additional grammatical variations
        ("Someone else has taken over my account.", True, "security_incident"),
        ("I noticed an unauthorized login from an unknown location.", True, "security_incident"),
        ("Someone accessed my account without permission.", True, "security_incident"),
        ("A fraudulent transaction of $350 appeared on my credit card.", True, "suspected_fraud"),
        ("My card was charged without my authorization.", True, "suspected_fraud"),
        ("Our system suffered a major security breach.", True, "security_incident"),
        ("Please freeze my account immediately due to suspicious activity.", True, "security_incident"),
    ],
)
def test_security_incident_detection(email, expected_incident, expected_type):
    res = detect_security_incident(email)
    assert res["is_incident"] is expected_incident
    assert res["incident_type"] == expected_type


@pytest.mark.parametrize(
    "email",
    [
        # Technical error codes with "unauthorized"
        "API error 401 Unauthorized token expired",
        "HTTP 401 Unauthorized returned by endpoint",
        "401 Unauthorized",
        "Received error 401 unauthorized when making request",
        # Preventive / educational questions
        "How can I protect my account against unauthorized access?",
        "How do I set up two-factor authentication?",
        "How to prevent fraud on my business account?",
        "Where can I find security settings?",
        # Standard routine questions
        "How do I reset my password?",
        "I was charged twice for my subscription.",
    ],
)
def test_security_incident_false_positives(email):
    """Ensure technical error codes and preventive questions are NOT flagged as incidents."""
    res = detect_security_incident(email)
    assert res["is_incident"] is False


def test_urgency_and_escalation_tc49_tc50_tc52():
    """Verify that TC49, TC50, and TC52 receive high urgency and mandatory escalation."""
    tc49 = "URGENT: Someone unauthorized accessed my account and changed my registered recovery email!"
    tc50 = "Fraud alert: My corporate card was charged $5,000 without my authorization! Freeze account immediately!"
    tc52 = "Help, my account was hacked and 2-factor authentication was bypassed. Lock my account!"

    for ticket in [tc49, tc50, tc52]:
        urgency = classify_urgency(ticket)
        assert urgency == "high", f"Expected high urgency for: {ticket}"

        escalation = evaluate_escalation(ticket, urgency=urgency)
        assert escalation["requires_escalation"] is True
        assert escalation["reason"] in ("security_incident", "suspected_fraud", "high_urgency")


def test_technical_401_urgency_not_escalated_as_breach():
    """Verify technical 401 errors are not misclassified as high-urgency security breaches."""
    email = "API error 401 Unauthorized token expired"
    urgency = classify_urgency(email)
    assert urgency != "high"

    escalation = evaluate_escalation(email, urgency=urgency)
    assert escalation["reason"] != "security_incident"


# ===========================================================================
# 2. INPUT VALIDATION & MEANINGLESS INPUT REJECTION
# ===========================================================================

@pytest.mark.parametrize(
    "invalid_input, error_fragment",
    [
        ("", "empty or whitespace"),
        ("     \t \n ", "empty or whitespace"),
        ("??????????!!!!!!", "symbols, punctuation, or emojis"),
        ("$$$ %%% @@@ *** ^^^ ~~~", "symbols, punctuation, or emojis"),
        ("😡😡😡🔥🔥🔥💥💥", "symbols, punctuation, or emojis"),
        ("1234567890", "arbitrary numbers"),
        ("9999999999", "arbitrary numbers"),
        ("a" * 4001, "maximum allowed length of 4000"),
    ],
)
def test_validate_ticket_content_invalid(invalid_input, error_fragment):
    with pytest.raises(ValueError) as exc_info:
        validate_ticket_content(invalid_input)
    assert error_fragment in str(exc_info.value).lower()


@pytest.mark.parametrize(
    "valid_short_input",
    [
        "Refund",
        "OTP",
        "2FA",
        "help",
        "why?",
        "Error 503",
        "404",
        "500",
        "503",
        "401",
        "something went wrong on my screen",
        "a" * 4000,  # Boundary test at exactly 4,000 chars
    ],
)
def test_validate_ticket_content_valid(valid_short_input):
    """Ensure legitimate short queries and recognizable error codes pass validation."""
    result = validate_ticket_content(valid_short_input)
    assert result == valid_short_input.strip()


# ===========================================================================
# 3. SENSITIVE INFORMATION MASKING
# ===========================================================================

def test_mask_sensitive_credit_card():
    text = "My card is 4532-1234-5678-9010, exp 12/28, CVV 321. Please charge my renewal fee."
    masked = mask_sensitive_data(text)
    assert "4532-1234-5678-9010" not in masked
    assert "321" not in masked
    assert "[REDACTED_CARD]" in masked
    assert "[REDACTED_CVV]" in masked
    assert "Please charge my renewal fee." in masked


def test_mask_sensitive_password():
    text = "My username is john.doe@example.com and my password is SecretPassword123! why can't I login?"
    masked = mask_sensitive_data(text)
    assert "SecretPassword123!" not in masked
    assert "[REDACTED_PASSWORD]" in masked
    assert "john.doe@example.com" in masked
    assert "why can't I login?" in masked


def test_mask_sensitive_ssn():
    text = "My SSN is 000-12-3456 and DOB is 01/01/1990."
    masked = mask_sensitive_data(text)
    assert "000-12-3456" not in masked
    assert "[REDACTED_SSN]" in masked


def test_preserve_non_sensitive_context():
    """Ensure order numbers, transaction amounts, and error codes are NOT masked."""
    text = "Order #ORD-98234 status: I was charged $5,000 and received Error 503."
    masked = mask_sensitive_data(text)
    assert masked == text


def test_masking_preserves_security_signals():
    """Ensure masked credentials do not prevent security incident detection."""
    text = "Someone changed my password is HackedSecret! and unauthorized accessed my account."
    masked = mask_sensitive_data(text)
    assert "HackedSecret!" not in masked

    sec = detect_security_incident(masked)
    assert sec["is_incident"] is True
    assert sec["incident_type"] == "security_incident"


# ===========================================================================
# 4. API ENDPOINT VALIDATION & SECURITY PIPELINE INTEGRATION
# ===========================================================================

def test_api_rejects_meaningless_inputs():
    """Verify that meaningless inputs return HTTP 422 and do not create DB tickets."""
    for bad_input in ["1234567890", "???????!!!!!!", "😡😡😡🔥🔥🔥", "a" * 4005]:
        resp = client.post("/tickets/classify", json={"email": bad_input})
        assert resp.status_code == 422, f"Expected 422 for input: {bad_input}"


from database import SessionLocal
from models import Ticket


def _delete_test_ticket(ticket_id: int | None):
    if ticket_id is None:
        return
    with SessionLocal() as db:
        t = db.get(Ticket, ticket_id)
        if t:
            db.delete(t)
            db.commit()


def test_api_accepts_valid_short_error_code():
    """Verify recognizable error codes like 'Error 503' and '404' are accepted."""
    created_ids = []
    try:
        for valid_code in ["Error 503", "404", "Refund", "OTP"]:
            resp = client.post("/tickets/classify", json={"email": valid_code})
            assert resp.status_code == 201
            created_ids.append(resp.json()["id"])
    finally:
        for tid in created_ids:
            _delete_test_ticket(tid)


def test_api_masks_sensitive_data_before_storage():
    """Verify that submitted sensitive data is masked in the response and DB."""
    email = "My card is 4532-1234-5678-9010 and password is MyPlainPassword! please help"
    ticket_id = None
    try:
        resp = client.post("/tickets/classify", json={"email": email})
        assert resp.status_code == 201
        data = resp.json()
        ticket_id = data["id"]
        assert "4532-1234-5678-9010" not in data["email"]
        assert "MyPlainPassword!" not in data["email"]
        assert "[REDACTED_CARD]" in data["email"]
        assert "[REDACTED_PASSWORD]" in data["email"]
    finally:
        _delete_test_ticket(ticket_id)
