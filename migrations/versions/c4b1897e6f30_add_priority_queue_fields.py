"""add_priority_queue_fields

Revision ID: c4b1897e6f30
Revises: 262be8624c63
Create Date: 2026-11-27 15:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c4b1897e6f30'
down_revision: Union[str, Sequence[str], None] = '262be8624c63'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Safely add priority queue fields, constraints, indexes and backfill historical records."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_columns = {col["name"] for col in insp.get_columns("tickets")}

    # 1. Add queue columns safely if not present
    if "queue_status" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "queue_status",
                sa.String(length=20),
                server_default="not_queued",
                nullable=False,
            ),
        )

    if "base_priority" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "base_priority",
                sa.Integer(),
                server_default="10",
                nullable=False,
            ),
        )

    if "queued_at" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "queued_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
        )

    if "processing_started_at" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "processing_started_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
        )

    if "processing_completed_at" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "processing_completed_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
        )

    if "attempts" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "attempts",
                sa.Integer(),
                server_default="0",
                nullable=False,
            ),
        )

    if "max_attempts" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "max_attempts",
                sa.Integer(),
                server_default="3",
                nullable=False,
            ),
        )

    if "locked_by" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "locked_by",
                sa.String(length=50),
                nullable=True,
            ),
        )

    if "locked_at" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "locked_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
        )

    if "next_retry_at" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "next_retry_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
        )

    if "last_error" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "last_error",
                sa.Text(),
                nullable=True,
            ),
        )

    # 2. Add queue_status check constraint safely
    existing_constraints = {c["name"] for c in insp.get_check_constraints("tickets")}
    if "check_ticket_queue_status" not in existing_constraints:
        op.create_check_constraint(
            "check_ticket_queue_status",
            "tickets",
            "queue_status IN ('not_queued', 'queued', 'processing', 'completed', 'escalated', 'failed')",
        )

    # 3. Add scheduling indexes safely
    existing_indexes = {idx["name"] for idx in insp.get_indexes("tickets")}
    if "idx_tickets_queue_status" not in existing_indexes:
        op.create_index(
            "idx_tickets_queue_status",
            "tickets",
            ["queue_status"],
            unique=False,
        )

    if "idx_tickets_queue_claim" not in existing_indexes:
        op.create_index(
            "idx_tickets_queue_claim",
            "tickets",
            ["queue_status", "next_retry_at", "base_priority", "queued_at"],
            unique=False,
            postgresql_where=sa.text("queue_status = 'queued'"),
        )

    # 4. Backfill historical records
    # Map base_priority based on existing urgency
    op.execute("""
        UPDATE tickets
        SET base_priority = CASE
            WHEN urgency = 'high' THEN 30
            WHEN urgency = 'medium' THEN 20
            WHEN urgency = 'low' THEN 10
            ELSE 10
        END;
    """)

    # Backfill queue_status:
    # 4a. Existing escalated tickets -> escalated
    op.execute("""
        UPDATE tickets
        SET queue_status = 'escalated'
        WHERE rag_status = 'escalation_required';
    """)

    # 4b. Existing generated or reviewed drafts -> completed
    op.execute("""
        UPDATE tickets
        SET queue_status = 'completed'
        WHERE (ai_draft IS NOT NULL OR review_status IN ('approved', 'rejected') OR rag_status = 'draft_generated')
          AND queue_status != 'escalated';
    """)

    # 4c. Historical unprocessed tickets -> not_queued
    op.execute("""
        UPDATE tickets
        SET queue_status = 'not_queued'
        WHERE queue_status NOT IN ('escalated', 'completed');
    """)


def downgrade() -> None:
    """Safely remove priority queue indexes, constraints, and columns."""
    conn = op.get_bind()
    insp = sa.inspect(conn)

    existing_indexes = {idx["name"] for idx in insp.get_indexes("tickets")}
    if "idx_tickets_queue_claim" in existing_indexes:
        op.drop_index("idx_tickets_queue_claim", table_name="tickets")
    if "idx_tickets_queue_status" in existing_indexes:
        op.drop_index("idx_tickets_queue_status", table_name="tickets")

    existing_constraints = {c["name"] for c in insp.get_check_constraints("tickets")}
    if "check_ticket_queue_status" in existing_constraints:
        op.drop_constraint("check_ticket_queue_status", "tickets", type_="check")

    existing_columns = {col["name"] for col in insp.get_columns("tickets")}
    cols_to_drop = [
        "last_error",
        "next_retry_at",
        "locked_at",
        "locked_by",
        "max_attempts",
        "attempts",
        "processing_completed_at",
        "processing_started_at",
        "queued_at",
        "base_priority",
        "queue_status",
    ]
    for col in cols_to_drop:
        if col in existing_columns:
            op.drop_column("tickets", col)
