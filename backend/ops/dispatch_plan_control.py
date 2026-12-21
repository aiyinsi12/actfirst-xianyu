"""Persist explicit repair-dispatch choices and claim their exact business tasks."""

import json
import os
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ops import business
from ops.turn_plan import task_control
from ops.business_common import check_version, order_record
from ops.business_work import fresh_dispatch_order
from ops.chat_tools import decoded
from ops.core import execute, now_business, one, require

WORKFLOW = "repair_dispatch"
DISPATCH_ROLES = {"dispatcher", "regional"}
READ_ROLES = DISPATCH_ROLES | {"admin"}


def mode():
    configured = os.getenv("OPS_AGENT_DISPATCH_MODE", "off")
    return configured if configured in {"preview", "execute"} else "off"


class DispatchPlanControl(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["select", "confirm", "withdraw"]
    expected_version: int = Field(strict=True, ge=1)
    candidate_ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]] = Field(
        max_length=8
    )
    request_id: str | None = Field(
        default=None, min_length=1, max_length=96, pattern=r"^[A-Za-z0-9._:-]+$"
    )


def claim(db, actor, source, context, plan, selected, request_id, fingerprint):
    batch_id = uuid4().hex
    stamp = now_business(db)
    batch_context = {
        "account_version": actor.version,
        "references": [],
        "stores": context["stores"],
        "query_refs": context.get("query_refs", []),
        "plan_source": source["id"],
        "dispatch_confirmation": fingerprint,
        "turn_plan": task_control("confirm_task", source["id"]).model_dump(),
        "steps": [],
        "calls": [],
    }
    values = dict(bid=batch_id, tid=source["thread_id"], uid=actor.id)
    execute(
        db,
        """INSERT INTO chat_batches(id,thread_id,owner_id,request_id,user_text,scope_json,state,created_at)
        VALUES(:bid,:tid,:uid,:req,:text,:ctx,'EXECUTING',:stamp) ON DUPLICATE KEY UPDATE id=id""",
        **values,
        req=request_id,
        text=f"确认派工（{len(selected)} 单）",
        ctx=json.dumps(batch_context, ensure_ascii=False),
        stamp=stamp,
    )
    existing = one(
        db,
        "SELECT id FROM chat_batches WHERE owner_id=:uid AND request_id=:req FOR UPDATE",
        uid=actor.id,
        req=request_id,
    )
    require(existing["id"] == batch_id, "相同请求标识已用于不同的操作。", 409)
    for position, candidate in enumerate(selected):
        params = candidate["params"]
        execute(
            db,
            """INSERT INTO chat_subtasks(id,batch_id,last_batch_id,thread_id,position,agent,action,
            target,target_version,params_json,status)
            VALUES(:id,:bid,:bid,:tid,:position,'dispatch','dispatch',:target,:version,:params,'READY')""",
            id=uuid4().hex,
            bid=batch_id,
            tid=source["thread_id"],
            position=position,
            target=candidate["order_id"],
            version=params["version"],
            params=json.dumps(params),
        )
    execute(
        db,
        "UPDATE chat_threads SET updated_at=:stamp WHERE id=:tid",
        stamp=stamp,
        tid=source["thread_id"],
    )
    plan.update(claim=batch_id, state="running", confirmable=False)
    plan["steps"].append(
        {
            "id": str(len(plan["steps"]) + 1),
            "kind": "confirm",
            "agent": "dispatch",
            "title": "执行已确认的派工",
            "status": "running",
            "depends_on": [],
            "text": "正在办理已确认的工单。",
        }
    )
    return batch_id


def apply_control(db, actor, source, payload, *, enabled, is_expired, scope_visible):
    context = decoded(source["scope_json"])
    plan = context.get("plan") or {}
    require(
        plan.get("workflow") == WORKFLOW and scope_visible(db, actor, context),
        "当前范围内未找到此派工计划。",
        404,
    )
    require(actor.role in DISPATCH_ROLES, "当前岗位无权办理此计划。")
    is_confirm = payload.action == "confirm"
    require(bool(payload.request_id) == is_confirm, "只有确认操作需要请求标识。", 422)
    require(
        payload.action != "withdraw" or not payload.candidate_ids,
        "撤回请清空候选项。",
        422,
    )

    if is_confirm:
        fingerprint = {
            "plan_id": source["id"],
            "version": payload.expected_version,
            "candidate_ids": sorted(payload.candidate_ids),
        }
        previous = one(
            db,
            "SELECT thread_id,scope_json FROM chat_batches WHERE owner_id=:uid AND request_id=:req",
            uid=actor.id,
            req=payload.request_id,
        )
        if previous:
            saved = decoded(previous["scope_json"])
            require(
                previous["thread_id"] == source["thread_id"]
                and saved.get("dispatch_confirmation") == fingerprint,
                "相同请求标识已用于不同的操作。",
                409,
            )
            return None

    require(enabled, "当前为建议模式，暂不可提交派工。", 409)
    require(
        plan["version"] == payload.expected_version,
        "派工计划已更新，请刷新后重试。",
        409,
    )
    require(
        plan["state"] == "awaiting_confirmation" and not is_expired,
        "此派工计划已失效或已提交，请查看当前状态。",
        409,
    )
    requested = set(payload.candidate_ids)
    selected = [
        candidate for candidate in plan["candidates"] if candidate["id"] in requested
    ]
    require(
        len(selected) == len(payload.candidate_ids)
        and len({candidate["order_id"] for candidate in selected}) == len(selected),
        "请选择本计划中的候选，每张工单最多选择一种派工方式。",
        422,
    )
    batch_id = None
    if payload.action == "withdraw":
        plan.update(state="withdrawn", selected_candidate_ids=[], confirmable=False)
    elif is_confirm:
        require(
            requested and requested == set(plan["selected_candidate_ids"]),
            "请保存所选工单后再确认。",
            409,
        )
        if origin := context.get("advisory_origin"):
            from ops.advisories import require_advisory

            advisory = require_advisory(db, actor, origin["id"], origin["version"], lock=True)
            require(
                all(candidate["order_id"] in advisory["order_ids"] for candidate in selected),
                "工单已移出处置建议，请重新核对原单。", 409,
            )
        batch_id = claim(
            db, actor, source, context, plan, selected, payload.request_id, fingerprint
        )
    else:
        plan["selected_candidate_ids"] = [candidate["id"] for candidate in selected]
    plan["version"] += 1
    execute(
        db,
        "UPDATE chat_batches SET scope_json=:ctx WHERE id=:id",
        ctx=json.dumps(context, ensure_ascii=False),
        id=source["id"],
    )
    db.commit()
    return batch_id


def validate_task(db, actor, plan, batch, task):
    confirmation = decoded(batch["scope_json"]).get("dispatch_confirmation") or {}
    require(
        actor.role in DISPATCH_ROLES and confirmation.get("plan_id") == plan["id"],
        "当前账号或确认记录无法执行此派工。",
    )
    selected = set(confirmation["candidate_ids"])
    params = decoded(task["params_json"])
    require(
        task["action"] == "dispatch"
        and any(
            candidate["id"] in selected
            and candidate["order_id"] == task["target"]
            and candidate["params"] == params
            for candidate in plan["candidates"]
        ),
        "工单或办理参数与确认预览不一致。",
    )
    order = order_record(db, actor, task["target"], lock=True)
    check_version(order, params)
    require(
        "dispatch" in business.allowed_actions(actor, order)
        and fresh_dispatch_order(db, order),
        "工单已转入其他办理流程，请重新生成建议。",
        409,
    )
