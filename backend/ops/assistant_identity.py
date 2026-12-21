"""Recognize conversational turns without presenting them to a business tool."""

import re
from datetime import date, timedelta

from ops import business, core
from ops.chat_trace import step
from ops.knowledge_data import CHINA_OFFSET, ROLES, result
from ops.read_intent import number

EXAMPLES = {
    "clerk": "“这家店有哪些设备”“我的报修单到哪一步了”",
    "manager": "“门店有哪些待验收工单”“本月哪些巡检异常”",
    "regional": "“上月哪家门店故障率最高”“列出当前需要催办的工单”",
    "dispatcher": "“当前有哪些超时工单”“哪家门店报修最多”",
    "vendor": "“我负责哪些工单”“这些工单里哪些已超时”",
    "technician": "“有哪些待处理的工单”“这台设备最近修了什么”",
    "finance": "“上月已结算费用是多少”“哪家门店维修费用最高”",
    "admin": "“哪家门店设备最多”“上月哪家门店故障率最高”",
}

CALENDAR_OFFSETS = {
    "今天": 0, "今日": 0, "今儿": 0, "今儿个": 0, "今个儿": 0, "现在": 0, "当前": 0,
    "昨天": -1, "昨日": -1, "昨儿": -1, "昨儿个": -1, "昨个儿": -1,
    "明天": 1, "明日": 1, "明儿": 1, "明儿个": 1, "明个儿": 1,
    "前天": -2, "后天": 2, "大前天": -3, "大后天": 3,
}
CALENDAR_DAY = re.compile(
    r"^(?:([0-9]{1,4}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])天(前|后)"
    r"|(" + "|".join(sorted(CALENDAR_OFFSETS, key=len, reverse=True)) + r"))"
)
CALENDAR_CLOCK = re.compile(
    r"^(?:按(?:照)?|用|根据|以)?(北京(?:这边|那边|当地)?(?:的)?(?:时间|时钟|日历)|"
    r"(?:业务|演示)(?:时钟|时间|日历))(?:为准|来看|下|里|的)?"
)
CLOCK_QUESTION = re.compile(
    r"(?:(?:现在|当前)?(?:是)?(?:几点(?:钟)?|什么时间)|(?:现在|当前)时间(?:是(?:多少|几点))?)(?:了|呢)?"
)
DATE_QUESTION = r"(?:[哪几何多少]+年)?(?:[几多少]月)?(?:[几哪]号|多少号|几日|哪一天|哪天|什么日子|什么日期|日期(?:是什么|是几号)?)"
WEEKDAY_QUESTION = r"(?:星期|礼拜|周)(?:几|多少)"
CALENDAR_DATE = re.compile(rf"(?:的|是|是个)?({DATE_QUESTION}|{WEEKDAY_QUESTION})(?:(?:和|以及|也是|是)?({DATE_QUESTION}|{WEEKDAY_QUESTION}))?")
WEEKDAYS = "一二三四五六日"


def calendar_intent(phrase, previous):
    phrase = re.sub(r"(?:了|呀|啊|呢|吗|来着)+$", "", phrase)
    followup = re.match(r"^(?:那么|那(?!天)|再告诉我)", phrase)
    if followup:
        phrase = phrase[followup.end():]
    source = CALENDAR_CLOCK.match(phrase)
    if source:
        clock = "beijing" if source[1].startswith("北京") else "business"
        phrase = phrase[source.end():]
    else:
        clock = "beijing"
    same_day = phrase.startswith(("那天", "当天"))
    if same_day:
        if not previous or "offset" not in previous:
            return None
        phrase = phrase[2:]
    day = CALENDAR_DAY.match(phrase)
    offset = previous.get("offset", 0) if previous and not day and not source else 0
    if day:
        offset = CALENDAR_OFFSETS[day[3]] if day[3] else number(day[1]) * (-1 if day[2] == "前" else 1)
        phrase = phrase[day.end():]
    question = CALENDAR_DATE.fullmatch(phrase)
    if question:
        modes = {"weekday" if re.fullmatch(WEEKDAY_QUESTION, part) else "date" for part in question.groups() if part}
        display = "both" if len(modes) == 2 else modes.pop()
    elif previous and not phrase and day:
        display = previous.get("display", "date")
        if display == "time":
            display = "date"
    else:
        return None
    if previous and not source and (followup or same_day or not day or not phrase):
        clock = previous.get("clock", clock)
    goal = {"intent": "calendar", "clock": clock, "offset": offset, "display": display}
    if previous and not day and not source and previous.get("date"):
        goal["date"] = previous["date"]
    return goal


def conversational_intent(text, previous=None):
    # Match the complete utterance: a greeting prefix must not swallow a business request.
    phrase = re.sub(r"[\s，,、。？?！!.]+", "", text.casefold())
    phrase = re.sub(r"^(?:请问一下|请问|我想知道|(?:我)?想问(?:一下|下)?|麻烦(?:问一下|告诉我))", "", phrase)
    if source := CALENDAR_CLOCK.match(phrase):
        remainder = phrase[source.end():]
        bare_clock = remainder in ("", "呢") and source[1].endswith(("时间", "时钟"))
        if bare_clock or CLOCK_QUESTION.fullmatch(remainder):
            return "current_time" if source[1].startswith("北京") else "business_time"
    if CLOCK_QUESTION.fullmatch(phrase):
        return "current_time"
    if goal := calendar_intent(phrase, previous):
        return goal
    if re.fullmatch(r"(?:你好|您好|嗨|哈喽|早上好|下午好|晚上好|hello|hi)", phrase):
        return "greeting"
    if re.fullmatch(
        r"(?:谢谢你?|多谢|辛苦了|感谢|thankyou|thanks)(?:啦|了|哈)?", phrase
    ):
        return "thanks"
    phrase = re.sub(r"^(?:你好|您好|嗨|hello)", "", phrase)
    if re.fullmatch(
        r"你(?:到底)?是谁(?:呀|啊|呢)?(?:你能做什么)?|你叫什么(?:名字)?|你是什么助手|你是做什么的|介绍(?:一下|下)你自己|whoareyou",
        phrase,
    ):
        return "assistant_identity"
    if re.fullmatch(
        r"[你我](?:都)?(?:能|会|可以)(?:帮我)?(?:做|干|办|查)(?:些)?什么|你有什么功能|怎么用(?:你|这个助手)|使用帮助|whatcanyoudo",
        phrase,
    ):
        return "assistant_help"
    if re.fullmatch(
        r"(?:你|我|助手)(?:可以|能|能不能|可不可以|有没有权限)(?:帮我)?(?:派工|派单)(?:吗|么|呢)?",
        phrase,
    ):
        return "dispatch_help"
    if re.fullmatch(
        r"我是谁(?:[呀啊呢])?|我(?:现在|当前)?是什么(?:岗位|角色)|我的(?:角色|岗位)是什么|whoami",
        phrase,
    ):
        return "user_identity"
    if re.fullmatch(
        r"(?:我是谁|我的岗位是什么)(?:以及|和|还有)?(?:我)?(?:能|可以查看|能查看|有权限看|能看|负责|管辖)(?:哪些|哪几家)门店",
        phrase,
    ):
        return "user_scope"
    return None


def conversational_answer(db, actor, intent):
    role = ROLES.get(actor.role, "运维岗位")
    examples = EXAMPLES.get(actor.role, "“有哪些设备”“怎么报修”")
    goal = intent if isinstance(intent, dict) else None
    if goal:
        intent = goal["intent"]
    steps = [
        step(
            "识别对话意图",
            {
                "greeting": "问候",
                "thanks": "致谢",
                "assistant_identity": "助手身份",
                "assistant_help": "助手用法",
                "dispatch_help": "派工权限说明",
                "user_identity": "当前账号身份",
                "user_scope": "当前账号与授权门店",
                "current_time": "当前北京时间",
                "business_time": "演示业务时间",
                "calendar": "业务日历" if goal and goal["clock"] == "business" else "北京时间日历",
            }[intent],
        )
    ]
    context = {"intent": intent, "steps": steps, "calls": []}
    if intent in ("current_time", "business_time"):
        business_clock = intent == "business_time"
        now = core.now_business(db) if business_clock else core.real_now()
        local = now + CHINA_OFFSET
        timestamp = local.strftime("%Y年%m月%d日 %H:%M")
        label = "当前业务时间" if business_clock else "现在是北京时间"
        context["calendar"] = {
            "intent": "calendar", "clock": "business" if business_clock else "beijing", "offset": 0,
            "display": "time", "date": local.date().isoformat(),
        }
        return f"{label} {timestamp}。", context
    if goal:
        business_clock = goal["clock"] == "business"
        if goal.get("date"):
            day = date.fromisoformat(goal["date"])
        else:
            now = core.now_business(db) if business_clock else core.real_now()
            day = (now + CHINA_OFFSET).date() + timedelta(days=goal["offset"])
        values = []
        if goal["display"] in ("date", "both"):
            values.append(day.strftime("%Y年%m月%d日"))
        if goal["display"] in ("weekday", "both"):
            values.append("星期" + WEEKDAYS[day.weekday()])
        context["calendar"] = {**goal, "date": day.isoformat()}
        label = "按业务时间" if business_clock else "按北京时间"
        return label + "，" + "，".join(values) + "。", context
    if intent == "thanks":
        return "不客气。", context
    if intent in ("user_identity", "user_scope"):
        reply = f"你当前以{role}身份登录，账号显示名为{actor.name}。"
        if intent == "user_scope":
            stores = business.list_stores(db, actor)
            spec = {"intent": "stores", "page": 0}
            view = result(
                spec,
                stores,
                "stores",
                reply + f" 当前可见 {len(stores)} 家门店。",
                lambda s: f"{s['name']}（{s['id']}）",
            )
            reply = view.pop("text")
            context["query_refs"] = view.pop("references")
            context["knowledge"] = {"spec": spec, "view": view}
            context["calls"] = [
                {
                    "action": "query_stores",
                    "agent": "inventory",
                    "status": "DONE",
                    "target": "当前授权范围",
                    "filters": spec,
                    "receipt_id": None,
                }
            ]
            steps.append(step("读取授权门店", f"当前账号可见 {len(stores)} 家门店。"))
        return reply, context
    if intent == "dispatch_help":
        if actor.role in ("regional", "dispatcher"):
            return (
                f"你的岗位是{role}，可以通过助手派工。请提供工单编号和派工要求，核对计划中的工单与人员后确认办理。",
                context,
            )
        return (
            f"你的岗位是{role}。派工由区域调度或区域负责人办理，你可以先查询授权范围内的工单进度。",
            context,
        )
    greeting = "你好！" if intent == "greeting" else ""
    return f"{greeting}我是门店运维协作助手。你可以直接问我{examples}。", context
