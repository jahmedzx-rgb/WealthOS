"""Record verified zero opening dates without a monetary journal."""

import sqlalchemy as sa
from alembic import op

revision = "g318b2fd7c54"
down_revision = "f217a1ec6b43"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("credit_card_accounts", sa.Column("historical_zero_opening_date", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("credit_card_accounts", "historical_zero_opening_date")
