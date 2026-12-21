<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { aborted, api, list, post } from './api'
import { label, roles, time } from './format'

const props = defineProps({ user: Object })
const emit = defineEmits(['changed', 'open-detail', 'action'])
const center = ref({ items: [], counts: {}, total: 0, page_size: 15, today: '' })
const options = ref({ stores: [], assignees: [] })
const catalog = ref(null)
const tab = ref('due')
const store = ref('')
const mine = ref(false)
const dialog = ref(null)
const mode = ref('')
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const formError = ref('')
const notice = ref('')
const page = ref(1)
const form = reactive({})
let requestKey = '', signature = ''
const statusText = { due: '待保养', normal: '已保养', abnormal: '发现异常' }
const tabNames = { due: '待办', history: '执行记录', plans: '维保计划' }
const storeName = id => options.value.stores.find(s => s.id === id)?.name || id
const devices = computed(() => (catalog.value || []).filter(e => !form.store_id || e.store_id === form.store_id))
const categories = computed(() => [...new Set(devices.value.map(e => e.category))])
const assignees = computed(() => {
  const matches = devices.value.filter(e =>
    (form.kind !== 'equipment' || e.id === form.equipment_id) &&
    (form.kind !== 'category' || e.category === form.category))
  return options.value.assignees.filter(a => a.role === 'technician' ||
    matches.length && matches.every(e => e.store_id === a.store_id))
})
const pages = computed(() => Math.max(1, Math.ceil(center.value.total / center.value.page_size)))
let sequence = 0
watch([tab, store, mine], () => { page.value = 1; load() })
watch(() => form.store_id, () => { form.equipment_id = ''; form.category = '' })
watch(assignees, items => {
  if (form.assignee_id && !items.some(a => a.id === form.assignee_id)) form.assignee_id = ''
})
async function load() {
  const turn = ++sequence
  loading.value = true
  error.value = ''
  const query = new URLSearchParams({tab: tab.value, store: store.value, mine: mine.value, page: page.value})
  try {
    const result = await api('/maintenance/list?' + query)
    if (turn === sequence) { center.value = result; page.value = result.page }
  } catch (e) { if (turn === sequence && !aborted(e)) { error.value = e.message; center.value.items = []; center.value.total = 0 } }
  finally { if (turn === sequence) loading.value = false }
}
async function refresh() {
  const metadata = api('/maintenance/options').then(value => { options.value = value })
    .catch(e => { if (!aborted(e)) error.value = e.message })
  await Promise.all([metadata, load()])
}
function turnPage(n) { page.value = n; load() }
onMounted(refresh)
function showHistory() {
  page.value = 1
  if (tab.value === 'history') return load()
  tab.value = 'history'
}
defineExpose({ refresh, showHistory })

async function openPublish() {
  if (!catalog.value) {
    if (busy.value) return
    busy.value = true
    error.value = ''
    try { catalog.value = list(await api('/equipment')) }
    catch (e) { if (!aborted(e)) error.value = e.message; return }
    finally { busy.value = false }
  }
  mode.value = 'publish'
  formError.value = ''
  signature = ''
  Object.assign(form, { title: '', kind: 'store', store_id: store.value || '', category: '', equipment_id: '',
    interval_days: 7, first_due: center.value.today, assignee_id: '' })
  await nextTick()
  dialog.value?.showModal()
}
function close() {
  if (busy.value) return
  dialog.value?.close()
  mode.value = ''
}
async function save() {
  if (busy.value) return
  busy.value = true
  formError.value = ''
  try {
    const payload = { action: 'publish_maintenance', target: props.user.region_id, params: {
        title: form.title, interval_days: Number(form.interval_days), first_due: form.first_due,
        store_id: form.store_id || null, category: form.kind === 'category' ? form.category : null,
        equipment_id: form.kind === 'equipment' ? form.equipment_id : null, assignee_id: form.assignee_id } }
    const key = JSON.stringify(payload)
    if (signature !== key) { signature = key; requestKey = crypto.randomUUID() }
    const receipt = await post('/commands', { ...payload, request_id: requestKey })
    notice.value = receipt.message
    dialog.value?.close()
    mode.value = ''
    page.value = 1
    if (tab.value === 'plans') await load()
    else tab.value = 'plans'
    emit('changed', receipt)
  } catch (e) { if (!aborted(e)) formError.value = e.message }
  finally { busy.value = false }
}
</script>

<template>
  <div class="maintenance-center">
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="error" class="error" role="alert">{{ error }} <button class="text-btn" @click="refresh">重试</button></p>
    <section class="panel">
      <header class="panel-header"><div><h2>周期保养</h2><small v-if="center.today">业务日期 {{ center.today }}</small></div>
        <button v-if="user.role === 'regional'" class="primary" :disabled="loading || busy" @click="openPublish">发布维保计划</button>
      </header>
      <div class="maintenance-tools"><div class="tabs">
        <button v-for="(name,key) in tabNames" :key="key" :class="{selected:tab===key}" @click="tab=key">{{ name }} <small>{{ center.counts[key] ?? '—' }}</small></button>
      </div>
      <label v-if="options.stores.length > 1"><span class="sr">筛选门店</span><select v-model="store"><option value="">全部门店</option>
        <option v-for="s in options.stores" :key="s.id" :value="s.id">{{ s.name }}</option></select></label>
      <label><input type="checkbox" v-model="mine"> 仅看我负责的</label></div>
      <p class="empty" v-if="loading">正在读取维保记录…</p>
      <p class="empty" v-else-if="!center.items.length">{{ tab === 'due' ? '当前没有待执行的维保任务。' : tab === 'history' ? '当前没有维保执行记录。' : '当前范围内没有维保计划。' }}</p>
      <div v-else-if="tab==='plans'" class="maintenance-list">
        <article v-for="p in center.items" :key="p.id"><div><h3>{{ p.title }}</h3><small>{{ p.store_id ? storeName(p.store_id) : '所在片区' }} · {{ p.equipment_id || p.category || '全店设备' }} · {{ p.visible_equipment }} 台设备</small></div>
          <div>每 {{ p.interval_days }} 天 · {{ p.assignee_name }}<small>首次 {{ p.first_due }} · 下期 {{ p.next_due }}</small></div></article>
      </div>
      <div v-else class="maintenance-list">
        <article v-for="t in center.items" :key="t.id"><div><h3><button type="button" class="text-btn" @click="emit('open-detail',{kind:'maintenance',id:t.id})">{{ t.title }}</button></h3>
          <button class="text-btn" @click="emit('open-detail', {kind:'equipment',id:t.equipment_id})">{{ t.store_name }} · {{ t.equipment_name }} {{ t.equipment_id }}</button>
          <small>到期 {{ t.period_date }} · {{ t.assignee_name }} · {{ statusText[t.status] }}</small>
          <p v-if="t.note">{{ t.note }}</p>
          <small v-if="t.submitted_at">{{ t.submitted_name }} · {{ time(t.submitted_at) }}</small>
          <small v-if="t.order_status">关联维修 {{ label(t.order_status) }} · 未记录现场复核</small>
          <a v-if="t.evidence_id" :href="'/api/attachments/'+encodeURIComponent(t.evidence_id)" target="_blank" rel="noopener">{{ t.evidence_name || '现场证据' }}</a>
        </div>
        <button v-if="t.status==='due' && t.assignee_id===user.id" class="secondary" @click="emit('action','submit_maintenance',t)">提交维保记录</button>
        <button v-else-if="t.order_id" class="text-btn" @click="emit('open-detail',{kind:'orders',id:t.order_id})">查看工单 {{ t.order_id }}</button>
        <button v-else-if="t.status==='abnormal' && t.assignee_id===user.id" class="secondary" @click="emit('action','repair_maintenance',t)">转维修工单</button>
        </article>
      </div>
      <footer v-if="pages>1" class="pager"><span>第 {{ page }} / {{ pages }} 页 · {{ center.total }} 项</span>
        <button class="secondary" :disabled="page===1 || loading" @click="turnPage(page-1)">上一页</button>
        <button class="secondary" :disabled="page>=pages || loading" @click="turnPage(page+1)">下一页</button></footer>
    </section>
    <dialog v-if="mode" ref="dialog" class="modal action-modal" aria-labelledby="maintenance-action-title" @cancel.prevent="close">
      <form @submit.prevent="save"><header class="panel-header">
        <h2 id="maintenance-action-title">发布维保计划</h2>
        <button type="button" class="icon-btn" aria-label="关闭" @click="close" :disabled="busy">×</button></header>
        <div class="fields">
          <label>保养项目<input required maxlength="160" v-model.trim="form.title" placeholder="例如：清洁冷凝器并检查门封"></label>
          <div class="field-pair"><label>计划范围<select v-model="form.kind"><option value="store">门店全部设备</option><option value="category">设备类别</option><option value="equipment">具体设备</option></select></label>
            <label>门店<select v-model="form.store_id" :required="form.kind==='store'"><option value="">{{ form.kind==='store' ? '请选择门店' : '所在片区全部门店' }}</option>
              <option v-for="s in options.stores" :key="s.id" :value="s.id">{{ s.name }}</option></select></label></div>
          <label v-if="form.kind==='category'">设备类别<select required v-model="form.category"><option value="">请选择类别</option><option v-for="c in categories" :key="c">{{ c }}</option></select></label>
          <label v-if="form.kind==='equipment'">设备<select required v-model="form.equipment_id"><option value="">请选择设备</option><option v-for="e in devices" :key="e.id" :value="e.id">{{ e.store_name }} · {{ e.name }} {{ e.id }}</option></select></label>
          <div class="field-pair"><label>保养周期（天）<input required type="number" min="1" max="365" v-model.number="form.interval_days"></label>
            <label>首次到期日<input required type="date" :min="center.today" v-model="form.first_due"></label></div>
          <label>执行人<select required v-model="form.assignee_id"><option value="">请选择执行人</option>
            <option v-for="a in assignees" :key="a.id" :value="a.id">{{ a.name }} · {{ roles[a.role] }}</option></select></label>
        </div>
        <p v-if="formError" class="error" role="alert">{{ formError }}</p>
        <footer class="dialog-actions"><button type="button" class="secondary" :disabled="busy" @click="close">取消</button>
          <button class="primary" :disabled="busy">{{ busy ? '提交中…' : '发布计划' }}</button></footer>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.maintenance-center{display:grid;gap:12px}
.maintenance-tools{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:0 20px 10px}
.maintenance-tools .tabs{margin-right:auto}
.maintenance-list article{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:15px 20px;border-top:1px solid var(--line)}
.maintenance-list h3{font-size:15px}
.maintenance-list small,.maintenance-list a{display:block}
.maintenance-list a{color:var(--green);font-size:13px}
.maintenance-list p{margin:7px 0;overflow-wrap:anywhere}
@media(max-width:650px){.maintenance-list article{align-items:flex-start;flex-direction:column}.maintenance-tools{gap:8px}}
</style>
