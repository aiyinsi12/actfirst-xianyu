<script setup>
import { computed } from 'vue'
import { ExternalLink } from 'lucide-vue-next'

const props = defineProps({sources:{type:Array,required:true}, attribution:{type:Boolean,default:true}})
const links = computed(() => {
  const result = new Map()
  for (const source of props.sources) {
    const href = source.source_url || source.url
    if (!href || !URL.canParse(href)) continue
    const url = new URL(href)
    if (url.protocol !== 'https:' || url.username || url.password) continue
    result.set(url.href, source.label || (source.period ? source.period + ' 月度原始数据' : '原始数据'))
  }
  return result
})
</script>
<template>
  <div class="public-sources">
    <p v-if="attribution">臺南市政府研究發展考核委員會 · 臺南 1999 每月派工案件 ·
      <a href="https://data.gov.tw/license" target="_blank" rel="noopener noreferrer">政府資料開放授權條款第 1 版</a>
    </p>
    <ul v-if="links.size" aria-label="原始数据链接">
      <li v-for="[url,label] in links" :key="url"><a :href="url" target="_blank" rel="noopener noreferrer">{{label}} <ExternalLink :size="12" aria-hidden="true"/></a></li>
    </ul>
  </div>
</template>
<style scoped>
.public-sources {line-height:1.6;font-size:13px;overflow-wrap:anywhere}
p {margin:4px 0}
ul {display:flex;flex-wrap:wrap;align-items:center;gap:2px 16px;margin:4px 0 0;padding:0;list-style:none}
a {color:var(--green);text-decoration:underline;text-underline-offset:3px}
li a {display:inline-flex;gap:4px;align-items:center;padding:4px 0}
</style>
