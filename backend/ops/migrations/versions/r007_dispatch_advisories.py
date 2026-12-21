"""Store regional dispatch advisories and their scan checkpoints."""

from alembic import op

from ops.migration_sql import install_schema


revision = "007_dispatch_advisories"
down_revision = "006_chat_thread_deletion"


def upgrade():
    install_schema(op.get_bind(), "dispatch_advisories.sql")
