"""Correct Abyan Points reward allocation without changing awarded quantities.

Revision ID: c8e36f5a9b21
Revises: b5fa3d8e2f91
"""

from decimal import Decimal

import sqlalchemy as sa
from alembic import op


revision = "c8e36f5a9b21"
down_revision = "b5fa3d8e2f91"
branch_labels = None
depends_on = None


REWARD_DESCRIPTION = "Abyan Points · In-kind stock reward"
TARGET_PER_SECURITY = Decimal("1.6666667")
TARGET_LEDGER_TOTAL = Decimal("6.67")
ITEMS = {
    "AAPL": (Decimal("0.004921"), Decimal("338.47")),
    "AMD": (Decimal("0.003465"), Decimal("491.57")),
    "NVDA": (Decimal("0.008073"), Decimal("207.18")),
    "TSLA": (Decimal("0.004075"), Decimal("411.55")),
}


def _reward_entries(connection):
    return connection.execute(sa.text("""
        SELECT id, related_reference
        FROM journal_entries
        WHERE description = :description
          AND related_reference LIKE 'in-kind-reward:%'
    """), {"description": REWARD_DESCRIPTION}).mappings().all()


def _adjust_positions(connection, direction: Decimal) -> None:
    for entry in _reward_entries(connection):
        parts = str(entry["related_reference"]).split(":", 2)
        if len(parts) < 3 or not parts[1].isdigit():
            continue
        portfolio_id = int(parts[1])
        for symbol, (quantity, market_price) in ITEMS.items():
            original_cost = quantity * market_price
            delta = (TARGET_PER_SECURITY - original_cost) * direction
            connection.execute(sa.text("""
                UPDATE positions AS p
                SET average_cost = ((p.quantity * p.average_cost) + :delta) / p.quantity
                FROM securities AS s
                WHERE p.security_id = s.id
                  AND p.portfolio_id = :portfolio_id
                  AND s.symbol = :symbol
                  AND p.quantity > 0
            """), {"delta": delta, "portfolio_id": portfolio_id, "symbol": symbol})


def upgrade() -> None:
    connection = op.get_bind()
    _adjust_positions(connection, Decimal("1"))
    for entry in _reward_entries(connection):
        connection.execute(sa.text("""
            UPDATE journal_lines
            SET debit = CASE WHEN debit > 0 THEN :total ELSE debit END,
                credit = CASE WHEN credit > 0 THEN :total ELSE credit END
            WHERE journal_entry_id = :entry_id
        """), {"total": TARGET_LEDGER_TOTAL, "entry_id": entry["id"]})
        connection.execute(sa.text("""
            UPDATE journal_entries
            SET related_reference = related_reference || :source_suffix
            WHERE id = :entry_id
              AND related_reference NOT LIKE :source_pattern
        """), {
            "entry_id": entry["id"],
            "source_suffix": ":source-SAR-25.00",
            "source_pattern": "%:source-%",
        })


def downgrade() -> None:
    connection = op.get_bind()
    original_total = sum((quantity * price for quantity, price in ITEMS.values()), Decimal("0")).quantize(Decimal("0.01"))
    for entry in _reward_entries(connection):
        connection.execute(sa.text("""
            UPDATE journal_entries
            SET related_reference = regexp_replace(related_reference, :source_suffix_pattern, '')
            WHERE id = :entry_id
        """), {
            "entry_id": entry["id"],
            "source_suffix_pattern": ":source-SAR-25\\.00$",
        })
        connection.execute(sa.text("""
            UPDATE journal_lines
            SET debit = CASE WHEN debit > 0 THEN :total ELSE debit END,
                credit = CASE WHEN credit > 0 THEN :total ELSE credit END
            WHERE journal_entry_id = :entry_id
        """), {"total": original_total, "entry_id": entry["id"]})
    _adjust_positions(connection, Decimal("-1"))
