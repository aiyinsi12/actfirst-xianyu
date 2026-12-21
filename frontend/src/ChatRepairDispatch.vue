<script setup>
import { computed, nextTick, ref, useId, watch } from 'vue'
import { ArrowUpRight } from 'lucide-vue-next'
import { money } from './format'

const props = defineProps({
  plan: { type: Object, required: true }, active: Boolean, busy: Boolean, control: Object
})
const emit = defineEmits(['control', 'open-detail'])
const uid = useId()
const withdrawDialog = ref(null)
const withdrawButton = ref(null)
const cancelWithdrawal = ref(null)
const proposal = ref(null)
const storedIds = computed(() => props.plan.selected_candidate_ids || [])
const selection = computed(() => proposal.value?.ids ?? storedIds.value)
const canControl = computed(() => props.active && props.plan.controllable)
const locked = computed(() => props.busy || props.control?.reloadRequired)
const groups = computed(() => {
  const orders = new Map()
  for (const candidate of props.plan.candidates || []) {
    if (!orders.has(candidate.order_id)) orders.set(candidate.order_id, [])
    orders.get(candidate.order_id).push(candidate)
  }
  return [...orders.values()]
})
const selected = computed(() => (props.plan.candidates || []).filter(item => storedIds.value.includes(item.id)))
const contractTotals = computed(() => {
  const totals = new Map()
  for (const item of selected.value) {
    if (item.kind !== 'fixed_price') continue
    if (!totals.has(item.contract_id)) totals.set(item.contract_id, { id: item.contract_id, cents: 0, available: item.available_amount })
    totals.get(item.contract_id).cents += Math.round(Number(item.amount) * 100)
  }
  return [...totals.values()]
})
const total = computed(() => contractTotals.value.reduce((sum, contract) => sum + contract.cents, 0) / 100)
const workingText = {
  select: '正在保存选择…', confirm: '正在提交派工…', withdraw: '正在撤回方案…', reload: '正在重新读取方案…'
}

watch(() => props.control?.action, (action, previous) => {
  if (action !== 'select' && previous === 'select') proposal.value = null
})

function choose(options, id) {
  if (!canControl.value || locked.value || proposal.value) return
  const ids = storedIds.value.filter(value => !options.some(option => option.id === value))
  proposal.value = { orderId: options[0].order_id, ids: id ? [...ids, id] : ids }
  emit('control', 'select', proposal.value.ids)
}

function blockWhileLocked(event) {
  if (locked.value || proposal.value) event.preventDefault()
}

async function clearChoice(event, options) {
  const firstRadio = event.currentTarget.closest('fieldset').querySelector('input[type=radio]')
  choose(options, null)
  await nextTick()
  if (document.activeElement === document.body) firstRadio?.focus({preventScroll: true})
}

function openWithdrawal() {
  withdrawDialog.value?.showModal()
  cancelWithdrawal.value?.focus()
}

function closeWithdrawal() {
  withdrawDialog.value?.close()
  withdrawButton.value?.focus({preventScroll: true})
}

function withdraw() {
  closeWithdrawal()
  emit('control', 'withdraw', [])
}

function openDetail(id, kind) {
  emit('open-detail', { id, kind })
}
</script>

<template>
  <div class="repair-dispatch" :class="{ 'read-only': !canControl }">
    <p v-if="canControl && groups.length" class="dispatch-hint">每张工单可选一个方案。确认后，仅为已选工单派工。</p>
    <p v-if="!groups.length" class="dispatch-hint">当前没有可选的派工方案。</p>

    <fieldset v-for="(options, groupIndex) in groups" :key="options[0].order_id" class="dispatch-group">
      <legend>{{ options[0].order_title }} <small translate="no">{{ options[0].order_id }}</small></legend>
      <div class="dispatch-sources">
        <button type="button" class="dispatch-source" @click="openDetail(options[0].order_id, 'orders')">
          查看工单 <ArrowUpRight :size="14" aria-hidden="true"/>
        </button>
        <button v-if="options[0].equipment_id" type="button" class="dispatch-source" @click="openDetail(options[0].equipment_id, 'equipment')">
          设备 <span translate="no">{{ options[0].equipment_id }}</span> <ArrowUpRight :size="14" aria-hidden="true"/>
        </button>
        <span v-if="proposal?.orderId === options[0].order_id" class="dispatch-saving" aria-hidden="true">正在保存选择…</span>
        <button v-if="canControl && options.some(option => selection.includes(option.id))" type="button"
          class="dispatch-source dispatch-clear" :aria-label="'清除选择 ' + options[0].order_id" :aria-disabled="locked"
          @click="clearChoice($event, options)">清除选择</button>
      </div>
      <div v-for="(item, candidateIndex) in options" :key="item.id" class="dispatch-option" :class="{ 'is-selected': selection.includes(item.id) }">
        <component :is="canControl ? 'label' : 'div'" class="dispatch-option-label" :class="{ 'can-select': canControl && !locked }">
          <input v-if="canControl" type="radio" :name="`${uid}-${groupIndex}`" :value="item.id" :checked="selection.includes(item.id)"
            :aria-disabled="locked" :aria-describedby="item.reason ? `${uid}-${groupIndex}-${candidateIndex}-reason` : undefined"
            @click="blockWhileLocked" @keydown.space="blockWhileLocked" @keydown.up="blockWhileLocked" @keydown.down="blockWhileLocked"
            @keydown.left="blockWhileLocked" @keydown.right="blockWhileLocked" @change="choose(options, item.id)">
          <span class="dispatch-option-name">
            <b>{{ item.kind === 'internal' ? '内部维修' : '固定价外包' }}</b>
            <span translate="no">{{ item.kind === 'internal' ? item.technician_id : item.vendor_id }}</span>
          </span>
          <b v-if="item.amount != null" class="dispatch-amount">{{ money(item.amount) }}</b>
        </component>
        <div class="dispatch-option-detail">
          <p v-if="item.reason" :id="`${uid}-${groupIndex}-${candidateIndex}-reason`">{{ item.reason }}</p>
          <div v-if="item.contract_id" class="dispatch-sources dispatch-contract">
            <button type="button" class="dispatch-source" @click="openDetail(item.contract_id, 'contracts')">
              合同 <span translate="no">{{ item.contract_id }}</span> <ArrowUpRight :size="14" aria-hidden="true"/>
            </button>
            <span v-if="item.available_amount != null">可用额度快照 <b>{{ money(item.available_amount) }}</b></span>
          </div>
        </div>
      </div>
    </fieldset>

    <div v-if="canControl" class="dispatch-review">
      <div class="dispatch-total">
        <strong>已选 {{ selected.length }} 单</strong>
        <span>拟预占 <b class="dispatch-amount">{{ money(total) }}</b></span>
      </div>
      <dl v-if="contractTotals.length" class="dispatch-breakdown" aria-label="按合同汇总">
        <div v-for="contract in contractTotals" :key="contract.id">
          <dt translate="no">{{ contract.id }}</dt>
          <dd>拟预占 <b>{{ money(contract.cents / 100) }}</b></dd>
          <dd v-if="contract.available != null">可用额度快照 {{ money(contract.available) }}</dd>
        </div>
      </dl>
      <p class="dispatch-feedback" aria-live="polite">{{ workingText[control?.action] || control?.notice || '' }}</p>
      <p v-if="control?.error" class="error" role="alert">{{ control.error }}</p>
      <div class="dispatch-actions">
        <button type="button" class="primary" :disabled="locked || !plan.confirmable || !selected.length"
          @click="emit('control', 'confirm', storedIds)">确认派工{{ selected.length ? `（${selected.length} 单）` : '' }}</button>
        <button ref="withdrawButton" type="button" class="secondary" aria-haspopup="dialog" :disabled="locked" @click="openWithdrawal">撤回方案</button>
        <button v-if="control?.canReload" type="button" class="text-btn" :disabled="busy" @click="emit('control', 'reload', [])">重新读取方案</button>
      </div>
      <dialog ref="withdrawDialog" class="modal dispatch-dialog" role="alertdialog" :aria-labelledby="`${uid}-withdraw-title`"
        :aria-describedby="`${uid}-withdraw-detail`" @cancel.prevent="closeWithdrawal">
        <h2 :id="`${uid}-withdraw-title`">撤回这份派工方案？</h2>
        <p :id="`${uid}-withdraw-detail`">撤回后，本方案将关闭，已选工单保持当前状态。</p>
        <footer class="dispatch-actions">
          <button ref="cancelWithdrawal" type="button" class="secondary" @click="closeWithdrawal">继续查看</button>
          <button type="button" class="danger-btn" @click="withdraw">确认撤回</button>
        </footer>
      </dialog>
    </div>
  </div>
</template>

<style scoped>
.repair-dispatch { display: grid; gap: 16px; min-width: 0; }
.dispatch-hint, .dispatch-option-detail, .dispatch-feedback, .dispatch-saving { color: var(--muted); }
.dispatch-group { min-inline-size: 0; margin: 0; padding: 0; border: 0; }
.dispatch-group legend { max-width: 100%; padding: 0; color: var(--ink); font-size: 15px; font-weight: 650; text-wrap: pretty; }
.dispatch-group legend small { margin-inline-start: 5px; font-weight: 500; }
.dispatch-sources { display: flex; flex-wrap: wrap; align-items: center; gap: 0 12px; }
.dispatch-source { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px; min-height: 32px; padding: 0 3px; color: var(--green); text-align: left; font-size: 12px; }
.dispatch-source:hover:not(:disabled,[aria-disabled=true]) { text-decoration: underline; text-underline-offset: 3px; }
.dispatch-source[aria-disabled=true] { opacity: .62; cursor: wait; }
.dispatch-saving { font-size: 12px; }
.dispatch-clear { margin-inline-start: auto; }
.dispatch-option { padding: 0 10px 8px; border-block-start: 1px solid var(--line); }
.dispatch-option:last-child { border-block-end: 1px solid var(--line); }
.dispatch-option.is-selected { background: var(--frame); }
.dispatch-option:focus-within { outline: 2px solid var(--green); outline-offset: -2px; }
.dispatch-option-label { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-height: 44px; padding-block: 6px; }
.dispatch-option-label.can-select { cursor: pointer; }
.dispatch-option-label.can-select:hover b:first-child { color: var(--green); text-decoration: underline; text-underline-offset: 3px; }
.dispatch-option-label input { flex: 0 0 auto; width: 16px; height: 16px; margin: 0; accent-color: var(--green); }
.dispatch-option-name { display: flex; flex: 1; flex-wrap: wrap; gap: 2px 8px; align-items: baseline; min-width: 0; }
.dispatch-option-name span { color: var(--muted); font-size: 12px; }
.dispatch-amount, .dispatch-breakdown, .dispatch-contract { font-variant-numeric: tabular-nums; }
.dispatch-option-detail { margin-inline-start: 26px; font-size: 12px; }
.read-only .dispatch-option-detail { margin-inline-start: 0; }
.dispatch-contract button { margin-inline-start: -3px; }
.dispatch-review { display: grid; gap: 8px; padding-block-start: 10px; border-block-start: 1px solid var(--line); }
.dispatch-total, .dispatch-breakdown > div { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 14px; }
.dispatch-total { justify-content: space-between; }
.dispatch-breakdown { display: grid; gap: 5px; margin: 0; color: var(--muted); font-size: 12px; }
.dispatch-breakdown dt, .dispatch-breakdown b { color: var(--ink); }
.dispatch-breakdown dd { margin: 0; }
.dispatch-feedback { margin: 0; font-size: 13px; }
.dispatch-feedback:empty { margin-block-end: -8px; }
.dispatch-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.dispatch-actions button { min-height: 44px; }
.dispatch-actions > button:disabled { cursor: default; }
.dispatch-dialog { width: 395px; padding: 22px; overscroll-behavior: contain; }
.dispatch-dialog h2 { font-size: 18px; text-wrap: balance; }
.dispatch-dialog p { margin-block: 10px 18px; color: var(--muted); }
.dispatch-dialog .dispatch-actions { justify-content: flex-end; }
@media (pointer: coarse) { .dispatch-source { min-height: 44px; } }
@media (max-width: 480px) {
  .dispatch-clear { margin-inline-start: 0; }
  .dispatch-option { padding-inline: 6px; }
  .dispatch-option-detail { margin-inline-start: 0; }
}
</style>
