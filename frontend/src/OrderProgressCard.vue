<script setup>
import {ClipboardList, ReceiptText} from 'lucide-vue-next'
import {actionNames, label, money, orderOverdue} from './format'

defineProps({order: Object, progress: Object, businessTime: String})
defineEmits(['action', 'preview'])
</script>

<template>
  <section class="quote-slip stage-card" :class="{'has-quote':progress.quote}" aria-label="当前进展">
    <header>
      <component :is="progress.quote ? ReceiptText : ClipboardList" :size="17" aria-hidden="true"/>
      <h3>{{progress.title}}</h3>
      <span v-if="order.round_no">第 {{order.round_no}} 轮</span>
      <strong v-if="orderOverdue(order,businessTime)" class="late">已超时</strong>
    </header>
    <dl class="stage-facts">
      <div v-for="[name,value] in progress.fields" :key="name"><dt>{{name}}</dt><dd>{{value}}</dd></div>
    </dl>
    <div v-if="progress.quote" class="quote-detail">
      <div><small>{{progress.quote.kind==='rework_extra'?'返修增项报价':'报价审批单'}} · {{progress.quote.id}} · {{label(progress.quote.status)}}</small>
        <strong>{{progress.quote.note || '未记录报价说明'}}</strong>
        <small v-if="progress.quote.contract_id">合同 {{progress.quote.contract_id}}</small>
      </div>
      <div class="quote-total"><small>申请金额</small><b>{{money(progress.quote.amount)}}</b></div>
    </div>
    <button v-if="progress.evidence" class="text-btn stage-evidence" @click="$emit('preview',progress.evidence)">查看本轮现场证据</button>
    <section v-if="progress.actions.length" class="slip-actions action-strip" aria-label="当前阶段可办操作">
      <button v-for="(action,index) in progress.actions" :key="action" :class="index===0?'primary':'secondary'"
        @click="$emit('action',action,order)">{{actionNames[action]}}</button>
    </section>
  </section>
</template>

<style scoped>
.order-drawer .stage-card{border-color:var(--line);min-width:0;overflow-wrap:anywhere}
.stage-card:not(.has-quote) header{border-color:var(--line)}
.stage-card:not(.has-quote) header svg{color:var(--green)}
.stage-card.has-quote{border-color:#e6c89e}
.stage-card h3{margin:0}
.stage-card .late{margin-inline-start:auto;color:#973c27;font-size:12px}
.stage-facts{display:grid;gap:7px;margin:0}
.stage-facts>div{display:grid;grid-template-columns:5em minmax(0,1fr);gap:12px;align-items:baseline}
.stage-facts dt{color:var(--muted);font-size:12px}
.stage-facts dd{margin:0;white-space:pre-line}
.stage-card .quote-detail{flex-wrap:wrap;gap:8px 16px}
.quote-detail>div{min-width:0}
.stage-evidence{justify-self:start}
.order-drawer .stage-card:has(.slip-actions){grid-template-rows:none}
.stage-card .slip-actions{display:flex;flex-wrap:wrap}
.stage-card .slip-actions button{min-height:40px}
@media(max-width:600px){.stage-card .slip-actions button,.stage-evidence{min-height:44px}}
</style>
