<script setup>
import {computed,reactive,ref,onMounted,onBeforeUnmount,watch} from 'vue'
import {api,post,aborted} from './api'
import {actionNames,roles,money} from './format'
import EvidencePreview from './EvidencePreview.vue'
const props=defineProps({action:String,record:Object,equipment:Array,contracts:Array,technicians:Array,stores:Array,accounts:Array,initial:Object})
const emit=defineEmits(['close','done'])
const dialog=ref(null),busy=ref(false),error=ref(''),file=ref(null),dispatchMode=ref(props.record.financial_status==='approved'?'approved':'auto')
const target=ref(props.record.id||props.equipment?.[0]?.id||'')
const form=reactive({priority:'normal',title:'',note:props.initial?.note??'',contract_id:'',technician_id:'',amount:'',reading:props.initial?.reading??'',outcome:props.initial?.outcome??(props.initial?'':'normal'),frequency_days:7,limit_value:8,role:props.record.role||'clerk',store_id:props.record.store_id||'',region_id:props.record.region_id||'',vendor_id:props.record.vendor_id||''})
let requestId=null,lastPayload='',uploaded=null
const names=actionNames
const newObject=computed(()=>['report','publish_template'].includes(props.action))
const isInspection=computed(()=>['inspect','recheck'].includes(props.action))
const isMaintenance=computed(()=>props.action==='submit_maintenance')
const submitLabel=computed(()=>({submit_maintenance:'提交记录',repair_maintenance:'确认转工单'}[props.action]||names[props.action]))
const noteActions=['urge','verify_prior_cost','reject_prior_cost','complete','return_repair','request_quote','quote','approve_quote','reject_quote','change_vendor','cancel','verify','inspect','recheck']
const noteRequired=['verify_prior_cost','reject_prior_cost','complete','return_repair','quote','reject_quote','change_vendor','cancel','inspect','recheck']
const needsContract=computed(()=>props.action==='request_quote'||props.action==='dispatch'&&dispatchMode.value==='contract')
watch(()=>form.contract_id,id=>{if(props.action==='dispatch')form.amount=props.contracts.find(c=>c.id===id)?.unit_limit||''})
const needsAmount=computed(()=>props.action==='quote'||props.action==='dispatch'&&dispatchMode.value==='contract')
const applicableContracts=computed(()=>props.contracts.filter(c=>!props.record.region_id||!c.region_id||props.record.region_id===c.region_id))
const regions=computed(()=>[...new Set(props.stores.map(s=>s.region_id).filter(Boolean))])
onMounted(()=>dialog.value?.showModal())
function close(){if(!busy.value){dialog.value?.close();emit('close')}}
const fileInput=ref(null),previewUrl=ref(''),previewMime=ref(''),fileError=ref(''),checkingFile=ref(false)
function releasePreview(){
 if(previewUrl.value)URL.revokeObjectURL(previewUrl.value)
 previewUrl.value=''
}
function clearFile(){
 releasePreview()
 file.value=null
 uploaded=null
 checkingFile.value=false
 fileError.value=''
 if(fileInput.value){fileInput.value.value='';fileInput.value.setCustomValidity('')}
}
onBeforeUnmount(clearFile)
async function changeFile(event){
 const input=event.target
 const selected=input.files[0]
 releasePreview()
 file.value=selected||null
 uploaded=null
 fileError.value=''
 input.setCustomValidity('')
 checkingFile.value=Boolean(selected)
 if(!selected)return
 try{
   if(selected.size>8*1024*1024)throw new Error('文件超过 8 MiB，请重新选择。')
   const bytes=new Uint8Array(await selected.slice(0,12).arrayBuffer())
   if(file.value!==selected)return
   const header=String.fromCharCode(...bytes)
   let mime
   if(header.startsWith('\x89PNG\r\n\x1a\n'))mime='image/png'
   else if(header.startsWith('\xff\xd8\xff'))mime='image/jpeg'
   else if(header.startsWith('RIFF')&&header.slice(8,12)==='WEBP')mime='image/webp'
   else if(header.startsWith('%PDF-'))mime='application/pdf'
   else throw new Error('请选择 PNG、JPEG、WebP 图片或 PDF 文件。')
   previewMime.value=mime
   previewUrl.value=URL.createObjectURL(selected.slice(0,selected.size,mime))
 }catch(e){
   if(file.value!==selected)return
   fileError.value=e instanceof DOMException?'文件读取失败，请重新选择。':e.message
   input.setCustomValidity(fileError.value)
 }finally{if(file.value===selected)checkingFile.value=false}
}
async function submit(){
 if(busy.value||checkingFile.value||fileError.value)return
 const action=props.action
 const params={}
 busy.value=true;error.value=''
 try{
   if(!newObject.value)params.version=props.record.version
   if(action==='report'){params.title=form.title.trim();params.priority=form.priority}
   if(needsContract.value)params.contract_id=form.contract_id
   if(needsAmount.value)params.amount=form.amount
   if(action==='dispatch'&&dispatchMode.value==='internal')params.technician_id=form.technician_id
   if(noteActions.includes(action))params.note=form.note.trim()
   if(isInspection.value)params.reading=Number(form.reading)
   if(isMaintenance.value)Object.assign(params,{outcome:form.outcome,note:form.note.trim()})
   if(action==='publish_template')Object.assign(params,{title:form.title.trim(),frequency_days:Number(form.frequency_days),limit_value:Number(form.limit_value)})
   if(action==='access_change')Object.assign(params,{role:form.role,store_id:form.store_id||null,region_id:form.region_id||null,vendor_id:form.vendor_id||null})
   if(file.value){
     if(!uploaded){
       const resourceType=isMaintenance.value?'maintenance':isInspection.value?'inspection':'work_order'
       const qs=new URLSearchParams({resource_type:resourceType,resource_id:target.value,filename:file.value.name})
       uploaded=await api('/attachments?'+qs,{method:'POST',raw:true,body:file.value,headers:{'Content-Type':file.value.type||'application/octet-stream'}})
     }
     params.evidence_id=uploaded.id
   }
   const payload={action,target:target.value,params}
   const signature=JSON.stringify(payload)
   if(signature!==lastPayload){lastPayload=signature;requestId=crypto.randomUUID()}
   const receipt=await post('/commands',{...payload,request_id:requestId})
   dialog.value?.close()
   emit('done',receipt)
 }catch(e){if(!aborted(e))error.value=e.message}
 finally{busy.value=false}
}
</script>
<template><dialog ref="dialog" class="modal action-modal" aria-labelledby="business-action-title" @cancel.prevent="close"><form @submit.prevent="submit">
<header class="panel-header"><div><div class="muted mono" v-if="record.id">{{record.id}} · v{{record.version||1}}</div><h2 id="business-action-title">{{names[action]||action}}</h2></div><button type="button" class="icon-btn" aria-label="关闭操作窗口" @click="close" :disabled="busy">×</button></header>
<div class="fields">
<label v-if="newObject">设备<select required v-model="target"><option v-for="e in equipment" :key="e.id" :value="e.id">{{e.name}} · {{e.id}} · {{e.store_id}}</option></select></label>
<label v-if="newObject">{{action==='report'?'故障描述':'模板名称'}}<input required maxlength="200" v-model.trim="form.title" :placeholder="action==='report'?'例如：冷柜温度持续高于 8℃':'例如：冷柜温度周检'"></label>
<label v-if="action==='report'">优先级<select v-model="form.priority"><option value="normal">普通</option><option value="urgent">紧急</option></select></label>
<label v-if="action==='dispatch'">派工方式<select v-model="dispatchMode"><option value="auto">按区域、技能和负载自动匹配</option><option value="internal">指定内部工程师</option><option value="contract">合同内授权派工</option><option v-if="record.financial_status==='approved'" value="approved">按已批准报价派工</option></select></label>
<label v-if="action==='dispatch' && dispatchMode==='internal'">工程师<select required v-model="form.technician_id"><option value="" disabled>选择区域内的工程师</option><option v-for="t in technicians" :key="t.id" :value="t.id">{{t.name||t.id}} · {{t.id}}</option></select></label>
<label v-if="needsContract">服务合同<select required v-model="form.contract_id"><option value="" disabled>选择已授权合同</option><option v-for="c in applicableContracts" :key="c.id" :value="c.id">{{c.name||c.id}} · {{c.id}}</option></select></label>
<label v-if="needsAmount">{{action==='quote'?'本次报价金额（元）':'本次预占金额（元）'}}<input required type="number" min="0.01" step="0.01" :readonly="action==='dispatch'" v-model="form.amount"></label>
<label v-if="isInspection">现场实测读数<input required name="reading" type="number" inputmode="decimal" autocomplete="off" step="0.01" v-model="form.reading"></label>
<div v-if="action==='publish_template'" class="field-pair"><label>周期（天）<input required type="number" min="1" v-model="form.frequency_days"></label><label>异常阈值<input required type="number" step="any" v-model="form.limit_value"></label></div>
<template v-if="action==='access_change'"><label>角色<select required v-model="form.role"><option v-for="(name,key) in roles" :value="key" :key="key">{{name}}</option></select></label>
<label>门店范围<select v-model="form.store_id"><option value="">未指定</option><option v-for="s in stores" :value="s.id" :key="s.id">{{s.name}} · {{s.id}}</option></select></label>
<div class="field-pair"><label>区域<select v-model="form.region_id"><option value="">未指定</option><option v-for="r in regions" :key="r">{{r}}</option></select></label><label>服务商编号<input v-model="form.vendor_id"></label></div></template>
<p v-if="isMaintenance||action==='repair_maintenance'">{{record.store_name||record.store_id}} · {{record.equipment_name||record.equipment_id}} · {{record.title}}</p>
<template v-if="isMaintenance">
  <label>保养结果<select required name="outcome" v-model="form.outcome"><option value="" disabled>请选择保养结果</option><option value="normal">正常</option><option value="abnormal">异常</option></select></label>
  <label>现场记录<textarea required name="note" autocomplete="off" rows="3" maxlength="1000" v-model.trim="form.note"></textarea></label>
</template>
<p v-if="action==='repair_maintenance'">将按本次异常记录创建或关联维修工单。{{record.note}}</p>
<label v-if="noteActions.includes(action)">办理说明<textarea :required="noteRequired.includes(action)" name="note" autocomplete="off" rows="3" maxlength="1000" v-model="form.note"></textarea></label>
<template v-if="action==='complete'||isInspection||isMaintenance">
  <label>现场证据（图片或 PDF，最大 8 MiB）<input ref="fileInput" :required="isMaintenance" :disabled="busy" name="evidence" type="file" accept="image/jpeg,image/png,image/webp,application/pdf" :aria-invalid="Boolean(fileError)" :aria-describedby="fileError?'evidence-file-error':undefined" @change="changeFile"></label>
  <div v-if="file" class="selected-evidence">
    <p v-if="fileError" id="evidence-file-error" class="error" role="alert">{{fileError}}</p>
    <EvidencePreview v-else-if="previewUrl" :src="previewUrl" :mime="previewMime" :filename="file.name"/>
    <button type="button" class="text-btn" :disabled="busy" @click="clearFile();fileInput?.focus()">移除文件</button>
  </div>
</template>
<p class="notice" v-if="action==='settle'">确认将费用 {{money(record.amount)}} 计入结算，本次决定将记录到审计时间线。</p>
<p v-if="error" class="error" role="alert">{{error}}</p></div>
<footer class="dialog-actions"><button type="button" class="secondary" :disabled="busy" @click="close">取消</button><button class="primary" :disabled="busy||checkingFile">{{busy?'正在提交…':submitLabel}}</button></footer>
</form></dialog></template>

<style scoped>
.selected-evidence{display:grid;gap:6px;min-width:0;margin-top:-6px}
.selected-evidence button{justify-self:start}
.fields input[type=file]{min-width:0;max-width:100%;box-sizing:border-box}
</style>
