"""Identity, stores, equipment, receipts and audit."""

from alembic import op
from ops.migration_sql import install_schema

revision = "001_core"
down_revision = None


def upgrade():
    install_schema(op.get_bind(), "core_schema.sql")
