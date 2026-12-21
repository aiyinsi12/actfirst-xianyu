<script setup>
import { computed,defineAsyncComponent,nextTick,onMounted,onBeforeUnmount,reactive,ref,watch } from 'vue'
import {api,post,aborted,list,enc,syncIdentity} from './api'
import {roles,label,inspectionLabel,time,statusClass,orderOverdue} from './format'
import { LayoutDashboard, CalendarClock, ClipboardList, ListChecks, Refrigerator, Wrench,
  ChartNoAxesColumnIncreasing, Files, ReceiptText, MessagesSquare, UsersRound,
  ChevronLeft, ChevronRight, RefreshCw, Plus, ArrowUpRight, LogOut, Menu, Leaf, FileText, Search, Landmark } from 'lucide-vue-next'
import ChatPanel from './ChatPanel.vue'
import LedgerTable from './LedgerTable.vue'
import DetailPanel from './DetailPanel.vue'
import ActionDialog from './ActionDialog.vue'
import PublicDataSources from './PublicDataSources.vue'
const DispatchCenter=defineAsyncComponent(()=>import('./DispatchCenter.vue'))
const MaintenanceCenter=defineAsyncComponent(()=>import('./MaintenanceCenter.vue'))
const AnalyticsCenter=defineAsyncComponent(()=>import('./AnalyticsCenter.vue'))

const props=defineProps({user:{type:Object,required:true}}), emit=defineEmits(['logout'])
const savedChat=window.history.state?.opsChat
const ownChat=savedChat?.user===props.user.id && savedChat.version===props.user.version
const chatSource=ref(ownChat && props.user.public_dispatch && savedChat.source==='tainan_1999'?'tainan_1999':'ops')
const sourceThreads=reactive(ownChat?{...savedChat.threads}:{})
const legacyThread=ownChat && !savedChat.source && savedChat.open ? savedChat.thread : null
const restoringLegacy=ref(Boolean(legacyThread))
const selectedThread=computed(()=>sourceThreads[chatSource.value]??null)
const page=ref(ownChat && savedChat.open?'chat':'home'),menu=ref(false),search=ref(''),stateFilter=ref(''),storeFilter=ref(''),busy=ref(false),error=ref(''),notice=ref('')
const dashboard=ref({}),data=reactive({orders:[],inspections:[],finance:[],contracts:[],equipment:[],stores:[],accounts:[],technicians:[]})
const detail=ref(null),detailLoading=ref(false),action=ref(null),adminMode=ref(''),adminValue=ref(''),adminBusy=ref(false),adminError=ref(''),adminDialog=ref(null)
const handoffBusy=ref(false)
let seq=0,detailSeq=0,live=true
const sections = [
  ['home', '总览', LayoutDashboard], ['dispatch', '值班调度', CalendarClock],
  ['orders', '报修工单', ClipboardList], ['inspections', '巡检整改', ListChecks],
  ['equipment', '设备台账', Refrigerator], ['maintenance', '预防性维保', Wrench],
  ['analytics', '区域经营分析', ChartNoAxesColumnIncreasing], ['contracts', '服务合同', Files],
  ['finance', '费用结算', ReceiptText], ['chat', '协作助手', MessagesSquare],
  ['public_cases', '公开派工', Landmark],
  ['accounts', '账号权限', UsersRound],
]
const sectionRoles={
 accounts:['admin'],public_cases:['admin'],analytics:['regional','finance','admin'],
 maintenance:['regional','dispatcher','manager','clerk','technician','finance','admin'],
 dispatch:['regional','dispatcher','manager','clerk','technician','vendor']
}
const visibleSections=computed(()=>sections.filter(([id])=>
 (id!=='public_cases'||props.user.public_dispatch===true)&&(!sectionRoles[id]||sectionRoles[id].includes(props.user.role))))
const navigationGroups = computed(() => [
  {label:'日常作业', ids:['home','dispatch','orders','inspections','maintenance']},
  {label:'资产与经营', ids:['equipment','contracts','finance','analytics','public_cases']},
  {label:'协作', ids:['chat','accounts']}
].map(group => ({
  label:group.label,
  items:group.ids.map(id => visibleSections.value.find(section => section[0] === id)).filter(Boolean)
})).filter(group => group.items.length))
const title=computed(()=>visibleSections.value.find(([id])=>id===page.value)?.[1])
const avatar=computed(()=>props.user.name?.slice(-1)||'值')
const scope=computed(()=>[props.user.region_id, props.user.store_id,props.user.vendor_id].filter(Boolean).join(' / ')||'授权业务范围')
const routes={orders:'/work-orders',inspections:'/inspections',equipment:'/equipment',finance:'/cost-items',contracts:'/contracts',stores:'/stores',accounts:'/admin/accounts',technicians:'/technicians',sop:'/sop',public_cases:'/public-dispatch/cases'}
const cols={
 public_cases:[['case_no','案件编号'],['district','行政区'],['reported_date','建议日期'],['dispatch_count','派工明细数'],['closed_count','已填除管日期数']],
 orders:[['title','报修事项'],['id','工单号'],['store_id','门店'],['priority','优先级'],['status','履约状态'],['due_at','截止时间']],
 inspections:[['title','巡检任务'],['store_name','门店'],['due_at','应检时间'],['status','状态']],
 equipment:[['name','设备名称'],['id','资产编号'],['store_id','所属门店'],['category','类别']],
 contracts:[['name','服务合同'],['id','合同编号'],['vendor_id','服务商'],['ceiling','授权总额'],['reserved_amount','已预占'],['spent_amount','已用额度']],
 finance:[['id','费用项'],['order_id','工单'],['round_no','维修轮次'],['amount','金额'],['status','状态']],
 accounts:[['name','姓名'],['id','登录账号'],['role','角色'],['region_id','区域'],['store_id','门店'],['vendor_id','服务商']]
}
const scopeName=id=>data.stores.find(s=>s.id===id)?.name||id
const canReport=computed(()=>['clerk','manager','dispatcher','regional','technician'].includes(props.user.role))
const canPublish=computed(()=>props.user.role==='regional')
const canBrief=computed(()=>['clerk','manager','dispatcher','regional'].includes(props.user.role))
const startBrief=ref(false)
const listPage=ref(1),queueFilter=ref(''),total=ref(0),pageRows=ref([]),states=ref([])
const listSize=ref(8)
const publicDistrict=ref(''),publicCategory=ref(''),publicPeriod=ref('')
const publicOptions=ref({districts:[],categories:[],coverage:[]})
const publicPeriods=computed(()=>[...new Set(publicOptions.value.coverage.map(s=>s.period).filter(Boolean))].sort().reverse())
const ledgerPanel=ref(null),inspectionClock=ref('')
const storeScope=computed(()=>{
 const regions=[...new Set(data.stores.map(s=>s.region_name).filter(Boolean))]
 return data.stores.length ? (regions.length===1?regions[0]:'授权片区')+' · '+data.stores.length+' 家门店' : scope.value
})
const inspectionPages=computed(()=>{
 const last=pageCount.value, current=listPage.value
 const numbers=[...new Set([1,2,...[current-1,current,current+1].filter(n=>n>0&&n<=last),last-1,last])].filter(n=>n>0&&n<=last).sort((a,b)=>a-b)
 return numbers.flatMap((n,i)=>i && n-numbers[i-1]>1?['gap'+n,n]:[n])
})
const pageCount=computed(()=>Math.max(1,Math.ceil(total.value/listSize.value)))
const homeOrders = computed(() => (dashboard.value.order_queue || []).map(order => ({
  ...order,
  overdue: orderOverdue(order, dashboard.value.now),
})))
const inspectionQueue=computed(()=>dashboard.value.inspection_queue||[])
const childPanel=ref(null)
const detailStack=[]
function metricQueue(m){navigate(m.target);queueFilter.value=m.key}
const metrics=computed(()=>[
 {key:'open_orders',name:'进行中工单',target:'orders',mark:'工单'},
 {key:'overdue',name:'已超时工单',target:'orders',mark:'时限'},
 {key:'inspections_due',name:'待执行巡检',target:'inspections',mark:'巡检'},
 {key:'awaiting_approval',name:'待审批报价',target:'orders',mark:'报价'}
])
const matchStore=computed(()=>['orders','inspections','equipment'].includes(page.value))
function saveChatLocation(){
 window.history.replaceState({...window.history.state,opsChat:{user:props.user.id,version:props.user.version,
   open:page.value==='chat',source:chatSource.value,thread:selectedThread.value,threads:{...sourceThreads}}},'')
}
function rememberChat(id,source){
 sourceThreads[source]=id
 saveChatLocation()
}
async function changeChatSource(source){
 if(source===chatSource.value || (source==='tainan_1999'&&!props.user.public_dispatch))return
 chatSource.value=source
 saveChatLocation()
 await nextTick()
 childPanel.value?.focusSource?.()
}
async function restoreLegacyChat(){
 if(!legacyThread)return
 try{
   const history=await api('/chat/threads/'+enc(legacyThread)+'?limit=1')
   if(!live||page.value!=='chat')return
   const source=history.data_source==='tainan_1999' && props.user.public_dispatch?'tainan_1999':'ops'
   chatSource.value=source
   rememberChat(legacyThread,source)
 }catch(e){if(live&&!aborted(e)&&e.status!==403&&e.status!==404)error.value=e.message}
 finally{if(live)restoringLegacy.value=false}
}
function navigate(id){queueFilter.value='';page.value=id;saveChatLocation();menu.value=false;search.value='';storeFilter.value='';stateFilter.value='';publicDistrict.value='';publicCategory.value='';publicPeriod.value='';detail.value=null;detailSeq++;notice.value=''}
function openAdvisoryChat(id){startBrief.value=false;chatSource.value='ops';sourceThreads.ops=id;navigate('chat')}
function openShiftChat(){startBrief.value=true;chatSource.value='ops';navigate('chat')}
async function loadOptions(keys){
 const values=await Promise.all(keys.map(k=>api(routes[k])))
 if(live)keys.forEach((k,i)=>data[k]=list(values[i]))
}
async function startAction(op,r={}){
 const lookup={report:['equipment'],publish_template:['equipment'],dispatch:['technicians','contracts'],request_quote:['contracts'],access_change:['stores']}
 const selected=page.value
 try{await loadOptions(lookup[op]||[]);if(live&&selected===page.value)action.value={op,record:r}}
 catch(e){if(!aborted(e))error.value=e.message}
}
async function openHandoff({planId, stepId}){
 if(handoffBusy.value||action.value)return
 const thread=selectedThread.value
 handoffBusy.value=true;error.value=''
 try{
   const form=await api('/field-handoff/'+enc(planId)+'/'+enc(stepId))
   if(!live||page.value!=='chat'||selectedThread.value!==thread)return
   if(form.action==='open_detail')await openDetail(form.kind,form)
   else action.value={op:form.action,record:form.record,initial:form.initial,handoffKind:form.kind}
 }catch(e){if(!aborted(e)&&live&&page.value==='chat'&&selectedThread.value===thread)error.value=e.message}
 finally{handoffBusy.value=false}
}
function beginAdmin(mode){adminMode.value=mode;adminValue.value=mode==='clock'?'2':'';adminError.value='';adminDialog.value.showModal()}
function closeAdmin(){if(!adminBusy.value){adminDialog.value?.close();adminMode.value=''}}
async function applyAdmin(){
 adminBusy.value=true;adminError.value=''
 try{
   if(adminMode.value==='reset'){
     await post('/demo/reset',{confirm:adminValue.value})
     emit('logout');return
   }
   await post('/demo/advance',{hours:Number(adminValue.value)})
   adminDialog.value?.close();adminMode.value='';await refresh()
   notice.value='演示时钟已推进。'
 }catch(e){if(!aborted(e))adminError.value=e.message}finally{adminBusy.value=false}
}
async function refresh(manual=false){
 const round=++seq,current=page.value;busy.value=true;error.value=''
 try{
   if(!await syncIdentity()||!live||round!==seq)return
   if(current==='home'){
     const result=await api('/dashboard')
     if(live&&round===seq)dashboard.value=result
   }else if(cols[current]){
     const params=new URLSearchParams({page:listPage.value,size:listSize.value,q:search.value,store:storeFilter.value,status:stateFilter.value,queue:queueFilter.value})
     if(current==='public_cases'){
       params.set('district',publicDistrict.value);params.set('category',publicCategory.value);params.set('period',publicPeriod.value)
     }
     const [result,shops]=await Promise.all([api('/workbench/lists/'+current+'?'+params),matchStore.value&&!data.stores.length?api('/stores'):null])
     if(!live||round!==seq)return
     if(shops)data.stores=list(shops)
     if(current==='inspections')inspectionClock.value=result.now
     if(current==='public_cases')publicOptions.value={districts:result.districts,categories:result.categories,coverage:result.coverage}
     pageRows.value=result.items;total.value=result.total;states.value=result.inspection_states||result.states;listPage.value=result.page
   }else if(current==='chat'&&!data.stores.length){
     const shops=await api('/stores');if(live&&round===seq)data.stores=list(shops)
   }else if(manual&&current!=='chat'){await childPanel.value?.refresh?.()}
 }catch(e){if(!aborted(e)&&round===seq){error.value=e.message;pageRows.value=[];total.value=0}}
 finally{if(live&&round===seq)busy.value=false}
}
let timer
const listFilters=[page,search,stateFilter,storeFilter,queueFilter,listSize,publicDistrict,publicCategory,publicPeriod]
watch(listFilters,()=>{listPage.value=1})
watch([...listFilters,listPage],(current,old)=>{
  clearTimeout(timer);seq++
  ledgerPanel.value?.querySelector('.table-scroll')?.scrollTo({top:0})
  if(current[0]!==old[0]){pageRows.value=[];total.value=0;states.value=[];detailStack.length=0}
  timer=setTimeout(refresh,current[1]!==old[1]&&current[0]===old[0]?140:0)
})
async function openDetail(kind,row){
 const turn=++detailSeq
 const load=['orders','inspections','trace','equipment','stores','finance','maintenance','contracts','sop','public_cases'].includes(kind)
 detailLoading.value=load
 error.value=''
 const record=load?{}:kind==='accounts'?{...row,allowed_actions:['access_change']}:row
 detail.value={kind,record}
 if(!load)return
 try{
  let result
  const base=kind==='maintenance'?'/maintenance/tasks':routes[kind]
  const url=kind==='trace'?'/cost-items/'+enc(row.id)+'/trace':base+'/'+enc(row.id)
  result=await api(url)
  if(kind==='orders' && !result.store_name && row.store_name)result={...result,store_name:row.store_name}
  if(kind==='equipment'&&canReport.value)result={...result,allowed_actions:['report']}
  if(live && turn===detailSeq)detail.value={kind,record:result}
 }catch(e){if(!aborted(e)&&turn===detailSeq){error.value=e.message;detail.value=null}}finally{if(turn===detailSeq)detailLoading.value=false}
}
function drillDetail(kind,row){if(detail.value)detailStack.push({kind:detail.value.kind,id:detail.value.record.id});openDetail(kind,row)}
function closeDetail(){detailSeq++;detail.value=null;detailLoading.value=false;detailStack.length=0}
function backDetail(){const back=detailStack.pop();if(back)openDetail(back.kind,back)}
async function saved(receipt){
 const work=action.value
 action.value=null;notice.value=[receipt.message,receipt.id?'回执 '+receipt.id:''].filter(Boolean).join(' · ')
 const old=detail.value
 if(page.value==='chat'&&['inspect','recheck','submit_maintenance','repair_maintenance'].includes(work?.op)){
   await childPanel.value?.refresh()
 }
 if(page.value==='maintenance'&&['submit_maintenance','repair_maintenance'].includes(work?.op)){
   await childPanel.value?.showHistory()
 }
 await refresh(true)
 if(live&&page.value==='chat'&&work?.handoffKind){
   await openDetail(work.handoffKind,work.record)
   return
 }
 if(!live||!old||detail.value!==old)return
 const row=data[old.kind]?.find(x=>x.id===old.record.id)||old.record
 if(old.kind==='accounts')closeDetail();else await openDetail(old.kind,row)
}
async function onFocus(){
 try {await syncIdentity()} catch(e){if(live&&!aborted(e))error.value=e.message}
}
onMounted(()=>{window.addEventListener('focus',onFocus);restoreLegacyChat();refresh()})
onBeforeUnmount(()=>{clearTimeout(timer);window.removeEventListener('focus',onFocus);live=false;seq++;detailSeq++})
</script>
<template><div class="shell" :class="{'chat-page':page==='chat'}">
  <aside id="module-rail" class="module-rail" :class="{expanded:menu}">
    <div class="rail-brand"><Leaf :size="24" aria-hidden="true"/><div><b>鲜域运维</b><small>门店值班系统</small></div></div>
    <nav aria-label="工作台导航"><div v-for="group in navigationGroups" :key="group.label" class="nav-group">
      <div v-if="group.label" class="nav-title">{{group.label}}</div>
      <button v-for="[id,name,icon] in group.items" :key="id" :aria-current="page===id?'page':undefined" @click="navigate(id)"><component :is="icon" :size="17" :stroke-width="1.65" aria-hidden="true"/>{{name}}</button>
    </div></nav>
    <footer><span class="rail-avatar">{{avatar}}</span><div><b>{{user.name||user.id}}</b><small>{{roles[user.role]}}</small></div><button class="rail-logout" aria-label="切换账号" title="切换账号" @click="emit('logout')"><LogOut :size="17"/></button></footer>
  </aside>
  <button v-if="menu" class="rail-veil" aria-label="关闭模块导航" @click="menu=false"></button>
  <main class="workspace"><button class="rail-menu" aria-label="打开导航" :aria-expanded="menu" aria-controls="module-rail" @click="menu=!menu"><Menu :size="18"/>模块导航</button>
  <section class="canvas" :class="{'home-canvas':page==='home','list-canvas':!!cols[page],'inspection-page':page==='inspections'}"><header v-if="page!=='chat'" class="page-heading"><div class="page-title"><h1>{{page==='home'?'门店值班台':title}}</h1>
      <span class="page-context">{{page==='public_cases'?'台南市 1999 市民服务热线':page==='inspections'?'生鲜冷链与安全设施台账':scope}}<template v-if="page==='orders'"> · {{total}} 笔工单</template><template v-if="page==='home'"> · {{time(dashboard.now)}}</template></span><small v-if="page==='orders'" class="list-subtitle">按门店和履约状态查看报修记录</small></div>
    <button v-if="page==='home'" class="scope-panel scope-link" @click="navigate('equipment')">资产范围：{{dashboard.stores??'—'}} 家门店 · {{dashboard.equipment??'—'}} 台设备</button>
    <span v-if="page==='inspections'" class="inspection-scope">{{storeScope}}</span>
    <nav v-if="page==='orders'" class="queue-tabs" aria-label="工单范围"><button :aria-pressed="!queueFilter" @click="queueFilter=''">全部工单</button>
      <button v-for="m in metrics.filter(m=>m.target==='orders')" :key="m.key" :aria-pressed="queueFilter===m.key" @click="queueFilter=m.key">{{m.name}}</button></nav>
    <button v-if="['dispatch','analytics','maintenance'].includes(page)" class="secondary" :disabled="busy" @click="refresh(true)">刷新</button></header>
  <p v-if="error" class="error" role="alert">{{error}}</p><p v-if="notice" class="notice" role="status">{{notice}} <button class="dismiss" @click="notice=''" aria-label="关闭提示">×</button></p>
  <template v-if="page==='home'"><div class="duty-layout"><section class="panel duty-queue"><header class="panel-header"><div><h2>工单队列</h2><small>进行中 {{dashboard.open_orders??'—'}} · 已超时 {{dashboard.overdue??'—'}}</small></div><div class="local-tools"><button class="refresh-control" title="刷新工单" aria-label="刷新" :disabled="busy" @click="refresh(true)"><RefreshCw :size="14"/>刷新</button><button v-if="canReport" class="primary" @click="startAction('report')"><Plus :size="15"/>新建报修</button></div></header>
    <div class="queue-columns" aria-hidden="true"><span>报修事项与设备点位</span><span>工单号</span><span>截止时间</span><span>处置状态</span></div><ul v-if="homeOrders.length" class="duty-records">
      <li v-for="order in homeOrders" :key="order.id">
        <button class="duty-record" @click="openDetail('orders',order)">
          <span class="record-subject"><strong>{{order.title}} <i v-if="order.priority==='urgent'" class="urgency-dot" aria-label="紧急"></i></strong><small>{{order.store_name||scopeName(order.store_id)}} · {{order.equipment_id}}</small></span>
          <span class="record-code">{{order.id}}</span>
          <span class="record-due" :class="{late:order.overdue}">{{time(order.due_at)}}<small>{{order.overdue?'已超时':label(order.priority)}}</small></span>
          <span class="record-state"><span class="pill" :class="[statusClass(order.status),{warning:order.overdue && order.priority==='urgent' && order.status!=='sourcing'}]">{{label(order.status)}}</span></span>
        </button>
      </li>
    </ul><p v-else class="empty">{{busy?'正在读取工单…':'当前没有待处理工单。'}}</p><footer class="queue-foot"><button class="text-btn" @click="navigate('orders')">全部工单 <ArrowUpRight :size="14"/></button></footer></section>
    <div class="home-bottom"><section class="shift-note"><h2>当班摘要</h2><div class="metric-grid">
        <button v-for="m in [metrics[0],metrics[1],metrics[3],metrics[2]]" :key="m.key" :class="'metric-'+m.key" @click="metricQueue(m)">
          <span>{{m.name}}</span><strong>{{dashboard[m.key]??'—'}}</strong>
        </button></div><button v-if="canBrief" class="brief-link" @click="openShiftChat"><FileText :size="14"/>生成值班处置单</button></section>
      <section class="panel inspection-note"><header class="panel-header"><h2>待办巡检 <small>（{{inspectionQueue.length}} 项）</small></h2><button class="text-btn" @click="navigate('inspections')">全部巡检 →</button></header>
      <button v-for="r in inspectionQueue" :key="r.id" class="task-row" @click="openDetail('inspections',r)"><span><b>{{r.title||r.template_name||r.id}}</b><small>{{r.store_name||scopeName(r.store_id)}} · {{r.equipment_id}}</small></span><small>{{label(r.status)}}</small></button><p v-if="!inspectionQueue.length" class="empty">当前没有待执行巡检。</p></section>
</div></div>
  </template>
  <DispatchCenter v-else-if="page==='dispatch'" ref="childPanel" :user="user" @open-detail="openDetail" @open-chat="openAdvisoryChat"/>
  <MaintenanceCenter v-else-if="page==='maintenance'" :user="user" ref="childPanel" @open-detail="item=>openDetail(item.kind,item)" @action="startAction"/>
  <AnalyticsCenter v-else-if="page==='analytics'" ref="childPanel" @open-detail="openDetail"/>
  <template v-else-if="page==='chat'"><p v-if="restoringLegacy" role="status" class="empty">正在读取会话…</p>
    <KeepAlive v-else><ChatPanel :key="chatSource" ref="childPanel" :source="chatSource" :user="user"
      :scope-description="storeScope" :business-time="dashboard.now" :can-brief="canBrief" :start-brief="startBrief" :initial-thread="selectedThread"
      :handoff-busy="handoffBusy" @change-source="changeChatSource" @select-thread="rememberChat" @open-detail="item=>openDetail(item.kind,item)"
      @open-handoff="openHandoff" @started="startBrief=false" @changed="refresh"/></KeepAlive>
  </template>
  <template v-else><section ref="ledgerPanel" class="panel ledger-panel" :class="{'inspection-ledger':page==='inspections','public-ledger':page==='public_cases'}"><header class="filterbar"><label class="search-box"><Search :size="16" aria-hidden="true"/><input v-model="search" :aria-label="page==='public_cases'?'搜索公开案件':'搜索列表'" :placeholder="page==='public_cases'?'搜索案件编号或事项…':page==='inspections'?'搜索任务名称、编号或巡检项…':'搜索名称、编号或门店'"></label>
    <template v-if="page==='public_cases'">
      <select v-model="publicPeriod" aria-label="筛选月份"><option value="">全部月份</option><option v-for="month in publicPeriods" :key="month" :value="month">{{month}}</option></select>
      <select v-model="publicDistrict" aria-label="筛选行政区"><option value="">全部行政区</option><option v-for="d in publicOptions.districts" :key="d" :value="d">{{d}}</option></select>
      <select v-model="publicCategory" aria-label="筛选案件类别"><option value="">全部类别</option><option v-for="c in publicOptions.categories" :key="c" :value="c">{{c}}</option></select>
    </template>
    <select v-if="matchStore" v-model="storeFilter" aria-label="筛选门店"><option value="">{{page==='inspections'?'门店: 全部门店 ('+data.stores.length+')':'全部门店'}}</option><option v-for="s in data.stores" :key="s.id" :value="s.id">{{s.name||s.id}}</option></select>
    <select v-if="states.length || stateFilter || page==='inspections'" v-model="stateFilter" aria-label="筛选状态"><option value="">{{page==='inspections'?'状态: 全部状态':'全部状态'}}</option><option v-for="s in stateFilter && !states.includes(stateFilter)?[stateFilter,...states]:states" :key="s" :value="s">{{page==='inspections'?inspectionLabel(s):label(s)}}</option></select><button v-if="queueFilter" class="chip-clear" @click="queueFilter=''">{{metrics.find(m=>m.key===queueFilter)?.name}} ×</button><div class="local-tools"><button class="refresh-control" title="刷新列表" aria-label="刷新列表" :disabled="busy" @click="refresh(true)"><RefreshCw :size="14"/>刷新</button>
    <button v-if="['orders','equipment'].includes(page)&&canReport" class="primary" @click="startAction('report')"><Plus :size="15"/>新建报修</button><button v-if="page==='inspections'&&canPublish" class="primary" @click="startAction('publish_template')"><Plus :size="15"/>发布巡检模板</button></div></header>
    <LedgerTable role="region" :aria-label="title+'记录'" tabindex="0" :aria-busy="busy" :empty="busy?'正在读取记录…':page==='public_cases'?'未找到符合条件的公开案件。':'当前范围内没有记录。'" :show-action="page==='orders'" :order-list="page==='orders'" :inspection-list="page==='inspections'" :business-time="page==='inspections'?inspectionClock:dashboard.now" :rows="pageRows" :columns="cols[page]||[]" clickable @select="openDetail(page,$event)"/>
    <footer v-if="page==='inspections'" class="pager inspection-pager"><div>共 {{total}} 笔巡检任务 · <select v-model.number="listSize" aria-label="每页条数"><option v-for="size in [8,16,32]" :key="size" :value="size">每页 {{size}} 笔</option></select></div>
      <nav aria-label="巡检任务分页"><button aria-label="上一页" :disabled="listPage<=1" @click="listPage--"><ChevronLeft :size="15"/></button><template v-for="n in inspectionPages" :key="n"><button v-if="typeof n==='number'" :aria-label="'第 '+n+' 页'" :aria-current="n===listPage?'page':undefined" @click="listPage=n">{{n}}</button><span v-else aria-hidden="true">…</span></template><button aria-label="下一页" :disabled="listPage>=pageCount" @click="listPage++"><ChevronRight :size="15"/></button></nav>
    </footer><footer v-else class="pager"><small>共 {{total}} {{page==='public_cases'?'个案件':'条'}}</small>
      <select v-model.number="listSize" aria-label="每页条数"><option v-for="size in [8,16,32]" :key="size" :value="size">每页 {{size}} 条</option></select>
      <span aria-live="polite">第 {{listPage}} / {{pageCount}} 页</span>
      <button class="secondary" :disabled="listPage<=1" @click="listPage--">上一页</button>
      <button class="secondary" :disabled="listPage>=pageCount" @click="listPage++">下一页</button>
    </footer>
    <details v-if="page==='public_cases' && publicOptions.coverage.length" class="public-coverage">
      <summary>数据来源与覆盖月份</summary>
      <p>按案件编号去重计数。同一案件可以分给多个机关。除管日期记录行政办理进度。</p>
      <PublicDataSources :sources="publicOptions.coverage"/>
    </details></section>
    <section v-if="page==='accounts'&&user.role==='admin'" class="admin-tools panel"><div><h2>演示环境</h2><small>业务时间（上海） {{time(dashboard.now)}}</small></div><button class="secondary" @click="beginAdmin('clock')">推进业务时钟</button><button class="danger-btn" @click="beginAdmin('reset')">重置样本</button></section></template>
  </section></main>
  <DetailPanel v-if="detail" :key="detail.kind" :kind="detail.kind" :can-back="detailStack.length>0" @back="backDetail" :record="detail.record" :store-name="detail.record.store_name||scopeName(detail.record.store_id)" :loading="detailLoading" :business-time="dashboard.now" @close="closeDetail" @action="startAction" @trace="r=>drillDetail('trace',r)" @open-detail="drillDetail"/>
  <ActionDialog v-if="action" :key="action.op" :action="action.op" :record="action.record" :initial="action.initial" :equipment="data.equipment" :contracts="data.contracts" :technicians="data.technicians" :stores="data.stores" :accounts="data.accounts" @close="action=null" @done="saved"/>
  <dialog ref="adminDialog" class="modal action-modal" aria-labelledby="admin-action-title" @cancel.prevent="closeAdmin"><form @submit.prevent="applyAdmin"><header class="panel-header"><h2 id="admin-action-title">{{adminMode==='reset'?'重置演示样本':'推进业务时钟'}}</h2><button type="button" class="icon-btn" @click="closeAdmin" aria-label="关闭">×</button></header><div class="fields">
  <template v-if="adminMode==='reset'"><p class="error">将清理本演示实例中的办理记录并重新生成样本。</p><label>输入 RESET store_ops_demo 确认<input required v-model="adminValue" autocomplete="off"></label></template>
  <label v-else>推进小时数<input required type="number" min="1" step="1" v-model="adminValue"></label>
  <p v-if="adminError" class="error" role="alert">{{adminError}}</p></div><footer class="dialog-actions"><button type="button" class="secondary" @click="closeAdmin" :disabled="adminBusy">取消</button><button class="primary" :disabled="adminBusy||(adminMode==='reset'&&adminValue!=='RESET store_ops_demo')">{{adminBusy?'正在处理…':'确认执行'}}</button></footer></form></dialog>
</div></template>
