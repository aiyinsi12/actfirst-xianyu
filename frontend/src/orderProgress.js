import {label, settlementLabel, time} from './format.js'

const unrecorded = '未记录'
const timestamp = value => value ? time(value) : unrecorded
const quoteStages = {pending:'报价待审批', approved:'报价已批准，等待派工', rejected:'报价已驳回'}

// Only consume rows from the authenticated detail response, including for older repair rounds.
export function orderProgress(order) {
  const n = order.round_no
  const rounds = order.rounds || []
  const round = rounds.find(row => row.round_no === n)
  const previous = rounds.find(row => row.round_no === n - 1)
  const events = [...(order.events || [])].reverse()
  const event = (action, number) => events.find(row =>
    row.action === action && (number === undefined || row.round_no === number))
  const handler = order.assignee_id || order.vendor_id || round?.technician_id || round?.vendor_id
  const currentQuote = (order.quotes || []).reduce((latest, row) => {
    if (row.round_no !== n) return latest
    return !latest || row.revision_no > latest.revision_no ? row : latest
  }, null)
  let title = label(order.status)
  let fields = []
  let actions = []
  let quote = null
  let evidence = null
  switch (order.status) {
    case 'open': {
      const change = event('change_vendor', n - 1)
      title = change ? '重新安排维修' : '等待安排维修'
      fields = [['执行人', handler || '尚未指派'], ['截止时间', timestamp(order.due_at)]]
      if (change) fields.push(['换商记录', change.message || unrecorded])
      actions = ['dispatch', 'request_quote']
      break
    }
    case 'sourcing':
      quote = currentQuote && Object.hasOwn(quoteStages, currentQuote.status) ? currentQuote : null
      title = quoteStages[quote?.status] || (order.financial_status === 'none' ? '等待服务商报价' : '询价进展')
      fields = [['服务商', order.vendor_id || unrecorded]]
      if (!quote && order.financial_status !== 'none') fields.push(['费用审批', label(order.financial_status)], ['报价明细', '暂无可见记录'])
      if (quote?.status === 'rejected') fields.push(['驳回意见', quote.decision_note || unrecorded])
      actions = quote?.status === 'pending' ? ['approve_quote','reject_quote'] :
        quote?.status === 'approved' ? ['dispatch'] : ['quote']
      break
    case 'dispatched':
      title = '已派工，等待接单'
      fields = [['执行方', handler || unrecorded], ['派工时间', timestamp(event('dispatch', n)?.created_at)]]
      actions = ['accept']
      break
    case 'in_progress': {
      const accepted = event('accept', n)
      title = '正在维修'
      fields = [['执行方', handler || unrecorded], ['最近进展', round?.work_note || accepted?.message || unrecorded]]
      if (accepted) fields.push(['接单时间', timestamp(accepted.created_at)])
      actions = ['complete']
      break
    }
    case 'rework':
      title = '退回返修'
      quote = currentQuote && Object.hasOwn(quoteStages, currentQuote.status) ? currentQuote : null
      fields = [['执行方', handler || unrecorded], ['退回原因', (previous?.decision === 'returned' && previous.decision_note) || unrecorded]]
      if (quote?.status === 'rejected') {
        fields.push(['驳回意见', quote.decision_note || unrecorded])
        if (quote.kind === 'rework_extra') fields.push(['履约依据', '按原价授权继续返修'])
      }
      actions = quote?.status === 'pending' ? ['approve_quote','reject_quote'] : ['complete']
      break
    case 'awaiting_acceptance':
      title = '等待店长验收'
      fields = [['完工人员', round?.completed_by || unrecorded], ['完工时间', timestamp(round?.completed_at)],
        ['维修说明', round?.work_note || unrecorded]]
      evidence = (order.attachments || []).find(item => item.id === round?.evidence_id)
      actions = ['verify', 'return_repair']
      break
    case 'closed': {
      const verified = event('verify', n)
      title = '维修已关单'
      fields = [['关单时间', timestamp(order.accepted_at || (round?.decision === 'accepted' && round.decision_at) || verified?.created_at)],
        ['验收结果', (round?.decision === 'accepted' ? round.decision_note || '验收通过' : null) || verified?.message || unrecorded],
        ['结算状态', settlementLabel(order.settlement_status)]]
      break
    }
    case 'cancelled': {
      const cancelled = event('cancel')
      title = '工单已取消'
      const message = cancelled?.message || ''
      const reason = message.includes('原因：') ? message.slice(message.indexOf('原因：') + 3).trim() : message
      fields = [['取消时间', timestamp(cancelled?.created_at)], ['取消原因', reason || unrecorded],
        ['结算状态', settlementLabel(order.settlement_status)]]
      break
    }
  }
  return {title, fields, quote, evidence, actions: actions.filter(a => order.allowed_actions?.includes(a))}
}
