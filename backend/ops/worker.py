import logging
import time

from sqlalchemy.exc import SQLAlchemyError

from ops import advisories
from ops.business import scan_due
from ops.core import SessionLocal, execute, now_business, rows
from ops.dispatch_center import scan_dispatch
from ops.maintenance import scan_maintenance


def tick():
    with SessionLocal.begin() as db:
        execute(db, "SELECT id FROM installation WHERE id=1 FOR SHARE")
        scan_due(db)
        scan_maintenance(db)
        batch = rows(
            db,
            "SELECT o.id,o.receipt_id,r.actor_id FROM outbox o JOIN receipts r ON r.id=o.receipt_id "
            "WHERE o.delivered_at IS NULL ORDER BY o.id LIMIT 100 FOR UPDATE SKIP LOCKED",
        )
        stamp = now_business(db)
        for job in batch:
            execute(
                db,
                "INSERT INTO notifications(receipt_id,actor_id,created_at) VALUES(:rid,:uid,:stamp) "
                "ON DUPLICATE KEY UPDATE receipt_id=receipt_id",
                rid=job["receipt_id"],
                uid=job["actor_id"],
                stamp=stamp,
            )
            execute(
                db,
                "UPDATE outbox SET delivered_at=:stamp WHERE id=:id",
                stamp=stamp,
                id=job["id"],
            )
    with SessionLocal.begin() as db:
        scan_dispatch(db)
    from ops.chat import resume_plans

    with SessionLocal() as db:
        threads = rows(
            db,
            """SELECT thread_id,MIN(seq) AS first_job FROM chat_batches WHERE state='PLAN_RUNNING'
            OR (state='EXECUTING' AND JSON_CONTAINS_PATH(scope_json,'one','$.plan_source'))
            GROUP BY thread_id ORDER BY first_job LIMIT 20""",
        )
    for thread in threads:
        resume_plans(thread["thread_id"])


def tick_advisories():
    with SessionLocal() as db:
        regions = advisories.enabled_regions(db)
    for region in regions:
        try:
            with SessionLocal.begin() as db:
                advisories.scan_region(db, region)
        except SQLAlchemyError:
            logging.exception("片区 %s 的调度提醒将在下一轮重试", region)


def run():
    next_regular = 0
    interval = advisories.scan_interval()
    next_advisories = 0 if advisories.configured_regions() else float("inf")
    while True:
        if time.monotonic() >= next_regular:
            try:
                tick()
            except SQLAlchemyError:
                logging.exception("巡检和回执投递将在下一轮重试")
            next_regular = time.monotonic() + 15
        if time.monotonic() >= next_advisories:
            try:
                tick_advisories()
            except SQLAlchemyError:
                logging.exception("调度提醒扫描将在下一轮重试")
            next_advisories = time.monotonic() + interval
        time.sleep(max(0, min(next_regular, next_advisories) - time.monotonic()))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
