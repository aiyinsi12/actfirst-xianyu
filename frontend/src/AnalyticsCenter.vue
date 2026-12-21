<script setup>
import {computed,ref,watch,onBeforeUnmount} from 'vue'
import {api,aborted} from './api'
const emit=defineEmits(['open-detail'])
const labels={spend:'已结算费用',equipment:'登记设备',repeat:'重复报修设备',overdue:'已超时工单',vendor:'服务商按期完工率'}
const notes={spend:'按北京时间结算入账日期统计。',equipment:'显示当前登记数量。设备台账未保存历史月末快照。',repeat:'截至所选期间末，近 30 个日历日有至少两张有效报修单的设备。',overdue:'统计期内到期，且在截止时间前未完成维修的有效工单。',vendor:'按期完成的外包工单数 ÷ 统计期内到期的有效外包工单数。'}
const metric=ref('spend'),period=ref('current'),store=ref(''),page=ref(1),data=ref(null),stores=ref([]),error=ref(''),busy=ref(false)
const pageSize=8
const pages=computed(()=>Math.max(1,Math.ceil((data.value?.total||0)/pageSize)))
const expanded=ref(false)
const groups=computed(()=>data.value?.groups||[])
const visibleGroups=computed(()=>{
 if(expanded.value || groups.value.length===1)return groups.value
 return groups.value.filter(g=>metric.value==='vendor' ? g.value!=null || g.previous!=null : Number(g.value)!==0 || Number(g.previous)!==0).slice(0,6)
})
const scale=computed(()=>metric.value==='vendor'?100:Math.max(1,...groups.value.map(g=>Number(g.value)||0)))
const storeNames=computed(()=>Object.fromEntries(groups.value.map(g=>[g.id,g.name])))
const fmt=(v,u)=>v==null?'暂无可比数据':(u==='元'?Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}):v)+u
let seq=0
watch([metric,period,store],()=>{page.value=1;expanded.value=false})
async function load(){
 const current=++seq;busy.value=true;error.value='';data.value=null
 try{
  const q=new URLSearchParams({metric:metric.value,period:metric.value==='equipment'?'current':period.value,page:page.value,size:pageSize});if(store.value)q.set('store',store.value)
  const result=await api('/analytics?'+q);if(current!==seq)return
  data.value=result;page.value=result.page;if(!store.value)stores.value=[...result.groups].sort((a,b)=>a.id.localeCompare(b.id))
 }catch(e){if(current===seq&&!aborted(e))error.value=e.message}finally{if(current===seq)busy.value=false}
}
watch([metric,period,store,page],load,{immediate:true})
defineExpose({refresh:load})
onBeforeUnmount(()=>seq++)
</script>
<template><section class="panel analytics"><header class="filterbar">
<label>经营指标 <select aria-label="经营指标" v-model="metric"><option v-for="(label,key) in labels" :value="key" :key="key">{{label}}</option></select></label>
<label v-if="metric!=='equipment'">统计月份 <select aria-label="统计月份" v-model="period"><option value="current">本月</option><option value="previous">上月</option></select></label>
<label>门店 <select aria-label="门店" v-model="store"><option value="">全部授权门店</option><option v-for="s in stores" :key="s.id" :value="s.id">{{s.name}}</option></select></label></header>
<p v-if="error" class="error" role="alert">{{error}}</p><p v-else-if="busy" class="empty">正在核算指标…</p>
<template v-if="data"><header class="metric-summary"><div>
<h2>{{data.title}}</h2><strong class="metric-value">{{fmt(data.value,data.unit)}}</strong><p>{{notes[metric]}}</p></div>
<dl v-if="metric!=='equipment'" class="comparison">
<div><dt>上期</dt><dd>{{fmt(data.previous,data.unit)}}</dd></div>
<div><dt>较上期</dt><dd>{{data.difference>0?'+':''}}{{fmt(data.difference,metric==='vendor'?' 个百分点':data.unit)}}</dd></div>
<div v-if="metric!=='vendor'"><dt>环比</dt><dd>{{fmt(data.change_percent,'%')}}</dd></div></dl></header>
<div class="analytics-layout"><section><div class="section-heading"><h3>按门店对比</h3><small>{{groups.length}} 家门店</small></div>
<p v-if="!visibleGroups.length" class="empty">当前范围暂无可比较的门店数据。</p>
<button class="store-rank" v-for="g in visibleGroups" :key="g.id" @click="store=g.id" :aria-label="'筛选'+g.name+'，'+fmt(g.value,data.unit)">
  <span class="rank-name">{{g.name}}</span><b>{{fmt(g.value,data.unit)}}</b>
  <span class="bar-track" aria-hidden="true"><i :style="{width:Math.max(0,Number(g.value)||0)/scale*100+'%'}"></i></span>
  <small v-if="g.difference!=null">较上期 {{g.difference>0?'+':''}}{{fmt(g.difference,metric==='vendor'?' 个百分点':data.unit)}}</small>
</button>
<button v-if="expanded||visibleGroups.length<groups.length" class="text-btn rank-toggle" :aria-expanded="expanded" @click="expanded=!expanded">{{expanded?'收起门店':'展开其余 '+(groups.length-visibleGroups.length)+' 家门店'}}</button>
<template v-if="metric==='vendor'"><h3>服务商履约</h3><p v-for="v in data.suppliers" :key="v.id">{{v.id}} · {{v.on_time}} / {{v.due}} 单按期 · {{fmt(v.value,'%')}}</p><p v-if="!data.suppliers.length" class="empty">当期无到期外包工单。</p></template></section>
<section><div class="section-heading"><h3>构成记录</h3><small>共 {{data.total}} 条</small></div><p v-if="!data.total" class="empty">当前范围没有构成记录。</p>
<template v-else>
<div class="record-line record-head" aria-hidden="true"><span>名称 / 编号</span><span>所属门店</span><span>{{metric==='spend'?'结算金额':metric==='repeat'?'报修单数':metric==='vendor'?'履约结果':'详情'}}</span></div>
<button class="record-line record" v-for="r in data.records" :key="r.id" @click="emit('open-detail',data.kind,r)" :aria-label="r.label+' · '+r.id+'，'+(storeNames[r.store_id]||r.store_id)+'，查看详情'">
<span class="record-name">{{r.label}}<small>{{r.id}}</small></span><span class="record-store">{{storeNames[r.store_id]||r.store_id}}</span>
<span class="record-action"><b v-if="metric==='spend'">{{fmt(r.value,'元')}}</b><b v-else-if="metric==='repeat'">{{r.value}} 张</b><b v-else-if="metric==='vendor'">{{r.value?'按期':'未按期'}}</b><span aria-hidden="true">›</span></span></button></template>
<footer v-if="pages>1" class="pager"><button class="secondary" :disabled="page===1" @click="page--">上一页</button>第 {{page}} / {{pages}} 页<button class="secondary" :disabled="page===pages" @click="page++">下一页</button></footer></section></div>
</template></section></template>
<style scoped>
.analytics{font-variant-numeric:tabular-nums}
.analytics label{display:flex;align-items:center;gap:6px}
.metric-summary{display:flex;align-items:center;flex-wrap:wrap;gap:16px 40px;padding:20px clamp(14px,2vw,28px);background:#f2f6f1;border-block:1px solid var(--line)}
.metric-summary h2,.section-heading h3{font-size:16px;margin:0}
.metric-value{display:block;font-size:clamp(24px,2.4vw,36px);line-height:1.4;color:var(--green)}
.metric-summary p,.comparison dt,.section-heading small,.record small,.record-store,.record-head,.store-rank small{color:var(--muted);font-size:12px}
.metric-summary p,.comparison dd{margin:0}
.comparison{display:flex;flex-wrap:wrap;gap:12px 24px;margin:0}
.comparison dd{margin-top:3px;font-weight:600}
.analytics-layout{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);align-items:start;gap:clamp(18px,3vw,48px);padding:20px clamp(14px,2vw,28px)}
.section-heading{display:flex;align-items:baseline;justify-content:space-between;gap:8px;padding-bottom:10px;border-bottom:1px solid var(--line)}
.store-rank{display:grid;width:100%;grid-template-columns:minmax(0,1fr) auto;align-items:center;text-align:left;gap:5px 16px;padding:9px 4px}
.store-rank b,.store-rank small{text-align:right}
.bar-track{display:block;height:5px;border-radius:2px;overflow:hidden;background:#e4ebe2}
.bar-track i{display:block;height:100%;background:#59816f}
.rank-toggle{margin-top:8px}
.record-line{width:100%;display:grid;grid-template-columns:minmax(0,1.7fr) minmax(0,1fr) minmax(72px,auto);gap:12px;align-items:center;padding:9px 8px;text-align:left}
.record-head{background:#f4f6f2}
.record-head span:last-child{text-align:right}
.record{border-bottom:1px solid var(--line)}
.record-name,.record-store{overflow-wrap:anywhere}
.record-name small{display:block;margin-top:2px}
.record-action{display:flex;align-items:center;justify-content:flex-end;gap:10px;color:var(--green)}
.record-action>span{font-size:20px}
.record:hover,.store-rank:hover{background:#f2f6ef}
@media(max-width:850px){.analytics-layout{grid-template-columns:minmax(0,1fr)}}
@media(max-width:500px){.record-line{gap:6px;padding-inline:2px}.comparison{gap:12px}.analytics-layout{padding:14px}.analytics .filterbar{gap:8px}}
</style>
