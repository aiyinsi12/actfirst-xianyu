<script setup>
import { inspectionLabel, inspectionTime, label, orderOverdue, statusClass, valueText } from './format'
defineProps({rows:{type:Array,default:()=>[]},columns:{type:Array,required:true},clickable:{type:Boolean,default:false},empty:{type:String,default:'当前范围内没有记录。'},showAction:{type:Boolean,default:true},orderList:Boolean,inspectionList:Boolean,businessTime:String})
const emit = defineEmits(['select'])
function openRow(event, row) {
  event.currentTarget.querySelector('.row-trigger')?.focus({preventScroll:true})
  emit('select',row)
}
</script>
<template><div class="table-scroll"><table><thead><tr><th v-for="c in columns" :key="c[0]" :data-field="c[0]" scope="col">{{c[1]}}</th><th v-if="clickable && showAction" class="action-col" scope="col">操作</th></tr></thead>
<tbody><tr v-for="r in rows" :key="r.id" :class="{actionable:clickable}" @click="clickable && openRow($event,r)">
<td v-for="(c,i) in columns" :key="c[0]" :data-field="c[0]" :class="{mono:c[0]==='id'||c[0].endsWith('_id'),lead:i===0}">
<template v-if="inspectionList && i===0"><div class="inspection-task"><button class="row-trigger" @click.stop="$emit('select',r)">{{r.title}}</button><span>{{r.id}}</span></div><small class="inspection-spec">{{[r.category,r.equipment_name,r.equipment_id].filter(Boolean).join(' · ')}}<template v-if="r.limit_value!=null"> · 巡检阈值 {{Number(r.limit_value)}}</template></small></template>
<span v-else-if="inspectionList && c[0]==='store_name'" class="inspection-store">{{r.store_name}}</span>
<span v-else-if="inspectionList && c[0]==='due_at'">{{inspectionTime(r.due_at,businessTime)}}</span>
<span v-else-if="inspectionList && c[0]==='status'" class="inspection-state" :data-status="r.inspection_state" :title="label(r.status)">{{inspectionLabel(r.inspection_state)}}</span>
<button v-else-if="clickable && i===0" class="row-trigger" @click.stop="$emit('select',r)">{{valueText(c[0],r[c[0]] || r.id)}}</button>
<span v-else-if="['priority','status','settlement_status','financial_status'].includes(c[0])" class="pill" :class="statusClass(r[c[0]])">{{label(r[c[0]])}}</span>
<span v-else>{{c[0]==='store_id' && r.store_name ? r.store_name : valueText(c[0],r[c[0]])}}</span>
<small v-if="orderList && c[0]==='store_id' && r.equipment_id" class="asset-code">{{r.equipment_id}}</small>
<small v-if="orderList && c[0]==='due_at' && businessTime && orderOverdue(r,businessTime)" class="late-label">已超时</small></td>
<td v-if="clickable && showAction" class="action-col"><button class="detail-link" @click.stop="$emit('select',r)">查看详情</button></td></tr></tbody></table><p v-if="!rows.length" class="empty">{{empty}}</p></div></template>
