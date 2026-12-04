"""add_idempotency_key_field

Revision ID: e8f192b0347a
Revises: d7e8f192b034
Create Date: 2026-11-30 15:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e8f192b0347a'
down_revision: Union[str, Sequence[str], None] = 'd7e8f192b034'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Safely add idempotency_key column and unique constraint."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_columns = {col["name"] for col in insp.get_columns("tickets")}

    if "idempotency_key" not in existing_columns:
        op.add_column(
            "tickets",
            sa.Column(
                "idempotency_key",
                sa.String(length=64),
                nullable=True,
            ),
        )

    existing_indexes = {idx["name"] for idx in insp.get_indexes("tickets")}
    if "idx_tickets_idempotency_key" not in existing_indexes:
        op.create_index(
            "idx_tickets_idempotency_key",
            "tickets",
            ["idempotency_key"],
            unique=True,
            postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        )


def downgrade() -> None:
    """Safely remove idempotency index and column."""
    conn = op.get_bind()
    insp = sa.inspect(conn)

    existing_indexes = {idx["name"] for idx in insp.get_indexes("tickets")}
    if "idx_tickets_idempotency_key" in existing_indexes:
        op.drop_index("idx_tickets_idempotency_key", table_name="tickets")

    existing_columns = {col["name"] for col in insp.get_columns("tickets")}
    if "idempotency_key" in existing_columns:
        op.drop_column("tickets", "idempotency_key")
