"""Collect a repair in chat and prepare the existing report command after confirmation."""

import re
from dataclasses import dataclass

from fastapi import HTTPException

from ops import business
from ops.business_work import REPORT_ROLES
from ops.chat_plan import ENTITY, Task, choice_index
from ops.chat_tools import decoded
from ops.core import one, visible_receipt
from ops.query_language import matched_stores, unmatched_store


TICKET = r"(?:准备|起草|开|创建|新建|建|生成)\s*(?:一?[张份个])?\s*(?:维修工单|维修单|报修单|报修工单)"
REPORT = rf"{TICKET}|报修|报障|创建工单|上报故障|叫人(?:来)?修(?:一下)?"
OPENING = re.compile(rf"^(?:(?:你好|您好|麻烦|请|帮我|我要|我想|申请|发起|提交|新建)[，,：:\s]*)*(?:{REPORT})[：:\s]*")
CLOSING = re.compile(rf"(?:[，,。；;\s]+|(?=帮我|请|麻烦|我要))(?:(?:请|麻烦|帮我|我要)\s*)+(?:{REPORT})$")
READ_ONLY = re.compile(
    r"不要|不用|暂不|先不|别报|不想|如果|假如|假设|如何|怎么|流程|记录|进度|状态|"
    r"规则|指南|SOP|多少|排行|哪个|哪些|次数|有没有|报修单|报修了[吗么]|可以报修吗",
    re.I,
)
CONFIRM = re.compile(r"确认(?:提交)?报修|提交这(?:张|单)报修")
CANCEL = re.compile(r"(?:取消|撤回|放弃)(?:这次|当前)?报修(?:草稿)?|先不报修了?")
DEVICE = re.compile(r"(?:(?:选择|选|换成|改为|改成|设备(?:是|为)?)[：:\s]*(?:设备[：:\s]*)?)?(EQ\d[A-Za-z0-9_-]*)", re.I)
ISSUE = re.compile(r"^(?:故障(?:描述|现象|情况)?|现象|补充说明|故障改为)[：:\s]+(.+)$", re.S)
PRIORITY = re.compile(r"(?:(?:优先级)?(?:设为|改成|改为)|优先级(?:是|为)?)?[：:\s]*(普通|一般|紧急|加急|不紧急)(?:报修|级)?")
URGENT = re.compile(r"紧急|加急|停业|影响营业|完全停机|优先处理")
SUPPLEMENT = re.compile(r"报警|故障|无法正常|不制冷|异响|漏水|升温|停机|优先处理|影响营业")
TRIM = " ，,。；;：:！!？?\n\t"
CATEGORY_TERMS = {
    "制冷": ("冷柜", "冰柜", "冰箱", "冷藏柜", "制冷设备"),
}


@dataclass
class Turn:
    text: str
    draft: dict
    references: tuple = ()
    task: Task | None = None


def opening(text):
    # Pasted chat text may include a standalone speaker label on the next line.
    text = re.sub(r"\n\s*(?:你|我|运维助手)\s*$", "", text)
    if READ_ONLY.search(re.sub(TICKET, "", text)) or re.search(r"(?:并|然后|同时|再)(?:查|派工|催办|报修)", text):
        return None
    text = text.strip(TRIM)
    if match := OPENING.match(text):
        return text[match.end():].strip(TRIM)
    if match := CLOSING.search(text):
        return text[:match.start()].strip(TRIM)
    return None


def possible_turn(text):
    text = text.strip(TRIM)
    return opening(text) is not None or bool(
        CONFIRM.fullmatch(text) or CANCEL.fullmatch(text) or DEVICE.fullmatch(text)
        or ISSUE.fullmatch(text) or PRIORITY.fullmatch(text) or choice_index(text) is not None
    )


def previous_draft(db, actor, batch, *, immediate=False):
    row = one(
        db,
        """SELECT scope_json FROM chat_batches WHERE thread_id=:thread AND owner_id=:owner AND seq<:seq
           AND state='DONE' AND (:immediate OR JSON_CONTAINS_PATH(scope_json,'one','$.repair_draft'))
           ORDER BY seq DESC LIMIT 1""",
        thread=batch["thread_id"], owner=actor.id, seq=batch["seq"], immediate=immediate,
    )
    scope = decoded(row["scope_json"]) if row else {}
    return scope.get("repair_draft", {}) if scope.get("account_version") == actor.version else {}


def priority_for(text):
    explicit = re.search(r"(?:^|[，,。；;\s]|优先级[：:\s]*)(普通|一般|不紧急|紧急|加急)(?:报修)?$", text)
    if explicit:
        return "urgent" if explicit[1] in {"紧急", "加急"} else "normal"
    relevant = re.sub(r"不(?:算|是)?紧急|不影响营业|未影响营业|(?:不必|无需|不需要|不用|暂不|不)优先处理", "", text)
    return "urgent" if URGENT.search(relevant) else None


def supplement(text):
    return bool(SUPPLEMENT.search(text) and not (
        READ_ONLY.search(text) or ENTITY.search(text)
        or re.search(r"查|看一下|什么|是否|能否|原因|[吗呢？?]|工单|店|巡检|结算|派工|催办", text)
    ))


def relay_note(initial, draft, text):
    """Non-submittable handoff containing only the user's own description."""
    title = initial if initial is not None else draft.get("title", "")
    if initial is None:
        title = "，".join(filter(None, [title, text]))
    if not title or len(title) > 240:
        return Turn("当前岗位无权创建报修，请由门店店员或店长办理。", {"state": "cancelled"})
    urgent = "（紧急）" if priority_for(title) == "urgent" else ""
    return Turn(
        f"当前岗位无权提交报修。请将以下情况转交门店店员或店长办理。\n故障摘要{urgent}：{title}",
        {"state": "relay", "title": title},
    )


def device_matches(equipment, text):
    named = [
        row for row in equipment
        if row["name"] in text or (row["serial_number"] and row["serial_number"] in text)
    ]
    if named:
        return named
    category = [
        row for row in equipment
        if any(term in text for term in CATEGORY_TERMS.get(row["category"], ()))
    ]
    direct = [
        row for row in category
        if any(term in text and term in row["name"] for term in CATEGORY_TERMS[row["category"]])
    ]
    return direct or category


def selected_device(db, actor, code):
    try:
        return business.get_equipment(db, actor, code)
    except HTTPException as exc:
        if exc.status_code in (403, 404):
            return None
        raise


def source_ids(draft):
    return tuple(filter(None, [draft.get("equipment_id"), *draft.get("choices", [])]))


def preview(draft, device):
    if device:
        draft["equipment_id"] = device["id"]
    if len(draft.get("title", "")) > 240:
        draft["title"] = ""
        return Turn("请把故障描述缩短至 240 字以内，再回复「现象：……」。", draft, source_ids(draft))
    if not device:
        return Turn("请提供报修设备的编号，或回复设备名称。", draft)
    refs = source_ids(draft)
    if not draft.get("title"):
        return Turn(f"已选 {device['name']}（{device['id']}）。请补充故障现象，例如「现象：压缩机无法启动」。", draft, refs)
    if not draft.get("priority"):
        return Turn(f"已选 {device['store_name']} · {device['name']}（{device['id']}）。\n"
                    f"故障：{draft['title']}\n请回复「普通」或「紧急」，也可以补充现场情况。", draft, refs)
    draft["state"] = "review"
    priority = "紧急" if draft["priority"] == "urgent" else "普通"
    return Turn(
        f"请核对报修草稿\n设备：{device['name']}（{device['id']}） · {device['store_name']}\n"
        f"故障：{draft['title']}\n优先级：{priority}\n"
        "回复「确认报修」提交，或回复「取消报修」放弃草稿。",
        draft, refs,
    )


def confirm(db, actor, batch, draft):
    if draft.get("state") == "submitted":
        receipt = one(
            db,
            """SELECT r.* FROM chat_subtasks s JOIN receipts r ON r.subtask_id=s.id
               WHERE s.batch_id=:batch AND s.thread_id=:thread AND r.actor_id=:owner
               AND s.action='report' LIMIT 1""",
            batch=draft["submission_batch"], thread=batch["thread_id"], owner=actor.id,
        )
        if receipt:
            if visible_receipt(db, actor, receipt):
                return Turn(f"这份报修已办理。工单 {receipt['object_id']}，回执 {receipt['id']}。", draft, (receipt["object_id"],))
            return Turn("这份草稿已办理，当前账号无法查看该回执。", draft)
        # Missing evidence is not proof that the first write failed.
        return Turn("暂未查到原提交回执，请先核对工单状态。本轮没有重复提交。", draft)
    elif draft.get("state") != "review":
        return Turn("当前没有可确认的报修草稿。请先补齐设备、故障现象和优先级。", draft, source_ids(draft))
    device = selected_device(db, actor, draft["equipment_id"])
    if not device:
        updated = {**draft, "equipment_id": None, "choices": [], "state": "collect"}
        return Turn("当前账号无法使用原设备。请重新提供有权限的设备编号。", updated)
    submitted = {**draft, "state": "submitted", "submission_batch": batch["id"]}
    return Turn(
        "已核对报修信息，处理结果见下方。",
        submitted, (device["id"],),
        Task("repair", "report", device["id"], {"title": submitted["title"], "priority": submitted["priority"]}),
    )


def cancelled(draft):
    # Preserve only the lineage, never the cancelled fault or equipment.
    result = {"state": "cancelled"}
    if draft.get("draft_id"):
        result["draft_id"] = draft["draft_id"]
    return result


def advance(db, actor, batch):
    text = batch["user_text"].strip(TRIM)
    if not text:
        return None
    initial = opening(text)
    selecting = DEVICE.fullmatch(text)
    issue = ISSUE.fullmatch(text)
    priority = PRIORITY.fullmatch(text)
    confirming, cancelling = CONFIRM.fullmatch(text), CANCEL.fullmatch(text)
    index = choice_index(text)
    if initial is None and not (selecting or issue or priority or confirming or cancelling or index is not None):
        if READ_ONLY.search(text) or re.search(r"^查|^看|^打开|工单|巡检|结算|^你好|谢谢|你能", text):
            return None
    adding = initial is None and not (issue or priority) and supplement(batch["user_text"])
    # An ordinal, device, priority or "confirm" must not resume a draft across a topic change.
    draft = previous_draft(db, actor, batch, immediate=not cancelling) if initial is None else {}
    if actor.role not in REPORT_ROLES and (initial is not None or (adding and draft.get("state") == "relay")):
        return relay_note(initial, draft, text)
    if draft.get("state") == "submitted" and not confirming:
        attempt = one(db, "SELECT status FROM chat_subtasks WHERE batch_id=:id AND action='report'",
                      id=draft["submission_batch"])
        if attempt and attempt["status"] == "BLOCKED":
            draft["state"] = "review"
    active = draft.get("state") in {"collect", "review"}
    if initial is None and not active and not confirming and not cancelling:
        return None
    if actor.role not in REPORT_ROLES:
        return Turn("当前岗位无权创建报修，请由有权限的门店或运维人员办理。", {"state": "cancelled"})
    if confirming:
        # A rejected confirmation has no lifecycle effect on a suspended draft.
        return confirm(db, actor, batch, draft)
    if cancelling:
        if not active:
            return Turn("当前没有可取消的报修草稿。", draft or {"state": "cancelled"}, source_ids(draft))
        return Turn("已取消这份报修草稿。", cancelled(draft))

    if initial is not None:
        draft = {"state": "collect"}
        stores = business.list_stores(db, actor)
        store_ids = {m[0].upper() for m in ENTITY.finditer(initial) if m[0].upper().startswith("ST")}
        shops = matched_stores(initial, stores, store_ids)
        if (unmatched_store(initial, shops) or len(shops) > 1
                or not store_ids.issubset({s["id"] for s in shops})):
            return Turn("请核对门店名称或编号，指定一家有权限的门店后重新发起报修。", {"state": "cancelled"})
        if shops:
            draft["store_id"] = shops[0]["id"]
        ids = list(dict.fromkeys(m[0].upper() for m in ENTITY.finditer(initial) if m[0].upper().startswith("EQ")))
        if len(ids) > 1:
            return Turn("一次报修只办理一台设备，请重新发送单台设备的报修信息。", draft)
        title = ENTITY.sub("", initial).strip(TRIM)
        title = re.sub(r"[，,；;\s]+(?:优先级[：:\s]*)?(?:普通|一般|不紧急|紧急|加急)(?:报修)?$", "", title).strip(TRIM)
        draft.update(title=title, priority=priority_for(initial))
        if ids:
            selecting = DEVICE.fullmatch(ids[0])
        else:
            equipment = business.list_equipment(db, actor)
            if shops:
                equipment = [row for row in equipment if row["store_id"] == draft["store_id"]]
            matches = device_matches(equipment, initial)
            if len(matches) == 1:
                device = matches[0]
                if title.removeprefix(device["store_name"]).strip(TRIM) == device["name"]:
                    draft["title"] = ""
                return preview(draft, device)
            if matches:
                draft["choices"] = [row["id"] for row in matches[:6]]
                options = "\n".join(
                    f"{i}. {row['name']}（{row['id']}） · {row['store_name']}"
                    for i, row in enumerate(matches[:6], 1)
                )
                return Turn(f"请选择设备。\n{options}\n可回复序号或设备编号。", draft, source_ids(draft))
    if draft.get("state") == "review":
        draft["state"] = "collect"
    chosen = selecting[1].upper() if selecting else None
    if not chosen and index is not None and draft.get("choices"):
        choices = draft["choices"]
        if index >= len(choices):
            return Turn("该序号超出设备候选范围，请回复候选序号或设备编号。", draft, source_ids(draft))
        chosen = choices[index]
    if chosen:
        draft.pop("choices", None)
        draft.pop("equipment_id", None)
        if not (device := selected_device(db, actor, chosen)):
            return Turn("未找到当前账号可报修的这台设备，请核对编号或选择本店设备。", draft)
        if draft.get("store_id") and device["store_id"] != draft["store_id"]:
            return Turn("设备编号与报修门店不一致，请核对设备编号。", draft)
        return preview(draft, device)
    device = selected_device(db, actor, draft["equipment_id"]) if draft.get("equipment_id") else None
    if priority:
        draft["priority"] = "urgent" if priority[1] in {"紧急", "加急"} else "normal"
    elif issue:
        draft["title"] = issue[1].strip(TRIM)
        draft["priority"] = draft.get("priority") or priority_for(draft["title"])
    elif adding and active:
        if not re.fullmatch(r"(?:请|需要|请帮我)?优先处理", text):
            draft["title"] = "，".join(filter(None, [draft.get("title"), text]))
        draft["priority"] = priority_for(text) or draft.get("priority")
    elif active and device and not draft.get("title"):
        if re.search(r"[吗呢？?]|什么|是否|能否|原因", batch["user_text"]):
            return None
        if re.search(r"^这|^它|坏|故障|报警|不能|无法|不制冷|异响|漏|闪|升温|停机", text):
            draft["title"] = text
            draft["priority"] = draft.get("priority") or priority_for(text)
    elif active and not device:
        named = [row for row in business.list_equipment(db, actor) if row["name"] == text
                 and (not draft.get("store_id") or row["store_id"] == draft["store_id"])]
        if len(named) == 1:
            draft.pop("choices", None)
            return preview(draft, named[0])
        return None
    elif initial is None:
        return None
    return preview(draft, device)
