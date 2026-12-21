"""Durable, user-visible chat plans. Each read step checkpoints into the original chat batch."""

import json
import re
from datetime import timedelta
from time import perf_counter
from typing import Any, TypedDict

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from langgraph.graph import END, START, StateGraph
from sqlalchemy.exc import SQLAlchemyError

from ops import business, dispatch_plan_control, dispatch_workflow, field_handoff, repeat_fault_workflow
from ops.business_common import check_version, order_record
from ops.chat_plan import Task, entities, explicit_command
from ops.chat_tools import decoded, object_record
from ops.chat_trace import ACTIONS, step
from ops.core import actor_by_id, execute, now_business, one, require, rows
from ops.query_language import Clarify, GENERIC_SHOP, STORE_ORDINAL, STORE_REFERENCE, infer_intent, matched_stores, resolve_query, unmatched_store
from ops.read_intent import FAULT_WORD, FAULT_WRITE, EXTREME, ORDERING, RANK_COUNT
from ops.query_runtime import consult, last_knowledge
from ops.store_status import INTENT as STORE_STATUS


CONFIRM = re.compile(r"确认执行计划\s+([a-f0-9]{32})(?:\s+(.+?))?[。！!]?")
CHOOSE = re.compile(r"选择\s+(?:([a-f0-9]{32})\s+)?((?:ST|EQ)\d+)[。！!]?")
RANK = re.compile(
    "|".join(
        (
            EXTREME.pattern,
            ORDERING.pattern,
            RANK_COUNT.pattern,
            r"\b(?:highest|lowest)\b",
        )
    ),
    re.I,
)
WORK = re.compile(
    r"报修|报障|工单|叫师傅|上门|维修完成|完成维修|完工|repair requests?|work orders?|service calls?",
    re.I,
)
ASSET = re.compile(r"设备|资产|devices?|assets?|equipment", re.I)
OVERDUE = re.compile(r"超时|逾期|\boverdue\b|\bpast due\b", re.I)
RECENT = re.compile(
    r"修了什么|修过什么|最近.*(?:修|工单)|维修记录|维修历史|维修明细|recent.*(?:repair|fix)|(?:repair|fix).*recent|repair history",
    re.I,
)
URGE = re.compile(
    r"催(?:一下|一催|办|促|单)|\b(?:remind|urge|send (?:a |the )?reminders?)\b", re.I
)
REMINDER_CLAUSE = re.compile(r"催(?:办|一下|一催|一张|这张|那张|单|最(?:急|紧急))|(?:帮我|替我|请|都|再|别|不要|不用|暂不)催")
NO_REMINDER = re.compile(r"(?:别|不要|不用|不必|暂不|先不|取消)(?:再|先)?(?:催|发(?:出)?催办)")
CANCEL_REMINDER = re.compile(r"\s*(?:请|帮我|算了[，,]?\s*)?(?:不(?:用|要)?|别|先别|暂不|先不|取消|撤回)(?:再)?催(?:办|一下)?(?:了)?(?:[，,]\s*(?:先放着|等等|先等等|稍后再说))?[。！!\s]*")
REMINDER_FACT = re.compile(r"催办(?:过|了|记录|几次|历史|情况|权限)|催过|催了(?:吗|没|几)|怎么催|是否.{0,5}催办")
REMINDER_SPLIT = re.compile(r"[，,。；;！？?]+|(?:然后|再|并)(?=(?:把|将|帮我|挑|选|催))")
ONE_PRIORITY = re.compile(r"最急|最紧急|最先处理|优先")
ACTION_GUARD = re.compile(
    r"不要|不用|取消|别催|暂不|不催|如果|假如|假设|能否|会不会|是否|怎么|如何|为什么|谁能|能不能|可以吗|了吗|过吗"
    r"|\b(?:don't|do not|never|whether|how to|how do|what if|can i|can we)\b",
    re.I,
)
DEPENDENT = re.compile(
    r"这家|该店|那家|这间|该门店|这台|\b(?:there|(?:this|that) (?:store|branch|shop))\b",
    re.I,
)
SEPARATOR = re.compile(
    r"[？?；;。\n]+|\.(?=\s|$)|[，,]\s*(?=(?:再|然后|并|分别|同时|看看|查|帮我|请催|催一下|这家|该店|把|我确认后))|(?:然后|同时|以及|并且|再)(?=查|看|帮|催)|(?:和|与|及)(?=(?:哪家|门店)?(?:设备|资产|报修|巡检|费用).{0,6}(?:最多|最少|排名))"
    r"|(?:,\s*(?:then\s+)?|\band\s+(?:then\s+)?)(?=which\b|list\b|show\b|what\b|send\b|remind\b|urge\b)",
    re.I,
)


def new_step(kind, title, agent, *, question="", depends=()):
    return dict(
        kind=kind,
        title=title,
        agent=agent,
        question=question,
        depends_on=list(depends),
        status="pending",
        items=[],
        text="",
    )


def new_plan(batch, steps):
    for i, item in enumerate(steps, 1):
        item["id"] = str(i)
    return dict(
        id=batch["id"], state="running", steps=steps, choices=[], confirmable=False
    )


def reminder_turn(text, previous=None):
    if RANK.search(text) and re.search(r"哪一?家|哪家门店|门店排行", text):
        return None
    spec = (previous or {}).get("spec", {})
    parts = [part.strip() for part in REMINDER_SPLIT.split(text) if part.strip()]
    for i, directive in reversed(list(enumerate(parts))):
        if not i or not (REMINDER_CLAUSE.search(directive) or NO_REMINDER.search(directive)):
            continue
        read = " ".join(parts[:i])
        if spec.get("pending_reminder") and NO_REMINDER.search(directive) and STORE_ORDINAL.fullmatch(read):
            return read, "read"
        if not re.search(r"查|看|列|多少|几[单张]|哪些|有没有|进度|状态", read):
            continue
        if NO_REMINDER.search(directive):
            return read, "read"
        if REMINDER_FACT.search(directive) or re.search(r"如果|假如|能否|能不能|是否|为什么", directive):
            continue
        if not re.search(r"工单|维修单|报修|维修|没修好|没关|未结|单子|WO-|超时|逾期", read, re.I):
            continue
        return read, "top" if ONE_PRIORITY.search(directive) else "all" if re.search(r"都|全部|所有", directive) else "pick"
    if spec.get("missing") == "store" and spec.get("pending_reminder") and not NO_REMINDER.search(text):
        if re.fullmatch(r"ST\d+[。！]?", text.strip(), re.I) or STORE_ORDINAL.fullmatch(text.strip()) or STORE_REFERENCE.search(text):
            return text, spec["pending_reminder"]
    return None


def draft_reminder(db, actor, batch, previous, metric, question, mode):
    ids = [code.upper() for code in entities(question) if code.upper().startswith("WO-")]
    if ids:
        if len(ids) != 1:
            return None, ("请指定这次要跟进的工单编号。", {"intent": "clarification", "calls": []})
        order = ids[0]
        detail = Task("repair", "get_work_order", order)
        if mode == "read":
            step = new_step("detail", "查看工单 " + order, "repair")
            step.update(target=order, action=detail.action)
            return (new_plan(batch, [step]), previous, []), None
        _, plan, reply = bind_explicit_orders(db, actor, batch, [detail, Task("dispatch", "urge", order)], "")
        if not plan:
            return None, (reply.splitlines()[-1], {"intent": "clarification", "calls": []})
        return (plan, previous, []), None

    shops = business.list_stores(db, actor)
    prior = previous.get("spec", {})
    view = previous.get("view", {})
    if mode == "read":
        prior = {k: v for k, v in prior.items() if k != "pending_reminder"}
    try:
        if infer_intent(question)[0] is None and not prior.get("intent"):
            question += " 工单"
        spec = resolve_query(question, prior, view.get("items", []), shops, lambda: [], metric, comparison=None)
    except Clarify as exc:
        saved = dict(exc.spec or {})
        if mode != "read" and saved.get("store_candidates"):
            saved["pending_reminder"] = mode
        return None, (str(exc), {"intent": "clarification", "knowledge": {"spec": saved}, "calls": []})
    if not spec or spec["intent"] != "orders":
        return None, ("请说明要查的是哪家门店的工单，或者直接给我工单编号。", {"intent": "clarification", "calls": []})
    spec.pop("pending_reminder", None)
    spec["concise"] = True
    if mode == "top" and not spec.get("completed_only") and spec.get("status") != "closed":
        spec["sort"] = "priority"
    read = new_step("query", "查询符合条件的工单", "repair", question=question)
    read["query_spec"] = spec
    steps = [read]
    if mode != "read":
        confirm = new_step("confirm", "核对并催办选中的工单", "dispatch", depends=["1"])
        confirm["reminder_mode"] = mode
        steps.append(confirm)
    return (new_plan(batch, steps), previous, []), None


def reminder_candidates(db, actor, parent, mode):
    ids = list(dict.fromkeys(
        row["id"] for row in parent.get("all_items", parent["items"]) if row["kind"] == "orders"
    ))
    if mode == "top":
        ids = ids[:1]
    elif mode == "pick" and len(ids) > 1:
        return [], "查到多张工单。请告诉我这次要催哪张的编号。"
    if len(ids) > 8:
        return [], "本次符合条件的工单较多，请指定这次要催的工单编号。"
    targets, errors = [], []
    for oid in ids:
        target, error = preflight_order_task(db, actor, Task("dispatch", "urge", oid))
        if target:
            targets.append(target)
        else:
            errors.append(error)
    return targets, "\n".join(errors)


def bind_explicit_orders(db, actor, batch, tasks, reply):
    guarded = [
        t for t in tasks if t.action in {"urge", "dispatch"} and t.status == "READY"
    ]
    if not guarded:
        return tasks, None, reply
    if any(
        t not in guarded and not t.action.startswith(("get_", "analyze_"))
        for t in tasks
    ):
        return [], None, "这条消息包含不同的办理动作，请分别指定要办理的工单和操作。"
    frozen, errors, unresolved, steps = [], [], [], []
    for t in tasks:
        if t in guarded:
            row, error = preflight_order_task(db, actor, t)
            if row:
                frozen.append(row)
                continue
        else:
            try:
                object_record(db, actor, t.target)
                read = new_step("detail", ACTIONS[t.action] + " " + t.target, t.agent)
                read.update(target=t.target, action=t.action)
                steps.append(read)
                continue
            except HTTPException as exc:
                t.status = "NEEDS_CORRECTION" if exc.status_code == 404 else "BLOCKED"
                error = f"{t.target}：{exc.detail}"
        errors.append(error)
        unresolved.append(t)
        item = new_step("unresolved", ACTIONS[t.action] + " " + t.target, t.agent)
        item.update(status="failed", text=error)
        steps.append(item)
    if frozen:
        confirm = new_step("confirm", "确认办理选中的工单", "dispatch")
        confirm["frozen"] = frozen
        steps.append(confirm)
    if not any(s["status"] == "pending" for s in steps):
        return unresolved, None, "\n".join(errors)
    return unresolved, new_plan(batch, steps), "已生成计划，办理前请核对工单。"


def draft(db, actor, batch, scope_visible):
    text = batch["user_text"]
    if FAULT_WORD.search(text) and FAULT_WRITE.search(URGE.sub("", text)):
        return None
    # Preserve the existing planner's binding of explicit identifiers to multiple operations.
    if any(code.startswith(("WO-", "CI-", "IN-", "EQ")) for code in entities(text)):
        return None
    parts = [p.strip(" ，,；;。？！!?") for p in SEPARATOR.split(text)]
    parts = [p for p in parts if p]
    wants_urge = bool(URGE.search(text) and not ACTION_GUARD.search(text))
    relative_store = bool(
        DEPENDENT.search(text)
        and (WORK.search(text) or RECENT.search(text) or ASSET.search(text))
    )
    if len(parts) < 2 and not (OVERDUE.search(text) and wants_urge or relative_store):
        return None
    if not parts or len(parts) > 8:
        return None
    # A plan may only prepare an explicitly requested reminder; other changes use their domain planner.
    if re.search(r"派工|审批|结算入账|发布|取消工单|创建工单", text):
        return None
    previous, refs = last_knowledge(db, actor, batch, scope_visible)
    previous_fault = previous.get("spec", {}).get("intent") == "fault_rate_ranking"
    if len(parts) == 1 and relative_store and not wants_urge:
        candidates = previous.get("view", {}).get("choices", [])
        if previous_fault or (
            len(candidates) > 1 and all(c["kind"] == "stores" for c in candidates)
        ):
            item = new_step(
                "overdue"
                if OVERDUE.search(text)
                else "recent"
                if RECENT.search(text)
                else "query",
                text,
                "repair" if WORK.search(text) or RECENT.search(text) else "query",
                question=text,
            )
            item["needs_store"] = True
            if previous_fault and item["kind"] == "recent":
                item["completed_only"] = True
            return new_plan(batch, [item]), previous, refs
        return None
    steps = []
    group = None
    overdue = None
    for part in parts:
        explicit_store = any(
            code.startswith("ST") for code in entities(part)
        ) or re.search(r"[\w]店(?!员|长|铺)", GENERIC_SHOP.sub(" ", part))
        upstream = [group] if group and not explicit_store else []
        fault = FAULT_WORD.search(part)
        if fault and (FAULT_WRITE.search(part) or URGE.search(part)):
            return None
        if RANK.search(part) and (fault or WORK.search(part) or ASSET.search(part)):
            question = part
            if not re.search(r"店|网点|哪台|哪家|哪一台", part) and re.search(
                r"门店|哪家", text
            ):
                question += "的门店"
            # A leading period qualifies sibling rankings unless the sibling explicitly switches periods.
            qualifier = re.match(
                r"(?:请|分别|先|查|找出|看看)*(本月|上月|今天|昨天)", parts[0]
            )
            if qualifier and not re.search(
                r"本月|上月|今天|昨天|这个月|上个月", question
            ):
                question = qualifier[1] + question
            steps.append(
                new_step(
                    "query",
                    question,
                    "analytics"
                    if fault
                    else "repair"
                    if WORK.search(part)
                    else "inventory",
                    question=question,
                )
            )
            group = str(len(steps))
        elif OVERDUE.search(part):
            steps.append(
                new_step(
                    "overdue",
                    "核对超时工单和责任人",
                    "dispatch",
                    question=part,
                    depends=upstream,
                )
            )
            overdue = str(len(steps))
        elif RECENT.search(part) and (
            group or DEPENDENT.search(part) or explicit_store
        ):
            steps.append(
                new_step(
                    "recent",
                    "查询门店最近的维修记录",
                    "repair",
                    question=part,
                    depends=upstream,
                )
            )
            if (group and FAULT_WORD.search(steps[int(group) - 1]["question"])) or (
                not group and previous_fault
            ):
                steps[-1]["completed_only"] = True
        elif URGE.search(part) and overdue:
            pass
        elif re.search(
            r"查|哪些|多少|看看|排名|最多|最少|如何|为什么", part
        ) and not explicit_command(part):
            steps.append(
                new_step(
                    "query",
                    part,
                    "query",
                    question=part,
                    depends=upstream if DEPENDENT.search(part) else [],
                )
            )
        else:
            return None
        if (
            not group
            and not explicit_store
            and relative_store
            and steps[-1]["kind"] in {"recent", "overdue"}
        ):
            steps[-1]["needs_store"] = True
    if wants_urge and overdue:
        steps.append(
            new_step("confirm", "核对并催办选中的工单", "dispatch", depends=[overdue])
        )
    if len(steps) < 2:
        return None
    plan = new_plan(batch, steps)
    return plan, previous, refs


def preflight_order_task(db, actor, task):
    """Resolve a user-supplied order before it can enter a confirmation plan."""
    try:
        order = object_record(db, actor, task.target)
    except HTTPException as exc:
        if exc.status_code == 401:
            raise
        if exc.status_code == 404:
            task.status = "NEEDS_CORRECTION"
            return None, f"未找到 {task.target}，请核对并重新输入该编号。"
        task.status = "BLOCKED"
        return None, f"{task.target}：{exc.detail}"
    if task.action not in business.allowed_actions(actor, order):
        task.status = "BLOCKED"
        return None, f"{task.target} 当前的权限或工单状态不允许{ACTIONS[task.action]}。"
    labels = [ACTIONS[task.action], order["title"], order["id"]]
    if task.action == "dispatch":
        if task.params.get("technician_id"):
            labels.append("工程师 " + task.params["technician_id"])
        elif task.params.get("contract_id"):
            labels.append("合同 " + task.params["contract_id"])
            if "amount" in task.params:
                labels.append("金额 ¥" + str(task.params["amount"]))
        else:
            labels.append("自动派工")
    return dict(
        id=order["id"],
        kind="orders",
        label=" · ".join(labels),
        action=task.action,
        params={**task.params, "version": order["version"]},
    ), None


def order_preview(batch, frozen):
    planned = new_step("confirm", "确认办理选中的工单", "dispatch")
    planned["frozen"] = frozen
    return new_plan(batch, [planned])


def expired(created_at, now):
    return created_at + timedelta(hours=2) <= now


def expose(plan, created_at, now):
    keys = (
        "id",
        "kind",
        "title",
        "agent",
        "status",
        "depends_on",
        "items",
        "text",
        "receipt_id",
        "outcomes",
        "sources",
        "source_total",
        "handoffs",
        "basis",
        "all_items",
        "summary_text",
        "page",
        "total",
    )
    view = {k: plan[k] for k in ("id", "state", "choices", "confirmable")} | {
        "steps": [{k: s[k] for k in keys if k in s} for s in plan["steps"]]
    }
    for key in ("scenario", "skill_version"):
        if key in plan:
            view[key] = plan[key]
    if view["state"] in {"waiting_choice", "awaiting_confirmation"} and expired(
        created_at, now
    ):
        for item in view["steps"]:
            if item["status"] in {"waiting_choice", "awaiting_confirmation"}:
                item.update(
                    status="expired", text="该计划已过期，请重新查询并生成计划。"
                )
        view.update(state="expired", choices=[], confirmable=False)
    if plan.get("workflow") == dispatch_plan_control.WORKFLOW:
        controllable = (
            view["state"] == "awaiting_confirmation"
            and dispatch_plan_control.mode() == "execute"
        )
        view.update(
            workflow=plan["workflow"], version=plan["version"],
            candidates=[
                {key: value for key, value in candidate.items() if key in {
                    "id", "order_id", "order_title", "equipment_id", "kind", "technician_id",
                    "vendor_id", "contract_id", "amount", "available_amount", "reason",
                }}
                for candidate in plan.get("candidates", [])
            ],
            selected_candidate_ids=plan["selected_candidate_ids"],
            confirmable=controllable and bool(plan["selected_candidate_ids"]),
            controllable=controllable,
        )
        if not controllable and view["state"] == "awaiting_confirmation":
            view["state"] = "partial" if any(s["status"] == "partial" for s in plan["steps"]) else "done"
    return view


def store_choice(db, actor, context, item, parent):
    text = item["question"]
    stores = business.list_stores(db, actor)
    ids = {code for code in entities(text) if code.startswith("ST")}
    matched = matched_stores(text, stores, ids)
    explicit = [dict(id=shop["id"], kind="stores", label=f"{shop['name']}（{shop['id']}）") for shop in matched]
    if ids.difference(shop["id"] for shop in stores) or unmatched_store(text, matched):
        raise Clarify("当前范围内找不到指定门店，请核对名称或编号。")
    if explicit:
        candidates = explicit
    elif parent:
        candidates = parent.get("candidates", [])
    else:
        previous = context.get("origin_knowledge", context.get("knowledge", {}))
        view = previous.get("view", {})
        candidates = [
            s
            for s in view.get("choices", view.get("items", []))
            if s.get("kind") == "stores"
        ]
        prior_spec = previous.get("spec", {})
        sid = prior_spec.get("store_id")
        if (
            not candidates
            and not sid
            and prior_spec.get("target")
            and DEPENDENT.search(text)
        ):
            sid = object_record(db, actor, prior_spec["target"]).get("store_id")
        if not candidates and sid and "choices" not in view:
            candidates = [dict(id=sid, kind="stores", label=sid)]
        if not candidates and not (
            parent
            or "choices" in view
            or DEPENDENT.search(text)
            or item.get("needs_store")
        ):
            candidates = [
                dict(id=s["id"], kind="stores", label=s["name"]) for s in stores
            ]
    if not candidates:
        return None
    require(
        all(
            isinstance(c, dict) and c.get("kind") == "stores" and c.get("id")
            for c in candidates
        ),
        "此步骤需要先选定门店。",
        422,
    )
    candidate_ids = {c["id"] for c in candidates}
    require(
        candidate_ids <= {s["id"] for s in stores}, "原结果中的门店已失效，请重新查询。"
    )
    if picked := item.get("choice"):
        require(picked in candidate_ids, "所选门店不在原结果中。", 422)
        return picked
    if len(candidates) > 1:
        item.update(status="waiting_choice", text="请先选择要继续查询的门店。")
        context["plan"].update(state="waiting_choice", choices=candidates)
        return None
    return candidates[0]["id"]


def record_read(ctx, batch, item, action, store, view, started, metric):
    elapsed = int((perf_counter() - started) * 1000)
    ctx.setdefault("calls", []).append(
        dict(
            subtask_id=batch["id"] + "-" + item["id"],
            version=0,
            agent=item["agent"],
            action=action,
            target=store,
            filters={"store_id": store}
            if store.startswith("ST")
            else {"target": store},
            status="DONE",
            latency_ms=elapsed,
            receipt_id=None,
        )
    )
    metric(item["agent"], "tool", elapsed, "DONE")
    ctx["steps"].append(step(ACTIONS[action], f"{store} · {view['total']} 条", started))


def perform_read(db, actor, batch, ctx, item, scope_visible, metric):
    from ops.plan_orders import overdue_store_view, recent_store_repairs

    plan = ctx["plan"]
    indexed = {s["id"]: s for s in plan["steps"]}
    parents = [indexed.get(sid) for sid in item["depends_on"]]
    kind = item["kind"]
    if kind.startswith(("repeat_", "field_", "dispatch_")):
        if any(not parent or parent["status"] in {"failed", "skipped"} for parent in parents):
            item.update(status="skipped", text="前置数据读取失败。")
            return
        started = perf_counter()
        try:
            if kind.startswith("repeat_"):
                refs = repeat_fault_workflow.perform_read(db, actor, plan, item, parents)
            elif kind.startswith("field_"):
                refs = field_handoff.perform_read(db, actor, plan, item, parents)
            else:
                refs = dispatch_workflow.perform_read(db, actor, plan, item, parents)
        except SQLAlchemyError:
            db.rollback()
            item.update(status="failed", text="业务数据暂时无法读取，请稍后重新查询。")
            refs = []
        ctx["query_refs"] = sorted(set(ctx.get("query_refs", ())).union(refs))
        action = "query_" + kind
        elapsed = int((perf_counter() - started) * 1000)
        status = "BLOCKED" if item["status"] == "failed" else "DONE"
        ctx.setdefault("calls", []).append({
            "subtask_id": batch["id"] + "-" + item["id"], "version": 0,
            "agent": item["agent"], "action": action, "target": (item.get("spec") or {}).get("target", ""),
            "status": status,
            "latency_ms": elapsed, "receipt_id": None,
        })
        ctx["steps"].append(step(item["title"], item["text"].splitlines()[0], started))
        metric(item["agent"], "tool", elapsed, status)
        return
    if any(not p or p["status"] != "done" or p.get("total") == 0 for p in parents):
        if item.get("reminder_mode") and all(p and p["status"] == "done" for p in parents):
            item.update(status="skipped", text="没有查到符合条件的工单，无需催办。")
            return
        item.update(status="skipped", text="前置步骤未取得结果。")
        return
    parent = parents[0] if parents else None
    if kind == "confirm":
        frozen = parent.get("targets", []) if parent else item.get("frozen", [])
        note = ""
        if mode := item.get("reminder_mode"):
            frozen, note = reminder_candidates(db, actor, parent, mode)
        item["frozen"] = frozen
        choices = [{k: t[k] for k in ("id", "label", "kind")} for t in frozen]
        if not choices:
            item.update(status="skipped", text=note or "当前没有可办理的工单。")
            return
        item.update(
            status="awaiting_confirmation",
            items=choices,
            text=f"请核对 {len(choices)} 张工单后确认办理。" + (f"\n{note}" if note else ""),
        )
        plan.update(state="awaiting_confirmation", confirmable=True, choices=choices)
        return
    if kind == "detail":
        from ops.chat_tools import describe, advisory, trace_summary
        from ops.chat_plan import entity_kind

        start = perf_counter()
        target = item["target"]
        prefix = entity_kind(target)
        record = object_record(db, actor, target)
        text = describe(record, prefix)
        if prefix == "CI":
            text += trace_summary(db, actor, target)
        if item["action"].startswith("analyze_"):
            text += advisory(record, prefix, metric)
        link = dict(
            id=target,
            kind={
                "WO": "orders",
                "EQ": "equipment",
                "IN": "inspections",
                "CI": "finance",
            }[prefix],
            label=target,
        )
        ctx["query_refs"] = list(dict.fromkeys([*ctx["query_refs"], target]))
        record_read(
            ctx, batch, item, item["action"], target, {"total": 1}, start, metric
        )
        item.update(status="done", text=text, items=[link])
        return
    store = None
    if parent or item.get("needs_store") or kind in {"recent", "overdue"}:
        store = store_choice(db, actor, ctx, item, parent)
        if store is None:
            if item["status"] != "waiting_choice":
                item.update(status="skipped", text="没有符合条件的门店。")
            return
    if kind == "query":
        question = item["question"]
        previous = ctx.get("origin_knowledge", {})
        if store:
            previous = {
                "spec": {
                    **(parent.get("spec", {}) if parent else previous.get("spec", {})),
                    "store_id": store,
                },
                "view": {"items": [{"kind": "stores", "id": store}]},
            }
            question = store + " " + question
        answer = consult(
            db,
            actor,
            {**batch, "user_text": question},
            metric,
            scope_visible,
            ctx["steps"],
            previous=previous,
            query_spec=item.get("query_spec") or item.get("status_spec"),
        )
        if not answer:
            raise Clarify("请补充这一步要查询的业务指标。")
        reply, part = answer
        calls = part.get("calls", [])
        for call in calls:
            call["subtask_id"] = batch["id"] + "-" + item["id"]
        ctx["calls"].extend(calls)
        status_query = part.get("intent") == STORE_STATUS
        if (not calls and not status_query) or any(c["status"] != "DONE" for c in calls):
            item.update(status="failed", text=reply)
            return
        knowledge = part.get("knowledge", {})
        view = knowledge.get("view", {})
        if (
            not knowledge.get("spec")
            or not isinstance(view.get("items"), list)
            or type(view.get("total")) is not int
        ):
            raise Clarify("此步骤没有返回有效的查询结果。")
        old_spec = ctx.get("knowledge", {}).get("spec", {})
        completed_reads = [
            previous_step["spec"]
            for previous_step in ctx["plan"]["steps"]
            if previous_step["status"] == "done" and previous_step.get("spec")
        ]
        if status_query:
            if any(s["intent"] != STORE_STATUS for s in completed_reads) and old_spec.get("intent") != STORE_STATUS:
                ctx["knowledge"]["spec"] = {**old_spec, "status_context": knowledge["spec"]}
            else:
                ctx["knowledge"] = knowledge
        else:
            status = next((s for s in reversed(completed_reads) if s["intent"] == STORE_STATUS), None)
            if status:
                knowledge["spec"] = {**knowledge["spec"], "status_context": status}
            ctx["knowledge"] = knowledge
        item["spec"] = knowledge["spec"]
        refs = part["query_refs"]
        item["agent"] = calls[-1]["agent"] if calls else "query"
        item["candidates"] = (
            view.get("choices", view["items"]) if view["total"] > 0 else []
        )
    else:
        start = perf_counter()
        action = "query_overdue_targets" if kind == "overdue" else "query_store_repairs"
        view = (
            overdue_store_view(db, actor, store)
            if kind == "overdue"
            else recent_store_repairs(
                db, actor, store, completed_only=item.get("completed_only", False)
            )
        )
        item["store_id"] = store
        if kind == "overdue":
            item["targets"] = [
                dict(
                    id=r["id"],
                    kind="orders",
                    label=r["title"] + " · " + r["id"],
                    action="urge",
                    params={"version": r["version"]},
                )
                for r in view["eligible_targets"]
            ]
        selected_store = dict(id=store, kind="stores", label=store)
        ctx["knowledge"] = {
            "spec": {"store_id": store},
            "view": {"items": [selected_store], "choices": [selected_store]},
        }
        reply = view["text"]
        refs = view["references"]
        record_read(ctx, batch, item, action, store, view, start, metric)
    ctx["query_refs"] = list(dict.fromkeys([*ctx["query_refs"], *refs]))
    item.update(
        status="done",
        text=reply,
        items=view["items"],
        sources=view.get("sources", []),
        total=view["total"],
    )
    if view.get("basis"):
        item["basis"] = view["basis"]
    if view.get("summary_text"):
        item["summary_text"] = view["summary_text"]
    if "all_items" in view:
        item.update(all_items=view["all_items"], page=view["page"], total=view["total"])


def plan_evidence(plan):
    return [s["text"].splitlines()[0] for s in plan["steps"] if s["text"]] or [
        "正在执行查询计划。"
    ]


def save_checkpoint(db, batch, ctx, *, active):
    plan = ctx["plan"]
    ctx["evidence"] = plan_evidence(plan)
    reply = (
        "\n".join(s["text"] for s in plan["steps"] if s["text"]) or "正在执行查询计划。"
    )
    execute(
        db,
        "UPDATE chat_batches SET state=:state,scope_json=:ctx,reply_text=:reply WHERE id=:id",
        state="PLAN_RUNNING" if active else "DONE",
        ctx=json.dumps(jsonable_encoder(ctx), ensure_ascii=False),
        id=batch["id"],
        reply=reply,
    )
    db.commit()


class PlanState(TypedDict, total=False):
    db: Any
    actor: Any
    batch: dict
    ctx: dict
    scope_visible: Any
    metric: Any
    selected: str


def select_ready(state):
    steps = state["ctx"]["plan"]["steps"]
    indexed = {s["id"]: s for s in steps}
    for item in steps:
        if item["status"] not in {"pending", "running"}:
            continue
        dependencies = [
            indexed.get(k, {}).get("status", "missing") for k in item["depends_on"]
        ]
        if any(
            s in {"failed", "skipped", "expired", "missing"} for s in dependencies
        ) or all(s == "done" for s in dependencies):
            return {"selected": item["id"]}
    return {"selected": ""}


def checkpoint_step(state):
    db, batch, ctx = state["db"], state["batch"], state["ctx"]
    plan = ctx["plan"]
    item = next(s for s in plan["steps"] if s["id"] == state["selected"])
    scope_visible = state["scope_visible"]
    actor = actor_by_id(db, state["actor"].id, lock=True)
    require(scope_visible(db, actor, ctx), "计划的授权范围已变更。")
    item["status"] = "running"
    save_checkpoint(db, batch, ctx, active=True)
    actor = actor_by_id(db, actor.id, lock=True)
    require(scope_visible(db, actor, ctx), "计划的授权范围已变更。")
    try:
        perform_read(db, actor, batch, ctx, item, scope_visible, state["metric"])
    except (Clarify, HTTPException) as exc:
        if isinstance(exc, HTTPException) and exc.status_code == 401:
            raise
        item.update(
            status="failed",
            text=str(exc.detail if isinstance(exc, HTTPException) else exc),
        )
    if item["status"] in {"waiting_choice", "awaiting_confirmation"}:
        item["options"] = plan["choices"]
    plan.update(state="running", choices=[], confirmable=False)
    save_checkpoint(db, batch, ctx, active=True)
    return {"ctx": ctx}


def finish_read_plan(state):
    db, batch, ctx = state["db"], state["batch"], state["ctx"]
    plan = ctx["plan"]
    waiting = next(
        (
            s
            for s in plan["steps"]
            if s["status"] in {"waiting_choice", "awaiting_confirmation"}
        ),
        None,
    )
    if waiting:
        plan.update(
            state=waiting["status"],
            choices=waiting["options"],
            confirmable=waiting["status"] == "awaiting_confirmation",
        )
    else:
        for item in plan["steps"]:
            if item["status"] in {"pending", "running"}:
                item.update(status="failed", text="步骤依赖无效，请重新查询。")
        failed = any(s["status"] in {"failed", "partial"} for s in plan["steps"])
        plan["state"] = (
            (
                "partial"
                if any(s["status"] == "done" for s in plan["steps"])
                else "failed"
            )
            if failed
            else "done"
        )
    if (
        plan.get("workflow") == dispatch_plan_control.WORKFLOW
        and plan.get("candidates")
        and state["actor"].role in dispatch_plan_control.DISPATCH_ROLES
    ):
        plan["state"] = "awaiting_confirmation"
    if focus_step := plan.get("focus_step"):
        focus = next((item for item in plan["steps"] if item["id"] == focus_step and item["status"] == "done"), None)
        if focus:
            ctx["knowledge"] = {
                "spec": {"intent": "orders", "target": focus["target"]},
                "view": {"items": focus["items"], "total": 1},
            }
    save_checkpoint(db, batch, ctx, active=False)


def compile_plan_graph():
    graph = StateGraph(PlanState)
    graph.add_node("select_ready", select_ready)
    graph.add_node("run_step", checkpoint_step)
    graph.add_node("finish", finish_read_plan)
    graph.add_edge(START, "select_ready")
    graph.add_conditional_edges(
        "select_ready",
        lambda state: "run_step" if state["selected"] else "finish",
        {"run_step": "run_step", "finish": "finish"},
    )
    graph.add_edge("run_step", "select_ready")
    graph.add_edge("finish", END)
    return graph.compile()


PLAN_GRAPH = compile_plan_graph()


def advance(db, actor, batch, scope_visible, metric):
    """Resume only runnable steps from the committed chat batch under its thread lock."""
    ctx = decoded(batch["scope_json"])
    PLAN_GRAPH.invoke(
        dict(
            db=db,
            actor=actor,
            batch=batch,
            ctx=ctx,
            scope_visible=scope_visible,
            metric=metric,
        ),
        {"recursion_limit": 2 * len(ctx["plan"]["steps"]) + 4},
    )


def control(db, actor, batch, scope_visible):
    """Claim a previously persisted preview in the same transaction as its exact business subtasks."""
    text = batch["user_text"]
    c = CONFIRM.fullmatch(text)
    choice = CHOOSE.fullmatch(text)
    withdraw = CANCEL_REMINDER.fullmatch(text)
    if not choice and re.fullmatch(r"ST\d+", text):
        choice = CHOOSE.fullmatch("选择 " + text)
    if not (c or choice or withdraw):
        return None
    code = (c or choice)[1] if c or choice else None
    history = rows(
        db,
        """SELECT * FROM chat_batches WHERE thread_id=:tid AND owner_id=:uid AND seq<:seq
                   AND JSON_CONTAINS_PATH(scope_json,'one','$.plan')
                   AND (:code IS NULL OR id=:code) ORDER BY seq DESC""",
        tid=batch["thread_id"],
        uid=actor.id,
        seq=batch["seq"],
        code=code,
    )
    matching = [
        (r, decoded(r["scope_json"]))
        for r in history
        if scope_visible(db, actor, r["scope_json"])
    ]
    now = now_business(db)
    if withdraw:
        previous, _ = last_knowledge(db, actor, batch, scope_visible)
        if previous.get("spec", {}).get("pending_reminder"):
            return [], "已取消催办请求。选好门店后可以继续查工单。", {
                "knowledge": {**previous, "spec": {k: v for k, v in previous["spec"].items() if k != "pending_reminder"}},
            }
        for source, ctx in matching:
            plan = ctx["plan"]
            if plan["state"] != "awaiting_confirmation" or expired(source["created_at"], now):
                continue
            item = next((part for part in plan["steps"] if part["status"] == "awaiting_confirmation"), None)
            frozen = item.get("frozen", []) if item else []
            if not frozen or any(row["action"] != "urge" for row in frozen):
                continue
            reply = "已撤回刚才的催办预览。"
            item.update(status="skipped", text=reply, frozen=[], options=[], items=[])
            plan.update(state="withdrawn", confirmable=False, choices=[])
            execute(db, "UPDATE chat_batches SET scope_json=:ctx WHERE id=:id", ctx=json.dumps(ctx, ensure_ascii=False), id=source["id"])
            return [], reply, {"plan_source": source["id"], "query_refs": ctx["query_refs"]}
        return [], "这个会话里没有待确认的催办。", {}
    if not code:
        matching = [v for v in matching if v[1]["plan"]["state"] == "waiting_choice"]
        live = [v for v in matching if not expired(v[0]["created_at"], now)]
        if matching and not live:
            return [], "该计划已过期，请重新查询并生成计划。", {}
        matching = live
    if len(matching) != 1:
        if choice and not matching and not code:
            return None
        return [], "没有找到唯一可继续的授权计划，请从计划卡选择。", {}
    source, ctx = matching[0]
    plan = ctx["plan"]
    if plan.get("workflow") == dispatch_plan_control.WORKFLOW:
        return [], "请在派工计划卡核对候选并确认。", {"query_source": source["id"]}
    actions = []
    if c and plan.get("claim"):
        return [], "该计划已确认，办理结果可在原计划卡查看。", {}
    if expired(source["created_at"], now):
        return [], "该计划已过期，请重新查询并生成计划。", {}
    if choice:
        allowed = {x["id"] for x in plan["choices"]}
        if plan["state"] != "waiting_choice" or choice[2] not in allowed:
            return [], "请从计划中列出的候选项选择。", {}
        item = next(s for s in plan["steps"] if s["status"] == "waiting_choice")
        for dependent in plan["steps"]:
            same_origin = (
                item["depends_on"] and dependent["depends_on"] == item["depends_on"]
            ) or (
                not item["depends_on"]
                and not dependent["depends_on"]
                and item.get("needs_store")
                and dependent.get("needs_store")
            )
            if (
                (dependent is item or same_origin)
                and dependent["status"] == "waiting_choice"
                and (choice[2] in {c["id"] for c in dependent.get("options", [])})
            ):
                dependent.update(status="pending", choice=choice[2], text="")
        state = "PLAN_RUNNING"
        reply = f"已选择 {choice[2]}，继续后续步骤。"
    else:
        if not plan["confirmable"]:
            return [], "本计划当前没有待确认动作。", {}
        item = next(s for s in plan["steps"] if s["status"] == "awaiting_confirmation")
        requested = (
            re.split(r"[,，、\s]+", c[2].strip())
            if c[2]
            else [x["id"] for x in item["frozen"]]
        )
        if not set(requested).issubset(x["id"] for x in item["frozen"]):
            return [], "选中的工单超出原预览范围，请重新选择。", {}
        actions = [
            Task("dispatch", x["action"], x["id"], x["params"])
            for x in item["frozen"]
            if x["id"] in requested
        ]
        if not actions:
            return [], "请选择至少一张预览中的工单。", {}
        plan["claim"] = batch["id"]
        item.update(
            status="running",
            selected=list(dict.fromkeys(requested)),
            text="正在办理已确认的工单。",
        )
        state = "DONE"
        reply = None
    plan.update(state="running", confirmable=False, choices=[])
    execute(
        db,
        "UPDATE chat_batches SET scope_json=:ctx,state=:state WHERE id=:id",
        ctx=json.dumps(ctx, ensure_ascii=False),
        state=state,
        id=source["id"],
    )
    return (
        actions,
        reply,
        {"plan_source": source["id"], "query_refs": ctx["query_refs"]},
    )


def validate_claimed_task(db, actor, batch, task, scope_visible):
    """Bind a write to the exact persisted selection before the business command takes effect."""
    source_id = decoded(batch["scope_json"]).get("plan_source")
    source = one(
        db,
        """SELECT scope_json FROM chat_batches WHERE id=:sid AND thread_id=:tid
                  AND owner_id=:uid""",
        sid=source_id,
        tid=batch["thread_id"],
        uid=actor.id,
    )
    require(
        source and scope_visible(db, actor, source["scope_json"]),
        "原计划已失效，请重新查询。",
    )
    plan = decoded(source["scope_json"])["plan"]
    require(plan.get("claim") == batch["id"] == task["batch_id"], "请先确认此计划。")
    item = next(
        (
            s
            for s in plan["steps"]
            if s["kind"] == "confirm" and s["status"] == "running"
        ),
        None,
    )
    require(item, "该计划当前没有正在办理的确认项。")
    if plan.get("workflow") == dispatch_plan_control.WORKFLOW:
        dispatch_plan_control.validate_task(db, actor, plan, batch, task)
        return
    confirmation = CONFIRM.fullmatch(batch["user_text"])
    require(confirmation and confirmation[1] == source_id, "该确认与原计划不匹配。")
    # In-flight previews from the earlier schema stored the selection in the immutable confirmation turn.
    requested = (
        re.split(r"[,，、\s]+", confirmation[2].strip())
        if confirmation[2]
        else [x["id"] for x in item["frozen"]]
    )
    require(
        task["target"] in requested
        and task["target"] in item.get("selected", requested),
        "该工单未被选中。",
    )
    params = decoded(task["params_json"])
    require(
        any(
            x["id"] == task["target"]
            and x["action"] == task["action"]
            and x["params"] == params
            for x in item["frozen"]
        ),
        "工单或办理参数与确认预览不一致。",
    )
    order = order_record(db, actor, task["target"], lock=True)
    check_version(order, params)
    require(
        task["action"] in business.allowed_actions(actor, order),
        "当前权限或状态不允许办理该工单。",
    )
    indexed = {s["id"]: s for s in plan["steps"]}
    for sid in item["depends_on"]:
        parent = indexed.get(sid, {})
        require(
            parent.get("kind") == "overdue"
            and parent.get("status") == "done"
            and any(
                t["id"] == task["target"] and t["params"] == params
                for t in parent.get("targets", [])
            ),
            "原超时查询未提供该工单。",
        )
        require(
            order["status"] not in ("cancelled", "closed", "awaiting_acceptance")
            and order["due_at"]
            and order["due_at"] <= now_business(db)
            and order["store_id"] == parent.get("store_id", order["store_id"]),
            "该工单已不符合原超时条件。",
            409,
        )


def settle_confirmation(db, batch, source_id):
    source = one(db, "SELECT scope_json FROM chat_batches WHERE id=:id", id=source_id)
    ctx = decoded(source["scope_json"])
    plan = ctx["plan"]
    if plan.get("claim") != batch["id"]:
        return
    item = next(s for s in plan["steps"] if s["kind"] == "confirm")
    outcomes = rows(
        db,
        """SELECT target AS id,status,receipt_id,result_text AS text FROM chat_subtasks
                     WHERE batch_id=:id ORDER BY position""",
        id=batch["id"],
    )
    for r in outcomes:
        if r["receipt_id"]:
            r["text"] = f"{r['id']} · 回执 {r['receipt_id']}"
    ok = sum(bool(r["receipt_id"]) for r in outcomes)
    complete = bool(outcomes) and ok == len(outcomes)
    item.update(
        outcomes=outcomes,
        status="done" if complete else "failed",
        text="\n".join(r["text"] for r in outcomes),
    )
    plan["state"] = (
        ("done" if all(s["status"] not in {"failed", "partial"} for s in plan["steps"]) else "partial")
        if complete
        else "partial"
        if ok or any(s["status"] == "done" for s in plan["steps"])
        else "failed"
    )
    if plan.get("workflow") == dispatch_plan_control.WORKFLOW:
        plan["version"] += 1
    ctx["evidence"] = plan_evidence(plan)
    execute(
        db,
        "UPDATE chat_batches SET scope_json=:ctx,reply_text=:reply WHERE id=:id",
        ctx=json.dumps(ctx, ensure_ascii=False),
        reply="\n".join(s["text"] for s in plan["steps"] if s["text"]),
        id=source_id,
    )
