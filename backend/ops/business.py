"""Scoped business queries and the transactional command interface used by forms and agents."""

from fastapi import APIRouter, Depends

from ops.core import Actor, can_store, current_actor, get_db, now_business, one, require, rows, visible_stores
from ops.business_common import cost_record, inspection_record, order_record
from ops.business_finance import review_previous_supplier, settlement
from ops.business_inspections import inspection_action, publish, scan_due as scan_due
from ops.business_work import allowed_actions, apply_work, create_work


router = APIRouter(prefix="/api")
AWAITING_QUOTE_APPROVAL = "status NOT IN ('closed','cancelled') AND financial_status='pending'"
WORK_ACTIONS = {
    "dispatch",
    "accept",
    "complete",
    "verify",
    "return_repair",
    "request_quote",
    "quote",
    "approve_quote",
    "reject_quote",
    "change_vendor",
    "cancel",
    "urge",
}


def perform(db, actor, action, target, params, *, agent):
    from ops import maintenance

    at = now_business(db)
    if action in maintenance.ACTIONS:
        return maintenance.perform(db, actor, action, target, params, agent=agent, at=at)
    if action == "report":
        return create_work(
            db, actor, target, params.get("title"), params.get("priority", "normal"), at, agent
        )
    if action in WORK_ACTIONS:
        return apply_work(db, actor, action, target, params, agent, at)
    if action in ("settle", "draft_settlement"):
        return settlement(db, actor, action, target, params, agent, at)
    if action in ("verify_prior_cost", "reject_prior_cost"):
        return review_previous_supplier(db, actor, action, target, params, agent, at)
    if action in ("inspect", "recheck"):
        return inspection_action(db, actor, action, target, params, agent, at)
    if action == "publish_template":
        return publish(db, actor, target, params, at, agent)
    require(False, "未知的业务操作。", 422)


def scope(db, actor, column):
    stores = visible_stores(db, actor)
    params = {f"s{i}": s for i, s in enumerate(stores)}
    binds = ",".join(":" + k for k in params) or "NULL"
    return f"{column} IN ({binds})", params


def list_stores(db, actor):
    clause, params = scope(db, actor, "s.id")
    return rows(
        db,
        f"""SELECT s.*,r.name AS region_name FROM stores s
        JOIN regions r ON r.id=s.region_id WHERE {clause} ORDER BY s.id""",
        **params,
    )


def get_store(db, actor, store_id):
    store = one(
        db,
        """SELECT s.*,r.name AS region_name FROM stores s
        JOIN regions r ON r.id=s.region_id WHERE s.id=:id""",
        id=store_id,
    )
    require(store, "门店编号不存在。", 404)
    require(can_store(db, actor, store["id"]), "无权查看该门店。")
    return store


def equipment_scope(db, actor):
    if actor.role == "vendor":
        return (
            "EXISTS (SELECT 1 FROM work_orders w WHERE w.equipment_id=e.id AND w.vendor_id=:vendor)",
            {"vendor": actor.vendor_id},
        )
    return scope(db, actor, "e.store_id")


def list_equipment(db, actor):
    clause, params = equipment_scope(db, actor)
    return rows(
        db,
        f"""SELECT e.*,s.name AS store_name FROM equipment e
        JOIN stores s ON s.id=e.store_id WHERE {clause} ORDER BY e.id""",
        **params,
    )


def get_equipment(db, actor, equipment_id):
    clause, params = equipment_scope(db, actor)
    item = one(
        db,
        f"""SELECT e.*,s.name AS store_name,({clause}) AS can_read FROM equipment e
        JOIN stores s ON s.id=e.store_id WHERE e.id=:eq""",
        eq=equipment_id,
        **params,
    )
    require(item, "设备编号不存在。", 404)
    require(item.pop("can_read"), "无权读取该设备。")
    return item


def order_scope(db, actor):
    clause, params = scope(db, actor, "w.store_id")
    if actor.role == "vendor":
        clause += " AND w.vendor_id=:vendor"
        params["vendor"] = actor.vendor_id
    return clause, params


def cost_scope(db, actor):
    clause, params = order_scope(db, actor)
    if actor.role == "vendor":
        clause += " AND c.vendor_id=:vendor"
    return clause, params


def contract_scope(db, actor):
    clause, params = scope(db, actor, "s.id")
    visibility = f"EXISTS (SELECT 1 FROM stores s WHERE s.region_id=c.region_id AND {clause})"
    if actor.role == "vendor":
        visibility += " AND c.vendor_id=:vendor"
        params["vendor"] = actor.vendor_id
    return visibility, params


def visible_reference_ids(db, actor, kind, ids):
    """Check only the cited keys, including a vendor's current assignment and cost ownership."""
    if not ids:
        return set()
    if kind == "ST":
        table, column = "stores s", "s.id"
        clause, params = scope(db, actor, column)
    elif kind == "EQ":
        table, column = "equipment e", "e.id"
        clause, params = equipment_scope(db, actor)
    elif kind == "WO":
        table, column = "work_orders w", "w.id"
        clause, params = order_scope(db, actor)
    elif kind == "IN" and actor.role != "vendor":
        table, column = "inspections i", "i.id"
        clause, params = scope(db, actor, "i.store_id")
    elif kind == "MT" and actor.role != "vendor":
        table, column = "maintenance_tasks t", "t.id"
        clause, params = scope(db, actor, "t.store_id")
    elif kind == "CI":
        table, column = "cost_items c JOIN work_orders w ON w.id=c.order_id", "c.id"
        clause, params = cost_scope(db, actor)
    elif kind == "CT":
        table, column = "contracts c JOIN contract_authorizations a ON a.contract_id=c.id", "c.id"
        clause, params = contract_scope(db, actor)
    else:
        return set()
    keys = sorted(set(ids))
    visible = set()
    for start in range(0, len(keys), 500):
        batch = {f"ref{i}": oid for i, oid in enumerate(keys[start : start + 500])}
        binds = ",".join(":" + name for name in batch)
        matches = rows(
            db,
            f"SELECT {column} AS id FROM {table} WHERE {column} IN ({binds}) AND {clause}",
            **batch,
            **params,
        )
        visible.update(r["id"] for r in matches)
    return visible


def resource_store(db, actor, resource_type, resource_id, *, lock=False):
    if resource_type == "maintenance":
        from ops.maintenance import FIELD_ROLES, access

        task = access(db, actor, resource_id, lock=lock)
        if lock:
            require(actor.role in FIELD_ROLES and actor.id == task["assignee_id"], "只有指定执行人可上传现场证据。")
            require(task["status"] == "due", "本期维保记录已提交。", 409)
        return task["store_id"]
    if resource_type == "work_order":
        return order_record(db, actor, resource_id, lock=lock)["store_id"]
    if resource_type == "inspection":
        return inspection_record(db, actor, resource_id, lock=lock)["store_id"]
    require(False, "附件需关联工单、巡检或维保任务。", 422)


def can_view_result(db, actor, object_id, store_id, vendor_id):
    if object_id.startswith("MP-"):
        return actor.role == "admin" or (actor.role == "regional" and can_store(db, actor, store_id))
    if actor.role == "vendor":
        if not vendor_id or vendor_id != actor.vendor_id:
            return False
        if object_id.startswith("CI-"):
            current = one(
                db,
                """SELECT w.vendor_id FROM work_orders w JOIN cost_items c ON c.order_id=w.id
                WHERE c.id=:id AND c.vendor_id=:v""",
                id=object_id,
                v=actor.vendor_id,
            )
        else:
            current = one(db, "SELECT vendor_id FROM work_orders WHERE id=:id", id=object_id)
        return bool(current and current["vendor_id"] == actor.vendor_id)
    return can_store(db, actor, store_id) if store_id else actor.role == "admin"


def list_work_orders(db, actor):
    clause, params = order_scope(db, actor)
    found = rows(
        db,
        f"""SELECT w.*,s.name AS store_name,e.name AS equipment_name FROM work_orders w
        JOIN stores s ON s.id=w.store_id JOIN equipment e ON e.id=w.equipment_id
        WHERE {clause} ORDER BY w.updated_at DESC,w.id""",
        **params,
    )
    for record in found:
        record.pop("active_fault", None)
        record["allowed_actions"] = allowed_actions(actor, record)
    return found


def _timeline(db, actor, oid):
    sql = "SELECT * FROM service_events WHERE object_id=:id"
    params = {"id": oid}
    if actor.role == "vendor":
        sql += " AND vendor_id=:vendor"
        params["vendor"] = actor.vendor_id
    return rows(db, sql + " ORDER BY created_at,id", **params)


def _files(db, actor, rtype, oid):
    sql = """SELECT id,filename,mime,file_size,created_at FROM attachments
        WHERE resource_type=:type AND resource_id=:id"""
    params = {"type": rtype, "id": oid}
    if actor.role == "vendor":
        sql += " AND uploader_vendor_id=:v"
        params["v"] = actor.vendor_id
    return rows(db, sql + " ORDER BY created_at,id", **params)


def field_sources(db, actor, order):
    if actor.role == "vendor":
        return []
    oid = order["id"]
    clause, params = scope(db, actor, "i.store_id")
    inspections = rows(
        db,
        f"""SELECT i.id,i.title,i.reading,i.limit_value,i.note,i.evidence_id
        FROM inspections i WHERE {clause} AND (i.order_id=:id OR EXISTS (
            SELECT 1 FROM inspection_readings r WHERE r.inspection_id=i.id AND r.order_id=:id
        )) ORDER BY i.id""",
        id=oid, **params,
    )
    clause, params = scope(db, actor, "t.store_id")
    tasks = rows(
        db,
        f"""SELECT t.id,p.title,t.note,t.evidence_id FROM maintenance_tasks t
        JOIN maintenance_plans p ON p.id=t.plan_id
        WHERE t.order_id=:id AND {clause} ORDER BY t.id""",
        id=oid, **params,
    )
    for kind, resource, records in (("inspections", "inspection", inspections), ("maintenance", "maintenance", tasks)):
        for source in records:
            evidence = {source.pop("evidence_id")}
            if resource == "inspection":
                readings = rows(
                    db,
                    """SELECT kind,reading,note,evidence_id FROM inspection_readings
                    WHERE inspection_id=:source AND order_id=:order AND kind='recheck' ORDER BY id""",
                    source=source["id"], order=oid,
                )
                evidence.update(row.pop("evidence_id") for row in readings)
                source["rechecks"] = readings
            source.update(kind=kind, attachments=[a for a in _files(db, actor, resource, source["id"]) if a["id"] in evidence])
    return inspections + tasks


def get_work_order(db, actor, oid):
    record = order_record(db, actor, oid)
    record.pop("active_fault", None)
    equipment = one(db, "SELECT name AS equipment_name,category FROM equipment WHERE id=:id", id=record["equipment_id"])
    record.update(equipment or {})
    condition = "order_id=:id"
    params = {"id": oid}
    if actor.role == "vendor":
        condition += " AND vendor_id=:vendor"
        params["vendor"] = actor.vendor_id
    record.update(
        allowed_actions=allowed_actions(actor, record),
        events=_timeline(db, actor, oid),
        rounds=rows(db, "SELECT * FROM repair_rounds WHERE " + condition + " ORDER BY round_no", **params),
        quotes=rows(db, "SELECT * FROM quotes WHERE " + condition + " ORDER BY revision_no", **params),
        cost_items=rows(
            db, "SELECT * FROM cost_items WHERE " + condition + " ORDER BY created_at,id", **params
        ),
        attachments=_files(db, actor, "work_order", oid),
        field_sources=field_sources(db, actor, record),
    )
    return record


def inspect_actions(actor, item):
    if actor.role not in ("clerk", "manager", "technician"):
        return []
    if item["status"] == "due":
        return ["inspect"]
    if item["status"] == "abnormal" and item.get("order_status") == "closed":
        return ["recheck"]
    return []


def list_inspections(db, actor):
    if actor.role == "vendor":
        return []
    clause, params = scope(db, actor, "i.store_id")
    found = rows(
        db,
        f"""SELECT i.*,w.status AS order_status,e.name AS equipment_name,s.name AS store_name
        FROM inspections i JOIN stores s ON s.id=i.store_id JOIN equipment e ON e.id=i.equipment_id
        LEFT JOIN work_orders w ON w.id=i.order_id WHERE {clause}
        ORDER BY CASE i.status WHEN 'abnormal' THEN 0 WHEN 'due' THEN 1 ELSE 2 END,i.period_key DESC,i.id""",
        **params,
    )
    for record in found:
        record["allowed_actions"] = inspect_actions(actor, record)
    return found


def get_inspection(db, actor, iid):
    item = inspection_record(db, actor, iid)
    if item["order_id"]:
        linked = one(db, "SELECT status FROM work_orders WHERE id=:id", id=item["order_id"])
        item["order_status"] = linked["status"] if linked else None
    item.update(
        allowed_actions=inspect_actions(actor, item),
        events=_timeline(db, actor, iid),
        readings=rows(db, "SELECT * FROM inspection_readings WHERE inspection_id=:id ORDER BY id", id=iid),
        attachments=_files(db, actor, "inspection", iid),
    )
    if item["reading"] is not None:
        item["initial_result"] = "abnormal" if item["reading"] > item["limit_value"] else "passed"
    if item["reviewed_at"] and item["recheck_value"] is not None:
        item["review_status"] = "failed" if item["recheck_value"] > item["limit_value"] else "passed"
    elif item["status"] == "abnormal":
        item["review_status"] = "pending"
    return item


def list_cost_items(db, actor, cid=None):
    clause, params = cost_scope(db, actor)
    if cid is not None:
        clause += " AND c.id=:cid"
        params["cid"] = cid
    items = rows(
        db,
        f"""SELECT c.*,w.store_id,w.status AS order_status,w.vendor_id AS current_vendor_id,w.title FROM cost_items c
        JOIN work_orders w ON w.id=c.order_id WHERE {clause} ORDER BY c.created_at DESC,c.id""",
        **params,
    )
    for cost in items:
        actions = []
        if cost["order_status"] == "closed" and cost["accepted_round"]:
            if cost["status"] == "reserved" and actor.role in ("dispatcher", "regional", "finance"):
                actions = ["draft_settlement"]
            if cost["status"] == "drafted" and actor.role == "finance":
                actions = ["settle"]
        elif (
            actor.role == "manager"
            and cost["order_status"] == "closed"
            and cost["status"] == "reserved"
            and cost["vendor_id"] != cost["current_vendor_id"]
        ):
            actions = ["verify_prior_cost", "reject_prior_cost"]
        cost["allowed_actions"] = actions
    return items


def get_trace(db, actor, cid):
    cost, order = cost_record(db, actor, cid)
    oid = order["id"]
    detail = get_work_order(db, actor, oid)
    source = (
        []
        if actor.role == "vendor"
        else rows(
            db,
            """SELECT DISTINCT i.* FROM inspections i
        LEFT JOIN inspection_readings r ON r.inspection_id=i.id WHERE i.order_id=:id OR r.order_id=:id""",
            id=oid,
        )
    )
    object_ids = [cid, oid] + [i["id"] for i in source]
    keys = {f"obj{i}": value for i, value in enumerate(object_ids)}
    binds = ",".join(":" + key for key in keys)
    scope_sql = ""
    if actor.role == "vendor":
        scope_sql = " AND r.vendor_id=:vendor"
        keys["vendor"] = actor.vendor_id
    receipts = rows(
        db,
        f"""SELECT r.id,r.actor_id,r.action,r.object_id,r.is_agent,r.message,r.created_at,
        a.id AS audit_id FROM receipts r LEFT JOIN audit_events a ON a.receipt_id=r.id
        WHERE r.object_id IN ({binds}) {scope_sql} ORDER BY r.created_at,r.id""",
        **keys,
    )
    files = list(detail["attachments"])
    for item in source:
        files.extend(_files(db, actor, "inspection", item["id"]))
    authorization = one(
        db,
        """SELECT c.id AS contract_id,c.name,c.category,c.unit_limit,c.ceiling,c.valid_from,c.valid_until,
        a.revision_no,a.approved_by,a.approved_at FROM contracts c JOIN contract_authorizations a
        ON a.contract_id=c.id WHERE c.id=:id""",
        id=cost["contract_id"],
    )
    return {
        "cost_item": cost,
        "work_order": detail,
        "store": one(db, "SELECT * FROM stores WHERE id=:id", id=order["store_id"]),
        "equipment": one(db, "SELECT * FROM equipment WHERE id=:id", id=order["equipment_id"]),
        "source_inspections": source,
        "source_report": {"reported_by": order["reporter_id"], "reported_at": order["created_at"]},
        "rounds": detail["rounds"],
        "quotes": detail["quotes"],
        "attachments": files,
        "contract_authorization": authorization,
        "funding_entries": rows(
            db, "SELECT * FROM funding_entries WHERE cost_item_id=:id ORDER BY created_at,id", id=cid
        ),
        "settlement": one(db, "SELECT * FROM settlement_lines WHERE cost_item_id=:id", id=cid),
        "receipts": receipts,
        "agent_receipts": [r for r in receipts if r["is_agent"]],
    }


def dashboard_counts(db, actor):
    clause, params = scope(db, actor, "store_id")
    due = (
        0
        if actor.role == "vendor"
        else one(db, f"SELECT COUNT(*) AS n FROM inspections WHERE {clause} AND status='due'", **params)["n"]
    )
    if actor.role == "vendor":
        clause += " AND vendor_id=:v"
        params["v"] = actor.vendor_id
    counts = one(
        db,
        f"""SELECT COUNT(CASE WHEN status NOT IN ('closed','cancelled') THEN 1 END) AS open_orders,
        COUNT(CASE WHEN status NOT IN ('closed','cancelled','awaiting_acceptance') AND due_at<=:now THEN 1 END) AS overdue,
        COUNT(CASE WHEN {AWAITING_QUOTE_APPROVAL} THEN 1 END) AS awaiting_approval FROM work_orders WHERE {clause}""",
        now=now_business(db),
        **params,
    )
    return {**counts, "inspections_due": due}


@router.get("/work-orders")
def orders(db=Depends(get_db), actor: Actor = Depends(current_actor)):
    return list_work_orders(db, actor)


@router.get("/work-orders/{oid}")
def order_detail(oid: str, db=Depends(get_db), actor: Actor = Depends(current_actor)):
    record = get_work_order(db, actor, oid)
    record["as_of"] = now_business(db)
    return record


@router.get("/inspections")
def inspections(db=Depends(get_db), actor: Actor = Depends(current_actor)):
    return list_inspections(db, actor)


@router.get("/inspections/{iid}")
def inspection_detail(iid: str, db=Depends(get_db), actor: Actor = Depends(current_actor)):
    return get_inspection(db, actor, iid)


@router.get("/cost-items")
def costs(db=Depends(get_db), actor: Actor = Depends(current_actor)):
    return list_cost_items(db, actor)


@router.get("/cost-items/{cid}/trace")
def trace(cid: str, db=Depends(get_db), actor: Actor = Depends(current_actor)):
    return get_trace(db, actor, cid)


@router.get("/cost-items/{cid}")
def cost_detail(cid: str, db=Depends(get_db), actor: Actor = Depends(current_actor)):
    items = list_cost_items(db, actor, cid)
    require(items, "当前范围内未找到此费用项。", 404)
    return items[0]


def list_contracts(db, actor, contract_id=None):
    clause, params = contract_scope(db, actor)
    if contract_id is not None:
        clause += " AND c.id=:contract_id"
        params["contract_id"] = contract_id
    return rows(
        db,
        f"""SELECT c.*,a.approved_by,a.revision_no AS approval_version,
        c.ceiling-c.spent_amount-c.reserved_amount AS available_amount
        FROM contracts c JOIN contract_authorizations a ON a.contract_id=c.id
        WHERE {clause} ORDER BY c.id""",
        **params,
    )


@router.get("/contracts")
def contracts(db=Depends(get_db), actor: Actor = Depends(current_actor)):
    return list_contracts(db, actor)


@router.get("/contracts/{contract_id}")
def contract_detail(contract_id: str, db=Depends(get_db), actor: Actor = Depends(current_actor)):
    found = list_contracts(db, actor, contract_id)
    require(found, "当前范围内未找到此合同。", 404)
    return found[0]


@router.get("/technicians")
def technicians(db=Depends(get_db), actor: Actor = Depends(current_actor)):
    if actor.role not in ("dispatcher", "regional", "admin"):
        return []
    clause, params = scope(db, actor, "s.id")
    return rows(
        db,
        f"""SELECT DISTINCT a.id,a.name,a.region_id,a.store_id FROM accounts a JOIN stores s
        ON s.region_id=a.region_id WHERE a.role='technician' AND a.enabled=1 AND {clause} ORDER BY a.id""",
        **params,
    )
