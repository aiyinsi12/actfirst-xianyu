"""Recognize store-level status questions and carry their scope between turns."""

import re

from ops.chat_plan import HUMAN_ONLY, entities, explicit_command
from ops.query_language import unmatched_store
from ops.read_intent import Clarify


INTENT = "store_status"
ASK_BASIS = "你想查门店是否正在营业，还是查运维情况（紧急报修和巡检异常）？"
STORE = re.compile(r"门店|店铺|店|网点|分店|哪一?家|多少家|各家|每家|ST\d+", re.I)
TRADING = re.compile(r"营业|开着门|开门|关着门|关门|打烊|歇业")
RUNNING = re.compile(
    r"正常(?:在)?运行|运行(?:是否)?正常|运转正常|正常运转|运营正常|正常运营|还(?:都)?好(?:吗|吧)|运[行转]情况"
)
OPERATIONS = re.compile(
    r"运维(?:情况|状态|记录|方面)|按运维|(?:看|查|问)(?:下|一下)?运维"
)
URGENT = re.compile(
    r"紧急(?:的)?(?:故障|报修|工单|维修|问题)|(?:故障|报修|工单).{0,5}紧急"
)
INSPECTION = re.compile(r"(?:巡检.{0,10}(?:异常|销项|整改)|(?:异常|整改).{0,5}巡检)")
HISTORICAL = re.compile(
    r"(?:上(?:个)?|本)月|这个月|[上本]周|上季度|昨天|昨日|前天|去年|前几天|之前|历史|过去"
    r"|\d{4}年|(?<![A-Za-z0-9])\d{1,2}[月日号]|(?:近|前)\d+[天周月]"
)
SHOWN = re.compile(r"这些(?:门店|店)|这几家|其中")
FOLLOW = re.compile(
    r"(?:(?:那|那么|还有|这些店里)?(?:有(?:问题|故障|异常)的|没(?:有)?(?:问题|故障|异常)的)"
    r"(?:门店|店)?(?:呢|有哪[些家])?|(?:那|那么|这些(?:门店|店)里?|这几家里?|其中)?哪一?家(?:店)?最急"
    r"|(?:哪一?家|谁)优先(?:处理)?"
    r"|(?:那|那么)?(?:正常的(?:门店|店)?|(?:上(?:个)?|本)月|这个月|[上本]周|昨天|昨日|前天|现在|当前)(?:的)?呢)[？?。！!\s]*"
)
PRIORITY = re.compile(r"最急|优先处理")
NEGATIVE = re.compile(
    r"(?<!有)没有|(?<!有)没(?:紧急|问题|故障|异常|报修)|(?<!有)无(?:未|紧急|巡检|问题|异常)|未发现"
)
POSITIVE = re.compile(r"(?<!没)有(?:未|紧急|问题|故障|异常|巡检)")
CORRECTION = re.compile(
    r"我(?:指|说|问)的是|我是(?:指|问)|改成|换成|只(?:看|查)|我(?:要|想)看"
)
MONTHLY = re.compile(r"故障率|报修(?:率|占比)|排行|排名|最多|最少|环比|同比|趋势")
OTHER = re.compile(r"设备|冷柜|冷库|机组|空调|费用|结算|维保|保养|派工|催办|审批")
GENERIC_STORE = re.compile(
    r"(?:这些门店|这几家门店|门店|分店|店铺|网点|本店|该店|这家店|那家店|每家店|哪家店|哪些店|这些店|几家店|各家店|的店|[看查]店|家店)"
)
STORE_NAME = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+店")
COUNT = re.compile(
    r"(?:(?:当前|现在|目前|一共|总共|可见|我能看[到见]?|授权范围内|全区|辖区内|我们|有)\s*)*"
    r"(?:(?:多少|几)家(?:门店|店铺|店)|(?:门店|店铺)(?:有|共|一共)?(?:多少|几)家)[？?。！!\s]*"
)


def normalize(text):
    return re.sub(r"\s+", " ", text.strip()).replace("那些", "哪些")


def basis_for(text):
    """Return the business meaning explicitly stated in a single clause."""
    if TRADING.search(text):
        return "trading"
    urgent, inspection = URGENT.search(text), INSPECTION.search(text)
    if (
        (urgent and inspection)
        or OPERATIONS.search(text)
        or re.fullmatch(r"运维[？?。！!\s]*", text)
    ):
        return "operations"
    if urgent:
        return "urgent"
    if inspection:
        return "inspection"
    return None


def status_hint(text, previous=None):
    text = normalize(text)
    previous = previous or {}
    if explicit_command(text) or HUMAN_ONLY.search(text) or MONTHLY.search(text):
        return None
    basis = basis_for(text)
    if basis == "trading" and (
        STORE.search(text) or re.search(r"营业(?:状态|情况)|实时营业", text)
    ):
        return basis
    if COUNT.fullmatch(text):
        return "count"
    if previous.get("intent") == INTENT:
        if FOLLOW.fullmatch(text):
            return "follow"
        if (
            not basis
            and not OTHER.search(text)
            and (
                re.fullmatch(
                    r"(?:ST\d+|[\u4e00-\u9fff]{1,12}店)呢[？?。！!\s]*", text, re.I
                )
                or re.fullmatch(
                    r"(?:改成|换成|换到|只看|只查)\s*(?:ST\d+|[\u4e00-\u9fff]{1,12}店)[？?。！!\s]*",
                    text,
                    re.I,
                )
            )
        ):
            return "follow"
        if basis and (
            CORRECTION.search(text)
            or re.fullmatch(
                r"(?:查|看|问|是)?(?:营业(?:状态)?|运维(?:情况)?|紧急(?:报修|故障|工单)|巡检异常)[？?。！!\s]*",
                text,
            )
        ):
            return basis
    if not STORE.search(text) or OTHER.search(text):
        return None
    # A work-order list for one named store is still a work-order query.
    if basis and (
        basis == "operations"
        or re.search(
            r"哪些(?:门?店)|哪一?家|多少家|各家|每家|有无|没有|有没有|有.*吗|[有无].*的(?:门)?店",
            text,
        )
    ):
        return basis
    if RUNNING.search(text) or re.search(
        r"门店.{0,5}运维状态|(?:哪些(?:门)?店|哪一?家).{0,5}(?:有问题|没问题)", text
    ):
        return "ambiguous"
    return None


def select_stores(text, shops):
    authorized = {shop["id"] for shop in shops}
    ids = [code for code in entities(text) if code.startswith("ST")]
    if any(code not in authorized for code in ids):
        raise Clarify(
            "当前授权范围内找不到指定门店，请核对门店名称或编号。", keep_previous=False
        )
    remaining = text
    for shop in sorted(shops, key=lambda item: len(item["name"]), reverse=True):
        name = shop["name"]
        if name in remaining:
            ids.append(shop["id"])
            remaining = remaining.replace(name, " ")
    if unmatched_store(text, [shop for shop in shops if shop["id"] in ids], compound_only=True):
        raise Clarify("当前授权范围内找不到指定门店，请核对门店名称或编号。", keep_previous=False)
    generic_prefix = re.compile(
        r"(?:当前|现在|目前|所有|全部|这些|这几家|各家|授权|可见|哪些|哪家|几家|多少家|辖区(?:内)?|的)+"
    )
    branches = re.findall(
        r"(?:[，、和与]|(?:查|看|问)(?:一下)?|^)([\u4e00-\u9fffA-Za-z0-9]{2,}?)门店",
        remaining,
    )
    if any(
        not generic_prefix.fullmatch(branch)
        and not branch.endswith(("的", "哪些", "几家"))
        for branch in branches
    ):
        raise Clarify(
            "当前授权范围内找不到指定门店，请核对门店名称或编号。", keep_previous=False
        )
    remaining = GENERIC_STORE.sub(" ", remaining)
    if STORE_NAME.search(remaining):
        raise Clarify(
            "当前授权范围内找不到指定门店，请核对门店名称或编号。", keep_previous=False
        )
    return list(dict.fromkeys(ids))


def resolve_status(text, previous, shops, *, items=()):
    text = normalize(text)
    hint = status_hint(text, previous)
    if hint is None:
        return None
    if hint == "count":
        return {"intent": "stores", "page": 0, "count_only": True}

    prior = previous if previous.get("intent") == INTENT else {}
    continuing = bool(
        prior
        and (
            hint == "follow"
            or CORRECTION.search(text)
            or not STORE.search(text)
            or prior.get("missing") == "status_basis"
            and hint != "ambiguous"
        )
    )
    ids = select_stores(text, shops)
    if not ids and SHOWN.search(text):
        ids = [item["id"] for item in items if item.get("kind") == "stores"]
        if not ids:
            raise Clarify("请提供要继续核对的门店名称或编号。")
    if not ids and continuing:
        ids = prior.get("store_ids", [])
    if any(oid not in {shop["id"] for shop in shops} for oid in ids):
        raise Clarify(
            "原查询中的门店已超出当前授权范围，请重新指定门店。", keep_previous=False
        )
    if re.search(r"这家店|那家店|该店", text) and not ids and len(shops) > 1:
        raise Clarify("你指哪家店？请提供门店名称或编号。")
    spec = {"intent": INTENT, "page": 0}
    if ids:
        spec["store_ids"] = ids
    historical = HISTORICAL.search(text) or (
        continuing
        and prior.get("historical")
        and not re.search(r"当前|现在|当下|目前", text)
    )
    if historical:
        spec["historical"] = True

    basis = prior.get("basis") if hint == "follow" else hint
    if basis in (None, "ambiguous"):
        spec["missing"] = "status_basis"
        if NEGATIVE.search(text):
            spec["selection"] = "clear"
        elif POSITIVE.search(text):
            spec["selection"] = "issues"
        raise Clarify(ASK_BASIS, spec)
    spec["basis"] = basis
    if PRIORITY.search(text):
        spec.update(selection="issues", priority=True)
        if hint == "follow" and prior.get("basis") == "trading":
            raise Clarify(
                "系统尚未接入实时营业状态。想比较哪家最急，请指定紧急报修或巡检异常。",
                spec,
            )
    elif NEGATIVE.search(text) or hint == "follow" and "正常的" in text:
        spec["selection"] = "clear"
    elif POSITIVE.search(text):
        spec["selection"] = "issues"
    elif continuing and prior.get("selection"):
        spec["selection"] = prior["selection"]
    elif basis in ("urgent", "inspection"):
        spec["selection"] = "issues"
    else:
        spec["selection"] = "overview"
    return spec
