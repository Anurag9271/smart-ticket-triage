"""
Urgency classification policy.

Assigns urgency using transparent business rules and shared security incident detection.
"""

from domain_policy import is_clearly_out_of_scope
from outage_policy import detect_critical_outage
from security_policy import detect_security_incident


def classify_urgency(email: str) -> str:
    """Assign urgency using transparent business rules and shared security/outage detection."""

    text = email.lower()

    # 1. Active security incidents and fraud always receive HIGH urgency.
    security_eval = detect_security_incident(email)
    if security_eval["is_incident"]:
        return "high"

    # 2. Critical and widespread outages always receive HIGH urgency.
    outage_eval = detect_critical_outage(email)
    if outage_eval["is_critical_outage"]:
        return "high"

    high_signals = [
        "security breach",
        "cannot access the system",
        "account takeover",
    ]

    low_signals = [
        "how do i",
        "how can i",
        "could you send me a copy",
        "please explain",
        "where can i find",
        "business hours",
        "working hours",
        "office address",
        "thank you",
        "how is my",
        "does your service support",
        "thanks",
        "appreciate it",
        "works perfectly",
        "supports multiple languages",
    ]

    # Critical impact takes priority.
    if any(signal in text for signal in high_signals):
        return "high"

    # Actual payment failures, duplicate charges, and technical errors must retain medium urgency
    active_issue_signals = [
        "charged twice",
        "duplicate charge",
        "double charge",
        "charged me twice",
        "two charges",
        "payment failed",
        "transaction failed",
        "card declined",
        "payment error",
        "billing error",
        "cannot pay",
        "unable to pay",
        "crashes",
        "freezes",
        "broken",
        "error code",
        "keeps failing",
        "failed to",
    ]

    if any(signal in text for signal in active_issue_signals):
        return "medium"

    # Routine invoice downloads, payment method inquiries, and subscription plan inquiries
    routine_inquiry_signals = [
        "invoice download",
        "download invoice",
        "download my invoice",
        "where can i download",
        "point me to where i can download",
        "copy of my invoice",
        "send invoice",
        "send my invoice",
        "view invoice",
        "receipt for",
        "where is my invoice",
        "payment method",
        "payment methods",
        "payment options",
        "accepted payment",
        "methods does",
        "methods do you accept",
        "ways to pay",
        "subscription plan",
        "subscription plans",
        "pricing plans",
        "available plans",
        "plans are available",
        "plan options",
        "tier options",
        "how much does",
        "pricing for",
        "profile display name",
        "display name and avatar",
    ]

    if any(signal in text for signal in routine_inquiry_signals):
        return "low"

    if "invoice" in text and any(w in text for w in ("download", "find", "where", "receipt")):
        return "low"

    # Routine questions and positive feedback.
    if any(signal in text for signal in low_signals):
        return "low"

    # Clearly out-of-scope general questions receive low urgency.
    if is_clearly_out_of_scope(email):
        return "low"

    # Active issues without clear critical impact.
    return "medium"
