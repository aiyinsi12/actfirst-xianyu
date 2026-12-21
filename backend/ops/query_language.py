"""Resolve read-only questions to a constrained business query. Entity IDs never come from Ollama."""

import re

from ops import query_period

from ops.chat_plan import HUMAN_ONLY, QUESTION, entities, entity_kind, explicit_command, ollama_answer
from ops.read_intent import (
    Clarify,
    COLLOQUIAL_REPAIR,
    COMPLETIONS,
    EQUIPMENT_WORD,
    PERIODS,
    OTHER_MEASURES,
    RANKINGS,
    REGROUP,
    SHOP_GROUP,
    TIMING,
    answering_ranking,
    number,
    store_comparison,
)


_UNCHECKED = object()
ORDINAL = re.compile(r"第\s*(十|[一二两三四五六七八九]|\d{1,3})\s*(?:台|笔|个|单|张|家|项|条)")
FOLLOW = re.compile(
    r"只(?:想)?(?:看|要|算)|(?:别|不)换店|改(?:看|查|算)|换[成到]|切[到换]|其中|这些|[这那][一几]?[台张笔家]|它|该设备|该工单|该店|最急|优先|哪笔|的呢"
)
RELATIVE_TARGET = re.compile(r"它|[这那](?:一)?[台张笔]|该工单")
STORE_CHANGE = re.compile(
    r"换[到成]|切(?:到|换到?)|(?:^|[，。]\s*)(?:换|改[看查])(?=[^，。！？?]{1,18}(?:那边|那家|这家|店|ST\d))"
)
STORE_REFERENCE = re.compile(r"(?:这|那|该)家(?:店)?|该店|本店|(?:别|不)换店")
OTHER_STORE = re.compile(r"另一家|另外一家")
STORE_ORDINAL = re.compile(r"^(?:请|那|就|我选|先|选|看|查|是)*\s*(?:第\s*)?([一二两三四五六七八九]|\d+)(?:\s*家(?:店)?)?[吧呢。？！?！\s]*$")
ADDRESS_WORD = re.compile(r"[\u4e00-\u9fff]{2,12}(?:商区|商圈|路|街|大道|广场)")
ORDER_OPEN = r"未结(?!算)|没修好|未修好|在修|没关|未关|处理中|未完成|没修完|没完结|积压|没完工|尚未完工|没(?:有)?(?:弄妥|弄好|搞定|处理完|收尾)"
ORDER_BLOCKER = re.compile(r"卡在|(?:为什么|为何|怎么).{0,12}(?:没修好|未修好|没完工|未完工|拖着|没弄好|没搞定)")
CREATED_REPORTS = re.compile(r"报修|报障|新(?:开|来|进|增|建)|进了")
COMPLETED_MAINTENANCE = re.compile(r"修好|完工|(?<![报保])修了|完成维修|(?:做完|完成).{0,10}维修")
COUNT_QUANTITY = re.compile(r"多少|几[台单张次笔]")
REPORT_AMOUNT = re.compile(r"多少|几[个单张次笔条起份]|数量|单数|总数")
COUNTED_REPORTS = re.compile(
    r"(?:多少|几)\s*(?:个|单|张|次|笔|条|起|份)?\s*(?:新增的?|新建的?)?\s*(?:报修|报障|保修)"
    r"|(?:报修|报障|保修)(?:工?单子?)?\s*(?:了|有|共|总计|总共|一共|新增){0,3}\s*(?:多少|几\s*[个单张次笔条起份])"
    r"|(?:报修|报障)(?:工?单)?(?:子)?(?:的)?(?:总数|数量|单数)"
)
WARRANTY_COVERAGE = re.compile(
    r"保修期|质保|保修(?:范围|承诺|条款|覆盖|政策|服务|的(?:设备|机器|资产))"
    r"|(?:还|仍|尚)在保修|(?:仍|尚)在保|(?:保修|质保).{0,6}(?:到期|过期)"
    r"|保修.{0,4}(?:多久|多长时间|多少(?:天|年|个月)|几(?:天|年|个月))"
)
SERVICE_SUBJECT = re.compile(r"保修|质保|报修|报障|师傅|上门|不制冷")
SERVICE_QUANTITY = re.compile(r"多少|几(?:个|单|张|笔|回|次|起|件|趟|年|天|台|人)|总数|数量|单数")
OTHER_COUNT_UNIT = re.compile(r"(?:几|多少)\s*(?:台|人|名|位|趟|元|小时|分钟|种|家)|(?:上门|出勤)(?:的)?(?:次数|趟数)")
COUNT_PROMPT = "你想统计报修工单，还是查询设备保修情况？可回复“报修工单”或“设备保修”。"
FEE_WORD = re.compile(r"费用|多少钱|花了|花费|支出|结算|预占|入账|维修费|修理费|维修开支|开销|已(?:经)?付(?:掉|过|款)")
GUIDE = re.compile(
    r"怎么|怎样|如何|谁|哪[个位种]岗位|流程|步骤|权限|材料|资料|条件|规则|指南|(?:需要|准备)(?:什么|哪些)|能不能|怎么办|接下来|该.*做|退回.*后"
)
TOPICS = (
    ("approve_quote", r"报价|加价|询价"),
    ("verify", r"验收"),
    ("inspect", r"巡检|复查"),
    ("settle", r"结算|入账|对账"),
    ("dispatch", r"派工|指派"),
    ("report", r"报修|报障|建单|上报故障"),
)
FILTERS = [
    ("open", ORDER_OPEN),
    ("overdue", r"逾期|超时"),
    ("urgent", r"紧急"),
    ("abnormal", r"异常|超标|复查.{0,4}(没|未|不)过|未销项"),
    ("due", r"没做|未做|未检|应检|待检|没检|未巡|待巡|没巡"),
    ("reserved", r"预占|冻结"),
    ("pending", r"待结算|未结算|待入账"),
    ("settled", r"已结算|已入账|已花|花了|花费|支出|已(?:经)?付(?:掉|过|款)"),
    ("closed", r"已(?:经)?关[闭单]|已修好"),
    ("awaiting_acceptance", r"待验收|等待验收"),
    ("passed", r"已合格|巡检合格"),
    ("resolved", r"已销项|复查合格"),
]
QUERIES = ("stores", "equipment", "orders", "repairs", "reminders", "inspections", "fees", "guide")
GENERIC_SHOP = re.compile(
    r"门店|店铺|(?:^|哪一?[家个间]|每家|各家?|所有|可见|的)(?:分店|商店)|(?:我们|本|我|该|这家|那家|哪家|哪一?个|哪一?间|每家|哪些|几家|多少家|所有|各|各家|这几家|管的|所辖的|家)店|(?:看看|看下|看一下)店里"
)
GENERIC_BRANCH = re.compile(
    r"(?:这些|这几家|那家|这家|别的|[哪那这]个|哪一?家|哪些|(?:多少|几)(?:家)?|每家|各家?|所有|全部(?:授权)?|"
    r"目前|现在|当前(?:授权)?|可见|授权范围内|区域内|辖区内|全区|本区|(?:本|这|上(?:一)?)(?:周|星期|礼拜)|今天|本月|上月|这个月|上个月|过去一周|并列|"
    r"(?:前|第)?[一二两三四五六七八九十\d]+家|(?:先|再)?(?:查|看|统计)(?:一?下)?|按|的)"
    r"(?:门店|分店|网点)"
)
NAMED_BRANCH = re.compile(r"[\u4e00-\u9fffA-Za-z0-9](?:门店|分店|网点)")


def classify(text, metric):
    enums = {
        "intent": [*QUERIES, "unknown"],
        "status": ["none", *[key for key, _ in FILTERS]],
        "period": ["none", *[key for key, _ in PERIODS]],
        "sort": ["none", "priority", "largest"],
        "topic": ["none", "report", "verify", "approve_quote", "rework", "settle", "inspect", "dispatch"],
    }
    result = ollama_answer(
        [
            {
                "role": "system",
                "content": "你是连锁门店运维系统的中文语义分类器，把口语换成台账查询。选择最接近的业务类型。"
                "stores 分店、铺子、网点、分号名录；equipment 家当、机器、硬件、设施或资产盘点；orders 未完工单和待修队列；"
                "repairs 过去修过的记录；reminders 催单历史；inspections 日常点检；fees 花出去的钱、账、开支及支付；"
                "guide 遇到故障该怎么走手续、谁负责。完全无关才选 unknown。status/period/sort/topic 没有说明就填 none；"
                "发生机器故障问办理手续用 guide/report。",
            },
            {"role": "user", "content": text[:800]},
        ],
        think=False,
        schema={
            "type": "object",
            "properties": {key: {"type": "string", "enum": options} for key, options in enums.items()},
            "required": list(enums),
        },
        record=metric,
        agent="query",
    )
    if result.get("intent") not in QUERIES:
        return {}
    return {k: result[k] for k, allowed in enums.items()
            if result.get(k) in allowed and result[k] not in ("none", "unknown")}


def procedure_topic(text):
    if not GUIDE.search(text):
        return None
    if re.search(r"退回返修|验收退回|加价.{0,5}驳回|驳回.{0,5}加价", text):
        return "rework"
    if re.search(r"修过|报修过|哪家店|谁花", text):
        return None
    return next((topic for topic, pattern in TOPICS if re.search(pattern, text)), None)


def report_count_question(text):
    return bool(
        not (WARRANTY_COVERAGE.search(text) or OTHER_COUNT_UNIT.search(text) or FEE_WORD.search(text))
        and any("保修" not in match[0] for match in COUNTED_REPORTS.finditer(text))
    )


def service_count_candidate(text):
    """Only a quantity and a service topic enter the read-only disambiguator."""
    if not SERVICE_QUANTITY.search(text) or not (SERVICE_SUBJECT.search(text) or COLLOQUIAL_REPAIR.search(text)):
        return False
    if FEE_WORD.search(text) or COMPLETED_MAINTENANCE.search(text):
        return False
    if SHOP_GROUP.search(text) or OTHER_MEASURES.search(text) and not WARRANTY_COVERAGE.search(text):
        return False
    if re.search(r"最多|最少|排名|排行|对比|比较|哪台|几家|几位|几名|几种|翻译|区别|举例|维修(?:工)?单", text):
        return False
    return all(entity_kind(code) == "ST" for code in entities(text))


def service_count_choice(text, previous):
    if previous.get("missing") != "service_count_meaning":
        return None
    answer = text.strip(" 。？！!?")
    if re.fullmatch(r"(?:我指的是|我说的是|是|查|看)?(?:报修|报障)(?:工单|单|次数|单数)?", answer):
        return "reports"
    if re.fullmatch(r"(?:我指的是|我说的是|是|查|看)?(?:设备)?(?:质保|保修)(?:情况|范围|期限)?", answer):
        return "warranty"
    return None


def service_count_meaning(text, previous, metric):
    if WARRANTY_COVERAGE.search(text):
        return "warranty"
    if report_count_question(text):
        return "reports"
    labels = ["reports", "warranty", "other", "unclear"]
    from_prior = previous.get("intent") == "orders" and previous.get("count_reports") is True
    result = ollama_answer(
        [
            {"role": "system", "content": (
                "按用户想数的对象分类。reports：登记、收到、上报的故障事项；不要求出现‘报修’二字。"
                "例如‘店里接到多少条机器坏掉的反馈’数的是报修事项，选 reports。"
                "warranty：设备享有的产品保障。other：明确在数上门趟数、设备数、人数等其他指标。"
                "unclear：不知道在数哪一类。区分登记录入的故障件数和工程师实际到场次数。"
                "时间本身不能证明保修是报修的错字。只选择标签，不提供数据。"
            )},
            {"role": "user", "content": f"上轮是否查询报修单数：{bool(from_prior)}\n本轮原文：{text}"},
        ],
        think=False, schema={"type": "object", "properties": {"meaning": {"type": "string", "enum": labels}},
                             "required": ["meaning"], "additionalProperties": False},
        record=metric, agent="query",
    )
    label = result.get("meaning")
    if OTHER_COUNT_UNIT.search(text) and label != "warranty":
        return "other"
    if "保修" in text and not from_prior and not re.search(r"故障|登记|报障|报修|工单|上报|受理|保障|覆盖|在保", text):
        return "unclear"
    return label if label in labels else "unclear"


def infer_intent(text):
    if report_count_question(text) or re.search(r"报修单|报障单|报(?:了|修了)?(?:几|多少)(?:张|单)|报修.{0,4}(?:几|多少)(?:张|单)|(?:几|多少)(?:张|单).{0,3}报修|多少报修", text):
        return "orders", None
    if COUNT_QUANTITY.search(text) and COMPLETED_MAINTENANCE.search(text) or re.search(r"(?:多少|几)(?:台|张|单|次)?.{0,8}(?:修好了|完工了|完成了)", text):
        return "orders", None
    if re.search(r"报修|报障", text) and re.search(r"了没|过没|过吗|成功没|有没有|了[吗么]", text):
        return "repairs", None
    if re.search(r"派工|指派", text) and re.search(r"了没|过没|过吗|成功没|有没有|了[吗么]", text):
        return "guide", "dispatch"
    if re.search(r"坏|故障|不制冷|故障灯|停机", text) and re.search(
        r"怎么办|怎么处理|如何处理|怎样处理", text
    ):
        return "guide", "report"
    if re.search(r"催办|催过|催单|催了|跟催", text):
        return "reminders", None
    if topic := procedure_topic(text):
        return "guide", topic
    if re.search(
        r"修过|维修过|修没修|报修过|维修历史|维修记录|报修记录|维修次数|修了几次|维修履历|上次维修|最近.{0,4}维修",
        text,
    ):
        return "repairs", None
    if FEE_WORD.search(text):
        return "fees", None
    if re.search(r"巡检|复查|应检|漏检|点检", text):
        return "inspections", None
    if re.search(r"工单|维修单|报修单|最急|派过工|待派工", text) or re.search(ORDER_OPEN, text) and re.search(r"修|这几张|单", text):
        return "orders", None
    if re.search(r"设备|资产|冷柜|冷库|收银|空调|制冷|用电|风幕柜|机组|配电箱|新风机|电源|卧柜", text):
        return "equipment", None
    if re.search(r"门店|哪些店|几家店|哪几家|辖区.*店|管.*店|店铺", text):
        return "stores", None
    return None, None


def matched_stores(text, shops, ids=()):
    return [
        shop for shop in shops
        if shop["id"] in ids
        or shop["name"] in text
        or (shop["name"].endswith("店") and len(shop["name"]) >= 3 and shop["name"][:-1] in text)
    ]


def unmatched_store(text, shops, *, compound_only=False):
    remaining = text
    for shop in shops:
        name = shop["name"]
        remaining = remaining.replace(name, " ")
        if name.endswith("店"):
            remaining = re.sub(
                re.escape(name[:-1]) + r"(?:门店|分店|网点)", " ", remaining
            )
    remaining = re.sub(r"(?:别|不)换店", " ", remaining)
    remaining = GENERIC_BRANCH.sub(" ", remaining)
    return bool(
        NAMED_BRANCH.search(remaining)
        or not compound_only
        and re.search(r"[\u4e00-\u9fffA-Za-z0-9]店(?!员|长|铺)", GENERIC_SHOP.sub(" ", remaining))
    )


def store_prompt(spec, shops, *, continuing=False):
    candidates = sorted(shops, key=lambda shop: shop["id"])
    labels = "\n".join(
        f"{i}. {shop['name']}（{shop['id']}）"
        + (f" · {shop['address']}" if shop.get("address") else "")
        for i, shop in enumerate(candidates, 1)
    )
    if continuing:
        focus = "未结工单" if spec.get("status") == "open" else "这个查询"
        prompt = f"已记下要查{focus}。还差门店，回复序号或编号即可。"
    else:
        prompt = "查到同名门店，你指哪一家？回复序号或门店编号即可。"
    return Clarify(
        prompt + "\n" + labels,
        {**spec, "missing": "store", "store_candidates": [shop["id"] for shop in candidates]},
    )


def resolve_query(text, previous, items, shops, names, metric, *, comparison=_UNCHECKED, result_total=None):
    """Return None for the established single-object, action or multi-object workflow."""
    text = re.sub(r"\s+", " ", text.strip()).replace("那些", "哪些")
    previous = previous or {}
    choice = service_count_choice(text, previous)
    if choice:
        text = previous["question"]
        previous = {k: v for k, v in previous.items() if k not in {"missing", "question"}}
    count_read = choice or (
        service_count_candidate(text) and not explicit_command(text) and not HUMAN_ONLY.search(text)
        and service_count_meaning(text, previous, metric)
    )
    if count_read == "warranty":
        from ops.store_comparison import WARRANTY_UNAVAILABLE
        raise Clarify(WARRANTY_UNAVAILABLE, keep_previous=False)
    if count_read in ("other", "unclear"):
        prompt = COUNT_PROMPT if "保修" in text or "质保" in text else (
            "你想统计登记的报修工单数吗？如果是，请回复“报修工单”；如果要查其他指标，请说明要数的对象。"
        )
        raise Clarify(prompt, {**previous, "missing": "service_count_meaning", "question": text})
    unique_result = len(items) == 1 and result_total in (None, 1)
    if count_read:
        comparison = None
    ranking = store_comparison(text, previous, metric) if comparison is _UNCHECKED else comparison
    if ranking and previous.get("missing") == "fault_group" and REGROUP.fullmatch(text):
        text = previous["question"] + " " + text
    if ranking and answering_ranking(text, previous) and previous.get("question"):
        text = previous["question"] + " " + text
    if previous.get("missing") == "ranking_measure" and re.fullmatch(r"(?:按|看|比较)?(?:维修)?(?:费用|花费|成本)[。？！?]?",text):
        text=previous.get("question","哪家最多")+" 维修费用"
    ids = entities(text)
    continued_period = query_period.corrected_period(text) if previous.get("intent") else None
    requested_period = continued_period or query_period.parse_period(text)
    time_follow = bool(continued_period or query_period.only_period(text))
    report_noun = bool(re.fullmatch(r"(?:看|查|统计)?(?:有效)?(?:报修|报障)(?:工)?单(?:子|数|数量)?[。？！?！]?", text))
    targets = [s for s in ids if entity_kind(s) in {"EQ", "WO", "IN", "CI"}]
    store_candidates = [
        shop for code in previous.get("store_candidates", ())
        for shop in shops if shop["id"] == code
    ]
    pending_store = previous.get("missing") == "store"
    selecting_store = pending_store and bool(previous.get("store_candidates"))
    ordinal_store = STORE_ORDINAL.fullmatch(text) if selecting_store else None
    if (
        len(targets) > 1
        or (not ranking and not report_noun and explicit_command(text))
        or (HUMAN_ONLY.search(text) and not QUESTION.search(text))
    ):
        return None
    page_cmd = re.fullmatch(r"(?:请|看)?(下一页|上一页|下页|上页|再来一页)[。！]?", text)
    if page_cmd:
        if not previous.get("intent"):
            raise Clarify("请先查询一份清单，再翻页。")
        step = -1 if page_cmd[1].startswith("上") else 1
        return {**previous, "page": max(0, previous.get("page", 0) + step)}
    ordinal = None if ordinal_store else ORDINAL.search(text)
    selected = None
    index_only = (
        re.fullmatch(r"(?:选择?|第)?\s*(十|[一二两三四五六七八九]|\d{1,3})[。]?", text) if items else None
    )
    if ordinal or index_only:
        idx = number((ordinal or index_only)[1]) - 1
        if not 0 <= idx < len(items):
            raise Clarify("当前页没有这个序号，请按本页显示的序号或原始编号选择。")
        selected = items[idx]["id"]
    intent, topic = ("orders", None) if count_read == "reports" else infer_intent(text)
    if ranking:
        intent = ranking["intent"]
    elif TIMING.search(text) and re.search(r"最[长短快慢]|排名|排行|排序", text):
        raise Clarify("目前支持比较报修工单数。工单耗时排行暂未提供。")
    if re.search(r"处理办法|处理建议|有啥办法", text) and re.search(r"坏|故障", text):
        intent = None
    fee_follow = (
        not ranking
        and previous.get("intent") == "fees"
        and re.search(r"哪笔|哪一笔|最大的一笔|最多的.*店", text)
    )
    if fee_follow:
        intent = "fees"
    # Preserve existing detail lookup, correction and analysis semantics for explicit IDs.
    if len(targets) == 1 and not ordinal:
        kind = entity_kind(targets[0])
        if text.strip("。 ") == targets[0] and not previous.get("missing"):
            return None
        if (kind, intent) in {
            ("WO", "orders"),
            ("IN", "inspections"),
            ("CI", "fees"),
            ("EQ", "equipment"),
        } and not GUIDE.search(text):
            return None
        if not intent and not previous.get("missing"):
            return None
    sort = (
        "largest"
        if re.search(r"最[大高贵]|最多|哪笔.*高", text)
        else ("priority" if re.search(r"最急|优先", text) else None)
    )
    if (
        intent == "fees"
        and sort == "largest"
        and SHOP_GROUP.search(text)
        and not re.search(r"一笔|哪笔|费用项|单笔", text)
    ):
        sort = "store_total"
    explicit_store = matched_stores(text, shops, ids)
    shop_ids = [i for i in ids if entity_kind(i) == "ST"]
    if any(i not in {s["id"] for s in shops} for i in shop_ids):
        raise Clarify("当前授权范围内找不到这家门店，请核对名称或编号。", previous if selecting_store else None)
    if ordinal_store:
        index = number(ordinal_store[1]) - 1
        if not 0 <= index < len(store_candidates):
            if store_candidates:
                raise store_prompt(previous, store_candidates)
            raise Clarify("原候选门店已不在当前授权范围，请重新指定门店。", keep_previous=False)
        explicit_store = [store_candidates[index]]
    elif selecting_store and not explicit_store:
        explicit_store = [
            shop for shop in store_candidates
            if any(part in text for part in ADDRESS_WORD.findall(shop.get("address", "")))
            or bool(shop.get("address") and shop["address"] in text)
        ]
    elif OTHER_STORE.search(text) and store_candidates and not explicit_store:
        alternatives = [shop for shop in store_candidates if shop["id"] != previous.get("store_id")]
        if len(alternatives) != 1:
            raise store_prompt(previous, alternatives or store_candidates)
        explicit_store = alternatives
    if time_follow and not previous.get("intent"):
        raise Clarify("这个期间想查什么？可以直接说“报修单数”或“已结算费用”。",
                      {**previous, "missing": "metric", "period": requested_period})
    status_follow = (
        intent == previous.get("intent") == "orders" and not explicit_store and not targets
        and not re.search(r"全区|全部门店|所有门店|当前所有|所有工单|(?:维修|报修|工)单", text)
        and bool(re.search(ORDER_OPEN, text) or ORDER_BLOCKER.search(text))
    )
    store_change = not time_follow and STORE_CHANGE.search(text) and (
        not ranking or explicit_store or "店" in text
    )
    follow = bool(
        ordinal
        or index_only
        or FOLLOW.search(text)
        or fee_follow
        or time_follow
        or status_follow
        or report_noun and previous.get("intent") == "orders"
        or store_change
        or selecting_store
        or OTHER_STORE.search(text) and explicit_store
        or previous.get("missing")
        and (targets or explicit_store)
    )
    if (
        previous
        and explicit_store
        and (store_change or previous.get("missing") == "store" or OTHER_STORE.search(text) or not intent and FOLLOW.search(text) or re.fullmatch(r"[\w\s]+店[。]?", text))
    ):
        intent = ranking["intent"] if ranking else previous.get("intent")
        follow = True
    if not intent and follow:
        intent = previous.get("intent")
    if previous.get("intent") in RANKINGS and not ranking:
        if previous["intent"] == "repair_ranking" and re.search(
            r"修了什么|修过什么|修了哪些|报了哪些|报了什么", text
        ):
            intent = "orders"
        elif re.search(r"只看|只算|只要", text) and EQUIPMENT_WORD.search(text) and not selected:
            intent, follow = previous["intent"], True
        elif selected and (not intent or intent in RANKINGS):
            intent = "orders" if previous["intent"] == "repair_ranking" else "equipment"
    if ordinal and selected and entity_kind(selected) == "EQ" and intent is None:
        intent = "equipment"
    if not intent and targets:
        return None
    if not ids and not intent and not follow:
        guessed = classify(text, metric)
        intent = guessed.get("intent")
        topic = guessed.get("topic")
        if not intent:
            if re.search(r"坏|故障", text):
                intent, topic = "guide", "report"
            else:
                raise Clarify("你想查设备、工单、巡检还是费用？也可以直接问“怎么报修”。")
    else:
        guessed = {}
    if not intent:
        raise Clarify("请先说明想查哪类业务，或提供当前清单中的编号。")
    # A qualifier for an explicit unknown store must never widen the search to the whole region.
    if unmatched_store(text, explicit_store) or (store_change and not explicit_store):
        raise Clarify(
            "当前授权范围内找不到指定门店，请提供可见门店的名称或编号。",
            {**(previous if follow else {}), "intent": intent, "period": requested_period or (previous.get("period") if follow else None), "missing": "store"},
        )
    spec = dict(previous) if follow and previous.get("intent") == intent else {}
    if (
        ranking
        and previous.get("intent") in ("equipment", "orders", "repairs", *RANKINGS)
        and (not EQUIPMENT_WORD.search(text) or previous.get("intent") == intent or intent == "fault_rate_ranking")
    ):
        for key in ("category", "term", "store_id", "period", "status"):
            if key == "status" and previous.get("metric") != ranking["metric"]:
                continue
            if previous.get(key) and (key != "period" or intent in ("repair_ranking", "fault_rate_ranking")):
                spec[key] = previous[key]
    spec.pop("missing", None)
    spec.update(intent=intent, page=0)
    whole_scope = re.search(r"全区|全部门店|所有门店|全部授权门店", text)
    if len(explicit_store) == 1:
        spec["store_id"] = explicit_store[0]["id"]
        spec.pop("store_ids", None)
        spec.pop("region_name", None)
        if store_change or spec["store_id"] != previous.get("store_id"):
            spec.pop("target", None)
    elif whole_scope:
        for key in ("store_id", "store_ids", "region_name", "target", "store_candidates"):
            spec.pop(key, None)
    elif previous.get("store_id") and (follow or STORE_REFERENCE.search(text)):
        spec["store_id"] = previous["store_id"]
    elif STORE_REFERENCE.search(text):
        retained = previous.get("store_ids") or (
            previous.get("stores", []) if previous.get("intent") == "analytics" else []
        )
        if len(retained) == 1:
            spec["store_id"] = retained[0]
    if not spec.get("store_id") and len(shops) == 1 and intent != "stores":
        spec["store_id"] = shops[0]["id"]
    if (
        previous.get("intent") in RANKINGS
        and previous.get("group_by", "store") == "store"
        and re.search(r"[这那]家|该(?:门)?店", text)
        and not selected
        and not explicit_store
    ):
        if not unique_result or entity_kind(items[0]["id"]) != "ST":
            raise Clarify("请提供上轮结果中的门店编号或本页序号。")
        spec["store_id"] = items[0]["id"]
    target = targets[0] if targets else selected
    if (
        not target
        and not (intent == "orders" and sort == "priority")
        and (
            RELATIVE_TARGET.search(text)
            or intent in {"repairs", "reminders", "guide"}
            and (re.search(r"该设备|那个", text) or text.startswith("最近修过"))
        )
    ):
        if unique_result:
            target = items[0]["id"]
        elif previous.get("target"):
            target = previous["target"]
        elif len(items) > 1:
            raise Clarify("你指清单中的哪一项？请用序号和问题一起说明，例如“第二台最近修过吗”。")
        else:
            raise Clarify(
                "你指哪一项？请提供设备、工单、巡检或费用项的原编号。", {**spec, "missing": "target"}
            )
    if target:
        spec["target"] = target
    if (
        previous.get("intent") == "repair_ranking"
        and intent == "orders"
        and (selected or re.search(r"[这那]家|该店|[这那]台|该设备", text))
    ):
        spec["valid_only"] = True
        if previous.get("metric") == COMPLETIONS:
            spec["completed_only"] = True
        for key in ("period", "status", "category", "term", "store_id"):
            if key in previous:
                spec.setdefault(key, previous[key])
    if intent == "guide":
        spec["topic"] = topic or previous.get("topic", "report")
    if ranking and len(query_period.mentioned_periods(text)) > 1:
        raise Clarify("这次排名要查哪个期间？", {**spec, "missing": "period"})
    if requested_period:
        spec["period"] = requested_period
    elif previous.get("missing") == "metric" and previous.get("period") and intent in {
        "orders", "repairs", "fees", "inspections", "repair_ranking", "fault_rate_ranking",
    }:
        spec["period"] = previous["period"]
    elif query_period.UNSUPPORTED.search(text):
        raise Clarify("请用具体日期区间描述要核对的时间。", {**spec, "missing": "period"})
    if intent == "orders":
        if count_read == "reports" or report_noun or report_count_question(text) or CREATED_REPORTS.search(text):
            spec["valid_only"] = True
            spec.pop("completed_only", None)
            spec.pop("completed_unit", None)
        if count_read == "reports" or report_noun or spec.get("valid_only") and REPORT_AMOUNT.search(text):
            spec["count_reports"] = True
        if COUNT_QUANTITY.search(text) and COMPLETED_MAINTENANCE.search(text) and not re.search(r"没|未|尚无", text):
            spec["completed_only"] = True
            spec.pop("status", None)
            spec.pop("completed_unit", None)
            if re.search(r"(?:多少|几)台", text):
                spec["completed_unit"] = "equipment"
            elif re.search(r"(?:多少|几)次", text):
                spec["completed_unit"] = "round"
        if ORDER_BLOCKER.search(text):
            spec["explain_open"] = True
            spec.setdefault("status", "open")
    for name, pattern in FILTERS:
        if re.search(pattern, text):
            spec["status"] = name
            break
    if intent == "orders" and re.search(r"最急|优先", text):
        spec.setdefault("status", "open")
    if intent == "orders" and re.search(r"待审批|待批报价|等审批", text):
        spec["status"] = "pending"
    if intent == "orders" and "紧急" in text:
        spec["priority"] = "urgent"
    if sort:
        spec["sort"] = sort
    if ranking:
        if ranking["selection"] == "all":
            spec.pop("limit", None)
        spec.update(ranking)
    if re.search(r"制冷|空调|用电|收银", text):
        spec["category"] = re.search(r"制冷|空调|用电|收银", text)[0]
    term = (
        next((x for x in sorted(set(names()), key=len, reverse=True) if x in text), None)
        if intent in {"equipment", *RANKINGS, "repairs", "inspections", "orders"}
        else None
    )
    if not term:
        term = next((x for x in ("冷柜", "冷库", "风幕柜", "配电箱") if x in text), None)
    if term:
        spec["term"] = term
    if intent == "fault_rate_ranking" and previous.get("intent") in RANKINGS and re.search(r"其中|这几家|这些店", text) and not explicit_store:
        if unique_result and entity_kind(items[0]["id"]) == "ST":
            spec["store_id"] = items[0]["id"]
        else:
            raise Clarify("请指定要比较的门店编号，或回复“全部授权门店的故障率排名”。")
    if intent == "fault_rate_ranking" and "全部授权门店" in text and not explicit_store:
        spec.pop("store_id", None)
    if not term and re.search("只看|只要", text) and "category" in spec:
        spec.pop("term", None)
    for k in ("status", "period", "sort"):
        if k in guessed:
            spec.setdefault(k, guessed[k])
    if len(explicit_store) > 1:
        spec.pop("store_id", None)
        raise store_prompt(spec, explicit_store)
    if pending_store and not explicit_store and previous.get("intent") == intent and not whole_scope:
        if store_candidates:
            raise store_prompt(spec, store_candidates, continuing=True)
        raise Clarify("还需要门店名称或编号，才能继续按这个范围查。", {**spec, "missing": "store"})
    if (
        not spec.get("store_id")
        and not (spec.get("target") or "").startswith("ST")
        and STORE_REFERENCE.search(text)
        and len(shops) > 1
    ):
        raise Clarify(
            "你指哪家店？可选：" + "、".join(s["name"] for s in shops) + "。", {**spec, "missing": "store"}
        )
    return spec
