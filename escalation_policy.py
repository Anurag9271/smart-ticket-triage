"""
Mandatory escalation policy.

Determines whether a ticket requires mandatory human escalation,
bypassing AI draft generation.
"""

import re
from outage_policy import CRITICAL_OUTAGE_PATTERNS, detect_critical_outage
from security_policy import detect_security_incident

ESCALATION_RULES = {
    "critical_outage": CRITICAL_OUTAGE_PATTERNS,
}


def evaluate_escalation(
    email: str,
    urgency: str,
) -> dict:
    """
    Evaluate whether a ticket requires mandatory
    human escalation.

    Rules are deterministic, auditable, and share the
    unified security incident and critical outage detection policies.
    """

    if not isinstance(email, str) or not email.strip():
        raise ValueError("Ticket text must not be empty.")

    # 1. Active security incidents and fraud mandatory escalation.
    sec_eval = detect_security_incident(email)
    if sec_eval["is_incident"]:
        return {
            "requires_escalation": True,
            "reason": sec_eval["incident_type"],
            "matched_rule": sec_eval["matched_pattern"],
        }

    # 2. Critical outage checks (shared contextual policy).
    outage_eval = detect_critical_outage(email)
    if outage_eval["is_critical_outage"]:
        return {
            "requires_escalation": True,
            "reason": "critical_outage",
            "matched_rule": outage_eval["matched_rule"],
        }

    # Generic high urgency is no longer an escalation trigger.
    # Urgency determines scheduling priority in the queue, not specialist escalation.
    return {
        "requires_escalation": False,
        "reason": None,
        "matched_rule": None,
    }
