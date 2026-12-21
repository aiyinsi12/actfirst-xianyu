"""Regional duty queues and explicitly delegated, transactional work-order actions."""

from datetime import datetime, time, timedelta
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool

from ops import advisories
from ops.business import list_stores, order_scope
from ops.chat_plan import explicit_command
from ops.core import (
    Actor,
    actor_by_id,
    current_actor,
    execute,
    get_db,
    now_business,
    one,
    require,
    rows,
    run_command,
)
from ops.knowledge_data import CHINA_OFFSET, local_stamp, period_bounds


router = APIRouter(prefix="/api/dispatch-center")
BOARD_ROLES = {"regional", "dispatcher"}
INBOX_ROLES = BOARD_ROLES | {"manager", "clerk", "technician", "vendor"}
REMINDER_STATES = {"dispatched", "in_progress", "rework"}
COOLDOWN = timedelta(hours=2)


class PolicyChange(BaseModel):
    enabled: StrictBool
    revision: int = Field(ge=0)


def policy_view(db, region):
    policy = one(
        db,
        """SELECT p.enabled,p.authorized_by,p.revision,p.changed_at,
        (a.enabled AND a.role='regional' AND a.region_id=p.region_id AND a.version=p.account_version) AS valid
        FROM dispatch_policies p JOIN accounts a ON a.id=p.authorized_by WHERE p.region_id=:region""",
        region=region,
    )
    if not policy:
        return {"region_id": region, "enabled": False, "active": False, "revision": 0}
    policy["active"] = bool(policy.pop("valid") and policy["enabled"])
    return {"region_id": region, **policy}


@router.put("/policy")
def set_policy(body: PolicyChange, actor: Actor = Depends(current_actor), db=Depends(get_db)):
    execute(db, "SELECT id FROM installation WHERE id=1 FOR SHARE")
    actor = actor_by_id(db, actor.id, lock=True)
    require(actor.role == "regional" and actor.region_id, "仅本片区负责人可变更自动处置授权。")
    region = actor.region_id
    one(db, "SELECT id FROM regions WHERE id=:region FOR UPDATE", region=region)
    current = one(
        db, "SELECT revision FROM dispatch_policies WHERE region_id=:region FOR UPDATE", region=region
    )
    revision = current["revision"] if current else 0
    require(body.revision == revision, "片区授权已更新，请刷新后重试。", 409)
    params = dict(
        region=region,
        active=body.enabled,
        actor=actor.id,
        version=actor.version,
        rev=revision + 1,
        at=now_business(db),
    )
    execute(
        db,
        """INSERT INTO dispatch_policies(region_id,enabled,authorized_by,account_version,revision,changed_at)
        VALUES(:region,:active,:actor,:version,:rev,:at) ON DUPLICATE KEY UPDATE enabled=:active,
        authorized_by=:actor,account_version=:version,revision=:rev,changed_at=:at,scan_after=''""",
        **params,
    )
    execute(
        db,
        """INSERT INTO dispatch_policy_history(region_id,revision,enabled,actor_id,account_version,changed_at)
        VALUES(:region,:rev,:active,:actor,:version,:at)""",
        **params,
    )
    result = policy_view(db, region)
    db.commit()
    return result


def responsibility(order):
    if order["financial_status"] == "pending":
        return "区域负责人"
    if order["status"] == "awaiting_acceptance":
        return f"{order['store_id']} 门店店长"
    if order["status"] == "sourcing" or order["status"] == "open":
        return "区域调度"
    if order["assignee_id"] or order["vendor_id"]:
        return order["assignee_id"] or order["vendor_id"]
    return "区域调度"


def recipient_ids(db, order):
    if order["vendor_id"]:
        return rows(
            db,
            """SELECT id FROM accounts WHERE enabled=1 AND role='vendor'
            AND vendor_id=:vendor ORDER BY id FOR SHARE""",
            vendor=order["vendor_id"],
        )
    return rows(
        db,
        """SELECT a.id FROM accounts a JOIN stores s ON s.region_id=a.region_id
        WHERE a.enabled=1 AND a.role='technician' AND s.id=:store AND a.id=:assignee FOR SHARE OF a""",
        store=order["store_id"],
        assignee=order["assignee_id"],
    )


def record_run(db, policy, order, action, at, *, reason, receipt=None):
    params = dict(
        oid=order["id"],
        version=order["version"],
        region=policy["region_id"],
        revision=policy["revision"],
        actor=policy["authorized_by"],
        action=action,
        outcome="done" if receipt else "blocked",
        reason=reason,
        receipt=receipt,
        at=at,
    )
    execute(
        db,
        """INSERT INTO dispatch_runs(order_id,order_version,region_id,rule_revision,
        actor_id,action,outcome,reason,receipt_id,created_at)
        VALUES(:oid,:version,:region,:revision,:actor,:action,:outcome,:reason,:receipt,:at)
        ON DUPLICATE KEY UPDATE id=id""",
        **params,
    )


def process_order(db, policy, actor, order, at):
    if order["human_reason"]:
        return
    if order["status"] == "open":
        if advisories.enabled(policy["region_id"]):
            return
        action = "dispatch"
        trigger = "待派工且未绑定外包合同"
        params = {"version": order["version"]}
    elif order["status"] in REMINDER_STATES and (order["priority"] == "urgent" or order["due_at"] <= at):
        action = "urge"
        trigger = "维修已逾期" if order["due_at"] <= at else "紧急维修待反馈"
        recent = one(
            db,
            """SELECT id FROM service_events WHERE object_id=:oid
            AND (action='urge' OR (action='dispatch' AND is_agent=1))
            AND created_at>:start ORDER BY created_at DESC LIMIT 1""",
            oid=order["id"],
            start=at - COOLDOWN,
        )
        if recent:
            return
        params = {"version": order["version"], "note": "请在工单中反馈当前维修进度及预计完成时间。"}
    else:
        return
    try:
        # A rejected action leaves neither a partial command nor an orphan idempotency claim.
        with db.begin_nested():
            recipients = recipient_ids(db, order) if action == "urge" else []
            require(action != "urge" or recipients, "当前执行方没有可接收催办的有效账号。", 422)
            receipt = run_command(
                db,
                actor,
                action,
                order["id"],
                params,
                key=f"duty:{action}:{order['id']}:{order['version']}",
                agent=True,
                commit=False,
            )
            if action == "dispatch":
                assigned = one(db, "SELECT * FROM work_orders WHERE id=:oid", oid=order["id"])
                recipients = recipient_ids(db, assigned)
                require(recipients, "派工接收人已失效，请重新核对人员。", 422)
            record_run(
                db,
                policy,
                order,
                action,
                at,
                reason=trigger + " · " + receipt["message"],
                receipt=receipt["id"],
            )
            run_id = one(db, "SELECT id FROM dispatch_runs WHERE receipt_id=:rid", rid=receipt["id"])["id"]
            # Keep the reporting store informed through its own reporter's inbox.
            reporter = one(
                db,
                """SELECT id FROM accounts WHERE enabled=1 AND id=:uid AND store_id=:store
                AND role IN ('clerk','manager') FOR SHARE""",
                uid=order["reporter_id"],
                store=order["store_id"],
            )
            account_ids = {r["id"] for r in recipients}
            if reporter:
                account_ids.add(reporter["id"])
            for uid in sorted(account_ids):
                execute(
                    db,
                    "INSERT INTO dispatch_recipients(run_id,account_id) VALUES(:run,:uid)",
                    run=run_id,
                    uid=uid,
                )
    except HTTPException as exc:
        if exc.status_code not in (403, 409, 422):
            raise
        record_run(db, policy, order, action, at, reason=trigger + " · " + str(exc.detail))


def scan_dispatch(db):
    """Process a bounded, rotating batch per authorized region inside the caller's transaction."""
    execute(db, "SELECT id FROM installation WHERE id=1 FOR SHARE")
    at = now_business(db)
    policies = rows(
        db, "SELECT * FROM dispatch_policies WHERE enabled=1 ORDER BY region_id FOR UPDATE SKIP LOCKED"
    )
    for policy in policies:
        try:
            actor = actor_by_id(db, policy["authorized_by"], lock=True)
        except HTTPException as exc:
            if exc.status_code == 401:
                continue
            raise
        region = policy["region_id"]
        if (
            actor.role != "regional"
            or actor.region_id != region
            or actor.version != policy["account_version"]
        ):
            continue
        candidates = rows(
            db,
            """SELECT w.id FROM work_orders w JOIN stores s ON s.id=w.store_id
            WHERE s.region_id=:region AND w.status IN ('open','dispatched','in_progress','rework')
            AND (:auto_assign OR w.status<>'open')
            AND w.financial_status<>'pending' AND (w.status='open' OR w.due_at<=:at OR w.priority='urgent')
            ORDER BY (w.id>:cursor) DESC,w.id LIMIT 32""",
            region=region,
            auto_assign=not advisories.enabled(region),
            at=at,
            cursor=policy["scan_after"],
        )
        for candidate in candidates:
            order = one(
                db,
                f"""SELECT w.*,{HUMAN_REASON} AS human_reason FROM work_orders w JOIN stores s ON s.id=w.store_id
                WHERE w.id=:oid AND s.region_id=:region FOR UPDATE OF w SKIP LOCKED""",
                oid=candidate["id"],
                region=region,
            )
            if order:
                process_order(db, policy, actor, order, at)
        if candidates:
            execute(
                db,
                "UPDATE dispatch_policies SET scan_after=:cursor WHERE region_id=:region",
                region=region,
                cursor=candidates[-1]["id"],
            )


QUEUE_NAMES = ("pending", "overdue", "repeat", "automatic", "exceptions", "inbox")
ORDER_FIELDS = """w.id AS order_id,w.equipment_id,w.title,w.status,w.store_id,s.name AS store_name,
    w.due_at,w.priority,w.financial_status,w.contract_id,w.vendor_id,w.assignee_id"""
ORDER_SOURCE = " FROM work_orders w JOIN stores s ON s.id=w.store_id "
HUMAN_REASON = """CASE WHEN w.financial_status='pending' THEN '待区域负责人审核报价'
    WHEN w.status='awaiting_acceptance' THEN '待门店店长验收维修结果'
    WHEN w.status='sourcing' OR (w.status='open' AND (w.vendor_id IS NOT NULL
        OR w.contract_id IS NOT NULL OR w.financial_status<>'none')) THEN '待调度核对外包合同、报价或派工'
    WHEN w.status='open' AND w.assignee_id IS NOT NULL THEN '待调度核对已有执行人' END"""


def repeat_window(at):
    day = (at + CHINA_OFFSET).date() - timedelta(days=29)
    return datetime.combine(day, time.min) - CHINA_OFFSET


def repeat_queue_source(region_id, at, *, minimum=2):
    return (
        f"""SELECT * FROM (SELECT w.id,{ORDER_FIELDS},e.name AS equipment_name,w.created_at,
        COUNT(*) OVER(PARTITION BY w.equipment_id) AS order_count {ORDER_SOURCE}
        JOIN equipment e ON e.id=w.equipment_id AND e.store_id=w.store_id
        WHERE s.region_id=:region AND w.status<>'cancelled'
        AND w.created_at BETWEEN :start AND :at) c WHERE order_count>=:minimum""",
        dict(region=region_id, start=repeat_window(at), at=at, minimum=minimum),
        "order_count DESC,equipment_id,created_at DESC,id",
    )


def queue_source(db, actor, queue, at):
    region = {"region": actor.region_id}
    scope = "s.region_id=:region"
    active = "w.status NOT IN ('closed','cancelled')"
    if queue == "inbox":
        clause, params = order_scope(db, actor)
        return (
            f"""SELECT d.id,{ORDER_FIELDS},d.action,d.reason,d.created_at,d.receipt_id,d.region_id,
            d.actor_id,m.read_at FROM dispatch_recipients m JOIN dispatch_runs d ON d.id=m.run_id
            JOIN receipts r ON r.id=d.receipt_id JOIN work_orders w ON w.id=d.order_id JOIN stores s ON s.id=w.store_id
            WHERE m.account_id=:uid AND {clause} AND (:role<>'vendor' OR r.vendor_id=:current_vendor)""",
            dict(params, uid=actor.id, role=actor.role, current_vendor=actor.vendor_id),
            "id DESC",
        )
    if queue == "automatic":
        return (
            f"""SELECT d.id,{ORDER_FIELDS},d.action,d.reason,d.created_at,d.receipt_id,
            d.region_id,d.actor_id,d.rule_revision,a.id AS audit_id
            FROM dispatch_runs d JOIN work_orders w ON w.id=d.order_id JOIN stores s ON s.id=w.store_id
            JOIN audit_events a ON a.receipt_id=d.receipt_id WHERE {scope}
            AND d.region_id=:region AND d.outcome='done'""",
            region,
            "id DESC",
        )
    if queue == "exceptions":
        return (
            f"""SELECT * FROM (
            SELECT w.id,{ORDER_FIELDS},{HUMAN_REASON} AS reason FROM work_orders w
            JOIN stores s ON s.id=w.store_id WHERE {scope} AND {active}
            ) h WHERE reason IS NOT NULL UNION ALL
            SELECT w.id,{ORDER_FIELDS},d.reason FROM dispatch_runs d JOIN work_orders w ON w.id=d.order_id
            JOIN stores s ON s.id=w.store_id WHERE {scope} AND {active} AND d.region_id=:region
            AND d.outcome='blocked' AND d.order_version=w.version""",
            region,
            "due_at,id",
        )
    if queue == "repeat":
        return repeat_queue_source(actor.region_id, at)
    where = (
        "w.status='open'"
        if queue == "pending"
        else ("w.status NOT IN ('closed','cancelled','awaiting_acceptance') AND w.due_at<=:at")
    )
    return (
        f"SELECT w.id,{ORDER_FIELDS},w.created_at {ORDER_SOURCE} WHERE {scope} AND {where}",
        dict(region, at=at),
        "due_at,id",
    )


def chat_queue_line(queue, row):
    stamp = local_stamp(row["created_at"]) + " · " if queue != "exceptions" else ""
    line = f"{stamp}{row['order_id']}「{row['title']}」 · {row['reason']} · 当前责任方 {responsibility(row)}"
    if queue == "inbox":
        line += " · 已读" if row["read_at"] else " · 未读"
    return line


def queue_page(
    db,
    actor,
    queue,
    *,
    page=1,
    size=15,
    store_id="",
    status="",
    q="",
    period=None,
    read=None,
    all_refs=False,
    run=None,
    count_only=False,
):
    require(queue in QUEUE_NAMES, "值班队列无效。", 422)
    require(actor.role in (INBOX_ROLES if queue == "inbox" else BOARD_ROLES), "当前岗位无权查看该值班队列。")
    require(1 <= size <= 100 and page >= 1, "分页参数无效。", 422)
    at = now_business(db)
    source, params, sorting = queue_source(db, actor, queue, at)
    filters = []
    for field, value in (("store_id", store_id), ("status", status)):
        if value:
            filters.append(f"{field}=:{field}")
            params[field] = value
    if q:
        filters.append("(LOCATE(:q,title)>0 OR LOCATE(:q,order_id)>0 OR LOCATE(:q,equipment_id)>0)")
        params["q"] = q
    if period and queue in ("automatic", "inbox"):
        params["start"], params["end"] = period_bounds(at, period)
        filters.append("created_at>=:start AND created_at<:end")
    if read is not None and queue == "inbox":
        filters.append("read_at IS NOT NULL" if read else "read_at IS NULL")
    if run is not None:
        filters.append("id=:run")
        params["run"] = run
    base = f" FROM ({source}) matches" + (" WHERE " + " AND ".join(filters) if filters else "")
    total = one(db, "SELECT COUNT(*) AS n" + base, **params)["n"]
    if count_only:
        return {"total": total}
    page = min(page, max(1, (total + size - 1) // size))
    items = rows(
        db,
        "SELECT *" + base + f" ORDER BY {sorting} LIMIT :size OFFSET :offset",
        size=size,
        offset=(page - 1) * size,
        **params,
    )
    for row in items:
        row["responsible"] = responsibility(row)
    if queue == "automatic" and items:
        ids = {f"run{i}": row["id"] for i, row in enumerate(items)}
        binds = ",".join(":" + key for key in ids)
        recipients = {}
        for entry in rows(
            db,
            f"""SELECT run_id,account_id,read_at FROM dispatch_recipients
                WHERE run_id IN ({binds}) ORDER BY account_id""",
            **ids,
        ):
            recipients.setdefault(entry.pop("run_id"), []).append(entry)
        for row in items:
            row["recipients"] = recipients.get(row["id"], [])
    result = {"items": items, "total": total, "page": page, "size": size}
    if all_refs:
        matched = rows(db, "SELECT *" + base + f" ORDER BY {sorting}", **params)
        result["references"] = sorted({r["order_id"] for r in [*matched, *items]})
        if total > size:
            result["all_items"] = [
                dict(kind="orders", id=r["order_id"], label=chat_queue_line(queue, r)) for r in matched
            ]
    return result


@router.post("/inbox/{run}/read")
def mark_read(run: int, actor: Actor = Depends(current_actor), db=Depends(get_db)):
    execute(db, "SELECT id FROM installation WHERE id=1 FOR SHARE")
    actor = actor_by_id(db, actor.id, lock=True)
    require(
        actor.role in INBOX_ROLES and queue_page(db, actor, "inbox", run=run)["items"],
        "未找到可读取的站内通知。",
        404,
    )
    execute(
        db,
        """UPDATE dispatch_recipients SET read_at=COALESCE(read_at,:at)
        WHERE account_id=:uid AND run_id=:run""",
        at=now_business(db),
        uid=actor.id,
        run=run,
    )
    db.commit()
    return {"read": True}


@router.get("/queues/{queue}")
def read_queue(
    queue: str,
    page: int = 1,
    size: int = 15,
    store_id: str = "",
    status: str = "",
    q: str = "",
    actor: Actor = Depends(current_actor),
    db=Depends(get_db),
):
    actor = actor_by_id(db, actor.id, lock=True)
    return queue_page(db, actor, queue, page=page, size=size, store_id=store_id, status=status, q=q.strip())


@router.get("/advisories")
def list_advisories(
    page: int = 1,
    size: int = 15,
    kind: str | None = None,
    actor: Actor = Depends(current_actor),
    db=Depends(get_db),
):
    actor = actor_by_id(db, actor.id, lock=True)
    return advisories.listing(db, actor, page=page, size=size, kind=kind)


@router.get("/advisories/{advisory_id}")
def get_advisory(advisory_id: str, actor: Actor = Depends(current_actor), db=Depends(get_db)):
    actor = actor_by_id(db, actor.id, lock=True)
    return advisories.detail(db, actor, advisory_id)


@router.get("")
def board(actor: Actor = Depends(current_actor), db=Depends(get_db), summary: bool = False):
    actor = actor_by_id(db, actor.id, lock=True)
    require(actor.role in INBOX_ROLES, "当前岗位无权查看调度值班。")
    if actor.role not in BOARD_ROLES:
        own = queue_page(db, actor, "inbox", count_only=summary)
        return {"counts": {"inbox": own["total"]}} if summary else {"inbox": own["items"]}
    summaries = {queue: queue_page(db, actor, queue, count_only=summary) for queue in QUEUE_NAMES}
    at = now_business(db)
    start = datetime.combine((at + CHINA_OFFSET).date() - timedelta(days=29), time.min) - CHINA_OFFSET
    return {
        **{key: page["items"] for key, page in summaries.items() if not summary},
        "counts": {key: page["total"] for key, page in summaries.items()},
        "advisories_enabled": advisories.enabled(actor.region_id),
        "now": at,
        "repeat_start": start,
        "policy": policy_view(db, actor.region_id),
        "stores": list_stores(db, actor),
        "policy_history": rows(
            db,
            """SELECT revision,enabled,actor_id,changed_at FROM dispatch_policy_history
            WHERE region_id=:region ORDER BY revision DESC LIMIT 20""",
            region=actor.region_id,
        ),
    }


def match_chat(text, previous):
    """Answer duty-queue questions from the same authorized board as the workbench."""


    previous = previous or {}
    follow = previous.get("intent") == "dispatch_center" and bool(
        re.fullmatch(
            r"(?:(?:那|只看|看看|换到)?(?:昨天|今天|未读|已读)|(?:只看|换到).{1,16}店|下一页|上一页)(?:的)?(?:呢|有多少)?[?？。]?",
            text.strip(),
        )
    )
    if explicit_command(text) or re.search(
        r"(?:启用|开启|关闭|停用|授权|撤销|执行|标记|标为|删除|清空|发送|转发|设为).{0,10}(?:规则|自动处置|自动派工|催办|通知|已读)"
        r"|(?:帮我|请|直接|开始|立即|马上)(?:自动处置|人工介入)|(?:通知|处置).{0,8}(?:标记|清空|删除|设为)",
        text,
    ):
        return None
    if re.search(r"人工(?:介入|处理|跟进|接手)|调度例外|处置例外", text):
        queue = "exceptions"
    elif re.search(r"(?:调度|值班|派工|催办|站内)(?:的)?(?:消息|通知)|我的(?:未读)?通知|我的站内催办", text):
        queue = "inbox"
    elif re.search(
        r"自动(?:处置|处理|执行|派工记录|催办记录|做了|派了|催了)|(?:值班|调度)规则.{0,6}(?:做了|处理了|派了|催了)",
        text,
    ):
        queue = "automatic"
    elif follow:
        queue = previous.get("queue")
    else:
        return None
    return queue, follow


def chat_query(db, actor, text, previous=None):
    from ops.query_language import Clarify, GENERIC_SHOP
    previous = previous or {}
    match = match_chat(text, previous)
    if match is None:
        return None
    queue, follow = match
    names = {"exceptions": "需人工介入", "inbox": "我的调度通知", "automatic": "自动处置记录"}
    if queue not in names:
        return None
    spec = {"intent": "dispatch_center", "queue": queue}
    result = dict(spec=spec, items=[], references=[], total=0, page=0, has_more=False)
    actor = actor_by_id(db, actor.id, lock=True)
    if actor.role not in (INBOX_ROLES if queue == "inbox" else BOARD_ROLES):
        message = "当前岗位无权查看该值班队列。"
        return dict(result, text=message, status="BLOCKED", evidence=[message])
    if follow:
        spec.update({key: previous[key] for key in ("period", "read", "store_id") if key in previous})
    remaining = text
    matched = []
    for shop in list_stores(db, actor):
        alias = shop["name"].removesuffix("店")
        id_pattern = re.escape(shop["id"]) + r"(?![\dA-Za-z_-])"
        if re.search(id_pattern, text, re.I) or shop["name"] in text or (alias and alias in text):
            matched.append(shop["id"])
            remaining = re.sub(id_pattern, " ", remaining, flags=re.I)
            remaining = remaining.replace(shop["name"], " ").replace(alias, " ")
    if re.search(r"ST\d+", remaining, re.I) or re.search(
        r"[\u4e00-\u9fff\w]店(?!员|长|铺)", GENERIC_SHOP.sub(" ", remaining)
    ):
        raise Clarify("当前授权范围内找不到指定门店，请核对名称或编号。", spec)
    if len(matched) > 1:
        raise Clarify("请指定一家门店查询调度记录。", spec)
    if matched:
        spec["store_id"] = matched[0]
    if queue != "exceptions":
        period = (
            "today"
            if re.search(r"今天|今日", text)
            else "yesterday"
            if re.search(r"昨天|昨日", text)
            else None
        )
        if period:
            spec["period"] = period
    if queue == "inbox" and (read := re.search(r"未读|已读", text)):
        spec["read"] = read[0] == "已读"
    index = previous.get("page", 0) + (1 if "下一页" in text else -1) if follow and "一页" in text else 0
    page = queue_page(
        db,
        actor,
        queue,
        page=max(1, index + 1),
        size=10,
        store_id=spec.get("store_id"),
        read=spec.get("read"),
        period=spec.get("period"),
        all_refs=True,
    )
    result.update(
        total=page["total"],
        page=page["page"] - 1,
        has_more=page["page"] * 10 < page["total"],
        references=page["references"],
        **({"all_items": page["all_items"]} if "all_items" in page else {}),
    )
    spec["page"] = result["page"]
    lines = [f"{names[queue]}共 {page['total']} 条。"]
    if "all_items" in result:
        result["summary_text"] = lines[0]
    for row in page["items"]:
        order_id = row["order_id"]
        lines.append(chat_queue_line(queue, row))
        result["items"].append({"kind": "orders", "id": order_id, "label": row["title"]})
    if result["has_more"]:
        lines.append("回复“下一页”可继续查看。")
    source = {
        "inbox": "本人获投递且当前仍有权查看的站内通知",
        "exceptions": "本区域工单当前状态与规则拦截记录",
        "automatic": "本区域已提交的规则执行记录、业务回执与审计记录",
    }
    return dict(result, text="\n".join(lines), evidence=[source[queue]])
