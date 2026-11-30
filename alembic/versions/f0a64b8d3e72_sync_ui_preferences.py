"""sync user interface preferences

Revision ID: f0a64b8d3e72
Revises: e9f53a7c2d61
"""

from alembic import op
import sqlalchemy as sa


revision = "f0a64b8d3e72"
down_revision = "e9f53a7c2d61"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("theme", sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column("positions_table_columns", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("positions_table_columns")
        batch_op.drop_column("theme")
