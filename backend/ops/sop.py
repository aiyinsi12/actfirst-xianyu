"""Versioned operations procedures shipped with the workbench."""

import re
from dataclasses import asdict, dataclass

from fastapi import APIRouter, Depends, HTTPException

from ops.core import Actor, current_actor


router = APIRouter(prefix="/api/sop", tags=["运维操作规程"])


@dataclass(frozen=True)
class Procedure:
    id: str
    title: str
    scope: str
    summary: str
    clauses: tuple[tuple[str, str], ...] = ()
    version: str = "1.0"

    def citation(self):
        return {
            "kind": "sop",
            "id": self.id,
            "label": f"{self.title} · v{self.version}",
        }


# Source identifiers include the revision. Keep cited revisions addressable when publishing updates.
PROCEDURES = {
    "report": Procedure(
        "SOP-REPORT-1.0", "设备报修与响应时限", "门店设备报修 · 店员、店长、区域调度、区域负责人及维修工程师",
        "店员、店长、区域调度、区域负责人或维修工程师可以在设备台账选中设备，填写故障描述和紧急程度后报修。同一设备已有相同未结故障时会关联原工单。",
        (
            ("1. 报修记录", "填写设备、故障现象和紧急程度。通过协作助手提交前，先核对草稿中的设备和故障。"),
            ("2. 处理时限", "新建普通报修以创建时刻起算 8 小时，新建紧急报修起算 2 小时。关联已有工单时沿用原单截止时间。"),
        ),
    ),
    "cold": Procedure(
        "SOP-COLD-1.0", "冷柜温度异常处置", "制冷设备 · 门店巡检和维修处理",
        "记录冷柜的实际温度、测量时间和设备编号，对照该设备巡检任务配置的上限。超限时记录异常并跟进关联维修。维修验收后录入复查读数。",
        (
            ("1. 记录现场读数", "在对应巡检单录入实际温度及异常说明，按照现场记录要求提交照片。以巡检单的上限判断是否超限。"),
            ("2. 跟进维修", "巡检结果超限会关联紧急维修工单。若现场没有待办巡检单，也可从设备台账报修，注明故障及读数。"),
            ("3. 验收后复查", "工单通过验收后，回到原巡检单记录复查读数。仍然超限时继续整改，复查合格后销项。"),
        ),
    ),
    "dispatch": Procedure(
        "SOP-DISPATCH-1.0", "维修派工", "待派工工单 · 区域调度及区域负责人",
        "区域调度或区域负责人在待派工工单选择派工。内部工程师须匹配片区和设备技能；外包可用有效合同约定价，询价工单则须先经区域负责人批准报价，再预占额度并派工。",
    ),
    "approve_quote": Procedure(
        "SOP-QUOTE-1.0", "维修报价审批", "服务商报价 · 当前片区的区域负责人",
        "当前片区的区域负责人负责报价审批。在工单的报价记录核对待审批版本、金额和合同后，由区域负责人亲自批准或驳回。提交人不能审批自己的报价。",
    ),
    "verify": Procedure(
        "SOP-VERIFY-1.0", "维修验收", "待验收的维修工单 · 门店店长",
        "维修人员提交现场完工记录后，门店店长在待验收工单核对本轮维修记录和现场证据，亲自通过验收或填写原因退回返修。通过验收后工单关闭。",
    ),
    "rework": Procedure(
        "SOP-REWORK-1.0", "退回返修与加价", "退回返修及换商 · 门店店长、区域负责人和维修方",
        "店长退回验收后会开启下一轮返修，保留原费用授权。服务商提出的返修加价须经区域负责人审批；加价被驳回后可按原批准价格继续返修，或由区域负责人确认更换服务商。旧服务商已履约费用由店长独立核实。",
    ),
    "settle": Procedure(
        "SOP-SETTLE-1.0", "维修费用对账与结算", "已验收的维修费用 · 财务、区域负责人和区域调度",
        "工单关闭、费用对应的维修轮次通过验收后，财务、区域负责人或调度可以起草对账。财务人员核对合同、报价版本及验收轮次后亲自确认结算，预占转实扣。换商前已履约的旧商费用须由店长独立核实。",
        (
            ("1. 核对验收轮次", "确认工单已关闭，费用项对应的维修轮次通过验收。换商前的费用需核对店长独立核实记录。"),
            ("2. 核对费用依据", "费用金额和批准版本须与已批准的报价或合同授权一致。"),
            ("3. 对账后确认结算", "先生成对账草案，再由授权财务人员确认结算。查看结果时以具体费用项和已保存的结算记录为准。"),
        ),
    ),
    "inspect": Procedure(
        "SOP-INSPECT-1.0", "巡检异常整改与复查", "门店巡检 · 店员、店长及维修工程师",
        "店员、店长或维修工程师在待巡检任务填写现场读数和说明。读数超过上限会关联紧急维修工单。工单验收关闭后再提交现场复查值，复查合格后销项，仍超限则继续整改。",
    ),
    "maintenance": Procedure(
        "SOP-MAINTENANCE-1.0", "预防性维保与异常转报修", "设备保养任务 · 区域负责人和任务责任人",
        "区域负责人发布保养计划。任务责任人在待办中填写保养结果和现场说明，按要求提交照片或文件。发现异常时可从任务转为维修工单，并从设备档案回查保养历史。",
    ),
}
BY_ID = {procedure.id: procedure for procedure in PROCEDURES.values()}
DOCUMENT = re.compile(r"(?<![A-Za-z0-9])SOP(?![A-Za-z0-9])|操作规程|运维规程|制度依据|规范条款|规程出处", re.I)
ELIGIBILITY = re.compile(r"(?:可不可以|能不能|能否|是否能|是否可以|能|可以)\s*(?:进行|确认)?结算")
TOPICS = (
    ("cold", r"(?:冷柜|冰柜|制冷设备).*(?:温度|升温|超限|报警|制冷)|温度异常"),
    ("inspect", r"巡检|巡查|销项"),
    ("rework", r"返修|退回|换商"),
    ("maintenance", r"维保|保养"),
    ("settle", r"结算|对账"),
    ("approve_quote", r"报价|加价"),
    ("verify", r"验收"),
    ("dispatch", r"派工|指派"),
    ("report", r"报修|响应时限|处理时限"),
)


def match(text):
    if ELIGIBILITY.search(text):
        return "settle"
    if (re.search(r"冷柜|冰柜|冷藏柜|制冷设备", text)
            and re.search(r"温度|升温|超限|报警|不制冷", text)
            and re.search(r"(怎么|怎样|如何)(处理|处置|办|应对)[呢啊？?。]*$", text)):
        return "cold"
    if not DOCUMENT.search(text):
        return None
    return next((topic for topic, pattern in TOPICS if re.search(pattern, text)), "")


@router.get("/{source_id}")
def detail(source_id: str, _actor: Actor = Depends(current_actor)):
    procedure = BY_ID.get(source_id)
    if procedure is None:
        raise HTTPException(404, "该版本的操作规程不存在。")
    return asdict(procedure)
