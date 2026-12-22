"""add option position effect

Revision ID: b5fa3d8e2f91
Revises: c7d25e4f8a10
"""

from decimal import Decimal

import sqlalchemy as sa
from alembic import op


revision = "b5fa3d8e2f91"
down_revision = "c7d25e4f8a10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trades", sa.Column("position_effect", sa.String(length=20), nullable=True))

    connection = op.get_bind()
    rows = connection.execute(sa.text("""
        SELECT t.id, t.portfolio_id, t.security_id, t.side, t.quantity,
               COALESCE(p.quantity, 0) AS current_quantity
        FROM trades t
        JOIN securities s ON s.id = t.security_id
        LEFT JOIN positions p
          ON p.portfolio_id = t.portfolio_id AND p.security_id = t.security_id
        WHERE s.security_type = 'OPTION'
        ORDER BY t.portfolio_id, t.security_id, t.trade_date, t.id
    """)).mappings().all()

    grouped: dict[tuple[int, int], list[dict]] = {}
    for row in rows:
        grouped.setdefault((row["portfolio_id"], row["security_id"]), []).append(row)

    update = sa.text("UPDATE trades SET position_effect = :effect WHERE id = :trade_id")
    for trades in grouped.values():
        net_trade_quantity = sum(
            Decimal(str(item["quantity"])) * (Decimal("1") if item["side"] == "BUY" else Decimal("-1"))
            for item in trades
        )
        running_quantity = Decimal(str(trades[0]["current_quantity"])) - net_trade_quantity
        for trade in trades:
            side = trade["side"]
            quantity = Decimal(str(trade["quantity"]))
            if side == "BUY":
                effect = "BUY_TO_CLOSE" if running_quantity < 0 else "BUY_TO_OPEN"
                running_quantity += quantity
            else:
                effect = "SELL_TO_CLOSE" if running_quantity > 0 else "SELL_TO_OPEN"
                running_quantity -= quantity
            connection.execute(update, {"effect": effect, "trade_id": trade["id"]})


def downgrade() -> None:
    op.drop_column("trades", "position_effect")
