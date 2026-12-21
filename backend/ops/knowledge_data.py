"""Read-only answers from the same scoped records used by the operations workbench."""

from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
from time import perf_counter

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from ops import business, query_period
from ops.query_period import CHINA_OFFSET
from ops.business_common import cost_record, inspection_record, order_record
from ops.business_finance import check_settlement_basis
from ops.chat_trace import step
from ops.core import DEMO_MODE, actor_by_id, now_business, one, real_now, require, rows
from ops.read_intent import COMPLETIONS, FAULT_RATE
from ops.store_status import INTENT as STORE_STATUS
from ops.sop import PROCEDURES


PAGE_SIZE = 10
STATUS = {
    "open": "待派工",
    "sourcing": "询价中",
    "dispatched": "已派工",
    "in_progress": "维修中",
    "awaiting_acceptance": "待验收",
    "closed": "已验收关单",
    "rework": "返修中",
    "cancelled": "已取消",
    "due": "待巡检",
    "passed": "合格",
    "abnormal": "异常待复查",
    "resolved": "复查合格，已销项",
    "pending": "待审批",
    "approved": "已批准",
    "rejected": "已驳回",
    "none": "无",
    "drafted": "已起草对账",
    "reserved": "已预占",
    "settled": "已结算",
    "released": "已释放",
    "returned": "退回返修",
    "accepted": "已验收",
    "submitted": "已提交完工",
    "superseded": "已被新版替代",
    "withdrawn": "已撤回",
}
KIND = {"ST": "stores", "EQ": "equipment", "WO": "orders", "IN": "inspections", "CI": "finance"}
ROLES = {
    "clerk": "门店店员",
    "manager": "门店店长",
    "regional": "区域负责人",
    "dispatcher": "区域调度",
    "vendor": "外包服务商",
    "finance": "财务",
    "technician": "维修工程师",
    "admin": "平台管理员",
}


def local_stamp(value):
    return (value + CHINA_OFFSET).strftime("%Y-%m-%d %H:%M")


def period_bounds(now, period):
    try:
        return query_period.bounds(now, period)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def in_period(value, bounds):
    return bool(value and (bounds is None or bounds[0] <= value < bounds[1]))


def read_target(db, actor, code):
    kind = code[:2]
    if kind == "ST":
        return business.get_store(db, actor, code)
    if kind == "EQ":
        return business.get_equipment(db, actor, code)
    if kind == "WO":
        return order_record(db, actor, code)
    if kind == "IN":
        return inspection_record(db, actor, code)
    if kind == "CI":
        cost, order = cost_record(db, actor, code)
        return {**cost, "store_id": order["store_id"], "equipment_id": order["equipment_id"]}
    require(False, "此编号不属于可查询的业务对象。", 422)


def common_filters(records, spec):
    term = (spec.get("term") or "").strip().casefold()
    target, store, category = spec.get("target"), spec.get("store_id"), spec.get("category")
    for r in records:
        if spec.get("store_ids") and (r.get("store_id") or r["id"]) not in spec["store_ids"]:
            continue
        identity = (r["id"], r.get("store_id"), r.get("equipment_id"), r.get("order_id"))
        if store and store not in (r["id"], r.get("store_id")):
            continue
        if target and not any(key in identity for key in spec.get("linked_ids", (target,))):
            continue
        if category and r.get("category") != category:
            continue
        words = (
            r.get(key) for key in ("id", "name", "store_name", "title", "equipment_name", "serial_number")
        )
        if term and not any(term in str(word).casefold() for word in words if word):
            continue
        yield r


def result(spec, records, kind, heading, render, *, references=()):
    """All contributors are retained for subsequent authorization checks, including off-page rows."""
    total = len(records)
    page = spec.get("page") or 0
    require(type(page) is int and page >= 0, "页码无效。", 422)
    start = page * PAGE_SIZE
    all_items = [{"kind": kind, "id": row["id"], "label": render(row)} for row in records]
    items = all_items[start : start + PAGE_SIZE]
    lines = [f"{index}. {item['label']}" for index, item in enumerate(items, 1)]
    if total > PAGE_SIZE and items:
        heading += f" 当前显示第 {start + 1}–{start + len(items)} 条。"
    if page and not items:
        heading += " 这一页没有记录。"
    ids = [spec.get("target"), spec.get("store_id"), *references, *(r["id"] for r in records)]
    return {
        "text": "\n".join([heading, *lines]),
        "items": items,
        **({"all_items": all_items} if total > PAGE_SIZE else {}),
        "total": total,
        "page": page,
        "has_more": start + len(items) < total,
        "references": list(dict.fromkeys(x for x in ids if x)),
    }


def inventory(db, actor, spec, scope_name):
    if spec["intent"] == "stores":
        records = list(common_filters(business.list_stores(db, actor), spec))
        view = result(
            spec,
            records,
            "stores",
            f"{scope_name}可查看 {len(records)} 家门店。",
            lambda r: f"{r['name']} {r['id']} · {r['region_name']} · {r['address']}",
        )
        if spec.get("count_only"):
            view["summary_text"] = f"{scope_name}共有 {len(records)} 家门店。"
            view["text"] = view["summary_text"]
        return view
    records = list(common_filters(business.list_equipment(db, actor), spec))
    category = spec.get("category") or ""
    heading = f"{scope_name}共有 {len(records)} 台{category}设备。"
    references = []
    if spec.get("in_repair"):
        orders = [r for r in order_rows(db, actor, spec) if r["status"] == "in_progress"]
        equipment_ids = {r["equipment_id"] for r in orders}
        records = [r for r in records if r["id"] in equipment_ids]
        references = [r["id"] for r in orders]
        heading = f"{scope_name}有 {len(records)} 台{category}设备正在维修。"
    counts = Counter(r["category"] for r in records)
    if len(counts) > 1:
        heading += "其中" + "、".join(f"{name} {n} 台" for name, n in counts.items()) + "。"
    return result(
        spec,
        records,
        "equipment",
        heading,
        lambda r: f"{r['id']} {r['name']} · {r['store_name']} {r['store_id']} · "
        f"{r['category']} · 序列号 {r['serial_number']}",
        references=references,
    )


def rank_equipment_by_store(db, actor, spec, scope_name, steps=None):
    started = perf_counter()
    stores = [
        s for s in business.list_stores(db, actor) if not spec.get("store_id") or s["id"] == spec["store_id"]
    ]
    assets = list(common_filters(business.list_equipment(db, actor), spec))
    if steps is not None:
        steps.append(
            step(
                "读取门店与设备台账",
                f"授权范围内有 {len(stores)} 家待比较门店，筛选后有 {len(assets)} 台可见设备。",
                started,
            )
        )
    started = perf_counter()
    counts = Counter(r["store_id"] for r in assets)
    ascending = spec.get("sort") == "ascending"
    ranked = sorted(stores, key=lambda s: (counts[s["id"]] * (1 if ascending else -1), s["id"]))
    qualifier = spec.get("term") or spec.get("category") or ""
    direction = "最少" if ascending else "最多"
    evidence = f"已比较 {len(stores)} 家授权门店的{qualifier}设备数，共计 {len(assets)} 台。"
    selected, peers = [], []
    if ranked:
        first = ranked[0]
        first_count = counts[first["id"]]
        peers = [s for s in ranked if counts[s["id"]] == first_count]
        if spec.get("selection") == "all":
            selected = ranked
        elif spec.get("selection") == "ties":
            selected = peers
        else:
            selected = ranked[: spec["limit"]]
        heading = f"{first['name']}（{first['id']}）有 {first_count} 台{qualifier}设备，在 {len(stores)} 家可见门店中数量{direction}。"
        if len(peers) > 1:
            tie = f"{len(peers)} 家门店并列{direction}，每家 {first_count} 台。"
            heading = f"比较了 {len(stores)} 家可见门店的{qualifier}设备数。{tie}"
            evidence += tie
        if spec.get("selection") == "limit" and len(selected) == 1 and len(peers) > 1:
            heading += f"按门店编号升序选取一家，为{first['name']}（{first['id']}）。"
        elif spec.get("selection") != "ties" and len(selected) > 1:
            heading += f" 按设备数{'升' if ascending else '降'}序列出 {len(selected)} 家，数量相同时按门店编号升序选取。"
    else:
        heading = f"{scope_name}没有可比较的门店。"

    def label(s):
        return f"{s['name']} {s['id']} · {counts[s['id']]} 台{qualifier}设备"

    view = result(
        spec,
        selected,
        "stores",
        heading,
        label,
        references=[*(s["id"] for s in stores), *(a["id"] for a in assets)],
    )
    selected_ids = {s["id"] for s in selected}
    view["choices"] = [
        {"id": s["id"], "kind": "stores", "label": label(s)} for s in peers if s["id"] in selected_ids
    ]
    view["evidence"] = [evidence]
    if len(selected) == 1 and spec["selection"] == "limit" and not spec.get("page"):
        view["text"] = heading
    if steps is not None:
        empty = sum(counts[s["id"]] == 0 for s in stores)
        steps.append(
            step(
                "按门店汇总并排序",
                f"按设备所属门店计数，含 {empty} 家零设备门店；"
                f"按数量{'升' if ascending else '降'}序、门店编号升序排列。{evidence}",
                started,
            )
        )
    return view


def order_rows(db, actor, spec):
    clause, params = business.order_scope(db, actor)
    found = rows(
        db,
        f"""SELECT w.*,e.name AS equipment_name,e.category,s.name AS store_name
        FROM work_orders w JOIN equipment e ON e.id=w.equipment_id JOIN stores s ON s.id=w.store_id
        WHERE {clause} ORDER BY w.created_at DESC,w.id""",
        **params,
    )
    return list(common_filters(found, spec))


def order_label(row):
    priority = "紧急" if row["priority"] == "urgent" else "普通"
    return (
        f"{row['id']} {row['title']} · {row['store_name']} {row['equipment_id']} · "
        f"{priority}，{STATUS[row['status']]}，截止 {local_stamp(row['due_at'])}"
    )


def filter_order_status(records, spec, now):
    if spec.get("priority") in ("normal", "urgent"):
        records = [r for r in records if r["priority"] == spec["priority"]]
    status = spec.get("status")
    if status in ("open", "overdue", "urgent", "pending") or spec.get("sort") == "priority":
        records = [r for r in records if r["status"] not in ("closed", "cancelled")]
    if status == "unassigned":
        records = [r for r in records if r["status"] == "open"]
    elif status == "overdue":
        records = [r for r in records if r["status"] != "awaiting_acceptance" and r["due_at"] <= now]
    elif status == "urgent":
        records = [r for r in records if r["priority"] == "urgent"]
    elif status == "pending":
        records = [r for r in records if r["financial_status"] == "pending"]
    elif status and status != "open":
        records = [r for r in records if r["status"] == status]
    return records


def store_operations(db, actor, spec, now, steps):
    shops = list(business.list_stores(db, actor))
    by_id = {shop["id"]: shop for shop in shops}
    selected = spec.get("store_ids") or list(by_id)
    require(set(selected) <= by_id.keys(), "原查询中的门店已超出当前授权范围。")
    scoped = set(selected)
    if not selected:
        return result(spec, [], "stores", "当前账号没有可核对的授权门店。", lambda shop: shop["name"])

    basis = spec["basis"]
    checks = []
    orders_seen, inspections_seen = True, actor.role != "vendor"
    work, inspection = [], []
    if basis in ("operations", "urgent"):
        started = perf_counter()
        try:
            with db.begin_nested():
                work = filter_order_status(order_rows(db, actor, {}), {"status": "urgent"}, now)
        except SQLAlchemyError:
            orders_seen = False
        work = [record for record in work if record["store_id"] in scoped]
        detail = f"{len(work)} 张未完结紧急工单。" if orders_seen else "紧急工单来源暂时无法读取。"
        checks.append(detail)
        steps.append(step("核对紧急报修", detail, started))
    if inspections_seen and basis in ("operations", "inspection"):
        started = perf_counter()
        try:
            with db.begin_nested():
                inspection = [r for r in business.list_inspections(db, actor) if r["store_id"] in scoped]
        except SQLAlchemyError:
            inspections_seen = False
        detail = (
            f"{sum(r['status'] == 'abnormal' for r in inspection)} 项未销项巡检异常。"
            if inspections_seen else "巡检记录来源暂时无法读取。"
        )
        checks.append(detail)
        steps.append(step("核对巡检异常", detail, started))

    urgent, abnormal = defaultdict(list), defaultdict(list)
    checked, pending = set(), set()
    for record in work:
        urgent[record["store_id"]].append(record)
    for record in inspection:
        oid = record["store_id"]
        if record["inspected_at"] is not None:
            checked.add(oid)
        if record["status"] == "abnormal":
            abnormal[oid].append(record)
        elif record["status"] == "due" and record["due_at"] <= now:
            pending.add(oid)

    def names(ids):
        return "、".join(by_id[oid]["name"] for oid in selected if oid in ids)

    def links(orders, inspections):
        sources = [
            {"kind": "orders", "id": r["id"], "label": order_label(r)} for r in orders
        ]
        sources += [
            {"kind": "inspections", "id": r["id"],
             "label": f"{r['id']} · {by_id[r['store_id']]['name']} · {r['title']} · 未销项"}
            for r in inspections
        ]
        return sources

    stamp = f"核对时间 {local_stamp(now)}（北京时间）。"
    if actor.role == "vendor":
        reply = "服务商只能查看分配给自己的工单，当前权限无法核对整店状况或巡检异常。"
        if basis in ("urgent", "operations") and orders_seen:
            reply += f"在本次门店范围内，你的受派工单中有 {len(work)} 张未完结紧急工单。"
        sources = links(work, [])
        view = result(spec, [], "stores", f"{reply}\n{stamp}", lambda shop: shop["name"],
                      references=[*selected, *(r["id"] for r in sources)])
        return {**view, "sources": sources, "evidence": checks}

    issues = set(urgent) | set(abnormal)
    available = set(selected)
    if basis in ("urgent", "operations") and not orders_seen:
        available.clear()
    if basis in ("inspection", "operations"):
        available.intersection_update(checked if inspections_seen else ())
    clear = available - issues
    unknown = scoped - available - issues
    label = {"urgent": "未完结紧急报修", "inspection": "未销项巡检异常",
             "operations": "未完结紧急报修或未销项巡检异常"}[basis]

    def rank(oid):
        records = urgent.get(oid) or abnormal[oid]
        return (oid not in urgent, min(r["due_at"] for r in records))

    def observed_facts(oid):
        facts = []
        if oid in urgent:
            facts.append(f"{len(urgent[oid])} 张未完结紧急工单")
        if oid in abnormal:
            facts.append(f"{len(abnormal[oid])} 项未销项巡检异常")
        return facts

    def describe_issue(oid):
        return f"{by_id[oid]['name']}（{'、'.join(observed_facts(oid))}）"

    def store_label(shop):
        return " · ".join([f"{shop['name']} {shop['id']}", *observed_facts(shop["id"])])

    selection = spec["selection"]
    issue_order = sorted(issues, key=lambda oid: (*rank(oid), oid))
    relevant = list(issue_order) if selection != "clear" else [oid for oid in selected if oid in clear]
    if selection == "overview":
        relevant += [oid for oid in selected if oid in clear]
    if spec.get("priority") and issue_order:
        best = [oid for oid in issue_order if rank(oid) == rank(issue_order[0])]
        lead = "并列优先跟进" if len(best) > 1 else "优先跟进"
        summary = f"{lead}{'、'.join(map(describe_issue, best))}，最早截止时间为 {local_stamp(rank(best[0])[1])}。"
        others = [oid for oid in issue_order if oid not in best]
        if others:
            summary += f"\n另有 {len(others)} 家门店有待处理问题，依次是{'、'.join(map(describe_issue, others))}。"
    elif selection == "clear":
        summary = f"在已核对的记录中，{len(clear)} 家门店没有{label}"
        if clear:
            summary += f"，分别是{names(clear)}"
        summary += "。"
    else:
        summary = f"查到 {len(issues)} 家门店有{label}"
        if issues:
            summary += "，包括" + "、".join(map(describe_issue, issue_order))
        summary += "。"
        if selection == "overview":
            summary += f"\n另有 {len(clear)} 家门店在已核对的记录中无上述待处理问题"
            if clear:
                summary += f"，分别是{names(clear)}"
            summary += "。"
    if not orders_seen or (not inspections_seen and basis in ("operations", "inspection")):
        summary = "部分来源暂时无法读取。以下为已核实的记录。\n" + summary
    if unknown:
        summary += f"\n{len(unknown)} 家门店暂无法核对完整口径（{names(unknown)}）。"
    unavailable = (
        (not inspections_seen and not orders_seen)
        or (basis == "urgent" and not orders_seen)
        or (basis == "inspection" and not inspections_seen)
    )
    if unavailable:
        summary = "相关记录暂时无法读取，请稍后重试。"
    if pending:
        summary += f"\n{len(pending)} 家另有到期未执行的巡检（{names(pending)}）。"
    sources = links(
        [record for oid in relevant for record in urgent.get(oid, ())],
        [record for oid in relevant for record in abnormal.get(oid, ())],
    )
    summary = f"{summary}\n{stamp}"
    view = result(spec, [by_id[oid] for oid in relevant], "stores", summary, store_label,
                  references=[*selected, *(r["id"] for r in sources)])
    return {**view, "summary_text": summary, "sources": sources, "evidence": checks,
            **({"status": "BLOCKED"} if unavailable else {})}


def order_detail_answer(db, actor, spec, order):
    oid = order["id"]
    if spec["detail"] == "quote":
        latest = max(order["quotes"], key=lambda q: (q["round_no"], q["revision_no"], q["created_at"]), default=None)
        detail = "暂无报价记录。"
        if latest:
            amount = "" if spec.get("status_only") else f"¥{latest['amount']:,.2f}，"
            detail = f"最新报价 {latest['id']}，{amount}{STATUS.get(latest['status'], latest['status'])}。"
    else:
        vendor = order.get("vendor_id")
        detail = f"当前服务商编号 {vendor}。" if vendor else "当前未指定外部服务商。"
        if vendor and order.get("contract_id"):
            contracts = business.list_contracts(db, actor, order["contract_id"])
            if contracts:
                detail += f" 关联合同 {contracts[0]['name']}（{contracts[0]['id']}）。"
    return result(spec, [order], "orders", f"工单 {oid} · {detail}", lambda row: row["title"])


def orders(db, actor, spec, scope_name, now, bounds):
    records = filter_order_status(order_rows(db, actor, spec), spec, now)
    status = spec.get("status")
    date_field = "due_at" if status == "overdue" else "created_at"
    if spec.get("valid_only"):
        records = [r for r in records if r["status"] != "cancelled"]
    if spec.get("completed_only"):
        facts = fetch_repair_facts(db, actor, {**spec, "metric": COMPLETIONS}, at=now)
        ids = {w["id"] for w in facts["orders"]}
        records = [r for r in records if r["id"] in ids]
    else:
        records = [r for r in records if in_period(r[date_field], bounds)]
    if spec.get("sort") == "priority":
        records.sort(key=lambda r: (r["priority"] != "urgent", r["due_at"], r["id"]))
    filters = {
        "open": "未结",
        "unassigned": "待派工",
        "overdue": "逾期",
        "urgent": "紧急",
        "pending": "待批报价的",
    }
    work_label = "报修单" if spec.get("count_reports") else "工单"
    if spec.get("priority") and status != "urgent":
        work_label = ("紧急" if spec["priority"] == "urgent" else "普通") + work_label
    heading = f"{scope_name}{period_text(spec)}有 {len(records)} 张{filters.get(status, STATUS.get(status, ''))}{work_label}。"
    evidence = []
    if spec.get("completed_only"):
        units = spec.get("completed_unit")
        count = len({r["equipment_id"] for r in records}) if units == "equipment" else (
            sum(r["id"] in ids for r in facts["orders"]) if units == "round" else len(records)
        )
        unit = {"equipment": "台设备已提交完工", "round": "次维修已提交完工"}.get(units, "张工单有完工记录")
        heading = f"{scope_name}{period_text(spec)}有 {count} {unit}。"
        evidence.append("按维修轮次的提交完工时间统计。")
    elif bounds:
        evidence.append("按工单截止时间筛选。" if date_field == "due_at" else "按报修单创建时间统计。")
    if bounds:
        demo_day = (
            DEMO_MODE
            and spec.get("period") in ("today", "yesterday")
            and (now + CHINA_OFFSET).date() != (real_now() + CHINA_OFFSET).date()
        )
        prefix = "按演示业务日期统计，" if demo_day else ""
        heading += f" {prefix}{query_period.describe(bounds)}。"
    if spec.get("explain_open") and records and spec.get("sort") == "priority":
        top = records[0]
        state = "等待报价审批" if top["financial_status"] == "pending" else STATUS[top["status"]]
        heading = f"{scope_name}{period_text(spec)}最需要先跟进的是 {top['id']}。台账记录的当前环节是{state}，截止时间是北京时间 {local_stamp(top['due_at'])}。"
        evidence.extend(("先按紧急程度、再按截止时间排序。", "当前环节取自工单状态及报价审批记录。"))
    elif spec.get("explain_open") and records:
        blockers = [
            f"{r['id']} {'等待报价审批' if r['financial_status'] == 'pending' else STATUS[r['status']]}"
            for r in records[:3]
        ]
        heading += " 台账记录的当前环节：" + "、".join(blockers) + "。"
        evidence.append("当前环节取自工单状态及报价审批记录。")
    if records and spec.get("sort") == "priority" and not spec.get("explain_open"):
        heading += f" 建议先跟进 {records[0]['id']}，排序先看紧急程度，再看截止时间。"
    view = result(spec, records, "orders", heading, order_label)
    if spec.get("concise") or spec.get("count_reports"):
        view["summary_text"] = heading
    view["measure_value"] = count if spec.get("completed_only") else len(records)
    if evidence:
        view["evidence"] = evidence
    return view


def period_text(spec):
    return query_period.label(spec.get("period"))


def fetch_repair_facts(db, actor, spec, *, at=None):
    """Return authorized, serializable inputs for the repair ranking analyst."""
    started = perf_counter()
    actor, spec, target, _, now, bounds = prepare_query(db, actor, spec, at=at)
    group = spec.get("group_by", "store")
    require(group in ("store", "equipment"), "请选择按门店或按设备比较报修次数。", 422)
    store_id = spec.get("store_id")
    if target:
        store_id = target.get("store_id") or target["id"]
    stores = [
        {"id": s["id"], "name": s["name"]}
        for s in business.list_stores(db, actor)
        if (not store_id or s["id"] == store_id) and (
            not spec.get("store_ids") or s["id"] in spec["store_ids"]
        )
    ]
    equipment = []
    asset_ids = None
    if group == "equipment" or spec.get("metric") == FAULT_RATE or spec.get("term") or spec.get("category"):
        asset_filter = {k: spec[k] for k in ("term", "category") if spec.get(k)}
        asset_filter["store_id"] = store_id
        target_asset = (target.get("equipment_id") or target["id"]) if target else ""
        if target_asset.startswith("EQ"):
            asset_filter["target"] = target_asset
        equipment = [
            {"id": e["id"], "name": e["name"], "store_id": e["store_id"]}
            for e in common_filters(business.list_equipment(db, actor), asset_filter)
        ]
        asset_ids = {e["id"] for e in equipment}
    clause, params = business.order_scope(db, actor)
    if store_id:
        clause += " AND w.store_id=:store"
        params["store"] = store_id
    completed = spec.get("metric") == COMPLETIONS
    source = "work_orders w"
    round_field = ""
    date_field = "w.created_at"
    if completed:
        source += " JOIN repair_rounds r ON r.order_id=w.id"
        round_field = ",r.round_no"
        date_field = "r.completed_at"
        clause += " AND r.completed_at IS NOT NULL"
        if actor.role == "vendor":
            clause += " AND r.vendor_id=:round_vendor"
            params["round_vendor"] = actor.vendor_id
    if bounds:
        clause += f" AND {date_field}>=:start AND {date_field}<:end"
        params.update(start=bounds[0], end=bounds[1])
    orders = rows(
        db,
        f"""SELECT w.id,w.store_id,w.equipment_id,w.status,w.priority,w.due_at,w.financial_status{round_field}
        FROM {source} WHERE {clause} AND w.status<>'cancelled' ORDER BY w.id""",
        **params,
    )
    object_filter = {k: spec[k] for k in ("target", "linked_ids") if spec.get(k) is not None}
    store_ids = {s["id"] for s in stores}
    matching = [
        {"id": w["id"], "store_id": w["store_id"], "equipment_id": w["equipment_id"], "round_no": w.get("round_no")}
        for w in common_filters(filter_order_status(orders, spec, now), object_filter)
        if w["store_id"] in store_ids and (asset_ids is None or w["equipment_id"] in asset_ids)
    ]
    period = period_text(spec) or "全部时间"
    return {
        "stores": stores,
        "equipment": equipment,
        "orders": matching,
        "scope_refs": [spec[k] for k in ("store_id", "target") if spec.get(k)],
        "read_step": step(
            "读取完工轮次" if completed else "读取报修工单",
            f"{period}按完工时间筛选，查到 {len(matching)} 次已完成维修。" if completed else f"{period}按报修创建时间筛选，在 {len(stores)} 家授权门店查到 {len(matching)} 张符合条件的未取消工单。",
            started,
        ),
    }


def summarize_fault_rates(spec, facts, steps):
    assets = {e["id"]: e["store_id"] for e in facts["equipment"]}
    totals = Counter(assets.values())
    orders = [w for w in facts["orders"] if assets.get(w["equipment_id"]) == w["store_id"]]
    affected = {w["equipment_id"] for w in orders}
    counts = Counter(assets[eq] for eq in affected)
    rates = {sid: Fraction(counts[sid], total) for sid, total in totals.items()}
    ascending = spec.get("sort") == "ascending"
    ranked = sorted((s for s in facts["stores"] if s["id"] in rates),
                    key=lambda s: ((1 if ascending else -1) * rates[s["id"]], s["id"]))
    peers = [s for s in ranked if rates[s["id"]] == rates[ranked[0]["id"]]]
    selection = spec.get("selection", "ties")
    if selection == "limit":
        selected = ranked[:spec["limit"]]
    elif selection == "all":
        selected = ranked
    else:
        selected = peers

    def ratio(s):
        sid = s["id"]
        return f"{float(rates[sid])*100:.2f}%（{counts[sid]}/{totals[sid]} 台）"

    period = period_text(spec) or "全部可见历史"
    rule = "期间内有有效报修的不同设备数 ÷ 当前可见登记设备数；同一设备多次报修只计一台。"
    if ranked and not affected:
        heading = f"{period}，{len(ranked)} 家可比较门店均无有效报修，故障率均为 0.00%。"
    elif peers:
        direction = "最低" if ascending else "最高"
        leader = peers[0]
        subject = f"{leader['name']}（{leader['id']}）" if len(peers) == 1 else f"{len(peers)} 家门店并列"
        sid = leader["id"]
        value = ratio(leader) if len(peers) == 1 else f"{float(rates[sid])*100:.2f}%"
        heading = f"{period}，{subject}故障率{direction}，为 {value}。"
    else:
        heading = f"{period}，当前范围没有可作分母的登记设备，无法计算故障率。"
    def label(s):
        return f"{s['name']} {s['id']} · {ratio(s)}"

    refs = [*facts["scope_refs"], *(s["id"] for s in facts["stores"]), *assets, *(w["id"] for w in orders)]
    view = result(spec, selected, "stores", heading + " 口径：" + rule, label, references=refs)
    shown = {s["id"] for s in selected}
    view["choices"] = [{"id": s["id"], "kind": "stores", "label": label(s)} for s in peers if s["id"] in shown]
    sources = [w for w in orders if w["store_id"] in shown]
    view["source_total"] = len(sources)
    view["sources"] = [{"id": w["id"], "kind": "orders", "label": w["id"] + " · " + w["equipment_id"]}
                       for w in sources[:PAGE_SIZE]]
    evidence = f"按报修创建时间筛选，排除已取消工单。{len(ranked)} 家门店参与比较，{len(facts['stores'])-len(ranked)} 家无登记设备。"
    view["evidence"] = [rule, evidence]
    if steps is not None:
        steps.append(step("计算门店故障率", evidence))
    return view


def summarize_repair_facts(spec, facts, steps=None):
    if spec.get("metric") == FAULT_RATE:
        return summarize_fault_rates(spec, facts, steps)
    started = perf_counter()
    by_device = spec.get("group_by") == "equipment"
    kind, unit, noun, key = (
        ("equipment", "台", "设备", "equipment_id") if by_device else ("stores", "家", "门店", "store_id")
    )
    candidates = facts[kind]
    completed = spec.get("metric") == COMPLETIONS
    entries = {(w["id"], w.get("round_no") if completed else None): w for w in facts["orders"]}
    counts = Counter(w[key] for w in entries.values())
    orders = {w["id"]: w for w in entries.values()}.values()
    ascending = spec.get("sort") == "ascending"
    direction = "最少" if ascending else "最多"
    ranked = sorted(candidates, key=lambda r: (counts[r["id"]] * (1 if ascending else -1), r["id"]))
    period = period_text(spec) or "全部时间"
    qualifier = spec.get("term") or spec.get("category") or ""
    event = "完工" if completed else "报修"
    metric = qualifier + event
    selected = []
    peers = []
    if not ranked:
        heading = f"{period}，授权范围内没有可比较{metric}次数的{noun}。"
    elif not counts:
        heading = f"{period}，{len(ranked)} {unit}可见{noun}均无符合条件的{metric}记录（0 次）。"
    else:
        best = counts[ranked[0]["id"]]
        peers = [r for r in ranked if counts[r["id"]] == best]
        selection = spec.get("selection", "ties")
        if selection == "limit":
            limit = spec.get("limit")
            require(type(limit) is int and limit > 0, "排名条数须为正整数。", 422)
            selected = ranked[:limit]
        else:
            selected = ranked if selection == "all" else peers
        first = ranked[0]
        if len(peers) == 1:
            heading = f"{period}，{first['name']}（{first['id']}）{metric}{direction}，共 {best} 次。"
        else:
            heading = f"{period}，{len(peers)} {unit}{noun}的{metric}次数并列{direction}，均为 {best} 次。"
            if len(selected) < len(peers):
                heading += f"按{noun}编号升序列出前 {len(selected)} {unit}。"
    store_names = {s["id"]: s["name"] for s in facts["stores"]}

    def label(record):
        location = f" · {store_names[record['store_id']]}" if by_device else ""
        return f"{record['name']} {record['id']}{location} · {event} {counts[record['id']]} 次"

    refs = [
        *facts["scope_refs"],
        *(s["id"] for s in facts["stores"]),
        *(e["id"] for e in facts["equipment"] if by_device),
        *(w[k] for w in orders for k in ("id", "equipment_id")),
    ]
    # The raw identifiers have been normalized and authorized by the retrieval node.
    view = result({"page": spec.get("page")}, selected, kind, heading, label, references=refs)
    selected_ids = {r["id"] for r in selected}
    view["choices"] = [
        {"id": r["id"], "kind": kind, "label": label(r)} for r in peers if r["id"] in selected_ids
    ]
    sources = [w for w in orders if w[key] in selected_ids]
    view["source_total"] = len(sources)
    view["sources"] = [
        {"id": w["id"], "kind": "orders", "label": f"{w['id']} · {w['equipment_id']}"}
        for w in sources[:PAGE_SIZE]
    ]
    if len(selected) == 1 and counts and len(peers) == 1 and not spec.get("page"):
        view["text"] = heading
    evidence = (
        f"按工单编号去重，排除已取消工单。共 {sum(counts.values())} 张，比较 {len(ranked)} {unit}{noun}。"
    )
    when = "报修创建时间"
    if completed:
        when = "维修轮次完工时间"
        evidence = f"同一工单每轮完工计一次，排除已取消工单。共 {sum(counts.values())} 次，比较 {len(ranked)} {unit}{noun}。"
    view["evidence"] = [f"{period}按{when}统计。{evidence}"]
    if steps is not None:
        zeros = len(ranked) - len(counts)
        steps.append(
            step(
                f"按{noun}汇总{event}次数",
                f"{evidence}其中 {zeros} {unit}为零，按次数{'升' if ascending else '降'}序、编号升序排列。",
                started,
            )
        )
    return view


def repairs(db, actor, spec, scope_name, bounds):
    if spec.get("term") and not (spec.get("target") or "").startswith(("EQ", "WO")):
        candidates = list(common_filters(business.list_equipment(db, actor), spec))
        if len(candidates) > 1:
            heading = (
                f"{scope_name}有 {len(candidates)} 台匹配“{spec['term']}”的设备。请选择要查维修记录的设备。"
            )
            selection = result(
                spec,
                candidates,
                "equipment",
                heading,
                lambda r: f"{r['id']} {r['name']} · {r['store_name']} {r['store_id']}",
            )
            return {**selection, "needs_device": True}
        if len(candidates) == 1:
            eq = candidates[0]
            spec = {**spec, "target": eq["id"]}
            scope_name = f"{eq['name']} {eq['id']}（{eq['store_name']}）"
    found = [r for r in order_rows(db, actor, spec) if in_period(r["created_at"], bounds)]
    completed = sum(r["status"] == "closed" for r in found)
    heading = f"{scope_name}{period_text(spec)}有 {len(found)} 次报修，其中 {completed} 张工单已验收关单。"
    references = []

    def history(row):
        oid = row["id"]
        detail = business.get_work_order(db, actor, oid)
        line = f"{oid} {row['title']} · {row['store_name']} · 报修于 {local_stamp(row['created_at'])}，{STATUS[row['status']]}。"
        finished = [r for r in detail["rounds"] if r["completed_at"]]
        for r in finished:
            decision = STATUS.get(r["decision"], "待验收")
            line += (
                f" 第 {r['round_no']} 轮于 {local_stamp(r['completed_at'])} 完工，"
                f"{r['work_note'] or '无维修说明'}，{decision}。"
            )
        if not finished:
            line += " 当前可见轮次尚无完工记录。"
        if actor.role != "vendor":
            origins = rows(
                db,
                """SELECT DISTINCT i.* FROM inspections i LEFT JOIN inspection_readings r
                ON r.inspection_id=i.id WHERE i.store_id=:store AND (i.order_id=:id OR r.order_id=:id)
                ORDER BY i.period_key DESC,i.id""",
                id=oid,
                store=row["store_id"],
            )
            for item in origins:
                references.append(item["id"])
                line += f" 关联巡检 {item['id']}，{reading_label(item)}。"
        return line

    return result(spec, found, "orders", heading, history, references=references)


def reminders(db, actor, spec, scope_name, bounds):
    visible = {r["id"]: r for r in order_rows(db, actor, spec)}
    clause, params = business.order_scope(db, actor)
    if actor.role == "vendor":
        clause += " AND ev.vendor_id=:vendor"
    events = rows(
        db,
        f"""SELECT ev.*,a.name AS actor_name FROM service_events ev
        JOIN work_orders w ON w.id=ev.object_id LEFT JOIN accounts a ON a.id=ev.actor_id
        WHERE {clause} AND ev.action='urge' ORDER BY ev.created_at DESC,ev.id DESC""",
        **params,
    )
    grouped = {}
    for event in events:
        oid = event["object_id"]
        if oid in visible and in_period(event["created_at"], bounds):
            grouped.setdefault(oid, []).append(event)
    records = [visible[oid] for oid in grouped]
    count = sum(len(events) for events in grouped.values())
    target_order = spec.get("target")
    if target_order in visible:
        heading = f"工单 {target_order} {period_text(spec)}有 {count} 条催办记录。"
    else:
        heading = f"{scope_name}{period_text(spec)}有 {count} 条催办记录，涉及 {len(records)} 张工单。"
        if not count:
            heading += " 当前范围内没有已记录的催办。"

    def latest(row):
        history = grouped[row["id"]]
        event = history[0]
        who = event["actor_name"] or event["actor_id"]
        channel = "通过助手催办" if event["is_agent"] else "人工催办"
        return (
            f"{row['id']} {row['title']} · 共 {len(history)} 次，最近于 "
            f"{local_stamp(event['created_at'])} 由{who}{channel}。{event['message']}"
        )

    return result(
        spec, records, "orders", heading, latest,
        references=[target_order] if target_order in visible else (),
    )


def reading_label(row):
    reading = "尚无读数" if row["reading"] is None else f"初检读数 {row['reading']}"
    if row["recheck_value"] is not None:
        reading += f"，复查读数 {row['recheck_value']}"
    return f"{reading}，上限 {row['limit_value']}，{STATUS[row['status']]}"


def inspections(db, actor, spec, scope_name, now, bounds):
    require(actor.role != "vendor", "外部服务商无权读取门店巡检。")
    clause, params = business.scope(db, actor, "i.store_id")
    if (target := spec.get("target", "")).startswith(("WO", "CI")):
        oid = spec.get("linked_ids", [target])[0]
        linked = rows(
            db,
            f"""SELECT DISTINCT i.id FROM inspection_readings r
            JOIN inspections i ON i.id=r.inspection_id WHERE {clause} AND r.order_id=:oid""",
            oid=oid,
            **params,
        )
        spec = {**spec, "linked_ids": [oid, *(r["id"] for r in linked)]}
    found = rows(
        db,
        f"""SELECT i.*,s.name AS store_name,e.name AS equipment_name,e.category
        FROM inspections i JOIN equipment e ON e.id=i.equipment_id JOIN stores s ON s.id=i.store_id
        WHERE {clause} ORDER BY i.period_key DESC,i.due_at,i.id""",
        **params,
    )
    records = [r for r in common_filters(found, spec) if in_period(r["due_at"], bounds)]
    status = spec.get("status")
    if status == "overdue":
        records = [r for r in records if r["status"] == "due" and r["due_at"] <= now]
    elif status:
        records = [r for r in records if r["status"] == status]
    if spec.get("latest"):
        latest = max((r for r in records if r["inspected_at"]), key=lambda r: r["inspected_at"], default=None)
        if not latest:
            return result(spec, [], "inspections", f"{scope_name}{period_text(spec)}暂无已执行的巡检记录。", str)
        heading = f"{scope_name}{period_text(spec)}最近一次巡检时间为 {local_stamp(latest['inspected_at'])}，{reading_label(latest)}。"
        return result(spec, [latest], "inspections", heading, lambda row: f"{row['id']} {row['title']} · {row['equipment_id']}")
    titles = {"due": "待执行的巡检", "abnormal": "异常待复查的巡检", "overdue": "已逾期的巡检",
              "passed": "已通过的巡检", "resolved": "已销项的巡检"}
    heading = f"{scope_name}{period_text(spec)}有 {len(records)} 项{titles.get(status, '巡检')}。"

    def label(row):
        linked = f"，关联工单 {row['order_id']}" if row["order_id"] else ""
        return (
            f"{row['id']} {row['title']} · {row['store_name']} {row['equipment_name']} "
            f"{row['equipment_id']} · 应检 {local_stamp(row['due_at'])}，{reading_label(row)}{linked}"
        )

    return result(spec, records, "inspections", heading, label)


def fees(db, actor, spec, scope_name, bounds):
    clause, params = business.cost_scope(db, actor)
    found = rows(
        db,
        f"""SELECT c.*,w.title,w.store_id,w.equipment_id,s.name AS store_name,
        e.name AS equipment_name,e.category,sl.amount AS paid,sl.created_at AS posted_at
        FROM cost_items c JOIN work_orders w ON w.id=c.order_id JOIN stores s ON s.id=w.store_id
        JOIN equipment e ON e.id=w.equipment_id LEFT JOIN settlement_lines sl ON sl.cost_item_id=c.id
        WHERE {clause} ORDER BY sl.created_at DESC,c.created_at DESC,c.id""",
        **params,
    )
    scoped = list(common_filters(found, spec))
    settled = [r for r in scoped if in_period(r["posted_at"], bounds)]
    paid = sum((r["paid"] for r in settled), Decimal(0))
    period = period_text(spec) or "累计"
    if bounds:
        local_start = (bounds[0] + CHINA_OFFSET).date()
        period += (
            f"（{local_start:%Y年%m月}）"
            if spec["period"] in ("month", "last_month")
            else f"（{query_period.describe(bounds)}）" if query_period.extended(spec["period"]) else f"（{local_start}）"
        )
    balances = {
        state: sum((r["amount"] for r in scoped if r["status"] == state), Decimal(0))
        for state in ("approved", "reserved", "drafted")
    }
    held = balances["reserved"] + balances["drafted"]
    heading = (
        f"{scope_name}{period}按入账时间统计，已结算 {len(settled)} 笔，共 ¥{paid:.2f}。"
    )
    contributing = [r["id"] for r in settled]
    if not spec.get("concise"):
        heading += (
            f" 当前仍预占 ¥{held:.2f}，其中未起草 ¥{balances['reserved']:.2f}、已起草待结算 ¥{balances['drafted']:.2f}。"
            f" 另有已批准待预占 ¥{balances['approved']:.2f}。"
        )
        contributing.extend(r["id"] for r in scoped if r["status"] in balances)
    if spec.get("sort") == "store_total":
        by_store = {}
        for row in settled:
            item = by_store.setdefault(
                row["store_id"],
                {"id": row["store_id"], "name": row["store_name"], "paid": Decimal(0), "count": 0},
            )
            item["paid"] += row["paid"]
            item["count"] += 1
        ranked = sorted(by_store.values(), key=lambda r: (-r["paid"], r["id"]))
        if ranked:
            top = ranked[0]
            tied = sum(item["paid"] == top["paid"] for item in ranked)
            if tied == 1:
                heading += f" 门店合计最高的是{top['name']} {top['id']}，共 ¥{top['paid']:.2f}。"
            else:
                heading += f" 有 {tied} 家门店并列最高，每家合计 ¥{top['paid']:.2f}。"
        else:
            heading += " 当前范围没有发生结算的门店。"
        return result(
            spec,
            ranked,
            "stores",
            heading,
            lambda r: f"{r['name']} {r['id']} · 已结算 {r['count']} 笔，合计 ¥{r['paid']:.2f}",
            references=contributing,
        )
    status = spec.get("status")
    if status in ("reserved", "pending", "drafted", "approved", "released"):
        states = {"reserved": ("reserved", "drafted"), "pending": ("approved", "reserved", "drafted")}.get(
            status, (status,)
        )
        selected = [r for r in scoped if r["status"] in states and in_period(r["created_at"], bounds)]
        value = sum((r["amount"] for r in selected), Decimal(0))
        label = {"pending": "尚未结清（含已批准、已预占和已起草）", "reserved": "仍占用合同额度"}.get(
            status, STATUS[status]
        )
        heading += f" {period}创建且当前{label}的费用项 {len(selected)} 笔，共 ¥{value:.2f}。"
    elif spec.get("target", "").startswith("CI") and not status and not bounds:
        selected = scoped
    else:
        selected = settled
    if spec.get("sort") == "largest":
        selected.sort(key=lambda r: (-(r["paid"] if r["paid"] is not None else r["amount"]), r["id"]))
        if selected:
            top = selected[0]
            value = top["paid"] if top["paid"] is not None else top["amount"]
            heading += f" 最大的一笔是{top['store_name']} {top['store_id']} 的 {top['id']}，¥{value:.2f}。"
        else:
            heading += " 该范围内没有可比较的费用项。"

    def label(row):
        posted = row["posted_at"]
        value = row["paid"] if posted else row["amount"]
        when = f"{local_stamp(posted)} 入账" if posted else f"{local_stamp(row['created_at'])} 创建"
        return (
            f"{row['id']} · {row['store_name']} {row['store_id']} · 工单 {row['order_id']} · "
            f"¥{value:.2f}，{STATUS[row['status']]}，{when}"
        )

    view = result(spec, selected, "finance", heading, label, references=contributing)
    view["measure_value"] = str(paid)
    if spec.get("concise"):
        view["summary_text"] = heading
    return view


def settlement_guide(db, actor, spec, target, heading):
    oid = target["id"]
    if oid.startswith("CI"):
        cost, order = cost_record(db, actor, oid)
        costs = [cost]
    else:
        order = business.get_work_order(db, actor, oid)
        costs = order["cost_items"]
    if not costs:
        return result(
            spec, [order], "orders", f"{oid} 当前没有可见费用项。\n{heading}",
            lambda row: row["id"],
        )

    def explain(cost):
        cid, status = cost["id"], cost["status"]
        if status in {"settled", "released"}:
            conclusion = "已结算" if status == "settled" else "费用已释放"
        else:
            try:
                check_settlement_basis(db, cost, order)
            except HTTPException as exc:
                conclusion = exc.detail
            else:
                if status == "drafted":
                    conclusion = "已完成对账，待财务确认结算"
                elif status == "reserved":
                    conclusion = "已满足验收和费用版本要求，待起草对账"
                else:
                    conclusion = f"{STATUS.get(status, status)}，尚未进入结算"
        return f"{cid} · ¥{cost['amount']:.2f} · {conclusion}"

    checks = {cost["id"]: explain(cost) for cost in costs}
    view = result(
        spec, costs, "finance", f"{order['id']} 的费用核对结果。\n{heading}",
        lambda row: checks[row["id"]], references=[order["id"]],
    )
    if len(costs) == 1:
        view["summary_text"] = f"{order['id']} 的费用项 {next(iter(checks.values()))}。\n{heading}"
    else:
        settled = sum(cost["status"] == "settled" for cost in costs)
        view["summary_text"] = (
            f"{order['id']} 有 {len(costs)} 项可见费用，其中 {settled} 项已结算。"
            f"各费用项的验收及对账情况见依据。\n{heading}"
        )
    return view


def guide(db, actor, spec, target):
    topic = spec.get("topic")
    require(topic in PROCEDURES, "请指定报修、派工、报价审批、验收、返修、结算、巡检或维保流程。", 422)
    procedure = PROCEDURES[topic]
    heading = procedure.summary + f" 你当前的岗位是{ROLES.get(actor.role, actor.role)}。"
    citations = [procedure.citation()]
    if target is None:
        if spec.get("eligibility"):
            heading = f"如需核对具体能否结算，请提供工单或费用项编号。\n{heading}"
        return {**result(spec, [], "", heading, str), "citations": citations}
    oid = target["id"]
    kind = KIND[oid[:2]]
    if spec.get("eligibility"):
        return {**settlement_guide(db, actor, spec, target, heading), "citations": citations}
    if topic == "cold" and kind == "equipment" and target["category"] != "制冷":
        return result(spec, [target], kind, "该设备不属于制冷设备。可以说明要查的故障或操作规程。", lambda row: row["id"])
    label = f"{oid} {target.get('title') or target.get('name') or ''}".strip()
    if target.get("status"):
        label += f" · {STATUS.get(target['status'], target['status'])}"
    if kind == "orders":
        detail = business.get_work_order(db, actor, oid)
        label += f"，第 {target['round_no']} 轮"
        responsible = recorded_responsibility(db, topic, detail)
        if responsible:
            heading = f"{oid} {responsible}\n{heading}"
        if topic in ("approve_quote", "rework"):
            if detail["quotes"]:
                q = detail["quotes"][-1]
                label += (
                    f"，最近报价第 {q['revision_no']} 版 ¥{q['amount']:.2f}，"
                    f"{STATUS.get(q['status'], q['status'])}"
                )
                if q["decision_note"]:
                    label += f"（{q['decision_note']}）"
            else:
                label += "，当前没有可见报价"
        actions = detail["allowed_actions"]
        action = {"rework": "return_repair"}.get(topic, topic)
        if topic in ("verify", "approve_quote", "dispatch"):
            label += (
                "。当前身份可以在工单上办理此步骤"
                if action in actions
                else "。当前身份或工单状态未开放此步骤"
            )
    elif kind == "inspections":
        label += f"，{reading_label(target)}"
    elif kind == "finance":
        label += f"，工单 {target['order_id']} 第 {target['round_no']} 轮，金额 ¥{target['amount']:.2f}"
    return {**result(spec, [target], kind, heading, lambda row: label), "citations": citations}


def recorded_responsibility(db, topic, order):
    """Separate the person on a recorded decision from the role authorized for a future step."""
    names = {}

    def who(account_id):
        if not account_id:
            return "未记录经办人"
        if account_id not in names:
            account = one(db, "SELECT name FROM accounts WHERE id=:id", id=account_id)
            names[account_id] = f"{account['name']}（{account_id}）" if account else account_id
        return names[account_id]

    if topic == "report":
        return f"由{who(order['reporter_id'])}于 {local_stamp(order['created_at'])} 报修。"
    if topic == "dispatch":
        assignments = [ev for ev in order["events"] if ev["action"] == "dispatch"]
        if not assignments:
            return "当前可见时间线没有派工经办记录。"
        latest = assignments[-1]
        channel = "通过助手" if latest["is_agent"] else "手动"
        return f"最近于 {local_stamp(latest['created_at'])} 由{who(latest['actor_id'])}{channel}派工。{latest['message']}"
    if topic == "approve_quote":
        decisions = [
            q for q in order["quotes"] if q["status"] in ("approved", "rejected") and q["decision_at"]
        ]
        if not decisions:
            return "当前可见报价中尚无已记录的审批决定。"
        return " ".join(
            f"第 {q['revision_no']} 版报价 ¥{q['amount']:.2f}，"
            f"{who(q['decision_by'])}于 {local_stamp(q['decision_at'])}"
            f"{'批准' if q['status'] == 'approved' else '驳回'}。"
            for q in decisions
        )
    if topic == "verify":
        decisions = [r for r in order["rounds"] if r["decision"]]
        if not decisions:
            return "当前可见维修轮次尚无已记录的验收决定。"
        return " ".join(
            f"第 {r['round_no']} 轮由{who(r['decision_by'])}验收，"
            f"结果为{STATUS.get(r['decision'], r['decision'])}。"
            for r in decisions
        )
    return ""


def prepare_query(db, actor, spec, *, at=None):
    """Resolve every explicit identifier and refresh account grants before evaluating filters."""
    actor = actor_by_id(db, actor.id)
    spec = {key: value for key, value in spec.items() if value is not None}
    for key in ("store_id", "target"):
        if spec.get(key):
            spec[key] = str(spec[key]).strip().upper()
    if actor.role in ("manager", "clerk") and actor.store_id:
        spec.setdefault("store_id", actor.store_id)
    now = at or now_business(db)
    bounds = period_bounds(now, spec.get("period"))
    scope_name = "当前授权范围内"
    if spec.get("store_ids"):
        visible = {s["id"]: s for s in business.list_stores(db, actor)}
        require(set(spec["store_ids"]).issubset(visible), "原查询门店已超出当前授权范围。")
        if spec.get("region_name"):
            scope_name = f"{spec['region_name']}授权范围内"
    if spec.get("store_id"):
        store = business.get_store(db, actor, spec["store_id"])
        scope_name = f"{store['name']} {store['id']} "
    target = None
    intent = spec.get("intent")
    if spec.get("target"):
        target = read_target(db, actor, spec["target"])
        scope_name = f"{target.get('name') or target.get('title') or ''} {target['id']} ".lstrip()
        target_store = target["id"] if target["id"].startswith("ST") else target.get("store_id")
        require(
            not spec.get("store_id") or target_store == spec["store_id"],
            "所选对象与门店不匹配。",
            422,
        )
        if intent == "stores":
            spec["linked_ids"] = [target_store]
        elif intent == "equipment" and target.get("equipment_id"):
            spec["linked_ids"] = [target["equipment_id"]]
        elif intent in (
            "orders",
            "repairs",
            "repair_ranking",
            "reminders",
            "inspections",
        ) and target["id"].startswith("CI"):
            spec["linked_ids"] = [target["order_id"]]
        elif intent in (
            "orders",
            "repairs",
            "repair_ranking",
            "reminders",
            "fees",
        ) and target["id"].startswith("IN"):
            linked = rows(
                db,
                """SELECT DISTINCT order_id FROM inspection_readings
                WHERE inspection_id=:id AND order_id IS NOT NULL""",
                id=target["id"],
            )
            spec["linked_ids"] = [r["order_id"] for r in linked]
            if target["order_id"]:
                spec["linked_ids"].append(target["order_id"])
    return actor, spec, target, scope_name, now, bounds


def answer_query(db, actor, spec, steps=None, *, at=None):
    if spec.get("intent") in ("repair_ranking", "fault_rate_ranking"):
        facts = fetch_repair_facts(db, actor, spec, at=at)
        if steps is not None:
            steps.append(facts["read_step"])
        return summarize_repair_facts(spec, facts, steps)
    actor, spec, target, scope_name, now, bounds = prepare_query(db, actor, spec, at=at)
    intent = spec.get("intent")
    if intent in ("stores", "equipment"):
        return inventory(db, actor, spec, scope_name)
    if intent == "contracts":
        contracts = business.list_contracts(db, actor, spec.get("contract_id"))
        stores = spec.get("store_ids") or ([spec["store_id"]] if spec.get("store_id") else [])
        if stores:
            regions = {business.get_store(db, actor, sid)["region_id"] for sid in stores}
            contracts = [c for c in contracts if c["region_id"] in regions]
        def contract_label(c):
            extra = f" · 剩余额度 ¥{c['available_amount']:,.2f}" if spec.get("balance") else ""
            return f"{c['id']} {c['name']} · {c['valid_from']} 至 {c['valid_until']}{extra}"

        return result(spec, contracts, "contracts", f"{scope_name}可见的片区服务合同共 {len(contracts)} 份。",
                      contract_label, references=stores)
    if intent == STORE_STATUS:
        return store_operations(db, actor, spec, now, steps if steps is not None else [])
    if intent == "equipment_ranking":
        return rank_equipment_by_store(db, actor, spec, scope_name, steps)
    if intent == "orders":
        if spec.get("detail") and target and target["id"].startswith("WO"):
            return order_detail_answer(db, actor, spec, business.get_work_order(db, actor, target["id"]))
        return orders(db, actor, spec, scope_name, now, bounds)
    if intent == "repairs":
        return repairs(db, actor, spec, scope_name, bounds)
    if intent == "reminders":
        return reminders(db, actor, spec, scope_name, bounds)
    if intent == "inspections":
        return inspections(db, actor, spec, scope_name, now, bounds)
    if intent == "fees":
        return fees(db, actor, spec, scope_name, bounds)
    if intent == "guide":
        return guide(db, actor, spec, target)
    require(False, "没有对应的业务查询。", 422)
