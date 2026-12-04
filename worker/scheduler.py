"""
Priority scheduling module for asynchronous ticket triage processing.

Features:
- Urgency-to-base-priority mapping (High=30, Medium=20, Low=10).
- Configurable discrete priority aging using completed waiting intervals:
    Effective Priority = base_priority + floor(waiting_seconds / aging_interval) * aging_step
- Strict FIFO tie-breaking on equal effective priority (queued_at ASC, id ASC).
- Non-preemptive atomic job claiming with PostgreSQL FOR UPDATE SKIP LOCKED.
- Strict eligibility filtering (excluding future next_retry_at, attempts >= max_attempts).
- Short claim transaction lifecycle (no locks held during downstream processing).
- Robust configuration validation.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from models import Ticket


# ---------------------------------------------------------------------------
# URGENCY TO BASE PRIORITY MAPPING
# ---------------------------------------------------------------------------

URGENCY_PRIORITY_MAP: dict[str, int] = {
    "high": 30,
    "medium": 20,
    "low": 10,
}

DEFAULT_BASE_PRIORITY: int = 10


def get_base_priority_for_urgency(urgency: str | None) -> int:
    """
    Map customer ticket urgency to initial base priority points.
    Preserves original urgency string in ticket model.
    """
    if not urgency:
        return DEFAULT_BASE_PRIORITY
    return URGENCY_PRIORITY_MAP.get(urgency.lower().strip(), DEFAULT_BASE_PRIORITY)


# ---------------------------------------------------------------------------
# SCHEDULER CONFIGURATION
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SchedulerConfig:
    """
    Configuration parameters for priority queue scheduling and aging.
    """
    aging_interval_seconds: int = 30
    aging_step_points: int = 5
    default_max_attempts: int = 3
    lock_timeout_seconds: int = 300

    def __post_init__(self):
        if not isinstance(self.aging_interval_seconds, int) or self.aging_interval_seconds <= 0:
            raise ValueError("aging_interval_seconds must be a positive integer greater than 0.")
        if not isinstance(self.aging_step_points, int) or self.aging_step_points < 0:
            raise ValueError("aging_step_points must be a non-negative integer.")
        if not isinstance(self.default_max_attempts, int) or self.default_max_attempts <= 0:
            raise ValueError("default_max_attempts must be an integer greater than 0.")
        if not isinstance(self.lock_timeout_seconds, int) or self.lock_timeout_seconds <= 0:
            raise ValueError("lock_timeout_seconds must be an integer greater than 0.")

    @classmethod
    def from_env(cls) -> "SchedulerConfig":
        """Build SchedulerConfig from environment variables with validated defaults."""
        return cls(
            aging_interval_seconds=int(os.getenv("AGING_INTERVAL_SECONDS", "30")),
            aging_step_points=int(os.getenv("AGING_STEP_POINTS", "5")),
            default_max_attempts=int(os.getenv("DEFAULT_MAX_ATTEMPTS", "3")),
            lock_timeout_seconds=int(os.getenv("LOCK_TIMEOUT_SECONDS", "300")),
        )


# ---------------------------------------------------------------------------
# EFFECTIVE PRIORITY CALCULATION
# ---------------------------------------------------------------------------

def calculate_effective_priority(
    base_priority: int,
    queued_at: datetime | None,
    current_time: datetime | None = None,
    config: SchedulerConfig | None = None,
) -> int:
    """
    Calculate discrete effective priority using completed waiting intervals:
    Effective Priority = base_priority + floor(waiting_seconds / aging_interval) * aging_step

    Guarantees:
    - If queued_at is None, returns base_priority with 0 aging bonus.
    - Uses math.floor for discrete stepped aging (no partial interval credit).
    - Prevents negative aging bonus if current_time < queued_at (clock skew).
    """
    if queued_at is None:
        return base_priority

    cfg = config or SchedulerConfig()
    now = current_time or datetime.now(timezone.utc)

    # Normalize timezone awareness
    if queued_at.tzinfo is None:
        queued_at = queued_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    waiting_seconds = max(0.0, (now - queued_at).total_seconds())
    completed_intervals = math.floor(waiting_seconds / cfg.aging_interval_seconds)
    aging_bonus = completed_intervals * cfg.aging_step_points

    return base_priority + aging_bonus


# ---------------------------------------------------------------------------
# ATOMIC JOB CLAIMING (POSTGRESQL FOR UPDATE SKIP LOCKED)
# ---------------------------------------------------------------------------

CLAIM_TICKET_SQL = text("""
    WITH candidate AS (
        SELECT id
        FROM tickets
        WHERE queue_status = 'queued'
          AND queued_at IS NOT NULL
          AND attempts < max_attempts
          AND (next_retry_at IS NULL OR next_retry_at <= NOW())
        ORDER BY
            (base_priority + FLOOR(GREATEST(0.0, EXTRACT(EPOCH FROM (NOW() - queued_at))) / :aging_interval) * :aging_step) DESC,
            queued_at ASC,
            id ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    UPDATE tickets
    SET queue_status = 'processing',
        processing_started_at = NOW(),
        locked_by = :worker_id,
        locked_at = NOW(),
        attempts = attempts + 1
    FROM candidate
    WHERE tickets.id = candidate.id
    RETURNING
        tickets.id,
        tickets.email,
        tickets.category,
        tickets.urgency,
        tickets.base_priority,
        tickets.attempts,
        tickets.max_attempts,
        tickets.queued_at,
        tickets.processing_started_at,
        tickets.locked_by,
        tickets.locked_at;
""")


def claim_next_ticket(
    db: Session,
    worker_id: str,
    config: SchedulerConfig | None = None,
) -> dict[str, Any] | None:
    """
    Atomically claim the highest effective priority eligible ticket using
    PostgreSQL FOR UPDATE SKIP LOCKED.

    - Increments attempts by exactly 1.
    - Sets queue_status = 'processing' and locked_by / locked_at.
    - Commits the claim transaction immediately, releasing row locks so downstream
      RAG/LLM operations do not hold open database transactions.
    - Returns ticket attributes as a dict, or None if no eligible jobs exist.
    """
    if not worker_id or not isinstance(worker_id, str):
        raise ValueError("worker_id must be a non-empty string.")

    cfg = config or SchedulerConfig()

    try:
        result = db.execute(
            CLAIM_TICKET_SQL,
            {
                "worker_id": worker_id.strip(),
                "aging_interval": cfg.aging_interval_seconds,
                "aging_step": cfg.aging_step_points,
            },
        ).mappings().first()

        if result:
            db.commit()
            return dict(result)

        db.rollback()
        return None

    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------------------
# QUEUE LIFECYCLE HELPERS
# ---------------------------------------------------------------------------

def enqueue_ticket(
    db: Session,
    ticket: Ticket,
    urgency: str | None = None,
    now: datetime | None = None,
) -> Ticket:
    """
    Explicitly transition a ticket into the 'queued' state with mapped base priority.
    """
    current_time = now or datetime.now(timezone.utc)
    effective_urgency = urgency or ticket.urgency

    ticket.queue_status = "queued"
    ticket.base_priority = get_base_priority_for_urgency(effective_urgency)
    ticket.queued_at = current_time
    ticket.processing_started_at = None
    ticket.processing_completed_at = None
    ticket.locked_by = None
    ticket.locked_at = None
    ticket.next_retry_at = None
    ticket.last_error = None

    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    return ticket


def complete_ticket_processing(
    db: Session,
    ticket_id: int,
    ai_draft: str | None,
    rag_status: str | None,
    rag_evidence: list | None,
) -> Ticket:
    """
    Mark a claimed ticket as completed and persist generated AI draft outputs.
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise ValueError(f"Ticket #{ticket_id} not found.")

    ticket.queue_status = "completed"
    ticket.processing_completed_at = datetime.now(timezone.utc)
    ticket.locked_by = None
    ticket.locked_at = None
    ticket.ai_draft = ai_draft
    ticket.rag_status = rag_status
    ticket.rag_evidence = rag_evidence

    db.commit()
    db.refresh(ticket)
    return ticket


def escalate_ticket_processing(
    db: Session,
    ticket_id: int,
    reason: str,
) -> Ticket:
    """
    Mark a claimed ticket as escalated to human support (zero draft generated).
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise ValueError(f"Ticket #{ticket_id} not found.")

    ticket.queue_status = "escalated"
    ticket.processing_completed_at = datetime.now(timezone.utc)
    ticket.locked_by = None
    ticket.locked_at = None
    ticket.ai_draft = None
    ticket.rag_status = "escalation_required"
    ticket.rag_evidence = []
    ticket.last_error = None

    db.commit()
    db.refresh(ticket)
    return ticket


def release_failed_ticket(
    db: Session,
    ticket_id: int,
    error_message: str,
    next_retry_at: datetime | None = None,
) -> Ticket:
    """
    Handle processing failure: if attempts >= max_attempts, set queue_status='failed'.
    Otherwise return to 'queued' with optional backoff next_retry_at.
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise ValueError(f"Ticket #{ticket_id} not found.")

    ticket.locked_by = None
    ticket.locked_at = None
    ticket.last_error = error_message

    if ticket.attempts >= ticket.max_attempts:
        ticket.queue_status = "failed"
        ticket.processing_completed_at = datetime.now(timezone.utc)
        ticket.next_retry_at = None
    else:
        ticket.queue_status = "queued"
        ticket.next_retry_at = next_retry_at

    db.commit()
    db.refresh(ticket)
    return ticket
