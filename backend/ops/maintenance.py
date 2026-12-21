"""Preventive maintenance plans, scheduled occurrences and field evidence."""

from datetime import date, timedelta
from hashlib import sha256
import re

from fastapi import APIRouter, Depends

from ops import query_period
from ops.business import scope
from ops.business_common import (
    attachment,
    check_version,
    event,
    new_id,
    result,
    store_access,
    text_value,
)
from ops.business_work import create_work
from ops.core import (
    Actor,
    current_actor,
    execute,
    get_db,
    now_business,
    one,
    require,
    rows,
)


router = APIRouter(prefix="/api/maintenance")
ACTIONS = {"publish_maintenance", "submit_maintenance", "repair_maintenance"}
FIELD_ROLES = {"technician", "manager", "clerk"}
STATUS = {"due": "待保养", "normal": "已保养", "abnormal": "发现异常"}


def local_day(at):
    return (at + timedelta(hours=8)).date()


def generate(db, at, *, plan_id=None):
    today = local_day(at)
    targets = rows(
        db,
        """SELECT t.*,p.interval_days FROM maintenance_targets t JOIN maintenance_plans p ON p.id=t.plan_id
        WHERE t.next_due<=:today AND (:plan IS NULL OR t.plan_id=:plan)
        ORDER BY t.plan_id,t.equipment_id FOR UPDATE""",
        today=today,
        plan=plan_id,
    )
    count = 0
    for target in targets:
        period = target["next_due"]
        step = timedelta(days=target["interval_days"])
        while period <= today:
            token = sha256(f"{target['plan_id']}|{target['equipment_id']}|{period}".encode()).hexdigest()[:16]
            execute(
                db,
                """INSERT INTO maintenance_tasks(id,plan_id,equipment_id,store_id,period_date,created_at)
                VALUES(:id,:plan_id,:equipment_id,:store_id,:period,:at)""",
                **target,
                id="MT-" + token.upper(),
                period=period,
                at=at,
            )
            period += step
            count += 1
        execute(
            db,
            "UPDATE maintenance_targets SET next_due=:d WHERE plan_id=:plan_id AND equipment_id=:equipment_id",
            **target,
            d=period,
        )
    return count


def scan_maintenance(db):
    return generate(db, now_business(db))


def access(db, actor, task_id, *, lock=False):
    require(actor.role != "vendor", "外部服务商无权读取门店维保任务。")
    task = one(
        db,
        """SELECT t.*,p.assignee_id,p.title FROM maintenance_tasks t
        JOIN maintenance_plans p ON p.id=t.plan_id WHERE t.id=:id"""
        + (" FOR UPDATE" if lock else ""),
        id=task_id,
    )
    require(task, "维保任务不存在。", 404)
    store_access(db, actor, task["store_id"])
    return task


def assignees(db, actor):
    return rows(
        db,
        """SELECT id,name,role,region_id,store_id FROM accounts
        WHERE region_id=:region AND enabled=1 AND role IN ('technician','manager','clerk')
        ORDER BY name,id""",
        region=actor.region_id,
    )


def publish(db, actor, params, at):
    require(actor.role == "regional", "维保计划由区域负责人发布。")
    title = text_value(params.get("title"), "维保项目", size=160)
    interval = params.get("interval_days")
    require(type(interval) is int and 1 <= interval <= 365, "保养周期须为 1–365 天。", 422)
    today = local_day(at)
    try:
        first = date.fromisoformat(str(params.get("first_due")))
    except ValueError:
        first = None
    require(
        first and today <= first < date(9998, 1, 1),
        "首次到期日须为今天或以后的有效日期。",
        422,
    )
    store = params.get("store_id") or None
    category = params.get("category") or None
    eq = params.get("equipment_id") or None
    require(store or category or eq, "请选择门店、设备类别或具体设备。", 422)
    if store:
        store_access(db, actor, store)
    matches = rows(
        db,
        """SELECT e.id,e.store_id FROM equipment e JOIN stores s ON s.id=e.store_id
        WHERE s.region_id=:region AND (:store IS NULL OR e.store_id=:store)
        AND (:category IS NULL OR e.category=:category) AND (:eq IS NULL OR e.id=:eq) ORDER BY e.id""",
        region=actor.region_id,
        store=store,
        category=category,
        eq=eq,
    )
    require(matches, "选择范围内没有可用设备。", 422)
    assignee = next((a for a in assignees(db, actor) if a["id"] == params.get("assignee_id")), None)
    require(
        assignee
        and (assignee["role"] == "technician" or all(m["store_id"] == assignee["store_id"] for m in matches)),
        "执行人须为覆盖所选设备的门店人员或本区工程师。",
        422,
    )
    plan = new_id("MP")
    execute(
        db,
        """INSERT INTO maintenance_plans(id,title,region_id,store_id,category,equipment_id,
        interval_days,first_due,assignee_id,created_by,created_at)
        VALUES(:id,:title,:region,:store,:category,:eq,:interval,:first,:assignee,:actor,:at)""",
        id=plan,
        title=title,
        region=actor.region_id,
        store=store,
        category=category,
        eq=eq,
        interval=interval,
        first=first,
        assignee=assignee["id"],
        actor=actor.id,
        at=at,
    )
    for m in matches:
        execute(
            db,
            """INSERT INTO maintenance_targets(plan_id,equipment_id,store_id,next_due)
            VALUES(:plan,:id,:store_id,:first)""",
            plan=plan,
            first=first,
            **m,
        )
    count = generate(db, at, plan_id=plan)
    receipt_store = matches[0]["store_id"]
    return result(
        plan,
        receipt_store,
        f"维保计划已发布，覆盖 {len(matches)} 台设备，已生成 {count} 项到期任务。",
        equipment_count=len(matches),
        generated=count,
    )


def perform(db, actor, action, target, params, *, agent, at):
    require(not agent, "维保计划、现场记录和转工单由责任人确认。")
    if action == "publish_maintenance":
        return publish(db, actor, params, at)
    task = access(db, actor, target, lock=True)
    require(
        actor.role in FIELD_ROLES and actor.id == task["assignee_id"],
        "该维保任务须由指定执行人办理。",
    )
    if action == "repair_maintenance" and task["order_id"]:
        return result(
            target,
            task["store_id"],
            f"已关联维修工单 {task['order_id']}。",
            order_id=task["order_id"],
        )
    check_version(task, params)
    if action == "submit_maintenance":
        require(task["status"] == "due", "本期维保记录已提交。", 409)
        outcome = params.get("outcome")
        require(outcome in ("normal", "abnormal"), "请选择正常或异常结果。", 422)
        note = text_value(params.get("note"), "现场记录")
        evidence = attachment(db, actor, params.get("evidence_id"), "maintenance", target)
        require(evidence, "请上传当前维保任务的现场证据。", 422)
        execute(
            db,
            """UPDATE maintenance_tasks SET status=:status,note=:note,evidence_id=:file,
            submitted_by=:actor,submitted_at=:at,version=version+1 WHERE id=:id""",
            status=outcome,
            note=note,
            file=evidence,
            actor=actor.id,
            at=at,
            id=target,
        )
        message = f"{task['title']}已记录，结果为{STATUS[outcome]}。"
        data = {"evidence_id": evidence}
    else:
        require(task["status"] == "abnormal", "只有异常维保记录可转维修工单。", 409)
        order = create_work(
            db,
            actor,
            task["equipment_id"],
            f"维保异常 · {task['title']} · {task['note']}"[:240],
            "normal",
            at,
            False,
        )["object_id"]
        execute(
            db,
            "UPDATE maintenance_tasks SET order_id=:order_id,version=version+1 WHERE id=:id",
            order_id=order,
            id=target,
        )
        message = f"异常维保任务 {target} 已关联维修工单 {order}。"
        event(db, order, task["store_id"], action, actor.id, False, message, at)
        data = {"order_id": order}
    event(db, target, task["store_id"], action, actor.id, False, message, at)
    return result(target, task["store_id"], message, version=task["version"] + 1, **data)


TASK_SELECT = """SELECT t.*,p.title,p.interval_days,p.first_due,p.assignee_id,a.name AS assignee_name,
    e.name AS equipment_name,s.name AS store_name,f.filename AS evidence_name,f.mime AS evidence_mime,
    person.name AS submitted_name,w.status AS order_status
    FROM maintenance_tasks t JOIN maintenance_plans p ON p.id=t.plan_id JOIN accounts a ON a.id=p.assignee_id
    JOIN equipment e ON e.id=t.equipment_id JOIN stores s ON s.id=t.store_id
    LEFT JOIN attachments f ON f.id=t.evidence_id LEFT JOIN accounts person ON person.id=t.submitted_by
    LEFT JOIN work_orders w ON w.id=t.order_id"""


def task_actions(actor, task):
    if actor.role not in FIELD_ROLES or actor.id != task["assignee_id"]:
        return []
    if task["status"] == "due":
        return ["submit_maintenance"]
    if task["status"] == "abnormal" and not task["order_id"]:
        return ["repair_maintenance"]
    return []


def equipment_history(db, actor, equipment_id):
    if actor.role == "vendor":
        return []
    clause, params = scope(db, actor, "t.store_id")
    return rows(
        db,
        TASK_SELECT
        + f""" WHERE {clause} AND t.equipment_id=:eq AND t.status!='due'
        ORDER BY t.submitted_at DESC,t.id""",
        eq=equipment_id,
        **params,
    )


@router.get("")
def center(actor: Actor = Depends(current_actor), db=Depends(get_db)):
    require(actor.role != "vendor", "外部服务商无权读取门店维保。")
    clause, params = scope(db, actor, "t.store_id")
    tasks = rows(
        db,
        TASK_SELECT + f" WHERE {clause} ORDER BY (t.status='due') DESC,t.period_date DESC,t.id",
        **params,
    )
    plans = rows(
        db,
        f"""SELECT p.*,a.name AS assignee_name,COUNT(*) AS visible_equipment,
        MIN(t.next_due) AS next_due FROM maintenance_plans p JOIN maintenance_targets t ON t.plan_id=p.id
        JOIN accounts a ON a.id=p.assignee_id WHERE {clause} GROUP BY p.id,a.name ORDER BY p.created_at DESC,p.id""",
        **params,
    )
    stores_by_plan = {}
    for item in rows(
        db, f"SELECT DISTINCT t.plan_id,t.store_id FROM maintenance_targets t WHERE {clause}", **params
    ):
        stores_by_plan.setdefault(item["plan_id"], []).append(item["store_id"])
    for plan in plans:
        plan["target_stores"] = stores_by_plan.get(plan["id"], [])
    return {
        "tasks": tasks,
        "plans": plans,
        "assignees": assignees(db, actor) if actor.role == "regional" else [],
        "today": local_day(now_business(db)),
    }


@router.get("/tasks/{task_id}")
def task_detail(task_id: str, actor: Actor = Depends(current_actor), db=Depends(get_db)):
    require(actor.role != "vendor", "外部服务商无权读取门店维保任务。")
    clause, params = scope(db, actor, "t.store_id")
    task = one(db, TASK_SELECT + f" WHERE t.id=:task AND {clause}", task=task_id, **params)
    require(task, "当前授权范围内找不到这项维保任务。", 404)
    task["allowed_actions"] = task_actions(actor, task)
    if task["status"] == "abnormal":
        task["review_status"] = "unrecorded"
    if task["evidence_id"]:
        task["attachments"] = [{"id": task["evidence_id"], "filename": task["evidence_name"], "mime": task["evidence_mime"]}]
    return task


@router.get("/list")
def list_page(
    tab: str = "due",
    store: str = "",
    mine: bool = False,
    page: int = 1,
    actor: Actor = Depends(current_actor),
    db=Depends(get_db),
):
    require(actor.role != "vendor", "外部服务商无权读取门店维保。")
    require(tab in ("due", "history", "plans") and page > 0, "维保筛选或页码无效。", 422)
    clause, params = scope(db, actor, "t.store_id")
    if store:
        store_access(db, actor, store)
        clause += " AND t.store_id=:store"
        params["store"] = store
    if mine:
        clause += " AND p.assignee_id=:actor"
        params["actor"] = actor.id
    counts = one(
        db,
        f"""SELECT COUNT(CASE WHEN t.status='due' THEN 1 END) AS due,
        COUNT(CASE WHEN t.status!='due' THEN 1 END) AS history FROM maintenance_tasks t
        JOIN maintenance_plans p ON p.id=t.plan_id WHERE {clause}""",
        **params,
    )
    targets = " FROM maintenance_targets t JOIN maintenance_plans p ON t.plan_id=p.id"
    counts["plans"] = one(db, "SELECT COUNT(DISTINCT p.id) AS n" + targets + " WHERE " + clause, **params)[
        "n"
    ]
    page_size = 15
    page = min(page, max(1, (counts[tab] + page_size - 1) // page_size))
    params.update(size=page_size, offset=(page - 1) * page_size)
    if tab == "plans":
        query = (
            """SELECT p.*,a.name AS assignee_name,COUNT(*) AS visible_equipment,MIN(t.next_due) AS next_due"""
            + targets
            + f"""
            JOIN accounts a ON a.id=p.assignee_id WHERE {clause}
            GROUP BY p.id,a.name ORDER BY p.created_at DESC,p.id DESC"""
        )
    else:
        condition = "t.status='due'" if tab == "due" else "t.status!='due'"
        ordering = "t.period_date,t.id" if tab == "due" else "t.submitted_at DESC,t.id"
        query = TASK_SELECT + f" WHERE {clause} AND {condition} ORDER BY {ordering}"
    return {
        "items": rows(db, query + " LIMIT :size OFFSET :offset", **params),
        "page": page,
        "page_size": page_size,
        "total": counts[tab],
        "counts": counts,
        "today": local_day(now_business(db)),
    }


@router.get("/options")
def options(actor: Actor = Depends(current_actor), db=Depends(get_db)):
    from ops.business import list_stores

    require(actor.role != "vendor", "外部服务商无权读取门店维保。")
    return {
        "stores": [{"id": s["id"], "name": s["name"]} for s in list_stores(db, actor)],
        "assignees": assignees(db, actor) if actor.role == "regional" else [],
    }


def seed_maintenance(db, at):
    """Small repeatable demo fixture. The first equipment has a prior and a current cycle."""
    today = local_day(at)
    monday = today + timedelta(days=7 - today.weekday())
    for ident, eq, store, region, assignee, creator, title, first in (
        (
            "MP-DEMO-001",
            "EQ0001",
            "ST001",
            "R01",
            "manager",
            "regional",
            "冷柜门封与冷凝器周保养",
            today - timedelta(days=7),
        ),
        (
            "MP-DEMO-002",
            "EQ0002",
            "ST001",
            "R01",
            "technician",
            "regional",
            "风幕柜滤网清洁",
            monday,
        ),
        (
            "MP-DEMO-003",
            "EQ0041",
            "ST005",
            "R02",
            "manager2",
            "admin",
            "冷柜蒸发器清洁",
            monday,
        ),
    ):
        if one(db, "SELECT id FROM maintenance_plans WHERE id=:id", id=ident):
            continue
        execute(
            db,
            """INSERT INTO maintenance_plans(id,title,region_id,store_id,equipment_id,interval_days,
            first_due,assignee_id,created_by,created_at) VALUES(:id,:title,:region,:store,:eq,7,:d,:worker,:creator,:at)""",
            id=ident,
            title=title,
            region=region,
            store=store,
            eq=eq,
            d=first,
            worker=assignee,
            creator=creator,
            at=at - timedelta(days=8),
        )
        execute(
            db,
            """INSERT INTO maintenance_targets(plan_id,equipment_id,store_id,next_due)
            VALUES(:id,:eq,:store,:d)""",
            id=ident,
            eq=eq,
            store=store,
            d=first,
        )
        if ident == "MP-DEMO-001":
            from ops.seed import _fixture_png, evidence_dir

            earlier = at - timedelta(days=7)
            generate(db, earlier, plan_id=ident)
            past = one(
                db, "SELECT id FROM maintenance_tasks WHERE plan_id=:id AND period_date=:d", id=ident, d=first
            )
            file_id = "att-seed-maintenance"
            sample = _fixture_png("4.2")
            folder = evidence_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / file_id).write_bytes(sample)
            execute(
                db,
                """INSERT INTO attachments(id,resource_type,resource_id,filename,mime,actor_id,
                created_at,file_size,sha256) VALUES(:fid,'maintenance',:tid,'冷柜运行复测-合成样例.png',
                'image/png',:actor,:at,:size,:digest)""",
                fid=file_id,
                tid=past["id"],
                actor=assignee,
                at=earlier,
                size=len(sample),
                digest=sha256(sample).hexdigest(),
            )
            execute(
                db,
                """UPDATE maintenance_tasks SET status='normal',version=2,note='已清洁冷凝器并检查门封。',
                submitted_by=:worker,submitted_at=:at,evidence_id=:fid WHERE plan_id=:id AND period_date=:d""",
                id=ident,
                fid=file_id,
                worker=assignee,
                at=earlier,
                d=first,
            )
        generate(db, at, plan_id=ident)


def projected_dates(first, interval, start, end):
    days = max(0, (start - first).days)
    current = first + timedelta(days=((days + interval - 1) // interval) * interval)
    while current <= end:
        yield current
        current += timedelta(days=interval)


def match_chat(text, previous):
    from ops.query_language import ORDINAL

    previous = previous or {}
    prior = previous.get("intent") == "maintenance"
    page_match = re.fullmatch(r"(?:请|看)?(下一页|上一页|下页|上页|再来一页)[。！]?", text.strip())
    mentions = re.search(r"维保|保养|预防性维护", text)
    target_match = re.search(r"\b(EQ\d+)\b", text, re.ASCII | re.I)
    ordinal = ORDINAL.search(text)
    if previous.get("missing") == "target" and not ordinal:
        ordinal = re.fullmatch(r"(?:选|第)?\s*(十|[一二两三四五六七八九]|\d{1,3})[。]?", text.strip())
    follow = prior and (
        page_match
        or re.search(r"为什么|怎么又|为何|哪台|这台|那台|换到|只看|第.{1,3}台|下周|本周", text)
        or query_period.only_period(text)
        or previous.get("missing") == "target"
        and (target_match or ordinal)
    )
    if not (mentions or follow) or (
        not mentions and re.search(r"排名|工单|巡检|费用|报修|派工|维修史", text)
    ):
        return None
    return prior, page_match, mentions, target_match, ordinal, follow


def chat_query(db, actor, text, previous=None):
    from ops.business import list_stores, visible_reference_ids
    from ops.knowledge_data import result as query_result
    from ops.query_language import Clarify, GENERIC_SHOP, number

    previous = previous or {}
    match = match_chat(text, previous)
    if match is None:
        return None
    prior, page_match, mentions, target_match, ordinal, follow = match
    spec = {"intent": "maintenance", "page": 0}
    if actor.role == "vendor":
        return {
            **query_result(spec, [], "equipment", "外部服务商无权读取门店维保计划或任务。", str),
            "spec": spec,
            "status": "BLOCKED",
        }
    if mentions and re.search(r"帮我.{0,4}(提交|发布|创建|转单)|^(提交|发布|创建|转为)", text):
        return {
            **query_result(
                spec,
                [],
                "equipment",
                "请在预防性维护页面核对计划或现场证据后办理。",
                str,
            ),
            "spec": spec,
        }
    if prior and (follow or mentions and not query_period.parse_period(text)):
        spec.update(
            {
                k: previous[k]
                for k in (
                    "period",
                    "store_id",
                    "store_ids",
                    "cabinet_only",
                    "category",
                    "target",
                    "explain",
                    "completed",
                )
                if k in previous
            }
        )
    if page_match:
        spec["page"] = max(0, previous.get("page", 0) + (-1 if page_match[1].startswith("上") else 1))
    at = now_business(db)
    today = local_day(at)
    monday = today - timedelta(days=today.weekday())
    period = next(
        (
            p
            for p, pattern in (
                ("next_week", r"下(?:一)?(?:周|星期|礼拜)"),
                ("week", r"这周|本周"),
                ("today", r"今天|今日"),
                ("next_seven", r"未来[七7]天|接下来[七7]天"),
            )
            if re.search(pattern, text)
        ),
        query_period.parse_period(text) or spec.get("period", "due"),
    )
    spec["period"] = period
    store_matches = []
    remaining = text
    for store in list_stores(db, actor):
        if store["id"] in text.upper() or store["name"] in text or store["name"].removesuffix("店") in text:
            store_matches.append(store["id"])
            remaining = remaining.replace(store["name"], "").replace(store["name"].removesuffix("店"), "")
    if (
        re.search(r"ST\d+", remaining, re.I)
        and not all(s.upper() in store_matches for s in re.findall(r"ST\d+", remaining, re.I))
        or re.search(r"[\u4e00-\u9fffA-Za-z0-9]店(?!员|长|铺)", GENERIC_SHOP.sub("", remaining))
    ):
        raise Clarify("当前授权范围内找不到指定门店，请核对名称或编号。")
    if len(store_matches) > 1:
        raise Clarify("请指定一家门店查询维保计划。")
    if store_matches:
        spec["store_id"] = store_matches[0]
        spec.pop("store_ids", None)
        if "换到" in text:
            spec.pop("target", None)
    if re.search(r"冷柜|冷藏柜|冷冻柜|冰柜", text):
        spec["cabinet_only"] = True
    if "制冷" in text:
        spec["category"] = "制冷"
        spec.pop("cabinet_only", None)
    explain = bool(re.search(r"为什么|为何|原因|怎么又|又进", text) or spec.get("explain"))
    spec["explain"] = explain
    shown = list(dict.fromkeys(previous.get("shown") or []))
    if target_match:
        spec["target"] = target_match[1].upper()
    elif ordinal:
        i = number(ordinal[1]) - 1
        if not 0 <= i < len(shown):
            raise Clarify("当前页没有这台设备，请提供设备编号。")
        spec["target"] = shown[i]
    elif re.search(r"这台|那台|该设备|它", text) or explain:
        selected = previous.get("target")
        if selected and selected.startswith("EQ"):
            spec["target"] = selected
        elif len(shown) == 1:
            spec["target"] = shown[0]
        elif not spec.get("target"):
            visible = visible_reference_ids(db, actor, "EQ", shown)
            candidates = [{"id": oid} for oid in shown if oid in visible]
            spec.update(missing="target", shown=[r["id"] for r in candidates])
            hint = "你指哪台设备？请回复序号或设备编号。" if candidates else "请提供要查询的设备编号。"
            return {**query_result(spec, candidates, "equipment", hint, lambda r: r["id"]), "spec": spec}
    if spec.get("target"):
        clause, binds = scope(db, actor, "store_id")
        if not one(
            db,
            f"SELECT id FROM equipment WHERE id=:id AND {clause}",
            id=spec["target"],
            **binds,
        ):
            return {
                **query_result({"page": 0}, [], "equipment", "当前授权范围内找不到这台设备。", str),
                "spec": {"intent": "maintenance"},
                "status": "BLOCKED",
            }
    clause, binds = scope(db, actor, "t.store_id")
    if spec.get("store_ids"):
        authorized = {s["id"] for s in list_stores(db, actor)}
        if not set(spec["store_ids"]).issubset(authorized):
            raise Clarify("原查询门店已超出当前授权范围。")
        region_binds = {f"requested{i}": oid for i, oid in enumerate(spec["store_ids"])}
        clause += " AND t.store_id IN (" + ",".join(f":{key}" for key in region_binds) + ")"
        binds.update(region_binds)
    completed = bool(re.search(r"完成|执行了|已保养|做了|做完|提交了|已提交", text) and not re.search(r"未完成|还没|未提交", text)) or bool(spec.get("completed"))
    spec["completed"] = completed
    historical = period not in ("due", "next_week", "next_seven", "today", "week")
    if completed or historical:
        from ops.knowledge_data import in_period, period_bounds
        window = period_bounds(at, None if period == "due" else period)
        entries = rows(db, f"""SELECT t.*, e.name AS equipment_name, s.name AS store_name, p.title
            FROM maintenance_tasks t JOIN equipment e ON e.id=t.equipment_id
            JOIN stores s ON s.id=t.store_id JOIN maintenance_plans p ON p.id=t.plan_id
            WHERE {clause} AND (:store IS NULL OR t.store_id=:store) AND (:eq IS NULL OR t.equipment_id=:eq)
              AND (:category IS NULL OR e.category=:category) ORDER BY t.period_date DESC,t.id""",
                       **binds, store=spec.get("store_id"), eq=spec.get("target"), category=spec.get("category"))
        if completed:
            entries = [item for item in entries if in_period(item["submitted_at"], window)]
        elif window:
            start, last = local_day(window[0]), local_day(window[1] - timedelta(microseconds=1))
            entries = [item for item in entries if start <= item["period_date"] <= last]
        count_label = "已提交执行结果" if completed else "到期"
        title = f"{query_period.label(period)}{count_label}的维保任务有 {len(entries)} 项。"
        if window:
            title += f" {query_period.describe(window)}。"
        view = query_result(spec, entries, "maintenance", title,
                            lambda item: f"{item['id']} · {item['store_name']} {item['equipment_name']} · {item['title']} · {STATUS[item['status']]}")
        return {**view, "spec": spec, "measure_value": len(entries),
                "evidence": ["按实际提交时间统计。" if completed else "按已生成任务的计划到期日统计。"]}
    plans = rows(
        db,
        f"""SELECT t.*,p.title,p.interval_days,p.first_due,a.name AS assignee_name,
        e.name AS equipment_name,e.category,s.name AS store_name
        FROM maintenance_targets t JOIN maintenance_plans p ON p.id=t.plan_id JOIN equipment e ON e.id=t.equipment_id
        JOIN stores s ON s.id=t.store_id JOIN accounts a ON a.id=p.assignee_id
        WHERE {clause} AND (:store IS NULL OR t.store_id=:store) AND (:eq IS NULL OR t.equipment_id=:eq)
        AND (:category IS NULL OR e.category=:category) ORDER BY t.equipment_id,p.id""",
        **binds,
        store=spec.get("store_id"),
        eq=spec.get("target"),
        category=spec.get("category"),
    )
    windows = {
        "next_week": (monday + timedelta(days=7), monday + timedelta(days=13)),
        "week": (monday, monday + timedelta(days=6)),
        "today": (today, today),
        "next_seven": (today, today + timedelta(days=6)),
    }
    window = windows.get(period)
    grouped = {}
    refs = set()
    need_tasks = not window or explain
    task_rows = (
        rows(
            db,
            f"""SELECT t.* FROM maintenance_tasks t WHERE {clause}
        AND (:store IS NULL OR t.store_id=:store) AND (:eq IS NULL OR t.equipment_id=:eq)
        ORDER BY period_date DESC,id""",
            **binds,
            store=spec.get("store_id"),
            eq=spec.get("target"),
        )
        if need_tasks
        else []
    )
    history = {}
    for task in task_rows:
        history.setdefault((task["plan_id"], task["equipment_id"]), []).append(task)
    for plan in plans:
        if spec.get("cabinet_only") and (plan["category"] != "制冷" or "柜" not in plan["equipment_name"]):
            continue
        eid = plan["equipment_id"]
        records = history.get((plan["plan_id"], eid), [])
        pending = [t for t in records if t["status"] == "due"]
        if window:
            dates = list(projected_dates(plan["first_due"], plan["interval_days"], *window))
        else:
            dates = sorted(t["period_date"] for t in pending)
        if not dates and not explain:
            continue
        description = f"「{plan['title']}」每 {plan['interval_days']} 天，执行人{plan['assignee_name']}，"
        if dates:
            description += "计划到期 " + "、".join(d.isoformat() for d in dates)
        else:
            description += f"下次计划日期 {plan['next_due']}"
        if explain:
            latest = next((t for t in records if t["submitted_at"]), None)
            description += (
                f"。首次到期 {plan['first_due']}，按该日起每 {plan['interval_days']} 天生成一个独立周期"
            )
            if latest:
                description += (
                    f"。上次执行为 {local_day(latest['submitted_at'])}（{STATUS[latest['status']]}）"
                )
                if latest["order_id"]:
                    description += f"，关联工单 {latest['order_id']}"
                    refs.add(latest["order_id"])
            description += (
                f"。当前有 {len(pending)} 期待办，最近一期为 {pending[0]['period_date']}"
                if pending
                else "。当前没有已生成的待办"
            )
        group = grouped.setdefault(
            eid,
            {
                "id": eid,
                "label": f"{plan['store_name']} · {plan['equipment_name']} {eid}",
                "facts": [],
            },
        )
        group["facts"].append(description)
        refs.add(plan["store_id"])
    title = (
        f"{window[0]} 至 {window[1]} 计划到期"
        if window and not explain
        else "维保周期依据"
        if explain
        else "当前维保待办"
    )
    response = query_result(
        spec,
        list(grouped.values()),
        "equipment",
        f"{title}，共 {len(grouped)} 台设备。",
        lambda r: r["label"] + " · " + "；".join(r["facts"]) + "。",
        references=sorted(refs),
    )
    spec["shown"] = [i["id"] for i in response["items"]]
    return {
        **response,
        "spec": spec,
        "evidence": [i["label"] for i in response["items"]],
    }
