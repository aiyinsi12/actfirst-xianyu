"""Chinese execution evidence tied to the batch that actually produced the reply."""

from time import perf_counter

AGENTS = {
    "general": "通用问答",
    "inventory": "资产助手",
    "analytics": "统计分析助手",
    "maintenance": "维保助手",
    "dispatch_center": "值班助手",
    "guidance": "流程助手",
    "query": "台账查询",
    "router": "意图路由",
    "repair": "报修助手",
    "dispatch": "调度助手",
    "inspection": "巡检助手",
    "settlement": "结算助手",
}
ACTIONS = {
    "query_contracts": "服务合同清单",
    "query_public_dispatch": "查询台南公开派工",
    "query_shift_summary": "按当前工单整理交班摘要",
    "query_repeat_counts": "按设备核对重复报修",
    "query_repeat_completion": "查询最近实际完工",
    "query_repeat_backlog": "查询未结维修工单",
    "query_repeat_suggestions": "生成重复故障派工建议",
    "query_repeat_order": "核对原工单",
    "query_field_record": "核对原现场记录",
    "query_field_dispatch": "生成关联工单派工建议",
    "query_dispatch_counts": "统计门店有效报修",
    "query_dispatch_matches": "查询未结工单及适用合同",
    "query_dispatch_suggestions": "生成逐单派工建议",
    "query_store_status": "核对门店运维状态",
    "query_fault_rate_ranking": "按门店比较报修设备占比",
    "query_completion_ranking": "维修完成次数排名",
    "lookup_completed_rounds": "读取已完工的维修轮次",
    "lookup_repair_facts": "读取有效报修工单",
    "query_repair_ranking": "报修工单数量排名",
    "query_store_repairs": "门店最近维修记录",
    "query_overdue_targets": "查询超时工单及办理条件",
    "query_stores": "门店清单",
    "query_store_comparison": "授权门店对比",
    "query_equipment": "设备清单",
    "query_equipment_ranking": "门店设备数量排名",
    "query_orders": "工单清单",
    "query_repairs": "维修历史",
    "query_reminders": "催办记录",
    "query_inspections": "巡检台账",
    "query_fees": "费用台账",
    "query_guide": "办理流程",
    "query_maintenance": "预防性维保",
    "query_analytics": "经营分析",
    "query_dispatch_center": "值班调度队列",
    "get_equipment": "设备详情",
    "get_work_order": "工单详情",
    "get_inspection": "巡检详情",
    "get_trace": "费用溯源",
    "analyze_order": "工单分析",
    "analyze_cost": "费用分析",
    "report": "报修",
    "dispatch": "派工",
    "urge": "催办",
    "request_quote": "发起询价",
    "draft_settlement": "起草对账",
    "publish_template": "发布巡检模板",
}
STATES = {
    "routed": "已完成路由",
    "DONE": "完成",
    "BLOCKED": "受限",
    "NEEDS_CORRECTION": "等待更正",
    "AWAIT_SELECTION": "等待选择",
    "ok": "完成",
    "budget_exhausted": "达到生成上限",
    "invalid_label": "返回值未通过校验",
    "invalid": "模型回复不可用",
    "unavailable": "模型不可用",
    "clarified": "已询问缺少的条件",
    "repeat_clarification": "连续澄清",
    "corrected": "用户更正查询",
    "unknown": "未找到可执行的查询",
    "partial": "部分查询未完成",
}
MODES = {"rules": "规则路由", "tool": "业务工具", "fast": "本机模型快速分类", "thinking": "本机模型推理", "answer": "本机模型问答", "dialogue": "对话结果"}


def step(title, detail, started=None):
    item = {"title": title, "detail": detail}
    if started is not None:
        item["latency_ms"] = int((perf_counter() - started) * 1000)
    return item


def metric_step(agent, mode, latency, status):
    return {
        "title": MODES.get(mode, "历史执行"),
        "detail": f"{AGENTS.get(agent, '业务助手')} · {STATES.get(status, '状态已记录')}",
        "latency_ms": latency,
    }


def recorded_call(call):
    tool = ACTIONS.get(call["action"], "业务工具")
    target = call.get("target") or "当前授权范围"
    status = STATES.get(call.get("status"), "状态已记录")
    receipt = f"，回执 {call['receipt_id']}" if call.get("receipt_id") else ""
    return f"{tool} · {target} · {status}{receipt}"


def execution_view(context, metrics, receipt=None):
    calls = context.get("calls", [])
    if receipt:
        evidence = [f"{receipt['object_id']} · {receipt['message']}（回执 {receipt['id']}）"]
    else:
        view = context.get("knowledge", {}).get("view") or {}
        evidence = context.get("evidence") or view.get("evidence") or [recorded_call(call) for call in calls]
    steps = context.get("steps")
    if steps is None:
        steps = [metric_step(m["agent"], m["mode"], m["latency_ms"], m["status"]) for m in metrics]
    if not evidence and not steps:
        return {}
    return {"execution": {"evidence": evidence, "steps": steps, "legacy": "steps" not in context}}
