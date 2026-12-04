"""add_response_strategy_and_escalation_fields

Revision ID: d7e8f192b034
Revises: c4b1897e6f30
Create Date: 2026-11-30 14:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7e8f192b034'
down_revision: Union[str, Sequence[str], None] = 'c4b1897e6f30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Safely add response strategy and escalation fields, constraints, and backfill historical records."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_columns = {col["name"] for col in insp.get_columns("tickets")}

    # 1. Add escalation and response strategy columns safely if not present
    if "requires_escalation" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "requires_escalation",
                sa.Boolean(),
                server_default=sa.text("false"),
                nullable=False,
            ),
        )

    if "escalation_reason" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "escalation_reason",
                sa.String(length=50),
                nullable=True,
            ),
        )

    if "response_strategy" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "response_strategy",
                sa.String(length=30),
                nullable=True,
            ),
        )

    if "draft_origin" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "draft_origin",
                sa.String(length=20),
                nullable=True,
            ),
        )

    # 2. Add check constraints safely
    existing_constraints = {c["name"] for c in insp.get_check_constraints("tickets")}
    if "check_ticket_response_strategy" not in existing_constraints:
        op.create_check_constraint(
            "check_ticket_response_strategy",
            "tickets",
            "response_strategy IS NULL OR response_strategy IN ('standard_rag', 'safety_constrained', 'fallback')",
        )

    if "check_ticket_draft_origin" not in existing_constraints:
        op.create_check_constraint(
            "check_ticket_draft_origin",
            "tickets",
            "draft_origin IS NULL OR draft_origin IN ('llm', 'template')",
        )

    # 3. Explicitly backfill historical records without re-processing
    # Historical escalated tickets
    op.execute("""
        UPDATE tickets
        SET requires_escalation = true,
            escalation_reason = COALESCE(escalation_reason, 'historical_escalation')
        WHERE queue_status = 'escalated' OR rag_status = 'escalation_required';
    """)

    # Historical completed standard drafts
    op.execute("""
        UPDATE tickets
        SET response_strategy = 'standard_rag',
            draft_origin = 'llm'
        WHERE rag_status = 'draft_generated' AND response_strategy IS NULL;
    """)


def downgrade() -> None:
    """Safely remove response strategy and escalation constraints and columns."""
    conn = op.get_bind()
    insp = sa.inspect(conn)

    existing_constraints = {c["name"] for c in insp.get_check_constraints("tickets")}
    if "check_ticket_draft_origin" in existing_constraints:
        op.drop_constraint("check_ticket_draft_origin", "tickets", type_="check")
    if "check_ticket_response_strategy" in existing_constraints:
        op.drop_constraint("check_ticket_response_strategy", "tickets", type_="check")

    existing_columns = {col["name"] for col in insp.get_columns("tickets")}
    cols_to_drop = [
        "draft_origin",
        "response_strategy",
        "escalation_reason",
        "requires_escalation",
    ]
    for col in cols_to_drop:
        if col in existing_columns:
            op.drop_column("tickets", col)
