<script setup>
import {computed, nextTick, onBeforeUnmount, ref} from 'vue'
import {Trash2} from 'lucide-vue-next'
import {aborted, post, session, syncIdentity} from './api'

const props = defineProps({groups: {type: Array, required: true}})
const emit = defineEmits(['deleted', 'restore-focus'])
const items = computed(() => props.groups.flatMap(group => group.items))
const selected = ref(new Set())
const failures = ref(new Map())
const notice = ref('')
const dialog = ref(null), deleteButton = ref(null)
const targets = ref([]), deleting = ref(false), processed = ref(0)
const epoch = session.epoch
let mounted = true
onBeforeUnmount(() => { mounted = false })
const current = () => mounted && session.epoch === epoch

function selectedCount(rows) {
  return rows.reduce((count, item) => count + Number(selected.value.has(item.id)), 0)
}
function select(rows, checked) {
  for (const {id} of rows) {
    if (checked) selected.value.add(id)
    else selected.value.delete(id)
  }
}
function ask() {
  targets.value = items.value.filter(item => selected.value.has(item.id)).map(({id, title}) => ({id, title}))
  if (targets.value.length) dialog.value.showModal()
}
async function closeDialog() {
  if (deleting.value) return
  dialog.value?.close()
  targets.value = []
  await nextTick()
  if (!current()) return
  if (deleteButton.value && !deleteButton.value.disabled) deleteButton.value.focus({preventScroll:true})
  else emit('restore-focus')
}
async function remove() {
  if (deleting.value || !targets.value.length) return
  deleting.value = true
  processed.value = 0
  const ids = targets.value.map(item => item.id)
  let deleted = 0
  for (let start = 0; current() && start < ids.length; start += 50) {
    const chunk = ids.slice(start, start + 50)
    try {
      if (!await syncIdentity() || !current()) return
      const response = await post('/chat/threads/batch-delete', {thread_ids:chunk})
      if (!current()) return
      const statuses = new Map(response.results.map(result => [result.id, result.status]))
      const done = []
      for (const id of chunk) {
        const status = statuses.get(id)
        if (status === 'deleted') {
          selected.value.delete(id)
          failures.value.delete(id)
          done.push(id)
        } else {
          failures.value.set(id, status === 'busy' ? '正在处理，稍后重试' :
            status === 'unavailable' ? '会话不可用' : '结果未知，请重试')
        }
      }
      emit('deleted', done)
      deleted += done.length
    } catch (error) {
      if (aborted(error) || !current()) return
      for (const id of chunk) failures.value.set(id, '请求失败，请重试')
      if (error.status === 401 || error.status === 403) break
    }
    processed.value += chunk.length
  }
  if (!current()) return
  deleting.value = false
  const remaining = ids.length - deleted
  notice.value = `已删除 ${deleted} 段会话` + (remaining ? `，${remaining} 段未删除，可重试。` : '。')
  await closeDialog()
}
</script>

<template>
  <div class="selection-bar">
    <label><input type="checkbox" :checked="items.length>0 && selectedCount(items)===items.length"
      :indeterminate="selectedCount(items)>0 && selectedCount(items)<items.length" :disabled="!items.length"
      @change="select(items,$event.target.checked)">全选</label>
    <span aria-live="polite">已选 {{selected.size}} 段</span>
  </div>
  <div class="manage-history">
    <p v-if="!items.length" class="no-history">暂无会话</p>
    <section v-for="group in groups" :key="group.date">
      <h2><label><input type="checkbox" :aria-label="'选择'+group.date+'的全部会话'"
        :checked="selectedCount(group.items)===group.items.length"
        :indeterminate="selectedCount(group.items)>0 && selectedCount(group.items)<group.items.length"
        @change="select(group.items,$event.target.checked)">{{group.date}}</label></h2>
      <label v-for="item in group.items" :key="item.id" class="manage-row" :data-thread="item.id">
        <input type="checkbox" :checked="selected.has(item.id)" @change="select([item],$event.target.checked)">
        <span><span class="row-title" :title="item.title">{{item.mixed_sources?'混合来源 · ':''}}{{item.title||'新会话'}}</span>
          <small v-if="failures.has(item.id)">{{failures.get(item.id)}}</small></span>
      </label>
    </section>
  </div>
  <div class="selection-footer">
    <p v-if="notice" role="status">{{notice}}</p>
    <button ref="deleteButton" type="button" class="danger-btn" :disabled="!selected.size"
      aria-haspopup="dialog" @click="ask"><Trash2 :size="15" aria-hidden="true"/>删除所选</button>
  </div>
  <dialog ref="dialog" class="modal batch-delete-dialog" role="alertdialog" aria-labelledby="batch-delete-title"
    aria-describedby="batch-delete-effect" @cancel.prevent="closeDialog">
    <h2 id="batch-delete-title">删除选中的 {{targets.length}} 段会话？</h2>
    <p id="batch-delete-effect">删除后无法继续这些会话。已办理的业务和回执会保留。</p>
    <ul><li v-for="item in targets" :key="item.id">{{item.title||'新会话'}}</li></ul>
    <p v-if="deleting" role="status">已处理 {{processed}} / {{targets.length}} 段</p>
    <footer><button type="button" class="secondary" autofocus :disabled="deleting" @click="closeDialog">取消</button>
      <button type="button" class="danger-btn" :disabled="deleting" @click="remove">{{deleting?'正在删除…':'确认删除'}}</button></footer>
  </dialog>
</template>

<style scoped>
.selection-bar,.selection-footer {flex:none;border-block:1px solid var(--line);padding:4px 5px}
.selection-bar {display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:13px}
.selection-bar span {color:var(--muted);font-variant-numeric:tabular-nums}
label {display:flex;align-items:center;gap:8px;min-height:36px;cursor:pointer}
input[type=checkbox] {flex:none;width:16px;height:16px;margin:0;padding:0;accent-color:var(--green)}
.manage-history {flex:1 1 auto;min-height:0;overflow:auto;overscroll-behavior:contain;padding:3px 5px}
.manage-history h2 {margin:8px 0 0;font-size:12px;color:var(--muted);font-weight:600}
.manage-row {border-radius:4px;padding:3px 4px 3px 12px;font-size:14px}
.manage-row:hover,.manage-row:focus-within {background:#e3ede5}
.manage-row>span,.row-title {display:block;min-width:0}
.row-title {overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.manage-row small {display:block;color:#85392f}
.no-history {margin:12px 0;color:var(--muted);font-size:13px}
.selection-footer {border-bottom:0;padding:8px 0}
.selection-footer p {margin:0 0 6px;font-size:13px;line-height:1.5}
.selection-footer button {display:flex;gap:7px;align-items:center;justify-content:center;width:100%}
.selection-footer button:disabled {cursor:default}
.batch-delete-dialog {width:410px;max-width:calc(100vw - 24px);margin:auto;padding:24px;overscroll-behavior:contain}
.batch-delete-dialog h2 {margin:0 0 10px;font-size:20px;line-height:1.4}
.batch-delete-dialog p,.batch-delete-dialog li {font-size:14px;line-height:1.65}
.batch-delete-dialog ul {max-height:24dvh;overflow:auto;overscroll-behavior:contain;padding-left:24px}
.batch-delete-dialog li {overflow-wrap:anywhere}
.batch-delete-dialog footer {display:flex;justify-content:flex-end;gap:10px;margin-top:20px}
@media (pointer:coarse) {label,.selection-footer button,.batch-delete-dialog button {min-height:44px}}
</style>
