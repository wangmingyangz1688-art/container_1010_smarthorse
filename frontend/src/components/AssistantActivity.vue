<template>
  <div class="assistant-activity" role="status" aria-live="polite" aria-busy="true">
    <span class="activity-spinner" aria-hidden="true"></span>
    <div><strong>{{ label }}</strong><small>{{ elapsed >= 20 ? '这一步耗时较长，仍在等待处理结果。' : '正在处理，请稍候…' }} 已等待 {{ elapsed }} 秒</small></div>
  </div>
</template>
<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
defineProps<{ label: string }>()
const elapsed = ref(0)
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => { const start = Date.now(); timer = setInterval(() => { elapsed.value = Math.floor((Date.now() - start) / 1000) }, 1000) })
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>
<style scoped>
.assistant-activity{display:flex;align-items:center;gap:12px;padding:14px;background:#fff3df;border-radius:12px;color:#855b31;margin:12px 0}.assistant-activity strong{font-size:13px;line-height:1.7}.assistant-activity small{display:block;font-size:11px;line-height:1.8;margin-top:3px}.activity-spinner{width:20px;height:20px;flex-shrink:0;border:3px solid #f3d5b1;border-top-color:#f58027;border-radius:50%;animation:activity-spin .9s linear infinite}@keyframes activity-spin{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.activity-spinner{animation:none}}
</style>
