"""Resolve references to earlier requests. Only replay typed, authorized reads."""

import re
import json
from ops import (
    business,
    compound_reads as cr,
    model_turn as mt,
    query_period,
    topic_link,
    read_origins,
)
from ops.chat_plan import entities
from ops.chat_tools import decoded
from ops.core import one, rows
from ops.query_language import Clarify, matched_stores, unmatched_store

# Coordinates are constraints, never an intent or an authorization to execute.
ROUND = re.compile(
    r"第\s*(\d{1,6}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])\s*轮"
)
UNAVAILABLE = "无法唯一核对所指的历史任务，请提供门店、编号或具体查询条件。"
AMBIGUOUS = "这次引用涉及多个对象，请指定原问题中的位置或业务编号。"


def descriptor(row, shops):
    scope = decoded(row["scope_json"])
    if scope.get("dialogue_outcome") or scope.get("intent") == "clarification":
        return None
    if (
        scope.get("requested_read") == "工单关联设备"
        and (scope.get("calls") or [{}])[0].get("status") == "DONE"
    ):
        orders = [c for c in scope.get("references", []) if c.startswith("WO-")]
        if len(orders) == 1:
            return [{"对象": orders[0], "指标": "工单关联设备", "时间": cr.ANY}]
    return (
        scope.get("revised_set")
        or scope.get("read_set")
        or cr.prior_descriptor(row, shops)
    )


def timeline(db, actor, batch):
    # seq is shared across accounts. Never use it as a user-facing round number.
    return rows(
        db,
        """SELECT id, scope_json->>'$.replaces' AS prior,
            scope_json->>'$.repair_draft.state' AS draft,
            scope_json->>'$.repair_draft.draft_id' AS draft_id
            FROM chat_batches WHERE owner_id=:owner AND thread_id=:thread
            AND seq<:before AND state='DONE' ORDER BY seq""",
        owner=actor.id,
        thread=batch["thread_id"],
        before=batch["seq"],
    )


def latest(index, anchor):
    active = None
    for row in index:
        if row["id"] == anchor or (active and row["prior"] == active):
            active = row["id"]
    if not active:
        raise Clarify(UNAVAILABLE)
    return active


def lookup(db, actor, batch, key, visible):
    row = one(
        db,
        """SELECT id,scope_json FROM chat_batches WHERE owner_id=:owner AND thread_id=:thread
        AND id=:key AND seq<:before AND state='DONE'""",
        owner=actor.id,
        thread=batch["thread_id"],
        before=batch["seq"],
        key=key,
    )
    if not row or not visible(db, actor, row["scope_json"]):
        raise Clarify(UNAVAILABLE)
    return row


def reference(text, record):
    def parse(raw):
        span = json.loads(raw)["指代"]
        if not isinstance(span, str) or span not in text:
            raise ValueError
        return span

    return mt._ask(
        {"消息": text},
        record,
        "只提取用户用来辨认旧话题的具体历史描述。需要有旧话题的业务内容或区分特征，逐字复制原文连续片段。仅代词、序号、泛称、现在的新问题、修改草稿、询问某属性而没有说明历史依据时填空字符串。返回JSON字段指代。",
        {
            "type": "object",
            "properties": {"指代": {"type": "string"}},
            "required": ["指代"],
            "additionalProperties": False,
        },
        parse,
    )


def edit_or_read(text, record):
    return mt.select(
        {"用户消息": text},
        record,
        "当前已有待核对的报修草稿。继续调整设备、故障、紧急程度、提交意愿选草稿。仅当用户明确插问另一项独立的业务查询时才选查询。",
        ["草稿", "查询", "不确定"],
    )


def pointer(text, record):
    return mt.select(
        {"用户消息": text},
        record,
        "区分两种回忆范围。起点表示明确指定整段对话最开始或最早的主题。历史主题表示泛指前面谈过的事情，不一定是起点。没有指定最早就选历史主题。",
        ["历史主题", "起点", "其他"],
    )


def target(text, record):
    return mt.select(
        {"用户消息": text},
        record,
        "是否要回看历史中某类事情？明确切换回以前某个主题选具体类别。就上一条继续、问已知编号、提出独立新需求选常规。",
        [
            "常规",
            "早先对账费用",
            "之前的设备数量",
            "之前的巡检",
            "维修历史对应的设备",
            "之前的合同",
            "有报价的工单",
            "无报价的工单",
            "更正过编号的设备",
            "报修草稿",
            "会话开头",
            "身份与岗位",
        ],
    )


def by_subject(db, actor, batch, index, shops, visible, topic):
    # Keep only the typed projection, never free text or model-generated history.
    intents = {
        "早先对账费用": "fees",
        "之前的设备数量": "equipment",
        "之前的巡检": "inspections",
        "维修历史对应的设备": "repairs",
        "之前的合同": "contracts",
    }
    removed = {r["prior"] for r in index}
    candidates = {}
    cache = {}
    for row in rows(
        db,
        """SELECT id,scope_json FROM chat_batches WHERE owner_id=:owner AND thread_id=:thread
        AND seq<:before AND state='DONE' AND JSON_CONTAINS_PATH(scope_json,'one','$.read_set','$.knowledge.spec')
        ORDER BY seq DESC LIMIT 64""",
        owner=actor.id,
        thread=batch["thread_id"],
        before=batch["seq"],
    ):
        if row["id"] in removed:
            continue
        scope = decoded(row["scope_json"])
        group = descriptor(row, shops)
        if not group or not visible(db, actor, scope, cache):
            continue
        for i, item in enumerate(group):
            name = item["对象"]
            if topic in intents:
                if cr.METRICS.get(item["指标"], {}).get("intent") != intents[topic]:
                    continue
            elif topic == "更正过编号的设备":
                if not name.startswith("EQ") or i not in scope.get(
                    "changed_positions", []
                ):
                    continue
            elif topic in ("有报价的工单", "无报价的工单"):
                if not name.startswith("WO-"):
                    continue
            else:
                continue
            candidates.setdefault(
                (name, item["指标"], item["时间"]), (row["id"], i, group)
            )
    if topic in ("有报价的工单", "无报价的工单"):
        orders = {k[0] for k in candidates}
        has_quote = {
            oid for oid in orders if business.get_work_order(db, actor, oid)["quotes"]
        }
        matches = has_quote if topic == "有报价的工单" else orders - has_quote
        if len(matches) != 1:
            raise Clarify(UNAVAILABLE)
        return next(v for k, v in candidates.items() if k[0] in matches)
    if len(candidates) != 1:
        raise Clarify(UNAVAILABLE)
    return next(iter(candidates.values()))


def replay(db, actor, batch, shops, record, visible, steps, key, group, index, text):
    group = [dict(r) for r in group]
    objects = {s["name"]: s["id"] for s in shops}
    ids = [c.upper() for c in entities(text)]
    named = matched_stores(text, shops, ids)
    if unmatched_store(text, named, compound_only=True) or any(
        c.startswith("ST") and c not in objects.values() for c in ids
    ):
        raise Clarify(cr.RETRY)
    current = {s["name"] for s in named} | {c for c in ids if not c.startswith("ST")}
    objects.update(
        {c: c for c in ids + [r["对象"] for r in group] if c.startswith(("WO-", "EQ"))}
    )
    if len(current) > 1 or any(r["对象"] not in objects for r in group):
        raise Clarify(AMBIGUOUS)
    periods = {
        query_period.LABELS.get(p, p): p for p in query_period.mentioned_periods(text)
    }
    if len(periods) > 1:
        raise Clarify(AMBIGUOUS)
    period = next(iter(periods), None)
    for r in group:
        label = r["时间"]
        if label != cr.ANY:
            periods.setdefault(
                label, {v: k for k, v in query_period.LABELS.items()}.get(label, label)
            )
    pos = [mt.number(m[1]) - 1 for m in mt.ORDINAL.finditer(text)]
    if any(i < 0 or i >= len(group) for i in pos):
        raise Clarify("原查询中没有这个序号，请提供具体编号。")
    obj = next(iter(current), None)
    if index is None:
        if len(group) == 1:
            index = 0
        elif len(pos) == 1:
            index = pos[0]
        elif len(pos) > 1 and obj:
            updated = cr.replace_object(text, group, current, record)
            if not updated:
                raise Clarify(AMBIGUOUS)
            index = next((i for i, r in enumerate(updated) if r != group[i]), None)
        elif len(pos) > 1:
            raise Clarify(AMBIGUOUS)
        else:
            index = read_origins.slot(text, group, record)
    if index is None and obj:
        raise Clarify(AMBIGUOUS)
    chosen = list(range(len(group))) if index is None else [index]
    kinds = {objects[group[i]["对象"]][:2] for i in chosen}
    if len(kinds) != 1 or (obj and objects.get(obj, "")[:2] not in kinds):
        raise Clarify(AMBIGUOUS)
    changed = []
    for i in chosen:
        r = group[i]
        if obj and obj != r["对象"] or period and period != r["时间"]:
            changed.append(i)
            r.update({"对象": obj or r["对象"], "时间": period or r["时间"]})
    replace = bool(changed) and cr.change(batch["user_text"], record) == "替换"
    if changed:
        # A correction preserves all other slots and their independently scoped filters.
        selected = [dict(r) for r in group]
    else:
        selected = [dict(group[i]) for i in chosen]
        metric = cr.choose_metric(text, next(iter(kinds)), record)
        if metric is None or metric == "其他":
            raise Clarify(UNAVAILABLE)
        if metric == "同时询价与服务商":
            selected = [
                {**r, "指标": m}
                for r in selected
                for m in ("工单报价金额或审批状态", "承接服务商")
            ]
        elif metric != "沿用":
            if pos and metric != selected[0]["指标"]:
                mode = mt.select(
                    {"本轮": text},
                    record,
                    "用户有明确提出新的查询字段吗？只换序号、指代前一笔且未指定新指标时选沿用。",
                    ["沿用", "指定字段"],
                )
                if mode != "指定字段":
                    metric = "沿用"
            if metric != "沿用":
                for r in selected:
                    r["指标"] = metric
    cr.restrict_risk(text, selected, record)
    reply, context = cr.execute_items(
        db,
        actor,
        batch,
        selected,
        objects,
        periods,
        record,
        visible,
        steps,
        replaces=key if replace else None,
    )
    if context.get("read_set") and not context.get("dialogue_outcome"):
        context["thread_source"] = key
        if replace:
            context["changed_positions"] = changed
    return reply, context


def draft_status(db, actor, batch, index, source, visible, record):
    # A later unrelated draft cannot cancel, reopen or confirm this one.
    lineage = source["draft_id"]
    if not lineage:
        raise Clarify("无法确认这份历史草稿的最新状态，请核对当前草稿。")
    revisions = [r for r in index if r["draft_id"] == lineage]
    latest_row = lookup(db, actor, batch, revisions[-1]["id"], visible)
    draft = decoded(latest_row["scope_json"])["repair_draft"]
    if draft.get("state") == "cancelled":
        return "这份报修草稿已取消，未重新创建或提交。", {"calls": []}
    if (
        draft.get("state") in ("review", "collect")
        and topic_link.operation(batch["user_text"], {}, record) == topic_link.DRAFT
    ):
        preview = topic_link.review(db, actor, batch, draft)
        return preview.text, dict(
            intent="repair_request",
            repair_draft=preview.draft,
            query_refs=list(preview.references),
            calls=[],
        )
    raise Clarify("历史草稿不能直接办理，请核对当前草稿和设备编号。")


def answer(db, actor, batch, history, shops, record, visible, steps):
    text = batch["user_text"]
    coords = list(ROUND.finditer(text))
    if len(coords) > 1:
        raise Clarify(AMBIGUOUS)
    if coords:
        index = timeline(db, actor, batch)
        n = mt.number(coords[0][1])
        if n < 1 or n > len(index):
            raise Clarify(UNAVAILABLE)
        source = index[n - 1]
        if source["draft"]:
            lookup(db, actor, batch, source["id"], visible)
            return draft_status(db, actor, batch, index, source, visible, record)
        key = latest(index, source["id"])
        group = descriptor(lookup(db, actor, batch, key, visible), shops)
        if not group:
            raise Clarify(UNAVAILABLE)
        return replay(
            db,
            actor,
            batch,
            shops,
            record,
            visible,
            steps,
            key,
            group,
            None,
            ROUND.sub("", text),
        )
    if not history:
        return None
    last = decoded(history[0]["scope_json"])
    if last.get("thread_source") and mt.ORDINAL.search(text) and not entities(text):
        key = latest(timeline(db, actor, batch), last["thread_source"])
        group = descriptor(lookup(db, actor, batch, key, visible), shops)
        if group and len(group) > 1:
            return replay(
                db, actor, batch, shops, record, visible, steps, key, group, None, text
            )
    if len(history) < 10 or entities(text) or matched_stores(text, shops):
        return None
    # The active draft owns edits. A separate read can interrupt it without resuming a write.
    if last.get("repair_draft", {}).get("state") in ("collect", "review"):
        if edit_or_read(text, record) != "查询":
            return None
    else:
        span = reference(text, record)
        if span and pointer(text, record) != "历史主题":
            return None
        if not span and topic_link.operation(text, {}, record) != topic_link.DRAFT:
            return None
    topic = target(text, record)
    if topic in (None, "常规", "会话开头"):
        return None
    if topic == "身份与岗位":
        what = mt.select(
            {"用户消息": text},
            record,
            "用户最终要确认的是哪类权限？",
            ["授权门店", "其他"],
        )
        if what == "授权门店":
            return cr.consult(
                db,
                actor,
                batch,
                record,
                visible,
                steps,
                previous={},
                query_spec={"intent": "stores", "page": 0},
                at=batch["created_at"],
            )
        return None
    if topic == "报修草稿":
        if (
            last.get("repair_draft")
            or topic_link.operation(text, {}, record) != topic_link.DRAFT
        ):
            return None
        row = read_origins.latest_draft(db, actor, batch, visible)
        if not row:
            raise Clarify("当前没有可重新查看的报修草稿。")
        preview = topic_link.review(
            db, actor, batch, decoded(row["scope_json"])["repair_draft"]
        )
        return preview.text, dict(
            intent="repair_request",
            repair_draft=preview.draft,
            query_refs=list(preview.references),
            calls=[],
        )
    key, slot, group = by_subject(
        db, actor, batch, timeline(db, actor, batch), shops, visible, topic
    )
    return replay(
        db, actor, batch, shops, record, visible, steps, key, group, slot, text
    )
