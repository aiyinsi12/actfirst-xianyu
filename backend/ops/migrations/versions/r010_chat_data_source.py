"""Bind new chat threads to the selected data source."""

import sqlalchemy as sa
from alembic import op


revision = "010_chat_data_source"
down_revision = "009_tainan_district"


def upgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("chat_threads")}
    if "data_source" not in columns:
        op.add_column("chat_threads", sa.Column("data_source", sa.String(16)))
    if "mixed_sources" not in columns:
        op.add_column("chat_threads", sa.Column("mixed_sources", sa.Boolean(), nullable=False, server_default=sa.false()))
