"""Read scoped field records and hand off to the existing human forms."""

import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder

from ops import business, dispatch_plan_control, maintenance
from ops.business_common import check_version, decimal_value, order_record
from ops.chat_tools import decoded
from ops.core import Actor, current_actor, get_db, one, require
from ops.query_language import Clarify, ORDINAL, number

router = APIRouter(prefix="/api/field-handoff")
SCENARIO = "field_handoff"
KINDS = {"IN": "inspections", "MT": "maintenance", "WO": "orders"}
AGENTS = {"inspections": "inspection", "maintenance": "maintenance", "orders": "repair"}
LABELS = {
    "inspect": "填写巡检表单",
    "recheck": "填写复查表单",
    "submit_maintenance": "提交维保记录",
    "repair_maintenance": "转维修工单",
}
IDS = re.compile(
    r"(?<![a-z0-9_-])(?:IN|MT|WO)-[a-z0-9]+(?:[-_][a-z0-9]+)*(?![a-z0-9_-])", re.I
)
RELATIVE = re.compile(
    r"这张|这项|这条|这单|这次|这份|该(?:单|巡检|维保|工单|任务)|刚才|上一单|上(?:面|一条)|原单|原任务"
)
NAMED_REFERENCE = re.compile(
    r"(?:这|那|该|刚才的|上面的|上一)(?:张|项|条|个|份)?\s*"
    r"((?:维修|报修)?工单|维修单|报修单|巡检(?:单|任务)?|(?:维保|保养)(?:任务|单)?)"
)
SUBMIT = re.compile(r"提交|录入|补录|登记|记录|填写|填报|填一下|回填")
RECHECK = re.compile(r"复查|复核|复检")
TRANSFER = re.compile(
    r"(?:转(?:成|为|出)?|生成|创建|新建|开|关联|发起)[^，。；;\n]{0,10}(?:报修|维修单|工单)|转(?:修|报修|单)"
)
DISPATCH = re.compile(
    r"(?:给|出|生成|拟|提供|看看|看|制定|准备)[^，。；;\n]{0,12}(?:派工|派单|调度)(?:建议|方案|预览)|(?:派工|派单|调度)(?:建议|方案|预览)"
)
HYPOTHETICAL = re.compile(
    r"不要|不用|别(?:录入|提交|复查|转|派)|暂不|如果|假如|假设|教学|教程|如何|怎么(?:提交|填写|转|复查|派)"
)
READ_ONLY = re.compile(r"^(?:(?:帮我|请|再|先)\s*)*(?:查|看|打开|查看|核对|查询)")
COMPOUND = re.compile(
    r"(?:再|并|然后|同时|分别|以及|另)[ \t]*(?:查|看|查询|比较|分析)[^，。；;\n]*(?:WO-|IN-|MT-|EQ\d|费用|结算|资产|统计|排行)",
    re.I,
)
READING = re.compile(
    r"(?:现场实测(?:读数|温度)?|实测(?:读数|温度)?|复查(?:值|读数|温度)?|读数|温度|测得)(?:\s*(?:为|是|[:：=]))?\s*([+-]?\d+(?:\.\d+)?)(?![\d.])"
)
CLAUSES = re.compile(r"[，,。；;\n]+")
NOTE = re.compile(
    r"^(?:现场说明|现场记录|现场情况|说明|备注|异常描述|异常情况|现象)\s*[:：]?\s*(.+)$"
)
CONTROL_CLAUSE = re.compile(
    r"^(?:请|麻烦|帮我|然后|再|并|把|将|转|生成|要求|以及|已上传|选择|附件|现场照|签字|现场读数|现场实测|读数|温度|实测|测得|复查)"
)
STATUS = {
    "due": "待提交",
    "passed": "合格",
    "resolved": "复查通过",
    "normal": "已保养",
    "abnormal": "发现异常",
    "open": "待派工",
    "dispatched": "已派工",
    "in_progress": "维修中",
    "sourcing": "询价中",
    "awaiting_acceptance": "待验收",
    "rework": "返修中",
    "closed": "已关单",
    "cancelled": "已取消",
}
REVIEWS = {
    "pending": "待复查",
    "passed": "复查通过",
    "failed": "上次复查仍超限",
    "unrecorded": "未记录现场复核",
}


def kind_for(code):
    return KINDS.get(code.upper().split("-", 1)[0])


def prefill(text, action):
    initial = {}
    if action in {"inspect", "recheck"}:
        readings = set(READING.findall(text))
        if len(readings) == 1:
            try:
                initial["reading"] = str(
                    decimal_value(next(iter(readings)), "现场读数")
                )
            except HTTPException:
                pass
    elif action == "submit_maintenance":
        clean = re.sub(r"(?:未|没有)发现异常|无异常", "结果正常", text)
        abnormal = bool(
            re.search(
                r"结果(?:为|是|[:：])?\s*异常|发现异常|保养异常|(?:维保|保养)[^，；。\n]{0,28}[，,：:]\s*异常",
                clean,
            )
        )
        normal = bool(
            re.search(
                r"结果(?:为|是|[:：])?\s*正常|保养正常|(?:维保|保养)[^，；。\n]{0,28}[，,：:]\s*正常",
                clean,
            )
        )
        if normal != abnormal:
            initial["outcome"] = "normal" if normal else "abnormal"
    else:
        return initial
    clauses = CLAUSES.split(text)
    notes = [
        match[1].strip() for clause in clauses if (match := NOTE.match(clause.strip()))
    ]
    if not notes:
        notes = [
            clause.strip()
            for clause in clauses[1:]
            if not CONTROL_CLAUSE.match(clause.strip())
            and not IDS.search(clause)
            and not re.fullmatch(
                r"(?:结果[：:]?\s*)?(?:已保养|发现异常|异常|正常|未发现异常|无异常)[！! ]*",
                clause.strip(),
            )
            and clause.strip()
        ]
    note = "，".join(notes)
    if 0 < len(note) <= 1000:
        initial["note"] = note
    return initial


def hinted_kind(text):
    if re.search(r"维保|保养", text):
        return "maintenance"
    if re.search(r"巡检|巡查|初检", text):
        return "inspections"
    if re.search(r"工单|报修单|维修单", text):
        return "orders"
    return None


def previous_keys(previous, kind):
    plan = previous.get("plan") or {}
    typed = plan.get("typed_refs") or previous.get("typed_refs") or {}
    knowledge = previous.get("knowledge") or previous
    spec = knowledge.get("spec") or {}
    ids = []
    if not kind and plan.get("anchor"):
        return [plan["anchor"]]
    if kind:
        ids.extend(typed.get(kind) or ())
    else:
        ids.extend(code for name in AGENTS for code in typed.get(name, ()))
    if selected := spec.get("target"):
        if kind_for(selected) and (not kind or kind_for(selected) == kind):
            return [selected]
    if not ids:
        ids.extend(
            row["id"]
            for row in (knowledge.get("view") or {}).get("items", ())
            if row.get("id")
            and kind_for(row["id"])
            and (not kind or kind_for(row["id"]) == kind)
        )
    return list(dict.fromkeys(ids))


def draft(db, actor, batch, previous, metric):
    del db, metric
    from ops.conversation_plan import new_plan, new_step

    previous = previous or {}
    text = batch["user_text"]
    prior = previous.get("spec") or {}
    corrected = IDS.fullmatch(text.strip(" 。！!"))
    corrected_code = None
    if corrected and prior.get("intent") == "field_clarification":
        corrected_code = corrected[0].upper()
        if prior.get("field_kind") and kind_for(corrected_code) != prior["field_kind"]:
            raise Clarify(prior["clarification"], prior)
        text = prior["field_question"]
    if COMPOUND.search(text) or re.search(
        r"发布|新建.*(?:模板|计划)|创建.*(?:模板|计划)", text
    ):
        return None
    exact = (
        [corrected_code]
        if corrected_code
        else list(dict.fromkeys(code.upper() for code in IDS.findall(text)))
    )
    ordinal = ORDINAL.search(text)
    named_reference = NAMED_REFERENCE.search(text)
    hint = hinted_kind(named_reference[1] if named_reference else text)
    relative = named_reference or RELATIVE.search(text) or ordinal
    if (
        not exact
        and not relative
        and (HYPOTHETICAL.search(text) or re.search(r"怎么|如何|流程|步骤", text))
    ):
        return None
    is_transfer = bool(TRANSFER.search(text))
    is_recheck = bool(RECHECK.search(text))
    is_submit = bool(SUBMIT.search(text))
    is_dispatch = bool(DISPATCH.search(text)) and not HYPOTHETICAL.search(text)
    explicit_kind = kind_for(exact[0]) if len(exact) == 1 else None
    source_read = bool(
        re.search(
            r"来源|来自|转自|原单|原始(?:巡检|维保|保养|证据)|哪(?:个|张|项)(?:巡检|维保)|初检|复核|关联维修|关联工单|维修状态|维修进度|完工|修好|关单|现场(?:照|证据|记录)",
            text,
        )
    )
    # Leave broader analytics, repair workflows and compound reads in their existing routes.
    if hint == "orders" and not (source_read or is_dispatch):
        return None
    field_request = (
        relative
        or hint in {"inspections", "maintenance"}
        and (is_submit or is_recheck or is_transfer)
    )
    if not (
        explicit_kind in {"inspections", "maintenance"}
        or field_request
        or source_read
        or is_dispatch
        and explicit_kind == "orders"
    ):
        return None
    if not (exact or relative or hint and (is_submit or is_recheck or is_transfer)):
        return None
    if (
        exact
        and len(exact) > 1
        and not (is_submit or is_recheck or is_transfer or is_dispatch)
    ):
        return None
    if exact and len(exact) > 1:
        source_ids = (
            [code for code in exact if kind_for(code) == hint] if hint else exact
        )
    else:
        source_ids = exact
    if not source_ids:
        # For "这张单的关联工单", the relative target is the original field task.
        anchor_kind = (
            hint if named_reference or hint != "orders" or not source_read else None
        )
        items = previous_keys(previous, anchor_kind)
        if ordinal:
            index = number(ordinal[1]) - 1
            items = items[index : index + 1] if index >= 0 else []
        if not items and not (
            is_submit or is_recheck or is_transfer or is_dispatch or source_read
        ):
            return None
        source_ids = items
    if len(source_ids) != 1:
        clarification = {
            "inspections": "请提供要办理或查看的巡检单号 IN-…。",
            "maintenance": "请提供要办理或查看的维保任务号 MT-…。",
            "orders": "请提供要查看的工单号 WO-…。",
        }.get(
            hint, "请指定要办理或查看的巡检单号 IN-…、维保任务号 MT-… 或工单号 WO-…。"
        )
        raise Clarify(
            clarification,
            {
                "intent": "field_clarification",
                "field_kind": hint,
                "field_question": IDS.sub("", text),
                "clarification": clarification,
            },
        )
    target = source_ids[0]
    kind = kind_for(target)
    if kind == "orders" and not (source_read or is_dispatch):
        return None
    if HYPOTHETICAL.search(text) or READ_ONLY.search(text):
        action = None
    elif kind == "inspections" and is_recheck:
        action = "recheck"
    elif kind == "inspections" and (is_submit or is_transfer):
        action = "inspect"
    elif kind == "maintenance" and (is_submit or is_transfer):
        action = "submit_maintenance" if is_submit else "repair_maintenance"
    else:
        action = None
    first = new_step(
        "field_record",
        "核对现场记录" if kind != "orders" else "核对维修和来源",
        AGENTS[kind],
    )
    first.update(
        target=target, field_action=action, field_initial=prefill(text, action)
    )
    plan = new_plan(batch, [first])
    plan.update(scenario=SCENARIO, typed_refs={}, anchor=target)
    if (
        is_dispatch
        and actor.role in dispatch_plan_control.DISPATCH_ROLES
        and dispatch_plan_control.mode() != "off"
    ):
        plan["steps"].append(
            new_step(
                "field_dispatch", "生成关联工单派工建议", "dispatch", depends=["1"]
            )
            | {"id": "2"}
        )
        plan.update(
            workflow=dispatch_plan_control.WORKFLOW,
            version=1,
            selected_candidate_ids=[],
            candidates=[],
        )
    return plan


def record_for(db, actor, kind, code):
    return {
        "inspections": lambda: business.get_inspection(db, actor, code),
        "maintenance": lambda: maintenance.task_detail(code, actor, db),
        "orders": lambda: business.get_work_order(db, actor, code),
    }[kind]()


def evidence(kind, record):
    return {"id": record["id"], "kind": kind, "label": record["title"]}


def pinned(plan, kind, ids):
    refs = plan["typed_refs"].setdefault(kind, [])
    for code in ids:
        if code and code not in refs:
            refs.append(code)


def perform_read(db, actor, plan, item, parents, *, frozen_handoff=None):
    if item["kind"] == "field_dispatch":
        from ops.dispatch_workflow import scoped_dispatch_suggestions

        ids = parents[0].get("field_order_ids", [])
        return scoped_dispatch_suggestions(db, actor, plan, item, ids)

    target = item["target"]
    kind = kind_for(target)
    try:
        record = record_for(db, actor, kind, target)
    except HTTPException as err:
        if err.status_code not in {403, 404}:
            raise
        raise HTTPException(404, "当前授权范围内找不到指定记录，请核对编号。") from err
    items = [evidence(kind, record)]
    refs = [target]
    pinned(plan, kind, refs)
    order_id = record.get("order_id") if kind != "orders" else None
    order_ids = [target] if kind == "orders" else []
    if order_id:
        linked = order_record(db, actor, order_id)
        order_ids.append(order_id)
        refs.append(order_id)
        pinned(plan, "orders", [order_id])
        items.append(evidence("orders", linked))
    for source in record.get("field_sources", ()):
        refs.append(source["id"])
        pinned(plan, source["kind"], [source["id"]])
        items.append(evidence(source["kind"], source))
    for key, name in (("equipment_id", "equipment"), ("store_id", "stores")):
        pinned(plan, name, [record.get(key)])

    state = STATUS.get(record["status"], record["status"])
    lines = [f"{record['title']}（{target}） · {state}"]
    if kind == "inspections":
        if record.get("reading") is not None:
            lines.append(
                f"初检读数 {record['reading']}，上限 {record['limit_value']}。"
            )
        if record.get("recheck_value") is not None:
            lines.append(f"最近复查读数 {record['recheck_value']}。")
    if order_id:
        lines.append(
            f"关联维修工单 {order_id} · {STATUS.get(linked['status'], linked['status'])}。"
        )
    elif kind != "orders":
        lines.append("当前未关联维修工单。")
    elif record["field_sources"]:
        lines.append(f"找到 {len(record['field_sources'])} 条可查看的现场来源记录。")
    else:
        lines.append("当前没有可查看的现场来源记录。")
    if review := REVIEWS.get(record.get("review_status")):
        lines.append(f"现场复核 · {review}。")
    if record.get("note"):
        lines.append(f"现场说明：{record['note']}")
    action = item["field_action"]
    if (
        order_id
        and action in {"inspect", "repair_maintenance"}
        and frozen_handoff != {}
    ):
        item["handoffs"] = [
            {
                "action": "open_detail",
                "kind": "orders",
                "id": order_id,
                "label": f"查看关联工单 {order_id}",
            }
        ]
    elif action in record.get("allowed_actions", ()):
        if frozen_handoff is None:
            item["handoffs"] = [
                {
                    "action": action,
                    "kind": kind,
                    "id": target,
                    "version": record["version"],
                    "label": LABELS[action],
                }
            ]
        elif (
            frozen_handoff.get("action") == action
            and frozen_handoff.get("version") == record["version"]
        ):
            item["handoffs"] = [frozen_handoff]
        if item.get("handoffs"):
            lines.append("打开表单核对信息并提交现场证据。")
        else:
            lines.append("在原记录中核对当前状态后办理。")
    elif action == "recheck" and order_id:
        lines.append("维修通过验收后，由有权限的现场人员填写复查。")
    elif (
        action == "repair_maintenance"
        and "submit_maintenance" in record["allowed_actions"]
    ):
        lines.append("先提交异常维保记录，再转维修工单。")
    elif action and kind == "maintenance" and record["status"] in {"due", "abnormal"}:
        lines.append("当前步骤由维保任务的指定执行人办理。")
    elif action:
        lines.append("当前角色或单据状态无法办理此步骤。")
    item.update(
        status="done",
        items=items,
        total=len(items),
        field_order_ids=order_ids,
        text="\n".join(lines),
    )
    return refs


def refresh_step(db, actor, saved, public_step):
    """Refresh reader-facing status while leaving the original form grant and version intact."""
    if saved["kind"] != "field_record" or saved["status"] != "done":
        return public_step
    frozen = next(iter(saved.get("handoffs", ())), {})
    current = {**saved, "handoffs": []}
    try:
        perform_read(db, actor, {"typed_refs": {}}, current, [], frozen_handoff=frozen)
    except HTTPException as error:
        if error.status_code not in {403, 404}:
            raise
        current.update(
            status="failed", items=[], total=0, text="当前授权范围内无法读取原记录。"
        )
    return public_step | {
        key: current[key] for key in ("status", "text", "items", "total", "handoffs")
    }


@router.get("/{batch_id}/{step_id}")
def open_form(
    batch_id: str,
    step_id: str,
    actor: Actor = Depends(current_actor),
    db=Depends(get_db),
):
    from ops.chat import scope_visible

    batch = one(
        db,
        """SELECT b.scope_json FROM chat_batches b
        JOIN chat_threads t ON t.id=b.thread_id AND t.owner_id=b.owner_id
        WHERE b.id=:id AND b.owner_id=:actor AND b.state='DONE' AND t.deleted_at IS NULL""",
        id=batch_id,
        actor=actor.id,
    )
    missing = "该办理入口已不可用，请重新查询原任务。"
    require(batch, missing, 404)
    context = decoded(batch["scope_json"])
    require(scope_visible(db, actor, context), missing, 404)
    plan = context.get("plan") or {}
    require(plan.get("scenario") == SCENARIO, missing, 404)
    item = next(
        (s for s in plan["steps"] if s["id"] == step_id and s.get("handoffs")), None
    )
    require(item, missing, 404)
    handoff = item["handoffs"][0]
    target = item["target"]
    kind = kind_for(target)
    record = record_for(db, actor, kind, target)
    action = handoff["action"]
    if record.get("order_id") and action in {
        "inspect",
        "repair_maintenance",
        "open_detail",
    }:
        order_id = record["order_id"]
        order_record(db, actor, order_id)
        return {"action": "open_detail", "kind": "orders", "id": order_id}
    require(
        action in record["allowed_actions"],
        "当前角色或单据状态已变更，请刷新后办理。",
        409,
    )
    check_version(record, handoff)
    return jsonable_encoder(
        {
            "action": action,
            "kind": kind,
            "id": target,
            "record": record,
            "initial": item["field_initial"],
        }
    )
