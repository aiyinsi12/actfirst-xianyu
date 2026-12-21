"""Definitions shared by monthly reports, chat explanations and source drilldowns."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Measure:
    title: str
    unit: str
    kind: str
    time_field: str
    sources: tuple[str, ...]
    rule: str
    dimensions: tuple[str, ...] = ("store", "month")
    scope: str = "当前账号授权的门店"
    roles: tuple[str, ...] = ("regional", "finance", "admin")

    @property
    def snapshot(self):
        return "month" not in self.dimensions


REGISTRY = {
    "stores": Measure("可见门店", "家", "stores", "当前台账", ("stores",),
                      "按当前授权门店编号去重。门店台账没有历史月末快照。", ("store",)),
    "equipment": Measure("登记设备", "台", "equipment", "当前台账", ("equipment",),
                         "按当前台账设备编号去重。设备台账没有历史月末快照。", ("store",)),
    "fault_rate": Measure("设备故障率", "%", "equipment", "work_orders.created_at",
                          ("equipment", "work_orders"),
                          "期间内有有效报修的不同设备数 ÷ 当前登记设备数。同一设备多次报修只计一台，各月均使用当前台账作为分母。"),
    "repairs": Measure("有效报修工单", "张", "orders", "work_orders.created_at", ("work_orders",),
                      "按报修创建时间和工单编号统计，排除已取消工单。"),
    "repeat": Measure("重复报修设备", "台", "equipment", "work_orders.created_at",
                      ("work_orders", "equipment", "service_events"),
                      "每期期末向前 30 个上海日历日内，至少有两张当时有效报修单的设备，每台只计一次。"),
    "inspection_due": Measure("应巡检任务", "项", "inspections", "inspections.due_at", ("inspections",),
                              "按任务到期时间统计已到期的应巡检任务，包含已经提交的任务。"),
    "inspection_abnormal": Measure("首次巡检异常", "项", "inspections", "inspections.inspected_at",
                                   ("inspections",), "按首次现场提交时间统计首次读数超过任务上限的巡检单，后续复查和销项不改变统计。"),
    "maintenance_due": Measure("到期维保任务", "项", "maintenance", "maintenance_tasks.period_date",
                               ("maintenance_tasks",), "按上海业务日统计已生成的到期维保任务，包含已提交的任务。"),
    "maintenance_completed": Measure("已完成维保任务", "项", "maintenance", "maintenance_tasks.submitted_at",
                                     ("maintenance_tasks",), "按现场提交时间统计，正常与异常提交均计作一次维保执行。"),
    "spend": Measure("已结算费用", "元", "finance", "settlement_lines.created_at",
                     ("settlement_lines", "cost_items", "work_orders"), "按结算入账时间加总实际入账金额，可下钻到费用项。"),
    "open_overdue": Measure("当前逾期未完工工单", "张", "orders", "当前业务时钟", ("work_orders",),
                            "当前已到截止时间，且尚未完工、关闭或取消的工单，含以前月份积压。", ("store",)),
    "overdue": Measure("已超时工单", "张", "orders", "work_orders.due_at", ("work_orders", "repair_rounds", "service_events"),
                       "统计期间内到期的有效工单，按期末对应维修轮次核对，超过截止才完工或期末仍未完工均计入。"),
    "vendor": Measure("服务商按期完工率", "%", "orders", "work_orders.due_at",
                      ("work_orders", "repair_rounds", "service_events"),
                      "按截止时间前完工的外包单数 ÷ 期间内到期且在期末已分配服务商的有效工单数。",
                      ("store", "vendor", "month")),
}
