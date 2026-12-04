"""
Input Validation and Sensitive Information Protection.

This module provides:
1. Input validation for tickets: length enforcement (max 4,000 chars),
   rejection of meaningless symbols/punctuation/emojis/numbers, while
   preserving legitimate short queries and recognizable error codes (e.g., OTP, 2FA, 404, Refund).
2. Lightweight masking of sensitive data (payment cards, CVVs, explicit passwords, SSNs)
   before database persistence, classification, retrieval, and LLM prompting.

NOTE: Field-level length validation (max 4,000 characters) provides an initial
application-level MVP boundary. It is NOT a complete safeguard against HTTP
request-body denial of service or network-layer rate abuse, which require reverse
proxy constraints (e.g. Nginx client_max_body_size, Cloudflare rate limiting).
Furthermore, lightweight regex masking is an operational defense-in-depth safeguard
and does not claim comprehensive PII discovery or regulatory compliance (GDPR/PCI-DSS).
"""

import re

# Recognizable numeric HTTP status and error codes preserved as valid tickets
RECOGNIZED_NUMERIC_ERROR_CODES = {
    "400", "401", "402", "403", "404", "405", "408", "409",
    "410", "413", "422", "429", "500", "501", "502", "503", "504"
}

# ---------------------------------------------------------------------------
# SENSITIVE DATA REGEX PATTERNS
# ---------------------------------------------------------------------------

# Payment card numbers: 16-digit (4x4) or 15-digit Amex (4-6-5) format
CARD_PATTERN = re.compile(
    r"\b(?:\d{4}[-\s]?){3}\d{4}\b|\b\d{4}[-\s]?\d{6}[-\s]?\d{5}\b"
)

# CVV / CVC with explicit label
CVV_PATTERN = re.compile(
    r"(?i)\b(?:cvv2?|cvc2?|security\s*code)\s*[:=]?\s*\d{3,4}\b"
)

# Card expiration date with explicit label
EXP_PATTERN = re.compile(
    r"(?i)\bexp(?:iration)?\s*(?:date)?\s*[:=]?\s*\d{1,2}[/-]\d{2,4}\b"
)

# Explicitly provided passwords
PASSWORD_PATTERN = re.compile(
    r"(?i)\b(password|passwd|pwd)\s*(?:is|[:=])\s*['\"]?([^\s'\"]{4,})['\"]?"
)

# US Social Security Number format (9 digits with hyphens)
SSN_PATTERN = re.compile(
    r"\b\d{3}-\d{2}-\d{4}\b"
)


def validate_ticket_content(text: str, max_length: int = 4000) -> str:
    """
    Validate customer ticket content.

    Rules:
    - Must not be empty or whitespace only.
    - Must not exceed max_length (default 4000).
    - Cannot consist entirely of symbols, punctuation, or emojis (must contain alphanumeric chars).
    - Cannot consist solely of arbitrary numbers unless it is a recognized error code (e.g. '404', '503').
    - Preserves legitimate short queries (e.g. 'OTP', '2FA', 'Refund', 'help', 'why?').

    Raises:
        ValueError: If validation fails with a user-friendly descriptive message.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Email cannot be empty or whitespace only.")

    stripped = text.strip()

    if len(stripped) > max_length:
        raise ValueError(
            f"Email exceeds maximum allowed length of {max_length} characters."
        )

    # Check for inputs consisting entirely of non-alphanumeric characters (symbols, emojis, punctuation)
    if not any(c.isalnum() for c in stripped):
        raise ValueError(
            "Ticket message cannot consist entirely of symbols, punctuation, or emojis."
        )

    # Check for pure numeric inputs
    # If the input contains only digits, it must be a recognized error code (e.g., "404", "503")
    if stripped.isdigit():
        if stripped not in RECOGNIZED_NUMERIC_ERROR_CODES:
            raise ValueError(
                "Ticket message cannot consist solely of arbitrary numbers."
            )

    return stripped


def mask_sensitive_data(text: str) -> str:
    """
    Apply lightweight masking to recognizable payment card numbers, CVVs,
    explicitly supplied passwords, and SSNs.

    Preserves sentence structure, technical error codes, transaction amounts,
    and security incident signals.
    """
    if not text:
        return text

    masked = text

    # 1. Mask payment card numbers (preserving surrounding text)
    masked = CARD_PATTERN.sub("[REDACTED_CARD]", masked)

    # 2. Mask CVV / CVC
    masked = CVV_PATTERN.sub("CVV: [REDACTED_CVV]", masked)

    # 3. Mask card expiration dates
    masked = EXP_PATTERN.sub("exp: [REDACTED_EXP]", masked)

    # 4. Mask explicitly supplied passwords
    masked = PASSWORD_PATTERN.sub(r"\1 is [REDACTED_PASSWORD]", masked)

    # 5. Mask SSN
    masked = SSN_PATTERN.sub("[REDACTED_SSN]", masked)

    return masked
