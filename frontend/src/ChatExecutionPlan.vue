<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import ChatQueryEvidence from './ChatQueryEvidence.vue'
import ChatRepairDispatch from './ChatRepairDispatch.vue'
import { chatSummary } from './format'

const props = defineProps({
  plan: { type: Object, required: true }, busy: Boolean, active: Boolean, control: Object, handoffBusy: Boolean
})
const emit = defineEmits(['send', 'open-detail', 'open-handoff', 'view-page', 'control'])
const states = {
  pending: '待执行', running: '执行中', done: '已完成', waiting_choice: '等待选择',
  partial: '部分完成', awaiting_confirmation: '等待确认', skipped: '已跳过', failed: '失败', expired: '已过期', withdrawn: '已撤回'
}
const agents = {
  router: '意图路由', planner: '计划协调', repair: '报修助手', dispatch: '调度助手',
  inspection: '巡检助手', settlement: '结算助手', equipment: '设备助手', inventory: '资产助手',
  query: '台账查询', analytics: '统计分析助手', maintenance: '维保助手', dispatch_center: '值班助手', guidance: '流程助手'
}
const stateName = value => states[String(value).toLowerCase()] || value
const stepTitle = id => props.plan.steps.find(step => step.id === id)?.title || id
const isRepairDispatch = computed(() => props.plan.workflow === 'repair_dispatch')
const isField = computed(() => props.plan.scenario === 'field_handoff')
const scenarioTitle = computed(() => ({field_handoff:'现场记录交接',repeat_fault:'重复故障排查'}[props.plan.scenario]))
const fieldKind = { inspections: '巡检', maintenance: '维保任务', orders: '维修工单' }
const showRepairCandidates = computed(() => isRepairDispatch.value && (
  props.plan.state === 'awaiting_confirmation' ||
  (['done', 'partial'].includes(props.plan.state) && props.plan.candidates?.length && !props.plan.selected_candidate_ids?.length)
))
const title = ref(null)
const resumeFocus = ref(false)
watch(() => props.plan.state, async (current, previous) => {
  if (!isRepairDispatch.value || previous !== 'awaiting_confirmation' || current === previous || !resumeFocus.value) return
  await nextTick()
  if (document.activeElement === document.body) title.value?.focus({preventScroll: true})
})
const mayConfirm = computed(() => !isRepairDispatch.value && props.active && props.plan.state === 'awaiting_confirmation' && props.plan.confirmable)
const targets = computed(() => {
  if (!mayConfirm.value) return []
  return (props.plan.choices || []).filter(item => item.kind === 'orders')
})
const selected = ref([])
watch(() => [props.plan.id, ...targets.value.map(item => item.id)], (ids, previous) => {
  if (!previous || ids[0] !== previous[0] || previous.length === 1) selected.value = ids.slice(1)
  else selected.value = selected.value.filter(id => ids.slice(1).includes(id))
}, { immediate: true })

function confirm() {
  if (!mayConfirm.value || (targets.value.length && !selected.value.length)) return
  const suffix = targets.value.length ? ' ' + selected.value.join(',') : ''
  emit('send', '确认执行计划 ' + props.plan.id + suffix)
}
</script>

<template>
  <section class="execution-plan" :aria-label="scenarioTitle || (isRepairDispatch ? '维修派工计划' : '协作计划')" :data-active-repair-plan="isRepairDispatch && active ? '' : undefined">
    <header>
      <h3 ref="title" :tabindex="isRepairDispatch ? -1 : undefined">{{ scenarioTitle || (isRepairDispatch ? '维修派工计划' : plan.state === 'done' ? '处理结果' : '协作计划') }}</h3>
      <strong role="status">{{ isField && plan.state==='done' ? '已核对' : stateName(plan.state) }}</strong>
    </header>
    <ol>
      <li v-for="step in plan.steps" :key="step.id">
        <div class="step-heading"><b>{{ step.title }}</b><small v-if="step.status !== 'done'">{{ agents[step.agent] || step.agent }} · {{ stateName(step.status) }}</small></div>
        <small v-if="step.depends_on?.length && step.status !== 'done'">依赖步骤 · {{ step.depends_on.map(stepTitle).join('、') }}</small>
        <ul v-if="step.outcomes?.length" class="outcomes">
          <li v-for="outcome in step.outcomes" :key="outcome.id">
            <button type="button" @click="emit('open-detail', {id: outcome.id, kind: 'orders'})">{{ outcome.id }} <span :aria-hidden="isRepairDispatch || undefined">↗</span></button>
            <span>{{ isRepairDispatch && outcome.receipt_id ? '已派工 · ' : '' }}{{ outcome.receipt_id ? '回执 ' + outcome.receipt_id : outcome.text }}</span>
          </li>
        </ul>
        <p v-else-if="step.text">{{ chatSummary(step.text, step) }}</p>
        <div v-if="isField && step.id==='1' && step.items?.length" class="field-links" role="group" aria-label="关联记录">
          <button v-for="item in step.items" :key="item.kind+item.id" type="button" class="text-btn" @click="emit('open-detail',item)">{{fieldKind[item.kind]}} {{item.id}}</button>
        </div>
        <ChatQueryEvidence v-else :result="step" @view-page="page=>emit('view-page',page,step.id)" @open-detail="item => emit('open-detail', item)"/>
        <div v-if="step.handoffs?.length" class="field-links">
          <button v-for="form in step.handoffs" :key="form.action+form.id" type="button" class="secondary" :disabled="handoffBusy"
            @click="emit('open-handoff',{planId:plan.id,stepId:step.id})">{{form.label}}</button>
        </div>
        <small v-if="step.receipt_id">回执 {{ step.receipt_id }}</small>
      </li>
    </ol>
    <ChatRepairDispatch v-if="showRepairCandidates"
      :plan="plan" :active="active" :busy="busy" :control="control"
      @control="(action, ids) => { resumeFocus = action !== 'select' && action !== 'reload'; emit('control', action, ids) }"
      @open-detail="item => emit('open-detail', item)"/>
    <fieldset v-if="targets.length" :disabled="busy">
      <legend>选择要办理的工单</legend>
      <label v-for="item in targets" :key="item.id">
        <input type="checkbox" :value="item.id" v-model="selected">{{ item.label }}
      </label>
    </fieldset>
    <button v-if="mayConfirm" type="button" class="primary" :disabled="busy || (targets.length > 0 && !selected.length)" @click="confirm">
      {{ targets.length ? '确认办理（' + selected.length + ' 单）' : '确认执行计划' }}
    </button>
    <div v-else-if="!isRepairDispatch && active && plan.state === 'waiting_choice' && plan.choices?.length" class="choices">
      <button v-for="item in plan.choices" :key="item.id" type="button" class="secondary" :disabled="busy" @click="emit('send', '选择 ' + plan.id + ' ' + item.id)">选择 {{ item.label }}</button>
    </div>
  </section>
</template>

<style scoped>
.execution-plan { padding: 6px 0; overflow-wrap: anywhere; }
header, .step-heading, .choices { display: flex; flex-wrap: wrap; align-items: baseline; gap: 5px 14px; }
.field-links { display:flex; flex-wrap:wrap; gap:8px 12px; margin-block:8px; }
.field-links button { min-height:32px; text-align:start; }
header { justify-content: space-between; }
header h3 { font-size: 16px; }
header strong {font-size:12px;font-weight:500}
header {padding-bottom:14px;border-bottom:1px solid var(--line)}
header strong, summary, details button { color: var(--green); }
ol { list-style: none; padding: 0; margin: 0; }
ol > li { padding: 20px 0; }
.step-heading {font-size:15px}
li p {line-height:1.75}
li + li { border-top: 1px solid var(--line); }
li p { white-space: pre-wrap; margin: 4px 0; }
small { color: var(--muted); }
summary, details button, fieldset label { cursor: pointer; }
details button { display: block; text-align: left; padding: 3px 0; }
.outcomes { padding: 0; list-style: none; }
.outcomes li { display: flex; flex-wrap: wrap; gap: 4px 10px; }
.outcomes button { color: var(--green); }
fieldset { border: 1px solid var(--line); margin: 8px 0; padding: 6px 10px; }
fieldset label { display: flex; align-items: baseline; gap: 7px; }
fieldset input { width: auto; }
</style>
