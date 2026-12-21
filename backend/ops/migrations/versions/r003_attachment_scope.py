"""Capture the vendor at upload time, independent of later account changes."""

from alembic import op
from sqlalchemy import inspect, text

revision = "003_attachment_scope"
down_revision = "002_operations"


def upgrade():
    conn = op.get_bind()
    if "uploader_vendor_id" not in {c["name"] for c in inspect(conn).get_columns("attachments")}:
        conn.exec_driver_sql("ALTER TABLE attachments ADD uploader_vendor_id VARCHAR(32) NULL")
    conn.execute(
        text(
            "UPDATE attachments f JOIN accounts a ON a.id=f.actor_id "
            "SET f.uploader_vendor_id=a.vendor_id WHERE a.role='vendor' AND f.uploader_vendor_id IS NULL"
        )
    )
