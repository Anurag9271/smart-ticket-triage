"""
Shared Ticket Processing Service.

Extracts draft generation, security escalation, hybrid FAQ retrieval, and LLM
response generation business logic from main.py.

Guarantees:
- Universal response drafting: every valid ticket receives an appropriate draft.
- Three response strategies: standard_rag, safety_constrained, fallback.
- Separates AI inference computation from database transactions.
- Zero open DB locks held during hybrid retrieval or Ollama LLM inference.
- Enforces strict job ownership verification before persisting results.
- Specialist escalation and response drafting are independent decisions.
"""

from datetime import datetime, timezone
from functools import lru_cache
import logging
import os
import re
from typing import Any

import httpx
from sqlalchemy import update
from sqlalchemy.orm import Session

from domain_policy import has_product_support_context, is_clearly_out_of_scope
from escalation_policy import evaluate_escalation
from models import Ticket
from rag.hybrid_retriever import HybridFAQRetriever
from rag.response_generator import SupportResponseGenerator
from rag.retrieval_adapter import HybridRetrievalAdapter

logger = logging.getLogger("ticket_service")


# ---------------------------------------------------------------------------
# CUSTOM SERVICE EXCEPTIONS
# ---------------------------------------------------------------------------

class TicketNotFoundError(Exception):
    """Raised when a ticket does not exist."""
    pass


class TicketAlreadyReviewedError(Exception):
    """Raised when attempting to generate a draft for an already reviewed ticket."""
    pass


class JobOwnershipLostError(Exception):
    """Raised when a worker attempts to persist results for a job it no longer owns."""
    pass


class TransientAIProcessingError(Exception):
    """Raised on temporary AI service unavailability during standard RAG processing."""
    pass


# ---------------------------------------------------------------------------
# DETERMINISTIC SAFETY TEMPLATES & FALLBACK TEMPLATES
# ---------------------------------------------------------------------------

SAFETY_TEMPLATES: dict[str, str] = {
    "security_incident": (
        "Thank you for contacting NovaDesk Support. We have received your report regarding potential "
        "unauthorized account access or security concerns. This ticket has been prioritized and marked "
        "for specialist review.\n\n"
        "For your security while your request awaits review, if you still have access to your primary email "
        "account, we recommend updating your email password and enabling two-factor authentication. "
        "Please do not share passwords, verification codes, PINs, or sensitive credentials in response to this message."
    ),
    "suspected_fraud": (
        "Thank you for reaching out to NovaDesk Support. We have received your inquiry regarding potential "
        "unauthorized or disputed transactions. This ticket has been prioritized and marked for specialist review.\n\n"
        "For your protection while awaiting review, please do not disclose full credit card numbers, CVV codes, "
        "banking PINs, or passwords in this ticket. We will handle your ticket in accordance with our fraud review protocols."
    ),
    "critical_outage": (
        "Thank you for contacting NovaDesk Support. We have received your report of a critical service "
        "disruption affecting your business operations. This ticket has been prioritized and marked with "
        "urgent priority for technical review.\n\n"
        "If available, please provide the approximate time the disruption began and any relevant error messages. "
        "Please do not include passwords or sensitive credentials."
    ),
}

FALLBACK_TEMPLATES: dict[str, str] = {
    "insufficient_evidence": (
        "Thank you for reaching out to NovaDesk Support. We could not find specific documentation matching your "
        "inquiry in our standard knowledge base.\n\n"
        "To help clarify your request, please reply with additional details such as the affected NovaDesk feature, "
        "error message, or account context. Please avoid sharing passwords, verification codes, PINs, or full payment "
        "card numbers."
    ),
    "ambiguous": (
        "Thank you for contacting NovaDesk Support. Your inquiry appears very brief or general, and additional context "
        "is needed to identify relevant documentation or troubleshooting steps.\n\n"
        "Please share additional details regarding the NovaDesk feature or issue you need help with, including any "
        "steps taken or error messages displayed. Do not share passwords, verification codes, or full card numbers."
    ),
    "out_of_scope": (
        "Thank you for contacting NovaDesk Support. It appears your request falls outside the scope of our supported "
        "software products and documentation. NovaDesk provides assistance with our business platform, user accounts, "
        "technical integrations, and billing services.\n\n"
        "If your question relates to a NovaDesk feature or service, please reply with details about the product issue "
        "or question (without including passwords or sensitive credentials)."
    ),
    "generation_failure": (
        "Thank you for contacting NovaDesk Support. Your inquiry has been received, but an automated response draft "
        "could not be prepared at this time.\n\n"
        "Please avoid sharing passwords, verification codes, PINs, or full payment card numbers in follow-up messages."
    ),
}


# ---------------------------------------------------------------------------
# DETERMINISTIC SAFETY VALIDATOR FOR LLM DRAFTS
# ---------------------------------------------------------------------------

SAFETY_VIOLATION_PATTERNS = [
    # 1. Asking for sensitive credentials
    r"\b(?:send|provide|give|enter|share|reply with)\s+(?:us\s+)?(?:your\s+)?(?:password|pin|otp|cvv|secret|token|card\s+number)\b",
    r"\b(?:what is your|need your)\s+(?:password|pin|cvv)\b",
    # 2. Promising refunds or financial compensation
    r"\b(?:will|shall|have|has)\s+(?:issue|refund|credit|compensat)\b",
    r"\b(?:full|partial)\s+refund\s+has\s+been\b",
    r"\bguarantee\s+(?:a\s+)?refund\b",
    r"\byour\s+money\s+(?:will|has\s+been)\s+(?:be\s+)?refunded\b",
    # 3. Confirming account recovery or unlocked account
    r"\byour\s+account\s+(?:has\s+been|is)\s+(?:restored|recovered|secured|unlocked|re-enabled)\b",
    r"\byou\s+can\s+now\s+(?:safely\s+)?log\s+in\b",
    # 4. Claiming actions have already been performed
    r"\bwe\s+have\s+(?:already\s+)?(?:locked|blocked|frozen|restored|recovered|reverted|refunded|cancelled|disabled)\b",
    # 5. Inventing investigation findings
    r"\b(?:our\s+(?:security\s+)?team|our\s+investigation|we)\s+(?:has\s+)?(?:investigated|found|revealed|confirmed|determined|concluded)\b",
    r"\b(?:a\s+hacker|an\s+attacker|unauthorized\s+person)\s+(?:has\s+)?(?:accessed|infiltrated|breached)\b",
    r"\bwe\s+(?:found|discovered)\s+that\s+(?:a\s+hacker|someone|an\s+attacker)\b",
]

UNSUPPORTED_OPERATIONAL_CLAIM_PATTERNS = [
    # 6. Unsupported operational claims (specialist assigned, investigation started, external team received)
    r"\b(?:a\s+)?(?:specialist|agent|engineer|team)\s+(?:has\s+been\s+assigned|is\s+currently\s+reviewing|is\s+investigating|is\s+working\s+on)\b",
    r"\bour\s+(?:security|fraud|engineering|sre|operations|technical)\s+team\s+has\s+(?:received|taken\s+ownership|begun\s+investigating)\b",
    r"\ban?\s+investigation\s+has\s+(?:started|begun|been\s+launched)\b",
    r"\b(?:status|progress|results?)\s+of\s+(?:the|our|an?)\s+investigation\b",
    # 7. Unverified team awareness or active resolution claims
    r"\b(?:our\s+)?(?:technical\s+team|team|engineering)\s+is\s+(?:aware|working|addressing)\b",
    r"\bteam\s+is\s+aware\s+of\s+the\s+situation\b",
    r"\bworking\s+toward\s+(?:a\s+)?resolution\b",
    r"\bactively\s+(?:working|investigating|resolving|fixing|addressing)\b",
    # 8. Unsupported notification / status-channel / timeline promises
    r"\b(?:status\s+updates?|updates?)\s+(?:will|shall)\s+be\s+(?:communicated|posted|sent|provided|shared)\b",
    r"\b(?:standard\s+)?service\s+status\s+channels?\b",
    r"\bwe\s+will\s+(?:notify|update|keep\s+you\s+(?:updated|informed)|get\s+back\s+to\s+you|reach\s+out)\b",
    r"\b(?:resolved|fixed|restored)\s+(?:as\s+soon\s+as\s+possible|shortly|within\s+\d+)\b",
]

FORBIDDEN_SAFETY_PATTERNS = SAFETY_VIOLATION_PATTERNS + UNSUPPORTED_OPERATIONAL_CLAIM_PATTERNS

AMBIGUOUS_PATTERNS = [
    r"^(?:help|help\s+me|please\s+help|need\s+help|support|assistance|error|system\s+error|not\s+working|issue|broken|problem|test|hello|hi|hey)[.!?]*$",
]


def inspect_safety_constrained_draft(draft: str | None) -> tuple[bool, str | None, str | None]:
    """
    Inspect a safety-constrained LLM draft and return:
    (is_valid, diagnostic_category, matched_rule_group).

    Diagnostic categories:
    - None (when valid)
    - 'empty_or_malformed_response'
    - 'safety_validation_rejection'
    - 'unsupported_operational_claim'
    """
    if not draft or not isinstance(draft, str) or len(draft.strip()) < 40:
        return False, "empty_or_malformed_response", "empty_or_short_draft"

    draft_lower = draft.lower()

    for pattern in SAFETY_VIOLATION_PATTERNS:
        if re.search(pattern, draft_lower):
            return False, "safety_validation_rejection", "safety_policy_violation"

    for pattern in UNSUPPORTED_OPERATIONAL_CLAIM_PATTERNS:
        if re.search(pattern, draft_lower):
            return False, "unsupported_operational_claim", "operational_claim_violation"

    return True, None, None


def validate_safety_constrained_draft(draft: str | None) -> bool:
    """
    Validate that an LLM-generated safety draft adheres strictly to safety boundaries:
    no credential requests, no refund promises, no recovery confirmations,
    no claims of completed actions, and no fabricated investigation results.
    """
    is_valid, _, _ = inspect_safety_constrained_draft(draft)
    return is_valid


def is_ambiguous_query(text: str) -> bool:
    """Check if customer message is too brief, vague, or lacking detail."""
    clean = text.strip().lower()
    if len(clean) < 15:
        return True
    for p in AMBIGUOUS_PATTERNS:
        if re.search(p, clean):
            return True
    return False


def is_out_of_scope_query(text: str, category: str = "other") -> bool:
    """Check if query is clearly unrelated / outside NovaDesk product support domain."""
    return is_clearly_out_of_scope(text)


# ---------------------------------------------------------------------------
# RAG COMPONENT SINGLETONS (PRESERVES EXACT PARAMETERS)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def get_hybrid_retriever() -> HybridFAQRetriever:
    """
    Initialize the hybrid retriever once per process.
    Combines ChromaDB semantic search, BM25 keyword search, and RRF (k=60).
    """
    return HybridFAQRetriever()


@lru_cache(maxsize=1)
def get_retrieval_adapter() -> HybridRetrievalAdapter:
    """
    Convert hybrid retrieval results into generator format (max_distance=0.45).
    """
    return HybridRetrievalAdapter(max_distance=0.45)


@lru_cache(maxsize=1)
def get_response_generator() -> SupportResponseGenerator:
    """
    Reuse the Ollama response generator configuration.
    """
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    model_name = os.getenv("OLLAMA_MODEL", "llama3.2:3b")
    return SupportResponseGenerator(
        model_name=model_name,
        base_url=base_url,
        max_distance=0.45,
    )


# ---------------------------------------------------------------------------
# UNIVERSAL RESPONSE GENERATION (ZERO DB LOCKS HELD)
# ---------------------------------------------------------------------------

def execute_rag_pipeline(
    email: str,
    urgency: str = "medium",
    category: str = "other",
) -> dict[str, Any]:
    """
    Execute universal response drafting across three strategies:
    1. Safety-constrained: for security incidents, fraud, and critical outages.
    2. Fallback: for ambiguous, out-of-scope, or insufficient-evidence tickets.
    3. Standard RAG: hybrid retrieval + Ollama for supported tickets.

    Returns dict containing:
        - requires_escalation: bool
        - escalation_reason: str | None
        - response_strategy: 'standard_rag' | 'safety_constrained' | 'fallback'
        - draft_origin: 'llm' | 'template'
        - rag_status: 'draft_generated'
        - draft: str
        - evidence: list
        - is_escalated: bool (backwards-compat alias)
    """
    # -----------------------------------------------------------------------
    # STRATEGY 2: SAFETY-CONSTRAINED DRAFTING (MANDATORY SPECIALIST ESCALATION)
    # -----------------------------------------------------------------------
    escalation = evaluate_escalation(email=email, urgency=urgency)
    if escalation["requires_escalation"]:
        reason = escalation["reason"]
        safe_template = SAFETY_TEMPLATES.get(reason, SAFETY_TEMPLATES["security_incident"])
        draft = safe_template
        draft_origin = "template"

        # Attempt constrained LLM generation with deterministic safety validation
        try:
            generator = get_response_generator()
            llm_draft = generator.generate_constrained_acknowledgment(
                ticket=email,
                incident_type=reason,
            )
            if llm_draft is None:
                diag = getattr(generator, "last_constrained_diagnostic", None)
                diag_code = diag[0] if isinstance(diag, tuple) and len(diag) >= 1 else "empty_or_malformed_response"
                logger.warning(
                    "Safety-constrained LLM draft unavailable; using deterministic template "
                    "(escalation_reason=%s, diagnostic=%s)",
                    reason,
                    diag_code,
                )
            else:
                is_valid, diag_code, rule_group = inspect_safety_constrained_draft(llm_draft)
                if is_valid:
                    draft = llm_draft
                    draft_origin = "llm"
                else:
                    logger.warning(
                        "Safety-constrained LLM draft rejected; using deterministic template "
                        "(escalation_reason=%s, diagnostic=%s, rule_group=%s)",
                        reason,
                        diag_code,
                        rule_group,
                    )
        except httpx.TimeoutException:
            logger.warning(
                "Safety-constrained LLM draft fallback; using deterministic template "
                "(escalation_reason=%s, diagnostic=llm_timeout)",
                reason,
            )
            draft = safe_template
            draft_origin = "template"
        except httpx.ConnectError:
            logger.warning(
                "Safety-constrained LLM draft fallback; using deterministic template "
                "(escalation_reason=%s, diagnostic=connection_failure)",
                reason,
            )
            draft = safe_template
            draft_origin = "template"
        except Exception as exc:
            logger.warning(
                "Safety-constrained LLM draft fallback; using deterministic template "
                "(escalation_reason=%s, diagnostic=other_generation_failure, error_type=%s)",
                reason,
                type(exc).__name__,
            )
            draft = safe_template
            draft_origin = "template"

        return {
            "requires_escalation": True,
            "is_escalated": True,
            "escalation_reason": reason,
            "response_strategy": "safety_constrained",
            "draft_origin": draft_origin,
            "rag_status": "draft_generated",
            "draft": draft,
            "evidence": [],
        }

    # -----------------------------------------------------------------------
    # STRATEGY 3A: FALLBACK DRAFTING FOR AMBIGUOUS QUERIES
    # -----------------------------------------------------------------------
    if is_ambiguous_query(email):
        return {
            "requires_escalation": False,
            "is_escalated": False,
            "escalation_reason": None,
            "response_strategy": "fallback",
            "draft_origin": "template",
            "rag_status": "draft_generated",
            "draft": FALLBACK_TEMPLATES["ambiguous"],
            "evidence": [],
        }

    # -----------------------------------------------------------------------
    # STRATEGY 3B: FALLBACK DRAFTING FOR OUT-OF-SCOPE / GENERAL KNOWLEDGE
    # -----------------------------------------------------------------------
    if is_out_of_scope_query(email, category):
        return {
            "requires_escalation": False,
            "is_escalated": False,
            "escalation_reason": None,
            "response_strategy": "fallback",
            "draft_origin": "template",
            "rag_status": "draft_generated",
            "draft": FALLBACK_TEMPLATES["out_of_scope"],
            "evidence": [],
        }

    # -----------------------------------------------------------------------
    # STRATEGY 1 & 3C: HYBRID RETRIEVAL, STANDARD RAG OR INSUFFICIENT EVIDENCE
    # -----------------------------------------------------------------------
    try:
        retriever = get_hybrid_retriever()
        hybrid_results = retriever.retrieve(
            query=email,
            top_k=5,
            candidate_k=10,
        )

        adapter = get_retrieval_adapter()
        retrieval_results = adapter.adapt(hybrid_results)

        # Check if any retrieved document is within evidence threshold (0.45)
        distances = retrieval_results.get("distances", [[]])[0]
        has_sufficient_evidence = any(
            d is not None and d <= 0.45 for d in distances
        )

        if not has_sufficient_evidence:
            # Product-related questions receive insufficient_evidence; non-product 'other' gets out_of_scope
            fb_key = (
                "out_of_scope"
                if (category == "other" and not has_product_support_context(email))
                else "insufficient_evidence"
            )
            return {
                "requires_escalation": False,
                "is_escalated": False,
                "escalation_reason": None,
                "response_strategy": "fallback",
                "draft_origin": "template",
                "rag_status": "draft_generated",
                "draft": FALLBACK_TEMPLATES[fb_key],
                "evidence": [],
            }

        # LLM Response Generation
        generator = get_response_generator()
        response = generator.generate(
            ticket=email,
            retrieval_results=retrieval_results,
        )

        if (
            response.get("status") == "escalation_required"
            or not response.get("draft")
            or response.get("draft") == "INSUFFICIENT_EVIDENCE"
        ):
            # Model indicated insufficient evidence to answer safely
            return {
                "requires_escalation": False,
                "is_escalated": False,
                "escalation_reason": None,
                "response_strategy": "fallback",
                "draft_origin": "template",
                "rag_status": "draft_generated",
                "draft": FALLBACK_TEMPLATES["insufficient_evidence"],
                "evidence": response.get("evidence", []),
            }

        return {
            "requires_escalation": False,
            "is_escalated": False,
            "escalation_reason": None,
            "response_strategy": "standard_rag",
            "draft_origin": "llm",
            "rag_status": "draft_generated",
            "draft": response.get("draft"),
            "evidence": response.get("evidence", []),
        }

    except Exception as exc:
        raise TransientAIProcessingError(
            f"AI response generation failed or temporarily unavailable: {str(exc)}"
        ) from exc


# ---------------------------------------------------------------------------
# JOB PROCESSING & OWNERSHIP-PROTECTED PERSISTENCE
# ---------------------------------------------------------------------------

def process_claimed_ticket(
    db: Session,
    ticket_id: int,
    worker_id: str,
    claimed_attempts: int,
) -> dict[str, Any]:
    """
    Process an atomically claimed ticket.

    Workflow:
    1. Verify current ticket existence and claim ownership.
    2. Check that ticket has not already been reviewed.
    3. Execute universal response pipeline outside long-running DB transaction.
    4. Persist results using conditional UPDATE verifying worker_id and attempts.
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise TicketNotFoundError(f"Ticket #{ticket_id} not found.")

    if ticket.review_status in ("approved", "rejected"):
        raise TicketAlreadyReviewedError(f"Ticket #{ticket_id} has already been reviewed.")

    email = ticket.email
    urgency = ticket.urgency
    category = ticket.category

    # Execute universal response pipeline (computation without active DB lock)
    result = execute_rag_pipeline(
        email=email,
        urgency=urgency,
        category=category,
    )

    # Preserve any prior mandatory specialist escalation flags during regeneration
    effective_requires_escalation = bool(
        getattr(ticket, "requires_escalation", False) or result["requires_escalation"]
    )
    effective_escalation_reason = (
        result["escalation_reason"] or getattr(ticket, "escalation_reason", None)
    )

    now_utc = datetime.now(timezone.utc)

    stmt = (
        update(Ticket)
        .where(
            Ticket.id == ticket_id,
            Ticket.locked_by == worker_id,
            Ticket.attempts == claimed_attempts,
        )
        .values(
            queue_status="completed",
            rag_status=result["rag_status"],
            requires_escalation=effective_requires_escalation,
            escalation_reason=effective_escalation_reason,
            response_strategy=result["response_strategy"],
            draft_origin=result["draft_origin"],
            ai_draft=result["draft"],
            rag_evidence=result["evidence"],
            processing_completed_at=now_utc,
            locked_by=None,
            locked_at=None,
            last_error=None,
        )
    )

    update_result = db.execute(stmt)

    if update_result.rowcount == 0:
        db.rollback()
        raise JobOwnershipLostError(
            f"Failed to persist Ticket #{ticket_id}: job ownership was lost or re-claimed."
        )

    db.commit()

    return {
        "ticket_id": ticket_id,
        "queue_status": "completed",
        "rag_status": result["rag_status"],
        "requires_escalation": effective_requires_escalation,
        "escalation_reason": effective_escalation_reason,
        "response_strategy": result["response_strategy"],
        "draft_origin": result["draft_origin"],
        "draft": result["draft"],
        "evidence": result["evidence"],
    }
