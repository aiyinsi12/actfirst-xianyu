<script setup>
import { computed,ref,onActivated,onDeactivated,onMounted,nextTick,onBeforeUnmount,watch } from 'vue'
import {api,post,aborted,list,enc} from './api'
import {actionNames,time,chatCostTrace,chatSummary} from './format'
import { MoreHorizontal, Plus, ArrowUp, BrainCircuit, ChevronDown, Paperclip, Tag, Database, Trash2 } from 'lucide-vue-next'
import ChatQueryEvidence from './ChatQueryEvidence.vue'
import ChatReferencePicker from './ChatReferencePicker.vue'
import ChatExecutionPlan from './ChatExecutionPlan.vue'
import ChatCostTrace from './ChatCostTrace.vue'
import ChatThreadManager from './ChatThreadManager.vue'
const props=defineProps({source:{type:String,required:true},user:{type:Object,required:true},scopeDescription:String,businessTime:String,canBrief:Boolean,startBrief:Boolean,handoffBusy:Boolean,initialThread:{type:String,default:null}})
const emit=defineEmits(['changed','started','select-thread','change-source','open-detail','open-handoff'])
const isHotline=computed(()=>props.source==='tainan_1999')
const sourceName=computed(()=>isHotline.value?'台南市 1999 热线':'鲜域运维')
const sourceSelect=ref(null)
const showThreads=ref(false)
const managing=ref(false), manageButton=ref(null)
const menuId=ref('')
const menuAbove=ref(false)
let menuTrigger=null
const newButton=ref(null)
const draftField=ref(null)
const deleteDialog=ref(null), deleteTarget=ref(null), deleteError=ref('')
const outgoing=ref('')
const failedMessage=ref('')
let deleteTrigger=null
const picker=ref('')
async function insertReference(value){
 picker.value='';draft.value=[draft.value.trimEnd(),value].filter(Boolean).join(' ')+' '
 await nextTick();draftField.value?.focus()
}
function sendKey(event){
 if(event.isComposing||event.keyCode===229||event.shiftKey||event.altKey)return
 event.preventDefault();send()
}
const activeTitle=computed(()=>threads.value.find(t=>t.id===thread.value)?.title || (thread.value?'当前会话':'新会话 (未命名)'))
const dayGroups=computed(()=>{
  const groups=[]
  for(const item of threads.value){
    const stamp=time(item.updated_at).slice(0,10)
    const today=time(props.businessTime||new Date().toISOString()).slice(0,10)
    const age=(Date.parse(today)-Date.parse(stamp))/86400000
    const date=age===0?'今天':age===1?'昨天':!managing.value&&age>1&&age<=7?'前 7 天':stamp
    if(groups.at(-1)?.date!==date) groups.push({date,items:[]})
    groups.at(-1).items.push(item)
  }
  return groups
})
function closeMenu(restoreFocus=false){
  if(restoreFocus && menuId.value)menuTrigger?.focus({preventScroll:true})
  menuId.value=''
  menuTrigger=null
}
async function toggleMenu(id,event,focusAction=false){
  if(menuId.value===id&&!focusAction){closeMenu();return}
  menuTrigger=event.currentTarget
  const list=menuTrigger.closest('.thread-history').getBoundingClientRect()
  const trigger=menuTrigger.getBoundingClientRect()
  menuId.value=id
  await nextTick()
  if(menuId.value!==id)return
  const action=menuTrigger.parentElement.querySelector('.thread-delete')
  const below=Math.min(list.bottom,window.innerHeight)-trigger.bottom
  menuAbove.value=below<action.parentElement.offsetHeight+2 && trigger.top-list.top>below
  if(focusAction)action.focus({preventScroll:true})
}
function outsideMenu(event){
  if(menuId.value && !menuTrigger?.parentElement.contains(event.target))closeMenu()
}
onMounted(()=>document.addEventListener('pointerdown',outsideMenu,true))
onBeforeUnmount(()=>document.removeEventListener('pointerdown',outsideMenu,true))
async function newChat(){managing.value=false;showThreads.value=false;await open('');draftField.value?.focus()}
function toggleManage(){closeMenu();managing.value=!managing.value}
function evidenceFacts(m){
  const shown=new Set([m.text,...(m.plan?.steps||[]).map(step=>step.text)].filter(Boolean).flatMap(s=>s.split('\n').map(line=>line.trim())))
  return [...new Set(m.execution.evidence||[])].filter(fact=>!shown.has(fact.trim()))
}
const shiftPlan=ref(null)
const plan=ref(null)
const planControl=ref(null)
const threads=ref([]),thread=ref(''),history=ref([]),pending=ref([]),draft=ref(''),busy=ref(false),loading=ref(true),error=ref(''),feed=ref(null)
const costTraces=computed(()=>new Map(history.value.map(message=>[message.id,chatCostTrace(message)])))
let selection=0,alive=true,attempt=null
const composeKey='opsChatDraft.'+props.source
function saveDraft(){
 if(!alive)return
 try{
   if(!draft.value&&!attempt)sessionStorage.removeItem(composeKey)
   else sessionStorage.setItem(composeKey,JSON.stringify({user:props.user.id,version:props.user.version,
     thread:thread.value||'',text:draft.value,attempt}))
 }catch{ /* The active tab still holds the draft when browser storage is unavailable. */ }
}
function storedDraft(){
 try{
   const saved=JSON.parse(sessionStorage.getItem(composeKey))
   return saved?.user===props.user.id && saved.version===props.user.version ? saved : null
 }catch{return null}
}
watch(draft,saveDraft,{flush:'sync'})
let pollTimer
const HISTORY_LIMIT=30
const historyCursor=ref(null),olderLoading=ref(false),historyError=ref('')
let historyRevision=0
function historyPath(id,cursor=null){
  const path='/chat/threads/'+enc(id)+'?limit='+HISTORY_LIMIT
  return cursor===null?path:path+'&before_seq='+cursor
}

async function loadOlder(event){
  if(historyCursor.value===null||olderLoading.value||busy.value||loading.value)return
  const revision=historyRevision
  const keyboard=event.detail===0
  olderLoading.value=true
  historyError.value=''
  try{
    const result=await api(historyPath(thread.value,historyCursor.value))
    if(!alive||revision!==historyRevision)return
    const viewport=feed.value
    const anchor=viewport?.querySelector('.bubble')
    const offset=anchor?.getBoundingClientRect().top
    const known=new Set(history.value.map(message=>message.id))
    history.value=[...(result.messages||[]).filter(message=>!known.has(message.id)),...history.value]
    historyCursor.value=result.pagination?.before_seq??null
    await nextTick()
    if(viewport&&anchor&&revision===historyRevision){
      viewport.scrollTop+=anchor.getBoundingClientRect().top-offset
      if(keyboard)anchor.focus({preventScroll:true})
    }
  }catch(e){
    if(revision!==historyRevision||aborted(e))return
    if(e.status===404)forgetThread(thread.value)
    else if(e.status===403)open(thread.value)
    else historyError.value='暂时无法读取更早消息，请重试。'
  }finally{
    if(revision===historyRevision)olderLoading.value=false
  }
}
const viewedPage=ref(null)
function rememberPage(message,page,step=null){
  viewedPage.value={message:message.id,step,page}
}
const running=computed(()=>plan.value?.state==='running')
const detachedPlan=computed(()=>plan.value && !history.value.some(m=>m.plan?.id===plan.value.id))
function resumePlanOnReconnect(){
  if(planControl.value?.reloadRequired)controlPlan('reload',[])
}
onMounted(()=>window.addEventListener('online',resumePlanOnReconnect))
onBeforeUnmount(()=>{
  alive=false;selection++;clearTimeout(pollTimer)
  window.removeEventListener('online',resumePlanOnReconnect)
})
function render(result, scroll=true){
  const following=scroll || !feed.value || feed.value.scrollHeight-feed.value.scrollTop-feed.value.clientHeight<45
  const nextPlan=result.plan
  const openedRepairPlan=nextPlan?.workflow==='repair_dispatch' && nextPlan.candidates?.length &&
    (nextPlan.state==='awaiting_confirmation'||!nextPlan.selected_candidate_ids?.length) &&
    (nextPlan.id!==plan.value?.id || plan.value?.state==='running' && nextPlan.state!=='running')
  thread.value=result.thread_id;emit('select-thread',thread.value,props.source)
  plan.value=result.plan||null;shiftPlan.value=result.shift_plan||null
  if(planControl.value?.planId!==plan.value?.id)planControl.value=null
  historyRevision++
  historyCursor.value=result.pagination?.before_seq??null
  olderLoading.value=false
  historyError.value=''
  history.value=result.messages||[];pending.value=result.pending||[]
  if(following)nextTick(()=>{
    if(!feed.value)return
    const repairCard=openedRepairPlan && feed.value.querySelector('[data-active-repair-plan]')
    if(repairCard){
      feed.value.scrollTop+=repairCard.getBoundingClientRect().top-feed.value.getBoundingClientRect().top-12
    }else feed.value.scrollTop=feed.value.scrollHeight
  })
  clearTimeout(pollTimer)
  if(running.value)pollTimer=setTimeout(poll,500,selection,thread.value)
}
async function poll(seq,id){
  if(!alive || seq!==selection || id!==thread.value)return
  try{
    const result=await api(historyPath(id))
    if(seq!==selection)return
    const known=new Set(history.value.filter(m=>m.receipt).map(m=>m.receipt.id))
    if(result.messages.some(m=>m.receipt&&!known.has(m.receipt.id)))emit('changed')
    error.value='';render(result,false)
  }catch(e){
    if(seq!==selection||aborted(e))return
    if(e.status===404)forgetThread(id)
    else if(e.status===403){plan.value=null;history.value=[];pending.value=[];shiftPlan.value=null}
    else if(!e.status||e.status>=500)pollTimer=setTimeout(poll,1500,seq,id)
    error.value=e.message
  }
}
function refresh(manual=false) {
  if (thread.value && !loading.value && !busy.value && (manual||!running.value)) {
    return poll(selection, thread.value)
  }
}
function focusSource(){sourceSelect.value?.focus({preventScroll:true})}
defineExpose({refresh,focusSource})
async function reloadThreads(){threads.value=list(await api('/chat/threads?data_source='+enc(props.source)))}
function forgetThread(id){
  threads.value=threads.value.filter(item=>item.id!==id)
  if(thread.value===id)open('')
}
async function askDelete(item,event){
  if(busy.value)return
  deleteTrigger=event.currentTarget.closest('.thread-row').querySelector('.thread-more')
  deleteTarget.value=item
  deleteError.value=''
  closeMenu()
  await nextTick()
  deleteDialog.value?.showModal()
}
function closeDelete(){
  if(busy.value)return
  deleteDialog.value?.close()
  deleteTarget.value=null
  const target=deleteTrigger?.isConnected?deleteTrigger:newButton.value
  target?.focus({preventScroll:true})
  deleteTrigger=null
}
async function removeThread(){
  const item=deleteTarget.value
  if(busy.value || !item)return
  busy.value=true
  deleteError.value=''
  try{
    await api('/chat/threads/'+enc(item.id),{method:'DELETE'})
    if(alive)forgetThread(item.id)
  }catch(e){
    if(alive&&!aborted(e)){
      if(e.status===404)forgetThread(item.id)
      else deleteError.value=e.message
    }
  }finally{
    if(alive){
      busy.value=false
      await nextTick()
      if(!deleteError.value)closeDelete()
      else deleteDialog.value?.querySelector('.danger-btn')?.focus()
    }
  }
}
async function open(id){
  closeMenu();viewedPage.value=null;clearTimeout(pollTimer);plan.value=null;planControl.value=null
  const seq=++selection;error.value='';attempt=null;outgoing.value='';failedMessage.value='';thread.value=id;draft.value='';history.value=[];pending.value=[]
  saveDraft()
  historyRevision++;historyCursor.value=null;olderLoading.value=false;historyError.value=''
  emit('select-thread',id,props.source);shiftPlan.value=null;loading.value=!!id
  try{if(id){const r=await api(historyPath(id));if(seq===selection)render(r)}}
  catch(e){if(!aborted(e)&&seq===selection){if(e.status===404)forgetThread(id);error.value=e.message}}finally{if(seq===selection)loading.value=false}
}
async function recoverPlan(path, seq, planId, notice){
  planControl.value={planId,action:'reload',reloadRequired:true}
  try {
    const result=await api(path+'?limit='+HISTORY_LIMIT)
    if(!alive||seq!==selection)return
    render(result,false)
    if(plan.value?.id===planId)planControl.value={planId,notice}
  }catch(e){
    if(!alive||seq!==selection||aborted(e))return
    if(e.status===404){forgetThread(thread.value);return}
    if(e.status===403){
      plan.value=null;history.value=[];pending.value=[];shiftPlan.value=null;planControl.value=null
      error.value=e.message
      return
    }
    planControl.value={planId,error:'无法读取最新方案，请恢复连接后重新读取。',reloadRequired:true,canReload:true}
  }
}
async function controlPlan(action, ids){
  const current=plan.value
  if(!current||current.workflow!=='repair_dispatch'||!current.controllable||current.state!=='awaiting_confirmation'||busy.value||loading.value)return
  if(action==='confirm'&&(!current.confirmable||!current.selected_candidate_ids?.length))return
  if(action!=='reload'&&planControl.value?.reloadRequired)return
  const seq=selection
  const path='/chat/threads/'+enc(thread.value)
  const planId=current.id
  busy.value=true
  planControl.value={planId,action}
  try{
    if(action==='reload'){
      await recoverPlan(path,seq,planId,'已读取最新方案。')
      return
    }
    const candidateIds=action==='confirm' ? current.selected_candidate_ids : ids
    const payload={action,expected_version:current.version,candidate_ids:[...candidateIds].sort()}
    if(action==='confirm')payload.request_id=`repair-dispatch:${planId}:${current.version}`
    const result=await post(path+'/plans/'+enc(planId)+'/control',payload)
    if(!alive||seq!==selection)return
    render(result,false)
    if(plan.value?.id===planId)planControl.value={planId,notice:action==='select'?'已保存选择。':''}
    if(action==='confirm')emit('changed')
  }catch(e){
    if(!alive||seq!==selection||aborted(e))return
    if([403,404,409,410].includes(e.status)){
      await recoverPlan(path,seq,planId,'方案已更新，请核对最新选择后重试。')
    }else if(!e.status||e.status>=500){
      await recoverPlan(path,seq,planId,'提交中断，已读取最新方案。请核对当前状态。')
      if(action==='confirm'&&plan.value?.id===planId&&plan.value.state!=='awaiting_confirmation')emit('changed')
    }else{
      planControl.value={planId,error:e.message,canReload:true}
    }
  }finally{
    if(alive)busy.value=false
  }
}
async function brief(){await open('');draft.value='生成值班处置单';await send()}
async function runShift(){if(shiftPlan.value){draft.value='确认执行处置单 '+shiftPlan.value.code;await send()}}
onMounted(async()=>{
 try{
   if(props.startBrief&&!isHotline.value){emit('started');await brief();return}
   const savedDraft=storedDraft()
   const seq=selection
   await reloadThreads()
   if(!alive||seq!==selection)return
   const saved=props.initialThread
   const id=saved===''?'':threads.value.find(t=>t.id===saved)?.id||threads.value[0]?.id
   await open(id||'')
   if(alive&&selection===seq+1&&savedDraft?.thread===thread.value){
     attempt=savedDraft.attempt||null
     draft.value=savedDraft.text||''
     if(attempt)failedMessage.value=attempt.text
     saveDraft()
   }
 }catch(e){if(!aborted(e))error.value=e.message;loading.value=false}
})
let wasHidden=false
onDeactivated(()=>{wasHidden=true;closeMenu();picker.value=''})
onActivated(()=>{
 if(!wasHidden)return
 wasHidden=false
 refresh()
})
async function send(text=draft.value.trim()){
 if(!text||busy.value||loading.value||running.value)return
 busy.value=true;error.value='';failedMessage.value='';outgoing.value=text
 const submittedDraft=draft.value.trim()===text
 if(submittedDraft)draft.value=''
 nextTick(()=>{if(feed.value)feed.value.scrollTop=feed.value.scrollHeight})
 const seq=selection
 if(!attempt||attempt.text!==text||attempt.thread_id!==(thread.value||null)){
   const cursor=viewedPage.value
   attempt={thread_id:thread.value||null,text,request_id:crypto.randomUUID(),data_source:props.source}
   if(cursor && history.value.at(-1)?.id===cursor.message)attempt.viewed_result=cursor
 }
 saveDraft()
 try {
   const result=await post('/chat',{...attempt,async_plan:true,history_limit:HISTORY_LIMIT})
   if(seq!==selection)return
   const existingReceipts=new Set(history.value.filter(m=>m.receipt).map(m=>m.receipt.id))
   const businessChanged=result.messages.some(m=>m.receipt&&!existingReceipts.has(m.receipt.id))
   outgoing.value=''
   const existing=threads.value.find(item=>item.id===result.thread_id)
   render(result);attempt=null;saveDraft();if(businessChanged)emit('changed')
   if(!existing)await reloadThreads()
   else {
     const updatedAt=(result.messages||[]).at(-1)?.created_at
     if(updatedAt)threads.value=[{...existing,updated_at:updatedAt},...threads.value.filter(item=>item.id!==existing.id)]
   }
 }catch(e){
   if(!aborted(e)&&seq===selection){
     if(outgoing.value){
       if(submittedDraft && !draft.value)draft.value=text
       else failedMessage.value=text
     }
     outgoing.value=''
     error.value=e.message
   }
 }
 finally{if(alive)busy.value=false}
}
</script>
<template><div class="chat-layout" :class="{'threads-open':showThreads,'managing-threads':managing}">
  <button class="thread-toggle secondary" :aria-expanded="showThreads" aria-controls="conversation-list" @click="showThreads=!showThreads">{{showThreads?'收起会话列表':'会话列表'}}</button>
  <aside id="conversation-list" class="chat-threads">
    <div class="thread-toolbar"><button ref="newButton" class="secondary new-thread" @click="newChat" :disabled="busy"><Plus :size="16" aria-hidden="true"/>新建会话</button>
      <button ref="manageButton" type="button" class="secondary manage-threads" :disabled="busy" :aria-pressed="managing" @click="toggleManage">{{managing?'完成':'管理'}}</button></div>
    <ChatThreadManager v-if="managing" :groups="dayGroups" @deleted="ids=>ids.forEach(forgetThread)" @restore-focus="manageButton?.focus({preventScroll:true})"/>
    <div v-else class="thread-history" @scroll.passive="closeMenu()">
      <section v-for="group in dayGroups" :key="group.date" class="thread-group">
        <h2>{{group.date}}</h2>
        <div v-for="t in group.items" :key="t.id" :data-thread="t.id" class="thread-row" :class="{selected:t.id===thread}"
          @focusout="!$event.currentTarget.contains($event.relatedTarget) && menuId===t.id && closeMenu()" @keydown.esc.stop="closeMenu(true)">
          <button class="thread" :class="{current:t.id===thread}" :aria-current="t.id===thread?'true':undefined" :title="t.title" :disabled="busy" @click="showThreads=false;open(t.id)"><small v-if="t.mixed_sources" class="mixed-source">混合来源</small>{{t.title||'新会话'}}</button>
          <div class="thread-actions"><button class="thread-more" :disabled="busy" :aria-label="'更多会话操作：'+t.title" :aria-expanded="menuId===t.id" :aria-controls="menuId===t.id?'thread-actions-'+t.id:undefined" @click="toggleMenu(t.id,$event)" @keydown.down.prevent="toggleMenu(t.id,$event,true)"><MoreHorizontal :size="17" aria-hidden="true"/></button>
          <div v-if="menuId===t.id" :id="'thread-actions-'+t.id" class="thread-popup" :class="{'opens-above':menuAbove}">
            <button type="button" class="thread-delete" :disabled="busy" aria-haspopup="dialog" @click="askDelete(t,$event)"><Trash2 :size="15" aria-hidden="true"/>删除会话</button>
          </div></div>
        </div>
      </section>
    </div>
  </aside>
  <dialog ref="deleteDialog" class="modal delete-dialog" role="alertdialog" aria-labelledby="delete-title" aria-describedby="delete-subject delete-effect" @cancel.prevent="closeDelete">
    <h2 id="delete-title">删除这段会话？</h2>
    <p id="delete-subject">{{deleteTarget?.title}}</p>
    <p id="delete-effect">删除后无法继续此会话。已办理的业务和回执会保留。</p>
    <p v-if="deleteError" class="error" role="alert">{{deleteError}}</p>
    <footer><button type="button" class="secondary" autofocus :disabled="busy" @click="closeDelete">取消</button>
      <button type="button" class="danger-btn" :disabled="busy" @click="removeThread">{{busy?'正在删除…':'删除会话'}}</button></footer>
  </dialog>
  <section class="chat-main" :class="{'empty-conversation':!loading && !history.length && !outgoing && !failedMessage && !plan && !pending.length}"><header class="panel-header">
    <div class="chat-crumb"><span>协作</span><i>/</i><h1>运维协作助手</h1><small :title="activeTitle">{{activeTitle}}</small></div>
    <div class="chat-access" :class="{switchable:user.public_dispatch}" :title="isHotline?'台南市 1999 公开派工案件':scopeDescription">
      <Database :size="15" aria-hidden="true"/><span class="source-label">数据源</span><strong>{{sourceName}}</strong>
      <template v-if="user.public_dispatch"><ChevronDown :size="15" aria-hidden="true"/>
        <select ref="sourceSelect" aria-label="切换数据源" :value="source" @change="emit('change-source',$event.target.value)">
          <option value="ops">鲜域运维 · 门店工单、设备、巡检、维保</option>
          <option value="tainan_1999">台南市 1999 热线 · 公开派工案件</option>
        </select>
      </template>
    </div>
    <button v-if="canBrief&&!isHotline" class="text-btn" :disabled="busy||loading" @click="brief">生成值班处置单</button>
    <button v-if="thread" class="text-btn" :disabled="busy||loading" @click="refresh(true)">{{isHotline?'刷新会话':'刷新回执'}}</button>
  </header>
  <div class="feed" ref="feed" :aria-live="olderLoading ? 'off' : 'polite'"><div class="reading-column"><p v-if="loading" class="empty">正在读取会话…</p>
  <div v-else-if="!history.length && !outgoing && !failedMessage" class="chat-intro"><span class="intro-icon" aria-hidden="true"><BrainCircuit :size="26"/></span><h3>{{isHotline?'想查哪类热线案件？':'有何日常运维或工单疑问？'}}</h3><p>{{isHotline?'可以问“10 月有多少路灯故障？”，也可以输入公开案号查看承办记录。':'基于片区设备台账、巡检规范与合同约定，快速查询机组参数、报修核价依据或值班作业标准。'}}</p></div>
  <div v-if="historyCursor!==null" class="older-history">
    <button class="secondary" type="button" :disabled="olderLoading||busy||running" @click="loadOlder">{{ olderLoading?'正在加载…':'加载更早消息' }}</button>
    <p v-if="historyError" class="error" role="alert">{{ historyError }}</p>
  </div>
  <div v-for="m in history" :key="m.id" class="bubble" :class="m.role" tabindex="-1"><span>{{m.role==='user'?'你':m.receipt?'业务回执':(isHotline||m.intent==='public_dispatch')?'热线助手':'运维助手'}}</span>
  <div v-if="m.receipt" class="receipt"><b>{{actionNames[m.receipt.action]||'执行回执'}}</b><strong>{{m.receipt.object_id}}</strong><p>{{m.receipt.message}}</p><small>回执 {{m.receipt.id}}</small></div>
  <ChatExecutionPlan v-else-if="m.plan" :plan="m.plan.id===plan?.id ? plan : m.plan" :active="m.plan.id===plan?.id" :busy="busy||loading" :handoff-busy="handoffBusy" :control="m.plan.id===planControl?.planId ? planControl : undefined" @control="controlPlan" @send="send" @view-page="(page,step)=>rememberPage(m,page,step)" @open-detail="item=>emit('open-detail',item)" @open-handoff="item=>emit('open-handoff',item)"/>
  <ChatCostTrace v-else-if="costTraces.get(m.id)" :trace="costTraces.get(m.id)" @open-detail="item=>emit('open-detail',item)"/>
  <p v-else>{{m.intent === 'semantic_read' ? m.text : chatSummary(m.text, m.query_result)}}</p>
  <ChatQueryEvidence v-if="!m.plan && m.query_result" :result="m.query_result" @view-page="page=>rememberPage(m,page)" @open-detail="item=>emit('open-detail',item)"/>
  <details v-if="m.execution" class="turn-evidence" aria-label="本条消息的执行记录">
    <summary>执行记录<span v-if="m.execution.steps?.length">（{{m.execution.steps.length}} 步）</span></summary>
    <ul v-if="evidenceFacts(m).length"><li v-for="fact in evidenceFacts(m)" :key="fact">{{fact}}</li></ul>
    <small v-if="m.execution.legacy">历史记录仅展示当时保存的指标。</small>
    <ol><li v-for="(s,i) in m.execution.steps" :key="i">
      <details><summary>{{s.title}}</summary><div>{{s.detail}}</div><small v-if="s.latency_ms!=null">耗时 {{s.latency_ms}} 毫秒</small></details>
    </li></ol>
  </details>
  </div>
  <ChatExecutionPlan v-if="detachedPlan" :plan="plan" active :busy="busy||loading" :handoff-busy="handoffBusy" :control="planControl" @control="controlPlan" @send="send" @open-detail="item=>emit('open-detail',item)" @open-handoff="item=>emit('open-handoff',item)"/>
  <template v-if="outgoing || failedMessage">
    <div class="bubble user"><span>你</span><p>{{outgoing || failedMessage}}</p></div>
    <div v-if="outgoing" class="bubble assistant"><span>{{isHotline?'热线助手':'运维助手'}}</span><p role="status">正在等待回复<span class="reply-dots" aria-hidden="true"><i></i><i></i><i></i></span></p></div>
    <button v-else class="text-btn" @click="send(failedMessage)">重试这条消息</button>
  </template>
  </div></div>
  <button v-if="shiftPlan" class="primary" :disabled="busy||loading" @click="runShift">确认执行这 {{shiftPlan.count}} 项</button>
  <div class="pending-tasks" v-if="pending.length"><small>待处理</small><span v-for="p in pending" :key="p.id">{{p.target}} · {{p.status==='AWAIT_SELECTION'?'等待选择':'等待更正'}}</span></div>
  <form class="compose-chat" @submit.prevent="send()"><p v-if="error" class="error" role="alert">{{error}}</p><label class="sr" for="msg">消息</label><textarea ref="draftField" id="msg" v-model="draft" :readonly="loading" rows="2" :placeholder="isHotline?'输入行政区、案件事项或公开案号…':'输入您想了解的设备故障、处置流程或合同细则… (Shift + Enter 换行，Enter 发送)'" @keydown.enter="sendKey"></textarea><div class="composer-tools"><template v-if="!isHotline"><button type="button" :disabled="busy||loading" @click="picker='orders'"><Paperclip :size="16"/>添加工单/图片</button><button type="button" :disabled="busy||loading" @click="picker='equipment'"><Tag :size="16"/>关联设备台账</button></template><button class="primary send-arrow" type="submit" :aria-label="busy||running?'正在处理':'发送消息'" :title="busy||running?'正在处理':'发送消息'" :disabled="busy||loading||running||!draft.trim()"><ArrowUp :size="19" aria-hidden="true"/></button></div></form>
  <small class="chat-footnote">{{isHotline?'数据来自台南市 1999 热线公开月档，案件可按原案号核对。':'运维助手答复仅供值班决策参考，请以现场维保规程及审批签字为准'}}</small>
  <ChatReferencePicker v-if="picker" :kind="picker" @insert="insertReference" @close="picker=''"/>
  </section></div></template>

<style scoped>
.reply-dots {display:inline-flex;align-items:center;gap:3px;margin-inline-start:5px;vertical-align:middle}
.reply-dots i {width:4px;height:4px;border-radius:50%;background:var(--green)}
@media (prefers-reduced-motion:no-preference) {
  .reply-dots i {animation:reply-pulse 1.5s ease-in-out infinite}
  .reply-dots i:nth-child(2) {animation-delay:160ms}
  .reply-dots i:nth-child(3) {animation-delay:320ms}
}
@keyframes reply-pulse {0%,65%,100% {opacity:.35} 30% {opacity:1}}
.delete-dialog {width:410px;margin:auto;padding:24px;box-sizing:border-box}
.delete-dialog h2 {margin:0 0 14px;font-size:20px;line-height:1.4}
#delete-subject {font-weight:600;overflow-wrap:anywhere}
#delete-effect {margin:8px 0;color:var(--muted);font-size:14px;line-height:1.65}
.delete-dialog footer {display:flex;justify-content:flex-end;gap:10px;margin-top:24px}
.chat-layout {grid-template-columns:clamp(212px,18vw,270px) minmax(0,1fr)}
.chat-threads {display:flex;flex-direction:column;overflow:hidden;padding:16px 10px 0}
.new-thread {display:flex;align-items:center;justify-content:center;gap:8px;margin-bottom:14px;min-height:38px}
.thread-history {min-height:0;overflow:auto;scrollbar-width:thin;padding:0 4px 24px}
.thread-toolbar {display:flex;flex:none;gap:8px;margin-bottom:8px}
.thread-toolbar .new-thread {flex:1;min-width:0;margin:0;padding-inline:6px}
.thread-toolbar .manage-threads {padding-inline:12px;color:var(--forest)}
.manage-threads[aria-pressed=true] {background:#dce8df}
.thread-group h2 {margin:16px 8px 8px;font-size:12px;font-weight:500;color:var(--muted);font-variant-numeric:tabular-nums}
.thread-row {display:grid;grid-template-columns:minmax(0,1fr) 32px;align-items:center;border-radius:5px;margin-block:4px}
.thread-row:hover {background:#e7eee8}
.thread-row.selected {background:#dce8df}
.thread-row .thread {display:block;background:transparent;text-align:start;min-width:0;margin:0;padding:12px 8px;white-space:nowrap;text-overflow:ellipsis;overflow:hidden;font-weight:400;font-size:14px}
.thread-row.selected .thread {font-weight:600}
.thread-actions {position:relative}
.thread-more {display:grid;place-items:center;width:32px;height:32px;color:var(--muted);border-radius:5px}
.thread-more:hover,.thread-more[aria-expanded=true] {background:#dde8e1;color:var(--forest)}
.thread-popup {position:absolute;z-index:2;inset-inline-end:0;top:calc(100% + 2px);width:max-content;padding:4px;background:white;border:1px solid #d3ded6;border-radius:7px;box-shadow:0 3px 12px #193c2818}
.thread-popup.opens-above {top:auto;bottom:calc(100% + 2px)}
.thread-delete {display:flex;align-items:center;gap:8px;min-height:34px;padding:6px 12px;border-radius:4px;color:#923b30;font-size:13px;white-space:nowrap}
.thread-delete:hover,.thread-delete:focus-visible {background:#f9eeeb}
.feed {padding:24px clamp(16px,3vw,48px);scrollbar-gutter:stable both-edges}
.reading-column {max-width:800px;margin-inline:auto}
.older-history {display:grid;justify-items:center;gap:4px;margin-block:0 20px}
.older-history button {min-height:44px;padding-inline:14px}
.older-history button:focus-visible,.bubble:focus-visible {outline:2px solid var(--green);outline-offset:3px}
.feed {overflow-anchor:none}
.bubble {max-width:100%;margin-bottom:26px}
.bubble.user {max-width:85%}
.bubble > span {font-size:12px}
.bubble.user > p {margin-top:4px}
.chat-intro {padding:0;gap:12px;justify-items:center;text-align:center}
.chat-intro h3 {font-size:clamp(22px,2vw,30px);line-height:1.4}
.chat-intro p {font-size:14px;line-height:1.65}
.empty-conversation .feed {flex:1 1 0;display:flex;align-items:flex-end;justify-content:center}
.empty-conversation::after {content:'';flex:1 1 0;min-height:12px}
.empty-conversation .reading-column {margin:0}
.compose-chat {width:calc(100% - 48px);max-width:800px;margin:0 auto 20px;padding:10px;align-items:end;border:1px solid var(--line);border-radius:8px;background:var(--paper);box-sizing:border-box}
.compose-chat:focus-within {border-color:var(--green)}
.compose-chat textarea {border:0;background:transparent;min-width:0;box-shadow:none;padding:8px}
.compose-chat .primary {display:inline-flex;align-items:center;gap:7px}
.turn-evidence {margin:12px 0 0;padding-top:8px;border-top:1px solid var(--line);font-size:13px;line-height:1.65;color:var(--muted);overflow-wrap:anywhere}
.turn-evidence summary {cursor:pointer;width:fit-content;padding-block:4px}
.turn-evidence ol,.turn-evidence ul {padding-left:24px}
.turn-evidence li div {margin:2px 0 0}
.turn-evidence li details {padding-bottom:4px}
.intro-icon {display:grid;place-items:center;width:44px;height:44px;margin-bottom:4px;border:1px solid var(--line);border-radius:10px;background:#edf3ef}
.thread-more {opacity:0}
.thread-row:hover .thread-more,.thread-row:focus-within .thread-more,.thread-row.selected .thread-more,.thread-more[aria-expanded=true] {opacity:1}
@media(hover:none){.thread-more {opacity:1}}
.compose-chat:has(textarea:focus-visible) {outline:2px solid var(--green);outline-offset:2px}
.compose-chat textarea:focus-visible {outline:none}
.chat-layout .bubble.user > p {color:white;background:var(--green);padding:10px 14px}
@media(max-width:760px){
 .chat-layout.threads-open .chat-threads {max-height:36vh;flex-direction:column;padding:8px}
 .chat-layout.threads-open.managing-threads .chat-threads {flex:1;min-height:0;max-height:none}
 .chat-layout.threads-open.managing-threads .chat-main {display:none}
 .new-thread {margin:0;min-height:32px}
 .feed {padding:12px}
 .compose-chat {width:calc(100% - 20px);margin-bottom:10px}
}
.chat-layout {grid-template-columns:clamp(215px,24%,320px) minmax(0,1fr);background:white}
.chat-main {background:white}
.chat-main .panel-header {display:flex;align-items:center;gap:9px;padding:12px 22px;min-height:51px;flex:none}
.chat-crumb,.chat-access {display:flex;align-items:center;gap:9px;min-width:0}
.chat-crumb {color:#53695f;white-space:nowrap;font-size:13px}
.chat-crumb i {font-style:normal;color:#bdcbc3}.chat-main .chat-crumb h1 {font:650 14px/1.45 "Microsoft YaHei",sans-serif;margin:0;color:#22342c}
.chat-crumb small {max-width:13em;overflow:hidden;text-overflow:ellipsis;padding:3px 9px;border:1px solid #c5e5d9;border-radius:20px;color:#215449;background:#e4f4ee}
.chat-crumb small::before {content:'';display:inline-block;width:6px;height:6px;margin-right:6px;background:#2d6655;border-radius:50%;vertical-align:middle}
.chat-access {position:relative;flex:none;margin-left:auto;padding:6px 9px;min-height:34px;box-sizing:border-box;gap:6px;white-space:nowrap;font-size:12px;color:#425e51}
.chat-access strong {font-weight:600;color:#17493c}
.chat-access.switchable {border:1px solid var(--line);border-radius:6px;background:white}
.chat-access.switchable:hover {background:#edf4ef;border-color:#a9c5b5}
.chat-access:has(select:focus-visible) {outline:2px solid var(--green);outline-offset:2px}
.chat-access select {position:absolute;inset:0;width:100%;height:100%;margin:0;opacity:0;cursor:pointer}
.mixed-source {display:inline-block;font-size:11px;margin-inline-end:5px;color:#53695f;font-weight:400}
.chat-access svg {flex:none}.chat-main .panel-header .text-btn {font-size:12px;white-space:nowrap}
.chat-threads {padding:16px 14px 0}.chat-threads .new-thread {border:1px solid #bfcfc4;background:white;color:#16493e;box-shadow:0 1px 2px #193c2812}
.thread-row .thread {padding:10px 4px;line-height:1.55}
.empty-conversation::after {display:none}
.empty-conversation .feed {padding-bottom:clamp(22px,4.5vh,40px)}
.chat-intro {gap:10px}.intro-icon {position:relative;background:#eaf0eb;color:#124a40;width:50px;height:50px;margin-bottom:8px}
.intro-icon::after {content:'';position:absolute;top:-4px;right:-5px;width:11px;height:11px;background:#24594a;border:2px solid white;border-radius:50%}
.chat-intro h3 {font-size:clamp(22px,2.1vw,29px);color:#073f35}
.chat-intro p {font-size:15px;max-width:35em;line-height:1.75;color:#4b695c}
.chat-main .compose-chat {display:flex;flex-direction:column;align-items:stretch;gap:4px;width:min(71%,780px);margin:0 auto;padding:12px 15px 10px;border-color:#c4d1c9;background:white;box-shadow:0 1px 2px #17392716}
.compose-chat textarea {width:100%;box-sizing:border-box;height:49px;min-height:38px;padding:5px 0;line-height:1.65}
.empty-conversation .compose-chat textarea {height:clamp(52px,7.5vh,82px)}
.composer-tools {display:flex;align-items:center;gap:14px;border-top:1px solid #e0e7e2;padding-top:9px}
.composer-tools button {display:inline-flex;align-items:center;gap:6px;color:#43594c;font-size:12px;padding:4px;min-height:32px}
.composer-tools .send-arrow {margin-left:auto;justify-content:center;width:34px;background:#235348;color:white}
.send-arrow:disabled {background:#305f54;opacity:.86}
.chat-footnote {display:block;flex:none;text-align:center;color:#647469;font-size:11px;line-height:1.5;padding:9px 16px 12px}
.empty-conversation .chat-footnote {padding-bottom:clamp(16px,5.5vh,55px)}
@media(max-width:1120px){.chat-crumb small {max-width:9em}.chat-main .panel-header {flex-wrap:wrap}}
@media(max-width:760px){.chat-layout {grid-template-columns:1fr}.chat-main .compose-chat {width:calc(100% - 20px)}.chat-main .panel-header {gap:4px 8px;padding:5px 12px}.chat-crumb small,.source-label {display:none}.chat-access {min-height:44px}.chat-footnote {padding-inline:6px}}
@media(max-width:420px){.chat-crumb>span,.chat-crumb>i {display:none}}
@media(pointer:coarse){.chat-access.switchable {min-height:46px}}
</style>
