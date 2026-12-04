"""Add fencing generations and expiring circuit probe leases.

Revision ID: d91a42f8b7c0
Revises: c8e12f345678
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "d91a42f8b7c0"
down_revision = "c8e12f345678"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "circuit_breaker_states",
        sa.Column("generation", postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("gen_random_uuid()")),
    )
    # Legacy in-flight counts have no owner or expiry and cannot be recovered.
    op.execute("UPDATE circuit_breaker_states SET probe_requests_in_flight = 0")
    op.create_table(
        "circuit_probe_leases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("circuit_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("circuit_breaker_states.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("generation", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_circuit_probe_leases_circuit", "circuit_probe_leases", ["circuit_id"])


def downgrade() -> None:
    op.drop_index("ix_circuit_probe_leases_circuit", table_name="circuit_probe_leases")
    op.drop_table("circuit_probe_leases")
    op.drop_column("circuit_breaker_states", "generation")
