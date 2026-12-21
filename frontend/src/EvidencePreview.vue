<script setup>
import {ref, watch} from 'vue'

const props = defineProps({src: String, mime: String, filename: String})
const imageFailed = ref(false)
watch(() => props.src, () => { imageFailed.value = false })
</script>

<template>
  <template v-if="['image/png','image/jpeg','image/webp'].includes(mime)">
    <p v-if="imageFailed" role="status">图片无法显示，请检查文件是否完整。</p>
    <img v-else class="evidence" :src="src" :alt="'现场证据：' + filename" @error="imageFailed=true">
  </template>
  <object v-else-if="mime==='application/pdf'" class="evidence-pdf" type="application/pdf"
    :data="src" :aria-label="'PDF 预览：' + filename" :title="filename">
    <a :href="src" :download="filename">下载并查看 PDF</a>
  </object>
</template>

<style scoped>
.evidence{display:block;max-width:100%;max-height:min(34dvh,340px);width:auto;height:auto;object-fit:contain}
.evidence-pdf{display:block;width:100%;height:clamp(180px,34dvh,340px);border:1px solid var(--line);border-radius:4px}
</style>
