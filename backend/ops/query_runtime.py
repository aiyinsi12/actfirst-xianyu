"""Query context, visible history and read-only execution at the chat boundary."""

from collections import defaultdict
from time import perf_counter
from fastapi import HTTPException
from ops import business
from ops.chat_plan import entity_kind
from ops.chat_tools import decoded
from ops.chat_trace import step
from ops.core import one
from ops.general_answer import INTENT as GENERAL_ANSWER
from ops.read_graph import DOMAINS, READ_GRAPH
from ops.knowledge_data import PAGE_SIZE, answer_query
from ops.query_language import Clarify


def visible_refs(db, actor, refs, cache):
    grouped = defaultdict(set)
    for ref in refs:
        grouped[entity_kind(ref)].add(ref)
    for kind, ids in grouped.items():
        checked = cache.setdefault(kind, {})
        unchecked = ids.difference(checked)
        if unchecked:
            visible = business.visible_reference_ids(db, actor, kind, unchecked)
            checked.update((oid, oid in visible) for oid in unchecked)
        if not all(checked[oid] for oid in ids):
            return False
    return True


def archived_view(db, actor, view, spec, refs):
    """Recover pagination for older saved replies without replaying the chat graph."""
    if spec and spec.get("intent") == "public_dispatch":
        return view
    items = view.get("items", [])
    total = view.get("total")
    if "all_items" in view or not spec or (total is not None and total <= PAGE_SIZE):
        return view
    if total is None and len(items) != PAGE_SIZE:
        return view
    page = view.get("page", spec.get("page", 0)) or 0
    start = page * PAGE_SIZE
    choices = view.get("choices") or []
    if len(choices) == total and choices[start:start + PAGE_SIZE] == items:
        return {**view, "all_items": choices, "page": page}
    try:
        domain = DOMAINS.get(spec.get("intent"))
        if domain:
            rebuilt = domain.chat_query(db, actor, "下一页", {**spec, "page": page - 1})
        else:
            rebuilt = answer_query(db, actor, {**spec, "page": page})
    except (Clarify, HTTPException):
        return view
    if (rebuilt and rebuilt.get("all_items") and rebuilt["items"] == items
            and total in (None, rebuilt["total"])
            and set(rebuilt["references"]).issubset(refs)):
        return {**view, "all_items": rebuilt["all_items"], "page": page, "total": rebuilt["total"],
                **({"summary_text": rebuilt["summary_text"]} if "summary_text" in rebuilt else {})}
    return view


def query_source(db, actor, batch, scope_visible):
    """Resolve the last business context across ordinary replies without skipping an invalid scope."""
    ops_only = decoded(batch.get("scope_json") or {}).get("data_source") == "ops"
    # A legacy social turn may point back to a public result even after the thread is bound to ops.
    source_filter = """AND COALESCE(scope_json->>'$.public_dispatch','false')<>'true'
        AND NOT EXISTS (SELECT 1 FROM chat_batches origin WHERE origin.id=chat_batches.scope_json->>'$.query_source'
                        AND origin.scope_json->>'$.public_dispatch'='true')""" if ops_only else ""
    last = one(
        db,
        f"""SELECT id,scope_json FROM chat_batches WHERE thread_id=:thread AND owner_id=:uid AND state='DONE'
                  AND seq<:seq AND COALESCE(scope_json->>'$.intent','')<>:general
                  {source_filter}
                  ORDER BY seq DESC LIMIT 1""",
        thread=batch["thread_id"],
        uid=actor.id,
        seq=batch["seq"],
        general=GENERAL_ANSWER,
    )
    if not last or not scope_visible(db, actor, last["scope_json"]):
        return None
    old = decoded(last["scope_json"])
    if source_id := old.get("query_source") or old.get("plan_source"):
        last = one(
            db,
            """SELECT id,scope_json FROM chat_batches WHERE thread_id=:tid AND owner_id=:uid
               AND id=:id AND seq<:seq AND state='DONE'""",
            tid=batch["thread_id"], uid=actor.id, id=source_id, seq=batch["seq"],
        )
        if not last or (ops_only and decoded(last["scope_json"]).get("public_dispatch")) or not scope_visible(db, actor, last["scope_json"]):
            return None
    return last


def last_knowledge(db, actor, batch, scope_visible):
    last = query_source(db, actor, batch, scope_visible)
    old = decoded(last["scope_json"]) if last else {}
    previous = old.get("knowledge", {})
    refs = old.get("query_refs", [])
    if (
        not previous
        and len(calls := old.get("calls", [])) == 1
        and calls[0]["status"] == "DONE"
    ):
        action = calls[0]["action"]
        target = None
        if action.startswith(("get_", "analyze_")):
            target = calls[0]["target"]
        elif action == "query_repeat_order":
            orders = old.get("plan", {}).get("typed_refs", {}).get("orders", [])
            if len(orders) == 1 and orders[0] in refs:
                target = orders[0]
        if target:
            previous = {"spec": {"target": target}, "view": {"items": [{"id": target}]}}
    cursor = decoded(batch.get("scope_json") or {}).get("viewed_result")
    if cursor and last and old and cursor["message"] == last["id"] + "-reply":
        spec, view = previous.get("spec", {}), previous.get("view", {})
        if cursor.get("step"):
            step = next((s for s in old.get("plan", {}).get("steps", []) if s["id"] == cursor["step"]), {})
            spec, view = step.get("spec", {}), step
        if spec:
            snapshot = archived_view(db, actor, view, spec, refs).get("all_items", [])
            start = cursor["page"] * PAGE_SIZE
            if start < len(snapshot):
                previous = {"spec": {**spec, "page": cursor["page"]},
                            "view": {**view, "items": snapshot[start:start + PAGE_SIZE]}}
    return previous, refs


def consult(db, actor, batch, metric, scope_visible, steps, *, previous=None, query_spec=None, at=None):
    previous, old_refs = (
        last_knowledge(db, actor, batch, scope_visible)
        if previous is None
        else (previous, [])
    )
    started = perf_counter()
    resolved, attempts, context = [], [], {}
    shops = business.list_stores(db, actor)
    steps.append(
        step(
            "核对查询范围",
            f"读取到 {len(shops)} 家授权门店。"
            + ("已取回本会话上一轮可见的查询条件。" if previous else ""),
            started,
        )
    )
    try:
        state = READ_GRAPH.invoke(
            dict(
                db=db,
                actor=actor,
                text=batch["user_text"],
                previous=previous.get("spec", {}),
                items=previous.get("view", {}).get("items", []),
                result_total=previous.get("view", {}).get("total"),
                shops=shops,
                metric=metric,
                steps=steps,
                attempts=attempts,
                resolved=resolved,
                query_spec=query_spec,
                at=at,
            )
        )
        spec = state.get("spec")
        if spec is None:
            return None
        result = state["result"]
        reply = result.pop("text")
        status = result.pop("status", "DONE")
        context["query_refs"] = result.pop("references")
        context["intent"] = spec["intent"]
        evidence = result.pop("evidence", [])
        context["evidence"] = evidence or [reply.split("\n", 1)[0]]
        if evidence:
            result["basis"] = evidence
        steps.append(
            step(
                "整理查询结果",
                f"本页返回 {len(result['items'])} 条明细，"
                f"保存 {len(context['query_refs'])} 个业务编号供回看时校验权限。",
            )
        )
        next_spec = (
            {**spec, "missing": "target"} if result.get("needs_device") else spec
        )
        context["knowledge"] = {"spec": next_spec, "view": result}
    except Clarify as exc:
        steps.append(step("请求补充条件", str(exc)))
        context["evidence"] = [str(exc)]
        if exc.spec:
            context["intent"] = exc.spec.get("intent")
            context["knowledge"] = {"spec": exc.spec}
        elif previous and exc.keep_previous:
            context["knowledge"] = previous
            context["query_refs"] = old_refs
        return str(exc), context
    except HTTPException as exc:
        if exc.status_code not in (403, 404, 422) or not resolved:
            raise
        spec = resolved[-1]
        context["intent"] = spec["intent"]
        reply = str(exc.detail)
        status = "BLOCKED"
        steps.append(step("查询未完成", reply))
        context["evidence"] = [reply]
        if exc.status_code == 404:
            context["knowledge"] = {"spec": {**spec, "missing": "target"}}
        elapsed = int((perf_counter() - started) * 1000)
        attempts.append(
            dict(
                agent="query",
                action="query_" + spec["intent"],
                filters=spec,
                target=spec.get("target") or spec.get("store_id") or "当前授权范围",
                status=status,
                latency_ms=elapsed,
                receipt_id=None,
            )
        )
        metric("query", "tool", elapsed, status)
    context["calls"] = [
        dict(subtask_id=batch["id"], version=0, **record) for record in attempts
    ]
    return reply, context
