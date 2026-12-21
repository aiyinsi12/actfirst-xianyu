"""Translate short follow-ups into bounded queries on the Tainan public case ledger."""

import re
from datetime import date, timedelta

from ops import public_dispatch as ledger, query_period
from ops.core import now_business
from ops.read_intent import number

INTENT = "public_dispatch"
ACTION = "query_public_dispatch"
SIMPLIFY = str.maketrans(
    "臺區東門學鎮營將軍關廟鹽龍歸後內燈盞號誌紅綠顯車動態僅換幾類單辦結錄筆個這點開報時間詢務環貓體馬業導檢頁們嗎礙寧場所連續毀損樹傾溝蓋寬頻線壞調標鬆脫騎樓舉發佔場違規氣質髒亂棄運廣幟園遺難遊蕩隻華電桿補響無機",
    "台区东门学镇营将军关庙盐龙归后内灯盏号志红绿显车动态仅换几类单办结录笔个这点开报时间询务环猫体马业导检页们吗碍宁场所连续毁损树倾沟盖宽频线坏调标松脱骑楼举发占场违规气质脏乱弃运广帜园遗难游荡只华电杆补响无机",
)
DISTRICTS = """七股區 下營區 中西區 仁德區 佳里區 六甲區 北區 北門區 南化區 南區 善化區
大內區 學甲區 安南區 安定區 安平區 官田區 將軍區 山上區 左鎮區 後壁區 新化區 新市區 新營區 東區
東山區 柳營區 楠西區 歸仁區 永康區 玉井區 白河區 西港區 關廟區 鹽水區 麻豆區 龍崎區 不分區""".split()
CATEGORIES = "工務類 公用事業類 交通類 水利類 動保類 環保類 警政類".split()
DISTRICT_NAMES = {}
for district in DISTRICTS:
    name = district.translate(SIMPLIFY)
    DISTRICT_NAMES[name] = district
    if len(name) > 2:
        DISTRICT_NAMES[name[:-1]] = district
DISTRICT_WORD = re.compile("|".join(sorted(DISTRICT_NAMES, key=len, reverse=True)))
RETURN_TOPIC = re.compile(r"(?:回到|回头看|接着|继续|说回|回顾).{0,16}(?:台南|公开派工)|(?:刚才|之前|前面).{0,8}(?:台南|公开派工)")
EXPLICIT = re.compile(
    r"(?:公开|开放)(?:的)?(?:派工|案件|案号|台账)|1999(?:专线|热线|派工|案件)"
)
CITY_TOPIC = re.compile(
    r"派工|案件|案号|路灯|街灯|号志|信号灯|红绿灯|公车|公交|坑洞|1999|公开数据|公开资料|台账|除管"
)
INTERNAL = re.compile(r"鲜域|门店|滨江店|冷柜|工单\s*WO-|\b(?:WO-|EQ\d|ST\d)", re.I)
WRITE = re.compile(
    r"催|派给|重新派|转派|派个|下单|帮我报修|提交报修|取消|关单|结掉|帮我结案|确认结案|修改|删除|验收"
)
MORE = re.compile(r"上一页|下一页|下页|上页|翻页|继续列")
FOLLOW = re.compile(
    r"只看|换成|换到|全市|路灯|交通灯|号志|信号灯|跑马灯|显示屏|公交|催|派工|原单|原案|案号|这条|这一条|第[一二三四五六七八九十\d]|分别|明细|几件|多少|来源|除管|修好|结案|全部|口径|办理行|条数|费用|金额|时限|设备编号|SLA|列表|哪几|查一下|刚才|查不到|坑洞|下一页|上一页",
    re.I,
)
CAL_MONTH = re.compile(
    r"(?<![\d一二三四五六七八九十])(?:(\d{4})年\s*)?(\d{1,2}|[一二三四五六七八九十]{1,3})月份?|(?<!\d)(\d{4})[-/](\d{1,2})(?![\d/-])"
)
FACILITIES = {
    "street_lamp": r"路灯|街灯",
    "transit_display": r"跑马灯|公交.*(?:显示|LED)|公车.*(?:LED|显示)",
    "signal": r"号志|红绿灯|(?:交通)?信号灯|交通灯",
}
UNAVAILABLE = re.compile(
    r"费用|维修费|金额|花了多少|SLA|时限|超时|逾期|设备编号|设备号|故障率|修好|完工|修复|验收",
    re.I,
)


def norm(text):
    text = text.translate(SIMPLIFY)
    text = re.sub(r"(?<=[\d一二三四五六七八九十])\s+(?=[年月日号天周])", "", text)
    return re.sub(r"(?<=[年月])\s+(?=[\d一二三四五六七八九十])", "", text)


def matches(text, previous=None):
    text = norm(text)
    if ledger.CASE_NO.search(text) or EXPLICIT.search(text) or RETURN_TOPIC.search(text):
        return True
    if INTERNAL.search(text):
        return False
    if "台南" in text and CITY_TOPIC.search(text):
        return True
    return bool(
        previous
        and (
            FOLLOW.search(text)
            or MORE.search(text)
            or WRITE.search(text)
            or query_period.only_period(text)
            or CAL_MONTH.search(text)
            or (isinstance(previous, dict) and previous.get("needs_item") and len(text) < 40)
            or DISTRICT_WORD.search(text)
        )
    )


def source_reply(text, social):
    """Respond to source-specific help and actions before running a ledger query."""
    if social in ("greeting", "assistant_identity", "assistant_help"):
        greeting = "你好！" if social == "greeting" else ""
        return greeting + "我是台南市 1999 热线公开派工助手。你可以问“10 月有多少路灯故障”，也可以给我一个公开案号查办理明细。"
    text = norm(text)
    if social == "dispatch_help" or re.fullmatch(r"(?:帮我|请|确认|继续|立即|提交|执行|一下|这笔|这单|办理|操作|催办|催单|催一下|派工|派单|报修|关单|[\s，。！？!?])+", text) and WRITE.search(text):
        return "台南市 1999 热线台账只读，本次未发起催办或派工。你可以提供案号查询承办机关和办理记录。"
    if social == "user_scope" or (INTERNAL.search(text) and not matches(text)):
        return "当前数据源是台南市 1999 热线。要查门店工单或设备，请在右上角选择“鲜域运维”。"
    return None


def time_filter(text, today, previous):
    token = query_period.parse_period(text)
    if token and token not in ("month", "last_month"):
        if token.startswith("rolling:"):
            days = int(token.split(":")[1])
            if not 1 <= days <= 366:
                raise ValueError("请选择 1 至 366 天。")
            start, end = today - timedelta(days=days - 1), today
        else:
            # The source only provides calendar days. Preserve both inclusive range endpoints.
            if token.startswith("range:"):
                first, last = token[6:].split("/")
                start = query_period._date(first, today)
                end = query_period._date(last, start)
            elif token in ("today", "yesterday"):
                start = end = today - timedelta(days=token == "yesterday")
            elif token in ("week", "last_week"):
                start = today - timedelta(
                    days=today.weekday() + (7 if token == "last_week" else 0)
                )
                end = today if token == "week" else start + timedelta(days=6)
            else:
                raise ValueError("请给出要查的年月或日期。")
        if end < start or (end - start).days > 3660:
            raise ValueError("请核对查询的起止日期。")
        return {"from": start.isoformat(), "to": end.isoformat()}
    if match := CAL_MONTH.search(text):
        year_text, month_text, iso_year, iso_month = match.groups()
        prior = previous.get("period") or previous.get("from")
        year = int(year_text or iso_year or (prior[:4] if prior else today.year))
        month = number(month_text or iso_month)
        return {"period": date(year, month, 1).strftime("%Y-%m")}
    if token in ("month", "last_month"):
        day = today if token == "month" else today.replace(day=1) - timedelta(days=1)
        return {"period": day.strftime("%Y-%m")}
    if re.search(r"去年|前年|季度|\d{4}年|(?:\d+|[一二三四五六七八九十]+)月", text):
        raise ValueError("请给出要查的年月或起止日期，例如 2026年10月。")
    return None


def filters(text, previous, today):
    spec = {**previous, "intent": INTENT, "page": 1}
    spec.pop("needs_item", None)
    pending = dict(spec.pop("pending_choices", {}))
    if match := ledger.CASE_NO.search(text):
        return dict(intent=INTENT, case_no=match[0].upper(), page=1)
    months = CAL_MONTH.findall(text)
    if len(months) > 1 and not (query_period.parse_period(text) or "").startswith("range:"):
        choices = []
        fallback_year = (previous.get("period") or today.isoformat())[:4]
        for year, month, iso_year, iso_month in months:
            fallback_year = year or iso_year or fallback_year
            choices.append(date(int(fallback_year), number(month or iso_month), 1).strftime("%Y-%m"))
        pending["period"] = list(dict.fromkeys(choices))
        for field in ("period", "from", "to", "case_no"):
            spec.pop(field, None)
    elif change := time_filter(text, today, previous):
        if months and "period" in pending and not (months[0][0] or months[0][2]):
            matched = [p for p in pending["period"] if p[5:] == change.get("period", "")[5:]]
            if len(matched) == 1:
                change["period"] = matched[0]
            elif len(matched) > 1:
                raise ValueError("两个年份中都有这个月，请写明年份和月份。")
        pending.pop("period", None)
        for field in ("period", "from", "to", "case_no"):
            spec.pop(field, None)
        spec.update(change)
    if re.search(r"全部(?:月份|时间)|所有月份|不限时间|所有期间", text):
        pending.pop("period", None)
        for field in ("period", "from", "to"):
            spec.pop(field, None)
    districts = list(dict.fromkeys(DISTRICT_NAMES[name] for name in DISTRICT_WORD.findall(text)))
    if len(districts) > 1:
        pending["district"] = districts
        spec.pop("district", None)
        spec.pop("case_no", None)
    elif districts:
        pending.pop("district", None)
        spec["district"] = districts[0]
        spec.pop("case_no", None)
    elif re.search(r"全市|全台南|所有区|不限区|各区合计", text):
        pending.pop("district", None)
        spec.pop("district", None)
    elif re.search(r"[\u4e00-\u9fff]区(?!间|域)", text):
        raise ValueError("这个区名没有对应的台南行政区，请给出完整区名。")
    facilities = [name for name, pattern in FACILITIES.items() if re.search(pattern, text, re.I)]
    if len(facilities) > 1:
        pending["facility"] = facilities
        for field in ("facility", "item", "category", "case_no"):
            spec.pop(field, None)
    elif facilities:
        pending.pop("facility", None)
        spec["facility"] = facilities[0]
        spec.pop("item", None)
        spec.pop("case_no", None)
        spec.pop("category", None)
    if "坑洞" in text and "人孔" not in text:
        spec["item"] = "路面坑洞"
        spec.pop("facility", None)
    if "路灯" in text:
        for amount, label in (
            (r"(?:9|九)盏以下", "9盞以下路燈故障"),
            (r"(?:10|十)盏以上", "10盞以上路燈故障"),
        ):
            if re.search(amount, text):
                spec["item"] = label
    for category in CATEGORIES:
        if norm(category) in text:
            if not facilities:
                spec.pop("facility", None)
                spec.pop("item", None)
            spec["category"] = category
    if re.search(r"不限类|所有(?:案件|事项|类别)|全部(?:案件|事项|类别)", text):
        pending.pop("facility", None)
        for field in ("category", "item", "facility", "case_no"):
            spec.pop(field, None)
    if re.search(r"不限除管|无论是否除管|包括.*除管|除管.*一起看", text):
        spec.pop("closure", None)
    elif re.search(r"没(?:有)?(?:写|填|记录|记载)?除管|缺.*除管|无除管|未除管", text):
        spec["closure"] = "missing"
    elif re.search(r"有除管|已除管|填[有了]除管", text):
        spec["closure"] = "recorded"
    if MORE.search(text):
        spec["page"] = max(1, previous.get("page", 1) + (-1 if "上" in text else 1))
    if pending:
        spec["pending_choices"] = pending
    return spec


def refine_topic(db, text, spec):
    """Only aggregate a request after accounting for its topic and date basis."""
    if spec.get("case_no") or UNAVAILABLE.search(text):
        return
    if "除管" in text and not re.search(r"没|缺|无除管|未除管|有除管|已除管|填[有了]除管|不限除管|包括|无论是否除管|一起看", text):
        raise ValueError("月份是按建议日期还是除管日期？当前月表按建议日期归档，可查当月受理且填写了除管日期的案件。")
    if "噪音" in text and not re.search(r"场所连续噪音", text):
        spec["needs_item"] = True
        raise ValueError("要查“場所連續噪音”还是“妨礙安寧”？这两项在原表中分别登记。")
    words = RETURN_TOPIC.sub("", text)
    for pattern in (query_period.RANGE, query_period.SINGLE_DAY, query_period.ROLLING, query_period.WEEK,
                    CAL_MONTH, DISTRICT_WORD, EXPLICIT):
        words = pattern.sub("", words)
    for word in (*CATEGORIES, *FACILITIES.values()):
        words = re.sub(norm(word), "", words, flags=re.I)
    common = (r"台南市?|1999|公开|市政|全市|全区|全台南|已导入|建议日期|受理|原表|"
              r"案号|案件|派工|台账|记录|明细|故障|路面坑洞|几个|多少|几件|几笔|几条|"
              r"有几|数量|总数|多少|合计|统计|这个月|上个月|本月|上月|昨天|今天|今日|昨日|"
              r"(?:我)?说错(?:了)?|我说的是|改(?:看|成|查)|换(?:到|成|回)?|这些|分别|各|或者|只看|不限|所有|全部|哪些|看看|看下|查一下|"
              r"上一页|下一页|上页|下页|翻页|继续列|回到|刚才|之前|那个(?:问题|话题)|的(?:问题|话题)|"
              r"建议|来源|出处|实际|截至|数据|帮(?:我们|我)|麻烦|请问|一下|"
              r"有没有|有没有写|没有|未填|没填|是否|填了|写了|除管日期|除管|最近|"
              r"(?:九|十|9|10)盏(?:以下|以上)|篇|从|到|至|那|呢|有|共|是|的|个|条|件|笔|起|数|看|查|请|了|吗|啊|把|和|及|中|按|再|月|份|在|给|\d+|[\W_]+")
    remainder = re.sub(common, "", words)
    if not remainder or MORE.search(text):
        return
    if WRITE.search(text) and not remainder.strip("，。顺便催办帮我催单一下"):
        return
    if "除管" in text and (spec.get("closure") or re.search(r"包括|一起看|不限|无论", text)):
        return
    candidates = [record["item"] for record in ledger.rows(db, "SELECT DISTINCT item FROM tainan_dispatches WHERE item IS NOT NULL")
                  if norm(record["item"]) in text]
    if candidates:
        spec["item"] = max(candidates, key=len)
        if not any(re.search(p,text,re.I) for p in FACILITIES.values()):
            spec.pop("facility", None)
        if not any(norm(c) in text for c in CATEGORIES):
            spec.pop("category", None)
        spec.pop("case_no", None)
        return
    spec["needs_item"] = True
    raise ValueError("要按原表中的哪一个案件事项统计？可以写事项名称，例如“妨礙安寧”，或说“全部案件”。")


def answer(db, actor, text, previous, recent_ids=()):
    ledger.authorize(actor)
    text = norm(text)
    today = (now_business(db) + query_period.CHINA_OFFSET).date()
    read_only = (
        "公开派工台账只读，本次未发起催办或其他业务操作。" if WRITE.search(text) else ""
    )
    if (
        recent_ids
        and (
            choice := re.search(
                r"第\s*([一二两三四五六七八九十\d]+)\s*(?:个|条|件|笔|单)", text
            )
        )
        and not ledger.CASE_NO.search(text)
    ):
        try:
            index = number(choice[1])
        except ValueError:
            index = 0
        if not 1 <= index <= len(recent_ids):
            return (
                f"上一页展示了 {len(recent_ids)} 个案号，请从中选择。" + read_only,
                previous,
                {},
                False,
            )
        text += " " + recent_ids[index - 1]
    spec = previous
    try:
        spec = filters(text, previous, today)
        if spec.pop("missing_reference", False) and RETURN_TOPIC.search(text):
            raise ValueError("当前会话没有可引用的公开派工查询。想看哪一个月、哪个事项？")
        refine_topic(db, text, spec)
        if pending := spec.get("pending_choices"):
            field = next(iter(pending))
            choices = [ledger.FACILITIES.get(c, c) for c in pending[field]]
            label = {"period":"月份", "district":"行政区", "facility":"设施"}[field]
            raise ValueError(f"你提到了多个{label}，想先查哪一个？可选{'、'.join(choices)}。")
    except (ValueError, KeyError) as exc:
        reply = (
            str(exc)
            if isinstance(exc, ValueError) and re.search(r"[\u4e00-\u9fff]", str(exc))
            else "请核对台南的查询日期，例如“2026年10月”。"
        )
        return (
            reply + read_only,
            spec or {"intent": INTENT},
            {"basis": [reply]},
            False,
        )
    all_sources = ledger.sources(db)
    status, selected, missing = ledger.coverage(spec, all_sources)
    period = spec.get("period") or (
        " 至 ".join([spec["from"], spec["to"]]) if spec.get("from") else "已导入各月"
    )
    area = spec.get("district") or "全市"
    subject = (
        spec.get("item")
        or ledger.FACILITIES.get(spec.get("facility"))
        or spec.get("category")
        or "派工"
    )
    view = {
        "coverage_status": status,
        "spec": spec,
        "items": [],
        "measure_value": None,
        "dispatch_count": None,
        "basis": ["按建议日期筛选，同一案号计一件，同案的各办理行分别计数。"],
        "source_links": [
            {"label": f"台南市政府 {s['period']} 派工原表", "url": s["source_page"]}
            for s in selected
        ],
    }
    missing_metric = "公开表提供案件、承办机关和除管日期，缺少维修验收、设备编号、费用和服务时限记录，无法据此核实这项指标。"
    ask_count = any(re.search(r"多少|几件|数量", clause) and not UNAVAILABLE.search(clause)
                    for clause in re.split(r"[，、,；;。]|顺便|并且|以及|还有", text))
    unavailable = UNAVAILABLE.search(text)
    if unavailable and not ask_count and not (read_only and spec.get("case_no")):
        reply = missing_metric
    elif status == "uncovered":
        months = "、".join(s["period"] for s in all_sources)
        last_date = max(
            (s["max_received_on"] for s in all_sources if s["max_received_on"]),
            default=None,
        )
        reply = f"{period} 没有已导入的台南月表，无法核实案件数量。" + (
            f"可查月份为 {months}。" if months else "当前还没有导入月表。"
        )
        if last_date:
            reply += f"已导入记录的建议日期截至 {last_date}。"
    elif case_no := spec.get("case_no"):
        page = ledger.case_page(db, spec, 1, 1)
        view.update(measure_value=page["total"], dispatch_count=page["dispatch_count"])
        if page["total"]:
            detail = ledger.case_detail(case_no, actor, db)
            period_links = {s["period"] for s in detail["sources"]}
            view["source_links"] = [
                link
                for link, s in zip(view["source_links"], selected)
                if s["period"] in period_links
            ]
            reply = f"公开案号 {case_no}，{detail['district'] or '原表未注明行政区'}，建议日期 {detail['reported_date']}，共 {detail['dispatch_count']} 条派工明细。"
            for row in detail["dispatches"][:5]:
                reply += (
                    f"\n{row['item'] or '未注明事项'} · {row['agency'] or '未注明承办机关'} · "
                    + (
                        f"{row['closed_date']} 除管。"
                        if row["closed_date"]
                        else "未填写除管日期。"
                    )
                )
            view["items"] = [dict(kind="public_cases", id=case_no, label=case_no)]
        else:
            reply = f"在已导入的台南月表中查不到案号 {case_no}。"
    else:
        page = ledger.case_page(db, spec, spec["page"], 10)
        spec["page"] = page["page"]
        view.update(
            total=page["total"],
            measure_value=page["total"] if status == "covered" else None,
            dispatch_count=page["dispatch_count"],
            page=page["page"] - 1,
            has_more=page["page"] * 10 < page["total"],
            items=[
                dict(
                    id=r["id"],
                    kind="public_cases",
                    label=f"{r['id']} · {r['district'] or '未注明行政区'}",
                )
                for r in page["items"]
            ],
        )
        qualifier = "已覆盖月份内" if missing else ""
        reply = f"{period}，台南{area}{subject}{qualifier}有 {page['total']} 个案号，共 {page['dispatch_count']} 条派工明细。"
        if spec.get("closure"):
            reply += (
                "按原表是否填写除管日期筛选；一案可能有多行，除管也不能证明维修验收。"
            )
        if MORE.search(text):
            reply += f" 当前为第 {page['page']} 页。"
        if missing:
            reply += f" 未覆盖月份有 {'、'.join(missing)}，无法给出整段期间的总数。"
    return reply + (missing_metric if unavailable and ask_count else "") + read_only, spec, view, True
