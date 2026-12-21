"""Identify read-only comparisons before routing a question to a business ledger."""

import re

from ops.chat_plan import HUMAN_ONLY, QUESTION, entities, entity_kind, explicit_command, ollama_answer


class Clarify(ValueError):
    def __init__(self, message, spec=None, *, keep_previous=True):
        super().__init__(message)
        self.spec = spec
        self.keep_previous = keep_previous


def number(word):
    if word.isdecimal():
        return int(word)
    word = word.replace("两", "二")
    if "十" in word:
        tens, units = word.split("十", 1)
        return (number(tens) if tens else 1) * 10 + (number(units) if units else 0)
    return "〇一二三四五六七八九".index(word)


INVENTORY = "equipment_count"
REPORTS = "valid_work_order_count"
COMPLETIONS = "completed_round_count"
FAULT_RATE = "reported_equipment_share"
FAULT_WORD = re.compile(r"(?:故障|报修|报障)(?:发生)?率|(?:故障|报修)设备占比|\b(?:fault|failure) rate\b", re.I)
FAULT_WRITE = re.compile(r"派工|催办|催单|指派|创建工单|建单|删除|审批|批准|发布|执行计划|修改权限")
UNSUPPORTED_RATIO = re.compile(r"修复率|返修率|复发率|完成率|利润率|增长率|开机率|停机率|可用率|损耗率")
COMPLETION_WORD = re.compile(r"维?修(?:理)?完成|完成维修|(?:维修)?完工|修完|修好次数")
RANKINGS = {"equipment_ranking", "repair_ranking", "fault_rate_ranking"}
EQUIPMENT_WORD = re.compile(
    r"设备|资产|机器|机子|冷柜|冷库|风幕柜|配电箱|制冷|空调|收银|用电|equipment|devices?|assets?", re.I
)
SHOP_WORD = re.compile(
    r"门店|店铺|分店|网点|分号|铺子|哪一?家|哪(?:一?个|间)店|各店|每家|家店|商店|店里|stores?|shops?|branches|branch",
    re.I,
)
EQUIPMENT_GROUP = re.compile(
    r"哪(?:一?[台部]|些|一?个)(?:机器|设备|资产|冷柜|空调)|哪一?台|每台|各台|按设备|分设备|[前后]\s*[\d一二三四五六七八九十]+台|which (?:device|asset|machine)",
    re.I,
)
SHOP_GROUP = re.compile(
    r"哪一?家|哪(?:一?[个间]|些)(?:门?店|网点|分店|铺子)|每家|各店|各门店|按门店|分门店|[前后]\s*[\d一二三四五六七八九十]+家|which (?:store|shop|branch)",
    re.I,
)
REPORT_WORD = re.compile(
    r"报修|报障|工单|维修(?:单|次数|记录|请求)|报了?.{0,2}故障|故障(?:数|次数|报得)|repair requests?|work orders?|service calls?",
    re.I,
)
COLLOQUIAL_REPAIR = re.compile(
    r"叫.{0,5}(?:师傅|维修)|(?:师傅|维修人员).{0,4}(?:上门|跑)|找.{0,4}(?:人|师傅).{0,3}修|喊.{0,4}维修|送修|叫修|报单|出(?:故障|毛病|问题)|坏|维修|修理|故障"
)
OTHER_MEASURES = re.compile(
    r"维保|保养|巡检|复查|派工|催(?:单|办)|审批|费用|花费|花钱|花了|开销|开支|多少钱|支出|结算|报价|金额|"
    r"维修费|成本|用时|耗时|时长|多久|速度|最快|最慢|效率|超时|逾期|按期|及时|履约|环比|同比|增长|"
    r"重复报修|反复报修|返修|故障率|报修率|完成率|修复率|服务商|供应商|spend|cost|price|overdue|repeat",
    re.I,
)
TIMING = re.compile(
    r"时长|耗时|用时|等待时间|维修时间|修好.{0,3}(?:最快|最慢)|响应速度|处理速度|报修.{0,8}(?:最快|最慢|最长|最短)"
)
RANK_COUNT = re.compile(
    r"(?:前|后|倒数|top|bottom)\s*(\d+|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])(?:\s*[家名位台])?",
    re.I,
)
ASC = re.compile(
    r"最少|最低|最小|最不(?:常|频繁)|最少见|从少到多|由少到多|从低到高|升序|倒数|后\s*[\d一二三四五六七八九十]|bottom|fewest|least|lowest",
    re.I,
)
EXTREME = re.compile(
    r"最[多少高低大小忙]|最不?(?:频繁|频密|经常|常)|频率最高|最爱|高发|第一(?![家台张笔个位条])|居首|垫底|榜首|首位|most|fewest|least",
    re.I,
)
ORDERING = re.compile(
    r"排名|排行|排序|排个[序名]|从多到少|从少到多|由多到少|由少到多|从高到低|从低到高|降序|升序|rank(?:ing)?",
    re.I,
)
TIES = re.compile(r"并列|同样多|其他几家|其余门店|tied|ties", re.I)
ONE = re.compile(
    r"(?:给我|只[要看给选]|任选|挑|选|推荐)\s*(?:其中)?[一1][家个台]|[一1]家.*[一1]家|just one|only one|one (?:store|shop)",
    re.I,
)
RANK_ANSWER = re.compile(
    r"(?:那就|我想|就|要|看|按|比较|按的是|算|是|指的是)*(?:报修|工单|设备|资产|门店|维修)"
    r"(?:工单|数量|台数|次数|数|量|分组|比较)*[吧呢的。？！!?]*"
)
REGROUP = re.compile(r"(?:那|那么)?(?:按|换成按|改按)(设备|门店)(?:分组|排名|比较|统计)?(?:呢)?[？?。]?")
GROUPED = re.compile(r"各(?:家|个)?(?:门?店|网点|设备)|每(?:家|台)|按(?:门店|设备)")
PERIODS = [
    ("last_month", r"上个自然月|上个月|上月|(?i:\blast month\b)"),
    ("month", r"(?:本|这个)自然月|这个月|本月|当月|这月|(?i:\bthis month\b)"),
    ("yesterday", "昨天|昨日"),
    ("today", "今天|今日|当天"),
]


def semantic_measure(text, metric):
    """Ask the local model for one allowed measure. The caller grounds it in the utterance."""
    measures = {"报修次数": REPORTS, "设备数量": INVENTORY, "其他": "unknown"}
    result = ollama_answer(
        [
            {
                "role": "system",
                "content": "选择问题所描述的业务量。让维修工处理故障、找师傅上门均属于报修，"
                "问哪个地方常找人来修就选报修次数。拥有多少机器、家当、硬件就选设备数量。"
                "费用、人手等其他指标选其他。",
            },
            {"role": "user", "content": text[:800]},
        ],
        think=False,
        schema={
            "type": "object",
            "properties": {"measure": {"type": "string", "enum": list(measures)}},
            "required": ["measure"],
            "additionalProperties": False,
        },
        record=metric,
        agent="query",
    )
    return measures.get(result.get("measure"))


def ranking_is_command(text):
    # A leading 报修 can also be a noun modifying the following count or superlative.
    return explicit_command(text) and not re.match(
        r"^(?:报修|报障)(?:工单|次数|数量|量|数|单)?(?:最|排|居|由|从|前|后)", text
    )


def answering_ranking(text, previous):
    return previous.get("missing") in ("ranking_measure", "ranking_group") and RANK_ANSWER.fullmatch(
        text.strip()
    )


def ranking_selection(text, prior, keep_selection, grouped):
    limit = RANK_COUNT.search(text)
    extreme = EXTREME.search(text)
    ordering = ORDERING.search(text)
    if limit:
        count = number(limit[1])
        if not 1 <= count <= 999:
            raise Clarify("请指定 1 到 999 之间的排名数量。")
        selection = {"selection": "limit", "limit": count}
    elif ONE.search(text):
        selection = {"selection": "limit", "limit": 1}
    elif (ordering or grouped) and not extreme:
        selection = {"selection": "all"}
    elif keep_selection:
        selection = {k: prior[k] for k in ("limit", "selection") if k in prior}
    else:
        selection = {"selection": "ties", "limit": 1}
    sort = "ascending" if ASC.search(text) or "垫底" in text else "descending"
    if not (extreme or limit or ordering or grouped):
        sort = prior.get("sort", sort)
    return {"sort": sort, **selection}


def store_comparison(text, previous, metric):
    """Resolve group, measure and selection for ledger rankings, without resolving entities."""
    prior = previous or {}
    prior_rank = prior.get("intent") in RANKINGS
    if FAULT_WORD.search(text):
        if FAULT_WRITE.search(text):
            raise Clarify("请将故障率查询与业务办理分开发送。", keep_previous=False)
        if EQUIPMENT_GROUP.search(text) or any(entity_kind(i) != "ST" for i in entities(text)):
            raise Clarify("故障率按门店统计。比较单台设备可以问“哪台设备报修次数最多”。", keep_previous=False)
        if re.search(r"环比|同比|增长|下降|运行时|每小时|每千小时", text):
            raise Clarify("目前支持按门店比较报修设备占比。请指定门店和统计期间。", keep_previous=False)
        if not (SHOP_WORD.search(text) or any(entity_kind(i) == "ST" for i in entities(text))
                or "店" in text or prior.get("group_by") == "store"
                or prior.get("intent") in ("stores", "equipment_ranking") or prior.get("store_id")):
            raise Clarify("要按门店比较故障率吗？可回复“按门店”。",
                          {"missing": "fault_group", "question": text})
        return {**ranking_selection(text, {}, False, False), "intent": "fault_rate_ranking",
                "metric": FAULT_RATE, "group_by": "store"}
    if prior.get("missing") == "fault_group" and REGROUP.fullmatch(text.strip()):
        if "设备" in text:
            raise Clarify("目前支持按门店比较报修设备占比。")
        return store_comparison(prior["question"] + " 按门店", {}, metric)
    if UNSUPPORTED_RATIO.search(text) or (
        "率" in text and not re.search(r"频率|效率|履约率|按期(?:完工)?率|及时率", text)
    ):
        raise Clarify("当前没有这个比率的统计口径。可以比较门店故障率、设备数或有效报修工单数。", keep_previous=False)
    pending = answering_ranking(text, prior)
    regroup = prior.get("intent") == "repair_ranking" and REGROUP.fullmatch(text.strip())
    if (not pending and ranking_is_command(text)) or (HUMAN_ONLY.search(text) and not QUESTION.search(text)):
        return None
    targets = [entity_kind(i) for i in entities(text) if entity_kind(i) != "ST"]
    if OTHER_MEASURES.search(text) or len(targets) > 1 or any(kind != "EQ" for kind in targets):
        return None
    limit = RANK_COUNT.search(text)
    extreme = EXTREME.search(text)
    ordering = ORDERING.search(text)
    tied, one = TIES.search(text), ONE.search(text)
    shop, equipment = SHOP_WORD.search(text), EQUIPMENT_WORD.search(text)
    by_asset, by_shop = EQUIPMENT_GROUP.search(text), SHOP_GROUP.search(text)
    completed = COMPLETION_WORD.search(text)
    repair = REPORT_WORD.search(text) or completed
    grouped = (
        (repair or equipment)
        and GROUPED.search(text)
        and re.search(r"多少|几[张单台]|数量|次数|单数|台数|对比", text)
    )
    switch = prior_rank and re.fullmatch(r"(?:那|那么|改看|换成|再看|改按)?(?:报修次数|工单数|设备数[量]?|设备台数|维修完成次数)(?:呢|呢？|吗|[？?。])?[？?。]?", text)
    if not (limit or extreme or ordering or grouped or (prior_rank and (one or tied)) or pending or regroup or switch):
        return None
    repair_cue = COLLOQUIAL_REPAIR.search(text)
    inventory_cue = re.search(r"家当|硬件|设施|器材", text)
    # Ranking words in questions about one named object, e.g. its most recent repair,
    # do not establish a grouping. The owning domain handles the same words in its context.
    if not (
        shop
        or equipment
        or by_asset
        or by_shop
        or prior_rank
        or pending
        or prior.get("intent") == "equipment"
        or repair
    ):
        return None
    if prior.get("intent") in ("fees", "maintenance", "analytics", "dispatch_center") and not (
        repair or repair_cue or equipment or inventory_cue
    ):
        return None
    if completed:
        measure = COMPLETIONS
    elif regroup:
        measure = prior.get("metric", REPORTS)
    elif repair:
        measure = REPORTS
    elif repair_cue or inventory_cue:
        grounded = REPORTS if repair_cue else INVENTORY
        label = semantic_measure(text, metric)
        # An unavailable model can still handle explicit requests to call a repairperson.
        offline = re.search(r"叫.{0,4}师傅.{0,4}上门|叫修|送修|找.{0,4}师傅修", text)
        measure = grounded if label == grounded or (not label and offline) else None
    elif equipment and (
        shop or limit or switch or prior.get("intent") in ("equipment", "equipment_ranking") or pending
    ):
        measure = prior.get("metric") if pending and prior.get("missing") == "ranking_group" else INVENTORY
    elif prior_rank and not (one or tied or regroup or re.fullmatch(
        r"(?:那|那么|其中)?(?:哪一?[家个台]|哪个门店|哪家店)(?:的)?最[高低多少大小][呢？?。]*", text
    ) or RANK_COUNT.fullmatch(text.strip("。？? "))):
        raise Clarify("想按哪个指标比较？可以指定设备数、报修次数、故障率或维修费用。", keep_previous=False)
    elif prior_rank or pending:
        measure = prior.get("metric") or (INVENTORY if prior.get("intent") == "equipment_ranking" else None)
    elif prior.get("intent") in ("orders", "repairs", "equipment"):
        measure = INVENTORY if prior["intent"] == "equipment" else REPORTS
    else:
        measure = None

    if by_asset and measure != INVENTORY:
        group = "equipment"
    elif shop or by_shop or measure == INVENTORY:
        group = "store"
    elif equipment and measure in (REPORTS, COMPLETIONS):
        group = "equipment"
    else:
        group = prior.get("group_by") or ("store" if prior.get("intent") == "equipment_ranking" else None)
    spec = ranking_selection(text, prior, pending or regroup, grouped)
    if group:
        spec["group_by"] = group
    if measure:
        spec["metric"] = measure
    if not measure or not group or (measure == INVENTORY and group != "store"):
        # Re-resolve the original user-supplied store and time qualifiers on clarification.
        # This also rechecks authorization if the actor's scope changes between turns.
        spec["question"] = prior["question"] if pending and "question" in prior else text
        if not measure or measure == INVENTORY:
            raise Clarify(
                "你想比较设备数、报修工单数，还是维修费用？", {**spec, "missing": "ranking_measure"}
            )
        raise Clarify("你想按门店还是按设备比较报修工单数？", {**spec, "missing": "ranking_group"})
    intent = {REPORTS: "repair_ranking", COMPLETIONS: "repair_ranking",
              INVENTORY: "equipment_ranking", FAULT_RATE: "fault_rate_ranking"}[measure]
    return {**spec, "intent": intent}
