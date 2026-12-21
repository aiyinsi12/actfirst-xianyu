"""Compare store counts from the authorized ledgers in the current conversation."""

import re
from collections import Counter, defaultdict
from statistics import median

from ops import business, store_city
from ops.chat_plan import HUMAN_ONLY, entities
from ops.core import actor_by_id
from ops.knowledge_data import (
    PAGE_SIZE,
    fetch_repair_facts,
    result,
    summarize_repair_facts,
)
from ops.read_intent import FAULT_WRITE, PERIODS, REPORTS

INTENT = "store_comparison"
ASSETS = "equipment_count"
AREA = "area"
REPAIRS = "repair_count"
WARRANTY = "warranty"
WARRANTY_UNAVAILABLE = "设备台账未接入保修期限和覆盖情况。查维保任务可指定到期或已完成的任务。"
AMBIGUOUS_REPAIR = "repair_or_warranty"
METRICS = {ASSETS, AREA, REPAIRS, WARRANTY, "missing"}
MODES = {"largest", "benchmark", "allocation"}

STORE = re.compile(r"门店|店铺|分店|网点|哪(?:一|几)?家|各家|各店|每家|其中|店|ST\d+", re.IGNORECASE)
POINTED = re.compile(r"这(?:一)?家|那(?:一)?家|该店|本店|这间|那间")
PEER_STORES = re.compile(r"(?:和|跟|与|相比|比)(?:其他|别家|别的|其余|同城|同行|同区域)的?(?:门店|店)")
GROUP = re.compile(
    r"(?:当前|授权|其他|别家|别的|相邻|同行|同城|区域|可见|全部|所有)的?(?:门店|店)|"
    r"门店|店铺|分店|网点|各个?店|各家店|每家店|[哪几](?:一)?家店?|这些店|这几家店?|"
    r"[这那](?:一)?家店|[这那]间店|该店|本店|其中|的店|各店"
)
ASSET_WORD = re.compile(r"设备|资产|机器|硬件|家当")
ASSET_MEASURE = re.compile(r"(?:设备|资产|机器)(?:数量|台数|数|量)|设备.{0,5}最[多大小]|资产.{0,5}最[多大小]")
REPAIR_WORD = re.compile(r"报修|报障|工单|故障|叫修|送修|师傅.{0,4}上门")
WARRANTY_WORD = re.compile(r"维保|保养|保修(?:期|范围|承诺|条款|率|覆盖|政策|服务)|质保")
LARGEST = re.compile(r"哪(?:一|几)?家.{0,16}(?:最大|最多)|最大|最多|规模第一")
BENCHMARK = re.compile(r"什么(?:样的)?水平|啥水平|处[在于]什么|水平(?:咋样|怎么样|如何)|"
                       r"排(?:名)?第几|排在哪(?:一)?档|什么位置|什么档次|如何.{0,6}比较|对[比标].{0,8}(?:门店|店)|"
                       r"(?:设备|资产)(?:数量|台数|数|量)?(?:的)?(?:对比|比较)|"
                       r"(?:跟|和|比).{0,10}(?:店|其他).{0,10}(?:怎么样|如何|差多少)|设备分布|中位数")
ALLOCATION = re.compile(r"配比|设备(?:的)?构成|为什么.{0,8}(?:这么|这样|这么多|配)|"
                        r"(?:这么|这样).{0,5}(?:配|安排)|(?:设备)?配置.{0,6}(?:原因|依据|为什么)")
MEASURE_ANSWER = re.compile(
    r"(?:(?:按|看|查|选|比|用|就|那|我是?说|我指的是|是指|是|想看|改按|换成))*"
    r"(?:营业面积|门店面积|面积|建筑面积|设备(?:数量|台数|数|量)?|资产(?:数量|数)?|"
    r"报修(?:工单|工单数|次数|数|数量)?|工单数|保修(?:期|范围)?|质保|维保|保养)"
)
NAMED = re.compile(r"(?:[\u4e00-\u9fffA-Za-z0-9·]{1,30}店|ST\d+[A-Za-z0-9_-]*)", re.IGNORECASE)
NAME_LEADIN = re.compile(
    r"(?:^|[\s，,、：:（(]|(?:想知道|想了解|我指的是|的是|看看|看下|说说|比较|对比|对标|"
    r"看一下|查一下|了解一下|可否|就是|目前|现在|只有|就看|只看|问下|这家|的|和|与|把|看|查|问|在|对|比|选|是))"
)
DIRECT_CITY = re.compile(
    r"^(?:(?:请问|帮我查|想知道|比较一下|看看|在))*"
    r"(?P<city>[\u4e00-\u9fff]{2,10}?)(?:市)?(?:的)?(?=哪(?:一|几)?家|各(?:家|个)?门店|门店的)"
)
EXCLUDED_CITY = re.compile(
    r"当前|全部|所有|授权|可见|各个|各家|保修|报修|维修|面积|台数|规模|最|按|时间|目前|"
    r"月份?|季度|今天|昨天|前天|请|看看|想知道|比较"
)
HISTORY = re.compile(r"历史|去年|上(?:个)?月|前天|昨天|过去|近\d+[天月]|\d{4}年")
OTHER = re.compile(r"最小|最少|近\d+(?:天|周|月)|故障率|报修率|环比|同比|"
                   r"费用|成本|结算|重复报修|工单状态|工单时长|最急|逾期|完工|处理速度|功率|设备容量")
BY_DEVICE = re.compile(r"哪一?台|哪(?:一个|一部|几台|台)(?:设备|机器|资产)|每台|各台")


def measure_in(text):
    if "保修" in text and not WARRANTY_WORD.search(text):
        return REPAIRS if REPAIR_WORD.search(text) else AMBIGUOUS_REPAIR
    if WARRANTY_WORD.search(text):
        return WARRANTY
    if REPAIR_WORD.search(text):
        return REPAIRS
    if "面积" in text:
        return AREA
    if ASSET_WORD.search(text):
        return ASSETS
    return "missing"


def previous_target(prior, view, previous):
    for code in (prior.get("store_id"), prior.get("target")):
        if code and code.startswith("ST"):
            return code
    choices = {item["id"] for item in view.get("choices", []) if item["id"].startswith("ST")}
    if len(choices) == 1:
        return next(iter(choices))
    selected = set(previous.get("typed_refs", {}).get("stores", []))
    if len(selected) == 1:
        return next(iter(selected))
    if view.get("total") == 1:
        return next((item["id"] for item in view.get("items", []) if item["id"].startswith("ST")), None)
    return None


def city_in(text):
    found = DIRECT_CITY.search(text)
    if found and not (store_city.NON_CITY.search(found["city"]) or EXCLUDED_CITY.search(found["city"])):
        return found["city"]
    return None


def match(text, previous=None, *, semantic=None):
    previous = previous or {}
    semantic = semantic or {}
    prior = previous.get("spec") or previous.get("knowledge", {}).get("spec", {})
    view = previous.get("view") or previous.get("knowledge", {}).get("view", {})
    text = re.sub(r"\s+", "", text).strip("？?。！!，,")
    if not text or HUMAN_ONLY.search(text) or FAULT_WRITE.search(text) or OTHER.search(text):
        return None
    continuing = prior.get("intent") == INTENT
    city = prior.get("city") if continuing or prior.get("intent") == "stores" else None
    scope = prior.get("scope_store_ids", view.get("scope_store_ids")) if continuing or city else None
    measure_answer = continuing and MEASURE_ANSWER.fullmatch(text)
    named_answer = continuing and prior.get("missing") == "store" and NAMED.fullmatch(
        re.sub(r"^(?:就看|只看|就|选|是|我指的是)", "", text)
    )

    mode = None
    metric = measure_in(text)
    direct_city = city_in(text) if LARGEST.search(text) else None
    if measure_answer or named_answer:
        mode = prior["mode"]
        if named_answer:
            metric = prior["metric"]
        elif metric == AMBIGUOUS_REPAIR:
            metric = WARRANTY
    elif ALLOCATION.search(text) and (ASSET_WORD.search(text) or continuing) and (STORE.search(text) or continuing):
        mode, metric = "allocation", ASSETS
    elif BENCHMARK.search(text) and ASSET_WORD.search(text) and (STORE.search(text) or continuing or ASSET_MEASURE.search(text)):
        mode, metric = "benchmark", ASSETS
    elif LARGEST.search(text) and (city or continuing or metric == AMBIGUOUS_REPAIR or "规模" in text or "面积" in text or direct_city):
        if not (STORE.search(text) or city or continuing or metric == AMBIGUOUS_REPAIR):
            return None
        mode = "largest"
        if metric == AMBIGUOUS_REPAIR and (
            prior.get("metric") in (REPAIRS, REPORTS) or prior.get("intent") in ("orders", "repairs", "repair_ranking")
        ):
            metric = REPAIRS
    elif semantic.get("mode") in MODES and semantic.get("metric") in METRICS:
        mode, metric = semantic["mode"], semantic["metric"]
        if measure_in(text) == AMBIGUOUS_REPAIR and not continuing:
            metric = AMBIGUOUS_REPAIR
    if not mode:
        return None
    if mode == "largest" and not STORE.search(text) and (
        BY_DEVICE.search(text) or prior.get("group_by") == "equipment"
    ):
        return None
    if mode == "largest" and not measure_answer and not named_answer and direct_city and direct_city != city:
        city, scope = direct_city, None
    periods = [name for name, pattern in PERIODS if re.search(pattern, text)]
    spec = {"intent": INTENT, "mode": mode, "metric": metric}
    if city:
        spec["city"] = city
    if scope is not None:
        spec["scope_store_ids"] = scope
    if periods:
        spec["period"] = periods[0]
    elif (continuing or prior.get("intent") in ("orders", "repairs", "repair_ranking")) and prior.get("period"):
        spec["period"] = prior["period"]
    if (ASSET_MEASURE.search(text) or metric == ASSETS) and HISTORY.search(text):
        spec["historic_assets"] = True

    if mode != "largest":
        can_name = bool(NAMED.search(GROUP.sub(" ", text))) or semantic.get("target") == "named"
        indicated = POINTED.search(text) or PEER_STORES.search(text) or semantic.get("target") == "previous"
        if named_answer or can_name:
            spec["target_question"] = text
        elif (indicated or not GROUP.search(text) and (continuing or prior.get("store_id") or prior.get("target"))) and (
            code := previous_target(prior, view, previous)
        ):
            spec["store_id"] = code
        elif indicated or mode == "allocation":
            spec["missing"] = "store"
    return spec


def named_stores(text, stores):
    codes = [code.upper() for code in entities(text) if code.upper().startswith("ST")]
    remaining = PEER_STORES.sub(" ", text)
    for name in sorted({store["name"] for store in stores}, key=len, reverse=True):
        pattern = re.compile(f"({NAME_LEADIN.pattern})" + re.escape(name))
        if pattern.search(remaining):
            codes.extend(store["id"] for store in stores if store["name"] == name)
            remaining = pattern.sub(r"\1 ", remaining)
    visible_ids = {store["id"] for store in stores}
    unique = list(dict.fromkeys(codes))
    remaining = re.sub(r"ST\d+[A-Za-z0-9_-]*", " ", remaining, flags=re.IGNORECASE)
    if len(unique) == 1 and unique[0] in visible_ids and not NAMED.search(GROUP.sub(" ", remaining)):
        return unique[0]
    return None


def finish(spec, view):
    reply = view.pop("text")
    references = view.pop("references")
    view["spec"] = spec
    return reply, view, references


def unavailable(spec, heading, *, clarification=False, refs=()):
    view = result(spec, [], "stores", heading, str, references=refs)
    if clarification:
        view["requires_clarification"] = True
    return finish(spec, view)


def repair_ranking(db, actor, spec, stores, scope_label):
    repair_spec = {
        "intent": "repair_ranking", "metric": REPORTS, "group_by": "store",
        "selection": "ties", "period": spec.get("period"),
    }
    facts = fetch_repair_facts(db, actor, repair_spec)
    store_ids = {store["id"] for store in stores}
    scoped = {
        **facts,
        "stores": [store for store in facts["stores"] if store["id"] in store_ids],
        "orders": [order for order in facts["orders"] if order["store_id"] in store_ids],
    }
    view = summarize_repair_facts(repair_spec, scoped)
    view["text"] = f"在{scope_label}，" + view["text"]
    view["basis"] = view.pop("evidence", [])
    return finish(spec, view)


def asset_comparison(db, actor, spec, stores, target, scope_label):
    store_ids = {store["id"] for store in stores}
    assets = {
        row["id"]: row for row in business.list_equipment(db, actor) if row["store_id"] in store_ids
    }
    categories = defaultdict(Counter)
    for row in assets.values():
        categories[row["store_id"]][row["category"]] += 1
    counts = {code: sum(categories[code].values()) for code in store_ids}
    ranked = sorted(stores, key=lambda store: (-counts[store["id"]], store["id"]))
    size = len(ranked)
    middle = median(counts.values())

    def label(store):
        return f"{store['name']}（{store['id']}） · {counts[store['id']]} 台"

    choices = []
    if target:
        code = target["id"]
        count = counts[code]
        types = "、".join(f"{name} {n} 台" for name, n in categories[code].most_common())
        heading = f"{target['name']}（{code}）当前台账登记设备 {count} 台。"
        if types:
            heading += f"设备构成有{types}。"
        if size > 1:
            rank = 1 + sum(n > count for n in counts.values())
            ties = sum(n == count for n in counts.values())
            position = f"并列第 {rank} 位（共 {ties} 家）" if ties > 1 else f"第 {rank} 位"
            difference = count - middle
            relation = (
                f"比中位数{'高' if difference > 0 else '低'} {abs(difference):g} 台"
                if difference else "与中位数相同"
            )
            heading += f"在{scope_label}的 {size} 家门店中排{position}。中位数 {middle:g} 台，{relation}。"
        else:
            heading += f"{scope_label}只有这家门店，暂无法做跨店比较。"
        if spec["mode"] == "allocation":
            heading += "设备台账记录了数量和类别，当前可查资料未提供这家店的配比决策依据。"
        selected = ranked
    elif spec["mode"] == "largest":
        first = ranked[0]
        count = counts[first["id"]]
        selected = [store for store in ranked if counts[store["id"]] == count]
        if size == 1:
            heading = f"{scope_label}只有{first['name']}（{first['id']}）这家门店，登记设备 {count} 台，暂无法做跨店比较。"
        elif len(selected) > 1:
            heading = f"在{scope_label}的 {size} 家门店中，{len(selected)} 家设备数并列最多，每家 {count} 台。"
        else:
            heading = f"在{scope_label}的 {size} 家门店中，{first['name']}（{first['id']}）的设备数最多，共 {count} 台。"
        choices = [{"kind": "stores", "id": store["id"], "label": label(store)} for store in selected]
    else:
        selected = ranked
        if size == 1:
            heading = f"{scope_label}只有{ranked[0]['name']}（{ranked[0]['id']}）这家门店，登记设备 {middle:g} 台，暂无法做跨店比较。"
        else:
            heading = (
                f"在{scope_label}的 {size} 家门店中，登记设备从 {min(counts.values())} 到 "
                f"{max(counts.values())} 台，中位数 {middle:g} 台。"
            )

    view = result(spec, selected, "stores", heading, label, references=[*sorted(store_ids), *assets])
    for row in view["items"]:
        row["count"] = counts[row["id"]]
    if (target and size == 1) or (not target and len(selected) == 1):
        view["text"] = heading
    sources = [row for row in assets.values() if not target or row["store_id"] == target["id"]]
    view["sources"] = [
        {"kind": "equipment", "id": row["id"], "label": f"{row['id']} · {row['category']}"}
        for row in sources[:PAGE_SIZE]
    ]
    view["source_total"] = len(sources)
    view["choices"] = choices
    view["basis"] = [
        f"使用当前设备台账，按设备编号去重，比较{scope_label}的 {size} 家授权门店。",
        "同一设备数量记并列名次，零登记设备的授权门店也计入分布。",
    ]
    return finish(spec, view)


def answer(db, actor, spec):
    actor = actor_by_id(db, actor.id)
    spec = dict(spec)
    scope_label = f"{spec['city']}当前授权范围" if spec.get("city") else "当前授权范围"
    previous_ids = spec.get("scope_store_ids")
    stores = [
        store for store in business.list_stores(db, actor)
        if (previous_ids is None or store["id"] in previous_ids)
        and (not spec.get("city") or store_city.address_in_city(store["address"], spec["city"]))
    ]
    stores_by_id = {store["id"]: store for store in stores}
    spec["scope_store_ids"] = list(stores_by_id)
    target_question = spec.pop("target_question", None)
    if target_question:
        code = named_stores(target_question, stores)
        if not code:
            spec["missing"] = "store"
            return unavailable(
                spec, f"{scope_label}内找不到唯一的指定门店。请提供要比较的门店名称或编号。",
                clarification=True, refs=stores_by_id if previous_ids is not None else (),
            )
        spec["store_id"] = code
    target = stores_by_id.get(spec.get("store_id"))
    if spec.get("store_id") and not target:
        spec.pop("store_id")
        spec["missing"] = "store"
    if spec.get("missing") == "store":
        return unavailable(spec, f"你想比较{scope_label}内的哪家门店？请提供名称或编号。",
                           clarification=True, refs=stores_by_id)
    metric = spec["metric"]
    if metric == "missing":
        return unavailable(
            spec, f"你想按哪个指标比较{scope_label}内的门店？是营业面积、设备数，还是报修工单数？",
            clarification=True, refs=stores_by_id,
        )
    if metric == AMBIGUOUS_REPAIR:
        return unavailable(
            spec, "这里的“保修”是指报修工单数，还是设备保修或维保情况？可回复“报修”或“保修”。",
            clarification=True, refs=stores_by_id,
        )
    if metric == AREA:
        return unavailable(spec, f"{scope_label}使用的门店台账未接入营业面积，暂无法按面积比较。可回复“按设备数”。",
                           refs=stores_by_id)
    if metric == WARRANTY:
        return unavailable(spec, WARRANTY_UNAVAILABLE,
                           refs=stores_by_id)
    if not stores:
        return unavailable(spec, f"{scope_label}内没有可比较的门店。")
    if metric == REPAIRS:
        return repair_ranking(db, actor, spec, stores, scope_label)
    if spec.get("historic_assets"):
        return unavailable(spec, "当前设备台账只有最新登记数据，暂无法按所问历史时间比较设备数。",
                           refs=stores_by_id)
    return asset_comparison(db, actor, spec, stores, target, scope_label)
