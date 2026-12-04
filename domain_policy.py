"""
Lightweight Domain Relevance Policy.

Distinguishes clearly unrelated out-of-scope inquiries (e.g., general trivia,
programming tutorials/algorithms, recipes, weather, entertainment) from
legitimate NovaDesk product, API, SDK, webhook, integration, and billing/account inquiries.
"""

import re


# Product, account, billing, and integration signals indicating in-domain relevance
PRODUCT_CONTEXT_PATTERNS = [
    re.compile(r"\bnovadesk\b", re.IGNORECASE),
    re.compile(
        r"\b(?:workspace|dashboard|subscription|billing|invoice|receipt|refund|charge|payment|payout)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:two[\s-]factor|2fa|otp|password\s+reset|recovery\s+email|account\s+(?:settings|locked|hacked|takeover))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:webhook|webhooks|api\s+key|api\s+endpoint|api\s+token|api\s+rate\s+limit|rest\s+api|sdk|oauth|integration|integrations)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:your\s+(?:api|sdk|platform|service|app|application|software|system|tool|product|portal))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:export(?:ing)?\s+(?:report|csv|pdf)|dark\s+mode|support\s+hours|business\s+hours|office\s+address)\b",
        re.IGNORECASE,
    ),
]


# Unambiguous out-of-scope topics (evaluated when no product context is present)
OUT_OF_SCOPE_PATTERNS = [
    # General trivia / facts / world knowledge
    re.compile(
        r"\b(?:what\s+is|what's)\s+the\s+(?:capital|population|currency|president|prime\s+minister|weather|temperature|forecast|tallest|largest|meaning\s+of\s+life)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:who\s+(?:is|was)\s+the\s+(?:president|prime\s+minister|king|queen|inventor\s+of)|who\s+won\s+(?:the\s+)?(?:[\w-]+\s+){0,3}?(?:world\s+cup|super\s+bowl|championship|olympics|oscar)|how\s+old\s+is\s+the\s+universe)\b",
        re.IGNORECASE,
    ),
    # Programming tutorials, generic algorithms, data structures, and coding homework
    re.compile(
        r"\b(?:binary\s+search|bubble\s+sort|quick\s*sort|merge\s*sort|insertion\s+sort|heap\s*sort|depth[\s-]first|breadth[\s-]first|dijkstra(?:'s)?|fibonacci|palindrome|linked\s+list|binary\s+tree|dynamic\s+programming|time\s+complexity|big[\s-]o)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:explain\s+how\s+to\s+implement|how\s+to\s+implement|how\s+do\s+i\s+implement|write\s+(?:a\s+|an\s+)?(?:python|java|c\+\+|javascript|rust|go|c#|sql|html|css)?\s*(?:program|function|code|script|algorithm))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:implement|code|write)\s+(?:a\s+|an\s+|the\s+)?[\w\s]{0,30}?(?:algorithm|sort|recursion|factorial|scrape|scraper|calculator)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bsolve\s+this\s+(?:math|algebra|calculus|geometry|physics)\b",
        re.IGNORECASE,
    ),
    # Recipes, food, weather, entertainment, stocks
    re.compile(
        r"\b(?:recipe\s+for|how\s+to\s+(?:cook|bake))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:write\s+(?:a|me\s+a)\s+(?:poem|story|essay|song|haiku)|tell\s+me\s+a\s+joke|recommend\s+(?:a\s+|some\s+)?(?:[\w-]+\s+){0,3}?(?:movie|film|book|song|restaurant|show)s?|movie\s+recommendation|weather\s+in|stock\s+price\s+of)\b",
        re.IGNORECASE,
    ),
]


def has_product_support_context(text: str) -> bool:
    """Return True if the message references NovaDesk product, billing, account, or API/integration support terms."""
    if not isinstance(text, str) or not text.strip():
        return False
    return any(pattern.search(text) for pattern in PRODUCT_CONTEXT_PATTERNS)


def is_clearly_out_of_scope(text: str) -> bool:
    """
    Determine whether an inquiry is clearly outside NovaDesk's product support domain.
    Preserves legitimate NovaDesk API, SDK, webhook, integration, and technical support requests.
    """
    if not isinstance(text, str) or not text.strip():
        return False

    if has_product_support_context(text):
        return False

    return any(pattern.search(text) for pattern in OUT_OF_SCOPE_PATTERNS)
