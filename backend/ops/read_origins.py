"""Locate a conversation's original read and its latest correction without replaying stale answers."""

from ops import model_turn as mt
from ops.chat_tools import decoded
from ops.core import one, rows
from ops.query_language import Clarify


def relation(text, record):
    return mt.select(
        {"本轮": text},
        record,
        "仅判断本次消息在引用谁。明确要求返回会话一开始或最早的话题，选开头。指定某份清单内一个位置选序号。修改刚才说错的条件选更正。其余均选普通。",
        ["普通", "开头", "序号", "更正"],
    )


def position(text, choices, record):
    return mt.select(
        {"本轮": text},
        record,
        "用户只要求查看列表中的哪一个位置？明确指定的选该位置，未指定或要求多个选整组。",
        [*choices, "整组"],
    )


def opening(db, actor, batch, visible):
    # Only traverse server-owned links in this account/thread, in chronological order.
    params = dict(owner=actor.id, thread=batch["thread_id"], before=batch["seq"])
    first = one(
        db,
        """SELECT id,seq FROM chat_batches
        WHERE owner_id=:owner AND thread_id=:thread AND state='DONE' AND seq<:before
        AND (JSON_CONTAINS_PATH(scope_json,'one','$.read_set','$.knowledge.spec','$.repair_draft')
             OR JSON_LENGTH(scope_json,'$.calls')>0)
        ORDER BY seq LIMIT 1""",
        **params,
    )
    if not first:
        return None
    active = first["id"]
    for ref in rows(
        db,
        """SELECT id, scope_json->>'$.replaces' AS previous_id
        FROM chat_batches WHERE owner_id=:owner AND thread_id=:thread AND state='DONE'
        AND seq>:start AND seq<:before AND JSON_CONTAINS_PATH(scope_json,'one','$.replaces')
        ORDER BY seq""",
        start=first["seq"],
        **params,
    ):
        if ref["previous_id"] == active:
            active = ref["id"]
    row = one(
        db,
        """SELECT id,scope_json,user_text FROM chat_batches
         WHERE owner_id=:owner AND thread_id=:thread AND state='DONE' AND seq<:before AND id=:active""",
        active=active,
        **params,
    )
    if not row or not visible(db, actor, row["scope_json"]):
        raise Clarify("这个会话中没有找到仍可引用的初始查询，请重新提供对象。")
    return row


def verify_selection(text, selected, candidates):
    """Check the modeled subject against explicit list coordinates already parsed by the UI query layer.

    The model selects the business operation. An explicit ordinal is an input constraint,
    like an ID, and may only select an authorized source of the same type.
    """
    if len(selected) != 1 or not candidates:
        return
    coordinates = list(mt.ORDINAL.finditer(text))
    if len(coordinates) != 1:
        return
    index = mt.number(coordinates[0][1]) - 1
    if not 0 <= index < len(candidates):
        raise Clarify("原查询中没有这个序号，请提供具体编号。")
    subject = candidates[index]["对象"]
    proposed = selected[0]["对象"]
    if subject == proposed:
        return
    if len({r["对象"] for r in candidates}) != len(candidates):
        raise Clarify("同一对象有多项结果，请提供具体编号。")
    if not proposed.startswith(("EQ", "WO-")) or not all(
        r["对象"][:2] == proposed[:2] for r in candidates
    ):
        raise Clarify("序号与所选业务对象不一致，请补充编号。")
    selected[0]["对象"] = subject


def slot(text, group, record):
    labels = ["第一项", "第二项", "第三项", "第四项", "第五项", "第六项"][: len(group)]
    choice = position(text, labels, record)
    if choice == "整组":
        return None
    if choice not in labels:
        raise Clarify("请确认要查看原问题中的哪一项。")
    return labels.index(choice)


def latest_draft(db, actor, batch, visible):
    row = one(
        db,
        """SELECT id,user_text,scope_json FROM chat_batches WHERE owner_id=:owner
          AND thread_id=:thread AND seq<:before AND state='DONE'
          AND JSON_CONTAINS_PATH(scope_json,'one','$.repair_draft') ORDER BY seq DESC LIMIT 1""",
        owner=actor.id,
        thread=batch["thread_id"],
        before=batch["seq"],
    )
    if not row or not visible(db, actor, row["scope_json"]):
        return None
    if decoded(row["scope_json"])["repair_draft"].get("state") in ("review", "collect"):
        return row


def mark_revision(history, text, details, record):
    """Link single-object corrections too. Separate reads keep their own identity."""
    if not history:
        return
    previous = decoded(history[0]["scope_json"])
    before = previous.get("knowledge", {}).get("spec", {})
    now = details.get("knowledge", {}).get("spec", {})
    if not before or before.get("intent") != now.get("intent"):
        return
    if previous.get("read_set") or len(previous.get("calls", [])) != 1:
        return
    old = before.get("target") or before.get("store_id")
    new = now.get("target") or now.get("store_id")
    if not old or not new or old == new or old[:2] != new[:2]:
        return
    intent = mt.select(
        {"用户消息": text},
        record,
        "判断是否纠正了之前说错的资料。提供正确替代信息时选纠正；另看一项、换个话题、顺便再查一种条件选另查。",
        ["纠正", "另查"],
    )
    if intent == "纠正":
        details["replaces"] = history[0]["id"]
