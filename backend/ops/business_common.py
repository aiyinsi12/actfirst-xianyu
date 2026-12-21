"""Shared domain invariants. All mutating functions run in the caller's transaction."""

from decimal import Decimal, InvalidOperation
from uuid import uuid4

from fastapi import HTTPException

from ops.core import can_store, execute, one, require


def new_id(prefix):
    return f"{prefix}-{uuid4().hex[:12].upper()}"


def text_value(value, label, *, size=1000):
    require(
        isinstance(value, str) and 0 < len(value.strip()) <= size,
        f"请填写有效的{label}（最多 {size} 字）。",
        422,
    )
    return value.strip()


def decimal_value(value, label, *, money=False):
    try:
        amount = Decimal(str(value))
        if (
            not amount.is_finite()
            or abs(amount) >= Decimal("100000000")
            or amount != amount.quantize(Decimal(".01"))
        ):
            raise ValueError
        if money and amount <= 0:
            raise ValueError
        return amount
    except (InvalidOperation, ValueError):
        raise HTTPException(422, f"{label}必须为有效数值，最多两位小数。")


def check_version(record, params):
    require(
        type(params.get("version")) is int and params["version"] == record["version"],
        "单据版本已变更或缺少版本号，请刷新后重试。",
        409,
    )


def store_access(db, actor, store_id):
    require(can_store(db, actor, store_id), "无权访问该门店。")


def work_access(db, actor, record):
    if actor.role == "vendor":
        require(bool(actor.vendor_id) and actor.vendor_id == record["vendor_id"], "该工单未派给当前服务商。")
    else:
        store_access(db, actor, record["store_id"])


def order_record(db, actor, oid, *, lock=False):
    order = one(db, "SELECT * FROM work_orders WHERE id=:id" + (" FOR UPDATE" if lock else ""), id=oid)
    require(order, "工单不存在，请核对编号。", 404)
    work_access(db, actor, order)
    return order


def inspection_record(db, actor, iid, *, lock=False):
    item = one(db, "SELECT * FROM inspections WHERE id=:id" + (" FOR UPDATE" if lock else ""), id=iid)
    require(item, "巡检任务不存在，请核对编号。", 404)
    require(actor.role != "vendor", "外部服务商无权读取门店巡检。")
    store_access(db, actor, item["store_id"])
    return item


def cost_record(db, actor, cid, *, lock=False):
    cost = one(db, "SELECT * FROM cost_items WHERE id=:id", id=cid)
    require(cost, "费用项不存在，请核对编号。", 404)
    # All writers take the order lock before locking its cost lines.
    order = order_record(db, actor, cost["order_id"], lock=lock)
    if lock:
        cost = one(db, "SELECT * FROM cost_items WHERE id=:id FOR UPDATE", id=cid)
    if actor.role == "vendor":
        require(cost["vendor_id"] == actor.vendor_id, "费用项不属于当前服务商。")
    return cost, order


def event(db, object_id, store_id, action, actor_id, agent, message, at, round_no=None, vendor_id=None):
    execute(
        db,
        """INSERT INTO service_events
            (object_id,store_id,action,actor_id,is_agent,message,created_at,round_no,vendor_id)
            VALUES (:object_id,:store_id,:action,:actor_id,:agent,:message,:at,:round_no,:vendor_id)""",
        object_id=object_id,
        store_id=store_id,
        action=action,
        actor_id=actor_id,
        agent=agent,
        message=message,
        at=at,
        round_no=round_no,
        vendor_id=vendor_id,
    )


def attachment(db, actor, fid, resource_type, resource_id):
    if not fid:
        return None
    item = one(
        db,
        "SELECT * FROM attachments WHERE id=:id AND resource_type=:rt AND resource_id=:rid",
        id=fid,
        rt=resource_type,
        rid=resource_id,
    )
    require(item, "证据文件必须属于当前单据。", 422)
    if actor.role == "vendor":
        require(item["actor_id"] == actor.id, "当前服务商只能提交自己上传的附件。")
    return item["id"]


def result(obj, store, message, vendor=None, **data):
    return {"object_id": obj, "store_id": store, "vendor_id": vendor, "message": message, "data": data}
