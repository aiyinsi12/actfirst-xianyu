<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { aborted, api, enc, post } from './api'
import { label, time } from './format'

const props = defineProps({ user: { type: Object, required: true } })
const emit = defineEmits(['open-detail', 'open-chat'])
const supervisor = computed(() => ['dispatcher', 'regional'].includes(props.user.role))
const queues = [
  ['pending', '待派工'], ['overdue', '已逾期'], ['repeat', '重复报障'],
  ['automatic', '自动处置'], ['exceptions', '需人工处理'], ['inbox', '我的通知'],
]
const active = ref(supervisor.value ? 'pending' : 'inbox')
const data = ref({})
const error = ref('')
const busy = ref(false)
const saving = ref(false)
const page = ref(1)
const resultPage = ref({ items: [], total: 0 })
const storeFilter = ref('')
const statusFilter = ref('')
const query = ref('')
const advisoryKinds = {
  repeat_repair: '重复报障', overdue_backlog: '逾期积压', contract_shortfall: '合同额度不足',
}
const advisoryType = ref('')
const advisoryErrors = ref({})
const previewing = ref(null)
const previewRequests = new Map()
const repeatedAssets = computed(() => {
  const grouped = new Map()
  for (const order of resultPage.value.items) {
    if (!grouped.has(order.equipment_id)) grouped.set(order.equipment_id, { ...order, orders: [] })
    grouped.get(order.equipment_id).orders.push(order)
  }
  return [...grouped.values()]
})
const visible = computed(() => active.value === 'repeat' ? repeatedAssets.value : resultPage.value.items)
const pageCount = computed(() => Math.max(1, Math.ceil(resultPage.value.total / 15)))
const isAdvisories = computed(() => active.value === 'advisories')
const advisoriesEnabled = computed(() => Boolean(data.value.advisories_enabled))
const tabs = computed(() => {
  if (!supervisor.value) return queues.filter(([key]) => key === 'inbox')
  return advisoriesEnabled.value ? [queues[0], ['advisories', '处置建议'], ...queues.slice(1)] : queues
})
const policy = computed(() => data.value.policy)
const persisted = computed(() => ['automatic', 'inbox'].includes(active.value))
let timer
let request = 0
let viewChange = 0
let mounted = true

async function refresh() {
  const current = ++request
  const queue = active.value
  busy.value = true
  try {
    const params = new URLSearchParams({page: page.value, size: '15'})
    let path = '/dispatch-center/advisories'
    if (queue === 'advisories') {
      if (advisoryType.value) params.set('kind', advisoryType.value)
    } else {
      path = '/dispatch-center/queues/' + queue
      params.set('store_id', storeFilter.value)
      params.set('status', statusFilter.value)
      params.set('q', query.value.trim())
    }
    const [summary, records] = await Promise.allSettled([
      api('/dispatch-center?summary=true'), api(path + '?' + params),
    ])
    if (!mounted || current !== request) return
    if (summary.status === 'rejected') throw summary.reason
    data.value = summary.value
    if (queue === 'advisories' && (!advisoriesEnabled.value || records.value?.enabled === false)) {
      data.value.advisories_enabled = false
      active.value = supervisor.value ? 'pending' : 'inbox'
      return
    }
    if (records.status === 'rejected') throw records.reason
    error.value = ''
    resultPage.value = records.value
    page.value = records.value.page
  } catch (issue) {
    if (mounted && current === request && !aborted(issue)) error.value = issue.message
  } finally {
    if (mounted && current === request) busy.value = false
  }
}

const previewKey = row => `${row.id}:${row.version}`
async function openAdvisoryPlan(row) {
  if (!row.can_preview || previewing.value) return
  const key = previewKey(row)
  const {id: account, version} = props.user
  const startedOn = viewChange
  if (!previewRequests.has(key)) previewRequests.set(key, crypto.randomUUID())
  previewing.value = key
  delete advisoryErrors.value[key]
  const stillCurrent = () => mounted && props.user.id === account && props.user.version === version
  try {
    const result = await post('/chat/advisories/' + enc(row.id) + '/plan', {
      expected_version: row.version, request_id: previewRequests.get(key),
    })
    if (!stillCurrent() || !isAdvisories.value || startedOn !== viewChange) return
    if (!result?.thread_id) throw new Error('暂时无法打开派工候选，请重试。')
    emit('open-chat', result.thread_id)
  } catch (issue) {
    if (stillCurrent() && !aborted(issue)) {
      advisoryErrors.value[key] = issue.message + (
        issue.status === 409 && !issue.message.includes('刷新') ? ' 请刷新后核对最新建议。' : ''
      )
    }
  } finally {
    if (stillCurrent() && previewing.value === key) previewing.value = null
  }
}
async function updatePolicy(enabled) {
  saving.value = true
  try {
    await api('/dispatch-center/policy', {
      method: 'PUT', body: { enabled, revision: policy.value.revision },
    })
    await refresh()
  } catch (issue) {
    if (!aborted(issue)) error.value = issue.message
  } finally {
    saving.value = false
  }
}
async function openOrder(row) {
  if (active.value === 'inbox' && !row.read_at) {
    try {
      await post('/dispatch-center/inbox/' + row.id + '/read')
      await refresh()
    } catch (issue) {
      if (!aborted(issue)) error.value = issue.message
      return
    }
  }
  if (mounted) emit('open-detail', 'orders', { id: row.order_id || row.id })
}
function resetPage() {
  viewChange++
  page.value = 1
  resultPage.value = {items: [], total: 0}
  refresh()
}
function movePage(value) { viewChange++; page.value = value; refresh() }
watch([active, storeFilter, statusFilter, advisoryType], resetPage)
watch(() => [props.user.id, props.user.version], () => {
  data.value = {}
  resultPage.value = {items: [], total: 0}
  advisoryType.value = ''
  advisoryErrors.value = {}
  previewing.value = null
  previewRequests.clear()
  active.value = supervisor.value ? 'pending' : 'inbox'
  refresh()
})
onMounted(() => {
  refresh()
  timer = setInterval(() => {
    if (!document.hidden && !busy.value && !saving.value) refresh()
  }, 30000)
})
onBeforeUnmount(() => { mounted = false; clearInterval(timer) })
defineExpose({ refresh })
</script>

<template>
  <div class="dispatch-center">
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <section v-if="supervisor && policy" class="panel rule-panel">
      <div>
        <h2>区域自动处置 <span class="pill" :class="policy.active ? 'good' : 'neutral'">{{ policy.active ? '运行中' : (policy.enabled ? '授权已失效' : '未启用') }}</span></h2>
        <p v-if="advisoriesEnabled">{{ policy.region_id }} · 向紧急或逾期工单的责任人发送站内催办，同一工单两小时内最多一次。派工由调度人员核对候选后确认。</p>
        <p v-else>{{ policy.region_id }} · 按技能与负载派给内部工程师，对紧急或逾期维修发送站内催办。同一工单两小时内最多催办一次。</p>
        <details v-if="data.policy_history?.length">
          <summary>授权记录</summary>
          <ul><li v-for="event in data.policy_history" :key="event.revision">{{ time(event.changed_at) }} · {{ event.actor_id }} · {{ event.enabled ? '启用' : '停用' }} · 版本 {{ event.revision }}</li></ul>
        </details>
      </div>
      <button v-if="user.role === 'regional'" :class="policy.active ? 'secondary' : 'primary'"
              :disabled="saving" @click="updatePolicy(!policy.active)">{{ policy.active ? '停用本区规则' : '授权并启用本区规则' }}</button>
    </section>

    <section class="panel">
      <header class="panel-header">
        <h2>{{ supervisor ? '值班队列' : '我的站内通知' }}</h2>
        <button class="text-btn" :disabled="busy" @click="refresh">{{ busy ? '更新中…' : '刷新' }}</button>
      </header>
      <div v-if="supervisor" class="tabs duty-tabs" aria-label="值班队列">
        <button v-for="[key, name] in tabs" :key="key" :class="{ selected: active === key }"
                :aria-pressed="active === key" @click="active = key">{{ name }} <small v-if="key !== 'advisories'">{{ data.counts?.[key] ?? '…' }}</small></button>
      </div>
      <template v-if="isAdvisories">
        <div class="filterbar advisory-filter">
          <label for="dispatch-advisory-kind">建议类型</label>
          <select id="dispatch-advisory-kind" v-model="advisoryType" name="advisory-kind" autocomplete="off">
            <option value="">全部类型</option>
            <option v-for="(name, kind) in advisoryKinds" :key="kind" :value="kind">{{ name }}</option>
          </select>
        </div>
        <p v-if="busy && !visible.length" class="empty" role="status">正在读取处置建议…</p>
        <p v-else-if="!visible.length && !error" class="empty" role="status">{{ advisoryType ? '当前类型没有处置建议' : '当前没有处置建议' }}</p>
        <ul v-else-if="visible.length" class="advisory-list" :aria-busy="busy">
          <li v-for="row in visible" :key="row.id" class="advisory-row">
            <div class="advisory-description">
              <div class="advisory-tags">
                <span class="pill neutral">{{ advisoryKinds[row.kind] }}</span>
                <span class="pill" :class="row.status === 'resolved' ? 'neutral' : 'pending'">{{ row.status === 'resolved' ? '已解除' : '待核对' }}</span>
              </div>
              <h3>{{ row.title }}</h3>
              <p>{{ row.summary }}</p>
              <p class="recommendation">{{ row.recommendation }}</p>
              <details v-if="row.sources?.length" class="advisory-evidence">
                <summary>核对依据 <span>{{ row.sources.length }} 项</span></summary>
                <ul class="advisory-sources">
                  <li v-for="source in row.sources" :key="source.kind + ':' + source.id">
                    <button type="button" class="text-btn" @click="emit('open-detail', source.kind, {id: source.id})">
                      {{ source.label }} <span v-if="!source.label?.includes(source.id)" class="mono" translate="no">{{ source.id }}</span>
                    </button>
                  </li>
                </ul>
              </details>
            </div>
            <div class="advisory-actions">
              <small v-if="row.last_seen_at || row.updated_at">核对时间 {{ time(row.last_seen_at || row.updated_at) }}</small>
              <button v-if="row.can_preview" type="button" class="secondary" :disabled="Boolean(previewing)"
                      @click="openAdvisoryPlan(row)">{{ previewing === previewKey(row) ? '正在生成候选…' : '查看派工候选' }}</button>
              <p v-if="advisoryErrors[previewKey(row)]" role="alert" class="error advisory-error">{{ advisoryErrors[previewKey(row)] }}</p>
            </div>
          </li>
        </ul>
      </template>
      <template v-else>
      <form class="filterbar" @submit.prevent="resetPage">
        <input v-model="query" type="search" aria-label="搜索调度队列" placeholder="事项、工单号或设备号" @search="resetPage">
        <select v-if="supervisor" v-model="storeFilter" aria-label="筛选门店"><option value="">全部门店</option>
          <option v-for="shop in data.stores" :key="shop.id" :value="shop.id">{{ shop.name }}</option></select>
        <select v-model="statusFilter" aria-label="筛选工单状态"><option value="">全部状态</option>
          <option v-for="state in ['open','sourcing','dispatched','in_progress','rework','awaiting_acceptance','closed','cancelled']" :key="state" :value="state">{{ label(state) }}</option></select>
        <button type="submit" class="secondary">查询</button>
      </form>
      <p v-if="active === 'repeat'" class="queue-note">近 30 个自然日同一设备有两张及以上有效工单，本页按设备展示关联工单。</p>
      <div v-if="visible.length" class="table-scroll">
        <table>
          <template v-if="active === 'repeat'">
            <thead><tr><th>设备</th><th>门店</th><th>有效工单</th><th>关联报障</th></tr></thead>
            <tbody><tr v-for="asset in visible" :key="asset.equipment_id">
              <td><button class="text-btn order-link" @click="emit('open-detail', 'equipment', { id: asset.equipment_id })">{{ asset.equipment_name }}<small>{{ asset.equipment_id }}</small></button></td>
              <td>{{ asset.store_name }}</td><td>{{ asset.order_count }} 张</td>
              <td><button v-for="order in asset.orders" :key="order.id" class="text-btn repeat-order" @click="openOrder(order)">
                {{ order.title }} · {{ order.id }} <small>{{ time(order.created_at) }} · {{ label(order.status) }} · 当前责任方 {{ order.responsible }}</small>
              </button></td>
            </tr></tbody>
          </template>
          <template v-else>
          <thead><tr>
            <th>关联工单</th><th>门店</th><th>状态 / 当前责任方</th>
            <th v-if="active === 'exceptions' || persisted">处置说明</th>
            <th v-if="active === 'automatic'">回执 / 审计</th>
            <th>{{ persisted ? '处置时间' : '截止时间' }}</th>
          </tr></thead>
          <tbody><tr v-for="row in visible" :key="row.order_id ? [row.id,row.order_id,row.reason].join('|') : row.id">
            <td><button class="text-btn order-link" @click="openOrder(row)">{{ row.title }}<small>{{ row.order_id || row.id }}</small></button></td>
            <td>{{ row.store_name || row.store_id }}</td>
            <td><span class="pill" :class="{ warning: active === 'overdue' }">{{ label(row.status) }}</span><small>{{ row.responsible }}</small>
              <small v-if="active === 'pending'">等待安排执行人</small><small v-if="active === 'overdue'">超过工单截止时间</small></td>
            <td v-if="active === 'exceptions' || persisted" class="reason">{{ row.reason }}
              <small v-if="active === 'inbox'">{{ row.read_at ? '已读' : '未读' }} · {{ row.receipt_id }}</small></td>
            <td v-if="active === 'automatic'"><details><summary>查看回执</summary>
              <small>{{ row.receipt_id }}</small><small>审计 #{{ row.audit_id }} · 授权人 {{ row.actor_id }} · {{ row.region_id }} · 授权版本 {{ row.rule_revision }}</small>
              <small v-for="recipient in row.recipients" :key="recipient.account_id">{{ recipient.account_id }} · {{ recipient.read_at ? '已读 ' + time(recipient.read_at) : '已送达' }}</small>
            </details></td>
            <td class="mono">{{ time(persisted ? row.created_at : row.due_at) }}</td>
          </tr></tbody>
          </template>
        </table>
      </div>
      <p v-else class="empty">{{ busy ? '正在读取队列…' : '当前队列没有记录' }}</p>
      </template>
      <div v-if="resultPage.total > 15" class="pager">
        <span>共 {{ resultPage.total }} 条 · 第 {{ page }} / {{ pageCount }} 页</span>
        <button class="secondary" :disabled="page === 1 || busy" @click="movePage(page-1)">上一页</button>
        <button class="secondary" :disabled="page === pageCount || busy" @click="movePage(page+1)">下一页</button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.dispatch-center { display: grid; gap: 16px; min-width: 0 }
.rule-panel { padding: 18px 21px; display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap }
.rule-panel h2 { display: flex; align-items: center; gap: 10px }
.rule-panel p,.queue-note { color: var(--muted); font-size: 13px; margin-top: 6px }
.rule-panel details { margin-top: 8px; font-size: 12px }
.dispatch-center summary { cursor: pointer; color: var(--green) }
.duty-tabs { padding: 0 20px; gap: 21px }
.queue-note { padding: 8px 21px }
.order-link { text-align: left }
.repeat-order { display: block; text-align: left; margin: 3px 0 }
td small { display: block; font-weight: 400 }
.reason { white-space: normal; min-width: 170px; max-width: 320px }
.advisory-filter { border-bottom: 1px solid var(--line); gap: 10px }
.advisory-filter label { color: var(--muted); font-size: 13px }
.advisory-filter select { min-height: 39px; max-width: 100%; padding-right: 20px }
.advisory-list,.advisory-sources { list-style: none; padding: 0; margin: 0 }
.advisory-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(155px, 232px); gap: 16px 24px; padding: 18px 21px; overflow-wrap: anywhere }
.advisory-row + .advisory-row { border-top: 1px solid var(--line) }
.advisory-tags { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 6px }
.advisory-description { min-width: 0 }
.advisory-description h3 { font-size: 16px; margin-bottom: 4px; text-wrap: pretty }
.advisory-description p { line-height: 1.55 }
.recommendation { margin-top: 4px; color: var(--muted) }
.advisory-actions { display: grid; align-content: start; justify-items: end; gap: 8px; min-width: 0 }
.advisory-actions small { color: var(--muted); font-variant-numeric: tabular-nums }
.advisory-error { text-align: left }
.advisory-evidence { margin-top: 9px }
.advisory-evidence summary { width: fit-content; padding: 6px 0; font-weight: 650 }
.advisory-evidence summary span { margin-left: 3px; color: var(--muted); font-weight: 400 }
.advisory-sources { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 2px }
.advisory-sources li { max-width: 100%; min-width: 0 }
.advisory-sources button { max-width: 100%; padding: 7px 6px; text-align: left; overflow-wrap: anywhere }
.advisory-sources span { font-size: 12px; font-weight: 400 }
@media (max-width: 760px) {
  .duty-tabs { flex-wrap: wrap; gap: 0 13px; padding: 0 14px }
  .duty-tabs button { min-height: 44px }
  .advisory-row { grid-template-columns: 1fr; gap: 10px; padding: 14px }
  .advisory-actions { justify-items: start }
  .advisory-evidence summary { min-height: 44px; padding: 11px 0 }
  .advisory-filter select,.advisory-actions button,.advisory-sources button { min-height: 44px }
}
</style>
