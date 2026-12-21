from datetime import timedelta
from hashlib import sha256

from ops.core import execute, one, require, rows
from ops.business_common import (
    attachment,
    check_version,
    decimal_value,
    event,
    new_id,
    order_record,
    result,
    store_access,
    text_value,
)
from ops.business_finance import add_cost, contract_for, decide_quote, fund, release_unperformed, submit_quote


def allowed_actions(actor, order):
    role, status = actor.role, order["status"]
    if status in ("closed", "cancelled"):
        return []
    actions = []
    if role in ("clerk", "manager", "dispatcher", "regional"):
        actions += ["urge"]
    external = role == "vendor" and actor.vendor_id == order["vendor_id"]
    assigned = external or (role == "technician" and actor.id == order["assignee_id"])
    if role in ("dispatcher", "regional") and status in ("open", "sourcing"):
        actions += ["request_quote"]
        if status == "open" or order["financial_status"] == "approved":
            actions += ["dispatch"]
    if role in ("dispatcher", "regional", "manager") and status in ("open", "sourcing", "dispatched"):
        actions += ["cancel"]
    if external and status in ("sourcing", "rework"):
        actions += ["quote"]
    if role == "regional" and order["financial_status"] == "pending":
        actions += ["approve_quote", "reject_quote"]
    if role == "regional" and status in ("sourcing", "dispatched", "rework") and order["vendor_id"]:
        actions += ["change_vendor"]
    if assigned and status == "dispatched":
        actions += ["accept"]
    if assigned and status in ("in_progress", "rework") and order["financial_status"] != "pending":
        actions += ["complete"]
    if role == "manager" and status == "awaiting_acceptance":
        actions += ["verify", "return_repair"]
    return actions


REPORT_ROLES = {"clerk", "manager", "regional", "dispatcher", "technician"}


def create_work(db, actor, eq_id, title, priority, at, agent):
    require(actor.role in REPORT_ROLES, "无权创建报修。")
    equipment = one(db, "SELECT * FROM equipment WHERE id=:id FOR UPDATE", id=eq_id)
    require(equipment, "设备不存在，请核对编号。", 404)
    store_access(db, actor, equipment["store_id"])
    title = text_value(title, "故障描述", size=240)
    require(priority in ("normal", "urgent"), "优先级必须是 normal 或 urgent。", 422)
    key = sha256((eq_id + "\n" + "".join(title.casefold().split())).encode()).hexdigest()
    existing = one(db, "SELECT id FROM work_orders WHERE active_fault=:k FOR UPDATE", k=key)
    if existing:
        message = f"相同设备和故障已关联工单 {existing['id']}。"
        event(db, existing["id"], equipment["store_id"], "duplicate_report", actor.id, agent, message, at)
        return result(existing["id"], equipment["store_id"], message, duplicate=True)
    oid = new_id("WO")
    execute(
        db,
        """INSERT INTO work_orders(id,store_id,equipment_id,title,priority,status,reporter_id,
        created_at,updated_at,due_at,active_fault) VALUES(:id,:s,:eq,:title,:p,'open',:actor,:at,:at,:due,:k)""",
        id=oid,
        s=equipment["store_id"],
        eq=eq_id,
        title=title,
        p=priority,
        actor=actor.id,
        at=at,
        due=at + timedelta(hours=2 if priority == "urgent" else 8),
        k=key,
    )
    execute(db, "INSERT INTO repair_rounds (order_id,round_no,status) VALUES(:id,1,'open')", id=oid)
    message = f"已建立维修工单 {oid}，设备 {eq_id}，等待派工。"
    event(db, oid, equipment["store_id"], "report", actor.id, agent, message, at, 1)
    return result(oid, equipment["store_id"], message, version=1)


def fresh_dispatch_order(db, order):
    if order["status"] != "open" or order["financial_status"] != "none" or any(
        order[field] for field in ("assignee_id", "vendor_id", "contract_id")
    ):
        return False
    return not one(
        db,
        """SELECT id FROM quotes WHERE order_id=:id AND round_no=:round
        AND status IN ('pending','approved') LIMIT 1""",
        id=order["id"],
        round=order["round_no"],
    )


def dispatch_technician(db, equipment_id, technician_id=None, *, lock=False):
    return one(
        db,
        """SELECT a.id, (SELECT COUNT(*) FROM work_orders workload
        WHERE workload.assignee_id=a.id AND workload.status NOT IN ('closed','cancelled')) AS active_load
        FROM accounts a JOIN technician_skills skill ON skill.technician_id=a.id
        JOIN equipment e ON e.category=skill.category JOIN stores s ON s.id=e.store_id AND s.region_id=a.region_id
        WHERE e.id=:eq AND a.enabled=1 AND a.role='technician' AND (:id IS NULL OR a.id=:id)
        ORDER BY active_load,a.id LIMIT 1""" + (" FOR SHARE OF a,skill" if lock else ""),
        id=technician_id, eq=equipment_id,
    )


def dispatch(db, order, actor, params, at):
    ct_id = params.get("contract_id") or order["contract_id"]
    tech = params.get("technician_id")
    fixed_price = params.get("fixed_price_authorization")
    if "fixed_price_authorization" in params:
        require(isinstance(fixed_price, dict) and ct_id and "amount" in params,
                "固定价派工需要已核对的合同和金额。", 422)
        require(fresh_dispatch_order(db, order), "工单已转入其他办理流程，请重新生成建议。", 409)
    require(not (tech and ct_id), "请在内部工程师和外包服务商之间选择一项。", 422)
    if not ct_id:
        assigned = dispatch_technician(db, order["equipment_id"], tech, lock=True)
        require(assigned, "当前区域没有符合该设备技能要求的可用工程师。", 422)
        tech = assigned["id"]
        execute(
            db,
            "UPDATE work_orders SET status='dispatched',assignee_id=:id WHERE id=:oid",
            id=tech,
            oid=order["id"],
        )
        execute(
            db,
            """UPDATE repair_rounds SET status='dispatched',technician_id=:id
            WHERE order_id=:oid AND round_no=:n""",
            id=tech,
            oid=order["id"],
            n=order["round_no"],
        )
        return f"已派给区域工程师 {tech}，等待接单。"
    contract = contract_for(db, order, ct_id, at)
    if fixed_price is not None:
        require(
            fixed_price.get("revision_no") == contract["revision_no"]
            and fixed_price.get("vendor_id") == contract["vendor_id"]
            and decimal_value(params["amount"], "合同服务价", money=True) == contract["unit_limit"],
            "合同授权、服务商或固定价已变更，请重新生成建议。", 409,
        )
    require(not order["contract_id"] or order["contract_id"] == ct_id, "原合同与派工商不一致。", 409)
    costs = rows(
        db,
        """SELECT id FROM cost_items WHERE order_id=:oid AND contract_id=:ct AND status='approved'
        ORDER BY id FOR UPDATE""",
        oid=order["id"],
        ct=ct_id,
    )
    if fixed_price is not None:
        require(not costs, "工单已有批准费用，请通过工作台办理。", 409)
    if not costs:
        require(order["status"] == "open", "必须先批准报价。", 409)
        # Preauthorisation is for one fixed-price service, not an arbitrary price below a ceiling.
        amount = decimal_value(params.get("amount", contract["unit_limit"]), "合同服务价", money=True)
        require(amount == contract["unit_limit"], "金额不符合同约定服务价，请先询价审批。", 409)
        cid = add_cost(
            db,
            order,
            contract,
            amount,
            "contract_service",
            None,
            contract["approved_by"],
            contract["revision_no"],
            at,
        )
        costs = [{"id": cid}]
    elif "amount" in params:
        total = one(
            db,
            """SELECT SUM(amount) AS total FROM cost_items WHERE order_id=:oid AND contract_id=:ct
            AND status='approved'""",
            oid=order["id"],
            ct=ct_id,
        )["total"]
        require(
            decimal_value(params["amount"], "金额", money=True) == total, "派工金额不匹配已批准报价。", 409
        )
    for cost in costs:
        fund(db, cost["id"], "reserve", actor.id, at)
    execute(
        db,
        """UPDATE work_orders SET status='dispatched',contract_id=:ct,vendor_id=:v,assignee_id=NULL,
        financial_status='approved',settlement_status='open' WHERE id=:id""",
        ct=ct_id,
        v=contract["vendor_id"],
        id=order["id"],
    )
    execute(
        db,
        """UPDATE repair_rounds SET status='dispatched',vendor_id=:v
        WHERE order_id=:id AND round_no=:n""",
        v=contract["vendor_id"],
        id=order["id"],
        n=order["round_no"],
    )
    return f"已预占合同额度并授权服务商 {contract['vendor_id']} 开工。"


def apply_work(db, actor, action, oid, params, agent, at):
    order = order_record(db, actor, oid, lock=True)
    check_version(order, params)
    if agent and action in {
        "verify",
        "return_repair",
        "approve_quote",
        "reject_quote",
        "quote",
        "complete",
        "accept",
        "change_vendor",
    }:
        require(False, "此操作需要责任人亲自确认。")
    require(action in allowed_actions(actor, order), "当前身份或工单状态不允许此操作。", 403)
    n = order["round_no"]
    vendor = order["vendor_id"]
    if action == "urge":
        note = text_value(params.get("note") or "请跟进当前工单并反馈进展。", "催办说明")
        message = f"工单已记录催办：{note}"
    elif action == "request_quote":
        ct = contract_for(db, order, params.get("contract_id"), at)
        require(not vendor or order["contract_id"] == ct["id"], "更换服务商须经区域负责人确认。", 409)
        execute(
            db,
            "UPDATE work_orders SET status='sourcing',vendor_id=:v,contract_id=:ct WHERE id=:id",
            v=ct["vendor_id"],
            ct=ct["id"],
            id=oid,
        )
        vendor = ct["vendor_id"]
        message = f"已向 {vendor} 发起询价，尚未授权开工。"
    elif action == "dispatch":
        message = dispatch(db, order, actor, params, at)
        vendor = one(db, "SELECT vendor_id FROM work_orders WHERE id=:id", id=oid)["vendor_id"]
    elif action == "quote":
        message = submit_quote(db, order, actor, params, at)
    elif action in ("approve_quote", "reject_quote"):
        message = decide_quote(db, order, actor, params, at, approve=action == "approve_quote")
    elif action == "accept":
        execute(db, "UPDATE work_orders SET status='in_progress' WHERE id=:id", id=oid)
        execute(
            db,
            "UPDATE repair_rounds SET status='in_progress' WHERE order_id=:id AND round_no=:n",
            id=oid,
            n=n,
        )
        message = "已接单，开始维修。"
    elif action == "complete":
        note = text_value(params.get("note"), "现场维修记录")
        fid = attachment(db, actor, params.get("evidence_id"), "work_order", oid)
        execute(
            db,
            """UPDATE repair_rounds SET status='submitted',work_note=:note,evidence_id=:fid,
            completed_by=:actor,completed_at=:at WHERE order_id=:id AND round_no=:n""",
            note=note,
            fid=fid,
            actor=actor.id,
            at=at,
            id=oid,
            n=n,
        )
        execute(db, "UPDATE work_orders SET status='awaiting_acceptance' WHERE id=:id", id=oid)
        message = f"第 {n} 轮现场记录已提交，等待店长验收。"
    elif action in ("verify", "return_repair"):
        accept = action == "verify"
        note = text_value(params.get("note") or ("现场验收通过" if accept else ""), "验收意见")
        execute(
            db,
            """UPDATE repair_rounds SET decision=:decision,status=:decision,decision_by=:actor,
            decision_at=:at,decision_note=:note WHERE order_id=:id AND round_no=:n""",
            decision="accepted" if accept else "returned",
            actor=actor.id,
            at=at,
            note=note,
            id=oid,
            n=n,
        )
        if accept:
            execute(
                db,
                "UPDATE work_orders SET status='closed',accepted_at=:at,active_fault=NULL WHERE id=:id",
                at=at,
                id=oid,
            )
            execute(
                db,
                """UPDATE cost_items SET accepted_round=:n,version=version+1
                WHERE order_id=:id AND status='reserved' AND vendor_id=:vendor""",
                n=n,
                id=oid,
                vendor=vendor,
            )
            message = f"第 {n} 轮验收通过，工单已关闭。"
        else:
            execute(db, "UPDATE work_orders SET status='rework',round_no=round_no+1 WHERE id=:id", id=oid)
            execute(
                db,
                """INSERT INTO repair_rounds(order_id,round_no,status,vendor_id,technician_id)
                VALUES(:id,:n,'rework',:v,:t)""",
                id=oid,
                n=n + 1,
                v=vendor,
                t=order["assignee_id"],
            )
            message = f"验收退回，第 {n + 1} 轮返修已开启；保留原费用授权。"
    elif action in ("cancel", "change_vendor"):
        note = text_value(params.get("note"), "原因")
        release_unperformed(db, order, actor, at)
        execute(db, "UPDATE quotes SET status='withdrawn' WHERE order_id=:id AND status='pending'", id=oid)
        if action == "cancel":
            execute(
                db,
                """UPDATE work_orders SET status='cancelled',active_fault=NULL,
                financial_status=CASE WHEN financial_status='pending' THEN 'none' ELSE financial_status END
                WHERE id=:id""",
                id=oid,
            )
            message = f"工单已取消，未履约额度已释放。原因：{note}"
        else:
            execute(
                db,
                """UPDATE work_orders SET status='open',financial_status='none',vendor_id=NULL,
                contract_id=NULL,assignee_id=NULL,round_no=round_no+1 WHERE id=:id""",
                id=oid,
            )
            execute(
                db,
                "INSERT INTO repair_rounds(order_id,round_no,status) VALUES(:id,:n,'open')",
                id=oid,
                n=n + 1,
            )
            message = f"区域负责人已撤销原派工，转入重新询价。原因：{note}"
    else:
        require(False, "未知工单动作。", 422)
    execute(db, "UPDATE work_orders SET version=version+1,updated_at=:at WHERE id=:id", at=at, id=oid)
    event(db, oid, order["store_id"], action, actor.id, agent, message, at, n, vendor)
    details = {"version": order["version"] + 1}
    if action == "dispatch" and "fixed_price_authorization" in params:
        details.update(
            contract_id=params["contract_id"], amount=str(params["amount"]),
            contract_revision=params["fixed_price_authorization"]["revision_no"],
        )
    return result(oid, order["store_id"], message, vendor, **details)
