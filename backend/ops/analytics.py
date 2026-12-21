"""Regional operations measures. Chat and the workbench share the same source rows."""

import re
from collections import defaultdict
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Query

from ops.business import list_stores
from ops.core import Actor, current_actor, get_db, now_business, require, rows
from ops.metric_registry import REGISTRY

router = APIRouter(prefix="/api/analytics")
METRICS = {k: (m.title, m.unit, m.kind) for k, m in REGISTRY.items()}
LOCAL = timedelta(hours=8)


def previous_month(start):
    return (start - timedelta(days=1)).replace(day=1)


def bounds(now, period):
    start = (now + LOCAL).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if period == "current":
        return start - LOCAL, now + timedelta(microseconds=1)
    return previous_month(start) - LOCAL, start - LOCAL


def source(db, ids, metric, start, end):
    if not ids:
        return []
    params = {f"s{i}": sid for i, sid in enumerate(ids)}
    binds = ",".join(":" + key for key in params)
    where = f"""w.store_id IN ({binds}) AND (w.status<>'cancelled' OR EXISTS (
        SELECT 1 FROM service_events cancelled WHERE cancelled.object_id=w.id
        AND cancelled.action='cancel' AND cancelled.created_at>=:end))"""
    if metric == "stores":
        sql = f"SELECT id,name AS label,id AS store_id,1 AS value FROM stores WHERE id IN ({binds})"
    elif metric == "equipment":
        sql = f"SELECT id,name AS label,store_id,1 AS value FROM equipment WHERE store_id IN ({binds})"
    elif metric in {"repeat", "fault_rate"}:
        if metric == "repeat":
            day = (end - timedelta(microseconds=1) + LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
            start = day - LOCAL - timedelta(days=29)
            valid = where
        else:
            valid = "w.status<>'cancelled'"
        matches = rows(db, f"""SELECT e.id,e.name AS label,e.store_id,w.id AS order_id
            FROM equipment e LEFT JOIN work_orders w ON w.equipment_id=e.id AND w.store_id=e.store_id
            AND {valid} AND w.created_at>=:start AND w.created_at<:end
            WHERE e.store_id IN ({binds}) ORDER BY e.id,w.id""", **params, start=start, end=end)
        equipment = {}
        for row in matches:
            item = equipment.setdefault(row["id"], dict(id=row["id"], label=row["label"], store_id=row["store_id"],
                                                        order_ids=[], value=0))
            if row["order_id"]:
                item["order_ids"].append(row["order_id"])
                item["value"] += 1
        return [r for r in equipment.values() if metric == "fault_rate" or r["value"] >= 2]
    elif metric == "repairs":
        sql = f"""SELECT w.id,w.title AS label,w.store_id,1 AS value,w.created_at AS occurred_at
            FROM work_orders w WHERE w.store_id IN ({binds}) AND w.status<>'cancelled'
            AND w.created_at>=:start AND w.created_at<:end"""
    elif metric == "open_overdue":
        sql = f"""SELECT w.id,w.title AS label,w.store_id,1 AS value,w.due_at AS occurred_at
            FROM work_orders w WHERE w.store_id IN ({binds}) AND w.due_at<:end
            AND w.status NOT IN ('cancelled','closed','awaiting_acceptance')"""
    elif metric in {"inspection_due", "inspection_abnormal"}:
        date_field = "i.due_at" if metric == "inspection_due" else "i.inspected_at"
        sql = f"""SELECT i.id,i.title AS label,i.store_id,1 AS value,{date_field} AS occurred_at
            FROM inspections i WHERE i.store_id IN ({binds}) AND {date_field}>=:start AND {date_field}<:end"""
        if metric == "inspection_abnormal":
            sql += " AND i.reading>i.limit_value"
    elif metric in {"maintenance_due", "maintenance_completed"}:
        date_field = "t.period_date" if metric == "maintenance_due" else "t.submitted_at"
        if metric == "maintenance_due":
            start = (start + LOCAL).date()
            end = (end - timedelta(microseconds=1) + LOCAL).date() + timedelta(days=1)
        sql = f"""SELECT t.id,p.title AS label,t.store_id,1 AS value,{date_field} AS occurred_at
            FROM maintenance_tasks t JOIN maintenance_plans p ON p.id=t.plan_id
            WHERE t.store_id IN ({binds}) AND {date_field}>=:start AND {date_field}<:end"""
    elif metric == "spend":
        sql = f"""SELECT c.id,w.title AS label,w.store_id,l.amount AS value,l.id AS settlement_id,l.created_at AS occurred_at
            FROM settlement_lines l JOIN cost_items c ON c.id=l.cost_item_id
            JOIN work_orders w ON w.id=c.order_id WHERE w.store_id IN ({binds}) AND l.created_at>=:start AND l.created_at<:end"""
    else:
        # A return or supplier change records the outgoing round before opening its successor.
        # Read the round and assignment that existed at cutoff, including later cancellations.
        sql = f"""SELECT w.id,w.title AS label,w.store_id,r.vendor_id,w.due_at,
            CASE WHEN r.completed_at<:end THEN r.completed_at END AS completed_at FROM work_orders w
            LEFT JOIN repair_rounds r ON r.order_id=w.id AND r.round_no=COALESCE((
                SELECT MIN(ev.round_no) FROM service_events ev WHERE ev.object_id=w.id
                AND ev.action IN ('return_repair','change_vendor') AND ev.created_at>=:end),w.round_no)
            WHERE {where} AND w.due_at>=:start AND w.due_at<:end"""
        if metric == "vendor":
            sql += """ AND r.vendor_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM service_events assigned WHERE assigned.object_id=w.id
                AND assigned.round_no=r.round_no AND assigned.action='dispatch' AND assigned.created_at>=:end)"""
        else:
            sql += " HAVING completed_at IS NULL OR completed_at>w.due_at"
    result = rows(db, sql + " ORDER BY store_id,id", **params, start=start, end=end)
    if metric in ("overdue", "vendor"):
        for row in result:
            row["value"] = int(
                bool(row["completed_at"] and row["completed_at"] <= row["due_at"])
            )
    return result


def value(metric, records):
    if metric in {"vendor", "fault_rate"}:
        return (
            round(100 * sum(bool(r["value"]) for r in records) / len(records), 2)
            if records
            else None
        )
    if metric == "spend":
        return sum((r["value"] for r in records), Decimal("0.00"))
    return len(records)


def grouped(records, key):
    groups = defaultdict(list)
    for row in records:
        groups[row[key]].append(row)
    return groups


def report(db, actor, metric, period, store_ids=(), page=1, size=25, *, chat_items=False, trend=False):
    require(
        actor.role in {"regional", "finance", "admin"}, "当前岗位无区域经营分析权限。"
    )
    require(
        metric in METRICS and period in ("current", "previous"), "指标或月份无效。", 422
    )
    definition = REGISTRY[metric]
    require(not definition.snapshot or (period == "current" and not trend),
            "该指标仅有当前台账或当前待办队列，缺少历史快照。可查当前值或选择报修数等期间指标。", 422)
    stores = {s["id"]: s["name"] for s in list_stores(db, actor)}
    require(all(s in stores for s in store_ids), "该门店不在当前授权范围。")
    if store_ids:
        stores = {s: stores[s] for s in dict.fromkeys(store_ids)}
    now = now_business(db)
    start, end = bounds(now, period)
    current = source(db, stores, metric, start, end)
    previous = (
        None
        if definition.snapshot
        else source(db, stores, metric, previous_month(start + LOCAL) - LOCAL, start)
    )
    prior = grouped(previous or [], "store_id")
    by_store = grouped(current, "store_id")

    def comparison(records, past):
        actual = value(metric, records)
        baseline = value(metric, past) if previous is not None else None
        counts = {}
        if metric in {"fault_rate", "vendor"}:
            counts = dict(numerator=sum(bool(r["value"]) for r in records), denominator=len(records))
        return dict(
            **counts,
            value=actual,
            previous=baseline,
            change_percent=round((actual - baseline) * 100 / baseline, 1)
            if baseline and actual is not None
            else None,
            difference=actual - baseline
            if baseline is not None and actual is not None
            else None,
        )

    summary = comparison(current, previous or [])
    groups = [
        dict(id=sid, name=name, **comparison(by_store[sid], prior[sid]))
        for sid, name in stores.items()
    ]
    groups.sort(key=lambda g: (g["value"] is None, -(g["value"] or 0), g["id"]))
    suppliers = []
    if metric == "vendor":
        by_vendor, prior_vendor = (
            grouped(current, "vendor_id"),
            grouped(previous or [], "vendor_id"),
        )
        for vid in sorted(by_vendor.keys() | prior_vendor.keys()):
            sample = by_vendor[vid]
            suppliers.append(
                dict(
                    id=vid,
                    due=len(sample),
                    on_time=sum(r["value"] for r in sample),
                    **comparison(sample, prior_vendor[vid]),
                )
            )
    current.sort(key=lambda r: (-(r["value"] or 0), r["id"]))
    page = min(max(1, page), max(1, (len(current) + size - 1) // size))
    title, unit, kind = METRICS[metric]
    def contributors(records):
        return {ref for r in records for ref in (r["id"], *r.get("order_ids", ()))}

    ref_ids = set(stores) | contributors(current) | contributors(previous or [])
    series = []
    if trend:
        left, right = start, end
        for index in range(6):
            sample = current if index == 0 else previous if index == 1 else source(db, stores, metric, left, right)
            ref_ids.update(contributors(sample))
            point = dict(month=(left + LOCAL).strftime("%Y-%m"), value=value(metric, sample))
            if chat_items:
                point["sources"] = source_links([r for r in sample if metric != "fault_rate" or r["value"]][:3], kind)
            if metric in {"vendor", "fault_rate"}:
                point.update(numerator=sum(bool(r["value"]) for r in sample), denominator=len(sample))
            series.append(point)
            right, left = left, previous_month(left + LOCAL) - LOCAL
        series.reverse()
    return dict(
        metric=metric,
        title=title,
        unit=unit,
        kind=kind,
        period=period,
        definition=asdict(definition),
        as_of=(now + LOCAL).isoformat(timespec="seconds"),
        trend=series,
        **summary,
        groups=groups,
        suppliers=suppliers,
        total=len(current),
        page=page,
        records=current[(page - 1) * size : page * size],
        **({"all_items": [dict(kind=kind, id=r["id"], label=r["label"]) for r in current]}
           if chat_items and len(current) > size else {}),
        references=sorted(ref_ids),
        previous_records=sorted(previous or [], key=lambda r: (-r["value"], r["id"]))[
            :3
        ],
    )


@router.get("")
def overview(
    metric: str = "spend",
    period: str = "current",
    store: list[str] = Query(default=[]),
    page: int = Query(1, ge=1),
    size: int = Query(25, ge=1, le=100),
    trend: bool = False,
    db=Depends(get_db),
    actor: Actor = Depends(current_actor),
):
    # Older workbenches kept the expense month selector when switching to the asset ledger.
    if metric == "equipment" and period == "previous" and not trend:
        period = "current"
    result = report(db, actor, metric, period, store, page, size, trend=trend)
    result.pop("references")
    return result


def match_chat(text, previous):
    from ops.metric_language import match
    return match(text, previous or {})


def source_links(records, kind):
    return [dict(kind=kind, id=r["id"], label=f"{r['id']} · {r['label']}") for r in records]


def chat_query(db, actor, text, previous=None):
    from ops.knowledge_data import result as paged_result
    from ops.metric_language import make_spec
    from ops.query_language import GENERIC_SHOP, Clarify

    previous = previous or {}
    matched = match_chat(text, previous)
    if matched is None:
        return None
    follow, turning_page = matched
    shops = list_stores(db, actor)
    ids = [s["id"] for s in shops if s["name"] in text or s["id"] in text.upper()]
    requested = re.findall(r"ST\d+", text.upper())
    residue = text
    for shop in shops:
        residue = residue.replace(shop["name"], " ")
    if (re.search(r"[\u4e00-\u9fffA-Za-z0-9]店(?!员|长|铺)", GENERIC_SHOP.sub(" ", residue))
        or any(s not in ids for s in requested) or actor.role not in {"regional", "finance", "admin"}):
        return dict(spec={"intent": "analytics"}, status="BLOCKED", text="当前权限无法查看该范围的经营分析。",
                    items=[], total=0, page=0, has_more=False, references=[])
    spec = make_spec(text, previous, follow, turning_page)
    spec["stores"] = ids or (previous.get("stores", []) if follow else [])
    if re.search(r"全部授权门店|所有门店", text) and not ids:
        spec["stores"] = []
    ordinal = re.search(r"第([一二两三四五六七八九十\d]+)家", text)
    if follow and not ids and ordinal:
        from ops.read_intent import number
        position = number(ordinal[1]) - 1
        selectable = previous.get("shown_stores", [])
        if not 0 <= position < len(selectable):
            raise Clarify("当前页没有这个门店序号，请提供门店编号。")
        spec["stores"] = [selectable[position]]
    elif follow and not ids and re.search(r"这家|该店|那家", text) and not spec["stores"]:
        winners = previous.get("winners", [])
        if len(winners) != 1:
            raise Clarify("请指定要下钻的门店编号。")
        spec["stores"] = winners
    code = spec["metric"]
    definition = REGISTRY[code]
    result = report(db, actor, code, spec["period"], spec["stores"], page=spec["page"] + 1,
                    size=10, chat_items=True, trend=spec["mode"] == "trend")
    unit = definition.unit
    def display(value):
        return "暂无可比数据" if value is None else f"{value}{unit}"

    month = "当前" if definition.snapshot else "本月" if spec["period"] == "current" else "上月"
    scope_name = "、".join(s["name"] for s in shops if s["id"] in spec["stores"]) or "授权范围"
    rule = definition.rule
    evidence = [rule, f"按上海业务月份核算，业务时钟 {result['as_of'].replace('T', ' ')}。对比期为上一个完整自然月。"]
    lines = [f"{month}{scope_name}的{definition.title}为{display(result['value'])}。"]
    if code in {"fault_rate", "vendor"}:
        lines.append(f"分子 {result['numerator']}，分母 {result['denominator']}。" if result["denominator"] else
                     "分母为零，当前范围没有可计算该比率的记录。")
    if spec["mode"] == "trend":
        lines.extend(f"{p['month']}　{display(p['value'])}" +
                     (f"（{p['numerator']}/{p['denominator']}）" if "denominator" in p else "")
                     for p in result["trend"])
        if spec["period"] == "current":
            lines.append(f"本月截至上海时间 {result['as_of'].replace('T', ' ')}。")
    elif not definition.snapshot:
        if result["difference"] is not None:
            delta_unit = " 个百分点" if unit == "%" else unit
            lines.append(f"上期为{display(result['previous'])}，相差 {result['difference']:+}{delta_unit}。")
            if unit != "%":
                lines.append(f"环比变化 {result['change_percent']:+}%。" if result["change_percent"] is not None
                             else "上期为零，暂无可比增幅。")
        else:
            lines.append("本期或上期缺少可作分母的记录，暂无可比变化。")
    groups = result["groups"]
    sources = source_links(result["records"], definition.kind)
    if code in {"repeat", "fault_rate"}:
        sources = [dict(kind="orders", id=oid, label=f"{oid} · {r['id']}")
                   for r in result["records"] for oid in r.get("order_ids", ())]
    if spec["mode"] == "ranking" and spec["group_by"] == "vendor":
        suppliers = [v for v in result["suppliers"] if v["due"]]
        def supplier_rate(v):
            return Decimal(v["on_time"]) / v["due"]
        ranked = sorted(suppliers, key=lambda v: ((1 if spec["least"] else -1) * supplier_rate(v), v["id"]))
        if spec["limit"]:
            ranked = ranked[:spec["limit"]]
        elif spec["extreme"] and ranked:
            ranked = [v for v in ranked if supplier_rate(v) == supplier_rate(ranked[0])]
        lines.extend(f"{v['id']}　{display(v['value'])}（{v['on_time']}/{v['due']} 单）。" for v in ranked)
        if not ranked:
            lines.append("期间内没有已分配服务商的到期有效工单。")
        view = dict(text="\n".join(lines), items=sources, total=result["total"], page=result["page"]-1,
                    has_more=result["page"]*10<result["total"], references=result["references"])
        if "all_items" in result:
            view["all_items"] = source_links(result["all_items"], definition.kind)
    elif spec["mode"] == "ranking":
        key = "difference" if spec["by_change"] else "value"
        def score(g):
            if spec["by_change"]:
                return abs(g[key])
            if code in {"vendor", "fault_rate"}:
                return Decimal(g["numerator"]) / g["denominator"]
            return g[key]
        eligible = [g for g in groups if g[key] is not None]
        ranked = sorted(eligible, key=lambda g: ((1 if spec["least"] else -1) * score(g), g["id"]))
        if spec["limit"]:
            ranked = ranked[:spec["limit"]]
        elif spec["extreme"] and ranked:
            best = score(ranked[0])
            ranked = [g for g in ranked if score(g) == best]
        spec["winners"] = [g["id"] for g in ranked]
        def label(g):
            change = f"，较上期变化 {g['difference']:+} {unit}" if spec["by_change"] else ""
            return f"{g['name']}（{g['id']}） · {definition.title} {display(g['value'])}{change}"
        if ranked:
            leaders = f"{len(ranked)} 家门店并列" if spec["extreme"] and not spec["limit"] and len(ranked)>1 else label(ranked[0])
            lines.append(f"{leaders}。" if leaders.endswith("并列") else leaders + "。")
        else:
            lines.append("当前没有具备分母的可排名门店。")
        view = paged_result(spec, ranked, "stores", "\n".join(lines), label, references=result["references"])
        view["choices"] = [dict(kind="stores", id=g["id"], label=label(g)) for g in ranked]
        if ranked and len(ranked) < len(groups):
            detail = report(db, actor, code, spec["period"], spec["winners"], size=10)
            sources = source_links(detail["records"], definition.kind)
        elif not ranked:
            sources = []
    else:
        spec["page"] = result["page"] - 1
        if spec["mode"] != "trend":
            for g in groups[:3]:
                lines.append(f"{g['name']}（{g['id']}）{display(g['value'])}。")
        for v in result["suppliers"]:
            lines.append(f"{v['id']}：到期 {v['due']} 单，其中 {v['on_time']} 单按期完成。")
        view = dict(text="\n".join(lines), items=source_links(result["records"], definition.kind),
                    total=result["total"], page=spec["page"], has_more=result["page"] * 10 < result["total"],
                    references=result["references"])
        if "all_items" in result:
            view["all_items"] = source_links(result["all_items"], definition.kind)
    if code == "spend":
        for tag, detail in (("本期", result["records"]), ("对比期", result["previous_records"])):
            if detail:
                view["text"] += "\n" + tag + "主要费用项：" + "、".join(f"{r['id']}（{r['value']} 元）" for r in detail[:3]) + "。"
    view["text"] += "\n" + rule
    if spec["mode"] == "trend":
        from fastapi.encoders import jsonable_encoder
        view["trend"] = jsonable_encoder(result["trend"])
        sources = list({i["id"]: i for point in reversed(result["trend"]) for i in point["sources"]}.values())
    return dict(**view, spec=spec, sources=sources[:10], evidence=evidence)
