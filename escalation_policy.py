import re


ESCALATION_RULES = {
    "security_incident": [
        r"\bsecurity breach\b",
        r"\bdata breach\b",
        r"\baccount (?:was |has been )?hacked\b",
        r"\bunauthorized (?:access|login|sign[\s-]?in)\b",
        r"\bsomeone (?:else )?(?:accessed|logged into|took over) my account\b",
        r"\bsuspicious (?:login|sign[\s-]?in|account activity)\b",
        r"\bsomeone (?:else )?accessed my account without permission\b",
    ],
    "suspected_fraud": [
        r"\bfraudulent (?:transaction|payment|charge)\b",
        r"\b(?:payment|charge|transaction) (?:was )?not authorized\b",
        r"\b(?:unauthorized|unrecognized) (?:transaction|payment|charge)\b",
        r"\bsomeone used my (?:card|payment method) without permission\b",
    ],
    "critical_outage": [
        r"\bentire service is down\b",
        r"\bproduction is down\b",
        r"\ball users are blocked\b",
        r"\bcritical service is unavailable\b",
        r"\bessential work has stopped\b",
        r"\b(?:system|service) (?:is )?down for (?:all|everyone)\b",
    ],
}


def evaluate_escalation(
    email: str,
    urgency: str,
) -> dict:
    """
    Evaluate whether a ticket requires mandatory
    human escalation.

    Rules are deterministic and auditable.
    """

    if not isinstance(email, str) or not email.strip():
        raise ValueError("Ticket text must not be empty.")

    text = email.lower()

    for reason, patterns in ESCALATION_RULES.items():
        for pattern in patterns:
            if re.search(pattern, text):
                return {
                    "requires_escalation": True,
                    "reason": reason,
                    "matched_rule": pattern,
                }

    # High urgency is a conservative escalation signal.
    if urgency == "high":
        return {
            "requires_escalation": True,
            "reason": "high_urgency",
            "matched_rule": "urgency == high",
        }

    return {
        "requires_escalation": False,
        "reason": None,
        "matched_rule": None,
    }