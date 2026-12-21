"""Fulfilment, finance, inspections and assistant task batches."""

from alembic import op
from ops.migration_sql import install_schema

revision = "002_operations"
down_revision = "001_core"


def upgrade():
    for name in ("business_schema.sql", "chat_schema.sql"):
        install_schema(op.get_bind(), name)
