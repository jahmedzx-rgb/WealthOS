"""add daily refresh timestamp

Revision ID: g1b75c9e4f83
Revises: f0a64b8d3e72
"""

from alembic import op
import sqlalchemy as sa


revision = "g1b75c9e4f83"
down_revision = "f0a64b8d3e72"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("last_daily_refresh_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("last_daily_refresh_at")
