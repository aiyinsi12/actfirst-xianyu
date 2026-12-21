export const roles = {clerk:'门店店员', manager:'门店店长', dispatcher:'区域调度', regional:'区域负责人', technician:'维修工程师', vendor:'外包服务商', finance:'财务', admin:'平台管理员'}
export const states = {
 open:'待派工',sourcing:'询价中',dispatched:'已派工',in_progress:'维修中',awaiting_acceptance:'待验收',
 rework:'返修中',closed:'已关单',cancelled:'已取消',none:'无',pending:'待审批',approved:'已批准',
 rejected:'已驳回',drafted:'已起草',settled:'已结算',reserved:'已预占',released:'已释放',due:'待巡检',
 abnormal:'异常待复查',passed:'已通过',resolved:'已销项',normal:'普通',urgent:'紧急',
 high:'高',low:'低',medium:'中',initial:'初修',surcharge:'增项',overdue:'已超时',active:'有效',submitted:'已提交',returned:'已退回',accepted:'已验收',completed:'已完工',reserve:'预占',spend:'实扣',release:'释放',contract_service:'合同约定服务',rework_extra:'返修附加费',original:'初修报价',needs_review:'待核实'
}
export const actionNames = {sla_escalated:'逾期升级',verify_prior_cost:'核实原服务商已履约费用',reject_prior_cost:'确认未履约并释放额度',urge:'催办工单',report:'新建报修',dispatch:'派工',accept:'接单',complete:'提交完工',verify:'通过验收',return_repair:'退回返修',request_quote:'发起询价',quote:'提交报价',approve_quote:'批准报价',reject_quote:'驳回报价',change_vendor:'更换服务商',cancel:'取消工单',draft_settlement:'起草对账',settle:'确认结算',inspect:'提交巡检',recheck:'复查销项',publish_template:'发布巡检模板',access_change:'调整账号权限'}
Object.assign(actionNames, {submit_maintenance:'提交维保记录',repair_maintenance:'转维修工单'})
export const label = value => states[value] ?? roles[value] ?? actionNames[value] ?? value ?? '—'
const businessTime = new Intl.DateTimeFormat('sv-SE',{
  timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'
})
export function utcTimestamp(input) {
  if (!input) return NaN
  const iso = String(input).replace(' ', 'T')
  // MySQL DATETIME values without a zone represent UTC.
  return Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : iso + 'Z')
}
export function time(input) {
  if (!input) return '—'
  const raw = String(input)
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw
  const instant = utcTimestamp(input)
  return Number.isNaN(instant) ? raw : businessTime.format(instant)
}
export function orderOverdue(order, now) {
  return !['closed', 'cancelled', 'awaiting_acceptance'].includes(order.status)
    && utcTimestamp(order.due_at) <= utcTimestamp(now)
}
export const money = v => v == null ? '—' : '¥' + Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})
export const settlementLabel = v => ({none:'无结算记录',open:'待结算',drafted:'对账中',settled:'已结算'}[v] || '未记录')
export const statusClass = v => ['urgent','abnormal','rejected','overdue','rework'].includes(v)?'warning':['closed','approved','passed','settled','resolved'].includes(v)?'good':['pending','sourcing','awaiting_acceptance','due','drafted'].includes(v)?'pending':'neutral'
export const inspectionLabel = status => ({late:'已逾期',scheduled:'待执行',rectifying:'整改中',passed:'已完成',resolved:'已销项'}[status] || label(status))
export function inspectionTime(input, clock) {
 const stamp=time(input)
 return clock && stamp.slice(0,10)===time(clock).slice(0,10) ? '今日 '+stamp.slice(11) : stamp
}
export const priority = v => label(v)
export const fieldNames = {role:'角色',id:'编号',name:'名称',region_id:'区域',region_name:'区域名称',store_id:'门店',equipment_id:'设备',title:'事项',status:'状态',priority:'优先级',version:'版本',round_no:'维修轮次',assignee_id:'执行人员',vendor_id:'服务商',financial_status:'费用审批',settlement_status:'结算状态',amount:'金额',work_order_id:'工单',inspection_id:'巡检单',cost_item_id:'费用项',contract_id:'合同',created_at:'创建时间',updated_at:'更新时间',due_at:'截止时间',action:'操作',actor_id:'经办人',note:'说明',reference:'关联编号',category:'类别',source:'来源',quote_id:'报价单',requested_at:'发起时间',closed_at:'关单时间',accepted_at:'接单时间',completed_at:'完工时间',created_by:'发起人',unit_limit:'合同约定服务价',ceiling:'合同额度',reserved_amount:'预占额度',spent_amount:'已用额度',reading:'读数',limit_value:'阈值',template_id:'模板',period_key:'巡检周期',frequency_days:'周期天数',version_no:'版本号',store:'门店',order:'工单',work_order:'工单',equipment:'设备',inspection:'巡检',inspections:'巡检记录',quotes:'报价与审批',rounds:'维修轮次',cost_item:'费用项',cost_items:'费用项',ledger:'额度流水',audit:'审计事件',receipts:'执行回执',events:'操作时间线',attachments:'证据附件',type:'类型',event:'事件',message:'说明',receipt_id:'回执',reason:'原因',actor:'经办人',agent:'智能助手',source_report:'来源报障',source_inspections:'来源巡检',funding_entries:'额度流水',agent_receipts:'AI 执行回执',reported_by:'报障人',reported_at:'报障时间',order_id:'工单',accepted_round:'已验收轮次',revision_no:'报价修订',decision:'验收决定',decision_by:'决策人',decision_note:'决定说明',decision_at:'决定时间',work_note:'维修记录',evidence_id:'证据附件',completed_by:'完工人员',technician_id:'工程师',submitted_by:'提交人',finance_id:'财务确认人',approval_version:'批准版本',approved_version:'批准版本',acceptance_round:'验收轮次',audit_id:'审计记录',is_agent:'AI 执行',valid_from:'生效日期',valid_until:'截止日期',available_amount:'可用额度',filename:'文件名',file_size:'文件大小',mime:'文件类型',recheck_value:'复查读数',recheck_note:'复查意见',reviewer_id:'复查人',inspector_id:'巡检人',reviewed_at:'复查时间',inspected_at:'巡检时间',escalated_at:'升级时间',serial_no:'序列号',serial_number:'序列号',address:'地址',reporter_id:'报障人',approved_by:'批准人',approval:'审批',approval_id:'审批编号',settlement:'结算单',amount_committed:'承诺金额',kind:'类别',equipment_name:'设备名称',store_name:'门店名称',contract:'外包合同'}
export function valueText(k,v) {
 if(v==null||v==='')return '—'
 if(k==='settlement_status')return settlementLabel(v)
 if(typeof v==='boolean')return v?'是':'否'
 if(k==='is_agent')return v?'是':'否'
 if(k.endsWith('_at')||k==='now')return time(v)
 if(['amount','unit_limit','ceiling','available_amount','reserved_amount','spent_amount'].includes(k))return money(v)
 return String(label(v))
}



export function chatSummary(text, result) {
  const items = result?.items
  if (result?.summary_text) return result.summary_text
  if (!items?.length) return result?.all_items ? (text || '').replace(" 这一页没有记录。", "") : text
  const detailLines = new Set(items.map((item, index) => (index + 1) + '. ' + item.label))
  const summary = (text || '').split('\n').filter(line => !detailLines.has(line)).join('\n')
  return result.all_items ? summary.replace(/ 当前显示第 \d+–\d+ 条。/g, '').replace(/\n回复“下一页”可继续查看。$/, '') : summary
}

// Format the saved, deterministic cost-tool response, including historical messages.
// Any unrecognized content stays in the original chat text.
export function chatCostTrace(message) {
  if (message.role !== 'assistant' || message.plan || message.query_result || !message.text) return null

  const [summary, asset, ...related] = message.text.split('。').map(part => part.trim()).filter(Boolean)
  const cost = summary?.match(/^费用项 (?<id>CI-[\w-]+)，工单 (?<order>WO-[\w-]+)，第 (?<round>\d+) 轮维修，金额 (?<amount>¥-?\d+(?:\.\d+)?)，状态：(?<status>[^，]+)，批准人 (?<approver>.+)$/)?.groups
  if (!cost || !message.execution?.steps?.some(step =>
    step.title === '取得工具结果' && step.detail === `费用溯源 · ${cost.id} · 完成`
  )) return null

  const equipment = asset?.match(/^设备 (EQ[\w-]+)，关联维修 (\d+) 轮$/)
  const receipts = related.pop()?.match(/^关联 (\d+) 条 AI 执行回执$/)
  if (!equipment || !receipts) return null

  const rejected = []
  if (related[0]?.startsWith('已驳回报价：')) {
    for (const quote of related.shift().slice('已驳回报价：'.length).split('、')) {
      const entry = quote.match(/^(?<id>QT-[\w-]+)（(?<amount>¥-?\d+(?:\.\d+)?)）$/)?.groups
      if (!entry) return null
      rejected.push({ ...entry })
    }
  }

  const settlementText = related.shift()
  const settlement = settlementText?.match(/^结算单 (?<id>SL-[\w-]+)，财务确认金额 (?<amount>¥-?\d+(?:\.\d+)?)$/)?.groups
  if (related.length || (settlementText && !settlement)) return null
  return {
    ...cost, device: equipment[1], rounds: equipment[2], receipts: receipts[1],
    rejected, settlement: settlement ? { ...settlement } : null,
  }
}
