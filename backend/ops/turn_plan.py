"""Validated routing decisions for a single turn. Execution uses the existing workflow state."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ops.chat_plan import AGENT_TOOLS, ENTITY, entity_kind
from ops.chat_trace import ACTIONS

WORKFLOWS = {"repair_dispatch", "repeat_fault", "field_handoff", "advisory_dispatch", "shift_brief"}
FLOWS = WORKFLOWS | {action for actions in AGENT_TOOLS.values() for action in actions}
KNOWLEDGE_INTENTS = {action[6:] for action in ACTIONS if action.startswith("query_")} | {
    "assistant_identity", "assistant_help", "dispatch_help", "user_identity", "business_lookup",
    "current_time", "business_time", "calendar",
}
SLOT_KINDS = {"work_order_id": "WO", "equipment_id": "EQ", "store_id": "ST",
              "inspection_id": "IN", "cost_item_id": "CI"}
SLOTS_BY_KIND = {kind: slot for slot, kind in SLOT_KINDS.items()}
TaskId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class PlanPart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StartFlow(PlanPart):
    command: Literal["start_flow"] = "start_flow"
    flow: str

    @field_validator("flow")
    @classmethod
    def known_flow(cls, value):
        if value not in FLOWS:
            raise ValueError("Unknown flow")
        return value


class SetSlots(PlanPart):
    command: Literal["set_slots"] = "set_slots"
    slots: dict[str, str] = Field(min_length=1)

    @field_validator("slots")
    @classmethod
    def known_slots(cls, slots):
        for name, value in slots.items():
            if not ENTITY.fullmatch(value) or SLOT_KINDS.get(name) != entity_kind(value):
                raise ValueError("Unknown slot or incompatible identifier")
        return slots


class TaskControl(PlanPart):
    command: Literal["cancel_task", "resume_task", "confirm_task"]
    task_id: TaskId


Command = Annotated[StartFlow | SetSlots | TaskControl, Field(discriminator="command")]


class TaskTurnPlan(PlanPart):
    commands: list[Command]


class KnowledgeTurnPlan(PlanPart):
    intents: list[str] = Field(min_length=1)

    @field_validator("intents")
    @classmethod
    def known_intents(cls, intents):
        if not KNOWLEDGE_INTENTS.issuperset(intents):
            raise ValueError("Unknown knowledge intent")
        return intents


class TurnPlan(PlanPart):
    task: TaskTurnPlan | None
    knowledge: KnowledgeTurnPlan | None
    chitchat: PlanPart | None


def task_control(command, task_id):
    commands = [TaskControl(command=command, task_id=task_id)] if task_id else []
    return task_plan(commands)


def task_plan(commands):
    return TurnPlan(task=TaskTurnPlan(commands=commands), knowledge=None, chitchat=None)


def answer_plan(*intents, chitchat=False):
    is_chat = chitchat or any(intent in ("general_answer", "greeting", "thanks") for intent in intents)
    intents = list(dict.fromkeys(intent for intent in intents if intent in KNOWLEDGE_INTENTS))
    return TurnPlan(
        task=None,
        knowledge=KnowledgeTurnPlan(intents=intents) if intents else None,
        chitchat=PlanPart() if is_chat else None,
    )


def slot_for(code, references):
    if code in references and (name := SLOTS_BY_KIND.get(entity_kind(code))):
        return SetSlots(slots={name: code})
    return None


def resolve_plan(context, tasks=(), *, task_needs_input=False):
    """Summarize only the selected route, from server-resolved actions and references."""
    plan = context.get("plan") or {}
    workflow = plan.get("scenario") or plan.get("workflow")
    if workflow in WORKFLOWS:
        return task_plan([StartFlow(flow=workflow)])
    if context.get("plan_source"):
        return task_control("confirm_task" if tasks else "resume_task", context["plan_source"])
    commands = []
    refs = set(context.get("references", ()))
    for task in tasks:
        commands.append(StartFlow(flow=task.action))
        if slot := slot_for(task.target, refs):
            commands.append(slot)
    if plan:
        intents = []
        for item in plan["steps"]:
            kind = item.get("kind")
            if kind == "confirm":
                actions = dict.fromkeys(row["action"] for row in item.get("frozen", ()))
                for action in actions or ("urge",):
                    commands.append(StartFlow(flow=action))
            elif kind not in {"unresolved", "detail"}:
                default = {"overdue": "overdue_targets", "recent": "store_repairs"}.get(kind, "business_lookup")
                spec = item.get("query_spec") or item.get("spec") or {}
                intents.append(spec.get("intent") or default)
            elif kind == "detail":
                commands.append(StartFlow(flow=item["action"]))
                if slot := slot_for(item["target"], refs):
                    commands.append(slot)
        if intents:
            knowledge = answer_plan(*intents).knowledge
        else:
            knowledge = None
    else:
        intent = context.get("intent")
        if intent in {"general_answer", "greeting", "thanks"}:
            return answer_plan(chitchat=True)
        if intent == "user_scope":
            intent = "stores"
        knowledge = answer_plan(intent).knowledge
    return TurnPlan(
        task=TaskTurnPlan(commands=commands) if commands or task_needs_input else None,
        knowledge=knowledge, chitchat=None,
    )
