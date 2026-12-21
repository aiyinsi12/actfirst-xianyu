"""Read-only conversational requests built from the same authorized query tools."""

import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from sqlalchemy.exc import SQLAlchemyError

from ops import business, query_period
from ops.chat_plan import HUMAN_ONLY, entities, explicit_command
from ops.chat_tools import decoded
from ops.core import SessionLocal, now_business, rows
from ops.general_answer import TEXT_TASK
from ops.knowledge_data import (
    STATUS,
    filter_order_status,
    local_stamp,
    order_label,
    order_rows,
    result,
)
from ops.query_language import (
    COUNT_QUANTITY,
    FEE_WORD,
    ORDER_BLOCKER,
    ORDER_OPEN,
    OTHER_STORE,
    REPORT_AMOUNT,
    STORE_CHANGE,
    STORE_ORDINAL,
    STORE_REFERENCE,
    WARRANTY_COVERAGE,
    Clarify,
    infer_intent,
    matched_stores,
    report_count_question,
    resolve_query,
    service_count_candidate,
    service_count_choice,
)
from ops.query_runtime import consult
from ops.read_intent import number
from ops.semantic_route import WRITE
from ops.store_comparison import WARRANTY_UNAVAILABLE
from ops.store_status import select_stores, status_hint


LEDGERS = {
    "orders",
    "repairs",
    "fees",
    "inspections",
    "reminders",
    "equipment",
    "stores",
    "repair_ranking",
    "fault_rate_ranking",
    "maintenance",
    "analytics",
    "store_status",
}
DIRECT = {
    "orders",
    "repairs",
    "fees",
    "inspections",
    "reminders",
    "equipment",
    "stores",
    "repair_ranking",
    "fault_rate_ranking",
    "store_status",
}
REPORT = re.compile(r"报修单(?:子|数|数量)?|报障单|报修了几单")
NOUN = re.compile(r"(?:看|查|统计)?(?:报修|报障)(?:工)?单(?:子|数|数量)?[。？！?！]?")
SUBSET = re.compile(ORDER_OPEN)
BRIEF = re.compile(
    r"(?:交班|接班|交接班)(?:.{0,14}(?:写|总结|怎么说|说什么|重点|汇报|说哪|哪些))|(?:写|总结|整理|说说|讲讲|汇报).{0,22}(?:交班|接班|交接班)"
)
RECALL = re.compile(
    r"(?:^|[。！？；，,]\s*)(?:(?:请|帮我|那|我们|再|先)\s*)*(?:翻回|回到|回看|重新查|接着查|继续刚才|之前查的|刚才查的|上次查的|前面说的)"
)
FIRST_QUERY = re.compile(r"(?:一开始|最开始|最早|起初|开头|头一回)")
SCOPE_EDIT = re.compile(r"还是|换回|改回|只想看|改(?:看|查|算)|(?:^|[，,])换")
REFERENCED_BRIEF = re.compile(r"(?:前面|刚才|之前|上面|这些|这两项|那两项).{0,8}(?:数字|数据|结果|统计)|(?:这|那)两项")
CHANGE_PART = re.compile(r"改(?:一?下|成|为)?|换(?:成|到)?|重算")
FEE_SUBJECT = re.compile(r"费用|花费|修理费|开支|金额|(?:^|[，,\s])钱(?=看|查|改|按|用|换|就)")
ORDER_SUBJECT = re.compile(r"(?:工单|维修单|报修单|单数|报修量|多少单|几单)")
PART_DELIMITER = re.compile(r"[，,。；;]+")
JOINED_METRICS = re.compile(r"和|以及|加上")
RELATIVE = re.compile(
    r"^(?:那|这|该|它|上述|其中|这几家|刚才|还有多少|有多少(?:到现在)?还)"
)
COMPARATIVE = re.compile(
    r"对比|相比|比较|比(?:上|这|本|前一|之前)|多了多少|少了多少|差多少|变化多少"
)
CORRECTION = re.compile(
    r"^(?:不[，, ]*)?(?:我(?:说|指|问)的是|改查|改成|换成)(?P<query>.+)"
)
SPLIT_READS = re.compile(
    r"[，,、；;\n]+\s*(?=(?:再|顺便|另外)?(?:查|看|多少|几[台笔张单]|花|已结算|哪|有多少|过去|上周|本周|前一周|巡检|维保))"
    r"|[；;\n]+|[，,]?\s*(?:顺带(?:告诉我)?|顺便(?:看看|查查)?|另外(?:我还想知道)?)"
)
METRIC_NAMES = {
    "orders": "报修",
    "repairs": "维修记录",
    "fees": "费用",
    "inspections": "巡检",
    "equipment": "设备",
    "stores": "门店",
    "maintenance": "维保",
    "store_status": "门店状态",
    "repair_ranking": "报修排名",
    "fault_rate_ranking": "故障率排行",
    "analytics": "经营指标",
}
ANALYTICS_LEDGER = {
    "repairs": "orders",
    "spend": "fees",
    "inspection_due": "inspections",
    "inspection_abnormal": "inspections",
    "maintenance_due": "maintenance",
    "maintenance_completed": "maintenance",
}
DETAIL_ACTIONS = {
    "get_work_order": "orders",
    "get_equipment": "equipment",
    "get_inspection": "inspections",
    "get_trace": "fees",
    "analyze_order": "orders",
}


def _literal_intent(text):
    if re.search(r"维保|保养", text):
        return "maintenance"
    if re.search(r"报修|报障", text) and re.search(r"多少|几单|几张|有几|总数", text):
        return "orders"
    return infer_intent(text)[0]


def recall_subject(text):
    match = RECALL.search(text)
    subject = text[match.end():].strip() if match else text
    intent = "orders" if ORDER_SUBJECT.search(subject) and not FEE_WORD.search(subject) else _literal_intent(subject)
    return subject, intent, bool(FIRST_QUERY.search(subject))


def read_parts(text):
    samples = [part.strip(" ，,。？！?") for part in SPLIT_READS.split(text)]
    parts = []
    for sample in filter(None, samples):
        for split in JOINED_METRICS.finditer(sample):
            left, right = sample[:split.start()], sample[split.end():]
            a, b = _literal_intent(left), _literal_intent(right)
            if a in LEDGERS and b in LEDGERS and a != b:
                parts.extend((left, right))
                break
        else:
            parts.append(sample)
    return parts


def edited_period(text):
    if not CHANGE_PART.search(text) or not re.search(r"别动|不变|不改|照旧|只改|只换", text):
        return None
    for part in PART_DELIMITER.split(text):
        if (period := query_period.parse_period(part)) and not re.search(r"别动|不变|照旧", part):
            if FEE_SUBJECT.search(part):
                return "fees", period
            if ORDER_SUBJECT.search(part):
                return "orders", period
    return None


def apply_period_edit(parts, intent, period):
    if sum(spec["intent"] == intent for spec in parts) != 1:
        return []
    return [
        {**spec, "period": period, "page": 0} if spec["intent"] == intent else spec
        for spec in parts
    ]


def warranty_count_question(text):
    return bool(WARRANTY_COVERAGE.search(text) and (REPORT_AMOUNT.search(text) or COUNT_QUANTITY.search(text)))


def early_read(text, prior=None):
    text = text.strip()
    prior = prior or {}
    if service_count_choice(text, prior):
        return True
    if (
        HUMAN_ONLY.search(text)
        or WRITE.search(text)
        or (explicit_command(text) and not NOUN.fullmatch(text))
    ):
        return False
    if TEXT_TASK.search(text) and not BRIEF.search(text):
        return False
    if status_hint(text) and not RECALL.search(text):
        return False
    intent = _literal_intent(text)
    return bool(
        BRIEF.search(text)
        or RECALL.search(text)
        or NOUN.fullmatch(text)
        or warranty_count_question(text)
        or service_count_candidate(text)
        or query_period.parse_period(text) and report_count_question(text)
        and not re.search(r"最多|最少|哪家|哪台|排行|排名", text)
        or edited_period(text)
        or prior.get("store_candidates")
        and (STORE_ORDINAL.fullmatch(text) or OTHER_STORE.search(text)
             or prior.get("missing") == "store" and (intent == prior.get("intent") or STORE_REFERENCE.search(text)))
        or prior.get("intent") in DIRECT
        and (
            STORE_CHANGE.search(text)
            or query_period.corrected_period(text)
            or query_period.parse_period(text) and not intent and SCOPE_EDIT.search(text)
            or STORE_REFERENCE.search(text) and (text.endswith(("呢", "呢？", "呢?")) or query_period.parse_period(text))
            or prior.get("intent") == "orders" and ORDER_BLOCKER.search(text)
        )
        or intent == "fees" and query_period.parse_period(text) and re.search(r"几笔|多少笔", text)
        or JOINED_METRICS.search(text)
        and len(parts := read_parts(text)) > 1
        and not any(status_hint(part) for part in parts)
        and len({_literal_intent(part) for part in parts}) > 1
        and all(_literal_intent(part) in LEDGERS for part in parts)
        or query_period.only_period(text)
        and not re.search(r"上个月几号|哪一天", text)
        or query_period.extended(query_period.parse_period(text))
        and intent in LEDGERS
        or query_period.UNSUPPORTED.search(text)
        and intent in LEDGERS
        or query_period.parse_period(text)
        and COMPARATIVE.search(text)
        and (intent in LEDGERS or prior)
        or prior.get("missing") in ("metric", "period")
        and intent in LEDGERS
        or prior.get("lookup_candidates")
        and (
            RELATIVE.search(text)
            or query_period.only_period(text)
            or re.fullmatch(r"(?:第|选)?[一二三四1234](?:项|个)?[。？]?", text)
        )
        or SUBSET.search(text)
        and (
            prior.get("intent") == "orders"
            or ("为什么" in text or "怎么" in text)
            and "店" in text
        )
        or CORRECTION.match(text)
        and intent in DIRECT
    )


def visible_turns(db, actor, batch, scope_visible, *, limit=12):
    """Read recent authorized turns using the existing thread and sequence index."""
    found, older, cache = [], batch["seq"], {}
    ops_only = decoded(batch.get("scope_json") or {}).get("data_source") == "ops"
    while len(found) < limit:
        page = rows(
            db,
            """SELECT id,seq,user_text,reply_text,scope_json
            FROM chat_batches WHERE thread_id=:tid AND owner_id=:uid AND seq<:older AND state='DONE'
            ORDER BY seq DESC LIMIT :window""",
            tid=batch["thread_id"],
            uid=actor.id,
            older=older,
            window=limit,
        )
        found.extend(
            row for row in page if not (ops_only and decoded(row["scope_json"]).get("public_dispatch"))
            and scope_visible(db, actor, row["scope_json"], cache)
        )
        if len(page) < limit:
            break
        older = page[-1]["seq"]
    return found[:limit]


def _historical_spec(context):
    spec = context.get("knowledge", {}).get("spec", {})
    if (
        spec.get("intent") == "analytics"
        and spec.get("metric") in ANALYTICS_LEDGER
        and spec.get("mode") in ("summary", "detail")
    ):
        metric = spec["metric"]
        out = {
            "intent": ANALYTICS_LEDGER[metric],
            "period": "last_month" if spec.get("period") == "previous" else "month",
        }
        if spec.get("stores"):
            out["store_ids"] = spec["stores"]
        if metric == "repairs":
            out.update(valid_only=True, count_reports=True)
        elif metric == "inspection_abnormal":
            out["status"] = "abnormal"
        elif metric == "maintenance_completed":
            out["completed"] = True
        return out
    if spec.get("intent"):
        return spec
    calls = context.get("calls", [])
    if (
        len(calls) == 1
        and calls[0].get("status") == "DONE"
        and (intent := DETAIL_ACTIONS.get(calls[0].get("action")))
    ):
        return {"intent": intent, "target": calls[0]["target"]}
    return {}


def older_queries(
    db, actor, batch, keyword, shop_ids, scope_visible, *, ids=(), targets=(), oldest=False, period=None,
):
    # Search stored descriptors rather than sending the transcript or the old results to Ollama.
    chosen, signatures, cache = [], set(), {}
    cursor = 0 if oldest else batch["seq"]
    order, operator = ("ASC", ">") if oldest else ("DESC", "<")
    while len(chosen) < 4:
        page = rows(
            db,
            f"""SELECT id,seq,user_text,scope_json FROM chat_batches
            WHERE thread_id=:tid AND owner_id=:uid AND seq{operator}:cursor AND seq<:current AND state='DONE'
              AND JSON_CONTAINS_PATH(scope_json,'one','$.knowledge.spec','$.calls')
            ORDER BY seq {order} LIMIT 32""",
            tid=batch["thread_id"],
            uid=actor.id,
            cursor=cursor,
            current=batch["seq"],
        )
        for row in page:
            if ids and row["id"] not in ids:
                continue
            context = decoded(row["scope_json"])
            spec = _historical_spec(context)
            if (
                spec.get("intent") not in DIRECT | {"maintenance"}
                or spec.get("missing")
                or not any(c.get("status") == "DONE" for c in context.get("calls", []))
            ):
                continue
            if (
                keyword
                and spec["intent"] != keyword
                and not (keyword == "orders" and spec["intent"] == "repair_ranking")
            ):
                continue
            if shop_ids and not shop_ids.intersection(
                [spec.get("store_id"), *spec.get("store_ids", [])]
            ):
                continue
            if targets and spec.get("target") not in targets:
                continue
            if period and spec.get("period") != period:
                continue
            if not scope_visible(db, actor, row["scope_json"], cache):
                continue
            signature = {
                key: value
                for key, value in spec.items()
                if key not in ("page", "question", "status_context")
            }
            fingerprint = repr(sorted(signature.items()))
            if fingerprint in signatures:
                continue
            signatures.add(fingerprint)
            chosen.append((row["id"], spec, row["user_text"][:120]))
            if len(chosen) == 4:
                break
        if len(page) < 32:
            break
        cursor = page[-1]["seq"]
    return chosen


def previous_parts(db, actor, batch, scope_visible):
    candidates = rows(
        db,
        """SELECT scope_json FROM chat_batches
        WHERE thread_id=:tid AND owner_id=:uid AND seq<:seq AND state='DONE'
          AND JSON_CONTAINS_PATH(scope_json,'one','$.query_parts')
        ORDER BY seq DESC LIMIT 1""",
        tid=batch["thread_id"], uid=actor.id, seq=batch["seq"],
    )
    if not candidates or not scope_visible(db, actor, candidates[0]["scope_json"]):
        return []
    return decoded(candidates[0]["scope_json"]).get("query_parts", [])


def related_for_model(db, actor, batch, previous, scope_visible):
    text = batch["user_text"]
    if not (RELATIVE.search(text) or RECALL.search(text) or COMPARATIVE.search(text)):
        return []
    spec = previous.get("spec", {})
    intent = _literal_intent(text) or spec.get("intent")
    if intent not in DIRECT:
        return []
    stores = (
        {spec["store_id"]} if spec.get("store_id") else set(spec.get("store_ids", ()))
    )
    return [
        {
            "subject": METRIC_NAMES.get(saved["intent"], saved["intent"]),
            "period": query_period.label(saved.get("period")),
            "question": question,
        }
        for _, saved, question in older_queries(
            db, actor, batch, intent, stores, scope_visible
        )
    ]


def _with_region(spec, text, shops):
    if not spec or spec.get("store_id"):
        return spec
    regions = {s.get("region_name") for s in shops} - {None, ""}
    matches = [
        name for name in regions if name in text or name.removesuffix("片区") in text
    ]
    if len(matches) > 1:
        raise Clarify("想查哪个片区？请指定其中一个。")
    if matches:
        region = matches[0]
        return {
            **spec,
            "store_ids": [s["id"] for s in shops if s["region_name"] == region],
            "region_name": region,
        }
    if re.search(r"[\u4e00-\u9fff]{2,8}片区", text):
        raise Clarify("当前范围内找不到指定片区，请核对名称。")
    return spec


def _legacy_slots(text, prior, recent):
    if prior:
        return prior
    if not (query_period.only_period(text) or NOUN.fullmatch(text)):
        return prior
    for item in recent[:3]:
        if "补充" not in (item.get("reply_text") or "") and not re.search(
            r"支持今天|哪个指标|什么指标|这个期间想查", item.get("reply_text") or ""
        ):
            break
        old = item["user_text"]
        if (period := query_period.parse_period(old)) and NOUN.fullmatch(text):
            return {"missing": "metric", "period": period}
        if (
            query_period.only_period(text)
            and (intent := _literal_intent(old)) in DIRECT
        ):
            return {"intent": intent}
    return prior


def _calculate_spec(text, prior, view, shops, names, metric):
    correction = CORRECTION.match(text) if not query_period.corrected_period(text) else None
    question = correction["query"].strip() if correction else text
    period_compare = (
        query_period.parse_period(question)
        and COMPARATIVE.search(question)
        and not re.search(r"哪一?家|哪一?台|按门店|按设备|排名|最多|最少", question)
    )
    if (
        period_compare
        and not _literal_intent(question)
        and prior.get("intent") in ("orders", "fees")
    ):
        return _with_region(
            {**prior, "period": query_period.parse_period(question), "page": 0},
            question,
            shops,
        )
    options = {"comparison": None} if period_compare else {}
    spec = resolve_query(
        question,
        prior,
        view.get("items", []),
        shops,
        names,
        metric,
        result_total=view.get("total"),
        **options,
    )
    spec = _with_region(spec, question, shops)
    if correction and spec and spec["intent"] in DIRECT:
        if spec["intent"] in {
            "orders",
            "repairs",
            "fees",
            "inspections",
            "repair_ranking",
            "fault_rate_ranking",
        } and prior.get("period"):
            spec.setdefault("period", prior["period"])
        if not (
            spec.get("store_id")
            or spec.get("store_ids")
            or re.search(r"全区|全(?:部|市)|所有门店", question)
        ):
            for key in ("store_id", "store_ids", "region_name"):
                if prior.get(key):
                    spec[key] = prior[key]
    return spec


def _brief(db, actor, text):
    at = now_business(db)
    records = filter_order_status(order_rows(db, actor, {}), {"status": "open"}, at)
    records.sort(key=lambda r: (r["priority"] != "urgent", r["due_at"], r["id"]))
    count = len(records)
    if not count:
        return "当前范围内没有未结工单。交班时可说明当前无需转交维修事项。", {
            "items": [],
            "total": 0,
            "references": [],
        }
    first = records[0]
    state = (
        "等待报价审批"
        if first["financial_status"] == "pending"
        else STATUS[first["status"]]
    )
    cutoff = local_stamp(first["due_at"])
    first_sentence = f"目前有 {count} 张未结工单，先跟进{first['store_name']}的 {first['id']}，当前{state}"
    reply = first_sentence + (
        f"，截止时间是北京时间 {cutoff}。"
        if re.search(r"一(?:句|句话)|一句话", text)
        else f"。这张单的截止时间是北京时间 {cutoff}，交班时请接班同事核对进度。"
    )
    view = result({}, records[:3], "orders", reply, order_label)
    view.update(
        text=reply,
        summary_text=reply,
        evidence=["按紧急程度与截止时间排序，依据当前授权工单。"],
    )
    return reply, view


def _merge(parts, replies):
    sources, basis, refs, calls, latest, intents = {}, [], [], [], {}, []
    for reply, context in replies:
        knowledge = context.get("knowledge")
        if knowledge and not knowledge.get("spec", {}).get("missing"):
            latest = knowledge
        for source in (
            (knowledge or {})
            .get("view", {})
            .get("all_items", (knowledge or {}).get("view", {}).get("items", []))
        ):
            sources[(source["kind"], source["id"])] = source
        for source in (knowledge or {}).get("view", {}).get("sources", []):
            sources[(source["kind"], source["id"])] = source
        basis.extend(context.get("evidence", []))
        refs.extend(context.get("query_refs", []))
        calls.extend(context.get("calls", []))
        if context.get("intent"):
            intents.append(context["intent"])
    text = "\n\n".join(
        detail.get("knowledge", {}).get("view", {}).get("summary_text") or reply
        for reply, detail in replies
    )
    context = {
        "calls": calls,
        "query_refs": list(dict.fromkeys(refs)),
        "evidence": list(dict.fromkeys(basis)),
        "intents": list(dict.fromkeys(intents)),
    }
    if latest:
        context["knowledge"] = latest
        context["intent"] = latest["spec"]["intent"]
    if saved := [
        d["knowledge"]["spec"]
        for _, d in replies
        if d.get("knowledge", {}).get("spec", {}).get("intent")
        and not d["knowledge"]["spec"].get("missing")
        and any(call.get("status") == "DONE" for call in d.get("calls", []))
    ]:
        if len(saved) > 1:
            context["query_parts"] = saved
    if sources or basis:
        context["combined_view"] = {
            "items": [],
            "total": 0,
            "page": 0,
            "summary_text": text,
            "sources": list(sources.values()),
            "basis": list(dict.fromkeys(basis)),
        }
    if len([d for _, d in replies if d.get("dialogue_outcome") != "partial"]) < len(
        parts
    ):
        context["dialogue_outcome"] = "partial"
    return text, context


def answer(db, actor, batch, previous, scope_visible, metric, steps):
    text = batch["user_text"]
    prior = previous.get("spec", {})
    if not early_read(text, prior):
        return None
    if warranty_count_question(text) or service_count_choice(text, prior) == "warranty":
        return WARRANTY_UNAVAILABLE, {"intent": "warranty_coverage", "calls": [], "dialogue_outcome": "unknown"}
    requested_brief = BRIEF.search(text)
    references_brief = requested_brief and REFERENCED_BRIEF.search(text)
    if requested_brief and not references_brief:
        reply, view = _brief(db, actor, text)
        refs = view.pop("references")
        view.pop("text", None)
        metric("dispatch", "tool", 0, "DONE")
        return reply, {
            "intent": "shift_summary",
            "query_refs": refs,
            "combined_view": view,
            "calls": [
                {
                    "action": "query_shift_summary",
                    "status": "DONE",
                    "agent": "dispatch",
                    "target": "当前授权范围",
                    "filters": {},
                    "latency_ms": 0,
                    "receipt_id": None,
                    "subtask_id": batch["id"],
                    "version": 0,
                }
            ],
        }
    shops = business.list_stores(db, actor)

    def names():
        return [record["name"] for record in business.list_equipment(db, actor)]

    if not prior and (query_period.only_period(text) or NOUN.fullmatch(text)):
        prior = _legacy_slots(
            text, prior, visible_turns(db, actor, batch, scope_visible, limit=3)
        )

    def read(
        question, spec=None, context=None, *, session=db, record=metric, trace=steps
    ):
        try:
            with session.begin_nested():
                answer = consult(
                    session,
                    actor,
                    {**batch, "user_text": question},
                    record,
                    scope_visible,
                    trace,
                    previous=context if context is not None else previous,
                    query_spec=spec,
                    at=batch.get("created_at"),
                )
                return answer or (
                    "请补充要查询的指标或对象。",
                    {"dialogue_outcome": "partial"},
                )
        except SQLAlchemyError as exc:
            if getattr(exc, "connection_invalidated", False):
                raise
            record("query", "tool", 0, "BLOCKED")
            return "这一项暂时读不到台账，请稍后重试。", {"dialogue_outcome": "partial"}

    def read_many(jobs):
        if len(jobs) <= 1:
            return [read(*job) for job in jobs]

        def worker(job):
            measurements, trace = [], []
            with SessionLocal() as session:
                answer = read(
                    *job,
                    session=session,
                    record=lambda *r: measurements.append(r),
                    trace=trace,
                )
            return answer, trace, measurements

        replies = []
        with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as executor:
            for answer, trace, measurements in executor.map(worker, jobs):
                steps.extend(trace)
                for measurement in measurements:
                    metric(*measurement)
                replies.append(answer)
        return replies

    if edit := edited_period(text):
        saved = previous_parts(db, actor, batch, scope_visible)
        if adjusted := apply_period_edit(saved, *edit):
            return _merge(adjusted, read_many([(text, {**spec, "concise": True}, {}) for spec in adjusted]))
        return "你想改哪组查询？请补充门店或原先的两个指标。", {"dialogue_outcome": "clarified"}

    if references_brief:
        saved = previous_parts(db, actor, batch, scope_visible)
        if prior.get("intent") in DIRECT and not saved:
            saved = [prior]
        excluded = re.search(r"(?:不看|跳过|略过|先不查)([^，。；]+)", text)
        if excluded:
            saved = [spec for spec in saved if spec["intent"] != _literal_intent(excluded[1])]
        if not saved:
            return "你想把哪次查询写成交班内容？说一下门店或指标就行。", {"dialogue_outcome": "clarified"}
        saved = saved[:1 if re.search(r"写成一句|说一句", text) else 2]
        replies = read_many([(text, {**spec, "concise": True}, {}) for spec in saved])
        _, context = _merge(saved, replies)
        summary = "\n".join(
            (d.get("knowledge", {}).get("view", {}).get("summary_text") or reply).split("。", 1)[0] + "。"
            for reply, d in replies
        )
        if context.get("combined_view"):
            context["combined_view"]["summary_text"] = summary
        return summary, context

    if RECALL.search(text) or prior.get("lookup_candidates"):
        if (
            not RECALL.search(text)
            and _literal_intent(text) in LEDGERS
            and not RELATIVE.search(text)
        ):
            prior = {
                key: val for key, val in prior.items() if key != "lookup_candidates"
            }
        else:
            subject, wanted, oldest = recall_subject(text)
            try:
                shop_ids = set(select_stores(subject, shops))
            except Clarify as exc:
                return str(exc), {"dialogue_outcome": "clarified"}
            if not shop_ids:
                matches = matched_stores(subject, shops)
                if len(matches) > 1:
                    choices = "、".join(f"{shop['name']} {shop['id']}" for shop in matches)
                    return f"你指哪家门店？可以回复门店编号（{choices}）。", {"dialogue_outcome": "clarified"}
                shop_ids = {shop["id"] for shop in matches}
            old = older_queries(
                db,
                actor,
                batch,
                wanted if wanted in DIRECT else None,
                shop_ids,
                scope_visible,
                ids=prior.get("lookup_candidates", ())
                if not RECALL.search(text)
                else (),
                targets=[code for code in entities(subject) if not code.startswith("ST")],
                oldest=oldest,
                period=query_period.parse_period(subject),
            )
            if oldest:
                old = old[:1]
            if old and (
                choice := re.fullmatch(
                    r"(?:第|选)?([一二三四1234])(?:项|个)?[。？]?", text
                )
            ):
                picked = number(choice[1]) - 1
                candidate_ids = prior.get("lookup_candidates", [])
                old = [
                    item
                    for item in old
                    if picked < len(candidate_ids) and item[0] == candidate_ids[picked]
                ]
            if len(old) == 1:
                spec = {**old[0][1], "page": 0}
                if spec["intent"] == "maintenance":
                    return read("查询维保记录", context={"spec": spec})
                return read(text, spec)
            if old:
                labels = "\n".join(f"{i}. {item[2]}" for i, item in enumerate(old, 1))
                return f"你指哪次查询？回复序号或补充时间。\n{labels}", {
                    "knowledge": {
                        "spec": {
                            "lookup_candidates": [item[0] for item in old],
                            "missing": "history",
                        }
                    },
                    "dialogue_outcome": "clarified",
                }
            return "这个会话中没有找到仍可引用的查询。你可以告诉我门店和想查的内容。", {
                "dialogue_outcome": "unknown"
            }

    parts = read_parts(text)
    try:
        if len(parts) > 1 and all(_literal_intent(p) in LEDGERS for p in parts):
            common = {
                key: prior[key]
                for key in ("store_id", "store_ids", "region_name", "period")
                if key in prior
            }
            replies, independent = [], []
            for index, part in enumerate(parts):
                if _literal_intent(part) == "maintenance":
                    independent.append(
                        (part, None, {"spec": {"intent": "maintenance", **common}})
                    )
                    continue
                try:
                    spec = _calculate_spec(part, {}, {}, shops, names, metric)
                except Clarify as exc:
                    replies.extend(read_many(independent))
                    independent.clear()
                    replies.append((str(exc), {"dialogue_outcome": "partial"}))
                    continue
                if not spec:
                    independent.append((part, None, {"spec": common}))
                    continue
                for name, value in common.items():
                    if name not in spec and not (
                        "store_id" in spec and name in ("store_ids", "region_name")
                    ):
                        spec[name] = value
                if not index:
                    common = {
                        key: spec[key]
                        for key in ("store_id", "store_ids", "region_name", "period")
                        if key in spec
                    }
                spec["concise"] = True
                if index and RELATIVE.search(part):
                    replies.extend(read_many(independent))
                    independent.clear()
                    dependency = replies[-1][1].get("knowledge", {}).get("view", {})
                    if dependency.get("total") != 1 or not dependency.get("items"):
                        replies.append(
                            (
                                "请指定要继续查的门店或原单。",
                                {"dialogue_outcome": "partial"},
                            )
                        )
                        continue
                    target = dependency["items"][0]["id"]
                    spec["store_id" if target.startswith("ST") else "target"] = target
                    replies.append(read(part, spec))
                else:
                    independent.append((part, spec, {}))
            replies.extend(read_many(independent))
            return _merge(parts, replies)
        if (period := query_period.only_period(text)) and prior.get(
            "intent"
        ) == "store_status":
            return "门店运维状态取自当前台账，现有记录无法还原所问时段的状态。", {
                "knowledge": {"spec": prior},
                "dialogue_outcome": "unknown",
            }
        if period and prior.get("intent") == "analytics":
            if not query_period.extended(period) and period in ("month", "last_month"):
                return read(
                    "那" + query_period.label(period) + "呢",
                    context={"spec": prior, "view": previous.get("view", {})},
                )
            metric_intent = {
                "repairs": "orders",
                "spend": "fees",
                "inspection_due": "inspections",
                "inspection_abnormal": "inspections",
                "maintenance_due": "maintenance",
            }.get(prior.get("metric"))
            if not metric_intent:
                raise Clarify(
                    "这个经营指标使用自然月口径。请指定需要查询的原始记录或自然月。"
                )
            stores = prior.get("stores", [])
            prior = {
                "intent": metric_intent,
                **({"store_ids": stores} if stores else {}),
            }
            if metric_intent == "orders":
                prior.update(valid_only=True, count_reports=True)
            elif (
                metric_intent == "inspections"
                and previous["spec"].get("metric") == "inspection_abnormal"
            ):
                prior["status"] = "abnormal"
            elif metric_intent == "inspections":
                prior["status"] = "due"
            elif metric_intent == "maintenance":
                return read(text, context={"spec": prior})
        if (
            _literal_intent(text) == "maintenance"
            or prior.get("intent") == "maintenance"
            and query_period.only_period(text)
        ):
            return read(text, context={**previous, "spec": prior})
        spec = _calculate_spec(
            text, prior, previous.get("view", {}), shops, names, metric
        )
        if not spec or spec["intent"] not in DIRECT:
            return None
        if COMPARATIVE.search(text):
            periods = query_period.mentioned_periods(text)
            if (
                len(periods) == 1
                and prior.get("period")
                and prior["period"] != periods[0]
                and not _literal_intent(text)
            ):
                periods.insert(0, prior["period"])
            if len(periods) == 1 and (other := query_period.preceding(periods[0])):
                periods.append(other)
            if len(periods) == 2 and spec["intent"] in ("orders", "fees"):
                replies = read_many(
                    [
                        (text, {**spec, "period": period, "concise": True}, {})
                        for period in periods
                    ]
                )
                reply, context = _merge(periods, replies)
                values = [
                    d.get("knowledge", {}).get("view", {}).get("measure_value")
                    for _, d in replies
                ]
                if None not in values:
                    diff = Decimal(str(values[0])) - Decimal(str(values[1]))
                    unit = (
                        "元"
                        if spec["intent"] == "fees"
                        else {"equipment": "台", "round": "次"}.get(
                            spec.get("completed_unit"), "张"
                        )
                    )
                    lead = (
                        f"{query_period.label(periods[0])}和{query_period.label(periods[1])}持平。"
                        if not diff
                        else (
                            f"{query_period.label(periods[0])}比{query_period.label(periods[1])}{'多' if diff > 0 else '少'} {abs(diff)} {unit}。"
                        )
                    )
                    reply = lead + "\n\n" + reply
                    context["combined_view"]["summary_text"] = reply
                    context["knowledge"] = replies[0][1]["knowledge"]
                return reply, context
        return read(text, {**spec, "concise": True})
    except Clarify as exc:
        return str(exc), {
            "knowledge": {"spec": exc.spec} if exc.spec else {},
            "dialogue_outcome": "clarified",
        }
