"""sync notification read state

Revision ID: e9f53a7c2d61
Revises: d8e42f6a1b90
"""

from alembic import op
import sqlalchemy as sa


revision = "e9f53a7c2d61"
down_revision = "d8e42f6a1b90"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(
            sa.Column("read_notification_ids", sa.JSON(), nullable=False, server_default="[]"),
        )


def downgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("read_notification_ids")
