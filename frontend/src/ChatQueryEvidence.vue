<script setup>
import { computed, ref } from 'vue'
import PublicDataSources from './PublicDataSources.vue'
const props = defineProps({ result: { type: Object, required: true } })
const emit = defineEmits(['open-detail', 'view-page'])
const pageSize = 10
const all = computed(() => props.result.all_items)
const pageCount = computed(() => Math.ceil((all.value?.length || 0) / pageSize))
const page = ref(Math.min(props.result.page || 0, Math.max(0, pageCount.value - 1)))
const visibleItems = computed(() => all.value
  ? all.value.slice(page.value * pageSize, (page.value + 1) * pageSize)
  : props.result.items)
const sourceTitle = computed(() => props.result.sources?.every(item => item.kind === 'orders') ? '关联工单' : '来源记录')
function turnPage(next) {
  if (next < 0 || next >= pageCount.value) return
  page.value = next
  emit('view-page', next)
}
</script>

<template>
  <details v-if="visibleItems?.length || result.sources?.length || result.source_links?.length || result.citations?.length || result.basis?.length || pageCount" class="chat-links">
    <summary>查看依据</summary>
    <section v-if="result.basis?.length" aria-label="统计口径"><p v-for="fact in result.basis" :key="fact">{{fact}}</p></section>
    <section v-if="result.source_links?.length" aria-label="公开数据来源"><h4>公开数据来源</h4><PublicDataSources :sources="result.source_links" :attribution="false"/></section>
    <section v-if="visibleItems?.length || pageCount" aria-label="查询明细">
      <h4>查询明细 · {{ all?.length ?? visibleItems.length }} 条</h4>
      <button v-for="(item,i) in visibleItems" :key="item.kind + item.id + i" type="button" @click="$emit('open-detail',item)">{{ item.label }} <span aria-hidden="true">↗</span></button>
      <nav v-if="pageCount > 1" aria-label="查询结果分页">
        <button type="button" :disabled="page <= 0" @click="turnPage(page-1)">上一页</button>
        <small aria-live="polite">第 {{page+1}} / {{pageCount}} 页</small>
        <button type="button" :disabled="page >= pageCount-1" @click="turnPage(page+1)">下一页</button>
      </nav>
    </section>
    <small v-if="!all && (result.has_more || result.page > 0)">此历史回答仅保存了当时这一页。</small>
    <section v-if="result.sources?.length" :aria-label="sourceTitle">
      <h4>{{sourceTitle}} · {{ result.sources.length }}<template v-if="result.source_total > result.sources.length"> / {{ result.source_total }}</template> 条</h4>
      <button v-for="item in result.sources" :key="item.id" type="button" @click="$emit('open-detail',item)">{{ item.label }} <span aria-hidden="true">↗</span></button>
    </section>
    <section v-if="result.citations?.length" aria-label="SOP 来源">
      <h4>SOP 来源</h4>
      <button v-for="item in result.citations" :key="item.id" type="button" class="citation" @click="$emit('open-detail',item)">{{ item.label }} <span aria-hidden="true">↗</span></button>
    </section>
  </details>
</template>

<style scoped>
.chat-links {margin-top:8px;font-size:13px}
summary {width:fit-content;padding-block:4px;color:var(--green);cursor:pointer}
details[open] > summary {width:100%;background:#edf3ef;border-radius:4px;padding:6px 10px;box-sizing:border-box}
section {margin:12px 0 16px;padding-inline:12px}
h4 {margin:0 0 4px;color:var(--muted);font-size:12px;font-weight:500}
nav {display:flex;align-items:center;gap:12px;margin-top:8px}
button {display:block;max-width:100%;padding:6px 0;text-align:start;color:var(--green);overflow-wrap:anywhere}
.citation {min-height:44px}
button:hover,summary:hover {text-decoration:underline;text-underline-offset:3px}
</style>
