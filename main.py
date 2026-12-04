
import os
import secrets
from datetime import datetime, timezone
from functools import lru_cache
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, Security, status
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from database import get_db
from models import Ticket
from ticket_classifier import classify_ticket

from services.ticket_service import (
    get_hybrid_retriever,
    get_retrieval_adapter,
    get_response_generator,
    execute_rag_pipeline,
)
from worker.scheduler import (
    URGENCY_PRIORITY_MAP,
    SchedulerConfig,
    calculate_effective_priority,
    get_base_priority_for_urgency,
)

from escalation_policy import evaluate_escalation
from sanitization import mask_sensitive_data, validate_ticket_content

default_scheduler_config = SchedulerConfig.from_env()


# --------------------------------------------------
# FASTAPI APPLICATION
# --------------------------------------------------

app = FastAPI(
    title="Smart Customer Support Ticket Triage",
    description=(
        "API for classifying, storing, and managing "
        "customer support tickets with hybrid RAG "
        "and human review."
    ),
    version="1.3.0",
)



# --------------------------------------------------
# SECURITY & AUTHENTICATION
# --------------------------------------------------

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def verify_api_key(
    api_key: str | None = Security(api_key_header),
) -> str | None:
    """
    Validate the X-API-Key header against the configured API_KEY environment variable.
    If API_KEY is set, requests without a valid matching key are rejected.
    """
    expected_key = os.getenv("API_KEY")
    if expected_key:
        if not api_key or not secrets.compare_digest(api_key, expected_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing API Key.",
            )
    return api_key


# --------------------------------------------------
# REQUEST MODELS
# --------------------------------------------------

class TicketRequest(BaseModel):
    email: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description=(
            "The customer's email text (max 4,000 characters). Note: Field length "
            "is an initial MVP application boundary, not a substitute for HTTP request-body "
            "size limits or rate-limiting safeguards."
        ),
        examples=[
            "I was charged twice for my subscription."
        ],
    )
    idempotency_key: str | None = Field(
        default=None,
        max_length=64,
        description="Optional client-generated idempotency key to prevent duplicate ticket creation.",
    )


class TicketStatusUpdate(BaseModel):
    status: Literal[
        "new",
        "open",
        "in_progress",
        "waiting_customer",
        "resolved",
        "closed",
    ]


class TicketReviewRequest(BaseModel):
    action: Literal["approve", "reject"]
    response: str | None = None


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.get("/health")
def health_check():
    """
    Basic application health check.

    This confirms the API is running, not that
    PostgreSQL, ChromaDB, or Ollama are available.
    """
    return {
        "status": "healthy",
        "message": "Ticket triage API is running",
    }


# --------------------------------------------------
# LIST TICKETS
# --------------------------------------------------

@app.get("/tickets", dependencies=[Depends(verify_api_key)])
def list_tickets(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    total = db.scalar(
        select(func.count()).select_from(Ticket)
    )

    statement = (
        select(Ticket)
        .order_by(
            Ticket.created_at.desc(),
            Ticket.id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )

    tickets = db.scalars(statement).all()

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "tickets": [
            {
                "id": ticket.id,
                "email": ticket.email,
                "category": ticket.category,
                "urgency": ticket.urgency,
                "sentiment": ticket.sentiment,
                "review_status": ticket.review_status,
                "status": ticket.status,
                "requires_escalation": getattr(ticket, "requires_escalation", False),
                "escalation_reason": getattr(ticket, "escalation_reason", None),
                "response_strategy": getattr(ticket, "response_strategy", None),
                "draft_origin": getattr(ticket, "draft_origin", None),
                "queue_status": ticket.queue_status,
                "base_priority": ticket.base_priority,
                "queued_at": ticket.queued_at,
                "processing_started_at": ticket.processing_started_at,
                "processing_completed_at": ticket.processing_completed_at,
                "attempts": ticket.attempts,
                "max_attempts": ticket.max_attempts,
                "next_retry_at": ticket.next_retry_at,
                "last_error": ticket.last_error,
                "created_at": ticket.created_at,
                "updated_at": ticket.updated_at,
                "resolved_at": ticket.resolved_at,
            }
            for ticket in tickets
        ],
    }


# --------------------------------------------------
# QUEUE MONITORING STATUS
# --------------------------------------------------

@app.get("/tickets/queue/status", dependencies=[Depends(verify_api_key)])
def get_queue_status(db: Session = Depends(get_db)):
    """
    Queue health, turnarounds, and pending item monitoring.
    """
    counts_map = dict(
        db.execute(
            select(Ticket.queue_status, func.count()).group_by(Ticket.queue_status)
        ).all()
    )

    valid_statuses = [
        "queued",
        "processing",
        "completed",
        "escalated",
        "failed",
        "not_queued",
    ]
    summary = {s: counts_map.get(s, 0) for s in valid_statuses}
    summary["total"] = sum(counts_map.values())

    # Distinguish specialist escalation, human approval, and customer ticket resolution
    specialist_escalated = db.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.requires_escalation == True)
    ) or 0
    human_approved = db.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.review_status == "approved")
    ) or 0
    customer_resolved = db.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.status.in_(["resolved", "closed"]))
    ) or 0

    summary["specialist_escalated"] = specialist_escalated
    summary["human_approved"] = human_approved
    summary["customer_resolved"] = customer_resolved

    now_utc = datetime.now(timezone.utc)
    active_query = (
        select(Ticket)
        .where(Ticket.queue_status.in_(["queued", "processing"]))
        .order_by(Ticket.base_priority.desc(), Ticket.queued_at.asc())
        .limit(50)
    )
    active_tickets = db.scalars(active_query).all()

    active_items = []
    for t in active_tickets:
        wait_seconds = 0
        claim_time = t.processing_started_at or t.locked_at
        is_processing = (t.queue_status == "processing")

        if t.queued_at:
            queued_dt = t.queued_at if t.queued_at.tzinfo else t.queued_at.replace(tzinfo=timezone.utc)
            if is_processing and claim_time:
                claim_dt = claim_time if claim_time.tzinfo else claim_time.replace(tzinfo=timezone.utc)
                wait_seconds = max(0, int((claim_dt - queued_dt).total_seconds()))
            else:
                wait_seconds = max(0, int((now_utc - queued_dt).total_seconds()))

        # Freeze effective priority calculation at claim time for processing tickets
        eval_time = (
            (claim_time if claim_time.tzinfo else claim_time.replace(tzinfo=timezone.utc))
            if (is_processing and claim_time)
            else now_utc
        )
        eff_priority = calculate_effective_priority(
            t.base_priority if t.base_priority is not None else 10,
            t.queued_at or now_utc,
            eval_time,
            default_scheduler_config,
        )

        processing_duration_seconds = None
        if is_processing and claim_time:
            claim_dt = claim_time if claim_time.tzinfo else claim_time.replace(tzinfo=timezone.utc)
            processing_duration_seconds = max(0, int((now_utc - claim_dt).total_seconds()))

        active_items.append({
            "id": t.id,
            "category": t.category,
            "urgency": t.urgency,
            "base_priority": t.base_priority,
            "effective_priority": eff_priority,
            "queue_status": t.queue_status,
            "queued_at": t.queued_at,
            "wait_time_seconds": wait_seconds,
            "processing_duration_seconds": processing_duration_seconds,
            "attempts": t.attempts,
            "max_attempts": t.max_attempts,
            "locked_by": t.locked_by,
            "next_retry_at": t.next_retry_at,
        })

    return {
        "summary": summary,
        "scheduler_config": {
            "priority_weights": URGENCY_PRIORITY_MAP,
            "aging_interval_seconds": default_scheduler_config.aging_interval_seconds,
            "aging_step_points": default_scheduler_config.aging_step_points,
            "default_max_attempts": default_scheduler_config.default_max_attempts,
        },
        "active_queue_count": len(active_items),
        "active_items": active_items,
    }


# --------------------------------------------------
# GET SINGLE TICKET DETAILS
# --------------------------------------------------

@app.get("/tickets/{ticket_id}", dependencies=[Depends(verify_api_key)])
def get_ticket(
    ticket_id: int,
    db: Session = Depends(get_db),
):
    ticket = db.get(Ticket, ticket_id)

    if ticket is None:
        raise HTTPException(
            status_code=404,
            detail="Ticket not found.",
        )

    return {
        "id": ticket.id,
        "idempotency_key": getattr(ticket, "idempotency_key", None),
        "email": ticket.email,
        "category": ticket.category,
        "urgency": ticket.urgency,
        "sentiment": ticket.sentiment,

        # AI response information
        "rag_status": ticket.rag_status,
        "requires_escalation": getattr(ticket, "requires_escalation", False),
        "escalation_reason": getattr(ticket, "escalation_reason", None),
        "response_strategy": getattr(ticket, "response_strategy", None),
        "draft_origin": getattr(ticket, "draft_origin", None),
        "ai_draft": ticket.ai_draft,
        "rag_evidence": ticket.rag_evidence,

        # Human review
        "review_status": ticket.review_status,
        "reviewed_response": ticket.reviewed_response,

        # Priority queue information
        "queue_status": ticket.queue_status,
        "base_priority": ticket.base_priority,
        "queued_at": ticket.queued_at,
        "processing_started_at": ticket.processing_started_at,
        "processing_completed_at": ticket.processing_completed_at,
        "attempts": ticket.attempts,
        "max_attempts": ticket.max_attempts,
        "locked_by": ticket.locked_by,
        "locked_at": ticket.locked_at,
        "next_retry_at": ticket.next_retry_at,
        "last_error": ticket.last_error,

        # Lifecycle information
        "status": ticket.status,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "resolved_at": ticket.resolved_at,
    }


def _format_ticket_response(t: Ticket) -> dict:
    return {
        "id": t.id,
        "idempotency_key": getattr(t, "idempotency_key", None),
        "email": t.email,
        "category": t.category,
        "urgency": t.urgency,
        "sentiment": t.sentiment,
        "review_status": t.review_status,
        "status": t.status,
        "queue_status": t.queue_status,
        "base_priority": t.base_priority,
        "queued_at": t.queued_at,
        "attempts": t.attempts,
        "max_attempts": t.max_attempts,
        "created_at": t.created_at,
        "updated_at": t.updated_at,
        "resolved_at": t.resolved_at,
    }


# --------------------------------------------------
# CLASSIFY AND CREATE TICKET
# --------------------------------------------------

@app.post("/tickets/classify", status_code=201, dependencies=[Depends(verify_api_key)])
def classify_customer_ticket(
    ticket: TicketRequest,
    response: Response,
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
):
    try:
        # Step 1: Validate ticket content (length, empty, meaningless symbols/numbers)
        validated_text = validate_ticket_content(ticket.email, max_length=4000)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        )

    # Step 2: Apply sensitive information masking before persistence, classification, or retrieval
    sanitized_email = mask_sensitive_data(validated_text)

    # Determine effective idempotency key from header or request body
    effective_idempotency_key = (idempotency_key_header or ticket.idempotency_key or "").strip() or None

    # Step 3: Check for existing idempotency key to prevent duplicate processing
    if effective_idempotency_key:
        try:
            existing = db.scalar(
                select(Ticket).where(Ticket.idempotency_key == effective_idempotency_key)
            )
            if existing:
                if existing.email == sanitized_email:
                    response.status_code = status.HTTP_200_OK
                    return _format_ticket_response(existing)
                else:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Idempotency key has already been used with a different request payload.",
                    )
        except HTTPException:
            raise
        except SQLAlchemyError:
            db.rollback()

    try:
        # Step 4: Classify the customer ticket.
        result = classify_ticket(sanitized_email)

        now_utc = datetime.now(timezone.utc)
        base_p = get_base_priority_for_urgency(result["urgency"])

        # Step 5: Create the database record with queue foundation.
        db_ticket = Ticket(
            idempotency_key=effective_idempotency_key,
            email=sanitized_email,
            category=result["category"],
            urgency=result["urgency"],
            sentiment=result["sentiment"],
            queue_status="queued",
            base_priority=base_p,
            queued_at=now_utc,
            attempts=0,
            max_attempts=default_scheduler_config.default_max_attempts,
        )

        # Step 6: Persist the ticket with concurrency conflict handling.
        db.add(db_ticket)
        try:
            db.commit()
            db.refresh(db_ticket)
        except IntegrityError:
            db.rollback()
            # Concurrency race condition: another request inserted with the same key simultaneously
            if effective_idempotency_key:
                winning = db.scalar(
                    select(Ticket).where(Ticket.idempotency_key == effective_idempotency_key)
                )
                if winning:
                    if winning.email == sanitized_email:
                        response.status_code = status.HTTP_200_OK
                        return _format_ticket_response(winning)
                    else:
                        raise HTTPException(
                            status_code=status.HTTP_409_CONFLICT,
                            detail="Idempotency key has already been used with a different request payload.",
                        )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Database conflict while creating ticket.",
            )

        return _format_ticket_response(db_ticket)

    except HTTPException:
        raise
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Failed to save the ticket to the database.",
        )
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Ticket classification failed.",
        )


# --------------------------------------------------
# TICKET LIFECYCLE MANAGEMENT
# --------------------------------------------------

@app.patch("/tickets/{ticket_id}/status", dependencies=[Depends(verify_api_key)])
def update_ticket_status(
    ticket_id: int,
    update: TicketStatusUpdate,
    db: Session = Depends(get_db),
):
    ticket = db.get(Ticket, ticket_id)

    if ticket is None:
        raise HTTPException(
            status_code=404,
            detail="Ticket not found.",
        )

    allowed_transitions = {
        "new": ["open"],
        "open": [
            "in_progress",
            "waiting_customer",
            "resolved",
        ],
        "in_progress": [
            "waiting_customer",
            "resolved",
        ],
        "waiting_customer": [
            "open",
            "in_progress",
            "resolved",
        ],
        "resolved": [
            "open",
            "closed",
        ],
        "closed": [],
    }

    current_status = ticket.status
    new_status = update.status

    # Idempotent request: no update required.
    if current_status == new_status:
        pass

    elif new_status not in allowed_transitions[current_status]:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot transition ticket from "
                f"'{current_status}' to '{new_status}'."
            ),
        )

    else:
        try:
            ticket.status = new_status

            if new_status == "resolved":
                ticket.resolved_at = func.current_timestamp()

            elif (
                current_status == "resolved"
                and new_status == "open"
            ):
                ticket.resolved_at = None

            db.commit()
            db.refresh(ticket)

        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(
                status_code=500,
                detail="Failed to update ticket status.",
            )

    return {
        "id": ticket.id,
        "idempotency_key": getattr(ticket, "idempotency_key", None),
        "email": ticket.email,
        "category": ticket.category,
        "urgency": ticket.urgency,
        "sentiment": ticket.sentiment,
        "review_status": ticket.review_status,
        "status": ticket.status,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "resolved_at": ticket.resolved_at,
    }


# --------------------------------------------------
# CONTROLLED ENQUEUE / RETRY DRAFT GENERATION
# --------------------------------------------------

@app.post("/tickets/{ticket_id}/generate-draft", dependencies=[Depends(verify_api_key)])
def generate_ticket_draft(
    ticket_id: int,
    db: Session = Depends(get_db),
):
    """
    Controlled enqueue/retry endpoint for background AI response generation.

    Workflow:
    1. Retrieve ticket from PostgreSQL.
    2. Protect completed human reviews (409).
    3. Idempotently return existing results if already completed or escalated.
    4. Return active state if already queued or processing in the background.
    5. Re-enqueue or schedule retry if not_queued or failed.
    """

    ticket = db.get(Ticket, ticket_id)

    if ticket is None:
        raise HTTPException(
            status_code=404,
            detail="Ticket not found.",
        )

    # Protect approved human reviews (never silently overwrite an approved response)
    if ticket.review_status == "approved":
        raise HTTPException(
            status_code=409,
            detail="This ticket has already been approved and cannot be overwritten.",
        )

    # Prevent duplicate active enqueue/regeneration requests
    if ticket.queue_status in ("queued", "processing"):
        return {
            "ticket_id": ticket.id,
            "category": ticket.category,
            "urgency": ticket.urgency,
            "queue_status": ticket.queue_status,
            "rag_status": ticket.rag_status,
            "requires_escalation": getattr(ticket, "requires_escalation", False),
            "escalation_reason": getattr(ticket, "escalation_reason", None),
            "response_strategy": getattr(ticket, "response_strategy", None),
            "draft_origin": getattr(ticket, "draft_origin", None),
            "draft": ticket.ai_draft,
            "evidence": ticket.rag_evidence,
            "review_status": ticket.review_status,
            "message": "Ticket is currently queued or being processed in the background.",
        }

    # Allow recovery of rejected responses via background worker regeneration
    is_rejected_recovery = (ticket.review_status == "rejected")

    if not is_rejected_recovery:
        # If completed, return existing draft
        if ticket.queue_status == "completed":
            return {
                "ticket_id": ticket.id,
                "category": ticket.category,
                "urgency": ticket.urgency,
                "queue_status": ticket.queue_status,
                "rag_status": ticket.rag_status,
                "requires_escalation": getattr(ticket, "requires_escalation", False),
                "escalation_reason": getattr(ticket, "escalation_reason", None),
                "response_strategy": getattr(ticket, "response_strategy", None),
                "draft_origin": getattr(ticket, "draft_origin", None),
                "draft": ticket.ai_draft,
                "evidence": ticket.rag_evidence,
                "review_status": ticket.review_status,
                "message": "AI draft has already been generated.",
            }

        # If escalated, return escalation status
        if ticket.queue_status == "escalated":
            return {
                "ticket_id": ticket.id,
                "category": ticket.category,
                "urgency": ticket.urgency,
                "queue_status": ticket.queue_status,
                "rag_status": ticket.rag_status,
                "requires_escalation": getattr(ticket, "requires_escalation", False),
                "escalation_reason": getattr(ticket, "escalation_reason", None),
                "response_strategy": getattr(ticket, "response_strategy", None),
                "draft_origin": getattr(ticket, "draft_origin", None),
                "draft": ticket.ai_draft,
                "evidence": ticket.rag_evidence,
                "review_status": ticket.review_status,
                "message": "AI draft has already been generated." if ticket.ai_draft else "Ticket has already been escalated.",
            }

    # Enqueue for background processing (not_queued, failed, or rejected recovery)
    # Note: preserves ai_draft, original ticket ID, customer email, and lifecycle status
    # until the background worker successfully persists a replacement draft.
    now_utc = datetime.now(timezone.utc)
    try:
        # Reevaluate stored customer message using current classification, urgency, and escalation policies
        if isinstance(ticket.email, str) and ticket.email.strip():
            reclassified = classify_ticket(ticket.email)
            esc_eval = evaluate_escalation(
                email=ticket.email,
                urgency=reclassified["urgency"],
            )
            ticket.category = reclassified["category"]
            ticket.urgency = reclassified["urgency"]
            ticket.sentiment = reclassified["sentiment"]
            ticket.base_priority = get_base_priority_for_urgency(reclassified["urgency"])

            # Preserve existing mandatory escalation flags (never silently clear)
            prior_escalation = bool(getattr(ticket, "requires_escalation", False))
            new_escalation = bool(esc_eval["requires_escalation"])
            ticket.requires_escalation = prior_escalation or new_escalation
            if esc_eval["reason"]:
                ticket.escalation_reason = esc_eval["reason"]
            elif not prior_escalation:
                ticket.escalation_reason = None

        if is_rejected_recovery:
            ticket.review_status = "pending"
            ticket.reviewed_response = None
        ticket.queue_status = "queued"
        if getattr(ticket, "base_priority", None) is None:
            ticket.base_priority = get_base_priority_for_urgency(ticket.urgency)
        ticket.queued_at = now_utc
        ticket.processing_started_at = None
        ticket.processing_completed_at = None
        ticket.locked_by = None
        ticket.locked_at = None
        ticket.next_retry_at = None
        ticket.last_error = None
        ticket.attempts = 0

        db.commit()
        db.refresh(ticket)
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Failed to enqueue ticket for AI response generation.",
        )
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Failed to reevaluate and enqueue ticket for AI response generation.",
        )

    return {
        "ticket_id": ticket.id,
        "category": ticket.category,
        "urgency": ticket.urgency,
        "sentiment": getattr(ticket, "sentiment", None),
        "base_priority": getattr(ticket, "base_priority", None),
        "queue_status": ticket.queue_status,
        "rag_status": ticket.rag_status,
        "requires_escalation": getattr(ticket, "requires_escalation", False),
        "escalation_reason": getattr(ticket, "escalation_reason", None),
        "response_strategy": getattr(ticket, "response_strategy", None),
        "draft_origin": getattr(ticket, "draft_origin", None),
        "draft": ticket.ai_draft,
        "evidence": ticket.rag_evidence,
        "review_status": ticket.review_status,
        "message": (
            "Rejected ticket has been reclassified and queued for background response regeneration."
            if is_rejected_recovery
            else "Ticket has been queued for background AI response generation."
        ),
    }


# --------------------------------------------------
# SUPPORT AGENT REVIEW
# --------------------------------------------------

@app.patch("/tickets/{ticket_id}/review", dependencies=[Depends(verify_api_key)])
def review_ticket(
    ticket_id: int,
    review: TicketReviewRequest,
    db: Session = Depends(get_db),
):
    ticket = db.get(Ticket, ticket_id)

    if ticket is None:
        raise HTTPException(
            status_code=404,
            detail="Ticket not found.",
        )

    if ticket.review_status != "pending":
        raise HTTPException(
            status_code=409,
            detail="This ticket has already been reviewed.",
        )

    if ticket.queue_status in ("queued", "processing"):
        raise HTTPException(
            status_code=409,
            detail="Cannot submit review while response regeneration is in progress.",
        )

    if review.action == "approve":

        if not ticket.ai_draft:
            raise HTTPException(
                status_code=409,
                detail="No AI draft is available for approval.",
            )

        final_response = (
            review.response.strip()
            if review.response is not None
            else ticket.ai_draft
        )

        if not final_response:
            raise HTTPException(
                status_code=422,
                detail="Approved response cannot be empty.",
            )

        ticket.review_status = "approved"
        ticket.reviewed_response = final_response

    else:
        ticket.review_status = "rejected"
        ticket.reviewed_response = None

    try:
        db.commit()
        db.refresh(ticket)

    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Failed to save ticket review.",
        )

    return {
        "ticket_id": ticket.id,
        "review_status": ticket.review_status,
        "rag_status": ticket.rag_status,
        "requires_escalation": getattr(ticket, "requires_escalation", False),
        "escalation_reason": getattr(ticket, "escalation_reason", None),
        "response_strategy": getattr(ticket, "response_strategy", None),
        "draft_origin": getattr(ticket, "draft_origin", None),
        "reviewed_response": ticket.reviewed_response,
        "status": ticket.status,
    }
