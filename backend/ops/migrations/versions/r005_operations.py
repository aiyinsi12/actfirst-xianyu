"""Install regional dispatch authorizations, execution history and recurring maintenance."""

from alembic import op
from ops.migration_sql import install_schema

revision = "005_operations"
down_revision = "004_contract_authority"


def upgrade():
    connection = op.get_bind()
    install_schema(connection, "dispatch_center.sql")
    install_schema(connection, "maintenance.sql")
