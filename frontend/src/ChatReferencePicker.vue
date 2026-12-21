<script setup>
import {ref,watch,onMounted,nextTick,onBeforeUnmount} from 'vue'
import {api,aborted,enc} from './api'
import {Search,X,ChevronLeft,ChevronRight,Image as Photo} from 'lucide-vue-next'
const props=defineProps({kind:{type:String,required:true}})
const emit=defineEmits(['close','insert'])
const dialog=ref(null),query=ref(''),page=ref(1),rows=ref([]),total=ref(0),error=ref(''),busy=ref(true)
const selected=ref(null),photos=ref([])
let seq=0,timer
const name=props.kind==='orders'?'添加工单/图片':'关联设备台账'
async function load(){
 const n=++seq
 busy.value=true;error.value=''
 try{
  const qs=new URLSearchParams({q:query.value,page:page.value,size:6})
  const data=await api('/workbench/lists/'+props.kind+'?'+qs)
  if(n===seq){rows.value=data.items;total.value=data.total}
 }catch(e){if(n===seq&&!aborted(e)){error.value=e.message;rows.value=[]}}
 finally{if(n===seq)busy.value=false}
}
function search(){page.value=1;seq++;busy.value=true;rows.value=[];clearTimeout(timer);timer=setTimeout(load,140)}
watch(page,()=>{clearTimeout(timer);load()})
async function choose(row){
 if(props.kind==='equipment'){emit('insert',row.id);return}
 const n=++seq;selected.value=row;photos.value=[];error.value='';busy.value=true
 try{const details=await api('/work-orders/'+enc(row.id));if(n===seq)photos.value=(details.attachments||[]).filter(a=>a.mime?.startsWith('image/'))}
 catch(e){if(n===seq&&!aborted(e))error.value=e.message}
 finally{if(n===seq)busy.value=false}
}
function back(){selected.value=null;load()}
onMounted(async()=>{await nextTick();dialog.value.showModal();load()})
onBeforeUnmount(()=>{seq++;clearTimeout(timer);dialog.value?.close()})
</script>
<template><dialog ref="dialog" class="modal link-picker" :aria-label="name" @cancel.prevent="emit('close')">
<header><h2>{{name}}</h2><button type="button" aria-label="关闭选择" @click="emit('close')"><X :size="18"/></button></header>
<template v-if="!selected"><label><Search :size="16"/><input v-model="query" @input="search" autofocus aria-label="搜索关联记录" placeholder="搜索名称或编号"></label>
<button v-for="r in rows" type="button" :key="r.id" class="link-row" @click="choose(r)"><b>{{r.title||r.name}}</b><small>{{r.id}} · {{r.store_name}}</small></button>
<p v-if="!busy&&!error&&!rows.length">没有匹配的记录</p>
<footer><button aria-label="上一页" :disabled="busy||page<=1" @click="page--"><ChevronLeft :size="16"/></button>第 {{page}} / {{Math.max(1,Math.ceil(total/6))}} 页<button aria-label="下一页" :disabled="busy||page*6>=total" @click="page++"><ChevronRight :size="16"/></button></footer></template>
<template v-else><button class="text-btn" @click="back">← 返回工单</button><button class="link-row" @click="emit('insert',selected.id)"><b>引用这张工单</b><small>{{selected.id}} · {{selected.title}}</small></button><h3>工单现场图片</h3><button class="link-row" v-for="a in photos" :key="a.id" @click="emit('insert',selected.id+'（现场图片：'+(a.filename||a.id)+'）')"><Photo :size="16"/> {{a.filename||a.id}}</button><p v-if="!busy&&!error&&!photos.length">这张工单还没有现场图片。</p></template>
<p v-if="busy" role="status">正在读取…</p><p v-if="error" role="alert">{{error}}</p></dialog></template>
<style scoped>
.link-picker {width:min(420px,94vw);margin:auto;padding:20px;background:white}
header,footer,label {display:flex;align-items:center;gap:10px}
header {justify-content:space-between;margin-bottom:16px} h2 {font-size:18px;margin:0}
h3 {font-size:14px;margin:16px 0 4px}
label {border:1px solid var(--line);border-radius:5px;padding-inline:8px;margin-bottom:8px}
label input {border:0;flex:1;min-width:0}
.link-row {display:block;width:100%;padding:10px 6px;text-align:left;border-bottom:1px solid var(--line)}
.link-row small {display:block;color:var(--muted);margin-top:3px}
.link-row:hover {background:var(--mint)} footer {justify-content:flex-end;margin-top:12px;font-size:13px}
header button,footer button {min-width:32px;min-height:32px}p {font-size:13px;padding:8px}
</style>
