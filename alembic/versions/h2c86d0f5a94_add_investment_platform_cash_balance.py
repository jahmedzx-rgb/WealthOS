"""add investment platform cash balance

Revision ID: h2c86d0f5a94
Revises: g1b75c9e4f83
"""

from alembic import op
import sqlalchemy as sa


revision = "h2c86d0f5a94"
down_revision = "g1b75c9e4f83"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("investment_platforms") as batch_op:
        batch_op.add_column(sa.Column("cash_balance", sa.Numeric(18, 2), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("currency_code", sa.String(length=3), nullable=False, server_default="SAR"))
    with op.batch_alter_table("investment_platforms") as batch_op:
        batch_op.alter_column("cash_balance", existing_type=sa.Numeric(18, 2), server_default=None)
        batch_op.alter_column("currency_code", existing_type=sa.String(length=3), server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("investment_platforms") as batch_op:
        batch_op.drop_column("currency_code")
        batch_op.drop_column("cash_balance")
