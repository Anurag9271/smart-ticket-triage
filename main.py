
import os
import secrets
from functools import lru_cache
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Security, status
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database import get_db
from models import Ticket
from ticket_classifier import classify_ticket

from rag.hybrid_retriever import HybridFAQRetriever
from rag.retrieval_adapter import HybridRetrievalAdapter
from rag.response_generator import SupportResponseGenerator

from escalation_policy import evaluate_escalation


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
# RAG DEPENDENCIES
# --------------------------------------------------

@lru_cache(maxsize=1)
def get_hybrid_retriever():
    """
    Initialize the hybrid retriever once per process.

    The retriever combines:
    - ChromaDB semantic search
    - BM25 keyword search
    - Reciprocal Rank Fusion (RRF)
    """
    return HybridFAQRetriever()


@lru_cache(maxsize=1)
def get_retrieval_adapter():
    """
    Convert hybrid retrieval results into the
    format expected by SupportResponseGenerator.
    """
    return HybridRetrievalAdapter(
        max_distance=0.45
    )


@lru_cache(maxsize=1)
def get_response_generator():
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
        description="The customer's email text",
        examples=[
            "I was charged twice for my subscription."
        ],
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
                "created_at": ticket.created_at,
                "updated_at": ticket.updated_at,
                "resolved_at": ticket.resolved_at,
            }
            for ticket in tickets
        ],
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
        "email": ticket.email,
        "category": ticket.category,
        "urgency": ticket.urgency,
        "sentiment": ticket.sentiment,

        # AI response information
        "rag_status": ticket.rag_status,
        "ai_draft": ticket.ai_draft,
        "rag_evidence": ticket.rag_evidence,

        # Human review
        "review_status": ticket.review_status,
        "reviewed_response": ticket.reviewed_response,

        # Lifecycle information
        "status": ticket.status,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "resolved_at": ticket.resolved_at,
    }


# --------------------------------------------------
# CLASSIFY AND CREATE TICKET
# --------------------------------------------------

@app.post("/tickets/classify", status_code=201, dependencies=[Depends(verify_api_key)])
def classify_customer_ticket(
    ticket: TicketRequest,
    db: Session = Depends(get_db),
):
    email = ticket.email.strip()

    if not email:
        raise HTTPException(
            status_code=422,
            detail="Email cannot be empty or whitespace only.",
        )

    try:
        # Step 1: Classify the customer ticket.
        result = classify_ticket(email)

        # Step 2: Create the database record.
        db_ticket = Ticket(
            email=email,
            category=result["category"],
            urgency=result["urgency"],
            sentiment=result["sentiment"],
        )

        # Step 3: Persist the ticket.
        db.add(db_ticket)
        db.commit()
        db.refresh(db_ticket)

        return {
            "id": db_ticket.id,
            "email": db_ticket.email,
            "category": db_ticket.category,
            "urgency": db_ticket.urgency,
            "sentiment": db_ticket.sentiment,
            "review_status": db_ticket.review_status,
            "status": db_ticket.status,
            "created_at": db_ticket.created_at,
            "updated_at": db_ticket.updated_at,
            "resolved_at": db_ticket.resolved_at,
        }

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
# HYBRID RAG DRAFT GENERATION
# --------------------------------------------------

@app.post("/tickets/{ticket_id}/generate-draft", dependencies=[Depends(verify_api_key)])
def generate_ticket_draft(
    ticket_id: int,
    db: Session = Depends(get_db),
):
    """
    Generate and save an AI-assisted response draft.

    Workflow:
    1. Retrieve ticket from PostgreSQL.
    2. Check review status.
    3. Run hybrid FAQ retrieval.
    4. Filter and adapt retrieved evidence.
    5. Generate an Ollama response.
    6. Save the draft or escalation result.
    """

    # Step 1: Find the ticket.
    ticket = db.get(Ticket, ticket_id)

    if ticket is None:
        raise HTTPException(
            status_code=404,
            detail="Ticket not found.",
        )

    # Step 2: Protect completed reviews.
    if ticket.review_status in ("approved", "rejected"):
        raise HTTPException(
            status_code=409,
            detail="This ticket has already been reviewed.",
        )

    # Mandatory escalation check.
    # Critical tickets must not reach RAG generation.

    escalation = evaluate_escalation(
        email=ticket.email,
        urgency=ticket.urgency,
    )

    if escalation["requires_escalation"]:
        try:
            ticket.ai_draft = None
            ticket.rag_status = "escalation_required"
            ticket.rag_evidence = []

            db.commit()
            db.refresh(ticket)

        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(
                status_code=500,
                detail="Failed to save escalation decision.",
            )

        return {
            "ticket_id": ticket.id,
            "category": ticket.category,
            "urgency": ticket.urgency,
            "rag_status": ticket.rag_status,
            "draft": None,
            "reason": escalation["reason"],
            "evidence": [],
            "review_status": ticket.review_status,
        }

    # Step 3: Hybrid retrieval and response generation.
    try:
        retriever = get_hybrid_retriever()

        hybrid_results = retriever.retrieve(
            query=ticket.email,
            top_k=5,
            candidate_k=10,
        )

        # Step 4: Convert hybrid results to the
        # existing generator-compatible format.
        adapter = get_retrieval_adapter()

        retrieval_results = adapter.adapt(
            hybrid_results
        )

        # Step 5: Generate a grounded draft
        # or an insufficient-evidence escalation.
        generator = get_response_generator()

        response = generator.generate(
            ticket=ticket.email,
            retrieval_results=retrieval_results,
        )

    except Exception:
        raise HTTPException(
            status_code=503,
            detail=(
                "AI response generation is "
                "temporarily unavailable."
            ),
        )

    # Step 6: Persist the result.
    try:
        ticket.ai_draft = response["draft"]
        ticket.rag_status = response["status"]
        ticket.rag_evidence = response["evidence"]

        db.commit()
        db.refresh(ticket)

    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Failed to save the AI response.",
        )

    return {
        "ticket_id": ticket.id,
        "category": ticket.category,
        "urgency": ticket.urgency,
        "rag_status": ticket.rag_status,
        "draft": ticket.ai_draft,
        "reason": response["reason"],
        "evidence": ticket.rag_evidence,
        "review_status": ticket.review_status,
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

    if review.action == "approve":

        if (
            ticket.rag_status != "draft_generated"
            or not ticket.ai_draft
        ):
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
        "reviewed_response": ticket.reviewed_response,
        "status": ticket.status,
    }
