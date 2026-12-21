"""Read-only lookups for plan steps whose store comes from an earlier result."""

from ops import business
from ops.core import actor_by_id, now_business, rows
from ops.dispatch_center import responsibility
from ops.knowledge_data import STATUS, local_stamp, result


def overdue_store_view(db, actor, store_id, page=0):
    actor = actor_by_id(db, actor.id)
    store = business.get_store(db, actor, store_id)
    clause, params = business.order_scope(db, actor)
    overdue = rows(
        db,
        f"""SELECT w.* FROM work_orders w WHERE {clause} AND w.store_id=:store
        AND w.status NOT IN ('cancelled','closed','awaiting_acceptance') AND w.due_at<=:now
        ORDER BY w.due_at,w.id""",
        store=store["id"],
        now=now_business(db),
        **params,
    )
    targets = [
        {key: order[key] for key in ("id", "version", "store_id", "title")}
        for order in overdue
        if "urge" in business.allowed_actions(actor, order)
    ]
    heading = f"{store['name']}（{store['id']}）有 {len(overdue)} 张逾期未完工工单，当前身份可催办 {len(targets)} 张。"

    def label(order):
        return (
            f"{order['id']} {order['title']} · {STATUS[order['status']]} · "
            f"责任方 {responsibility(order)} · 截止 {local_stamp(order['due_at'])}"
        )

    view = result(
        {"page": page, "store_id": store["id"]}, overdue, "orders", heading, label
    )
    view["eligible_targets"] = targets
    view["evidence"] = [heading]
    return view


def recent_store_repairs(db, actor, store_id, page=0, *, completed_only=False):
    actor = actor_by_id(db, actor.id)
    store = business.get_store(db, actor, store_id)
    clause, params = business.order_scope(db, actor)
    visible_round = " AND candidate.vendor_id=:vendor" if actor.role == "vendor" else ""
    join = "JOIN" if completed_only else "LEFT JOIN"
    latest = (
        "r.completed_at"
        if completed_only
        else "GREATEST(w.created_at,COALESCE(r.completed_at,w.created_at))"
    )
    records = rows(
        db,
        f"""SELECT w.id,w.title,w.equipment_id,e.name AS equipment_name,w.status,w.created_at,
        r.completed_at,r.work_note,r.round_no
        FROM work_orders w JOIN equipment e ON e.id=w.equipment_id
        {join} repair_rounds r ON r.order_id=w.id AND r.round_no=(
            SELECT candidate.round_no FROM repair_rounds candidate
            WHERE candidate.order_id=w.id AND candidate.completed_at IS NOT NULL{visible_round}
            ORDER BY candidate.completed_at DESC,candidate.round_no DESC LIMIT 1)
        WHERE {clause} AND w.store_id=:store AND w.status<>'cancelled'
        ORDER BY {latest} DESC,w.id""",
        store=store["id"],
        **params,
    )
    name = f"{store['name']}（{store['id']}）"
    closed = sum(r["status"] == "closed" for r in records)
    heading = (
        f"{name}有 {len(records)} 张报修工单，{closed} 张已验收关单，{len(records) - closed} 张仍在处理。"
        "以下按最近一次报修或完工时间排列。"
        if records
        else f"{name}没有可见的维修记录。"
    )
    if completed_only:
        heading = (
            f"{name}有 {len(records)} 张工单留下了可见的完工记录，按每单最近一次完工时间排列。"
            if records
            else f"{name}没有可见的已完工维修记录。"
        )

    def label(order):
        detail = f"{order['id']} {order['equipment_name']}（{order['equipment_id']}）· {order['title']} · {STATUS[order['status']]}"
        if order["completed_at"]:
            note = order["work_note"] or "未填写维修说明"
            return (
                detail
                + f"，第 {order['round_no']} 轮完工于 {local_stamp(order['completed_at'])}，{note}"
            )
        return detail + f"，报修于 {local_stamp(order['created_at'])}，尚无可见完工记录"

    view = result(
        {"store_id": store["id"], "page": page},
        records,
        "orders",
        heading,
        label,
        references=[r["equipment_id"] for r in records],
    )
    view["evidence"] = [heading]
    return view
