"""Preserve safe source district labels next to the searchable administrative district."""

import sqlalchemy as sa
from alembic import op


revision = "009_tainan_district"
down_revision = "008_tainan_dispatches"


def upgrade():
    columns = sa.inspect(op.get_bind()).get_columns("tainan_dispatches")
    if "source_district" not in {column["name"] for column in columns}:
        op.add_column("tainan_dispatches", sa.Column("source_district", sa.String(16)))
