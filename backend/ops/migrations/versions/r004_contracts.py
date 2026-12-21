"""Record preapproved contract authority and technician skills."""

from alembic import op
from ops.migration_sql import install_schema

revision = "004_contract_authority"
down_revision = "003_attachment_scope"


def upgrade():
    install_schema(op.get_bind(), "business_authorizations.sql")
