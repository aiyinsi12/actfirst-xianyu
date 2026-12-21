"""Resolve frozen shift previews and bind each one to its first execution batch."""

from datetime import timedelta

from ops.chat_plan import Task
from ops.chat_tools import decoded
from ops.core import execute, now_business, rows
from ops.shift import CONFIRM


def shift_plans(batches, now, visible, code=None):
    """Yield matching previews newest first. Batches must contain consecutive thread turns."""
    for index in range(len(batches) - 1, -1, -1):
        batch = batches[index]
        if batch["state"] != "DONE" or (code and batch["id"][:10] != code):
            continue
        scope = decoded(batch["scope_json"])
        actions = scope.get("shift_actions")
        if not actions:
            continue
        if any(
            a.get("action") not in {"dispatch", "urge"}
            or a.get("target") not in scope["references"]
            or not isinstance(a.get("params", {}).get("version"), int)
            for a in actions
        ):
            continue
        claim = scope.get("shift_claim")
        if "shift_claim" not in scope and index + 1 < len(batches):
            # Before claims were stored, only the immediately following turn could execute
            # a preview. Even a partially recorded confirmation must never create new tasks.
            following = batches[index + 1]
            confirm = CONFIRM.fullmatch(following["user_text"])
            if confirm and confirm[1] == batch["id"][:10]:
                if not decoded(following["scope_json"]).get("calls"):
                    continue
                claim = following["id"]
        if batch["created_at"] + timedelta(hours=2) <= now and not (code and claim):
            continue
        if visible(batch):
            yield batch, actions, claim


def latest_shift_plan(batches, allowed, now):
    for batch, actions, claim in shift_plans(batches, now, lambda b: b["id"] in allowed):
        if claim is None:
            return {"code": batch["id"][:10], "count": len(actions)}
    return None


def confirm_shift_plan(db, actor, batch, code, scope_visible):
    history = rows(
        db,
        """SELECT id,state,scope_json,user_text,created_at FROM chat_batches
        WHERE owner_id=:uid AND thread_id=:thread AND seq<:seq ORDER BY seq""",
        uid=actor.id,
        thread=batch["thread_id"],
        seq=batch["seq"],
    )
    candidates = list(
        shift_plans(history, now_business(db), lambda b: scope_visible(db, actor, b["scope_json"]), code)
    )
    if not candidates:
        return [], "当前没有可确认的有效处置单，请重新生成。", [], None
    if not code:
        pending = [p for p in candidates if p[2] is None]
        # When the newest preview was already confirmed, a repeated natural-language
        # confirmation must not silently execute an older preview.
        if pending and candidates[0][2] is None:
            candidates = pending
    if len(candidates) != 1:
        codes = "、".join(p[0]["id"][:10] for p in candidates)
        return [], f"有多份处置单（{codes}），请回复「确认执行处置单 编号」指定一份。", [], None

    preview, actions, claim = candidates[0]
    references = decoded(preview["scope_json"])["references"]
    if claim:
        return [], f"处置单 {preview['id'][:10]} 已确认，请查看本会话首次确认时的执行记录和回执。", references, None

    # The thread advisory lock spans tool commits. Persist the claim in the transaction
    # that also creates all subtasks, so recovery always resumes their original IDs.
    changed = execute(
        db,
        """UPDATE chat_batches SET scope_json=JSON_SET(scope_json,'$.shift_claim',:claim)
        WHERE id=:id AND owner_id=:uid AND thread_id=:thread
        AND COALESCE(JSON_TYPE(JSON_EXTRACT(scope_json,'$.shift_claim')),'NULL')='NULL'""",
        claim=batch["id"],
        id=preview["id"],
        uid=actor.id,
        thread=batch["thread_id"],
    )
    if changed.rowcount != 1:
        return [], "这份处置单已确认，请查看本会话的原执行记录。", references, None
    return [Task("dispatch", a["action"], a["target"], a["params"]) for a in actions], None, references, preview["id"]
