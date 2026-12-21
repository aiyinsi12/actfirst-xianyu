"""Paged read models for the workbench; legacy list endpoints remain available to integrations."""

from fastapi import APIRouter, Depends, Query

from ops import business
from ops.core import Actor, current_actor, get_db, now_business, one, require, rows

router = APIRouter(prefix="/api/workbench")


def dataset(db, actor, kind):
    if kind == "orders":
        clause, args = business.order_scope(db, actor)
        return (
            """SELECT w.id,w.title,w.store_id,w.equipment_id,w.status,w.priority,w.financial_status,
                   w.due_at,w.updated_at,s.name AS store_name FROM work_orders w JOIN stores s ON s.id=w.store_id""",
            clause,
            args,
            "updated_at DESC,id",
        )
    if kind == "inspections":
        clause, args = business.scope(db, actor, "i.store_id")
        return (
            """SELECT i.id,i.title,i.status,i.equipment_id,i.due_at,i.store_id,i.period_key,
                   i.limit_value,e.name AS equipment_name,e.category,s.name AS store_name,
                   CASE WHEN i.status='due' AND i.due_at<:inspection_clock THEN 'late'
                        WHEN i.status='due' THEN 'scheduled'
                        WHEN i.status='abnormal' THEN 'rectifying'
                        ELSE i.status END AS inspection_state
                   FROM inspections i JOIN stores s ON s.id=i.store_id
                   JOIN equipment e ON e.id=i.equipment_id""",
            clause if actor.role != "vendor" else "FALSE",
            {**args, "inspection_clock": now_business(db)},
            "CASE status WHEN 'abnormal' THEN 0 WHEN 'due' THEN 1 ELSE 2 END, period_key DESC,id",
        )
    if kind == "equipment":
        clause, args = business.equipment_scope(db, actor)
        return (
            "SELECT e.*,s.name AS store_name FROM equipment e JOIN stores s ON s.id=e.store_id",
            clause,
            args,
            "id",
        )
    if kind == "finance":
        clause, args = business.cost_scope(db, actor)
        return (
            """SELECT c.*,w.store_id,w.status AS order_status,w.vendor_id AS current_vendor_id,w.title,
            s.name AS store_name FROM cost_items c JOIN work_orders w ON w.id=c.order_id
            JOIN stores s ON s.id=w.store_id""",
            clause,
            args,
            "created_at DESC,id",
        )
    if kind == "contracts":
        clause, args = business.scope(db, actor, "s.id")
        if actor.role == "vendor":
            clause += " AND c.vendor_id=:vendor"
            args["vendor"] = actor.vendor_id
        return (
            """SELECT DISTINCT c.*,a.approved_by,a.revision_no AS approval_version,
            c.ceiling-c.spent_amount-c.reserved_amount AS available_amount FROM contracts c
            JOIN contract_authorizations a ON a.contract_id=c.id JOIN stores s ON s.region_id=c.region_id""",
            clause,
            args,
            "id",
        )
    require(kind == "accounts", "列表不存在。", 404)
    require(actor.role == "admin", "仅管理员可查看账号。")
    return (
        "SELECT id,name,role,store_id,region_id,vendor_id,enabled,version FROM accounts",
        "TRUE",
        {},
        "id",
    )


SEARCH = {
    "orders": "id title store_id equipment_id store_name",
    "inspections": "id title store_id equipment_id store_name equipment_name category",
    "equipment": "id name category serial_number store_id store_name",
    "finance": "id order_id title store_id store_name vendor_id",
    "contracts": "id name vendor_id region_id",
    "accounts": "id name role store_id region_id vendor_id",
}
QUEUES = {
    ("orders", "open_orders"): "status NOT IN ('closed','cancelled')",
    (
        "orders",
        "overdue",
    ): "status NOT IN ('closed','cancelled','awaiting_acceptance') AND due_at<=:now",
    ("orders", "awaiting_approval"): business.AWAITING_QUOTE_APPROVAL,
    ("inspections", "inspections_due"): "status='due'",
}


@router.get("/lists/{kind}")
def ledger(
    kind: str,
    q: str = Query("", max_length=120),
    store: str = "",
    status: str = "",
    queue: str = "",
    page: int = Query(1, ge=1),
    size: int = Query(25, ge=1, le=100),
    actor: Actor = Depends(current_actor),
    db=Depends(get_db),
):
    select, scope, args, order = dataset(db, actor, kind)
    base = f"({select} WHERE {scope}) records"
    filters = ["TRUE"]
    if q.strip():
        filters.append(
            "("
            + " OR ".join(f"LOCATE(:query,{key})>0" for key in SEARCH[kind].split())
            + ")"
        )
        args["query"] = q.strip()
    if store:
        require(
            kind in {"equipment", "inspections", "orders", "finance"},
            "列表无门店筛选。",
            422,
        )
        filters.append("store_id=:store")
        args["store"] = store
    if queue:
        require((kind, queue) in QUEUES, "未知队列。", 422)
        filters.append(QUEUES[kind, queue])
        args["now"] = now_business(db)
    options = []
    if kind in {"orders", "inspections", "finance"}:
        state_field = "inspection_state" if kind == "inspections" else "status"
        select_states = "status,inspection_state" if kind == "inspections" else "status"
        available = rows(
            db, f"SELECT DISTINCT {select_states} FROM {base} WHERE " + " AND ".join(filters),
            **args,
        )
        options = sorted({row["status"] for row in available})
        if status:
            key = "status" if kind == "inspections" and status in {"due", "abnormal"} else state_field
            filters.append(f"{key}=:state")
            args["state"] = status
    where = " AND ".join(filters)
    total = one(db, f"SELECT COUNT(*) AS n FROM {base} WHERE {where}", **args)["n"]
    page = min(page, max(1, (total + size - 1) // size))
    records = rows(
        db,
        f"SELECT * FROM {base} WHERE {where} ORDER BY {order} LIMIT :size OFFSET :skip",
        **args,
        size=size,
        skip=(page - 1) * size,
    )
    result = dict(items=records, total=total, page=page, states=options)
    if kind == "inspections":
        result.update(now=args["inspection_clock"], inspection_states=sorted({row["inspection_state"] for row in available}))
    return result


def home(db, actor):
    sql, clause, args, _ = dataset(db, actor, "orders")
    orders = rows(
        db,
        sql + " WHERE " + clause + " AND w.status NOT IN ('closed','cancelled') "
        "ORDER BY (w.priority='urgent') DESC,w.due_at,w.id LIMIT 7",
        **args,
    )
    sql, clause, args, _ = dataset(db, actor, "inspections")
    inspections = rows(
        db,
        sql + " WHERE " + clause + " AND i.status IN ('due','abnormal') "
        "ORDER BY (i.status='abnormal') DESC,i.due_at,i.id LIMIT 4",
        **args,
    )
    eq, params = business.equipment_scope(db, actor)
    return dict(
        order_queue=orders,
        inspection_queue=inspections,
        equipment=one(
            db, f"SELECT COUNT(*) AS n FROM equipment e WHERE {eq}", **params
        )["n"],
    )
