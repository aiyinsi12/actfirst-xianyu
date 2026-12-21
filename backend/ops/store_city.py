"""Resolve city filters for store counts and follow-ups using authorized addresses."""

import re

from ops import business
from ops.knowledge_data import result

CITY = r"(?P<city>[\u4e00-\u9fff]{2,10}?)"
QUESTION = re.compile(
    r"^(?:请问|请帮我查|帮我查|查一下|我想知道)?(?:我们在|咱们在|在)?"
    + CITY + r"市?(?:的|我们|咱们|目前|现在|一共|总共|总计)*"
    r"(?P<query>有多少|有几|还有几|开了多少|开了几|多少|有哪些|有哪几家|有哪几间|列出|有哪些家)"
    r"(?:家|间|个)?(?:门店|店铺|分店|网点|店)[呢吗呀]?[？?。！!]*$"
)
COUNT_TAIL = re.compile(
    r"^(?:请问|帮我查)?"+CITY+r"市?(?:的)?(?:门店|分店|店铺|网点)"
    r"(?:一共|总共|总计|现在|目前)*(?:有|是)?(?:多少|几)(?:家|间|个)?[呢吗呀]?[？?。！!]*$"
)
FOLLOW = re.compile(r"^(?:那|那在|换到|换成|看)?"+CITY+r"市?(?:那边|当地)?(?:呢|怎么样|有吗)[？?。！!]*$")
PAGE = re.compile(r"^(上一页|下一页)[？?。！!]*$")
MUNICIPALITIES = {"北京", "上海", "天津", "重庆"}
NON_CITY = re.compile(r"们|那里|这里|这边|附近|其他|总|一共|区域|全区|辖区|有|什么|怎么|哪里|为什么|哪(?:些|家)|店|设备|工单|费|维修|上[月周]$|中国|全国|国内|全部|所有|现在|目前|当前|公司|你家|你的|你好|您好")


def match(text, previous=None):
    text = re.sub(r"\s+", "", text)
    previous = previous or {}
    found = QUESTION.fullmatch(text)
    if found and not NON_CITY.search(found["city"]):
        return {
            "intent": "stores", "city": found["city"],
            "count_only": "多少" in found["query"] or found["query"] in {"有几", "还有几", "开了几"},
        }
    found = COUNT_TAIL.fullmatch(text)
    if found and not NON_CITY.search(found["city"]):
        return {"intent": "stores", "city": found["city"], "count_only": True}
    if previous.get("intent") == "stores" and previous.get("city"):
        if page := PAGE.fullmatch(text):
            delta = 1 if page[1] == "下一页" else -1
            return {**previous, "count_only": False, "page": max(0, previous.get("page", 0) + delta)}
        found = FOLLOW.fullmatch(text)
        if found and not NON_CITY.search(found["city"]):
            return {**previous, "city": found["city"], "page": 0}
    return None


def possible_followup(text):
    text = re.sub(r"\s+", "", text)
    return bool(FOLLOW.fullmatch(text) or PAGE.fullmatch(text))


def clear_city_followup(text):
    text = re.sub(r"\s+", "", text)
    found = FOLLOW.fullmatch(text)
    if not found or NON_CITY.search(found["city"]):
        return False
    return found["city"] in MUNICIPALITIES or text[found.end("city"):].startswith(("市", "当地"))


def address_in_city(address, city):
    return bool(re.match(r"^(?:[^省，,· ]{2,12}省[\s，,·]*)?" + re.escape(city) + r"(?:市|[\s，,·]|$)", address.strip()))


def answer(db, actor, spec):
    city = spec["city"]
    stores = [store for store in business.list_stores(db, actor) if address_in_city(store["address"], city)]
    heading = (
        f"在你当前授权范围内，{city}共有 {len(stores)} 家门店。"
        if stores else f"在你当前授权范围内，门店台账未匹配到位于{city}的门店（0 家）。"
    )
    view = result(spec, stores, "stores", heading, lambda row: f"{row['name']}（{row['id']}）")
    view["basis"] = ["按当前授权门店的台账地址统计。"]
    view["scope_store_ids"] = [store["id"] for store in stores]
    reply = view.pop("text")
    if spec["count_only"]:
        view["summary_text"] = heading
        reply = heading
    references = view.pop("references")
    return reply, view, references
