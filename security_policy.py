"""
Shared Security Incident & Fraud Detection Policy.

This module provides a unified policy for detecting confirmed or suspected
active security incidents, unauthorized account access, account takeover,
compromised credentials, and contextual payment fraud.

Both urgency classification (urgency_policy.py) and draft escalation
(escalation_policy.py) rely on this shared definition to guarantee that
critical security threats receive immediate high urgency and mandatory
escalation without LLM inference.
"""

import re
from typing import TypedDict


class SecurityIncidentResult(TypedDict):
    is_incident: bool
    incident_type: str | None
    matched_pattern: str | None


# ---------------------------------------------------------------------------
# PATTERNS FOR ACTIVE SECURITY INCIDENTS & FRAUD
# ---------------------------------------------------------------------------

SECURITY_INCIDENT_PATTERNS = [
    # Explicit security & data breaches
    r"\bsecurity\s+breach\b",
    r"\bdata\s+breach\b",
    r"\bsecurity\s+vulnerability\b",
    r"\bcve\b",
    r"\bunauthorized\s+(?:root|admin|system)?\s*access\b",
    # Account hacking & compromise
    r"\baccount\s+(?:was\s+|has\s+been\s+|is\s+)?(?:hacked|compromised|taken\s+over|breached)\b",
    r"\baccount\s+takeover\b",
    r"\b(?:hacked|compromised|breached)\s+(?:my\s+|into\s+my\s+)?account\b",
    # Unauthorized access / login / activity with flexible phrasing
    r"\bsomeone\s+(?:else\s+)?(?:unauthorized\s+)?(?:has\s+)?(?:accessed|logged\s+into|taken\s+over|hacked)\s+(?:my\s+)?account\b",
    r"\bunauthorized\s+[\w\s]{0,25}?(?:accessed|logged\s+into|signed\s+into|changed|modified|transferred)\b",
    r"\bunauthorized\s+(?:access|login|sign[\s-]?in|activity|user|person|actor)\b",
    r"\bsuspicious\s+(?:login|sign[\s-]?in|account\s+activity)\b",
    r"\baccessed\s+my\s+account\s+without\s+(?:my\s+)?(?:permission|consent|authorization)\b",
    # Credential & recovery tampering without permission
    r"\bchanged\s+(?:my\s+)?(?:recovery\s+email|registered\s+email|password)\s+without\s+(?:my\s+)?(?:permission|consent|authorization)\b",
    # 2FA / Authentication bypass
    r"\b(?:2fa|two[\s-]factor(?:\s+authentication)?|otp)\s+(?:was\s+)?bypassed\b",
    # Explicit emergency requests to lock account due to compromise
    r"\b(?:lock|freeze)\s+my\s+account\b",
]

FRAUD_INCIDENT_PATTERNS = [
    r"\bfraud\s+alert\b",
    r"\b(?:unauthorized|fraudulent)\s+(?:wire|charge|transfer|payment|transaction)s?\b",
    r"\bfraudulent\s+(?:transactions?|payments?|charges?|activity|transfers?|withdrawals?)\b",
    r"\b(?:unauthorized|unrecognized)\s+(?:transactions?|payments?|charges?|withdrawals?|fees?)\b",
    r"\b(?:payments?|charges?|transactions?)\s+(?:were|was\s+)?not\s+authorized\b",
    r"\bcharged\s+(?:[\$\€\£]?\d+[\w\s,.]*?)?without\s+(?:my\s+)?(?:permission|consent|authorization)\b",
    r"\bsomeone\s+used\s+my\s+(?:card|credit\s+card|payment\s+method)\s+without\s+(?:my\s+)?permission\b",
    r"\bfreeze\s+(?:my\s+)?account\s+immediately\b",
    r"\b(?:stolen|compromised)\s+(?:credit\s+)?card\b",
]

# ---------------------------------------------------------------------------
# FALSE POSITIVE GUARDS: TECHNICAL CODES & PREVENTIVE QUESTIONS
# ---------------------------------------------------------------------------

# Technical HTTP error codes such as "401 Unauthorized"
TECHNICAL_401_PATTERN = re.compile(
    r"\b(?:error\s+|http\s+|status\s+)?401(?:\s+error)?\s+unauthorized\b",
    re.IGNORECASE,
)

# Preventive, educational, or security setting questions
PREVENTIVE_QUESTION_PATTERNS = [
    re.compile(r"\bhow\s+(?:do|can)\s+i\s+(?:prevent|protect|set\s+up|enable|configure|avoid)\b", re.IGNORECASE),
    re.compile(r"\bhow\s+to\s+(?:prevent|protect|secure|set\s+up|enable)\b", re.IGNORECASE),
    re.compile(r"\bwhere\s+can\s+i\s+(?:find|see)\s+(?:security|2fa)\b", re.IGNORECASE),
]


def detect_security_incident(text: str) -> SecurityIncidentResult:
    """
    Detect whether text describes an active security incident or fraud.

    Returns:
        SecurityIncidentResult containing:
            - is_incident: bool
            - incident_type: 'security_incident' | 'suspected_fraud' | None
            - matched_pattern: matching regex string | None
    """
    if not isinstance(text, str) or not text.strip():
        return {
            "is_incident": False,
            "incident_type": None,
            "matched_pattern": None,
        }

    clean_text = text.lower().strip()

    # 1. Guard against Technical Error 401 false positives
    # If "unauthorized" only appears as "401 unauthorized" in a technical context
    # (e.g. "API error 401 Unauthorized token expired"), don't treat it as a breach.
    sanitized_for_eval = TECHNICAL_401_PATTERN.sub("HTTP_ERROR_401", clean_text)

    # 2. Check for active security incident patterns
    for pattern in SECURITY_INCIDENT_PATTERNS:
        match = re.search(pattern, sanitized_for_eval)
        if match:
            # Check if this is merely a preventive "how do I prevent..." question
            if _is_purely_preventive(clean_text):
                continue
            return {
                "is_incident": True,
                "incident_type": "security_incident",
                "matched_pattern": pattern,
            }

    # 3. Check for fraud patterns
    for pattern in FRAUD_INCIDENT_PATTERNS:
        match = re.search(pattern, sanitized_for_eval)
        if match:
            if _is_purely_preventive(clean_text):
                continue
            return {
                "is_incident": True,
                "incident_type": "suspected_fraud",
                "matched_pattern": pattern,
            }

    return {
        "is_incident": False,
        "incident_type": None,
        "matched_pattern": None,
    }


def _is_purely_preventive(text: str) -> bool:
    """
    Determine if a question is asking about preventive security configuration
    rather than reporting an active loss or compromise.
    """
    # If the text has explicit active indicators, it is NOT purely preventive
    active_indicators = [
        "was hacked",
        "has been hacked",
        "got hacked",
        "was stolen",
        "stolen card",
        "someone accessed",
        "someone unauthorized accessed",
        "detected unauthorized access",
        "noticed unauthorized access",
        "charged without",
        "freeze my account",
        "lock my account",
        "account takeover",
        "unauthorized transaction",
        "unauthorized transactions",
        "bypassed",
    ]
    if any(ind in text for ind in active_indicators):
        return False

    return any(p.search(text) for p in PREVENTIVE_QUESTION_PATTERNS)
