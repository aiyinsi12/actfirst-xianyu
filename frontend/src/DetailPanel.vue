<script setup>
import {ref,computed,watch,onMounted,onBeforeUnmount,nextTick} from 'vue'
import {api,aborted,enc,freeBlob} from './api'
import {fieldNames,actionNames,label,valueText,statusClass,time,money} from './format'
import {ArrowUpRight,Clock3,Refrigerator,X} from 'lucide-vue-next'
import RecordTree from './RecordTree.vue'
import EvidencePreview from './EvidencePreview.vue'
import OrderProgressCard from './OrderProgressCard.vue'
import PublicDataSources from './PublicDataSources.vue'
import {orderProgress} from './orderProgress'
const props=defineProps({kind:String,record:Object,loading:Boolean,canBack:Boolean,storeName:String,businessTime:String})
const emit=defineEmits(['close','action','trace','open-detail','back'])
const dialog=ref(null),file=ref(''),fileMeta=ref(null),error=ref(''),waiting=ref(''),sections=ref(props.kind==='orders'?'rounds':'events')
let token=0
const groupNames={maintenance_history:'保养记录',repair_history:'故障维修',cost_history:'设备费用',rounds:'维修记录',quotes:'报价与审批',events:'操作时间线',cost_items:'费用明细',readings:'历次读数',attachments:'现场证据'}
const sectionsFor=computed(()=>Object.entries(groupNames).filter(([k])=>Array.isArray(props.record[k]) && !(props.kind==='orders' && k==='cost_items' && !props.record[k].length)))
const meta=computed(()=>Object.entries(props.record).filter(([k,v])=>['id','title','name','store_id','store_name','category','serial_number','address','equipment_id','region_id','region_name','vendor_id','contract_id','order_id','round_no','assignee_id','priority','financial_status','settlement_status','role','valid_from','approval_version','approved_by','amount','ceiling','unit_limit','available_amount','valid_until','reserved_amount','spent_amount','reading','limit_value','frequency_days','period_key','due_at','created_at','version'].includes(k)&&v!=null))
const progress=computed(()=>props.kind==='orders' && props.record.status ? orderProgress(props.record) : null)
const longTitle=computed(()=>(props.record.title?.length || 0)>60)
const pendingQuote=computed(()=>progress.value?.quote?.status==='pending')
const secondaryActions=computed(()=>(props.record.allowed_actions||[]).filter(a=>!progress.value?.actions.includes(a)))
const maintenanceStatus = {due:'待保养',normal:'已保养',abnormal:'发现异常'}
const reviewStatus={pending:'待复查',passed:'已复查通过',failed:'上次复查仍超限',unrecorded:'未记录现场复核'}
const sourceKind={inspections:'巡检',maintenance:'维保任务'}
const repairStatus=status=>status==='closed'?'已关单':label(status)
const attachmentFor=id=>props.record.attachments?.find(file=>file.id===id)
const repairEntries=computed(()=>{
 const r=props.record
 const records=(r.events||[]).filter(e=>!['quote','complete','report','sla_escalated','urge'].includes(e.action)).map(e=>({key:'e'+e.id,at:e.created_at,title:actionNames[e.action]||label(e.action),note:e.message}))
 for(const q of r.quotes||[])records.push({key:q.id,at:q.created_at,title:'服务商提交维修报价',note:q.id+' · '+money(q.amount)+' · '+q.note,tone:'quote'})
 for(const round of r.rounds||[])if(round.completed_at||round.work_note)records.push({key:'r'+round.round_no,at:round.completed_at,title:'第 '+round.round_no+' 轮维修',note:round.work_note||label(round.status)})
 const report=(r.events||[]).find(e=>e.action==='report')
 if(r.created_at)records.push({key:'report',at:r.created_at,title:'生成报修工单',note:report?.message||r.title})
 return records.sort((a,b)=>String(b.at||'').localeCompare(String(a.at||'')))
})
function shortTime(v){return v?time(v).slice(5).replace('-','/'):'—'}
function clearFile(){token++;if(file.value)freeBlob(file.value);file.value='';fileMeta.value=null;waiting.value='';error.value=''}
watch(()=>props.record.id,()=>{clearFile();sections.value=props.kind==='orders'?'rounds':'events'})
onBeforeUnmount(() => {
  dialog.value?.close()
  clearFile()
})
onMounted(()=>dialog.value?.showModal())
const evidenceHeading=ref(null)
let previewTrigger
function closePreview(){clearFile();if(previewTrigger?.isConnected)previewTrigger.focus()}
async function preview(a){
 previewTrigger=document.activeElement
 clearFile();const seq=token;const id=a.id||a.attachment_id;waiting.value=id
 try{
   const url=await api('/attachments/'+enc(id),{blob:true})
   if(token!==seq){freeBlob(url);return}file.value=url;fileMeta.value=a
   await nextTick();if(token===seq)evidenceHeading.value?.focus()
 }catch(e){if(!aborted(e)&&seq===token)error.value=e.message}
 finally{if(seq===token)waiting.value=''}
}
const chosen=computed(()=>sectionsFor.value.some(([k])=>k===sections.value)?sections.value:sectionsFor.value[0]?.[0])
const items=computed(()=>props.record[chosen.value]||[])
</script>
<template><dialog ref="dialog" class="modal drawer" :class="{'order-drawer':kind==='orders'}" aria-label="记录详情" @cancel.prevent="emit('close')">
<header v-if="kind==='orders'" class="panel-header order-heading"><div class="order-ident"><b>{{storeName||record.store_id}} · {{record.equipment_id}}</b><i>|</i>{{record.id}} <strong v-if="record.priority==='urgent'">紧急</strong></div><button class="icon-btn" @click="emit('close')" aria-label="关闭详情"><X :size="19"/></button><h2>{{longTitle ? record.title.slice(0,40)+'…' : record.title || '工单详情'}}</h2><span v-if="record.status" class="header-state pill" :class="pendingQuote?'pending':statusClass(record.status)"><i></i>{{label(record.status)}}<template v-if="pendingQuote"> · 待审批</template></span><details v-if="longTitle" :key="record.id" class="full-title"><summary>查看完整报修事项</summary><p>{{record.title}}</p></details><div v-if="record.id" class="order-asset"><Refrigerator :size="15"/>{{[record.category,record.equipment_name||record.equipment_id].filter(Boolean).join(' · ')}}<span>·</span><Clock3 :size="15"/>截止 {{shortTime(record.due_at)}}</div></header>
<header v-else class="panel-header"><div><div v-if="record.id" class="muted doc-id">{{record.id}} <span v-if="record.priority==='urgent'" class="pill warning">紧急</span></div><h2>{{record.title||record.name||({orders:'工单详情',inspections:'巡检详情',finance:'费用详情',contracts:'服务合同',trace:'费用溯源',equipment:'设备档案',stores:'门店详情',accounts:'账号范围',sop:'操作规程',public_cases:'公开案件详情'}[kind])}}</h2></div><button class="icon-btn" @click="emit('close')" aria-label="关闭详情">×</button></header>
<div class="drawer-content"><button v-if="canBack" class="text-btn" @click="emit('back')">← 返回上一条详情</button><p v-if="loading" class="notice">正在读取最新记录…</p>
<template v-else-if="kind==='public_cases'">
  <dl class="meta-grid">
    <div><dt>行政区</dt><dd>{{record.district||'未填写'}}</dd></div>
    <div><dt>建议日期</dt><dd>{{record.reported_date}}</dd></div>
  </dl>
  <section class="field-record" aria-label="派工明细">
    <h3>派工明细 · {{record.dispatch_count}} 条</h3>
    <article v-for="(dispatch,index) in record.dispatches" :key="index">
      <h4>{{dispatch.item||'事项未填写'}}</h4>
      <dl class="meta-grid">
        <div><dt>案件类别</dt><dd>{{dispatch.category||'未填写'}}</dd></div>
        <div><dt>承办机关</dt><dd>{{dispatch.agency||'未填写'}}</dd></div>
        <div><dt>除管日期</dt><dd>{{dispatch.closed_date||'本期未填写'}}</dd></div>
      </dl>
    </article>
  </section>
  <section class="field-record" aria-label="案件来源"><h3>数据来源</h3><PublicDataSources :sources="record.sources||[]"/></section>
</template>
<template v-else-if="kind==='sop'">
  <dl class="meta-grid">
    <div><dt>版本</dt><dd>{{record.version}}</dd></div>
    <div><dt>适用范围</dt><dd>{{record.scope}}</dd></div>
  </dl>
  <section class="field-record" aria-label="规程正文">
    <p>{{record.summary}}</p>
    <article v-for="[heading, body] in record.clauses" :key="heading">
      <h3>{{heading}}</h3>
      <p>{{body}}</p>
    </article>
  </section>
</template>
<template v-else-if="kind==='trace'">
  <section class="trace-head"><small>{{record.cost_item?.id}}</small><h3>{{record.work_order?.title}}</h3><p>{{record.store?.name}} · {{record.equipment?.name}} · {{record.work_order?.id}}</p><b>{{valueText('amount',record.cost_item?.amount)}}</b> <span class="pill">{{label(record.cost_item?.status)}}</span></section>
  <details v-for="k in ['source_report','source_inspections','rounds','quotes','attachments','funding_entries','settlement','agent_receipts','receipts']" :key="k" class="trace-part" :open="k==='settlement'"><summary>{{fieldNames[k]||k}} <small v-if="Array.isArray(record[k])">{{record[k].length}}</small></summary><div v-if="k==='attachments'" class="records"><button class="file-row" v-for="a in record.attachments" :key="a.id" @click="preview(a)">{{a.filename||a.id}} <span>查看证据 ↗</span></button></div><RecordTree v-else-if="record[k]" :value="record[k]"/><small v-else>暂无记录</small></details>
  </template>
<template v-else>
<div v-if="kind!=='orders'" class="badges"><span v-if="record.status" class="pill" :class="statusClass(record.status)">{{kind==='maintenance'?maintenanceStatus[record.status]||label(record.status):label(record.status)}}</span><span v-if="record.priority==='urgent'" class="pill warning">紧急</span></div>
<dl v-if="kind==='maintenance'" class="meta-grid">
  <div><dt>应保养日期</dt><dd>{{record.period_date}}</dd></div>
  <div v-if="record.submitted_at"><dt>完成时间</dt><dd>{{time(record.submitted_at)}}</dd></div>
  <div v-if="record.note"><dt>现场记录</dt><dd>{{record.note}}</dd></div>
</dl>
<section v-if="kind==='inspections' && record.reading!=null" class="field-record" aria-label="初检记录">
  <h3>初检记录</h3>
  <p>{{record.initial_result==='abnormal'?'发现异常':'合格'}} · 读数 {{record.reading}} · 上限 {{record.limit_value}}</p>
  <p v-if="record.note">{{record.note}}</p>
  <button v-if="attachmentFor(record.evidence_id)" type="button" class="text-btn field-button" @click="preview(attachmentFor(record.evidence_id))">查看初检证据 <ArrowUpRight :size="14" aria-hidden="true"/></button>
</section>
<section v-if="record.order_id && ['inspections','maintenance'].includes(kind)" class="field-record" aria-label="整改进展">
  <h3>整改进展</h3>
  <p>关联维修 · {{repairStatus(record.order_status)}}</p>
  <button type="button" class="text-btn field-button" @click="emit('open-detail','orders',{id:record.order_id})">关联维修工单 {{record.order_id}} <ArrowUpRight :size="14" aria-hidden="true"/></button>
  <p v-if="record.review_status">现场复核 · {{reviewStatus[record.review_status]}}</p>
  <p v-if="record.recheck_value!=null">复查读数 {{record.recheck_value}}<template v-if="record.recheck_note"> · {{record.recheck_note}}</template></p>
</section>
<OrderProgressCard v-if="progress" :order="record" :progress="progress" :business-time="record.as_of || businessTime"
  @action="(action,order)=>emit('action',action,order)" @preview="preview"/>
<section v-if="record.field_sources?.length" class="field-record" aria-label="来源记录">
  <h3>来源记录</h3>
  <article v-for="source in record.field_sources" :key="source.id">
    <button type="button" class="text-btn field-button" @click="emit('open-detail',source.kind,source)">{{sourceKind[source.kind]}} {{source.id}} <ArrowUpRight :size="14" aria-hidden="true"/></button>
    <p v-if="source.reading!=null">初检读数 {{source.reading}} · 上限 {{source.limit_value}}</p>
    <p v-if="source.note">{{source.note}}</p>
    <p v-for="(reading,i) in source.rechecks" :key="i">复查读数 {{reading.reading}}<template v-if="reading.note"> · {{reading.note}}</template></p>
    <button v-for="a in source.attachments" :key="a.id" type="button" class="file-row" @click="preview(a)">{{a.filename}} <span>{{waiting===a.id?'正在读取…':'查看证据'}}</span></button>
  </article>
</section>
<dl v-if="kind!=='orders'" class="meta-grid"><div v-for="[k,v] in meta" :key="k"><dt>{{fieldNames[k]||k}}</dt><dd>{{valueText(k,v)}}</dd></div></dl>
<template v-if="sectionsFor.length"><nav class="tabs" aria-label="关联记录"><button v-for="[key,name] in sectionsFor" :key="key" :class="{selected:chosen===key}" @click="sections=key;clearFile()">{{name}} <small v-if="kind!=='orders'">{{record[key].length}}</small></button></nav>
<p v-if="!items.length && !(chosen==='rounds'&&repairEntries.length)" class="empty">暂无{{groupNames[chosen]}}。</p>
<div v-if="chosen==='repair_history'||chosen==='cost_history'"><button class="file-row" v-for="r in items" :key="r.id" @click="emit('open-detail',chosen==='repair_history'?'orders':'finance',r)">{{r.title||r.id}} · {{r.amount??label(r.status)}} ↗</button></div>
<div v-else-if="chosen==='maintenance_history'" class="timeline"><article v-for="r in items" :key="r.id"><small>{{time(r.submitted_at)}} · {{r.submitted_name||r.submitted_by}}</small><h4>{{r.title}} · {{r.status==='abnormal'?'发现异常':'已保养'}}</h4><p>{{r.note}}</p><button v-if="r.evidence_id" class="text-btn" @click="preview({id:r.evidence_id,filename:r.evidence_name,mime:r.evidence_mime})">查看保养证据 ↗</button><button v-if="r.order_id" class="text-btn" @click="emit('open-detail','orders',{id:r.order_id})">关联工单 {{r.order_id}} ↗</button></article></div>
<div v-else-if="chosen==='events'" class="timeline"><article v-for="(e,i) in items" :key="e.id||i"><small>{{time(e.created_at||e.at||e.occurred_at)}} · {{e.actor_id||e.actor||'系统'}}{{e.is_agent?' · AI 代办':''}}</small><h4>{{actionNames[e.action]||label(e.kind||e.event||e.action)||'操作记录'}}</h4><p>{{e.message||e.note||e.detail}}</p></article></div>
<div v-else-if="chosen==='attachments'" class="records"><button class="file-row" v-for="a in items" :key="a.id" @click="preview(a)">{{a.filename||a.name||a.id}} <span>{{waiting===a.id?'正在读取':'查看照片 ↗'}}</span></button>
</div>
<div v-else-if="chosen==='readings'" class="timeline"><article v-for="r in items" :key="r.id"><small>{{time(r.created_at)}} · {{r.actor_id}}</small><h4>{{r.kind==='recheck'?'复查':'初检'}}读数 {{r.reading}}</h4><p>{{r.note}}</p><button v-if="attachmentFor(r.evidence_id)" type="button" class="text-btn field-button" @click="preview(attachmentFor(r.evidence_id))">查看{{r.kind==='recheck'?'复查':'初检'}}证据 <ArrowUpRight :size="14" aria-hidden="true"/></button></article></div>
<div v-else-if="chosen==='rounds'" class="repair-log"><article v-for="entry in repairEntries" :key="entry.key" :class="entry.tone"><h4>{{entry.title}}</h4><time>{{shortTime(entry.at)}}</time><p>{{entry.note}}</p></article>
<details v-if="items.length"><summary>轮次明细</summary><RecordTree v-for="round in items" :key="round.round_no" :value="round"/></details></div>
<div v-else class="records"><div class="tree-item" v-for="(r,i) in items" :key="r.id||i"><RecordTree :value="r"/><button v-if="chosen==='cost_items'" class="text-btn" @click="emit('trace',r)">查看费用溯源 ↗</button></div></div>
</template><details v-if="kind==='orders'" class="order-meta"><summary>工单信息　<span>{{storeName||record.store_id}}　/　{{record.equipment_id}}</span></summary><dl class="meta-grid"><div v-for="[k,v] in meta" :key="k"><dt>{{fieldNames[k]||k}}</dt><dd>{{valueText(k,v)}}</dd></div></dl></details>
</template>
<p v-if="error" class="error" role="alert">{{error}}</p><section v-if="file" class="evidence-panel"><h3 ref="evidenceHeading" tabindex="-1">{{fileMeta.filename||'现场证据'}}</h3><EvidencePreview :src="file" :mime="fileMeta.mime" :filename="fileMeta.filename||fileMeta.id"/><div><a class="text-btn" :href="file" :download="fileMeta.filename||fileMeta.id">下载证据</a> <button class="text-btn" @click="closePreview">关闭证据</button></div></section></div>
<footer v-if="!loading&&(secondaryActions.length||kind==='finance')" class="action-strip drawer-actions" aria-label="办理操作"><small>办理操作</small><div>
<button v-for="a in secondaryActions" :key="a" class="secondary" @click="emit('action',a,record)">{{actionNames[a]||a}}</button>
<button v-if="kind==='finance'" class="secondary" @click="emit('trace',record)">查看费用溯源 ↗</button></div></footer>
</dialog></template>

<style scoped>
.field-record { padding-block:14px; border-block-start:1px solid var(--line); overflow-wrap:anywhere; }
.field-record h3 { margin-block:0 5px; }
.field-record p { margin-block:5px; }
.field-record article+article { margin-block-start:12px; }
.field-button { display:inline-flex; align-items:center; gap:4px; min-height:32px; text-align:start; }
</style>
