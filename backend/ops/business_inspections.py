from datetime import datetime, time, timedelta
from hashlib import sha256

from ops.core import execute, now_business, one, require, rows
from ops.business_common import (
    attachment,
    check_version,
    decimal_value,
    event,
    inspection_record,
    new_id,
    result,
    store_access,
    text_value,
)
from ops.business_work import create_work


def generate_period(db, template, at):
    interval = template["frequency_days"]
    days = (at.date() - template["anchor_date"]).days
    if days < 0:
        return 0
    last = one(
        db,
        """SELECT MAX(period_key) AS period_key FROM inspections
        WHERE template_id=:template AND store_id=:store""",
        template=template["id"],
        store=template["store_id"],
    )
    period = last["period_key"] + timedelta(days=interval) if last["period_key"] else template["anchor_date"]
    created = 0
    while period <= at.date():
        # A skipped scheduler tick must not lose a period. The stable ID and natural key
        # also cover retries while a template is being published.
        token = sha256(f"{template['id']}|{template['store_id']}|{period}".encode()).hexdigest()[:12].upper()
        execute(
            db,
            """INSERT INTO inspections(id,template_id,store_id,equipment_id,title,period_key,limit_value,due_at,status)
            VALUES(:id,:tid,:store,:eq,:title,:period,:lim,:due,'due') ON DUPLICATE KEY UPDATE id=id""",
            id="IN-" + token,
            tid=template["id"],
            store=template["store_id"],
            eq=template["equipment_id"],
            title=template["title"],
            period=period,
            lim=template["limit_value"],
            due=datetime.combine(period, time(12)),
        )
        period += timedelta(days=interval)
        created += 1
    return created


def publish(db, actor, eq_id, params, at, agent):
    require(actor.role == "regional", "巡检模板由区域负责人发布。")
    eq = one(db, "SELECT * FROM equipment WHERE id=:id", id=eq_id)
    require(eq, "设备不存在。", 404)
    store_access(db, actor, eq["store_id"])
    days = params.get("frequency_days", 1)
    require(type(days) is int and 1 <= days <= 365, "巡检间隔须为 1–365 天。", 422)
    tid = new_id("IT")
    title = text_value(params.get("title"), "检查项目", size=160)
    limit = decimal_value(params.get("limit_value"), "异常上限")
    execute(
        db,
        """INSERT INTO inspection_templates(id,store_id,equipment_id,title,frequency_days,limit_value,
        anchor_date,created_by) VALUES(:id,:store,:eq,:title,:days,:lim,:d,:actor)""",
        id=tid,
        store=eq["store_id"],
        eq=eq_id,
        title=title,
        days=days,
        lim=limit,
        d=at.date(),
        actor=actor.id,
    )
    generate_period(db, one(db, "SELECT * FROM inspection_templates WHERE id=:id", id=tid), at)
    return result(tid, eq["store_id"], f"巡检模板 {tid} 已发布，本期任务已生成。")


def inspection_action(db, actor, action, iid, params, agent, at):
    require(
        not agent and actor.role in ("manager", "clerk", "technician"), "现场读数及复查须由现场人员提交。"
    )
    item = inspection_record(db, actor, iid, lock=True)
    check_version(item, params)
    reading = decimal_value(params.get("reading"), "现场读数")
    note = text_value(params.get("note"), "现场说明")
    fid = attachment(db, actor, params.get("evidence_id"), "inspection", iid)
    abnormal = reading > item["limit_value"]
    oid = item["order_id"]
    if action == "inspect":
        require(item["status"] == "due", "该巡检任务已提交。", 409)
        if abnormal:
            created = create_work(
                db, actor, item["equipment_id"], item["title"] + "读数异常", "urgent", at, agent
            )
            oid = created["object_id"]
        status = "abnormal" if abnormal else "passed"
        execute(
            db,
            """UPDATE inspections SET status=:status,reading=:reading,note=:note,evidence_id=:fid,
            inspector_id=:actor,inspected_at=:at,order_id=:oid,version=version+1 WHERE id=:id""",
            status=status,
            reading=reading,
            note=note,
            fid=fid,
            actor=actor.id,
            at=at,
            oid=oid,
            id=iid,
        )
        message = f"读数 {reading} 已记录，" + (
            f"超出上限，已关联工单 {oid}。" if abnormal else "本期检查合格。"
        )
    else:
        require(item["status"] == "abnormal" and oid, "该任务没有待复查的整改项。", 409)
        fixed = one(db, "SELECT status FROM work_orders WHERE id=:id FOR UPDATE", id=oid)
        require(fixed and fixed["status"] == "closed", "关联维修工单尚未验收通过。", 409)
        if abnormal:
            oid = create_work(
                db, actor, item["equipment_id"], item["title"] + "读数异常", "urgent", at, agent
            )["object_id"]
        status = "abnormal" if abnormal else "resolved"
        execute(
            db,
            """UPDATE inspections SET status=:status,recheck_value=:r,recheck_note=:note,reviewer_id=:actor,
            reviewed_at=:at,order_id=:oid,version=version+1 WHERE id=:id""",
            status=status,
            r=reading,
            note=note,
            actor=actor.id,
            at=at,
            id=iid,
            oid=oid,
        )
        message = f"复查读数 {reading}，" + (
            f"仍然超限，已关联后续整改工单 {oid}。" if abnormal else "异常已销项。"
        )
    execute(
        db,
        """INSERT INTO inspection_readings(inspection_id,kind,reading,note,evidence_id,actor_id,created_at,order_id)
        VALUES(:id,:kind,:r,:note,:fid,:actor,:at,:oid)""",
        id=iid,
        kind=action,
        r=reading,
        note=note,
        fid=fid,
        actor=actor.id,
        at=at,
        oid=oid,
    )
    event(db, iid, item["store_id"], action, actor.id, agent, message, at)
    return result(iid, item["store_id"], message, order_id=oid, version=item["version"] + 1)


def scan_due(db):
    now = now_business(db)
    templates = rows(
        db, "SELECT * FROM inspection_templates WHERE anchor_date<=:d ORDER BY id FOR UPDATE", d=now.date()
    )
    generated = sum(generate_period(db, t, now) for t in templates)
    escalated = 0
    for table, states in (
        ("work_orders", "'open','dispatched','sourcing','in_progress','rework'"),
        ("inspections", "'due'"),
    ):
        overdue = rows(
            db,
            f"""SELECT id,store_id FROM {table} WHERE status IN ({states})
            AND escalated_at IS NULL AND due_at<=:now ORDER BY id FOR UPDATE SKIP LOCKED""",
            now=now,
        )
        for row in overdue:
            execute(db, f"UPDATE {table} SET escalated_at=:at WHERE id=:id", at=now, id=row["id"])
            event(
                db,
                row["id"],
                row["store_id"],
                "sla_escalated",
                "scheduler",
                False,
                "已逾期，升级到区域调度工作台。",
                now,
            )
        escalated += len(overdue)
    return {"generated": generated, "escalated": escalated}
