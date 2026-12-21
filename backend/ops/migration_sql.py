import re
from pathlib import Path


def owned_tables():
    for schema in (
        "maintenance.sql",
        "dispatch_advisories.sql",
        "dispatch_center.sql",
        "chat_schema.sql",
        "business_authorizations.sql",
        "business_schema.sql",
        "core_schema.sql",
    ):
        sql = (Path(__file__).parent / schema).read_text(encoding="utf-8-sig")
        yield from re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?([a-z0-9_]+)", sql, flags=re.I)


def install_schema(connection, name):
    # Initial MySQL DDL is restartable even across an implicit DDL commit.
    sql = (Path(__file__).parent / name).read_text(encoding="utf-8-sig")
    for statement in sql.split(";"):
        if statement.strip():
            statement = re.sub(
                r"CREATE TABLE (?!IF NOT EXISTS)",
                "CREATE TABLE IF NOT EXISTS ",
                statement.strip(),
                flags=re.I,
                count=1,
            )
            connection.exec_driver_sql(statement)
