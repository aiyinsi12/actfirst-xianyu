"""Read-only supervisor and specialist nodes. No node in this graph can issue a business command."""

from functools import partial
from time import perf_counter
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from ops import analytics, business, dispatch_center, maintenance
from ops.chat_trace import ACTIONS, AGENTS, step
from ops.knowledge_data import answer_query, fetch_repair_facts, summarize_repair_facts
from ops.query_language import resolve_query
from ops.read_intent import COMPLETIONS, store_comparison
from ops.store_status import HISTORICAL, INTENT as STORE_STATUS, resolve_status, status_hint


DOMAINS = {
    "maintenance": maintenance,
    "dispatch_center": dispatch_center,
    "analytics": analytics,
}
SPECIALISTS = {
    STORE_STATUS: "inspection",
    "stores": "inventory",
    "equipment": "inventory",
    "contracts": "inventory",
    "equipment_ranking": "inventory",
    "guide": "guidance",
    "orders": "repair",
    "repairs": "repair",
    "reminders": "dispatch",
    "fees": "settlement",
    "inspections": "inspection",
}


class ReadState(TypedDict, total=False):
    db: Any
    actor: Any
    text: str
    previous: dict
    items: list
    result_total: int
    shops: list
    metric: Any
    steps: list
    resolved: list
    attempts: list
    spec: Any
    route: str
    facts: dict
    result: dict
    query_spec: dict | None
    at: Any


def identify(s):
    start = perf_counter()
    text, prior = s["text"], s["previous"]
    historical_status = prior.get("status_context", {})
    items = s["items"]
    if historical_status and not HISTORICAL.search(text) and status_hint(text, historical_status) == "follow":
        prior = historical_status
        items = []
    spec = s.get("query_spec") or resolve_status(text, prior, s["shops"], items=items)
    # Monthly metric questions can mention the same nouns as inventory rankings or task queues.
    if spec is None and analytics.match_chat(text, prior) is not None:
        spec = {"intent": "analytics"}
    hint = store_comparison(text, prior, s["metric"]) if spec is None else None
    if hint is None and spec is None:
        # A prior domain gets first opportunity to recognize its own short follow-up.
        candidates = list(dict.fromkeys([prior.get("intent"), *DOMAINS]))
        for name in candidates:
            if name in DOMAINS and DOMAINS[name].match_chat(text, prior) is not None:
                spec = {"intent": name}
                break
    if spec is None:
        spec = resolve_query(
            text,
            prior,
            s["items"],
            s["shops"],
            lambda: [e["name"] for e in business.list_equipment(s["db"], s["actor"])],
            s["metric"],
            comparison=hint,
            result_total=s.get("result_total"),
        )
    if spec is None:
        return {"route": "command", "spec": None}
    s["resolved"].append(spec)
    intent = spec["intent"]
    route = (
        "repair_facts"
        if intent in ("repair_ranking", "fault_rate_ranking")
        else (intent if intent in DOMAINS else SPECIALISTS[intent])
    )
    agent = "repair" if route == "repair_facts" else route
    action = (
        "query_completion_ranking"
        if spec.get("metric") == COMPLETIONS
        else "query_" + intent
    )
    s["steps"].append(
        step(
            "确定查询条件",
            f"{ACTIONS[action]} · {AGENTS[agent]} · "
            f"{spec.get('target') or spec.get('store_id') or '当前授权范围'}",
            start,
        )
    )
    return {"route": route, "spec": spec}


def attempt(s, agent, action, start, spec, status="DONE"):
    elapsed = int((perf_counter() - start) * 1000)
    s["attempts"].append(
        dict(
            agent=agent,
            action=action,
            filters=spec,
            target=spec.get("target") or spec.get("store_id") or "当前授权范围",
            status=status,
            latency_ms=elapsed,
            receipt_id=None,
        )
    )
    s["metric"](agent, "tool", elapsed, status)


def facts_node(s):
    start = perf_counter()
    facts = fetch_repair_facts(s["db"], s["actor"], s["spec"], at=s.get("at"))
    s["steps"].append(facts["read_step"])
    action = (
        "lookup_completed_rounds"
        if s["spec"].get("metric") == COMPLETIONS
        else "lookup_repair_facts"
    )
    attempt(s, "repair", action, start, s["spec"])
    return {"facts": facts}


def summarize_node(s):
    start = perf_counter()
    view = summarize_repair_facts(s["spec"], s["facts"], s["steps"])
    action = (
        "query_completion_ranking"
        if s["spec"].get("metric") == COMPLETIONS
        else "query_" + s["spec"]["intent"]
    )
    attempt(s, "analytics", action, start, s["spec"])
    return {"result": view}


def specialist(s, name):
    start = perf_counter()
    spec = s["spec"]
    if spec["intent"] == STORE_STATUS and (spec.get("historical") or spec["basis"] == "trading"):
        scoped = set(spec.get("store_ids", ()))
        names = "、".join(shop["name"] for shop in s["shops"] if shop["id"] in scoped)
        prefix = f"关于{names}，" if names else ""
        if spec["basis"] == "trading":
            period = "所问时段的" if spec.get("historical") else "实时"
            reply = f"{prefix}系统尚未接入{period}营业状态，无法确认是否开门。"
        else:
            reply = f"{prefix}现有台账无法还原指定历史时点的门店运维状态，可以查询现在的记录。"
        s["steps"].append(step("核对数据覆盖", reply, start))
        return {"result": {"text": reply, "items": [], "total": 0,
                           "references": list(scoped), "evidence": [reply]}, "spec": spec}
    if name in DOMAINS:
        history = {
            **s["previous"],
            "shown": [r["id"] for r in s["items"] if r["id"].startswith("EQ")],
            "shown_stores": [r["id"] for r in s["items"] if r["id"].startswith("ST")],
        }
        view = DOMAINS[name].chat_query(s["db"], s["actor"], s["text"], history)
        spec = view.pop("spec")
    else:
        view = answer_query(s["db"], s["actor"], spec, s["steps"], at=s.get("at"))
    status = view.get("status", "DONE")
    action = "query_" + spec["intent"]
    s["steps"].append(step(AGENTS[name] + "返回结果", ACTIONS[action], start))
    attempt(s, name, action, start, spec, status)
    return {"result": view, "spec": spec}


def compile_graph():
    graph = StateGraph(ReadState)
    graph.add_node("identify", identify)
    graph.add_edge(START, "identify")
    agents = set(SPECIALISTS.values()) | set(DOMAINS)
    for name in sorted(agents):
        graph.add_node(name, partial(specialist, name=name))
        graph.add_edge(name, END)
    graph.add_node("repair_facts", facts_node)
    graph.add_node("summarize", summarize_node)
    graph.add_conditional_edges(
        "identify",
        lambda state: state["route"],
        {**{n: n for n in agents}, "repair_facts": "repair_facts", "command": END},
    )
    graph.add_edge("repair_facts", "summarize")
    graph.add_edge("summarize", END)
    return graph.compile()


READ_GRAPH = compile_graph()
