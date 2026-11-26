"""add_ai_response_fields

Revision ID: 262be8624c63
Revises: 521419be03b5
Create Date: 2026-11-26 17:43:21.018577

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '262be8624c63'
down_revision: Union[str, Sequence[str], None] = '521419be03b5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Safely add AI response generation fields if they do not already exist."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_columns = {col["name"] for col in insp.get_columns("tickets")}

    if "ai_draft" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column("ai_draft", sa.Text(), nullable=True),
        )

    if "rag_status" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column("rag_status", sa.String(length=30), nullable=True),
        )

    if "rag_evidence" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "rag_evidence",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=True,
            ),
        )

    if "reviewed_response" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column("reviewed_response", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    """Safely remove AI response generation fields if they exist."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_columns = {col["name"] for col in insp.get_columns("tickets")}

    if "reviewed_response" in existing_columns:
        op.drop_column("tickets", "reviewed_response")

    if "rag_evidence" in existing_columns:
        op.drop_column("tickets", "rag_evidence")

    if "rag_status" in existing_columns:
        op.drop_column("tickets", "rag_status")

    if "ai_draft" in existing_columns:
        op.drop_column("tickets", "ai_draft")
