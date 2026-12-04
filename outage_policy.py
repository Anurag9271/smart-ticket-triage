"""
Shared Critical Outage Detection Policy.

Provides deterministic, context-aware rules to detect widespread or
production-stopping outages while preventing false positives on:
- Isolated HTTP 500 errors
- Single-user application crashes or login failures
- Historical or already-resolved outages
- Generic occurrence of words like "urgent" or "down"

Used consistently by both urgency classification (urgency_policy.py)
and mandatory specialist escalation (escalation_policy.py).
"""

import re
from typing import TypedDict


class OutageEvaluationResult(TypedDict):
    is_critical_outage: bool
    matched_rule: str | None


# False-positive guards for historical or resolved outages
RESOLVED_OUTAGE_PATTERNS = [
    re.compile(
        r"\b(?:outage|downtime|disruption|incident)\s+(?:from\s+[\w\s]+\s+)?(?:was|has\s+been|is\s+now|is\s+already)\s+(?:resolved|fixed|mitigated|over|restored)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:resolved|fixed|mitigated|past|previous|yesterday(?:'s)?|last\s+week(?:'s)?)\s+(?:service\s+|production\s+|system\s+)?(?:outage|downtime|disruption)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:everything|service|application)\s+works\s+(?:perfectly|normally|again)\s+after\s+(?:the\s+)?(?:outage|downtime)\b",
        re.IGNORECASE,
    ),
]


# Contextual patterns indicating systemic, organization-wide, or business-stopping outages
CRITICAL_OUTAGE_PATTERNS = [
    # Production service / platform / application completely or widely down/unavailable
    r"\b(?:our\s+|the\s+)?(?:entire|whole|full)?\s*(?:production|prod)\s+(?:service|system|app|application|platform|environment|server|site)s?\s+(?:is|are)\s+(?:completely|totally|fully|entirely|currently|now)?\s*(?:down|offline|unavailable|inaccessible|unresponsive)\b",
    r"\bproduction\s+(?:is|has\s+gone)\s+(?:completely|totally|fully|entirely)?\s*(?:down|offline|unavailable|inaccessible)\b",
    # Entire/whole service/system/application down or unavailable
    r"\b(?:entire|whole|full)\s+(?:service|system|application|platform|app|site|server)\s+(?:is|are)\s+(?:completely|totally|currently)?\s*(?:down|offline|unavailable|inaccessible)\b",
    r"\b(?:our\s+|the\s+)?(?:service|system|application|platform|server)\s+(?:is|are)\s+(?:completely|totally|entirely)\s+(?:down|offline|unavailable|inaccessible)\b",
    # Service/system down for all/everyone/team/organization
    r"\b(?:service|system|application|platform)\s+(?:is\s+)?down\s+for\s+(?:all|everyone|the\s+entire\s+(?:team|company|organization|org))\b",
    # Explicit systemic / organization-wide outage phrases
    r"\b(?:complete|total|widespread|system[\s-]?wide|company[\s-]?wide|org[\s-]?wide|organization[\s-]?wide|critical|major)\s+(?:service\s+|system\s+|production\s+|platform\s+|application\s+)?(?:outage|unavailability|downtime)\b",
    r"\b(?:production|service)\s+outage\b",
    r"\bcritical\s+service\s+(?:is\s+)?(?:unavailable|down|offline)\b",
    # Organization-wide / all employees or users unable to access or blocked
    r"\ball\s+(?:our\s+|of\s+our\s+|the\s+)?(?:users|employees|staff|team\s+members|customers|clients|personnel)\s+(?:are\s+)?(?:blocked|unable\s+to\s+(?:access|log\s*in|sign\s*in|connect|use)|cannot\s+(?:access|log\s*in|sign\s*in|connect|use))\b",
    r"\b(?:no\s+one|nobody|none\s+of\s+(?:our|the)\s+(?:users|employees|staff|team\s+members))\s+can\s+(?:access|log\s*in|sign\s*in|connect|use)\b",
    r"\b(?:organization|org|company|enterprise|workspace)[\s-]?wide\s+(?:application\s+|service\s+|system\s+)?(?:unavailability|outage|downtime|disruption)\b",
    # Business operations or essential work stopped due to disruption
    r"\b(?:business\s+operations|our\s+operations|essential\s+work|all\s+work)\s+(?:have|has)\s+(?:completely\s+)?(?:stopped|halted|ceased)\b",
    r"\b(?:business\s+operations|operations)\s+(?:are\s+)?(?:completely\s+)?(?:halted|stopped|blocked|down)\b",
    r"\bessential\s+work\s+has\s+stopped\b",
]


def detect_critical_outage(text: str) -> OutageEvaluationResult:
    """
    Determine whether text describes an active critical or organization-wide outage.
    """
    if not isinstance(text, str) or not text.strip():
        return {"is_critical_outage": False, "matched_rule": None}

    clean_text = text.lower().strip()

    # Guard against historical or already-resolved outages
    for guard in RESOLVED_OUTAGE_PATTERNS:
        if guard.search(clean_text):
            return {"is_critical_outage": False, "matched_rule": None}

    for pattern in CRITICAL_OUTAGE_PATTERNS:
        if re.search(pattern, clean_text):
            return {"is_critical_outage": True, "matched_rule": pattern}

    return {"is_critical_outage": False, "matched_rule": None}
