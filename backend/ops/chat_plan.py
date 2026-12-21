"""Turn source text into explicit, grounded tool tasks, without letting a model copy IDs."""

import json
import os
import re
from dataclasses import dataclass, field
from time import perf_counter

import httpx


ENTITY = re.compile(
    r"(?<![A-Za-z0-9_-])(?:WO-|IN-|CI-|CT-|IT-|ST(?=\d)|EQ(?=\d))[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*(?![A-Za-z0-9_-])",
    re.ASCII | re.I,
)
HUMAN_ONLY = re.compile(
    r"(?:同意|批准|审批通过|驳回).{0,10}(?:报价|加价|费用|结算|权限)|(?:报价|加价|费用|结算|权限).{0,10}(?:批准|通过|驳回)|(?:确认|直接|自动)(?:最终)?(?:验收|结算)|(?:授予|提升|修改)权限|代.+签字"
)
HELP = "我可以报修设备、查询或派发工单、查看巡检、准备对账。请提供设备号、工单号、巡检单号或费用项编号。"
APPROVAL = "这一步需要相应负责人在工作台核对单据并亲自确认。尚未执行审批或费用操作。"
QUESTION = re.compile(
    r"[?？]|[吗么呢]|有没有|有无|是否|可否|能否|几次|多少|几笔|几单|哪[里些个家台张]|为什么|谁|"
    r"怎么|如何|怎样|何时|什么时候|历史|记录|情况|进度|状态|查(?:查|询|看|下|一下)?|看一下|看看|"
    r"以前|曾经|过没|过的|过了|(?:报修|派工|催办|报价|结算)过|次数|流程|步骤|资料|材料|条件|规则|权限|"
    r"时间|说明一下|需要什么|需要哪些|应该|教程|指南|方法|了没|没有|成功没|没[。！!\s]*$|"
    r"已(?:经|办)|不要|不用|暂不|别(?:派|报|建|催)|不想|假如|如果|假设"
)
COMMAND = re.compile(
    r"^(?:(?:麻烦|请|帮忙|帮我|我要|给我|为我|替我|现在|先|再|然后|直接|把|将|对|给|为|这张|这台|工单|设备|费用项|编号)\s*)*"
    r"(?:报修|报障|建维修单|创建工单|上报故障|催办|催单|提醒处理|自动派工|派工|指派|"
    r"发起询价|提交询价|请求询价|创建|发布|新增|起草|准备|生成)"
)


def explicit_command(text):
    if QUESTION.search(text):
        return False
    # Identifiers may stand before or after the imperative. Remove only for intent recognition.
    return bool(COMMAND.match(ENTITY.sub(" ", text).strip()))


AGENT_TOOLS = {
    "repair": ("report", "get_work_order", "get_equipment"),
    "dispatch": ("get_work_order", "dispatch", "request_quote", "analyze_order", "urge"),
    "inspection": ("get_inspection", "publish_template", "get_equipment"),
    "settlement": ("get_trace", "draft_settlement", "analyze_cost"),
}
MODEL_DEFAULT = "qwen3.5:4b"


@dataclass
class Task:
    agent: str
    action: str
    target: str
    params: dict = field(default_factory=dict)
    status: str = "READY"


def entities(text):
    return list(dict.fromkeys(m.group() for m in ENTITY.finditer(text)))


def entity_kind(code):
    return code.upper().split("-")[0] if "-" in code else code[:2].upper()


def choice_index(text):
    m = re.fullmatch(
        r"(?:选|先查|查|第)?\s*([一二三四五六七八九1-9])\s*(?:个|项|笔|张|单)?[。！]?", text.strip()
    )
    if not m:
        return None
    n = m[1]
    return int(n) - 1 if n.isascii() else "一二三四五六七八九".index(n)


def request_ollama(messages, *, think, max_tokens, temperature, timeout, schema=None):
    endpoint = os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434").removesuffix("/v1").rstrip("/")
    model = os.getenv("OLLAMA_MODEL", MODEL_DEFAULT)
    payload = {
        "model": model, "messages": messages, "think": think, "stream": False,
        "options": {"temperature": temperature, "num_predict": max_tokens, "seed": 16},
    }
    if schema is not None:
        payload["format"] = schema
    with httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout, connect=3)) as client:
        response = client.post(endpoint + "/api/chat", json=payload)
        response.raise_for_status()
        output = response.json()
    if not isinstance(output, dict):
        raise ValueError("Unexpected model response")
    return output


def token_usage(output, *, mode):
    values = {
        key: output[name] for key, name in (
            ("prompt_tokens", "prompt_eval_count"), ("completion_tokens", "eval_count"),
        )
        if type(output.get(name)) is int and output[name] >= 0
    }
    return {"model": output.get("model") or os.getenv("OLLAMA_MODEL", MODEL_DEFAULT), "mode": mode, **values} if values else None


def ollama_answer(messages, *, think, schema, record, agent):
    """Native Ollama think flag is per request; the model only selects bounded labels."""
    started = perf_counter()
    status = "ok"
    try:
        output = request_ollama(
            messages, think=think, max_tokens=2000 if think else 80, temperature=0.6 if think else 0,
            timeout=30 if think else 15, schema=None if think else schema,
        )
        receive_usage = getattr(record, "usage", None)
        if receive_usage and (usage := token_usage(output, mode="thinking" if think else "fast")):
            receive_usage(usage)
        final = output["message"]["content"].strip()
        if output.get("done_reason") == "length":
            status = "budget_exhausted"
            return {}
        if think:
            # Grammar-constrained reasoning can exhaust the local 4B model's budget.
            # Validate only the final one-word answer; nothing free-form reaches the page.
            label = final.lower().strip('."` ')
            if label in schema["properties"]["next"]["enum"]:
                return {"next": label}
            status = "invalid_label"
            return {}
        answer = json.loads(final)
        if not isinstance(answer, dict) or any(
            answer.get(field) not in schema["properties"][field]["enum"] for field in schema["required"]
        ):
            status = "invalid_label"
            return {}
        return {field: answer[field] for field in schema["required"]}
    except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
        status = "unavailable"
        return {}
    finally:
        record(agent, "thinking" if think else "fast", int((perf_counter() - started) * 1000), status)


def read_action(target, text):
    kind = entity_kind(target)
    if kind == "WO":
        if re.search(r"分析|比较|归因|为什么", text):
            return Task("dispatch", "analyze_order", target)
        return Task("repair", "get_work_order", target)
    if kind == "IN":
        return Task("inspection", "get_inspection", target)
    if kind == "CI":
        complex_request = re.search(r"分析|比较|归因|差异|为什么", text)
        return Task("settlement", "analyze_cost" if complex_request else "get_trace", target)
    if kind == "EQ":
        return Task("repair", "get_equipment", target)
    return None


def task_for(target, text):
    kind = entity_kind(target)
    if not explicit_command(text):
        return read_action(target, text)
    if kind == "EQ" and re.search(r"巡检模板|巡检计划", text) and re.search(r"创建|发布|新增", text):
        days = re.search(r"(?:每|周期)\s*(\d+)\s*天", text)
        limit = re.search(r"(?:上限|阈值)\s*[:：]?\s*(-?\d+(?:\.\d+)?)", text)
        if days and limit:
            return Task(
                "inspection",
                "publish_template",
                target,
                {"frequency_days": int(days[1]), "limit_value": limit[1], "title": text[:150]},
            )
        return None
    if (
        kind == "WO"
        and re.search(r"派工|指派", text)
        and not re.search(r"建议|分析|比较|是否|怎么|能否", text)
    ):
        contract = next((x for x in entities(text) if entity_kind(x) == "CT"), None)
        amount = re.search(r"(?:金额|费用|预算|额度)\s*[:：¥￥]?\s*(\d+(?:\.\d{1,2})?)", text)
        if contract:
            if amount:
                return Task("dispatch", "dispatch", target, {"contract_id": contract, "amount": amount[1]})
            return None
        tech = re.search(r"(?:技师|技术员|工程师|指派给|派工给)\s*[:：]?\s*([A-Za-z][A-Za-z0-9_-]*)", text)
        if tech:
            return Task("dispatch", "dispatch", target, {"technician_id": tech[1]})
        return Task("dispatch", "dispatch", target) if re.search(r"自动派工|帮我派工|请派工", text) else None
    if kind == "WO" and re.search(r"催办|催单|提醒处理", text):
        return Task("dispatch", "urge", target)
    if kind == "WO" and "询价" in text and re.search(r"发起|提交|请求|请向", text):
        contract = next((x for x in entities(text) if entity_kind(x) == "CT"), None)
        return Task("dispatch", "request_quote", target, {"contract_id": contract}) if contract else None
    if kind == "CI" and re.search(r"(?:准备|生成|创建|起草)(?:结算|对账)", text):
        return Task("settlement", "draft_settlement", target)
    return read_action(target, text)


def plan_new(text, record):
    if HUMAN_ONLY.search(text) and not QUESTION.search(text):
        return [], APPROVAL
    all_ids = entities(text)
    targets = [x for x in all_ids if entity_kind(x) in {"EQ", "WO", "IN", "CI"}]
    if len(targets) > 1:
        clauses = re.split(r"[，,。；;\n]|然后|再(?=查|看|帮)|并(?=查|看)|同时", text)
        assigned = []
        for clause in clauses:
            clause_ids = [x for x in entities(clause) if x in targets]
            if len(clause_ids) == 1 and re.search(
                r"查|看|分析|报修|派工|巡检|溯源|追溯|对账|进度|状态", clause
            ):
                task = task_for(clause_ids[0], clause)
                if task:
                    assigned.append(task)
        if len(assigned) == len(targets) and len({x.target for x in assigned}) == len(targets):
            if re.search(r"[？?]|吗|能否|会不会|如果|假设|假如|不要|是否", text) and any(
                not t.action.startswith(("get_", "analyze_")) for t in assigned
            ):
                return [], "需要办理的动作和查询混在一起，请分别说明要查询或执行的事项。"
            return assigned, None
        options = [task_for(x, text) for x in targets]
        if any(x is None for x in options):
            return [], "请分别说明每个编号要办理的事项。"
        # A pending selection is durable. No business call before the user chooses.
        first = options[0]
        choices = [
            {"agent": x.agent, "action": x.action, "target": x.target, "params": x.params} for x in options
        ]
        first.target = ""
        first.params = {"choices": choices}
        first.status = "AWAIT_SELECTION"
        return [first], "请先选一项：" + "、".join(
            f"{n}. {x}" for n, x in enumerate(targets, 1)
        ) + "。可回复序号或原编号。"
    if targets:
        task = task_for(targets[0], text)
        if task:
            return [task], None
        return (
            [],
            "请补充操作所需信息：报修请说明故障现象；派工请提供工程师账号或合同与明确金额；巡检模板需提供周期及阈值。",
        )
    # Never manufacture tool parameters. A cheap classification may only select a help prompt.
    categories = {
        "repair": "请提供设备编号（如 EQ0001）和现场故障现象。",
        "dispatch": "请提供工单号和目标工程师账号。",
        "inspection": "请提供巡检单号（IN-…）或设备号。",
        "settlement": "请提供费用项编号（CI-…）以核对费用。",
    }
    schema = {
        "type": "object",
        "properties": {"agent": {"type": "string", "enum": [*categories, "unknown"]}},
        "required": ["agent"],
    }
    decision = ollama_answer(
        [
            {
                "role": "system",
                "content": "只选择运维业务类别：repair 报修；dispatch 派工；inspection 巡检；settlement 费用；其他 unknown。",
            },
            {"role": "user", "content": text[:800]},
        ],
        think=False,
        schema=schema,
        record=record,
        agent="router",
    )
    return [], categories.get(decision.get("agent"), HELP)
