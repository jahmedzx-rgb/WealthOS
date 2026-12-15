"""add query performance indexes

Revision ID: a4f92c7d1e80
Revises: h2c86d0f5a94
"""

from alembic import op


revision = "a4f92c7d1e80"
down_revision = "h2c86d0f5a94"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_journal_entries_user_transaction", "journal_entries", ["user_id", "transaction_date"])
    op.create_index("ix_journal_entries_user_reference", "journal_entries", ["user_id", "related_reference"])
    op.create_index("ix_journal_lines_journal_entry_id", "journal_lines", ["journal_entry_id"])
    op.create_index("ix_journal_lines_account_id", "journal_lines", ["account_id"])
    op.create_index("ix_positions_portfolio_security", "positions", ["portfolio_id", "security_id"])
    op.create_index("ix_trades_portfolio_security_date", "trades", ["portfolio_id", "security_id", "trade_date"])


def downgrade() -> None:
    op.drop_index("ix_trades_portfolio_security_date", table_name="trades")
    op.drop_index("ix_positions_portfolio_security", table_name="positions")
    op.drop_index("ix_journal_lines_account_id", table_name="journal_lines")
    op.drop_index("ix_journal_lines_journal_entry_id", table_name="journal_lines")
    op.drop_index("ix_journal_entries_user_reference", table_name="journal_entries")
    op.drop_index("ix_journal_entries_user_transaction", table_name="journal_entries")
