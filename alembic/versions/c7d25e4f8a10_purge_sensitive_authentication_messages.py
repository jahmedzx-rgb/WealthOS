"""purge sensitive authentication messages

Revision ID: c7d25e4f8a10
Revises: b6c14e9f3a02

This one-way privacy migration permanently removes authentication-secret SMS
records and only the still-pending review rows that were created from them.
Confirmed financial postings are deliberately preserved.
"""

from alembic import op
import sqlalchemy as sa


revision = "c7d25e4f8a10"
down_revision = "b6c14e9f3a02"
branch_labels = None
depends_on = None


SENSITIVE_AUTH_PATTERN = (
    r"(?i)("
    r"\botp\b|"
    r"one[ -]?time (?:password|passcode|code)|"
    r"(?:verification|authentication|authorization|security|access|login|sign[ -]?in) code|"
    r"(?:do not|don['’]?t|never) share.{0,45}(?:otp|code|password|passcode)|"
    r"رمز\s*(?:التحقق|التأكيد|الدخول|الأمان|المصادقة|التوثيق|المرور|السري|المؤقت|لمرة واحدة)|"
    r"(?:الرمز|الكود)\s*(?:السري|المؤقت)|"
    r"(?:كلمة|رقم)\s*(?:المرور|السر|السري)(?:\s*المؤقت)?|"
    r"(?:لا تقم بمشاركة|لا تشارك|عدم مشاركة).{0,45}(?:رمز|كود|كلمة المرور|الرقم السري)"
    r")"
)


def upgrade() -> None:
    connection = op.get_bind()
    sensitive_operation_ids = [
        row[0]
        for row in connection.execute(
            sa.text(
                "SELECT DISTINCT imported_operation_id "
                "FROM mobile_messages "
                "WHERE imported_operation_id IS NOT NULL AND body ~ :pattern"
            ),
            {"pattern": SENSITIVE_AUTH_PATTERN},
        )
    ]

    if sensitive_operation_ids:
        connection.execute(
            sa.text(
                "DELETE FROM imported_operations "
                "WHERE status = 'PENDING' AND id IN :operation_ids"
            ).bindparams(sa.bindparam("operation_ids", expanding=True)),
            {"operation_ids": sensitive_operation_ids},
        )

    connection.execute(
        sa.text("DELETE FROM mobile_messages WHERE body ~ :pattern"),
        {"pattern": SENSITIVE_AUTH_PATTERN},
    )


def downgrade() -> None:
    # Authentication secrets are intentionally unrecoverable after deletion.
    pass
