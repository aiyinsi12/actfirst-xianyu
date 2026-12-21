<script setup>
import { ArrowUpRight } from 'lucide-vue-next'

defineProps({ trace: { type: Object, required: true } })
const emit = defineEmits(['open-detail'])
</script>

<template>
  <section class="cost-trace" aria-label="费用摘要">
    <header>
      <div class="cost-heading">
        <h2>费用项 <span translate="no">{{ trace.id }}</span></h2>
        <span class="pill" :class="{good: ['已结算','已批准'].includes(trace.status), pending: trace.status === '已预占'}">{{ trace.status }}</span>
      </div>
      <div class="cost-amount">
        <span>费用金额</span>
        <strong>{{ trace.amount }}</strong>
      </div>
    </header>
    <dl class="cost-fields">
      <div><dt>关联工单</dt><dd translate="no">{{ trace.order }}</dd></div>
      <div><dt>关联设备</dt><dd translate="no">{{ trace.device }}</dd></div>
      <div><dt>维修轮次</dt><dd>第 {{ trace.round }} 轮<span class="round-count">，共 {{ trace.rounds }} 轮</span></dd></div>
      <div><dt>批准人</dt><dd><span v-if="trace.approver === 'None'">未记录</span><span v-else translate="no">{{ trace.approver }}</span></dd></div>
    </dl>
    <dl v-if="trace.settlement || trace.rejected.length" class="cost-records">
      <div v-if="trace.settlement">
        <dt>结算单</dt>
        <dd><span translate="no">{{ trace.settlement.id }}</span><span class="confirmed-amount">财务确认 <strong>{{ trace.settlement.amount }}</strong></span></dd>
      </div>
      <div v-if="trace.rejected.length">
        <dt>已驳回报价</dt>
        <dd v-for="quote in trace.rejected" :key="quote.id"><span translate="no">{{ quote.id }}</span><strong>{{ quote.amount }}</strong></dd>
      </div>
    </dl>
    <footer>
      <span>关联 {{ trace.receipts }} 条 AI 执行回执</span>
      <button type="button" class="text-btn" @click="emit('open-detail', { kind: 'trace', id: trace.id })">
        查看费用溯源 <ArrowUpRight :size="15" aria-hidden="true" />
      </button>
    </footer>
  </section>
</template>

<style scoped>
.cost-trace {
  container-type: inline-size;
  max-width: 616px;
  margin-top: 6px;
  overflow-wrap: anywhere;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #fff;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}
header { padding: 14px 18px; border-radius: 9px 9px 0 0; background: #f2f6f2 }
.cost-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px 12px }
h2 { margin: 0; font-size: 16px; font-weight: 650; text-wrap: balance }
.pill { font-size: 12px }
.cost-amount { display: flex; flex-wrap: wrap; align-items: baseline; gap: 3px 12px; margin-top: 4px }
.cost-amount strong { font-size: 30px; line-height: 1.2; font-weight: 650; color: var(--forest) }
.cost-amount span, dt, footer, .round-count, .confirmed-amount { color: var(--muted) }
dl { margin: 0; padding: 12px 18px }
dt { font-size: 13px }
dd { margin: 0 }
.cost-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 16px }
.cost-fields dd { font-weight: 600 }
.round-count { font-weight: 400 }
.cost-records { display: grid; gap: 8px; border-top: 1px solid var(--line) }
.cost-records > div { display: grid; grid-template-columns: 84px minmax(0, 1fr); align-items: baseline; gap: 4px 10px }
.cost-records dd { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 2px 10px }
.cost-records dd + dd { grid-column: 2 }
.confirmed-amount { font-size: 13px }
.cost-records strong { font-size: 14px; color: var(--ink); font-weight: 600 }
footer { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 0 12px; padding: 2px 18px; border-top: 1px solid var(--line); font-size: 13px }
footer button { display: inline-flex; align-items: center; gap: 4px; min-height: 44px }
footer button:focus-visible { outline: 2px solid var(--green); outline-offset: 2px; border-radius: 3px }
footer svg { flex: none }
@container (max-width: 340px) {
  header, dl, footer { padding-inline: 12px }
  .cost-fields { grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); gap: 8px 12px }
  .cost-records > div { grid-template-columns: minmax(0, 1fr) }
  .cost-records dd + dd { grid-column: 1 }
}
</style>
