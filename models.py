
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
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
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True),
        primary_key=True,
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

