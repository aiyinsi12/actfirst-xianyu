<script setup>
import {fieldNames,valueText} from './format'
defineOptions({name:'RecordTree'})
defineProps({value:{required:true},level:{type:Number,default:0}})
const hidden=new Set(['allowed_actions','storage_path','file_path','password','password_hash','session_token','object_key','idempotency_key','payload_hash','request_hash'])
const entries=v=>Object.entries(v||{}).filter(([key,x])=>!hidden.has(key)&&x!==null&&x!==''&&typeof x!=='undefined')
</script>
<template>
  <div v-if="Array.isArray(value)" class="records">
    <div v-for="(item,i) in value" :key="item?.id||i" class="tree-item"><RecordTree :value="item" :level="level+1"/></div><span v-if="!value.length" class="muted">暂无记录</span>
  </div>
  <dl v-else-if="value && typeof value==='object'" class="properties" :class="{nested:level>1}">
    <template v-for="[key,val] in entries(value)" :key="key"><dt>{{fieldNames[key]||key}}</dt><dd v-if="typeof val==='object'"><RecordTree :value="val" :level="level+1"/></dd><dd v-else>{{valueText(key,val)}}</dd></template>
  </dl><span v-else>{{value}}</span>
</template>
