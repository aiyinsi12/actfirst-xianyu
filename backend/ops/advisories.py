"""Read regional operational queues and persist advisories for dispatcher review."""

import json
import os
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256

from ops import business, dispatch_plan_control
from ops.business_work import fresh_dispatch_order
from ops.core import Actor, execute, now_business, one, real_now, require, rows
from ops.dispatch_workflow import current_orders, matching_contracts
from ops.knowledge_data import STATUS, local_stamp


ROLES = {"dispatcher", "regional"}
KINDS = {"repeat_repair", "overdue_backlog", "contract_shortfall"}
REF_KINDS = {"orders": "WO", "equipment": "EQ", "contracts": "CT"}
DEFAULT_INTERVAL = 300


def configured_regions():
    return {part.strip() for part in os.getenv("OPS_AGENT_ADVISORY_REGIONS", "").split(",") if part.strip()}


def enabled(region):
    configured = configured_regions()
    return bool(region and ("*" in configured or region in configured))


def scan_interval():
    try:
        return max(1, int(os.getenv("OPS_AGENT_ADVISORY_INTERVAL_SECONDS", str(DEFAULT_INTERVAL))))
    except ValueError:
        return DEFAULT_INTERVAL


def enabled_regions(db):
    configured = configured_regions()
    if not configured:
        return []
    return [
        row["id"] for row in rows(db, "SELECT id FROM regions ORDER BY id")
        if "*" in configured or row["id"] in configured
    ]


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def reference(kind, code, label):
    return {"kind": kind, "id": code, "label": label}


def order_ref(order):
    return reference("orders", order["id"], f"{order['id']} · {order['title']}")


def advisory(region, kind, subject, title, summary, recommendation, sources, orders, facts=()):
    key = sha256(dump([region, kind, subject]).encode()).hexdigest()
    data = {
        "title": title,
        "summary": summary,
        "recommendation": recommendation,
        "sources": sources,
        "order_ids": sorted({order["id"] for order in orders}),
    }
    fingerprint = sha256(dump([data, facts]).encode()).hexdigest()
    return {
        "id": f"ADV-{key[:32]}", "region_id": region, "kind": kind, "subject_id": subject,
        "fingerprint": fingerprint, **data,
    }


def queue_rows(db, actor, queue, at, *, subject=None, by_equipment=False, before=None):
    from ops.dispatch_center import queue_source

    source, params, sort = queue_source(db, actor, queue, at)
    filters = []
    if subject:
        key = "equipment_id" if by_equipment else "id"
        filters.append(f"{key}=:subject")
        params["subject"] = subject
    if before:
        filters.append("created_at<:before")
        params["before"] = before
    where = " WHERE " + " AND ".join(filters) if filters else ""
    return rows(db, f"SELECT * FROM ({source}) candidates{where} ORDER BY {sort}", **params)


def repeated_repairs(db, actor, at, *, subject=None):
    from ops.dispatch_center import repeat_window

    grouped = defaultdict(list)
    for order in queue_rows(db, actor, "repeat", at, subject=subject, by_equipment=True):
        grouped[order["equipment_id"]].append(order)
    if not grouped:
        return []
    pending = queue_rows(db, actor, "pending", at, subject=subject, by_equipment=True, before=repeat_window(at))
    pending_ids = [row["id"] for row in pending if row["equipment_id"] in grouped]
    backlog = defaultdict(list)
    for order in current_orders(db, actor, order_ids=pending_ids):
        if fresh_dispatch_order(db, order):
            backlog[order["equipment_id"]].append(order)
    result = []
    for equipment, orders in sorted(grouped.items()):
        orders = sorted(orders, key=lambda item: item["id"])
        first = orders[0]
        name = first["equipment_name"]
        older = sorted(backlog[equipment], key=lambda item: item["id"])
        summary = f"{first['store_name']}的{name}近 30 个上海日历日内有 {len(orders)} 张有效报修工单。"
        if older:
            summary += f"同设备另有 {len(older)} 张更早的待派工工单。"
        sources = [
            reference("equipment", equipment, f"{equipment} · {name}"),
            *map(order_ref, orders),
            *(reference("orders", order["id"], f"{order['id']} · 较早待派工 · {order['title']}") for order in older),
        ]
        result.append(advisory(
            actor.region_id, "repeat_repair", equipment, f"{name}（{equipment}）近 30 天重复报修",
            summary, "核对历次故障和维修记录。对仍待派工的工单，可预览处理建议。",
            sources, [*orders, *older], [(order["id"], order["status"]) for order in orders],
        ))
    return result


def overdue_work(db, actor, at, *, subject=None):
    from ops.dispatch_center import responsibility

    result = []
    for order in queue_rows(db, actor, "overdue", at, subject=subject):
        due = local_stamp(order["due_at"])
        status = STATUS.get(order["status"], order["status"])
        responsible = responsibility(order)
        result.append(advisory(
            actor.region_id, "overdue_backlog", order["id"], f"{order['id']} 维修逾期",
            f"{order['store_name']}的「{order['title']}」已到截止时间（北京时间 {due}），"
            f"当前为{status}，责任方为{responsible}。",
            "请核对当前责任方和维修进度。仍待派工的工单可预览处理建议。",
            [order_ref(order)], [order],
            [order["status"], order["financial_status"], order["due_at"].isoformat(), responsible],
        ))
    return result


def contract_shortfalls(db, actor, at, *, subject=None):
    pending = [order["id"] for order in queue_rows(db, actor, "pending", at, subject=subject)]
    orders = [
        order for order in current_orders(db, actor, order_ids=pending)
        if fresh_dispatch_order(db, order)
    ]
    if not orders:
        return []
    contracts = matching_contracts(db, actor, at=at)
    result = []
    for order in orders:
        region = order["region_id"]
        categories = tuple(dict.fromkeys((order["category"], "*")))
        if any((region, category, True) in contracts for category in categories):
            continue
        insufficient = [contracts[(region, category, False)] for category in categories
                        if (region, category, False) in contracts]
        if not insufficient:
            continue
        contract = insufficient[0]
        sources = [
            reference("contracts", option["id"], f"{option['id']} · {option['name']}")
            for option in insufficient
        ]
        result.append(advisory(
            actor.region_id, "contract_shortfall", order["id"], f"{order['id']} 固定价合同额度不足",
            f"{order['store_name']}的「{order['title']}」匹配的有效固定价合同均无法覆盖服务价。"
            f"合同 {contract['id']} 可用额度 ¥{contract['available_amount']:.2f}，"
            f"服务价 ¥{contract['unit_limit']:.2f}。",
            "核对匹配合同与额度，或预览可用的内部工程师派工建议。",
            [order_ref(order), *sources], [order],
            [
                [option["id"], option["vendor_id"], option["category"], option["approval_version"],
                 str(option["available_amount"]), str(option["unit_limit"])]
                for option in insufficient
            ],
        ))
    return result


COLLECTORS = {
    "repeat_repair": repeated_repairs,
    "overdue_backlog": overdue_work,
    "contract_shortfall": contract_shortfalls,
}


def scan_checkpoint(db, region):
    execute(
        db,
        "INSERT INTO dispatch_advisory_scans(region_id,last_scanned_at) VALUES(:region,NULL) "
        "ON DUPLICATE KEY UPDATE region_id=dispatch_advisory_scans.region_id",
        region=region,
    )
    return one(
        db,
        "SELECT last_scanned_at FROM dispatch_advisory_scans WHERE region_id=:region FOR UPDATE",
        region=region,
    )["last_scanned_at"]


def save_advisory(db, item, seen):
    execute(
        db,
        """INSERT INTO dispatch_advisories
        (id,region_id,kind,subject_id,status,fingerprint,version,first_seen_at,last_seen_at,updated_at,
         title,summary,recommendation,sources_json,order_ids_json)
        VALUES(:id,:region_id,:kind,:subject_id,'active',:fingerprint,1,:seen,:seen,:seen,
         :title,:summary,:recommendation,:sources_json,:order_ids_json)
        ON DUPLICATE KEY UPDATE
         version=version+IF(status<>'active' OR fingerprint<>:fingerprint,1,0),
         updated_at=IF(status<>'active' OR fingerprint<>:fingerprint,:seen,updated_at),
         status='active',fingerprint=:fingerprint,last_seen_at=:seen,
         title=:title,summary=:summary,recommendation=:recommendation,
         sources_json=:sources_json,order_ids_json=:order_ids_json""",
        **{key: value for key, value in item.items() if key not in ("sources", "order_ids")},
        sources_json=dump(item["sources"]), order_ids_json=dump(item["order_ids"]), seen=seen,
    )


def scan_region(db, region):
    """Refresh one region inside an isolated transaction, without issuing business commands."""
    if not enabled(region):
        return False
    # The installation lock coordinates with the demo reset and fixed-clock changes.
    execute(db, "SELECT id FROM installation WHERE id=1 FOR SHARE")
    if not one(db, "SELECT id FROM regions WHERE id=:region", region=region):
        return False
    previous_scan = scan_checkpoint(db, region)
    seen = real_now()
    if previous_scan and seen - previous_scan < timedelta(seconds=scan_interval()):
        return False
    at = now_business(db)
    # The opted-in region supplies the scanner's read scope. No account acts on its behalf.
    scope = Actor(id="", name="", role="regional", region_id=region, store_id=None, vendor_id=None, version=0)
    for collect in COLLECTORS.values():
        for item in collect(db, scope, at):
            save_advisory(db, item, seen)
    execute(
        db,
        """UPDATE dispatch_advisories SET status='resolved', version=version+1, updated_at=:seen,
        fingerprint=SHA2(CONCAT(fingerprint,'-resolved'),256)
        WHERE region_id=:region AND status='active' AND last_seen_at<:seen""",
        region=region, seen=seen,
    )
    execute(
        db, "UPDATE dispatch_advisory_scans SET last_scanned_at=:seen WHERE region_id=:region",
        region=region, seen=seen,
    )
    return True


def decode(row):
    fields = dict(row)
    for name in ("sources", "order_ids"):
        value = fields.pop(f"{name}_json")
        fields[name] = json.loads(value) if isinstance(value, str) else value
    return fields


def refs(item):
    return {
        *((REF_KINDS[source["kind"]], source["id"]) for source in item["sources"]),
        *(("WO", oid) for oid in item["order_ids"]),
    }


def visible_items(db, actor, items):
    needed = defaultdict(set)
    item_refs = [refs(item) for item in items]
    for references in item_refs:
        for kind, code in references:
            needed[kind].add(code)
    visible = {
        (kind, code)
        for kind, ids in needed.items()
        for code in business.visible_reference_ids(db, actor, kind, ids)
    }
    return [item for item, references in zip(items, item_refs) if references <= visible]


def preview_orders(db, actor, items):
    if dispatch_plan_control.mode() == "off":
        return set()
    ids = {oid for item in items if item["status"] == "active" for oid in item["order_ids"]}
    return {
        order["id"] for order in current_orders(db, actor, order_ids=sorted(ids))
        if fresh_dispatch_order(db, order)
    }


def public_item(item, previewable):
    fields = ("id", "version", "kind", "title", "summary", "recommendation",
              "status", "updated_at", "first_seen_at", "last_seen_at", "sources")
    return {
        **{key: item[key] for key in fields},
        "can_preview": item["status"] == "active" and bool(previewable.intersection(item["order_ids"])),
    }


def listing(db, actor, *, page=1, size=15, kind=None):
    require(actor.role in ROLES and actor.region_id, "当前岗位无权查看片区调度提醒。")
    require(1 <= size <= 100 and page >= 1, "分页参数无效。", 422)
    require(kind is None or kind in KINDS, "调度提醒类型无效。", 422)
    active = enabled(actor.region_id)
    if not active:
        return {"enabled": False, "page": 1, "size": size, "total": 0, "items": []}
    found = rows(
        db,
        """SELECT * FROM dispatch_advisories WHERE region_id=:region AND (:kind IS NULL OR kind=:kind)
        ORDER BY (status='active') DESC,updated_at DESC,id""",
        region=actor.region_id, kind=kind,
    )
    visible = visible_items(db, actor, [decode(row) for row in found])
    total = len(visible)
    page = min(page, max(1, (total + size - 1) // size))
    items = visible[(page - 1) * size:page * size]
    previewable = preview_orders(db, actor, items)
    return {"enabled": True, "page": page, "size": size, "total": total,
            "items": [public_item(item, previewable) for item in items]}


def read_advisory(db, actor, advisory_id, *, lock=False):
    require(actor.role in ROLES and actor.region_id, "当前岗位无权查看片区调度提醒。")
    require(enabled(actor.region_id), "当前片区未启用调度提醒。", 404)
    row = one(
        db,
        "SELECT * FROM dispatch_advisories WHERE id=:id AND region_id=:region"
        + (" FOR UPDATE" if lock else ""),
        id=advisory_id, region=actor.region_id,
    )
    live = visible_items(db, actor, [decode(row)]) if row else []
    require(live, "当前授权范围内找不到该调度提醒。", 404)
    return live[0]


def detail(db, actor, advisory_id):
    item = read_advisory(db, actor, advisory_id)
    return public_item(item, preview_orders(db, actor, [item]))


def require_advisory(db, actor, advisory_id, expected_version, *, lock=False):
    item = read_advisory(db, actor, advisory_id, lock=lock)
    stale = "调度提醒已更新或解决，请刷新后再操作。"
    require(item["status"] == "active" and item["version"] == expected_version, stale, 409)
    current = COLLECTORS[item["kind"]](db, actor, now_business(db), subject=item["subject_id"])
    require(current and current[0]["fingerprint"] == item["fingerprint"], stale, 409)
    return item
