"""Persistent task batches; LangGraph dispatches only the currently authorized subtask."""

import hashlib
import json
import re
import uuid
from collections import defaultdict
from contextlib import contextmanager
from datetime import timedelta
from time import perf_counter
from typing import Annotated, Any, TypedDict

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ops import (
    business,
    query_period,
    conversation_plan,
    dialogue_reads,
    dispatch_plan_control,
    dispatch_workflow,
    field_handoff,
    general_answer,
    public_dispatch,
    public_dispatch_chat,
    model_turn,
    topic_link,
    compound_reads,
    read_origins,
    thread_recall,
    repair_request,
    repeat_fault_workflow,
    semantic_plan,
    semantic_route,
    sop,
    store_city,
    store_comparison,
    turn_plan,
)
from ops.assistant_identity import conversational_answer, conversational_intent
from ops.chat_plan import (
    AGENT_TOOLS,
    QUESTION,
    Task,
    choice_index,
    entities,
    entity_kind,
    explicit_command,
    plan_new,
)
from ops.chat_tools import decoded, object_record, run_tool, stored_receipt
from ops.chat_sources import DataSource, OPS, PUBLIC, legacy_turn_source
from ops.chat_trace import ACTIONS, execution_view, metric_step, recorded_call, step
from ops.core import (
    Actor,
    actor_by_id,
    current_actor,
    engine,
    execute,
    get_db,
    now_business,
    one,
    receipt_view,
    require,
    rows,
    visible_receipt,
    visible_stores,
)
from ops.knowledge_data import ROLES, answer_query
from ops.query_runtime import archived_view, consult, last_knowledge, query_source, visible_refs
from ops.shift import CONFIRM, PREVIEW, build_brief
from ops.shift_state import confirm_shift_plan, latest_shift_plan
from ops.store_status import INTENT as STORE_STATUS
from ops.store_status import NEGATIVE, POSITIVE

router = APIRouter(prefix="/api/chat", tags=["运行助手"])


class ViewedResult(BaseModel):
    message: str = Field(pattern=r"^[a-f0-9]{32}-reply$")
    step: str | None = Field(default=None, max_length=64)
    page: int = Field(ge=0)


class ChatInput(BaseModel):
    data_source: DataSource | None = None
    async_plan: bool = False
    history_limit: int | None = Field(default=None, ge=1, le=100)
    viewed_result: ViewedResult | None = None
    thread_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    request_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9._:-]+$")
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def trim_text(cls, value):
        if not value.strip():
            raise ValueError("消息不能为空。")
        return value.strip()


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def scope_for(db, actor, codes, *, isolated=False):
    references = []
    for code in dict.fromkeys(codes):
        try:
            object_record(db, actor, code)
        except HTTPException:
            continue
        references.append(code)
    return {
        "account_version": actor.version,
        "references": references,
        "stores": visible_stores(db, actor) if not references and not isolated else [],
    }


def scope_visible(db, actor, scope, cache=None):
    context = decoded(scope)
    if context["account_version"] != actor.version:
        return False
    if context.get("public_dispatch") and not public_dispatch.permitted(actor):
        return False
    cache = {} if cache is None else cache
    if context["stores"]:
        if "_stores" not in cache:
            cache["_stores"] = set(visible_stores(db, actor))
        if not cache["_stores"].issuperset(context["stores"]):
            return False
    if not visible_refs(db, actor, context.get("query_refs", ()), cache):
        return False
    checked = cache.setdefault("_objects", {})
    for code in context["references"]:
        if code not in checked:
            try:
                object_record(db, actor, code)
                checked[code] = True
            except HTTPException:
                checked[code] = False
        if not checked[code]:
            return False
    return True


def record_metric(db, batch_id, agent, mode, latency, status):
    execute(
        db,
        """INSERT INTO chat_metrics(batch_id,agent,mode,elapsed_ms,status,created_at)
        VALUES(:batch,:agent,:mode,:ms,:status,:at)""",
        batch=batch_id,
        agent=agent,
        mode=mode,
        ms=latency,
        status=status,
        at=now_business(db),
    )


class Work(TypedDict, total=False):
    db: Any
    actor: Any
    task: dict
    steps: list
    result: tuple


def agent_node(name):
    def execute_tool(state: Work):
        db, actor, task = state["db"], state["actor"], state["task"]
        require(
            task["agent"] == name and task["action"] in AGENT_TOOLS[name],
            "无权调用该工具。",
        )

        def metric(agent, mode, ms, status):
            record_metric(db, task["last_batch_id"], agent, mode, ms, status)
            state["steps"].append(metric_step(agent, mode, ms, status))

        return {"result": run_tool(db, actor, task, metric)}

    return execute_tool


def compile_workflow():
    graph = StateGraph(Work)
    for name in AGENT_TOOLS:
        graph.add_node(name, agent_node(name))
        graph.add_edge(name, END)
    graph.add_conditional_edges(
        START, lambda state: state["task"]["agent"], {k: k for k in AGENT_TOOLS}
    )
    return graph.compile()


WORKFLOW = compile_workflow()
WAITING = "('NEEDS_CORRECTION','AWAIT_SELECTION')"
CANCEL_ALL = re.compile(r"(?:请|帮我)?(?:取消|清掉)(?:会话里|这里的)?(?:全部|所有)?待办|取消|不用了")
CANCEL_ONE = re.compile(
    r"(?:请|帮我)?(?:(?:这(?:项|个)(?:查询|待办)?|刚才那(?:一)?项)(?:先|暂时)?取消"
    r"|(?:先|暂时)?取消(?:这(?:项|个)(?:待办|查询)?|刚才(?:的)?(?:查询|待办))"
    r"|(?:不用|不必|不)(?:再|继续)(?:这项查询|查(?:这项|这张单)?|执行这项待办)|先不查了)(?:吧|了)?"
)
READ_CORRECTION = re.compile(r"(?:正确的)?(?:工单号|单号|编号)(?:原来|其实|应该)?(?:是|为)?\s*[:：]?\s*")


def pending_for(db, actor, thread):
    pending = rows(
        db,
        f"""SELECT s.*,b.scope_json FROM chat_subtasks s JOIN chat_batches b ON b.id=s.last_batch_id
        WHERE s.thread_id=:thread AND s.status IN {WAITING} ORDER BY b.seq,s.position""",
        thread=thread,
    )
    return [s for s in pending if scope_visible(db, actor, s["scope_json"])]


def cancellation_mode(text):
    text = re.sub(r"\s+", "", text).rstrip("。！!？?")
    if CANCEL_ALL.fullmatch(text):
        return "all"
    if CANCEL_ONE.fullmatch(text):
        return "current"
    return None


def cancel_pending(db, actor, batch, mode):
    pending = pending_for(db, actor, batch["thread_id"])
    if not pending:
        return "当前会话没有等待补充的待办。", []
    if mode == "current":
        pending = [task for task in pending if task["last_batch_id"] == pending[-1]["last_batch_id"]]
        if len(pending) != 1:
            return "刚才的消息有多项待办。若要一并结束，请说“取消全部待办”。", []
    commands = []
    for task in pending:
        execute(db, "UPDATE chat_subtasks SET status='CANCELLED' WHERE id=:id", id=task["id"])
        commands.append(turn_plan.TaskControl(command="cancel_task", task_id=task["id"]))
    return f"已取消 {len(commands)} 项等待补充的待办。", commands


def prepare_followup(db, actor, batch, text):
    pending = pending_for(db, actor, batch["thread_id"])
    if not pending:
        return False, None, [], None, []
    codes = entities(text)
    index = choice_index(text)
    bare_code = len(codes) == 1 and text.strip("。!！ ") == codes[0]
    latest = None
    if index is not None or bare_code:
        latest = one(
            db,
            """SELECT id,scope_json FROM chat_batches WHERE thread_id=:tid AND state='DONE'
            AND seq<:seq ORDER BY seq DESC LIMIT 1""",
            tid=batch["thread_id"],
            seq=batch["seq"],
        )
        if index is not None and latest and decoded(latest["scope_json"]).get("knowledge", {}).get(
            "view", {}
        ).get("items"):
            # A bare index refers to the most recently displayed list, never an older pending action.
            return False, None, [], None, []
    task = None
    selection = None
    for entry in pending:
        if entry["status"] != "AWAIT_SELECTION":
            continue
        options = decoded(entry["params_json"])["choices"]
        selection = next((x for x in options if x["target"] == text), None)
        if selection is None and index is not None and index < len(options):
            if not latest or entry["last_batch_id"] != latest["id"]:
                continue  # A position from another turn cannot select an old business action.
            selection = options[index]
        if selection:
            if bare_code and not selection["action"].startswith(("get_", "analyze_")) and (
                not latest or entry["last_batch_id"] != latest["id"]
            ):
                selection = None
                continue
            task = entry
            break
    if task:
        agent, action, new_target, params = (
            selection[k] for k in ("agent", "action", "target", "params")
        )
    else:
        corrections = [s for s in pending if s["status"] == "NEEDS_CORRECTION"]
        read_correction = len(codes) == 1 and text.rstrip("。！! ").endswith(codes[0]) and (
            READ_CORRECTION.fullmatch(text[:text.index(codes[0])]) is not None
        )
        if (
            corrections
            and QUESTION.search(text)
            and re.search(r"改为|改成|更正为|换成", text)
        ):
            return (
                True,
                "本轮只回答问题，待更正任务尚未执行。要继续原任务，请单独发送正确编号；也可以回复“取消待办”。",
                [],
                None,
                [],
            )
        if len(codes) == 2 and re.fullmatch(
            re.escape(codes[0])
            + r"\s*(?:改为|改成|更正为|换成)\s*"
            + re.escape(codes[1])
            + r"[。!]?",
            text,
        ):
            task = next((s for s in corrections if s["target"] == codes[0]), None)
            new_target = codes[-1]
        elif len(codes) == 1 and (
            read_correction or re.fullmatch(
                r"(?:(?:正确编号(?:是|为)?|改为|更正为|改成)\s*[：:]?\s*)?"
                + re.escape(codes[0])
                + r"[。!]?",
                text,
            )
        ):
            options = [
                s
                for s in corrections
                if entity_kind(s["target"]) == entity_kind(codes[0])
                and (not read_correction or s["action"].startswith(("get_", "analyze_")))
            ]
            if len(options) == 1:
                task = options[0]
                new_target = codes[0]
                if bare_code and not task["action"].startswith(("get_", "analyze_")) and (
                    not latest or task["last_batch_id"] != latest["id"]
                ):
                    return True, "该编号可能指向先前的待办。请回复“原编号改为新编号”来更正原任务。", [], None, []
            elif len(options) > 1:
                return (
                    True,
                    "有多个待更正项。请回复“原编号改为新编号”，例如："
                    + options[0]["target"]
                    + " 改为 新编号。",
                    [],
                    None,
                    [],
                )
        if not task:
            return False, None, [], None, []
        if entity_kind(task["target"]) != entity_kind(new_target):
            return True, "新编号的单据类型与原任务不一致，请核对编号。", [], None, []
        agent, action, params = (
            task["agent"],
            task["action"],
            decoded(task["params_json"]),
        )
        params.pop("version", None)
    updated = Task(agent, action, new_target, params)
    plan = reply = None
    if action in {"dispatch", "urge"}:
        receipt = stored_receipt(db, actor, task)
        if receipt:
            execute(
                db,
                "UPDATE chat_subtasks SET status='DONE',receipt_id=:rid WHERE id=:id",
                rid=receipt["id"],
                id=task["id"],
            )
            return True, f"原工单已办理，回执 {receipt['id']}。", [task["target"]], None, []
        frozen, reply = conversation_plan.preflight_order_task(db, actor, updated)
        if frozen:
            new_target = frozen["id"]
            plan = conversation_plan.order_preview(batch, [frozen])
            updated.status = "PREVIEWED"
            reply = "已生成办理计划，请核对工单。"
    execute(
        db,
        """UPDATE chat_subtasks SET agent=:agent,action=:action,target=:target,params_json=:params,
            last_batch_id=:batch,target_version=target_version+1,status=:status,result_text=NULL WHERE id=:id""",
        agent=agent,
        action=action,
        target=new_target,
        params=pack(params),
        status=updated.status,
        batch=batch["id"],
        id=task["id"],
    )
    return True, reply, [new_target], plan, [turn_plan.TaskControl(command="resume_task", task_id=task["id"])]


def general_history(db, actor, thread_id, before=None):
    history = []
    recent = rows(
        db,
        """SELECT COALESCE(scope_json->>'$.general_turn.text',user_text) AS user_text,
                  COALESCE(scope_json->>'$.general_turn.reply',reply_text) AS reply_text
        FROM chat_batches
        WHERE thread_id=:thread AND owner_id=:owner AND (:seq IS NULL OR seq<:seq) AND state='DONE'
          AND ((scope_json->>'$.intent'=:intent AND scope_json->>'$.general_answered'='true')
               OR JSON_CONTAINS_PATH(scope_json,'one','$.general_turn'))
          AND scope_json->>'$.account_version'=:version
        ORDER BY seq DESC LIMIT 12""",
        thread=thread_id, owner=actor.id, seq=before, intent=general_answer.INTENT,
        version=str(actor.version),
    )
    for previous in reversed(recent):
        history.extend([
            {"role": "user", "content": previous["user_text"][:170]},
            {"role": "assistant", "content": previous["reply_text"][:220]},
        ])
    return history


def complete_general(db, actor, batch, question):
    history = general_history(db, actor, batch["thread_id"], batch["seq"])
    started = perf_counter()
    reply, status, usage = general_answer.answer(question, history)
    elapsed = int((perf_counter() - started) * 1000)
    record_metric(db, batch["id"], "general", "answer", elapsed, status)
    return reply, status, usage, metric_step("general", "answer", elapsed, status)


def answer_general_turn(db, actor, batch, *, routing_steps=(), routing_usage=()):
    reply, status, usage, answer_step = complete_general(db, actor, batch, batch["user_text"])
    context = {
        **scope_for(db, actor, [], isolated=True), "intent": general_answer.INTENT,
        "general_answered": status == "ok", "calls": [],
        "steps": [*routing_steps, answer_step],
        "model_usage": [*routing_usage, *([usage] if usage else [])],
    }
    save_answer(db, batch, context, reply)


def save_answer(db, batch, context, reply):
    if "turn_plan" not in context:
        context["turn_plan"] = turn_plan.resolve_plan(context).model_dump()
    execute(
        db, "UPDATE chat_batches SET state='DONE',scope_json=:scope,reply_text=:reply WHERE id=:id",
        scope=pack(context), reply=reply, id=batch["id"],
    )
    db.commit()


def read_scoped_answer(db, actor, batch, spec, answer, action, title, target, *, agent="inventory"):
    started = perf_counter()
    reply, view, references = answer(db, actor, spec)
    elapsed = int((perf_counter() - started) * 1000)
    effective = (view or {}).get("spec", spec)
    clarify = (view or {}).get("requires_clarification", False)
    context = {
        "intent": spec["intent"],
        "knowledge": {"spec": effective, "view": view or {}}, "query_refs": references,
        "steps": [step("补充对比口径" if clarify else title, reply.splitlines()[0], started)],
        "calls": [] if clarify else [{
            "subtask_id": batch["id"], "version": 0, "agent": agent,
            "action": action, "status": "DONE", "target": target,
            "filters": effective, "latency_ms": elapsed, "receipt_id": None,
        }],
    }
    if not clarify:
        record_metric(db, batch["id"], agent, "tool", elapsed, "DONE")
    return reply, context


def scoped_read(db, actor, batch, text, previous, semantic=None):
    city_text = text.removeprefix("查").strip() if text.startswith("查") and not text.startswith("查一下") else text
    if spec := store_city.match(city_text, previous.get("spec")):
        return read_scoped_answer(
            db, actor, batch, spec, store_city.answer, "query_stores",
            "按城市读取可见门店", spec["city"],
        )
    if spec := store_comparison.match(text, previous, semantic=semantic):
        return read_scoped_answer(
            db, actor, batch, spec, store_comparison.answer, "query_store_comparison",
            "核对授权门店比较依据", "当前授权范围",
        )
    return None


def latest_turn_context(db, actor, thread, before=None, *, ops_only=False):
    previous = one(
        db, """SELECT scope_json FROM chat_batches
        WHERE thread_id=:thread AND owner_id=:owner AND state='DONE'
        AND (:before IS NULL OR seq<:before)
        AND (NOT :ops_only OR COALESCE(scope_json->>'$.public_dispatch','false')<>'true')
        ORDER BY seq DESC LIMIT 1""",
        thread=thread, owner=actor.id, before=before, ops_only=ops_only,
    )
    context = decoded(previous["scope_json"]) if previous else {}
    return context if context.get("account_version") == actor.version else {}


def public_turn_context(db, actor, thread, text, last, *, fixed=False):
    if not public_dispatch.permitted(actor):
        return {}
    source = last
    return_topic = public_dispatch_chat.RETURN_TOPIC.search(public_dispatch_chat.norm(text))
    if return_topic or (fixed and last.get("intent") != public_dispatch_chat.INTENT):
        row = one(db, """SELECT scope_json FROM chat_batches WHERE thread_id=:thread AND owner_id=:owner
            AND state='DONE' AND scope_json->>'$.public_dispatch'='true'
            AND scope_json->>'$.intent'='public_dispatch'
            AND scope_json->>'$.account_version'=:version ORDER BY seq DESC LIMIT 1""",
            thread=thread, owner=actor.id, version=str(actor.version))
        if not row or not scope_visible(db, actor, row["scope_json"]):
            return {"spec": {"intent": public_dispatch_chat.INTENT, "missing_reference": True}} if return_topic else {}
        source = decoded(row["scope_json"])
    elif not last.get("public_dispatch") and public_dispatch_chat.matches(text, previous=True):
        if last.get("intent") != general_answer.INTENT and not last.get("query_source"):
            return {}
        # query_source skips social turns and follows the last visible business result.
        before = one(db, "SELECT MAX(seq)+1 AS seq FROM chat_batches WHERE thread_id=:thread", thread=thread)
        row = query_source(db, actor, {"thread_id": thread, "seq": before["seq"]}, scope_visible)
        source = decoded(row["scope_json"]) if row else {}
    return source.get("knowledge", {}) if source.get("public_dispatch") else {}


def previous_skill_context(db, actor, batch):
    source = query_source(db, actor, batch, scope_visible)
    context = decoded(source["scope_json"]) if source else {}
    plan = context.get("plan") or {}
    knowledge = context.get("knowledge") or {}
    spec = knowledge.get("spec") or next(
        (item["spec"] for item in plan.get("steps", []) if item.get("spec")), {}
    )
    calls = context.get("calls", [])
    if not spec and len(calls) == 1 and calls[0]["status"] == "DONE" and calls[0]["action"].startswith(("get_", "analyze_")):
        target = calls[0]["target"]
        spec = {"target": target}
        knowledge = {"spec": spec, "view": {"items": [{"id": target}]}}
    return source, {
        "plan": plan, "knowledge": knowledge, "spec": spec,
        "intent": context.get("intent"),
        "typed_refs": plan.get("typed_refs", {}), "scenario": plan.get("scenario"),
        "view": knowledge.get("view", {}),
    }


def draft_skill(db, actor, batch, metric):
    source, previous = previous_skill_context(db, actor, batch)
    try:
        workflow = field_handoff.draft(db, actor, batch, previous, metric)
        if workflow is None:
            workflow = repeat_fault_workflow.draft(db, actor, batch, previous, metric)
        if (
            workflow is None and dispatch_plan_control.mode() != "off"
            and actor.role in dispatch_plan_control.READ_ROLES
        ):
            workflow = dispatch_workflow.draft(db, actor, batch, metric)
        return (workflow, {}, []) if workflow else None, None
    except semantic_plan.Clarify as clarification:
        context = {"intent": "clarification", "calls": []}
        if clarification.spec:
            context["knowledge"] = {"spec": clarification.spec}
        elif source:
            context["query_source"] = source["id"]
        return None, (str(clarification), context)


def answer_semantic_turn(db, actor, batch, previous, calendar, *, calendar_only=False, mixed_steps=None):
    text = batch["user_text"]
    if not mixed_steps and not semantic_route.should_plan(text, previous, calendar=calendar, calendar_only=calendar_only):
        return False
    steps, usage = [], []

    def metric(agent, mode, elapsed, status):
        record_metric(db, batch["id"], agent, mode, elapsed, status)
        if mode != "tool":
            steps.append(metric_step(agent, mode, elapsed, status))

    metric.usage = usage.append
    if not mixed_steps:
        recent = dialogue_reads.visible_turns(db, actor, batch, scope_visible)
        previous = {**previous, "recent": [
            {"text": turn["user_text"][:180], "subject": decoded(turn["scope_json"]).get("intent")}
            for turn in reversed(recent)
        ], "related_queries": dialogue_reads.related_for_model(db, actor, batch, previous, scope_visible)}
    route = (
        {"kind": "mixed", "steps": mixed_steps} if mixed_steps
        else semantic_route.plan(text, previous, calendar=calendar, record=metric)
    )
    if not route:
        # The regular deterministic and legacy business handlers can still recognize the text.
        return False
    if route["kind"] == "general":
        answer_general_turn(db, actor, batch, routing_steps=steps, routing_usage=usage)
        return True
    replies, calls, references, intents = [], [], [], []
    completed = {}
    context = {}
    for index, item in enumerate(route["steps"], 1):
        if item["kind"] == "calendar":
            reply, details = conversational_answer(db, actor, item["goal"])
        elif item["kind"] == "general":
            question = item["question"]
            reply, status, model_usage, answer_step = complete_general(db, actor, batch, question)
            if model_usage:
                usage.append(model_usage)
            if status == "ok":
                context["general_turn"] = {"text": question, "reply": reply}
            details = {"intent": general_answer.INTENT, "steps": [answer_step]}
        else:
            question = item["question"]
            dependencies = item.get("depends_on", [])
            knowledge = completed.get(dependencies[-1]) if dependencies else None
            if dependencies and not knowledge:
                replies.append("前一步未取得可以继续查询的对象，请补充具体门店或设备。")
                continue
            prior = {**knowledge, "knowledge": knowledge} if knowledge else previous
            try:
                with db.begin_nested():
                    result = scoped_read(db, actor, batch, question, prior, item.get("semantic"))
                    if not result:
                        result = consult(
                            db, actor, {**batch, "user_text": question}, metric, scope_visible, steps,
                            previous=prior.get("knowledge", {}),
                        )
            except SQLAlchemyError as exc:
                if getattr(exc, "connection_invalidated", False):
                    raise
                metric("query", "tool", 0, "BLOCKED")
                context["dialogue_outcome"] = "partial"
                result = ("这一项暂时读不到台账，请稍后重试。", {})
            reply, details = result or (
                "请补充要查询的业务对象或指标。", {"intent": "business_lookup"},
            )
        replies.append(reply)
        if details.get("intent"):
            intents.append(details["intent"])
        steps.extend(details.get("steps", []))
        calls.extend(details.get("calls", []))
        references.extend(details.get("query_refs", []))
        if details.get("calendar"):
            context["calendar"] = details["calendar"]
        if details.get("knowledge"):
            knowledge = details["knowledge"]
            context["knowledge"] = knowledge
            if knowledge.get("view") and not knowledge["view"].get("requires_clarification"):
                completed[str(index)] = knowledge
    if not replies:
        replies.append("你想了解一般概念，还是要查询当前门店的业务数据？")
        context["dialogue_outcome"] = "clarified"
    if context.get("dialogue_outcome"):
        record_metric(db, batch["id"], "router", "dialogue", 0, context["dialogue_outcome"])
    context.update(
        scope_for(db, actor, [], isolated=not references and not calls),
        intent="semantic_read", steps=steps, model_usage=usage, calls=calls,
        query_refs=list(dict.fromkeys(references)),
        turn_plan=turn_plan.answer_plan(*intents).model_dump(),
    )
    save_answer(db, batch, context, "\n\n".join(replies))
    return True


def insert_task(db, batch, index, task):
    execute(
        db,
        """INSERT INTO chat_subtasks(id,batch_id,last_batch_id,thread_id,position,agent,action,target,params_json,status)
        VALUES(:id,:batch,:batch,:thread,:pos,:agent,:action,:target,:params,:status)""",
        id=uuid.uuid4().hex,
        batch=batch["id"],
        thread=batch["thread_id"],
        pos=index,
        agent=task.agent,
        action=task.action,
        target=task.target,
        params=pack(task.params),
        status=task.status,
    )


def repair_turn(db, actor, batch, repair, started):
    if repair.draft.get("state") in {"review", "collect"}:
        repair.draft.setdefault("draft_id", batch["id"])
    context = {
        **scope_for(db, actor, repair.references, isolated=True),
        **({"repair_draft": repair.draft} if repair.draft else {}),
        "intent": "repair_request",
        "steps": [step("核对报修草稿", repair.text.splitlines()[0], started)],
    }
    record_metric(db, batch["id"], "router", "rules", int((perf_counter() - started) * 1000), "routed")
    if repair.task is None:
        save_answer(db, batch, context, repair.text)
        return
    insert_task(db, batch, 0, repair.task)
    context["turn_plan"] = turn_plan.resolve_plan(context, [repair.task]).model_dump()
    execute(
        db,
        "UPDATE chat_batches SET state='EXECUTING',scope_json=:scope,reply_text=:reply WHERE id=:id",
        scope=pack(context), reply=repair.text, id=batch["id"],
    )
    db.commit()


def sop_turn(db, actor, batch, text, topic):
    def clarify(reply):
        context = {**scope_for(db, actor, [], isolated=True), "intent": "clarification", "calls": []}
        save_answer(db, batch, context, reply)

    if not topic:
        clarify("请说明要查的操作规程，例如冷柜温度异常、巡检整改、返修、维保或费用结算。")
        return
    eligibility = topic == "settle" and bool(sop.ELIGIBILITY.search(text))
    codes = tuple(dict.fromkeys(code.upper() for code in entities(text)))
    if len(codes) > 1:
        clarify("请先指定要核对的一条业务记录。")
        return
    target = codes[0] if codes else None
    if eligibility:
        if not target and re.search(r"这单|该单|这张|这笔|这项|上面|刚才", text):
            _, previous = previous_skill_context(db, actor, batch)
            target = previous["spec"].get("target")
            if target and entity_kind(target) not in {"WO", "CI"}:
                target = None
            if not target:
                visible = {
                    item["id"] for item in previous["view"].get("items", [])
                    if item.get("kind") == "finance"
                }
                if not visible:
                    visible.update(field_handoff.previous_keys(previous, "orders"))
                target = next(iter(visible)) if len(visible) == 1 else None
        if target and entity_kind(target) not in {"WO", "CI"}:
            clarify("要核对结算状态，请提供工单号或费用项编号。")
            return
    spec = {"intent": "guide", "topic": topic, "target": target, "eligibility": eligibility}

    def answer(db, actor, spec):
        view = answer_query(db, actor, spec)
        return view["text"], view, view["references"]

    try:
        reply, context = read_scoped_answer(
            db, actor, batch, spec, answer, "query_guide", "查阅运维操作规程",
            target or sop.PROCEDURES[topic].id, agent="guidance",
        )
    except HTTPException as exc:
        if exc.status_code not in {403, 404, 422}:
            raise
        clarify("当前账号无法核对这条业务记录，请核对编号及可见范围。")
        return
    save_answer(db, batch, {**scope_for(db, actor, [], isolated=True), **context}, reply)


def model_answer(db, actor, batch, last_turn, started, routing):
    """Interpret before any free-form query or chat routing. Never execute model-written text."""
    text, bid = batch["user_text"], batch["id"]
    knowledge, refs = last_knowledge(db, actor, batch, scope_visible)
    old = knowledge.get("spec", {})
    if old.get("target") and not old.get("intent"):
        old = {**old, "intent": model_turn.DETAIL.get(old["target"][:2])}
    history = dialogue_reads.visible_turns(db, actor, batch, scope_visible, limit=10)
    # seq is global. Concurrent threads can interleave between two messages here.
    draft = (
        last_turn.get("repair_draft", {})
        if last_turn and scope_visible(db, actor, last_turn)
        else {}
    )
    if draft.get("state") not in ("review", "collect", "relay"):
        draft = {}
    shops = business.list_stores(db, actor)
    summary = {
        "history": [
            {
                "user": item["user_text"][:130],
                "response": (item["reply_text"] or "")[:90],
            }
            for item in reversed(history[:4])
        ],
        "previous": {
            key: old[key]
            for key in (
                "intent",
                "target",
                "store_id",
                "period",
                "category",
                "status",
                "detail",
                "priority",
                "page",
                "metric",
                "missing",
            )
            if old.get(key)
        },
        "page": knowledge.get("selection_page")
        or [r.get("id") for r in knowledge.get("view", {}).get("items", [])[:10]],
        "draft": {k: v for k, v in draft.items() if k != "draft_id"},
        "text": text,
    }
    if old or draft:
        mentioned = [
            s["name"]
            for s in shops
            if s["id"] in text
            or s["name"] in text
            or (len(s["name"]) >= 3 and s["name"].removesuffix("店") in text)
        ]
        if mentioned:
            summary["matched_store_names"] = mentioned
    steps, usage = routing["steps"], routing["model_usage"]

    def metric(agent, mode, ms, status):
        record_metric(db, bid, agent, mode, ms, status)
        if mode != "tool":
            steps.append(metric_step(agent, mode, ms, status))

    metric.usage = usage.append
    link = None
    error = None
    try:
        recalled = thread_recall.answer(
            db, actor, batch, history, shops, metric, scope_visible, steps
        )
        if recalled:
            reply, details = recalled
            save_answer(
                db, batch,
                {
                    **scope_for(db, actor, [], isolated=True),
                    "steps": steps,
                    "model_usage": usage,
                    **details,
                },
                reply,
            )
            return True
        detached = False
        if draft and summary.get("matched_store_names") and not entities(text):
            purpose = model_turn.select(
                {"本轮": text},
                metric,
                "用户当前希望做什么？如果暂时保留报修信息同时要求另查台账，选插问。放弃、修改、创建、查看草稿选报修。",
                ["插问", "报修", "其他"],
            )
            if purpose == "插问":
                detached = True
                draft = {}
                summary["draft"] = {}
        if not draft:
            grouped = compound_reads.answer(
                db,
                actor,
                batch,
                history,
                shops,
                metric,
                scope_visible,
                steps,
                detached=detached,
            )
            if grouped:
                reply, details = grouped
                save_answer(
                    db,
                    batch,
                    {
                        **scope_for(db, actor, [], isolated=True),
                        "steps": steps,
                        "model_usage": usage,
                        **details,
                    },
                    reply,
                )
                return True
        if len(history) >= 10 and not draft:
            older_draft = read_origins.latest_draft(db, actor, batch, scope_visible)
            if older_draft and all(row["id"] != older_draft["id"] for row in history):
                history = [*history, older_draft]
        menu = topic_link.topics(history, knowledge)
        link = topic_link.resolve(text, menu, knowledge, draft, metric, shops)
        if old and len(mentioned) == 1 and not entities(text) and not draft:
            explicit = topic_link.operation(text, {}, metric)
            if explicit in ("通过巡检", "尚未执行巡检") and old.get("latest"):
                status = compound_reads.choose_metric(text,"ST",metric)
                explicit = {"已通过巡检":"通过巡检","待执行巡检":"尚未执行巡检"}.get(status,explicit)
            if (
                explicit in ("通过巡检", "尚未执行巡检")
                and (old.get("intent") != "inspections" or old.get("latest"))
            ):
                link.decision = model_turn.Decision(**topic_link.TOOLS[explicit])
                link.previous = {}
            if (
                explicit == "设备台账清单及台数"
                and old.get("intent") == "equipment"
                and (old.get("category") or old.get("term"))
            ):
                request = model_turn.select(
                    {"用户消息": text},
                    metric,
                    "本轮明确要求一份新清单还是仅仅替换门店？未指定指标延续旧筛选。",
                    ["新清单", "保持原筛选"],
                )
                if (
                    request == "新清单"
                    and compound_reads.choose_metric(text, "ST", metric) == "设备总数"
                ):
                    link.decision = model_turn.Decision(action="equipment", scope="new")
                    link.previous = {}
        if link.previous is not None:
            knowledge = link.previous
            old = knowledge.get("spec", {})
        decision = link.decision
        if link.draft or link.operation == topic_link.UNAVAILABLE:
            decision = model_turn.Decision(action="clarify")
        if decision is None:
            decision = model_turn.followup(summary, metric)
        if decision is None:
            decision = model_turn.interpret(summary, metric)
            if decision and decision.category and decision.category not in text:
                decision = decision.model_copy(update={"category": ""})
    except model_turn.Clarify as exc:
        error = str(exc)
        decision = None
    context = {
        **scope_for(db, actor, [], isolated=True),
        "calls": [],
        "steps": steps,
        "model_usage": usage,
    }
    if decision is not None:
        context["understanding"] = decision.model_dump(
            exclude_defaults=True, exclude={"issue"}
        )

    def clarify(message):
        context["intent"] = "clarification"
        if draft:
            context["repair_draft"] = (
                {**draft, "state": "collect"}
                if draft.get("state") == "review"
                else draft
            )
            context["query_refs"] = list(repair_request.source_ids(draft))
        elif knowledge:
            context["knowledge"] = knowledge
            context["query_refs"] = refs
        save_answer(db, batch, context, message)
        return True

    if error:
        return clarify(error)
    if link:
        context["requested_read"] = link.operation
        if link.operation == topic_link.UNAVAILABLE:
            return clarify("当前台账没有足够证据，无法核实这一说法，请提供可查的原始记录或编号。")
    if decision is None:
        return clarify("暂时无法解析这条消息。本轮没有执行业务操作，请稍后重试。")
    action = decision.action
    if old.get("intent") in model_turn.READS.values() and action in (
        "conversation",
        "clarify",
        "specialist",
    ):
        if not summary.get("matched_store_names") and model_turn.unmatched_store(
            text, []
        ):
            return clarify(
                "当前授权范围内找不到指定门店，请核对门店名称、编号和访问权限。"
            )
    if decision.task == "recall":
        candidates = dialogue_reads.older_queries(
            db, actor, batch, None, set(), scope_visible
        )
        if not candidates:
            return clarify("这个会话中没有找到仍可引用的查询。")
        options = {str(i): candidate for i, candidate in enumerate(candidates, 1)}
        choice = model_turn.select(
            {
                "queries": {
                    i: {"question": c[2], "domain": c[1]["intent"]}
                    for i, c in options.items()
                },
                "text": text,
            },
            metric,
            "选择本轮提到的旧查询编号。根据对象和业务内容选择，不确定或均不相关选0。",
            ["0", *options],
        )
        if choice not in options:
            return False
        spec = {**options[choice][1], "page": 0}
        if spec["intent"] == "maintenance":
            return False
        reply, details = consult(
            db,
            actor,
            batch,
            metric,
            scope_visible,
            steps,
            previous=knowledge,
            query_spec=spec,
            at=batch["created_at"],
        )
        context.update(details)
        save_answer(db, batch, context, reply)
        return True
    if (
        action in ("new_repair", "edit_repair", "cancel_draft")
        and decision.task == "workflow"
    ):
        decision = decision.model_copy(update={"task": "single"})
    if decision.task in ("completed_devices", "completed_rounds"):
        decision = decision.model_copy(update={"action": "orders"})
        action = decision.action
    if (
        action == "specialist"
        or decision.task not in ("single", "completed_devices", "completed_rounds")
        or len(entities(text)) > 1
        or (action == "fees" and any(entity_kind(code) == "CI" for code in entities(text)))
        or len(query_period.mentioned_periods(text)) > 1
    ):
        return False
    if action == "conversation":
        answer_general_turn(db, actor, batch, routing_steps=steps, routing_usage=usage)
        return True
    if action == "clarify" and not link.draft:
        return clarify("请补充想查的业务对象或希望调整的条件。")
    try:
        if link.draft or action in ("new_repair", "edit_repair", "cancel_draft"):
            if link.draft:
                preview = topic_link.review(db, actor, batch, link.draft)
            else:
                if action == "new_repair":
                    decision = model_turn.ground_issue(text, decision, metric)
                preview = model_turn.edit_draft(db, actor, text, decision, draft, shops)
            if preview.draft.get("state") in {"review", "collect"}:
                preview.draft.setdefault("draft_id", bid)
            context.update(
                intent="repair_request",
                repair_draft=preview.draft,
                query_refs=list(preview.references),
            )
            steps.append(step("核对报修草稿", preview.text.splitlines()[0], started))
            save_answer(db, batch, context, preview.text)
            return True
        if action == "guide":
            return False
        if action == "detail" and entities(text) and not decision.index and not link.decision:
            return False
        if (
            old.get("missing")
            or old.get("lookup_candidates")
            or old.get("store_candidates")
        ):
            return False
        if old.get("intent") == "analytics":
            old = dialogue_reads._historical_spec({"knowledge": knowledge})
        if old.get("intent") in (
            "repair_ranking",
            "equipment_ranking",
            "fault_rate_ranking",
            "store_comparison",
            "store_status",
        ):
            return False
        query = model_turn.read_spec(
            db, actor, text, decision, {**knowledge, "spec": old}, shops
        )
        if not query:
            return False
        spec, page = query
        if link.operation == topic_link.LIVE and not spec.get("target", "").startswith("EQ"):
            return clarify("系统未接入实时监测，无法确认设备当前状态。请提供具体设备编号以查询历史巡检。")
        if spec["intent"] == "maintenance":
            reply, details = consult(
                db,
                actor,
                {**batch, "user_text": "查询维保记录"},
                metric,
                scope_visible,
                steps,
                previous={"spec": spec},
                at=batch["created_at"],
            )
        else:
            reply, details = consult(
                db,
                actor,
                batch,
                metric,
                scope_visible,
                steps,
                previous=knowledge,
                query_spec=spec,
                at=batch["created_at"],
            )
        if page and "knowledge" in details:
            details["knowledge"]["selection_page"] = page
            details["query_refs"] = list(
                dict.fromkeys([*details.get("query_refs", []), *page])
            )
        if link.operation == topic_link.LIVE:
            reply = "系统未接入实时监测，无法确认设备此刻的读数或运行状态。以下仅为历史巡检记录。\n" + reply
            details["evidence"] = [reply]
        read_origins.mark_revision(history,text,details,metric)
        context.update(scope_for(db, actor, entities(text)), **details)
        save_answer(db, batch, context, reply)
        return True
    except model_turn.Clarify as exc:
        return clarify(str(exc))
    except HTTPException as exc:
        if exc.status_code not in (403, 404, 422):
            raise
        return clarify("当前账号无法核对该对象，请确认编号和门店权限。")


def initialize_plan(db, actor, batch):
    started = perf_counter()
    text, bid = batch["user_text"], batch["id"]
    saved_scope = decoded(batch["scope_json"])
    if saved_scope.get("source_hint"):
        reply = "当前数据源是鲜域运维。" + (
            "查台南公开派工，请在右上角的数据源选择“台南市 1999 热线”。" if public_dispatch.permitted(actor)
            else "当前账号可以查询授权范围内的门店工单、设备和巡检记录。"
        )
        save_answer(db, batch, {**scope_for(db, actor, [], isolated=True), "intent": "source_help",
                                "steps": [step("核对当前数据源", reply, started)], "calls": []}, reply)
        return
    if saved_scope.get("public_dispatch"):
        if saved_scope.get("data_source") == PUBLIC:
            social = conversational_intent(text, saved_scope.get("previous_calendar"))
            fixed_reply = public_dispatch_chat.source_reply(text, social)
            if fixed_reply or social:
                if fixed_reply:
                    reply = fixed_reply
                    context = {"intent": social if isinstance(social, str) else "source_help",
                               "steps": [step("核对热线数据源", reply, started)], "calls": []}
                else:
                    reply, context = conversational_answer(db, actor, social)
                save_answer(db, batch, {**scope_for(db, actor, [], isolated=True), **context, "public_dispatch": True}, reply)
                return
        reply, spec, view, queried = public_dispatch_chat.answer(
            db, actor, text, saved_scope.get("public_previous", {}), saved_scope.get("public_recent", ()))
        elapsed = int((perf_counter() - started) * 1000)
        context = {**scope_for(db, actor, [], isolated=True), "intent": public_dispatch_chat.INTENT,
                   "public_dispatch": True, "knowledge": {"spec": spec, "view": view},
                   "steps": [step("查询台南公开派工" if queried else "核对查询条件", reply.splitlines()[0], started)],
                   "calls": []}
        if queried:
            context["calls"].append(dict(subtask_id=bid, version=0, agent="query", action=public_dispatch_chat.ACTION,
                status="DONE", target=spec.get("case_no", "台南公开派工"), filters=spec,
                latency_ms=elapsed, receipt_id=None))
            record_metric(db, bid, "query", "tool", elapsed, "DONE")
        save_answer(db, batch, context, reply)
        return
    if mode := cancellation_mode(text):
        reply, commands = cancel_pending(db, actor, batch, mode)
        context = {
            **scope_for(db, actor, [], isolated=True),
            "turn_plan": turn_plan.task_plan(commands).model_dump(),
            "calls": [], "steps": [step("取消待补充任务" if commands else "核对待办", reply)],
        }
        record_metric(db, bid, "router", "rules", int((perf_counter()-started)*1000), "routed")
        save_answer(db, batch, context, reply)
        return
    _, previous = previous_skill_context(db, actor, batch)
    control = text.strip(repair_request.TRIM)
    if repair_request.CONFIRM.fullmatch(control) or repair_request.CANCEL.fullmatch(control):
        repair_turn(db, actor, batch, repair_request.advance(db, actor, batch), started)
        return
    last_turn = latest_turn_context(db, actor, batch["thread_id"], batch["seq"], ops_only=saved_scope.get("data_source") == OPS)
    calendar = last_turn.get("calendar")
    # Explicit protocol controls and pending workflow selections keep their original validation.
    protected = (conversational_intent(text, calendar) or CONFIRM.fullmatch(text)
                 or PREVIEW.fullmatch(control) or text.rstrip("。！! ") == "确认刚才的处置单"
                 or previous["plan"].get("state") in ("waiting_choice", "awaiting_confirmation")
                 or pending_for(db, actor, batch["thread_id"]))
    routing = {"steps": [], "model_usage": []}
    if not protected and model_answer(db, actor, batch, last_turn, started, routing):
        return
    if (topic := sop.match(text)) is not None:
        sop_turn(db, actor, batch, text, topic)
        return
    if intent := conversational_intent(text, calendar):
        reply, details = conversational_answer(db, actor, intent)
        context = {**scope_for(db, actor, [], isolated=bool(details.get("calendar"))), **details}
        for call in context["calls"]:
            elapsed = int((perf_counter() - started) * 1000)
            call.update(subtask_id=bid, version=0, latency_ms=elapsed)
            record_metric(db, bid, call["agent"], "tool", elapsed, call["status"])
        source = query_source(db, actor, batch, scope_visible) if "knowledge" not in context else None
        if source:
            saved = decoded(source["scope_json"])
            if saved.get("knowledge") or saved.get("plan", {}).get("typed_refs") or any(c["action"].startswith(("get_", "analyze_")) and c["status"] == "DONE"
                                             for c in saved.get("calls", [])):
                context["query_source"] = source["id"]
        record_metric(db, bid, "router", "rules", int((perf_counter()-started)*1000), "routed")
        save_answer(db, batch, context, reply)
        return
    reminder = conversation_plan.reminder_turn(text, previous.get("knowledge"))
    reminder_turn = reminder or conversation_plan.CANCEL_REMINDER.fullmatch(text)
    if not reminder_turn and dialogue_reads.early_read(text, previous.get("spec")):
        read_steps = []

        def record_read(agent, mode, ms, status):
            record_metric(db, bid, agent, mode, ms, status)
            if mode != "tool":
                read_steps.append(metric_step(agent, mode, ms, status))

        read = dialogue_reads.answer(db, actor, batch, previous.get("knowledge", {}), scope_visible, record_read, read_steps)
        if read:
            reply, details = read
            outcome = details.get("dialogue_outcome")
            if outcome == "clarified" and last_turn.get("dialogue_outcome") in {"clarified", "repeat_clarification"}:
                outcome = "repeat_clarification"
            elif re.match(r"(?:我说的是|我指的是|不是|改查|改成)", text):
                outcome = "corrected"
            if outcome:
                details["dialogue_outcome"] = outcome
                record_read("router", "dialogue", 0, outcome)
            context = {
                **scope_for(db, actor, entities(text)), **details, "steps": read_steps,
                "turn_plan": turn_plan.answer_plan(*details.get("intents", [details.get("intent")])).model_dump(),
            }
            save_answer(db, batch, context, reply)
            return
    if not reminder_turn and (mixed_steps := semantic_route.independent_read_and_chat(text)):
        answer_semantic_turn(db, actor, batch, {}, calendar, mixed_steps=mixed_steps)
        return
    if not reminder_turn and general_answer.is_general(
        text, explicit_only=last_turn.get("intent") != general_answer.INTENT or store_city.clear_city_followup(text),
    ):
        answer_general_turn(db, actor, batch)
        return
    if not reminder_turn and answer_semantic_turn(db, actor, batch, previous, calendar, calendar_only=True):
        return
    clauses = [part for part in conversation_plan.SEPARATOR.split(text) if part.strip(" ，,。？！!?")]
    if not reminder_turn and len(clauses) <= 1:
        if result := scoped_read(db, actor, batch, text, previous):
            reply, context = result
            save_answer(db, batch, {**scope_for(db, actor, []), **context}, reply)
            return
    prior = previous["spec"]
    if not prior and previous["intent"] != general_answer.INTENT and (POSITIVE.search(text) or NEGATIVE.search(text)):
        prior = {"intent": STORE_STATUS}
    if not reminder_turn and general_answer.is_general(text, prior=prior.get("status_context") or prior):
        if not answer_semantic_turn(db, actor, batch, previous, calendar):
            answer_general_turn(db, actor, batch)
        return
    command = conversation_plan.control(db, actor, batch, scope_visible)
    handled, reply, references, followup_plan, controls = (
        (False, None, [], None, []) if command or reminder else prepare_followup(db, actor, batch, text)
    )
    steps = [
        *routing.get("steps", []),
        step("确认当前身份", f"{actor.name} · {ROLES.get(actor.role, '运维岗位')}"),
        step(
            "检查待处理任务",
            "已匹配本次补充或更正。" if handled else "本轮按新请求解析。",
            started,
        ),
    ]
    shift_actions = []
    model_usage = routing.get("model_usage", [])
    planned = []
    query_context = (
        {"plan": followup_plan, "query_refs": references, "calls": []}
        if followup_plan
        else {}
    )
    if not handled:

        def metric(agent, mode, ms, status):
            record_metric(db, bid, agent, mode, ms, status)
            if mode != "tool":
                steps.append(metric_step(agent, mode, ms, status))

        metric.usage = model_usage.append
        confirm = CONFIRM.fullmatch(text)
        if command is not None:
            planned, reply, query_context = command
            if not query_context.get("plan_source"):
                query_context["turn_plan"] = turn_plan.task_plan([]).model_dump()
        elif PREVIEW.fullmatch(text.strip("？?。！! ")):
            reply, shift_actions, references = build_brief(db, actor, metric)
            steps.append(
                step(
                    "整理值班处置单",
                    f"引用 {len(references)} 个业务编号，准备 {len(shift_actions)} 项待确认动作。",
                )
            )
            planned = []
            query_context["turn_plan"] = turn_plan.task_plan([turn_plan.StartFlow(flow="shift_brief")]).model_dump()
            if shift_actions:
                reply += f"\n可执行 {len(shift_actions)} 项。回复「确认执行处置单 {bid[:10]}」即可办理。"
        elif confirm or text.rstrip("。！! ") == "确认刚才的处置单":
            planned, reply, references, source_id = confirm_shift_plan(
                db, actor, batch, confirm[1] if confirm else None, scope_visible
            )
            query_context["turn_plan"] = turn_plan.task_control("confirm_task", source_id).model_dump()
            steps.append(
                step(
                    "核对处置单",
                    f"核对原预览及确认记录，本轮准备执行 {len(planned)} 项。",
                )
            )
        else:
            if reminder:
                draft, result = conversation_plan.draft_reminder(db, actor, batch, previous["knowledge"], metric, *reminder)
            else:
                compound = semantic_plan.draft_order_and_guide(batch)
                draft, result = ((compound, {}, []), None) if compound else draft_skill(db, actor, batch, metric)
            if not reminder and draft is None and result is None:
                status_turn = semantic_plan.status_reads(db, actor, batch, scope_visible, metric, steps)
                if status_turn is None:
                    if answer_semantic_turn(db, actor, batch, previous, calendar):
                        return
                    draft = conversation_plan.draft(db, actor, batch, scope_visible)
                    result = None
                else:
                    draft, result = status_turn
                if status_turn is None and draft is None:
                    try:
                        draft = semantic_plan.draft_reads(db, actor, batch, scope_visible, metric)
                    except semantic_plan.Clarify as clarification:
                        result = str(clarification), {"intent": "clarification", "calls": []}
            if draft is not None:
                plan, previous, refs = draft
                planned = []
                query_context = {
                    "plan": plan,
                    "origin_knowledge": previous,
                    "knowledge": previous,
                    "query_refs": refs,
                    "calls": [],
                }
                reply = "已生成任务计划，正在执行查询。"
            elif result is None:
                result = consult(db, actor, batch, metric, scope_visible, steps)
            if draft is None and result is None:
                planned, reply = plan_new(text, metric)
                steps.append(
                    step(
                        "解析业务任务",
                        "、".join(ACTIONS.get(t.action, "业务操作") for t in planned)
                        or reply
                        or "等待补充信息。",
                    )
                )
                planned, preview, reply = conversation_plan.bind_explicit_orders(
                    db, actor, batch, planned, reply
                )
                if preview:
                    query_context = {
                        "plan": preview,
                        "query_refs": [
                            x["id"]
                            for s in preview["steps"]
                            for x in s.get("frozen", [])
                        ],
                        "calls": [],
                    }
            elif draft is None:
                planned = []
                reply, query_context = result
    context = scope_for(db, actor, [*entities(text), *references])
    context.update(query_context)
    if handled:
        slot = turn_plan.slot_for(references[0], context["references"]) if controls and references else None
        context["turn_plan"] = turn_plan.task_plan([*([slot] if slot else []), *controls]).model_dump()
    elif "turn_plan" not in context:
        context["turn_plan"] = turn_plan.resolve_plan(
            context, planned, task_needs_input=explicit_command(text),
        ).model_dump()
    for index, task in enumerate(planned):
        insert_task(db, batch, index, task)
    if model_usage:
        context["model_usage"] = model_usage
    context["steps"] = steps
    if reply and not context.get("evidence"):
        context["evidence"] = [reply.split("\n", 1)[0]]
    if shift_actions:
        context["shift_actions"] = shift_actions
        context["shift_claim"] = None
    execute(
        db,
        "UPDATE chat_batches SET state=:state,scope_json=:scope,reply_text=:reply WHERE id=:id",
        state="PLAN_RUNNING" if "plan" in context else "EXECUTING",
        scope=pack(context),
        reply=reply,
        id=bid,
    )
    record_metric(
        db, bid, "router", "rules", int((perf_counter() - started) * 1000), "routed"
    )
    db.commit()


def finish_batch(db, actor, batch, *, defer=False):
    if batch["state"] == "PLANNING":
        initialize_plan(db, actor, batch)
        batch = one(db, "SELECT * FROM chat_batches WHERE id=:id", id=batch["id"])
    if batch["state"] == "DONE":
        return
    if batch["state"] == "PLAN_RUNNING":
        if not defer:
            conversation_plan.advance(
                db,
                actor,
                batch,
                scope_visible,
                lambda a, m, ms, s: record_metric(db, batch["id"], a, m, ms, s),
            )
        return
    if defer and decoded(batch["scope_json"]).get("plan_source"):
        return
    dispatch_confirmation = decoded(batch["scope_json"]).get("dispatch_confirmation")
    tasks = rows(
        db,
        """SELECT * FROM chat_subtasks WHERE last_batch_id=:batch AND status='READY'
                     ORDER BY position""",
        batch=batch["id"],
    )
    for task in tasks:
        started = perf_counter()
        rid = None
        task_steps = []
        try:
            actor = actor_by_id(
                db, actor.id, lock=task["action"] in {"dispatch", "urge"}
            )
            current = one(
                db, "SELECT scope_json FROM chat_batches WHERE id=:id", id=batch["id"]
            )
            require(scope_visible(db, actor, current["scope_json"]), "授权范围已变更。")
            if (decoded(current["scope_json"]).get("plan_source") and task["action"] in {"dispatch", "urge"}
                    and not stored_receipt(db, actor, task)):
                conversation_plan.validate_claimed_task(db, actor, batch, task, scope_visible)
            if (
                task["action"] in {"dispatch", "urge"}
                and not decoded(current["scope_json"]).get("plan_source")
                and not stored_receipt(db, actor, task)
            ):
                shift_claim = one(
                    db,
                    """SELECT id FROM chat_batches WHERE thread_id=:tid AND owner_id=:uid
                    AND JSON_UNQUOTE(JSON_EXTRACT(scope_json,'$.shift_claim'))=:claim LIMIT 1""",
                    tid=batch["thread_id"],
                    uid=actor.id,
                    claim=batch["id"],
                )
                require(
                    shift_claim,
                    "该任务缺少已确认的预览，请重新发送工单编号和办理要求。",
                )
            task_steps.append(
                step(
                    "复核工具权限",
                    f"{ACTIONS.get(task['action'], '业务操作')} · {task['target']}",
                )
            )
            state = WORKFLOW.invoke(
                {"db": db, "actor": actor, "task": task, "steps": task_steps},
                {"recursion_limit": 4},
            )
            result, rid = state["result"]
            status = "DONE"
        except HTTPException as exc:
            # Release any pending locks / uncommitted idempotency inserts from denied business operations.
            db.rollback()
            if exc.status_code == 404:
                if task["action"] == "report" and decoded(current["scope_json"]).get("repair_draft"):
                    status, result = "BLOCKED", "原设备已不可用。已保留报修草稿，请重新核对设备。"
                elif dispatch_confirmation:
                    status, result = "BLOCKED", "原工单已不可用，请重新生成派工建议。"
                else:
                    status, result = (
                        "NEEDS_CORRECTION",
                        f"未找到 {task['target']}，请核对并重新输入该编号。",
                    )
            elif exc.status_code == 401:
                raise
            else:
                status, result = "BLOCKED", f"{task['target']}：{exc.detail}"
        execute(
            db,
            """UPDATE chat_subtasks SET status=:status,result_text=:txt,receipt_id=:rid WHERE id=:id""",
            status=status,
            txt=result,
            rid=rid,
            id=task["id"],
        )
        elapsed = int((perf_counter() - started) * 1000)
        record_metric(db, batch["id"], task["agent"], "tool", elapsed, status)
        # Every input turn owns its immutable attempt evidence, even when a correction
        # subsequently changes the live target of the same logical subtask.
        scope = decoded(
            one(db, "SELECT scope_json FROM chat_batches WHERE id=:id", id=batch["id"])[
                "scope_json"
            ]
        )
        scope.setdefault("calls", []).append(
            {
                "subtask_id": task["id"],
                "version": task["target_version"],
                "agent": task["agent"],
                "action": task["action"],
                "target": task["target"],
                "status": status,
                "latency_ms": elapsed,
                "receipt_id": rid,
            }
        )
        task_steps.append(
            step("取得工具结果", recorded_call(scope["calls"][-1]), started)
        )
        scope.setdefault("steps", []).extend(task_steps)
        scope.setdefault("evidence", []).append(
            result or recorded_call(scope["calls"][-1])
        )
        execute(
            db,
            "UPDATE chat_batches SET scope_json=:scope WHERE id=:id",
            scope=pack(scope),
            id=batch["id"],
        )
        db.commit()
    final = one(db, "SELECT reply_text FROM chat_batches WHERE id=:id", id=batch["id"])
    replies = [final["reply_text"]] if final["reply_text"] else []
    results = rows(
        db,
        "SELECT result_text FROM chat_subtasks WHERE last_batch_id=:id ORDER BY position",
        id=batch["id"],
    )
    replies.extend(r["result_text"] for r in results if r["result_text"])
    origin = decoded(batch["scope_json"]).get("plan_source")
    if origin:
        conversation_plan.settle_confirmation(db, batch, origin)
    execute(
        db,
        "UPDATE chat_batches SET state='DONE',reply_text=:reply WHERE id=:id",
        reply="\n".join(replies),
        id=batch["id"],
    )
    db.commit()


def own_thread(db, actor, thread_id):
    row = one(
        db,
        "SELECT * FROM chat_threads WHERE id=:id AND owner_id=:uid AND deleted_at IS NULL",
        id=thread_id,
        uid=actor.id,
    )
    require(row, "会话不存在。", 404)
    return row


def history_page(db, actor, thread_id, limit, before_seq):
    if limit is None:
        return rows(db, "SELECT * FROM chat_batches WHERE thread_id=:id AND owner_id=:uid ORDER BY seq",
                    id=thread_id, uid=actor.id), None
    visible, cache = [], {}
    cursor = before_seq if before_seq is not None else 9223372036854775807
    while len(visible) <= limit:
        candidates = rows(db, """SELECT * FROM chat_batches
            WHERE thread_id=:id AND owner_id=:uid AND seq<:before ORDER BY seq DESC LIMIT :window""",
                          id=thread_id, uid=actor.id, before=cursor, window=limit + 1)
        visible.extend(row for row in candidates if scope_visible(db, actor, row["scope_json"], cache))
        if len(candidates) <= limit:
            break
        cursor = candidates[-1]["seq"]
    selected = visible[:limit]
    return list(reversed(selected)), selected[-1]["seq"] if len(visible) > limit else None


def current_plans(db, actor, thread_id, now, latest):
    """Keep a current plan available when its original turn has scrolled out."""
    cache = {}
    if latest is None:
        cursor = 9223372036854775807
        while latest is None:
            candidates = rows(db, """SELECT id,seq,scope_json,created_at FROM chat_batches
                WHERE thread_id=:id AND owner_id=:uid AND seq<:cursor AND JSON_CONTAINS_PATH(scope_json,'one','$.plan')
                ORDER BY seq DESC LIMIT 20""", id=thread_id, uid=actor.id, cursor=cursor)
            for row in candidates:
                if scope_visible(db, actor, row["scope_json"], cache):
                    latest = conversation_plan.expose(decoded(row["scope_json"])["plan"], row["created_at"], now)
                    if latest["state"] not in {"running", "waiting_choice", "awaiting_confirmation"}:
                        latest = None
                    return latest, current_shift_plan(db, actor, thread_id, now, cache)
            if len(candidates) < 20:
                break
            cursor = candidates[-1]["seq"]
    return latest, current_shift_plan(db, actor, thread_id, now, cache)


def current_shift_plan(db, actor, thread_id, now, cache):
    candidates = rows(db, """SELECT id,seq,user_text,created_at,scope_json,state FROM chat_batches
        WHERE thread_id=:id AND owner_id=:uid AND created_at>:active
        AND JSON_CONTAINS_PATH(scope_json,'one','$.shift_actions')
        ORDER BY seq""", id=thread_id, uid=actor.id, active=now - timedelta(hours=2))
    allowed = {r["id"] for r in candidates if scope_visible(db, actor, r["scope_json"], cache)}
    sequence = []
    for row in candidates:
        sequence.append(row)
        if "shift_claim" not in decoded(row["scope_json"]):
            following = one(db, """SELECT id,seq,user_text,created_at,scope_json,state FROM chat_batches
                WHERE thread_id=:id AND owner_id=:uid AND seq>:seq ORDER BY seq LIMIT 1""",
                            id=thread_id, uid=actor.id, seq=row["seq"])
            if following:
                sequence.append(following)
    return latest_shift_plan(sequence, allowed, now)


def history_view(db, actor, thread_id, *, limit=None, before_seq=None):
    actor = actor_by_id(db, actor.id)
    thread = own_thread(db, actor, thread_id)
    source, mixed = thread_source(db, actor, thread)
    batches, older = history_page(db, actor, thread_id, limit, before_seq)
    page_params = {f"page{i}": batch["id"] for i, batch in enumerate(batches)} if limit is not None else {}
    page_filter = "(" + ",".join(":" + name for name in page_params) + ")" if page_params else "(NULL)"
    receipt_filter = f" AND s.last_batch_id IN {page_filter}" if limit is not None else ""
    metric_filter = f" AND b.id IN {page_filter}" if limit is not None else ""
    receipts = rows(
        db,
        f"""SELECT r.*,s.last_batch_id FROM receipts r JOIN chat_subtasks s ON s.id=r.subtask_id
                  WHERE r.thread_id=:id AND r.actor_id=:uid{receipt_filter} ORDER BY s.position,r.id""",
        id=thread_id,
        uid=actor.id,
        **page_params,
    )
    cards = defaultdict(list)
    for rec in receipts:
        if visible_receipt(db, actor, rec):
            cards[rec["last_batch_id"]].append(
                receipt_view({k: v for k, v in rec.items() if k != "last_batch_id"})
            )
    messages, calls, allowed = [], [], set()
    latest_task_plan = None
    metrics = rows(
        db,
        f"""SELECT m.batch_id,m.agent,m.mode,m.elapsed_ms AS latency_ms,m.status FROM chat_metrics m
                    JOIN chat_batches b ON b.id=m.batch_id WHERE b.thread_id=:id{metric_filter} ORDER BY m.id""",
        id=thread_id,
        **page_params,
    )
    batch_metrics = defaultdict(list)
    for metric in metrics:
        batch_metrics[metric["batch_id"]].append(metric)
    visibility_cache = {}
    now = now_business(db)
    for b in batches:
        if not scope_visible(db, actor, b["scope_json"], visibility_cache):
            continue
        allowed.add(b["id"])
        context = decoded(b["scope_json"])
        routing_view = {"turn_plan": context["turn_plan"]} if "turn_plan" in context else {}
        task_plan = (
            conversation_plan.expose(context["plan"], b["created_at"], now)
            if context.get("plan")
            else None
        )
        if task_plan:
            for step, saved in zip(task_plan["steps"], context["plan"]["steps"]):
                if saved.get("kind") == "field_record" and saved.get("status") == "done":
                    step.update(field_handoff.refresh_step(db, actor, saved, step))
                elif saved.get("spec") and step.get("items"):
                    step.update(archived_view(db, actor, step, saved["spec"], context.get("query_refs", ())))
            latest_task_plan = task_plan
        calls.extend(
            {"batch_id": b["id"], **attempt}
            for attempt in decoded(b["scope_json"]).get("calls", [])
        )
        messages.append(
            {
                "id": b["id"] + "-user",
                "role": "user",
                "text": b["user_text"],
                "created_at": b["created_at"],
            }
        )
        if b["reply_text"]:
            view = (
                context.get("knowledge", {}).get("view")
                if any(
                    c["action"].startswith("query_") and c["status"] == "DONE"
                    for c in context.get("calls", [])
                )
                else None
            )
            if view and not task_plan:
                view = archived_view(db, actor, view, context["knowledge"].get("spec"), context.get("query_refs", ()))
            view = context.get("combined_view") or view
            messages.append(
                {
                    "id": b["id"] + "-reply",
                    "role": "assistant",
                    "text": "\n".join(
                        s["text"] for s in task_plan["steps"] if s.get("text")
                    )
                    if task_plan and (task_plan["state"] == "expired" or task_plan.get("scenario") == "field_handoff")
                    else b["reply_text"],
                    **({"plan": task_plan} if task_plan else {}),
                    **({"query_result": view} if view is not None else {}),
                    **routing_view,
                    **({"intent": context["intent"]} if context.get("intent") else {}),
                    **({"model_usage": context["model_usage"]} if context.get("model_usage") else {}),
                    **execution_view(context, batch_metrics[b["id"]]),
                    "created_at": b["created_at"],
                }
            )
        for card in cards[b["id"]]:
            messages.append(
                {
                    "id": card["id"],
                    "role": "system",
                    "text": card["message"],
                    "receipt": card,
                    **routing_view,
                    **execution_view(context, batch_metrics[b["id"]], receipt=card),
                    "created_at": card["created_at"],
                }
            )
    pending = [
        {k: s[k] for k in ("id", "target", "action", "status")}
        for s in pending_for(db, actor, thread_id)
    ]
    if limit is not None:
        latest_task_plan, latest_plan = current_plans(db, actor, thread_id, now, latest_task_plan if before_seq is None else None)
    else:
        latest_plan = latest_shift_plan(batches, allowed, now)
    return {
        "thread_id": thread_id,
        "data_source": source, "mixed_sources": mixed,
        "shift_plan": latest_plan,
        "plan": latest_task_plan,
        "messages": messages,
        "pending": pending,
        "tool_calls": calls,
        "metrics": [m for m in metrics if m["batch_id"] in allowed],
        **({"pagination": {"before_seq": older, "limit": limit}} if limit is not None else {}),
    }


def thread_summaries(db, actor, *, thread_id=None, data_source=None):
    can_public = public_dispatch.permitted(actor)
    data = rows(
        db,
        """SELECT t.id, t.updated_at, t.data_source, t.mixed_sources, LEFT(TRIM(b.user_text), 120) AS preview,
                  b.scope_json->>'$.intent' AS intent,
                  (t.data_source IS NULL AND (
                   COALESCE(JSON_LENGTH(b.scope_json,'$.calls'),0)>0
                   OR JSON_CONTAINS_PATH(b.scope_json,'one','$.plan','$.shift_actions','$.repair_draft','$.knowledge.spec')
                   OR JSON_TYPE(b.scope_json->'$.turn_plan.task')='OBJECT' OR b.state<>'DONE'
                   OR EXISTS (SELECT 1 FROM chat_subtasks s WHERE s.batch_id=b.id))) AS has_business,
                  JSON_OBJECT('account_version', b.scope_json->'$.account_version',
                              'public_dispatch', b.scope_json->'$.public_dispatch',
                              'stores', b.scope_json->'$.stores',
                              'references', b.scope_json->'$.references',
                              'query_refs', COALESCE(b.scope_json->'$.query_refs', JSON_ARRAY())) AS visibility
             FROM chat_threads t LEFT JOIN chat_batches b ON b.thread_id=t.id AND b.owner_id=t.owner_id
            WHERE t.owner_id=:uid AND t.deleted_at IS NULL
              AND (:tid IS NULL OR t.id=:tid)
              AND (:can_public OR COALESCE(t.data_source,'')<>:public_source)
              AND (:source IS NULL OR t.data_source IS NULL OR t.data_source=:source)
            ORDER BY t.updated_at DESC, t.id DESC, b.seq""",
        uid=actor.id, tid=thread_id, can_public=can_public, public_source=PUBLIC, source=data_source,
    )
    summaries = {}
    titled = set()
    legacy = defaultdict(set)
    cache = {}
    for row in data:
        tid = row["id"]
        summary = summaries.setdefault(tid, {"id": tid, "updated_at": row["updated_at"], "title": "新会话",
                                             "data_source": row["data_source"], "mixed_sources": bool(row["mixed_sources"] and can_public)})
        if not row["preview"] or (tid in titled and row["data_source"]):
            continue
        scope = decoded(row["visibility"])
        if not scope_visible(db, actor, scope, cache):
            continue
        if not row["data_source"]:
            kind = legacy_turn_source(scope.get("public_dispatch"), row["intent"], row["has_business"])
            if kind:
                legacy[tid].add(kind)
        title = " ".join(row["preview"].split())
        if title and tid not in titled:
            summary["title"] = title[:48] + ("…" if len(title) > 48 else "")
            titled.add(tid)
    for summary in summaries.values():
        if not summary["data_source"]:
            kinds = legacy[summary["id"]]
            summary.update(data_source=PUBLIC if kinds == {PUBLIC} else OPS, mixed_sources=len(kinds) > 1)
    return [s for s in summaries.values() if not data_source or s["data_source"] == data_source]


def thread_source(db, actor, thread):
    if thread["data_source"]:
        if thread["data_source"] == PUBLIC:
            public_dispatch.authorize(actor)
        return thread["data_source"], bool(thread["mixed_sources"] and public_dispatch.permitted(actor))
    summary = thread_summaries(db, actor, thread_id=thread["id"])[0]
    return summary["data_source"], summary["mixed_sources"]


@router.get("/threads")
def threads(db: Session = Depends(get_db), actor: Actor = Depends(current_actor), data_source: DataSource | None = None):
    if data_source == PUBLIC:
        public_dispatch.authorize(actor)
    return thread_summaries(db, actor, data_source=data_source)


@router.get("/threads/{thread_id}")
def history(
    thread_id: str, db: Session = Depends(get_db), actor: Actor = Depends(current_actor),
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
):
    return history_view(db, actor, thread_id, limit=limit or (30 if before_seq is not None else None), before_seq=before_seq)


def lock_name(thread_id):
    return hashlib.sha256(("ops-chat:" + thread_id).encode()).hexdigest()


@contextmanager
def locked_thread(db, thread_id):
    bind = db.get_bind()
    db.close()
    key = lock_name(thread_id)
    # Advisory locks belong to the connection and must survive intermediate tool commits.
    with bind.connect() as connection, Session(bind=connection) as work:
        locked = one(work, "SELECT GET_LOCK(:key,5) AS acquired", key=key)
        require(locked["acquired"] == 1, "该会话有请求正在处理，请稍后重试。", 409)
        try:
            yield work
        finally:
            work.rollback()
            one(work, "SELECT RELEASE_LOCK(:key)", key=key)


class AdvisoryPlanInput(BaseModel):
    expected_version: int = Field(strict=True, ge=1)
    request_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9._:-]+$")


@router.post("/advisories/{advisory_id}/plan")
def start_advisory_plan(
    advisory_id: str,
    payload: AdvisoryPlanInput,
    actor: Annotated[Actor, Depends(current_actor)],
    db: Annotated[Session, Depends(get_db)],
):
    from ops.advisories import require_advisory

    thread_id = uuid.uuid5(uuid.NAMESPACE_URL, actor.id + "\0advisory\0" + payload.request_id).hex
    origin = {"id": advisory_id, "version": payload.expected_version}
    with locked_thread(db, thread_id) as work:
        actor = actor_by_id(work, actor.id, lock=True)
        require(actor.role in dispatch_plan_control.DISPATCH_ROLES, "当前岗位无权生成派工计划。")
        existing = one(
            work, "SELECT thread_id,scope_json FROM chat_batches WHERE owner_id=:uid AND request_id=:req",
            uid=actor.id, req=payload.request_id,
        )
        if existing:
            require(
                existing["thread_id"] == thread_id and decoded(existing["scope_json"]).get("advisory_origin") == origin,
                "相同请求标识已用于其他操作。", 409,
            )
            own_thread(work, actor, thread_id)
            return history_view(work, actor, thread_id)
        require(dispatch_plan_control.mode() != "off", "派工建议功能暂未开放。", 409)
        advisory = require_advisory(work, actor, advisory_id, payload.expected_version, lock=True)
        stamp, batch_id = now_business(work), uuid.uuid4().hex
        item = conversation_plan.new_step("advisory_dispatch", "核对最新工单与派工候选", "dispatch")
        plan = conversation_plan.new_plan({"id": batch_id}, [item])
        plan.update(
            workflow=dispatch_plan_control.WORKFLOW, scenario="advisory_dispatch",
            version=1, selected_candidate_ids=[],
        )
        started = perf_counter()
        refs = dispatch_workflow.scoped_dispatch_suggestions(work, actor, plan, item, advisory["order_ids"])
        require(plan["candidates"], "这条建议目前没有可派工的候选，请查看原单。", 409)
        evidence = advisory["sources"]
        item["sources"] = list({(v["kind"], v["id"]): v for v in [*evidence, *item["sources"]]}.values())
        item["source_total"] = len(item["sources"])
        item["basis"] = [advisory["summary"], advisory["recommendation"]]
        plan["state"] = "awaiting_confirmation"
        context = {
            **scope_for(work, actor, []),
            "intent": "advisory_dispatch", "advisory_origin": origin,
            "plan": plan, "query_refs": sorted(set(refs).union(v["id"] for v in evidence)),
            "steps": [step(item["title"], item["text"].splitlines()[0], started)], "calls": [],
        }
        context["turn_plan"] = turn_plan.resolve_plan(context).model_dump()
        require(scope_visible(work, actor, context), "这条建议的原单范围已变化。", 409)
        execute(
            work, "INSERT INTO chat_threads(id,owner_id,data_source,created_at,updated_at) VALUES(:tid,:uid,'ops',:at,:at)",
            tid=thread_id, uid=actor.id, at=stamp,
        )
        execute(
            work,
            """INSERT INTO chat_batches(id,thread_id,owner_id,request_id,user_text,scope_json,state,created_at,reply_text)
            VALUES(:id,:tid,:uid,:req,:title,:scope,'DONE',:at,:reply) ON DUPLICATE KEY UPDATE id=id""",
            id=batch_id, tid=thread_id, uid=actor.id, req=payload.request_id,
            title=f"查看处置建议 · {advisory['title']}", scope=pack(context), at=stamp, reply=item["text"],
        )
        registered = one(
            work, "SELECT id FROM chat_batches WHERE owner_id=:uid AND request_id=:req FOR UPDATE",
            uid=actor.id, req=payload.request_id,
        )
        require(registered["id"] == batch_id, "相同请求标识已用于其他操作。", 409)
        record_metric(work, batch_id, "dispatch", "tool", int((perf_counter() - started) * 1000), "DONE")
        work.commit()
        return history_view(work, actor, thread_id)


@router.post("/threads/{thread_id}/plans/{plan_id}/control")
def dispatch_plan_action(
    thread_id: str,
    plan_id: str,
    payload: dispatch_plan_control.DispatchPlanControl,
    background_tasks: BackgroundTasks,
    actor: Actor = Depends(current_actor),
    db: Session = Depends(get_db),
):
    require(re.fullmatch(r"[a-f0-9]{32}", thread_id) and re.fullmatch(r"[a-f0-9]{32}", plan_id),
            "当前范围内未找到此派工计划。", 404)
    with locked_thread(db, thread_id) as work:
        actor = actor_by_id(work, actor.id, lock=True)
        thread = own_thread(work, actor, thread_id)
        require(thread["data_source"] != PUBLIC, "台南市 1999 热线只提供公开查询。", 409)
        source = one(
            work, "SELECT * FROM chat_batches WHERE id=:id AND thread_id=:tid AND owner_id=:uid",
            id=plan_id, tid=thread_id, uid=actor.id,
        )
        require(source, "当前范围内未找到此派工计划。", 404)
        batch_id = dispatch_plan_control.apply_control(
            work, actor, source, payload,
            enabled=dispatch_plan_control.mode() == "execute",
            is_expired=conversation_plan.expired(source["created_at"], now_business(work)),
            scope_visible=scope_visible,
        )
        if batch_id:
            background_tasks.add_task(resume_plans, thread_id)
        return history_view(work, actor, thread_id)


class BatchDeleteInput(BaseModel):
    thread_ids: list[Annotated[str, Field(strict=True, pattern=r"^[a-f0-9]{32}$")]] = Field(
        min_length=1, max_length=50
    )


def try_delete_thread(work, owner_id, thread_id):
    params = {"tid": thread_id, "uid": owner_id}
    lookup = "SELECT deleted_at FROM chat_threads WHERE id=:tid AND owner_id=:uid"
    # Check ownership before testing lock contention, including on a foreign busy thread.
    row = one(work, lookup, **params)
    if not row:
        return "unavailable"
    if row["deleted_at"] is not None:
        return "deleted"
    key = lock_name(thread_id)
    if one(work, "SELECT GET_LOCK(:key,0) AS acquired", key=key)["acquired"] != 1:
        return "busy"
    try:
        row = one(work, lookup, **params)
        if not row:
            return "unavailable"
        if row["deleted_at"] is not None:
            return "deleted"
        # The request commits its batch before the background worker takes the lock.
        # Waiting for a human choice/confirmation is already checkpointed as DONE.
        unfinished = one(work, """SELECT id FROM chat_batches
            WHERE thread_id=:tid AND owner_id=:uid AND state!='DONE' LIMIT 1""", **params)
        if unfinished:
            return "busy"
        execute(work, "UPDATE chat_threads SET deleted_at=:at WHERE id=:tid AND owner_id=:uid",
                at=now_business(work), **params)
        work.commit()
        return "deleted"
    finally:
        work.rollback()
        one(work, "SELECT RELEASE_LOCK(:key)", key=key)


def delete_owned_threads(db, owner_id, thread_ids):
    bind = db.get_bind()
    db.close()
    with bind.connect() as connection, Session(bind=connection) as work:
        return [{"id": tid, "status": try_delete_thread(work, owner_id, tid)}
                for tid in dict.fromkeys(thread_ids)]


@router.post("/threads/batch-delete")
def batch_delete_threads(payload: BatchDeleteInput, db: Session = Depends(get_db), actor: Actor = Depends(current_actor)):
    return {"results": delete_owned_threads(db, actor.id, payload.thread_ids)}


@router.delete("/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: str, db: Session = Depends(get_db), actor: Actor = Depends(current_actor)):
    require(re.fullmatch("[a-f0-9]{32}", thread_id), "会话不存在。", 404)
    status = delete_owned_threads(db, actor.id, [thread_id])[0]["status"]
    require(status != "unavailable", "会话不存在。", 404)
    require(status != "busy", "该会话有请求正在处理，请稍后重试。", 409)
    return Response(status_code=204)


def resume_plans(thread_id):
    with engine.connect() as connection, Session(bind=connection) as db:
        key = lock_name(thread_id)
        if not one(db, "SELECT GET_LOCK(:key,0) AS ok", key=key)["ok"]:
            return
        try:
            for batch in rows(
                db,
                """SELECT * FROM chat_batches WHERE thread_id=:tid AND
                    (state='PLAN_RUNNING' OR (state='EXECUTING' AND JSON_CONTAINS_PATH(scope_json,'one','$.plan_source')))
                    ORDER BY seq""",
                tid=thread_id,
            ):
                try:
                    actor = actor_by_id(db, batch["owner_id"])
                    require(
                        scope_visible(db, actor, batch["scope_json"]),
                        "计划授权已变更。",
                    )
                    finish_batch(db, actor, batch)
                except HTTPException as exc:
                    if exc.status_code not in (401, 403):
                        raise
                    db.rollback()
                    context = decoded(batch["scope_json"])
                    if context.get("dispatch_confirmation"):
                        execute(
                            db,
                            """UPDATE chat_subtasks s LEFT JOIN receipts r ON r.subtask_id=s.id
                            AND r.actor_id=:actor AND r.thread_id=:thread
                            SET s.status=IF(r.id IS NULL,'BLOCKED','DONE'),s.receipt_id=r.id,
                            s.result_text=IF(r.id IS NULL,'计划授权已变更，停止办理。',NULL)
                            WHERE s.batch_id=:id AND s.status='READY'""",
                            id=batch["id"], actor=batch["owner_id"], thread=thread_id,
                        )
                        conversation_plan.settle_confirmation(db, batch, context["plan_source"])
                    # Prevent an old authorization from reviving a suspended job.
                    execute(
                        db,
                        "UPDATE chat_batches SET state='DONE',reply_text='计划授权已变更，请重新查询。',"
                        "scope_json=JSON_SET(scope_json,'$.account_version',-1) WHERE id=:id",
                        id=batch["id"],
                    )
                    db.commit()
        finally:
            db.rollback()
            one(db, "SELECT RELEASE_LOCK(:key)", key=key)


@router.post("")
def chat(
    payload: ChatInput,
    background_tasks: BackgroundTasks,
    actor: Actor = Depends(current_actor),
    db: Session = Depends(get_db),
):
    # A first-message retry without a thread ID resolves to exactly the same thread.
    thread_id = (
        payload.thread_id
        or uuid.uuid5(uuid.NAMESPACE_URL, actor.id + "\0" + payload.request_id).hex
    )
    with locked_thread(db, thread_id) as work:
        actor = actor_by_id(work, actor.id)
        if payload.data_source == PUBLIC:
            public_dispatch.authorize(actor)
        stamp = now_business(work)
        if payload.thread_id is None:
            execute(
                work,
                """INSERT INTO chat_threads(id,owner_id,data_source,created_at,updated_at)
                     VALUES(:tid,:uid,:source,:at,:at) ON DUPLICATE KEY UPDATE id=id""",
                tid=thread_id,
                uid=actor.id,
                source=payload.data_source,
                at=stamp,
            )
        thread = own_thread(work, actor, thread_id)
        source = thread["data_source"]
        if payload.data_source:
            inferred, mixed_sources = thread_source(work, actor, thread)
            require(inferred == payload.data_source, "当前会话属于另一个数据源，请切换会话。", 409)
            if not source:
                source = payload.data_source
                execute(work, "UPDATE chat_threads SET data_source=:source,mixed_sources=:mixed WHERE id=:tid",
                        source=source, mixed=mixed_sources, tid=thread_id)
        if source == PUBLIC:
            public_dispatch.authorize(actor)
        last_turn = latest_turn_context(work, actor, thread_id, ops_only=source == OPS)
        public_knowledge = {} if source == OPS else public_turn_context(work, actor, thread_id, payload.text, last_turn, fixed=source == PUBLIC)
        public_previous = public_knowledge.get("spec", {})
        public_turn = source == PUBLIC or (source is None and public_dispatch.enabled() and public_dispatch_chat.matches(payload.text, public_previous))
        if public_turn:
            public_dispatch.authorize(actor)
        source_hint = source == OPS and public_dispatch_chat.matches(payload.text)
        intent = conversational_intent(payload.text, last_turn.get("calendar"))
        reminder = conversation_plan.CANCEL_REMINDER.fullmatch(payload.text) or conversation_plan.reminder_turn(payload.text, last_turn.get("knowledge"))
        mixed = not intent and not reminder and semantic_route.independent_read_and_chat(payload.text)
        isolated = source_hint or public_turn or bool(cancellation_mode(payload.text)) or isinstance(intent, dict) or intent in {"current_time", "business_time"} or (
            not intent and not reminder and not mixed and general_answer.is_general(payload.text)
        )
        existing = one(
            work,
            "SELECT * FROM chat_batches WHERE owner_id=:uid AND request_id=:req",
            uid=actor.id,
            req=payload.request_id,
        )
        if existing:
            require(
                existing["thread_id"] == thread_id
                and existing["user_text"] == payload.text,
                "相同请求标识已用于其他消息。",
                409,
            )
            saved = decoded(existing["scope_json"])
            if payload.data_source:
                require((PUBLIC if saved.get("public_dispatch") else OPS) == payload.data_source,
                        "相同请求标识已用于另一个数据源。", 409)
            isolated = isolated or bool(saved.get("public_dispatch")) or saved.get("intent") == general_answer.INTENT or (
                saved.get("dialogue_routing", {}).get("route") == "conversation"
            )
        else:
            bid = uuid.uuid4().hex
            # Finish older interrupted turns before accepting a new turn for this thread.
            if not isolated:
                for old in rows(
                    work,
                    "SELECT * FROM chat_batches WHERE thread_id=:id AND state!='DONE' ORDER BY seq",
                    id=thread_id,
                ):
                    if scope_visible(work, actor, old["scope_json"]):
                        finish_batch(work, actor, old)
            context = scope_for(work, actor, [] if isolated else entities(payload.text), isolated=isolated)
            if source:
                context["data_source"] = source
            if source_hint:
                context["source_hint"] = True
            if public_turn:
                context.update(public_dispatch=True, public_previous=public_previous,
                               public_recent=[r["id"] for r in public_knowledge.get("view", {}).get("items", [])
                                              if public_previous and r.get("kind") == "public_cases"][:10])
                if last_turn.get("calendar"):
                    context["previous_calendar"] = last_turn["calendar"]
            if payload.viewed_result:
                context["viewed_result"] = payload.viewed_result.model_dump()
            execute(
                work,
                """INSERT INTO chat_batches(id,thread_id,owner_id,request_id,user_text,scope_json,state,created_at)
                     VALUES(:bid,:tid,:uid,:req,:txt,:scope,'PLANNING',:at)
                     ON DUPLICATE KEY UPDATE id=id""",
                bid=bid,
                tid=thread_id,
                uid=actor.id,
                req=payload.request_id,
                txt=payload.text,
                scope=pack(context),
                at=stamp,
            )
            registered = one(work, """SELECT id FROM chat_batches WHERE owner_id=:uid AND request_id=:req FOR UPDATE""",
                             uid=actor.id, req=payload.request_id)
            require(registered["id"] == bid, "相同请求标识已用于其他消息。", 409)
            execute(
                work,
                "UPDATE chat_threads SET updated_at=:at WHERE id=:tid",
                at=stamp,
                tid=thread_id,
            )
            work.commit()
            existing = one(
                work, "SELECT * FROM chat_batches WHERE id=:bid", bid=bid
            )
        if existing["state"] != "DONE":
            require(
                scope_visible(work, actor, existing["scope_json"]),
                "该请求的授权范围已变更。",
            )
            finish_batch(work, actor, existing, defer=payload.async_plan)
        if isolated:
            return history_view(work, actor, thread_id, limit=payload.history_limit)
        pending = rows(
            work,
            """SELECT * FROM chat_batches WHERE thread_id=:tid AND (state='PLAN_RUNNING' OR
            (state='EXECUTING' AND JSON_CONTAINS_PATH(scope_json,'one','$.plan_source'))) ORDER BY seq""",
            tid=thread_id,
        )
        if pending and payload.async_plan:
            background_tasks.add_task(resume_plans, thread_id)
        elif pending:
            for job in pending:
                if scope_visible(work, actor, job["scope_json"]):
                    finish_batch(work, actor, job)
        return history_view(work, actor, thread_id, limit=payload.history_limit)
