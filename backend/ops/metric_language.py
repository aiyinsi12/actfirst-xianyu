"""Bounded read-only grammar for the measures offered by regional analytics."""

import re

from ops.chat_plan import entities, entity_kind
from ops.read_intent import ASC, FAULT_WORD, RANK_COUNT, Clarify, number
from ops.metric_registry import REGISTRY

TREND = re.compile(r"趋势|走势|逐月|每个?月分别|按月|月度变化|(?:近|过去)(?:六|6)个?(?:自然)?月|(?:近|过去)半年|monthly|trend|six months", re.I)
COMPARE = re.compile(r"环比|较上月|比上月|对比|相比|增长|下降|变化|month.over.month", re.I)
RANK = re.compile(r"排名|排行|排个序|最多|最少|最高|最低|前[一二两三四五六七八九十\d]|分门店|各门店|按门店|哪一?家|which (?:store|vendor)", re.I)
MONTH = re.compile(r"上个?月|本月|这个?月|当月|(?:last|this) month", re.I)
DRILL = re.compile(r"明细|下钻|来源|原始记录|原单|依据|哪[些几]笔|哪些费用项|为什么")
PAGE = re.compile(r"(上一页|下一页|上页|下页)[。！]?")
ANALYSIS = re.compile(r"经营分析|经营情况|门店对比")
COUNT = re.compile(r"数量|总数|统计|总量|合计|多少|几[家台张项次单]|任务数|工单数")
MUTATION = re.compile(r"帮我催|帮我派|催一下|帮我报修|代办|帮我审批|派工给|创建|发布|直接结算|代签|提交读数|发起|修改|删除")
UNSUPPORTED = re.compile(r"同比|(?:近|过去)\s*(?![六6]个?月)[\d一二两三四五六七八九十]+(?:天|个?月|年)|去年|今年|季度|上周|本周|下个?月|今天|昨天|\d{4}[-年]|last year|quarter|year.over.year", re.I)
METRIC_WORDS = (
    ("fault_rate", FAULT_WORD.pattern),
    ("vendor", r"(?:服务商|供应商|外包).{0,12}(?:按期|准时|履约)|履约率|按期完工率|on.time"),
    ("spend", r"费用|结算|花费|花了|支出|开销|维修费|spend|expense"),
    ("repeat", r"(?:重复|反复)报修|repeat repair"),
    ("open_overdue", r"(?:当前|现在|仍然?|尚未|未完工|积压).{0,10}(?:逾期|超时)|(?:逾期|超时).{0,8}(?:未完工|未完成|未结|积压)"),
    ("overdue", r"超时|逾期|overdue"),
    ("inspection_abnormal", r"(?:巡检|应检|首检|初检).{0,12}(?:异常|超限)|异常巡检|abnormal inspection"),
    ("inspection_due", r"应(?:巡)?检|巡检|inspections?"),
    ("maintenance_completed", r"(?:维保|保养).{0,12}(?:完成|提交|执行了)|(?:完成|已提交|已执行).{0,7}(?:维保|保养)|maintenance completed"),
    ("maintenance_due", r"维保|保养|maintenance"),
    ("repairs", r"报修|维修工单|维修单|工单|repair requests?|work orders?"),
    ("equipment", r"设备|资产|equipment|devices?"),
    ("stores", r"门店|店铺|几家店|stores?"),
)


def measure(text):
    return next((code for code, pattern in METRIC_WORDS if re.search(pattern, text, re.I)), None)


def match(text, previous):
    text = text.strip()
    prior = previous.get("intent") == "analytics"
    metric = measure(text)
    page = PAGE.fullmatch(text)
    if MUTATION.search(text) or any(entity_kind(i) != "ST" for i in entities(text)):
        return None
    if metric == "spend" and not (COMPARE.search(text) or TREND.search(text) or ANALYSIS.search(text)) and (
        re.search(r"未结算|预占|待结算|哪一?笔|单笔|花了多少钱|哪一?家店.{0,4}花费最多", text)
    ):
        return None
    follow = prior and bool(page or DRILL.search(text) or TREND.search(text) or COMPARE.search(text)
                            or re.fullmatch(r"(?:那|那么|只看|看看|换到|换成|再看)?.{0,18}(?:店|ST\d+|本月|上月|上个月|这个月|环比|呢)[？?。！!]*", text, re.I)
                            or MONTH.search(text) and metric)
    if follow or ANALYSIS.search(text):
        return follow, page
    if metric and (TREND.search(text) or COMPARE.search(text)):
        return False, None
    if metric == "repairs" and MONTH.search(text) and re.search(r"有效(?:维修|报修|工单)|报修工单(?:数量|数|总量)", text):
        return False, None
    if metric in {"inspection_due", "inspection_abnormal", "maintenance_due", "maintenance_completed"}:
        if (MONTH.search(text) and re.search(r"到期|应检|应巡检|首次|首检|异常|已完成|已提交", text)) or (
            COUNT.search(text) and re.search(r"应检|应巡检|首次异常|已提交", text)
        ):
            return False, None
    if metric in {"overdue", "repeat", "inspection_due", "inspection_abnormal", "maintenance_due",
                  "maintenance_completed", "vendor", "open_overdue", "spend"}:
        if metric == "vendor" or (RANK.search(text) and metric != "spend") or (
            MONTH.search(text) and (COUNT.search(text) or metric in {"spend", "repeat", "overdue"})
        ) or (metric == "open_overdue" and COUNT.search(text)):
            return False, None
    if metric in {"stores", "equipment"} and MONTH.search(text) and COUNT.search(text):
        return False, None
    return None


def make_spec(text, previous, follow, page):
    prior = previous if follow else {}
    code = measure(text)
    # A store named in a follow-up establishes a scope, not a new metric.
    if code == "stores" and follow and not re.search(r"门店数|多少家|几家|门店总", text):
        code = None
    if not code and not prior.get("metric"):
        raise Clarify("想查看哪个经营指标？可以指定已结算费用、报修工单数、巡检异常数或服务商按期完工率。")
    code = code or prior["metric"]
    if (UNSUPPORTED.search(text) or
        (re.search(r"率|占比|\brate\b", text, re.I) and code not in {"fault_rate", "vendor"}
         and not re.search(r"环比(?:增长|变化)?率", text))):
        raise Clarify("当前支持本月、上月环比和最近六个上海自然月的趋势。请指定已登记的指标和期间。")
    if code == "fault_rate" and re.search(r"运行时|小时|开机|停机|operating hours", text, re.I):
        raise Clarify("现有口径为不同报修设备数除以当前登记设备数。缺少设备运行时长记录。")
    if re.search(r"按(?:设备(?:编号|分组|排名)|负责人|工程师|类别)|哪(?:台|位)|各品类|制冷|冷柜|配电箱|空调|按周|按日|逐日|按天", text):
        raise Clarify("该月度指标可按授权门店汇总，服务商按期完工率还可按服务商查看。请指定门店或汇总范围。")
    period = "previous" if re.search(r"上个月|上月|last month", text, re.I) else "current" if MONTH.search(text) else prior.get("period", "current")
    if COMPARE.search(text) and re.search("比上月|较上月|本月", text):
        period = "current"
    if DRILL.search(text):
        mode = "detail"
    elif TREND.search(text):
        mode = "trend"
    elif RANK.search(text):
        mode = "ranking"
    elif MONTH.search(text) or COMPARE.search(text):
        mode = "summary" if prior.get("mode") == "trend" else prior.get("mode", "summary")
    else:
        mode = prior.get("mode", "summary")
    if REGISTRY[code].snapshot and (period != "current" or mode == "trend" or COMPARE.search(text)):
        raise Clarify(REGISTRY[code].rule + " 可以查看当前值，或改查期间有效报修工单数。")
    limit = RANK_COUNT.search(text)
    if limit and not 1 <= number(limit[1]) <= 999:
        raise Clarify("请指定 1 到 999 之间的排名数量。")
    explicit_rank = RANK.search(text)
    group_by = ("vendor" if re.search(r"哪(?:一?家|个)(?:外包)?(?:服务商|供应商)|按(?:服务商|供应商)|各(?:服务商|供应商)|(?:服务商|供应商).{0,12}(?:排行|排名)", text)
                else "store" if explicit_rank else prior.get("group_by", "store"))
    if group_by == "vendor" and code != "vendor":
        raise Clarify("该指标支持按门店比较。服务商维度可查按期完工率。")
    return dict(intent="analytics", metric=code, period=period, mode=mode, group_by=group_by,
                least=bool(ASC.search(text)) if explicit_rank else prior.get("least", False),
                limit=number(limit[1]) if limit else None if explicit_rank else prior.get("limit"),
                extreme=bool(re.search("最[高低多少]|哪一?家", text)) if explicit_rank else prior.get("extreme", False),
                by_change=bool(re.search(r"(?:变化|增加|减少|增长|下降).{0,3}最[大多少]", text)) if explicit_rank else prior.get("by_change", False),
                page=max(0, prior.get("page", 0) + (1 if page[1].startswith("下") else -1)) if page else 0)
