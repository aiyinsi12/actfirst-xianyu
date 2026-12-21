"""Keep the published Tainan dispatch history separate from store work orders."""

from alembic import op

from ops.migration_sql import install_schema


revision = "008_tainan_dispatches"
down_revision = "007_dispatch_advisories"


def upgrade():
    install_schema(op.get_bind(), "tainan_dispatches.sql")
