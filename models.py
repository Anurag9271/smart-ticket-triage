
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Identity,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.dialects.postgresql import JSONB


class Base(DeclarativeBase):
    pass


class Ticket(Base):
    __tablename__ = "tickets"

    __table_args__ = (
        CheckConstraint(
            "category IN ('billing', 'technical', 'account', 'other')"
        ),
        CheckConstraint(
            "urgency IN ('high', 'medium', 'low')"
        ),
        CheckConstraint(
            "sentiment IN ('positive', 'neutral', 'negative')"
        ),
        CheckConstraint(
            "review_status IN ('pending', 'approved', 'rejected')"
        ),
        CheckConstraint(
            "status IN ('new', 'open', 'in_progress', "
            "'waiting_customer', 'resolved', 'closed')"
        ),
        CheckConstraint(
            "queue_status IN ('not_queued', 'queued', 'processing', 'completed', 'escalated', 'failed')",
            name="check_ticket_queue_status",
        ),
        CheckConstraint(
            "response_strategy IS NULL OR response_strategy IN ('standard_rag', 'safety_constrained', 'fallback')",
            name="check_ticket_response_strategy",
        ),
        CheckConstraint(
            "draft_origin IS NULL OR draft_origin IN ('llm', 'template')",
            name="check_ticket_draft_origin",
        ),
        Index(
            "idx_tickets_queue_claim",
            "queue_status",
            "next_retry_at",
            "base_priority",
            "queued_at",
            postgresql_where="queue_status = 'queued'",
        ),
        Index(
            "idx_tickets_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where="idempotency_key IS NOT NULL",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True),
        primary_key=True,
    )

    idempotency_key: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    email: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    category: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    urgency: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    sentiment: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    review_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="pending",
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="new",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.current_timestamp(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(),
    )

    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


    # --------------------------------------------------
    # AI RESPONSE GENERATION
    # --------------------------------------------------

    ai_draft: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    rag_status: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )

    rag_evidence: Mapped[list | None] = mapped_column(
        JSONB,
        nullable=True,
    )

    reviewed_response: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    requires_escalation: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )

    escalation_reason: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    response_strategy: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )

    draft_origin: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    # --------------------------------------------------
    # PRIORITY QUEUE & AUTOMATED PROCESSING
    # --------------------------------------------------

    queue_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="not_queued",
        index=True,
    )

    base_priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="10",
    )

    queued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    processing_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    max_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="3",
    )

    locked_by: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    last_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

