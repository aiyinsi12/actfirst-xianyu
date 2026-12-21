"""Read repeat-fault devices, actual repair rounds and open follow-up orders."""

import re
from datetime import datetime

from ops import business, dispatch_workflow
from ops.chat_plan import entities, entity_kind
from ops.core import now_business, one, require, rows
from ops.dispatch_center import BOARD_ROLES, repeat_queue_source, repeat_window
from ops.knowledge_data import STATUS, local_stamp
from ops.query_language import Clarify


REPEATED_FAULT = re.compile(
    r"(?:反复|反覆|重复|频繁|多次|一再|老是).{0,8}(?:故障|报障|报修|维修|损坏|出问题|坏)"
    r"|(?:故障|报障|报修|维修).{0,8}(?:反复|重复|频繁|多次)|repeat(?:ed)? (?:fault|repair|breakdown)|recurring (?:fault|breakdown)",
    re.I,
)
BACKLOG = re.compile(
    r"积压|未结(?!算)|没有关单|没关单|未关|待办|待派工|待处理|没处理完|没修完|未(?:修好|处理完|完成|完工)"
    r"|在办|处理中|(?:open|pending|unfinished|unresolved) (?:orders?|tickets?|repairs?)|backlog",
    re.I,
)
REPAIR_HISTORY = re.compile(
    r"(?:上次|最后一次|最近一次).{0,15}(?:修|完工|维修|完结|处理)|维修记录|报修历史|维修历史|修过|报修记录"
    r"|(?:last|latest) (?:fix|repair|completion)|repair history",
    re.I,
)
DISPATCH_ADVICE = re.compile(
    r"(?:生成|提出|起草|草拟|写(?:一)?份|拟(?:一)?份|出(?:一)?份|准备|给出|给我|给个|提供|推荐|整理|列出|提个|附上?).{0,14}(?:派工|派单|派发|指派|调度)(?:的|处理)?(?:建议|方案|草稿|预览)"
    r"|建议.{0,6}(?:怎么|如何|怎样).{0,4}派[工单]"
    r"|(?:draft|generate|provide|prepare) (?:a |some )?dispatch (?:suggestions?|recommendations?|preview)|recommend (?:a )?dispatch",
    re.I,
)
NO_DISPATCH_ADVICE = re.compile(
    r"(?:不要|不用|无需|暂不|先不|不需要|别).{0,12}(?:派工|派单|派发|指派|调度|建议)"
    r"|(?:过往|之前|上次|已有|旧的|历史|此前|以前).{0,10}(?:派工|派单|派发|指派|调度)(?:的|处理)?(?:建议|方案|草稿|预览)"
    r"|(?:without|do not|don't|no) (?:drafting |generating )?dispatch",
    re.I,
)
SUBJECT = {
    "EQ": (
        "equipment",
        "设备",
        re.compile(
            r"[这那](?:一)?台(?:设备|机器)?|[这那该同]设备|\b(?:this|that) (?:device|asset|equipment)\b",
            re.I,
        ),
    ),
    "WO": (
        "orders",
        "工单",
        re.compile(
            r"[这那](?:一)?张(?:工单|维修单)|[这那该同](?:张单|个工单|工单)|\b(?:this|that) (?:work order|ticket)\b",
            re.I,
        ),
    ),
    "ST": (
        "stores",
        "门店",
        re.compile(
            r"[这那](?:一)?家(?:门店|店)?|该(?:门店|店)|\b(?:this|that) (?:store|branch)\b",
            re.I,
        ),
    ),
}
EQUIPMENT_WORD = re.compile(r"设备|机器|资产|device|equipment|asset", re.I)
ORDER_STATUS = re.compile(
    r"状态|进度|详情|情况|还在处理|修好[了没]|status|progress|details", re.I
)
SCENARIO = "repeat_fault"
CHOICE_INTENT = "repeat_fault_choice"


def previous_targets(previous, kind):
    key = SUBJECT[kind][0]
    spec = previous.get("spec", {})
    for field in (
        "target",
        {"EQ": "equipment_id", "WO": "order_id", "ST": "store_id"}[kind],
    ):
        if (fixed := spec.get(field)) and entity_kind(fixed) == kind:
            return [fixed]
    typed = previous.get("typed_refs", {})
    if key in typed:
        return typed[key]
    view = previous.get("view") or previous.get("knowledge", {}).get("view", {})
    records = view.get("choices") or view.get("all_items") or view.get("items") or []
    return [
        row["id"] for row in records if row.get("id") and entity_kind(row["id"]) == kind
    ]


def target_for(db, actor, previous, kind, codes, choice):
    label = SUBJECT[kind][1]
    targets = codes or previous_targets(previous, kind)
    visible = business.visible_reference_ids(db, actor, kind, targets)
    if codes and len(visible) != len(set(codes)):
        raise Clarify(f"当前授权范围内找不到指定{label}，请核对编号。", choice)
    if len(visible) == 1:
        return next(iter(visible))
    if visible:
        sample = "、".join(sorted(visible)[:8])
        total = f"等 {len(visible)} 个" if len(visible) > 8 else ""
        when = "本轮" if codes else "上一轮"
        raise Clarify(
            f"{when}涉及多个{label}（{sample}{total}），请指定一个{label}编号。", choice
        )
    raise Clarify(f"请指定要查询的{label}编号。", choice)


def validate_window(question):
    if dispatch_workflow.OTHER_WINDOW.search(question) or any(
        dispatch_workflow.threshold_value(value) != 30
        or unit.lower() not in {"天", "日", "day", "days"}
        for value, unit in dispatch_workflow.WINDOW.findall(question)
    ):
        raise Clarify("重复故障队列按最近 30 个北京时间自然日统计。请按这段时间查询。")


def draft(db, actor, batch, previous, metric):
    del metric
    from ops.conversation_plan import new_plan, new_step

    question = batch["user_text"]
    previous = previous or {}
    prior_spec = previous.get("spec", {})
    codes = list(
        dict.fromkeys(
            code.upper() for code in entities(question) if entity_kind(code) in SUBJECT
        )
    )
    kinds = {entity_kind(code) for code in codes}
    relative = [
        kind for kind, (_, _, pattern) in SUBJECT.items() if pattern.search(question)
    ]
    subject = relative[0] if len(relative) == 1 else None
    cohort = bool(
        REPEATED_FAULT.search(question)
        and (
            EQUIPMENT_WORD.search(question)
            or "EQ" in kinds
            or not dispatch_workflow.STORE.search(question)
        )
    )
    backlog = bool(BACKLOG.search(question))
    history = bool(REPAIR_HISTORY.search(question))
    advice = bool(
        DISPATCH_ADVICE.search(question) and not NO_DISPATCH_ADVICE.search(question)
    )
    old_repeat = previous.get("scenario") == SCENARIO
    order_status = subject == "WO" and ORDER_STATUS.search(question)
    typed_followup = (
        relative
        and (subject != "ST" or old_repeat)
        and (backlog or history or advice or order_status)
    )
    selected = re.sub(r"^(?:选择|选)\s*", "", question.strip("？?。！! ")).upper()
    resume = prior_spec.get("intent") == CHOICE_INTENT and codes == [selected]
    if not (cohort or typed_followup or resume or "EQ" in kinds and backlog):
        return None
    if actor.role not in BOARD_ROLES:
        if cohort:
            raise Clarify("当前岗位无权查看重复故障值班队列。", keep_previous=False)
        return None

    if (
        len(kinds) > 1
        or len(relative) > 1
        or subject
        and kinds
        and subject not in kinds
    ):
        raise Clarify("请提供一个设备、门店或工单编号，以便确定本轮查询范围。")
    kind = next(iter(kinds), subject)
    if resume:
        focus = prior_spec["focus"]
        if kind != prior_spec["target_kind"]:
            label = SUBJECT[prior_spec["target_kind"]][1]
            raise Clarify(f"请回复{label}编号继续查询。", prior_spec)
        advice = prior_spec["suggestions"]
    else:
        if cohort or old_repeat:
            validate_window(question)
        if kind == "WO":
            focus = "order"
        elif cohort or history and (backlog or advice):
            focus = "cohort"
        else:
            focus = "completion" if history else "backlog"
    choice = {
        "intent": CHOICE_INTENT,
        "target_kind": kind,
        "focus": focus,
        "suggestions": advice,
    }
    target = target_for(db, actor, previous, kind, codes, choice) if kind else None

    if focus == "order":
        steps = [new_step("repeat_order", "核对指定工单", "repair")]
    else:
        steps = [new_step("repeat_counts", "按设备统计近 30 天报修", "analytics")]
        if focus in {"cohort", "completion"}:
            steps.append(
                new_step(
                    "repeat_completion",
                    "核对每台设备最后一次实际完工",
                    "repair",
                    depends=["1"],
                )
            )
        if focus in {"cohort", "backlog"}:
            steps.append(
                new_step(
                    "repeat_backlog", "核对当前未结工单", "dispatch", depends=["1"]
                )
            )
    if advice:
        steps.append(
            new_step(
                "repeat_suggestions",
                "生成派工建议",
                "dispatch",
                depends=[str(len(steps))],
            )
        )

    plan = new_plan(batch, steps)
    plan.update(
        workflow="repair_dispatch",
        scenario=SCENARIO,
        skill_version=1,
        version=1,
        selected_candidate_ids=[],
        as_of=now_business(db).isoformat(),
        typed_refs={key: [] for key, _, _ in SUBJECT.values()},
    )
    if target:
        plan["repeat_target"] = target
        steps[0]["spec"] = {"intent": SCENARIO, "target": target}
    return plan


def keep_refs(plan, **refs):
    for kind, ids in refs.items():
        saved = plan["typed_refs"][kind]
        plan["typed_refs"][kind] = sorted(set(saved).union(ids))


def order_sources(records):
    return [
        {"id": row["id"], "kind": "orders", "label": f"{row['id']} · {row['title']}"}
        for row in records
    ]


def counts(db, actor, plan, item):
    at = datetime.fromisoformat(plan["as_of"])
    target = plan.get("repeat_target")
    kind = entity_kind(target) if target else None
    minimum = 1 if kind == "EQ" else 2
    source, params, sorting = repeat_queue_source(actor.region_id, at, minimum=minimum)
    field = {"EQ": "equipment_id", "ST": "store_id"}.get(kind)
    where = f" WHERE {field}=:target" if field else ""
    if field:
        params["target"] = target
    history = rows(
        db, f"SELECT * FROM ({source}) cohort{where} ORDER BY {sorting}", **params
    )
    devices = {}
    for order in history:
        devices.setdefault(
            order["equipment_id"],
            dict(
                id=order["equipment_id"],
                name=order["equipment_name"],
                store_id=order["store_id"],
                store_name=order["store_name"],
                count=order["order_count"],
            ),
        )
    if kind == "EQ" and not history:
        equipment = business.get_equipment(db, actor, target)
        devices[target] = {
            "id": target,
            "name": equipment["name"],
            "store_id": equipment["store_id"],
            "store_name": equipment["store_name"],
            "count": 0,
        }
    item["devices"] = list(devices.values())
    stores = {device["store_id"] for device in devices.values()}
    if kind == "ST":
        stores.add(target)
    order_ids = [order["id"] for order in history]
    keep_refs(plan, equipment=devices, stores=stores, orders=order_ids)
    item["basis"] = [
        f"按工单创建时间统计 {local_stamp(repeat_window(at))} 至 {local_stamp(at)}，含起止时刻，均为北京时间。",
        "按设备统计不重复的工单，排除取消单。重复故障队列要求同一设备至少报修 2 次。",
    ]
    heading = (
        f"{target} 近 30 个自然日报修 {devices[target]['count']} 次。"
        if kind == "EQ"
        else f"近 30 个自然日共有 {len(devices)} 台设备重复报修，涉及 {len(history)} 张工单。"
    )
    return dispatch_workflow.display(
        item,
        item["devices"],
        "equipment",
        heading,
        lambda row: f"{row['name']}（{row['id']}）· {row['store_name']} · 报修 {row['count']} 次",
        references=[*sorted(stores), *order_ids],
        sources=order_sources(history),
    )


def device_order_rows(db, actor, devices, at, *, completed=False):
    if not devices:
        return []
    scope, params = business.order_scope(db, actor)
    records = []
    for start in range(0, len(devices), 400):
        bindings = {
            f"eq{i}": device["id"]
            for i, device in enumerate(devices[start : start + 400])
        }
        placeholders = ",".join(f":{key}" for key in bindings)
        where = f"{scope} AND w.equipment_id IN ({placeholders}) AND w.created_at<=:at"
        if completed:
            sql = f"""SELECT * FROM (
                SELECT w.id,w.title,w.equipment_id,r.round_no,r.completed_at,r.work_note,
                ROW_NUMBER() OVER (
                    PARTITION BY w.equipment_id
                    ORDER BY r.completed_at DESC,r.round_no DESC,w.id
                ) AS latest
                FROM work_orders w JOIN repair_rounds r ON r.order_id=w.id
                WHERE {where} AND w.status<>'cancelled' AND r.completed_at<=:at
            ) completed WHERE latest=1"""
        else:
            sql = f"""SELECT w.id,w.title,w.status,w.equipment_id FROM work_orders w
                WHERE {where} AND w.status NOT IN ('closed','cancelled')
                ORDER BY w.equipment_id,w.created_at DESC,w.id"""
        records.extend(rows(db, sql, **params, **bindings, at=at))
    return records


def round_label(order):
    if not order or not order["completed_at"]:
        return "无实际完工记录"
    note = order["work_note"] or "未填写维修说明"
    return f"{order['id']} · 第 {order['round_no']} 轮 · {local_stamp(order['completed_at'])} 完工 · {note}"


def completion(db, actor, plan, item, parent):
    devices = parent["devices"]
    records = device_order_rows(
        db, actor, devices, datetime.fromisoformat(plan["as_of"]), completed=True
    )
    latest = {row["equipment_id"]: row for row in records}
    order_ids = [row["id"] for row in records]
    keep_refs(plan, orders=order_ids)
    item["basis"] = [
        "以实际完工时间为准，读取截至本次查询时刻的维修轮次，包含统计窗口前的记录。"
    ]
    return dispatch_workflow.display(
        item,
        devices,
        "equipment",
        f"{len(devices)} 台设备中，{len(records)} 台有实际完工记录。",
        lambda row: f"{row['name']}（{row['id']}）· {round_label(latest.get(row['id']))}",
        references=order_ids,
        sources=order_sources(records),
    )


def backlog(db, actor, plan, item, parent):
    devices = parent["devices"]
    records = device_order_rows(
        db, actor, devices, datetime.fromisoformat(plan["as_of"])
    )
    item["order_ids"] = [row["id"] for row in records]
    keep_refs(plan, orders=item["order_ids"])
    item["basis"] = ["排除已关单和已取消的工单，包含统计窗口开始前仍未关单的工单。"]
    by_device = {row["equipment_id"] for row in records}
    empty_devices = [row["id"] for row in devices if row["id"] not in by_device]
    if empty_devices:
        sample = "、".join(empty_devices[:8])
        rest = f"等 {len(empty_devices)} 台设备" if len(empty_devices) > 8 else ""
        item["basis"].append(f"{sample}{rest}当前无未结工单。")
    return dispatch_workflow.display(
        item,
        records,
        "orders",
        f"{len(devices)} 台设备当前有 {len(records)} 张未结工单。",
        lambda row: f"{row['equipment_id']} · {row['id']} · {row['title']} · {STATUS.get(row['status'], row['status'])}",
        references=[row["id"] for row in devices],
        sources=order_sources(records),
    )


def order(db, actor, plan, item):
    scope, params = business.order_scope(db, actor)
    target = plan["repeat_target"]
    record = one(
        db,
        f"""SELECT w.id,w.title,w.status,w.store_id,w.equipment_id,r.completed_at,r.round_no,r.work_note
        FROM work_orders w LEFT JOIN repair_rounds r ON r.order_id=w.id AND r.round_no=(
            SELECT earlier.round_no FROM repair_rounds earlier WHERE earlier.order_id=w.id AND earlier.completed_at<=:at
            ORDER BY earlier.completed_at DESC,earlier.round_no DESC LIMIT 1
        ) WHERE {scope} AND w.id=:target AND w.created_at<=:at""",
        **params,
        target=target,
        at=datetime.fromisoformat(plan["as_of"]),
    )
    if not record:
        item["order_ids"] = []
        return dispatch_workflow.display(
            item, [], "orders", "当前没有可见的指定工单。", lambda row: row["title"]
        )
    keep_refs(
        plan,
        stores=[record["store_id"]],
        equipment=[record["equipment_id"]],
        orders=[record["id"]],
    )
    item["order_ids"] = (
        [target] if record["status"] not in {"closed", "cancelled"} else []
    )
    heading = "该工单仍未办结。" if item["order_ids"] else "该工单无未结待办。"
    return dispatch_workflow.display(
        item,
        [record],
        "orders",
        heading,
        lambda row: f"{row['id']} · {row['title']} · {STATUS.get(row['status'], row['status'])} · {round_label(row)}",
        references=[record["store_id"], record["equipment_id"]],
        sources=order_sources([record]),
    )


def perform_read(db, actor, plan, item, parents):
    require(actor.role in BOARD_ROLES, "当前岗位无权查看重复故障值班队列。")
    kind = item["kind"]
    if kind == "repeat_counts":
        return counts(db, actor, plan, item)
    if kind == "repeat_completion":
        return completion(db, actor, plan, item, parents[0])
    if kind == "repeat_backlog":
        return backlog(db, actor, plan, item, parents[0])
    if kind == "repeat_order":
        return order(db, actor, plan, item)
    return dispatch_workflow.scoped_dispatch_suggestions(
        db, actor, plan, item, parents[0]["order_ids"]
    )
