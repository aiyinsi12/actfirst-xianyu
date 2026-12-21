"""Resolve two original read clauses. The model may label their dependency only."""

import re

from ops import business
from ops.chat_plan import HUMAN_ONLY, entities, entity_kind, explicit_command, ollama_answer, read_action
from ops.conversation_plan import SEPARATOR, new_plan, new_step
from ops.general_answer import TEXT_TASK
from ops.query_language import procedure_topic
from ops.query_runtime import consult, last_knowledge
from ops.read_intent import Clarify
from ops.store_status import (
    HISTORICAL, INTENT as STORE_STATUS, NEGATIVE, POSITIVE, PRIORITY, resolve_status, status_hint,
)


PAIR = re.compile(
    r"[，,；;。]?\s*(?:另外(?:我还)?(?:想知道|想了解|想问)?|顺(?:带|便)(?:告诉我|问一下|看看)?|还想(?:知道|了解|问)|再说说)"
)
DOMAIN = re.compile(r"设备|门店|报修|工单|巡检|保养|维保|费用|结算|超时|故障|按期")
WRITE = re.compile(
    r"派工|指派|催|建单|报修一下|上报|提交|发布|批准|驳回|入账|修改|删除|执行|确认|取消"
)
REFERENCE = re.compile(r"该店|[这那]家|其中|它|上述|刚才|这笔|那笔")
ACTION = re.compile(r"(?:我确认后|然后|帮我|请|替我)\s*(?:催办|催一下|派工|指派|报修|创建|删除|发布)")
PROCEDURE_SEPARATOR = re.compile(
    r"[，,；;。？！?!\n]+\s*(?:顺便|顺带|另外|然后|再)?\s*"
    r"|\s*(?:顺便|顺带|另外|然后|再(?=说|问|讲|介绍|解释|补充|告诉))\s*"
)
ORDER_READ = re.compile(r"查|看|状态|进度|进展|处理到|办到|修到")


def draft_order_and_guide(batch):
    text = batch["user_text"]
    if re.search(r'["“”‘’「」『』]', text):
        return None
    parts = [part.strip() for part in PROCEDURE_SEPARATOR.split(text) if part.strip()]
    if len(parts) != 2 or any(
        TEXT_TASK.search(part) or explicit_command(part) for part in parts
    ):
        return None
    steps = []
    focus_step = None
    for part in parts:
        codes = entities(part)
        topic = procedure_topic(part)
        if not codes and topic:
            item = new_step("query", "查阅业务规则", "guidance", question=part)
            item["query_spec"] = {"intent": "guide", "topic": topic}
        elif len(codes) == 1 and entity_kind(codes[0]) == "WO" and not topic and ORDER_READ.search(part):
            task = read_action(codes[0], part)
            item = new_step("detail", "读取工单 " + task.target, task.agent)
            item.update(target=task.target, action=task.action)
            focus_step = str(len(steps) + 1)
        else:
            return None
        steps.append(item)
    if {item["kind"] for item in steps} != {"detail", "query"}:
        return None
    plan = new_plan(batch, steps)
    plan["focus_step"] = focus_step
    return plan


def status_reads(db, actor, batch, scope_visible, metric, steps):
    text = batch["user_text"]
    parts = [part.strip(" ，,。?!？！；;") for clause in PAIR.split(text)
             for part in SEPARATOR.split(clause) if part.strip(" ，,。?!？！；;")]
    possible = {"intent": STORE_STATUS}
    if not any(status_hint(part, possible) for part in parts):
        return None
    if HUMAN_ONLY.search(text) or ACTION.search(text) or any(
        explicit_command(re.sub(r"^(?:并且|并|然后|再)\s*", "", part)) for part in parts
    ):
        return None

    previous, refs = last_knowledge(db, actor, batch, scope_visible)
    prior = previous.get("spec", {})
    pending = prior.get("status_clauses")

    def read(question, **kwargs):
        return consult(db, actor, {**batch, "user_text": question}, metric,
                       scope_visible, steps, previous=previous, **kwargs)

    def plan(clauses, overrides=None):
        steps = []
        for index, part in enumerate(clauses):
            item = new_step("query", part, "query", question=part)
            if overrides and index in overrides:
                item["status_spec"] = overrides[index]
            steps.append(item)
        return (new_plan(batch, steps), previous, refs), None

    if len(parts) == 1:
        hint = status_hint(text, prior)
        if pending and hint in ("trading", "operations", "urgent", "inspection"):
            shops = business.list_stores(db, actor)
            try:
                spec = resolve_status(text, {"intent": STORE_STATUS, "missing": "status_basis"}, shops)
            except Clarify as exc:
                return None, (str(exc), {"intent": "clarification", "knowledge": previous,
                                         "query_refs": refs, "calls": []})
            overrides = {}
            for index, part in enumerate(pending):
                if status_hint(part) == "ambiguous":
                    try:
                        resolve_status(part, {}, shops)
                    except Clarify as exc:
                        if not exc.spec:
                            return None, (str(exc), {"intent": "clarification", "calls": []})
                        origin = {key: value for key, value in exc.spec.items() if key != "missing"}
                        overrides[index] = {**origin, **spec}
                        if "selection" in origin and not (NEGATIVE.search(text) or POSITIVE.search(text)):
                            overrides[index]["selection"] = origin["selection"]
            return plan(pending, overrides)
        if hint or (prior.get("status_context") and status_hint(text, prior["status_context"]) == "follow"):
            return None, read(text)
        if not prior and status_hint(text, possible) == "follow" and not HISTORICAL.search(text) and not PRIORITY.search(text):
            return None, ("想核对哪些门店？请说明要看紧急报修、巡检异常，还是营业情况。",
                          {"intent": "clarification", "calls": []})
        return None

    if len(parts) > 8:
        return None
    status_prior = prior.get("status_context", prior)
    if all(status_hint(part, status_prior) == "follow" for part in parts):
        if len(parts) == 2 and POSITIVE.search(parts[0]) and PRIORITY.search(parts[1]):
            return None, read(parts[1])
        return plan(parts)
    if not any(status_hint(part) in ("trading", "operations", "urgent", "inspection", "ambiguous") for part in parts):
        return None
    for part in parts:
        if status_hint(part) != "ambiguous":
            continue
        reply, context = read(part)
        spec = context.get("knowledge", {}).get("spec", {})
        if spec.get("missing") == "status_basis":
            spec["status_clauses"] = parts
        return None, (reply, context)
    return plan(parts)


def draft_reads(db, actor, batch, scope_visible, metric):
    text = batch["user_text"]
    parts = [p.strip(" ，,。?!？！；;") for p in PAIR.split(text)]
    if (
        len(parts) != 2
        or entities(text)
        or WRITE.search(text)
        or any(not DOMAIN.search(p) or explicit_command(p) for p in parts)
    ):
        return None
    decision = ollama_answer(
        [
            {
                "role": "system",
                "content": "判断两句运维查询的依赖关系。各自可单独查，回答 independent。"
                "第二句需要第一句选出的门店，回答 store。含义不明确，回答 clarify。最终只输出一个英文标签。",
            },
            {"role": "user", "content": "\n".join(parts)},
        ],
        think=True,
        schema={
            "type": "object",
            "properties": {
                "next": {"type": "string", "enum": ["independent", "store", "clarify"]}
            },
            "required": ["next"],
        },
        record=metric,
        agent="router",
    )
    relation = decision.get("next")
    related = bool(REFERENCE.search(parts[1]))
    if related and (
        relation != "store" or not re.search(r"哪家|哪.*门店|门店.*最", parts[0])
    ):
        raise Clarify("第二项要查询哪家门店？请提供门店名称，或先单独查询第一项。")
    if not related and relation in ("store", "clarify"):
        raise Clarify(
            "这两项要分别统计，还是第二项只查第一项选出的门店？请说明各自的门店范围。"
        )
    previous, refs = last_knowledge(db, actor, batch, scope_visible)
    steps = [
        new_step(
            "query", p, "query", question=p, depends=["1"] if i and related else []
        )
        for i, p in enumerate(parts)
    ]
    return new_plan(batch, steps), previous, refs
