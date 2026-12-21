"""Keep business evidence when the owner removes a conversation."""

from alembic import op
from sqlalchemy import inspect

revision = "006_chat_thread_deletion"
down_revision = "005_operations"


def upgrade():
    connection = op.get_bind()
    columns = inspect(connection).get_columns("chat_threads")
    if not any(column["name"] == "deleted_at" for column in columns):
        connection.exec_driver_sql("ALTER TABLE chat_threads ADD deleted_at DATETIME(6) NULL")
