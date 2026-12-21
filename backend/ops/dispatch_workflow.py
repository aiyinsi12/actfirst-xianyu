"""Read the repair history and produce a durable preview of eligible dispatches."""

import re
from collections import defaultdict
from datetime import datetime, timedelta
from hashlib import sha256

from ops import business, chat_plan
from ops.business_work import dispatch_technician, fresh_dispatch_order
from ops.core import now_business, require, rows
from ops.knowledge_data import PAGE_SIZE, STATUS, local_stamp, result
from ops.query_language import Clarify


ROLES = {"dispatcher", "regional", "admin"}
SKILL_VERSION = 1
REPAIR = re.compile(r"报修|报障|维修|故障|repairs?|work orders?|breakdowns?", re.I)
DISPATCH = re.compile(
    r"派工|派单|派发|指派|调度|外包|安排.*(?:维修|工程师|技师)|dispatch|assign|outsource",
    re.I,
)
STORE = re.compile(r"店|网点|站点|stores?|branches|locations?|sites?", re.I)
CONTRACT = re.compile(r"合同|contracts?", re.I)
OPEN = re.compile(
    r"未结|没结|待处理|没处理完|未处理完|未完成|在办|未办结|unfinished|unresolved|open",
    re.I,
)
REPEAT = re.compile(
    r"反复|多次|频繁|老是|重复|次数|高发|repeat|recurr|frequent",
    re.I,
)
ADVICE = re.compile(
    r"建议|方案|匹配|推荐|计划|确认后|recommend|suggest|propose|preview|match", re.I
)
WINDOW = re.compile(
    r"(?:最近|近|过去|last|past)\s*(\d{1,4}|[一二两三四五六七八九十]{1,3})\s*"
    r"(天|日|周|个月|days?|weeks?|months?)",
    re.I,
)
OTHER_WINDOW = re.compile(
    r"上月|本月|上周|本周|本季度|今年|去年|昨天|今天|近两周|过去两周|半[年个]|last month|last week|this month|this week",
    re.I,
)
THRESHOLD = re.compile(
    r"(?:超过|多于|高于|大于|超|[>＞]|more than|over)\s*(\d{1,5}|[一二两三四五六七八九十]{1,3})\s*"
    r"(?:次|单|张|times?\b|repairs?\b|reports?\b|work orders?\b)",
    re.I,
)
OTHER_THRESHOLD = re.compile(
    r"(?:至少|不低于|不少于|不足|少于|不超过|低于|至多|[≥≤]|at least|at most|fewer than|less than)\s*[\d一二两三四五六七八九十]"
    r"|[\d一二两三四五六七八九十]+\s*(?:次|单|张)\s*(?:及?以上|及?以下)",
    re.I,
)
AMBIGUOUS_THRESHOLD = re.compile(
    r"(?:超过|多于|高于|大于|超|[>＞]|more than|over)\s*"
    r"(?:几|多少|[?？]|[nx]\b|\d+\s*(?:或|、|到|至|[./~～]))",
    re.I,
)


def threshold_value(value):
    if value.isdecimal():
        return int(value)
    digits = {char: index for index, char in enumerate("零一二三四五六七八九")}
    digits["两"] = 2
    if len(value) == 1 and value != "十":
        return digits[value]
    tens, separator, ones = value.partition("十")
    if separator and len(tens) <= 1 and len(ones) <= 1 and "十" not in ones:
        return 10 * digits.get(tens, 1) + digits.get(ones, 0)
    return None


def draft(db, actor, batch, metric):
    if getattr(actor, "role", None) not in ROLES:
        return None
    question = batch["user_text"]
    advice = ADVICE.search(question)
    has_dispatch = DISPATCH.search(question) or (
        advice and CONTRACT.search(question) and OPEN.search(question)
    )
    if (
        not REPAIR.search(question)
        or not STORE.search(question)
        or not has_dispatch
        or chat_plan.entities(question)
    ):
        return None
    windows = WINDOW.findall(question)
    thresholds = {threshold_value(value) for value in THRESHOLD.findall(question)}
    alternative_count = OTHER_THRESHOLD.search(question) or AMBIGUOUS_THRESHOLD.search(
        question
    )
    repeated = REPEAT.search(question)
    if not (thresholds or windows or repeated or alternative_count):
        return None
    explicit_preview = advice and (
        thresholds
        or alternative_count
        or OPEN.search(question)
        or CONTRACT.search(question)
    )
    if OTHER_WINDOW.search(question) or any(
        threshold_value(value) != 30 or unit.lower() not in {"天", "日", "day", "days"}
        for value, unit in windows
    ):
        if explicit_preview:
            raise Clarify("派单建议支持最近 30 天的报修统计。请在请求中指定这段时间。")
        return None
    if alternative_count or len(thresholds) > 1:
        if explicit_preview:
            raise Clarify("请指定严格超过多少次，例如「报修超过 3 次」。")
        return None
    minimum = next(iter(thresholds), 3)
    if minimum is None or not 1 <= minimum <= 100:
        if explicit_preview:
            raise Clarify("请将报修次数阈值指定为 1 到 100 之间的整数。")
        return None
    if not (thresholds and advice):
        schema = {
            "type": "object",
            "properties": {
                "intent": {"type": "string", "enum": ["repair_dispatch", "other"]}
            },
            "required": ["intent"],
        }
        match = chat_plan.ollama_answer(
            [
                {
                    "role": "system",
                    "content": "只识别用户意图：按门店汇总近 30 天报修次数，查询高频报修门店的未结工单，生成供人工确认的派单建议，选 repair_dispatch。按设备排行、单纯看统计、直接报修或派工、催办、审批及其他请求选 other。",
                },
                {"role": "user", "content": question[:800]},
            ],
            think=False,
            schema=schema,
            record=metric,
            agent="router",
        )
        if match.get("intent") != "repair_dispatch":
            return None

    from ops.conversation_plan import new_plan, new_step

    plan = new_plan(
        batch,
        [
            new_step("dispatch_counts", "统计近 30 天重复报修", "analytics"),
            new_step(
                "dispatch_matches", "核对未结工单与服务合同", "dispatch", depends=["1"]
            ),
            new_step("dispatch_suggestions", "生成派单建议", "dispatch", depends=["2"]),
        ],
    )
    plan.update(
        workflow="repair_dispatch",
        version=1,
        skill_version=SKILL_VERSION,
        selected_candidate_ids=[],
        threshold=minimum,
        as_of=now_business(db).isoformat(),
    )
    return plan


def display(
    item, records, kind, heading, render, *, references=(), sources=(), status="done"
):
    view = result({}, records, kind, heading, render, references=references)
    refs = view.pop("references")
    item.update(
        view,
        status=status,
        sources=list(sources)[:PAGE_SIZE],
        source_total=len(sources),
    )
    return refs


def counts(db, actor, plan, item):
    now = datetime.fromisoformat(plan["as_of"]) if "as_of" in plan else now_business(db)
    start = now - timedelta(days=30)
    clause, params = business.order_scope(db, actor)
    history = rows(
        db,
        f"""SELECT * FROM (
        SELECT w.id AS order_id,w.title,s.id,s.name,w.created_at,
        COUNT(*) OVER (PARTITION BY s.id) AS repair_count
        FROM work_orders w JOIN stores s ON s.id=w.store_id WHERE {clause} AND w.status<>'cancelled'
        AND w.created_at>=:start AND w.created_at<:now
        ) recent WHERE recent.repair_count>:threshold
        ORDER BY repair_count DESC,id,created_at DESC,order_id""",
        start=start,
        now=now,
        threshold=plan["threshold"],
        **params,
    )
    stores = {row["id"]: row for row in history}
    item["store_ids"] = list(stores)
    item["basis"] = [
        f"按工单创建时间统计 {local_stamp(start)}（含）至 {local_stamp(now)}（不含），均为北京时间。",
        f"按门店统计，排除已取消工单，报修次数严格大于 {plan['threshold']} 次。",
    ]
    sources = [
        dict(
            id=row["order_id"],
            kind="orders",
            label=f"{row['order_id']} · {row['title']}",
        )
        for row in history
    ]
    return display(
        item,
        list(stores.values()),
        "stores",
        f"近 30 天有 {len(stores)} 家门店报修超过 {plan['threshold']} 次。",
        lambda row: f"{row['name']}（{row['id']}）· 报修 {row['repair_count']} 次",
        references=[row["order_id"] for row in history],
        sources=sources,
    )


def current_orders(db, actor, store_ids=(), *, order_ids=None):
    ids = list(dict.fromkeys(store_ids if order_ids is None else order_ids))
    if not ids:
        return []
    column = "w.store_id" if order_ids is None else "w.id"
    clause, params = business.order_scope(db, actor)
    orders = []
    for start in range(0, len(ids), 400):
        bindings = {
            f"target{index}": target
            for index, target in enumerate(ids[start : start + 400])
        }
        placeholders = ",".join(":" + key for key in bindings)
        orders.extend(
            rows(
                db,
                f"""SELECT w.id,w.title,w.status,w.store_id,w.equipment_id,w.version,w.round_no,
            w.financial_status,w.assignee_id,w.vendor_id,w.contract_id,e.category,s.region_id,
            s.name AS store_name FROM work_orders w JOIN equipment e ON e.id=w.equipment_id
            AND e.store_id=w.store_id JOIN stores s ON s.id=w.store_id
            WHERE {clause} AND {column} IN ({placeholders}) AND w.status NOT IN ('closed','cancelled')""",
                **params,
                **bindings,
            )
        )
    return sorted(
        orders, key=lambda row: (row["store_id"], row["equipment_id"], row["id"])
    )


def matching_contracts(db, actor, *, at=None):
    today = (at or now_business(db)).date()
    by_category = defaultdict(list)
    for contract in business.list_contracts(db, actor):
        if (
            contract["valid_from"] <= today <= contract["valid_until"]
            and 0 < contract["unit_limit"] < 100000000
        ):
            has_balance = contract["available_amount"] >= contract["unit_limit"]
            by_category[
                contract["region_id"], contract["category"], has_balance
            ].append(contract)
    return {
        kind: min(contracts, key=lambda row: (row["unit_limit"], row["id"]))
        for kind, contracts in by_category.items()
    }


def match_orders(db, actor, orders):
    actionable = {order["id"] for order in orders if fresh_dispatch_order(db, order)}
    contracts = matching_contracts(db, actor) if actionable else {}
    sources = {}
    candidates = []
    for order in orders:
        order["eligible"] = order["id"] in actionable
        if not order["eligible"]:
            continue
        candidate = {
            key: order[key]
            for key in (
                "id",
                "equipment_id",
                "title",
                "version",
                "category",
                "region_id",
            )
        }
        region, category = order["region_id"], order["category"]
        contract = contracts.get((region, category, True)) or contracts.get(
            (region, "*", True)
        )
        insufficient = contracts.get((region, category, False)) or contracts.get(
            (region, "*", False)
        )
        if contract:
            amount = f"{contract['unit_limit']:.2f}"
            order["match"] = f"固定价合同 {contract['id']} · ¥{amount}"
            candidate["contract"] = dict(
                id=contract["id"],
                vendor_id=contract["vendor_id"],
                amount=amount,
                available_amount=f"{contract['available_amount']:.2f}",
                revision_no=contract["approval_version"],
                category=contract["category"],
            )
        elif insufficient:
            order["match"] = f"合同 {insufficient['id']} 可用额度不足"
        source = contract or insufficient
        if source:
            sources[source["id"]] = dict(
                id=source["id"],
                kind="contracts",
                label=f"{source['id']} · {source['name']}",
            )
        candidates.append(candidate)
    return candidates, sources


def matches(db, actor, item, parent):
    orders = current_orders(db, actor, parent["store_ids"])
    candidates, sources = match_orders(db, actor, orders)
    item["dispatch_inputs"] = candidates
    item["basis"] = ["未结工单包括早于统计窗口建立、目前仍未关单或取消的工单。"]
    return display(
        item,
        orders,
        "orders",
        f"找到 {len(orders)} 张未结工单，其中 {len(candidates)} 张符合派单初筛。",
        lambda row: f"{row['store_name']} · {row['id']} · {row['title']} · {STATUS.get(row['status'], row['status'])} · "
        + row.get(
            "match", "无匹配的有效固定价合同" if row["eligible"] else "待按当前流程办理"
        ),
        references=[
            *sources,
            *(row[key] for row in orders for key in ("store_id", "equipment_id")),
        ],
        sources=list(sources.values()),
    )


def candidate(plan, order, kind, target, reason, **fields):
    identifier = sha256(
        f"{plan['id']}\n{order['id']}\n{kind}\n{target}".encode()
    ).hexdigest()[:32]
    return dict(
        id=identifier,
        order_id=order["id"],
        order_title=order["title"],
        equipment_id=order["equipment_id"],
        kind=kind,
        reason=reason,
        **fields,
    )


def build_candidates(db, plan, orders):
    technicians = {}
    candidates = []
    order_labels = defaultdict(list)
    references = []
    for order in orders:
        key = (order["region_id"], order["category"])
        if key not in technicians:
            technicians[key] = dispatch_technician(db, order["equipment_id"])
        if tech := technicians[key]:
            candidates.append(
                candidate(
                    plan,
                    order,
                    "internal",
                    tech["id"],
                    f"同片区且技能匹配，当前在办 {tech['active_load']} 单。",
                    technician_id=tech["id"],
                    params=dict(version=order["version"], technician_id=tech["id"]),
                )
            )
            order_labels[order["id"]].append(f"内部工程师 {tech['id']}")
        if contract := order.get("contract"):
            authorization = dict(
                revision_no=contract["revision_no"], vendor_id=contract["vendor_id"]
            )
            candidates.append(
                candidate(
                    plan,
                    order,
                    "fixed_price",
                    contract["id"],
                    f"已授权的{'通用' if contract['category'] == '*' else contract['category']}服务合同，当前额度足以预占约定价。",
                    vendor_id=contract["vendor_id"],
                    contract_id=contract["id"],
                    amount=contract["amount"],
                    available_amount=contract["available_amount"],
                    params=dict(
                        version=order["version"],
                        contract_id=contract["id"],
                        amount=contract["amount"],
                        fixed_price_authorization=authorization,
                    ),
                )
            )
            order_labels[order["id"]].append(
                f"外包合同 {contract['id']} · ¥{contract['amount']}"
            )
            references.append(contract["id"])
    return candidates, order_labels, references


def render_suggestions(db, plan, item, orders, *, references=(), sources=()):
    candidates, order_labels, used_contracts = build_candidates(db, plan, orders)
    plan["candidates"] = candidates
    plan["skill_version"] = SKILL_VERSION
    unmatched = len(orders) - len(order_labels)
    if orders:
        heading = f"为 {len(order_labels)} 张工单生成 {len(candidates)} 条派单建议。"
        if unmatched:
            heading += f"另有 {unmatched} 张工单暂无符合条件的工程师或固定价合同。"
    else:
        heading = "当前没有符合条件的待派工工单。"
    return display(
        item,
        orders,
        "orders",
        heading,
        lambda row: f"{row['id']} · {row['title']} · "
        + (" / ".join(order_labels[row["id"]]) or "待人工安排"),
        references=[
            *references,
            *used_contracts,
            *(row["equipment_id"] for row in orders),
        ],
        sources=sources,
        status="partial" if unmatched else "done",
    )


def suggestions(db, plan, item, parent):
    return render_suggestions(db, plan, item, parent["dispatch_inputs"])


def scoped_dispatch_suggestions(db, actor, plan, item, order_ids):
    require(actor.role in ROLES, "当前身份无权查看派单建议。")
    orders = current_orders(db, actor, order_ids=order_ids)
    inputs, contracts = match_orders(db, actor, orders)
    return render_suggestions(
        db, plan, item, inputs, references=contracts, sources=list(contracts.values())
    )


def perform_read(db, actor, plan, item, parents):
    require(actor.role in ROLES, "当前身份无权查看派单建议。")
    if item["kind"] == "dispatch_counts":
        return counts(db, actor, plan, item)
    if item["kind"] == "dispatch_matches":
        return matches(db, actor, item, parents[0])
    return suggestions(db, plan, item, parents[0])
