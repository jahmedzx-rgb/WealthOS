"""Add durable human classification feedback to imported operations.

Revision ID: d9f47a6b2c10
Revises: c8e36f5a9b21
"""

import sqlalchemy as sa
from alembic import op


revision = "d9f47a6b2c10"
down_revision = "c8e36f5a9b21"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("imported_operations", sa.Column("manual_operation_type", sa.String(length=40), nullable=True))
    op.add_column("imported_operations", sa.Column("classification_key", sa.String(length=64), nullable=True))
    op.create_index("ix_imported_operations_manual_operation_type", "imported_operations", ["manual_operation_type"])
    op.create_index("ix_imported_operations_classification_key", "imported_operations", ["classification_key"])


def downgrade() -> None:
    op.drop_index("ix_imported_operations_classification_key", table_name="imported_operations")
    op.drop_index("ix_imported_operations_manual_operation_type", table_name="imported_operations")
    op.drop_column("imported_operations", "classification_key")
    op.drop_column("imported_operations", "manual_operation_type")
