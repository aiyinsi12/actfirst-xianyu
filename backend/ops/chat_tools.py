"""Read tools and durable receipt-backed writes for the four graph nodes."""

import hashlib
import json
import os

from fastapi import HTTPException

from ops.business import get_equipment, get_store
from ops.business_common import cost_record, inspection_record, order_record
from ops.chat_plan import AGENT_TOOLS, entity_kind, ollama_answer
from ops.core import actor_by_id, execute, one, require, run_command, visible_receipt


def decoded(value):
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def object_record(db, actor, code):
    kind = entity_kind(code)
    if kind == "WO":
        return order_record(db, actor, code)
    if kind == "IN":
        return inspection_record(db, actor, code)
    if kind == "CI":
        cost, order = cost_record(db, actor, code)
        return {**cost, "store_id": order["store_id"]}
    if kind == "EQ":
        return get_equipment(db, actor, code)
    if kind == "ST":
        return {**get_store(db, actor, code), "store_id": code}
    raise HTTPException(422, "该编号类型不属于此查询。")


STATUS = {
    "open": "待派工",
    "reported": "待派工",
    "dispatched": "已派工",
    "assigned": "已派工",
    "accepted": "已接单",
    "in_progress": "处理中",
    "awaiting_acceptance": "待验收",
    "submitted": "待验收",
    "rework": "返修中",
    "sourcing": "询价中",
    "closed": "已完成",
    "cancelled": "已取消",
    "canceled": "已取消",
    "pending": "待执行",
    "anomaly": "异常",
    "overdue": "逾期",
    "rectifying": "整改中",
    "settled": "已结算",
    "reserved": "已预占",
    "approved": "已批准",
    "drafted": "已生成对账草案",
}


def describe(record, kind):
    status = STATUS.get(record.get("status"), record.get("status", ""))
    key = record["id"]
    store = record["store_id"]
    if kind == "WO":
        return f"工单 {key} · {record['title']}，门店 {store}，当前状态：{status}；维修轮次 {record['round_no']}，版本 {record['version']}。"
    if kind == "IN":
        reading = "尚未录入" if record["reading"] is None else str(record["reading"])
        return f"巡检 {key} · {record['title']}，门店 {store}，状态：{status}；读数 {reading}，上限 {record['limit_value']}。"
    if kind == "CI":
        return f"费用项 {key}，工单 {record['order_id']}，第 {record['round_no']} 轮维修，金额 ¥{record['amount']}，状态：{status}，批准人 {record['approved_by']}。"
    return f"设备 {key} · {record['name']}，门店 {store}，类别 {record['category']}。"


def advisory(record, kind, metric):
    facts = {
        k: str(record[k])
        for k in (
            "status",
            "due_at",
            "escalated_at",
            "assignee_id",
            "round_no",
            "kind",
            "amount",
            "contract_id",
        )
        if k in record
    }
    choices = {"verify": "建议先核对时间线和原始证据，再决定下一步。"}
    if record.get("escalated_at"):
        choices["sla"] = "此单已有超时升级记录，请核对响应时限及当前责任人。"
    if kind == "CI":
        choices["cost"] = "建议核对本轮报价版本、验收轮次与合同的预占流水。"
    if kind == "WO" and not record.get("assignee_id"):
        choices["dispatch"] = "当前未记录内部承办人，建议核对派工或外包受理情况。"
    descriptions = {
        "cost": "review the contract and invoice",
        "verify": "review repair evidence",
        "dispatch": "check assignment",
        "sla": "check overdue escalation",
    }
    labels = "; ".join(f"{k}: {descriptions[k]}" for k in choices)
    if kind == "CI":
        # Accept exactly the short label or the full option. Only local copy is shown.
        choices["cost (settlement)"] = choices["cost"]
        choices["verify (evidence)"] = choices["verify"]
        question = (
            "Pick one label: cost (settlement) or verify (evidence). "
            "Reply with only the label. Task: check settlement. Record: "
            + json.dumps(facts, ensure_ascii=False)
        )
    else:
        question = (
            "Choose the single most relevant next check for this maintenance record. "
            + json.dumps(facts, ensure_ascii=False)
            + ". Options: "
            + labels
            + ". Reply just one word: "
            + " or ".join(choices)
            + "."
        )
    schema = {
        "type": "object",
        "properties": {"next": {"type": "string", "enum": list(choices)}},
        "required": ["next"],
    }
    decision = ollama_answer(
        [{"role": "user", "content": question}],
        think=True,
        schema=schema,
        record=metric,
        agent="settlement" if kind == "CI" else "dispatch",
    )
    return choices.get(decision.get("next"), "当前仅提供已核实数据，具体原因仍需核对现场记录。")


def stored_receipt(db, actor, task):
    item = one(
        db,
        """SELECT * FROM receipts WHERE actor_id=:actor AND thread_id=:thread AND subtask_id=:task""",
        actor=actor.id,
        thread=task["thread_id"],
        task=task["id"],
    )
    if item is not None:
        require(visible_receipt(db, actor, item), "无法查看该业务回执。")
    return item


def trace_summary(db, actor, target):
    from ops.business import get_trace

    trace = get_trace(db, actor, target)
    settlement = trace["settlement"]
    parts = [f"设备 {trace['equipment']['id']}，关联维修 {len(trace['rounds'])} 轮。"]
    additional = [q for q in trace["quotes"] if q["status"] == "rejected"]
    if additional:
        parts.append("已驳回报价：" + "、".join(f"{q['id']}（¥{q['amount']}）" for q in additional) + "。")
    if settlement:
        delta = settlement["amount"] - trace["cost_item"]["amount"]
        parts.append(f"结算单 {settlement['id']}，财务确认金额 ¥{settlement['amount']}。")
        if delta:
            direction = "高" if delta > 0 else "低"
            parts.append(f"结算金额比费用项金额{direction} ¥{abs(delta):,.2f}。")
        else:
            parts.append("结算金额与费用项金额一致，差额 ¥0.00。")
    else:
        parts.append("尚无结算记录，暂时无法核对结算差额。")
    parts.append(f"关联 {len(trace['agent_receipts'])} 条 AI 执行回执。")
    return "".join(parts)


def run_tool(db, actor, task, metric):
    """Return (verified response text, receipt_id). Mutations never report success in plain text."""
    action, target = task["action"], task["target"]
    require(action in AGENT_TOOLS[task["agent"]], "当前 Agent 未获准调用此工具。")
    actor = actor_by_id(db, actor.id)
    previous = stored_receipt(db, actor, task)
    if previous is not None:
        return receipt_note(db, actor, action, previous), previous["id"]
    record = object_record(db, actor, target)
    kind = entity_kind(target)
    if action.startswith(("get_", "analyze_")):
        description = describe(record, kind)
        if kind == "CI":
            description += trace_summary(db, actor, target)
        if action.startswith("analyze_"):
            description += advisory(record, kind, metric)
        return description, None

    params = decoded(task["params_json"])
    if "version" in record and "version" not in params:
        # Freeze the first intended target version before any side effect.
        params["version"] = record["version"]
        execute(
            db,
            "UPDATE chat_subtasks SET params_json=:params WHERE id=:id",
            params=json.dumps(params, ensure_ascii=False),
            id=task["id"],
        )
        db.commit()
    key_material = [
        actor.id,
        task["batch_id"],
        task["position"],
        action,
        target,
        task["target_version"],
        params.get("version"),
    ]
    key = "agent-" + hashlib.sha256(json.dumps(key_material, separators=(",", ":")).encode()).hexdigest()
    result = run_command(
        db,
        actor,
        action,
        target,
        params,
        key=key,
        agent=True,
        thread_id=task["thread_id"],
        subtask_id=task["id"],
    )
    # Test-only process crash AFTER the business transaction but BEFORE writing the bot result.
    if os.getenv("OPS_CHAT_FAILPOINT") == "after_receipt_commit":
        os._exit(86)
    return receipt_note(db, actor, action, result), result["id"]


def receipt_note(db, actor, action, receipt):
    if action != "report":
        return ""
    from ops.knowledge_data import local_stamp

    order = order_record(db, actor, receipt["object_id"])
    priority = "紧急" if order["priority"] == "urgent" else "普通"
    return f"工单 {order['id']} · {priority}。处理截止（北京时间）{local_stamp(order['due_at'])}。"
