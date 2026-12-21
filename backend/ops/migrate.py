"""Run the schema gate on both reused and empty MySQL volumes."""

import os
import re
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ops.core import DB_NAME, DEMO_MODE, db_url
from ops.seed import initialize


def main():
    if not re.fullmatch(r"store_ops(?:_[a-z0-9]+)*", DB_NAME):
        raise RuntimeError("运维库必须使用专用的 store_ops 数据库名")
    admin_url = db_url("root", os.environ["OPS_BOOTSTRAP_PASSWORD"])
    bootstrap = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    lock_name = "actfirst:ops:migrate:" + DB_NAME
    with bootstrap.connect() as admin:
        if admin.exec_driver_sql("SELECT GET_LOCK(%s,60)", (lock_name,)).scalar() != 1:
            raise RuntimeError("未能锁定迁移任务")
        try:
            admin.exec_driver_sql(
                f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            for user, password in [
                (os.getenv("OPS_DB_USER", "store_ops_app"), os.environ["OPS_DB_PASSWORD"]),
                ("store_ops_reset", os.environ["OPS_RESET_PASSWORD"]),
            ]:
                if not re.fullmatch(r"store_ops_[a-z0-9_]+", user):
                    raise ValueError("仅允许独立运维账号")
                admin.exec_driver_sql("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", (user, password))
                admin.exec_driver_sql(
                    f"GRANT SELECT,INSERT,UPDATE,DELETE ON `{DB_NAME}`.* TO %s@'%%'", (user,)
                )
            migration_engine = create_engine(admin_url.set(database=DB_NAME))
            config = Config()
            config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
            with migration_engine.begin() as conn:
                config.attributes["connection"] = conn
                command.upgrade(config, "head")
                current = MigrationContext.configure(conn).get_current_heads()
                if set(current) != set(ScriptDirectory.from_config(config).get_heads()):
                    raise RuntimeError("运维 schema 版本校验失败")
            # Exercise the actual deployment credentials before opening the API.
            app_engine = create_engine(
                db_url(os.getenv("OPS_DB_USER", "store_ops_app"), os.environ["OPS_DB_PASSWORD"], DB_NAME)
            )
            with Session(app_engine) as db:
                initialize(db, DEMO_MODE)
                db.commit()
            print(f"Schema gate OK: {DB_NAME} @ {','.join(current)}", flush=True)
        finally:
            admin.exec_driver_sql("SELECT RELEASE_LOCK(%s)", (lock_name,))


if __name__ == "__main__":
    main()
