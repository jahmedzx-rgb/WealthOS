"""Support portfolios whose dividends require verified receipts."""

import sqlalchemy as sa
from alembic import op

revision = "f217a1ec6b43"
down_revision = "d9f47a6b2c10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("portfolios", sa.Column(
        "verified_distributions_only", sa.Boolean(), server_default=sa.false(), nullable=False,
    ))


def downgrade() -> None:
    op.drop_column("portfolios", "verified_distributions_only")
