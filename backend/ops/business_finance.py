from ops.core import execute, one, require, rows
from ops.business_common import check_version, cost_record, decimal_value, event, new_id, result, text_value


def contract_for(db, order, contract_id, at):
    contract = one(
        db,
        """SELECT c.*,a.approved_by,a.revision_no,a.approved_at FROM contracts c
        JOIN contract_authorizations a ON a.contract_id=c.id JOIN stores s ON s.region_id=c.region_id
        JOIN equipment e ON e.store_id=s.id AND (c.category='*' OR c.category=e.category)
        WHERE c.id=:id AND s.id=:store AND e.id=:equipment FOR UPDATE""",
        id=contract_id,
        store=order["store_id"],
        equipment=order["equipment_id"],
    )
    require(contract, "合同的服务区域或设备种类不匹配。", 422)
    require(contract["valid_from"] <= at.date() <= contract["valid_until"], "合同已失效。", 409)
    return contract


def add_cost(db, order, contract, amount, kind, quote_id, approver, approval_version, at):
    cid = new_id("CI")
    execute(
        db,
        """INSERT INTO cost_items
        (id,order_id,round_no,kind,quote_id,contract_id,vendor_id,amount,status,approved_by,approval_version,created_at)
        VALUES (:id,:oid,:round,:kind,:qid,:contract,:vendor,:amount,'approved',:approver,:ver,:at)""",
        id=cid,
        oid=order["id"],
        round=order["round_no"],
        kind=kind,
        qid=quote_id,
        contract=contract["id"],
        vendor=contract["vendor_id"],
        amount=amount,
        approver=approver,
        ver=approval_version,
        at=at,
    )
    return cid


def fund(db, cid, operation, actor_id, at):
    cost = one(db, "SELECT * FROM cost_items WHERE id=:id FOR UPDATE", id=cid)
    contract = one(db, "SELECT * FROM contracts WHERE id=:id FOR UPDATE", id=cost["contract_id"])
    amount = cost["amount"]
    if operation == "reserve":
        require(cost["status"] == "approved", "该费用状态不可预占。", 409)
        require(
            amount <= contract["ceiling"] - contract["reserved_amount"] - contract["spent_amount"],
            "合同可用额度不足，未授权开工。",
            409,
        )
        reserved, spent, status = amount, 0, "reserved"
    elif operation == "release":
        require(cost["status"] == "reserved", "该费用状态不可释放。", 409)
        reserved, spent, status = -amount, 0, "released"
    else:
        require(operation == "spend" and cost["status"] == "drafted", "费用尚未对账或已结算。", 409)
        reserved, spent, status = -amount, amount, "settled"
    execute(
        db,
        """UPDATE contracts SET reserved_amount=reserved_amount+:r,spent_amount=spent_amount+:s
        WHERE id=:id""",
        id=contract["id"],
        r=reserved,
        s=spent,
    )
    execute(db, "UPDATE cost_items SET status=:status,version=version+1 WHERE id=:id", status=status, id=cid)
    execute(
        db,
        """INSERT INTO funding_entries (id,contract_id,cost_item_id,kind,amount,actor_id,created_at)
        VALUES (:id,:contract,:cid,:kind,:amount,:actor,:at)""",
        id=new_id("LE"),
        contract=contract["id"],
        cid=cid,
        kind=operation,
        amount=amount,
        actor=actor_id,
        at=at,
    )


def release_unperformed(db, order, actor, at):
    # Retain commitments for submitted work even when a different supplier takes the next round.
    for cost in rows(
        db,
        """SELECT c.id,c.status,r.completed_at FROM cost_items c JOIN repair_rounds r
        ON r.order_id=c.order_id AND r.round_no=c.round_no WHERE c.order_id=:oid
        AND c.status IN ('reserved','approved') ORDER BY c.contract_id,c.id FOR UPDATE""",
        oid=order["id"],
    ):
        if cost["completed_at"] is None:
            if cost["status"] == "reserved":
                fund(db, cost["id"], "release", actor.id, at)
            else:
                execute(
                    db,
                    "UPDATE cost_items SET status='released',version=version+1 WHERE id=:id",
                    id=cost["id"],
                )


def submit_quote(db, order, actor, params, at):
    require(order["status"] in ("sourcing", "rework"), "当前工单不接受报价。", 409)
    contract = contract_for(db, order, order["contract_id"], at)
    amount = decimal_value(params.get("amount"), "报价金额", money=True)
    note = text_value(params.get("note"), "报价说明")
    revision = one(
        db, "SELECT COALESCE(MAX(revision_no),0)+1 AS n FROM quotes WHERE order_id=:oid", oid=order["id"]
    )["n"]
    approved = one(
        db,
        """SELECT id FROM cost_items WHERE order_id=:oid AND contract_id=:contract
        AND status IN ('reserved','approved','drafted','settled') LIMIT 1""",
        oid=order["id"],
        contract=contract["id"],
    )
    if approved and order["status"] == "sourcing":
        # Revising a price before authorisation to start voids the earlier uncommitted approval.
        execute(
            db,
            """UPDATE quotes SET status='superseded' WHERE order_id=:oid AND id IN
            (SELECT quote_id FROM cost_items WHERE order_id=:oid AND status='approved')""",
            oid=order["id"],
        )
        execute(
            db,
            "UPDATE cost_items SET status='released',version=version+1 WHERE order_id=:oid AND status='approved'",
            oid=order["id"],
        )
    execute(
        db, "UPDATE quotes SET status='superseded' WHERE order_id=:oid AND status='pending'", oid=order["id"]
    )
    qid = new_id("QT")
    execute(
        db,
        """INSERT INTO quotes (id,order_id,round_no,revision_no,contract_id,vendor_id,kind,amount,note,
        status,submitted_by,created_at) VALUES (:id,:oid,:round,:rev,:ct,:vendor,:kind,:amount,:note,
        'pending',:by,:at)""",
        id=qid,
        oid=order["id"],
        round=order["round_no"],
        rev=revision,
        ct=contract["id"],
        vendor=contract["vendor_id"],
        kind="rework_extra" if approved and order["status"] == "rework" else "initial",
        amount=amount,
        note=note,
        by=actor.id,
        at=at,
    )
    execute(db, "UPDATE work_orders SET financial_status='pending' WHERE id=:id", id=order["id"])
    return f"已提交第 {revision} 版报价 ¥{amount:.2f}，等待区域负责人审批。"


def decide_quote(db, order, actor, params, at, approve):
    pending = one(
        db, "SELECT * FROM quotes WHERE order_id=:oid AND status='pending' FOR UPDATE", oid=order["id"]
    )
    require(pending, "没有待审批的报价，或报价版本已变更。", 409)
    require(pending["submitted_by"] != actor.id, "提交人不能审批自己的报价。")
    if params.get("quote_id"):
        require(params["quote_id"] == pending["id"], "所选报价已被新版替代。", 409)
    note = text_value(params.get("note") or ("同意报价" if approve else ""), "审批意见")
    status = "approved" if approve else "rejected"
    execute(
        db,
        "UPDATE quotes SET status=:s,decision_by=:by,decision_at=:at,decision_note=:note WHERE id=:id",
        s=status,
        by=actor.id,
        at=at,
        note=note,
        id=pending["id"],
    )
    if approve:
        contract = contract_for(db, order, pending["contract_id"], at)
        cid = add_cost(
            db,
            order,
            contract,
            pending["amount"],
            pending["kind"],
            pending["id"],
            actor.id,
            pending["revision_no"],
            at,
        )
        if order["status"] == "rework":
            fund(db, cid, "reserve", actor.id, at)
    execute(db, "UPDATE work_orders SET financial_status=:s WHERE id=:id", s=status, id=order["id"])
    if not approve and pending["kind"] == "rework_extra":
        return "增量报价已驳回，保留原价授权及预占；可按原价返修或由区域负责人换商。"
    return f"报价 {pending['id']} 已{'批准' if approve else '驳回'}。"


def review_previous_supplier(db, actor, action, cid, params, agent, at):
    require(not agent and actor.role == "manager", "旧服务商费用需由店长独立核实。")
    cost, order = cost_record(db, actor, cid, lock=True)
    check_version(cost, params)
    require(
        order["status"] == "closed"
        and cost["vendor_id"] != order["vendor_id"]
        and cost["status"] == "reserved"
        and not cost["accepted_round"],
        "没有待核实的旧服务商费用。",
        409,
    )
    evidence = one(
        db,
        """SELECT completed_at FROM repair_rounds WHERE order_id=:id AND round_no=:n AND vendor_id=:v""",
        id=order["id"],
        n=cost["round_no"],
        v=cost["vendor_id"],
    )
    require(evidence and evidence["completed_at"], "缺少原维修轮次的履约证据。", 409)
    note = text_value(params.get("note"), "旧服务商履约核实意见")
    if action == "verify_prior_cost":
        execute(db, "UPDATE cost_items SET accepted_round=round_no,version=version+1 WHERE id=:id", id=cid)
        message = f"已独立核实旧服务商第 {cost['round_no']} 轮费用。{note}"
    else:
        fund(db, cid, "release", actor.id, at)
        message = f"旧服务商费用未获验收，预占已释放。{note}"
    event(
        db, cid, order["store_id"], action, actor.id, False, message, at, cost["round_no"], cost["vendor_id"]
    )
    return result(cid, order["store_id"], message, cost["vendor_id"], order_id=order["id"])


def check_settlement_basis(db, cost, order):
    require(order["status"] == "closed" and cost["accepted_round"], "费用尚未通过对应轮次的最终验收。", 409)
    if cost["vendor_id"] == order["vendor_id"]:
        accepted = one(
            db,
            """SELECT decision FROM repair_rounds WHERE order_id=:id AND round_no=:n
            AND vendor_id=:v""",
            id=order["id"],
            n=order["round_no"],
            v=cost["vendor_id"],
        )
        require(
            accepted and accepted["decision"] == "accepted" and cost["accepted_round"] == order["round_no"],
            "验收版本无效。",
            409,
        )
    else:
        reviewed = one(
            db,
            """SELECT id FROM service_events WHERE object_id=:cid AND action='verify_prior_cost'
            AND is_agent=0 AND round_no=:round AND vendor_id=:v LIMIT 1""",
            cid=cost["id"],
            round=cost["round_no"],
            v=cost["vendor_id"],
        )
        require(reviewed and cost["accepted_round"] == cost["round_no"], "旧服务商费用须独立核实。", 409)
    if cost["quote_id"]:
        quote = one(db, "SELECT status,revision_no,amount FROM quotes WHERE id=:id", id=cost["quote_id"])
        require(
            quote["status"] == "approved"
            and quote["revision_no"] == cost["approval_version"]
            and quote["amount"] == cost["amount"],
            "费用与批准的报价不一致。",
            409,
        )
    else:
        term = one(
            db,
            """SELECT a.revision_no,c.unit_limit FROM contract_authorizations a JOIN contracts c
            ON c.id=a.contract_id WHERE c.id=:id""",
            id=cost["contract_id"],
        )
        require(
            term and term["revision_no"] == cost["approval_version"] and term["unit_limit"] == cost["amount"],
            "费用与已批准的合同版本不一致。",
            409,
        )


def settlement(db, actor, action, cid, params, agent, at):
    cost, order = cost_record(db, actor, cid, lock=True)
    check_version(cost, params)
    check_settlement_basis(db, cost, order)
    if action == "draft_settlement":
        require(actor.role in ("finance", "regional", "dispatcher"), "无权编制对账。")
        require(cost["status"] == "reserved", "该费用不可重复编制对账。", 409)
        execute(db, "UPDATE cost_items SET status='drafted',version=version+1 WHERE id=:id", id=cid)
        message = f"费用 {cid} 已生成 ¥{cost['amount']:.2f} 对账草案。"
    else:
        require(actor.role == "finance" and not agent, "结算确认必须由财务人员操作。")
        fund(db, cid, "spend", actor.id, at)
        execute(
            db,
            """INSERT INTO settlement_lines (id,cost_item_id,amount,approved_version,acceptance_round,
            finance_id,created_at) VALUES(:id,:cid,:amount,:v,:round,:actor,:at)""",
            id=new_id("SL"),
            cid=cid,
            amount=cost["amount"],
            v=cost["approval_version"],
            round=cost["accepted_round"],
            actor=actor.id,
            at=at,
        )
        message = f"费用 {cid} 已确认结算 ¥{cost['amount']:.2f}。"
    remaining = one(
        db,
        """SELECT COUNT(*) AS n FROM cost_items WHERE order_id=:id
        AND status NOT IN ('settled','released')""",
        id=order["id"],
    )["n"]
    execute(
        db,
        "UPDATE work_orders SET settlement_status=:s,version=version+1,updated_at=:at WHERE id=:id",
        s="drafted" if remaining else "settled",
        at=at,
        id=order["id"],
    )
    event(
        db,
        order["id"],
        order["store_id"],
        action,
        actor.id,
        agent,
        message,
        at,
        cost["round_no"],
        cost["vendor_id"],
    )
    return result(cid, order["store_id"], message, cost["vendor_id"], order_id=order["id"])
