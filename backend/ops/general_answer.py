"""Plain model conversation with a separate input boundary and no business tools."""

import re
from datetime import datetime, timedelta, timezone

import httpx

from ops.chat_plan import (
    HUMAN_ONLY,
    choice_index,
    entities,
    explicit_command,
    ollama_answer,
    request_ollama,
    token_usage,
)
from ops.store_status import INTENT as STORE_STATUS
from ops.store_status import status_hint

INTENT = "general_answer"
TEXT_TASK = re.compile(r"^(?:请|帮我|请你|给我|为我|能不能|可以|麻烦你)*\s*(?:翻译|润色|改写|写(?:一[首段句篇封份个]|个)|translate\b|rewrite\b)", re.IGNORECASE)
CONCEPT = re.compile(r"^(?:请问|请解释|解释一下)?(?:什么是|什么叫|何谓)|是什么意思[？?。]?\s*$|为什么会(?:制冷|结冰|产生)|工作原理", re.IGNORECASE)
LOCAL = re.compile(r"我们(?:店|片区)|本(?:店|区|区域|月|周)|上(?:月|周)|最近|当前|这(?:张|台|家|笔|项)|那(?:张|台|家|笔|项)|所辖|辖区|公司|我的|编号")
HOME_USE = re.compile(
    r"家用|家里|我家|家庭|住宅|公寓|客厅|卧室|寝室|宿舍|睡觉|家电|"
    r"(?:空调|制冷|冷气).{0,12}(?:设|调|开|温度).{0,14}(?:舒服|舒适|适合|合适|合理|健康|凉快|省电)"
)
WORK_LEDGER = re.compile(
    r"门店|网点|店里|片区|所辖|公司|企业|授权|台账|工单|报修单|维修单|维修记录|巡检记录|结算|"
    r"本(?:店|区|月|周|台|批)|上(?:个)?[月周]|这(?:家店|台设备|张单)"
)
OPERATIONS = re.compile(
    r"运维|营业|门店|店铺|[\u4e00-\u9fa5]{1,12}店(?:[，。？！、\s]|$)|网点|分店|分号|片区|辖下|家当|"
    r"设备|资产|硬件|设施|冷柜|冷库|冰柜|制冷|空调|机组|配电箱|收银|机器坏|故障|坏掉|停机|"
    r"报修|报障|维修|修了|修过|没修|待修|在修|工单|派[工单]|指派|调度|值班|处置单|执行计划|催[办单]|催了|催过|跟催|"
    r"巡检|点检|复查|维保|保养|整改|验收|返修|完工|结算|对账|合同|报价|预占|审批|"
    r"费用|花出去|花了|花费|开销|支出|入账|没关单|待处理|最急|哪笔|哪一?家店|最大的一笔|下一页|上一页|并列|"
    r"只看|只算|再查|上个月呢|上月呢|本月呢|第一台|第[一二两三四五六七八九十0-9]+[台单家笔张项条]|"
    r"(?:这|那|该)(?:张单|单|台设备|项巡检|项维保)|"
    r"^(?:维修|运维|营业|继续|取消|取消待办|不用了|确认|撤回)$|\b(?:stores?|shops?|assets?|devices?|equipment|dispatch|repairs?|work orders?|inspections?|maintenance|contract|settlement|fees)\b",
    re.IGNORECASE,
)
SYSTEM = (
    "你是鲜域协作助手的通用问答。用用户的语言直接回答常识、概念、解释或写作问题。"
    "依据用户给出的文本作答。需要实时或企业内部数据时，说明当前没有相应数据。"
    "没有可用工具。不得宣称查阅或改动业务系统，不要输出工具结构、网页控件或命令路由。"
)
OFFLINE = "本地模型暂时不可用，通用问答暂时无法生成回复。"
BEIJING = timezone(timedelta(hours=8))
LANGUAGE_PURPOSE = re.compile(
    r"例句|例子|造.{0,4}句|举.{0,4}例|区别|怎么区分|理解|含义|措辞|说法|"
    r"改(?:写|成|用|得)|换(?:个说法|成)|解释|科普|教学|总结|润色|翻译|"
    r"(?:写|编|讲).{0,8}(?:便签|短信|段落|故事|文案|笑话|段子|双关)"
)
LEDGER_REQUEST = re.compile(
    r"^(?:请问|请|麻烦|帮我|帮忙|能否|能不能|再|继续)*\s*(?:查(?:询|一下|看|下)?|统计|核对|列出)"
    r"|(?:本|上)(?:个)?月|本周|上周|最近\s*\d+|当前授权|台账里|系统里"
)
WORK_ORDER_REFERENCE = re.compile(r"(?:[这那](?:一)?张|该)(?:工单|维修单)|(?:工单|维修单)(?:这|那)边")
PURPOSE = {
    "type": "object",
    "properties": {"route": {"type": "string", "enum": ["conversation", "operations"]}},
    "required": ["route"],
    "additionalProperties": False,
}
ROUTE_INSTRUCTION = (
    "识别最新一句话的用途，只返回 route。常识、概念辨析、英语练习、例句、"
    "虚构场景、笑话、双关以及对前文的改写、换一种解释或换受众均为 conversation，即使提到合同、门店、工单、巡检等。"
    "只有明确要查本工作台的真实数据、问系统内如何办理或要求实际操作才选 operations。"
    "仅参考对话中当前提供的上下文。无法确定时选 conversation。"
)


def needs_purpose_check(text, *, continuing=False):
    language_task = bool(LANGUAGE_PURPOSE.search(text))
    return (
        bool(OPERATIONS.search(text))
        and not (
            entities(text) or HUMAN_ONLY.search(text) or explicit_command(text)
            or choice_index(text) is not None or LEDGER_REQUEST.search(text.strip())
            or status_hint(text)
            or (not continuing and status_hint(text, {"intent": STORE_STATUS}) == "follow")
            or (not language_task and WORK_ORDER_REFERENCE.search(text))
        )
        and (continuing or language_task)
    )


def choose_purpose(text, history, record):
    messages = [
        {"role": "system", "content": ROUTE_INSTRUCTION},
        *({**message, "content": message["content"][:180]} for message in history[-24:]),
        {"role": "user", "content": text},
    ]
    choice = ollama_answer(messages, think=False, schema=PURPOSE, record=record, agent="router")
    return choice.get("route", "conversation")


def is_general(text, *, prior=None, explicit_only=False):
    phrase = text.strip()
    if TEXT_TASK.search(phrase):
        return True
    if entities(phrase) or HUMAN_ONLY.search(phrase) or explicit_command(phrase) or choice_index(phrase) is not None:
        return False
    if HOME_USE.search(phrase) and not WORK_LEDGER.search(phrase):
        return True
    if CONCEPT.search(phrase) and not LOCAL.search(phrase):
        return True
    return not explicit_only and not (OPERATIONS.search(phrase) or status_hint(phrase, prior))


def answer(text, history):
    local = datetime.now(BEIJING)
    reference = f"当前真实日历参考是北京时间 {local:%Y-%m-%d %H:%M}。相对日期以此计算，仍需对缺少的事实如实说明。"
    messages = [{"role": "system", "content": SYSTEM + reference}, *history, {"role": "user", "content": text}]
    try:
        output = request_ollama(messages, think=False, max_tokens=512, temperature=0.2, timeout=50)
        usage = token_usage(output, mode="answer")
        message = output["message"]
        content = message.get("content")
        if message.get("tool_calls") or not isinstance(content, str) or not content.strip():
            return "本地模型没有返回可用的文本回复。", "invalid", usage
        return content.strip()[:4000], "ok", usage
    except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
        return OFFLINE, "unavailable", None
