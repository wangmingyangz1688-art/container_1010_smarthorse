<template>
  <section v-if="status" class="change-status" :class="[status.tone, { compact }]" role="status" aria-live="polite">
    <span class="change-status-icon" :class="{ spinning: status.spinning }" aria-hidden="true">{{ status.spinning ? '' : status.icon }}</span>
    <div class="change-status-copy">
      <strong>{{ status.title }}</strong>
      <p>{{ status.detail }}</p>
      <button type="button" @click="$emit('open')">{{ status.action }} <span aria-hidden="true">→</span></button>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { PlanningChange } from '@/services/planningSession'

const props = withDefaults(defineProps<{ change: PlanningChange; compact?: boolean; reconnecting?: boolean }>(), { compact: false, reconnecting: false })
defineEmits<{ (e: 'open'): void }>()
const status = computed(() => {
  const single = props.change.change.operation === 'replace_item'
  const operation = single ? '这一站' : props.change.change.operation === 'full_replan' ? '整套方案' : '方案'
  const phase = props.change.phase
  if (phase === 'running' && props.reconnecting) return { title: '进度正在重连', detail: '暂时无法确认最新进度，原方案保留。', action: '查看助手', tone: 'waiting', icon: '↻', spinning: false }
  if (phase === 'running') return { title: single ? '正在更换这一站' : props.change.change.operation === 'full_replan' ? '正在重新安排整套方案' : '正在调整方案', detail: props.change.stage || '正在准备修改，原方案暂不改变。', action: '查看进度', tone: 'working', icon: '', spinning: true }
  if (phase === 'pending_confirmation') return { title: `${operation} · 待确认修改`, detail: '尚未开始，确认后再生成新安排。', action: '去确认', tone: 'waiting', icon: '◇', spinning: false }
  if (phase === 'waiting_input') return { title: `${operation} · 等待补充`, detail: '需要补充信息才能继续，原方案保留。', action: '去补充', tone: 'waiting', icon: '…', spinning: false }
  if (phase === 'preview') return { title: `${operation} · 预览已就绪`, detail: '还未采纳，可对比原方案再决定。', action: '查看修改', tone: 'ready', icon: '✓', spinning: false }
  if (phase === 'failed') return { title: `${operation} · 修改已停止`, detail: '本次修改未完成，原方案已保留。', action: '查看原因与下一步', tone: 'stopped', icon: 'Ⅱ', spinning: false }
  return null
})
</script>

<style scoped>
.change-status{display:flex;align-items:flex-start;gap:12px;border:1px solid #f3d9b5;border-radius:14px;background:linear-gradient(110deg,#fff8eb,#fffdf9);padding:16px 20px;color:#9b541c;margin-bottom:16px}
.change-status-icon{display:grid;place-items:center;flex:0 0 24px;width:24px;height:24px;border-radius:50%;background:#ffedd5;font-weight:800;font-size:16px;margin-top:2px}
.change-status-icon.spinning{background:transparent;border:3px solid #ffdfb2;border-top-color:#ef7a22;animation:change-spin 1s linear infinite}
.change-status-copy{min-width:0}.change-status strong{display:block;font-size:14px;line-height:1.5}.change-status p{margin:4px 0 6px;font-size:12px;line-height:1.6;overflow-wrap:anywhere}
.change-status button{border:0;background:transparent;color:inherit;font:inherit;font-size:12px;padding:2px 0;cursor:pointer;text-decoration:underline;text-underline-offset:3px}.change-status button:focus-visible{outline:2px solid #c76517;outline-offset:4px;border-radius:3px}
.change-status.compact{padding:10px 12px;gap:8px;margin:0;width:210px;max-width:100%;text-align:left}.compact strong{font-size:12px}.compact p,.compact button{font-size:11px}.compact .change-status-icon{flex-basis:18px;width:18px;height:18px;font-size:12px}
.ready{background:#f0fdf8;border-color:#bce6d4;color:#24664e}.ready .change-status-icon{background:#d7f2e5}.stopped{background:#f8f5ef;border-color:#e6dccd;color:#776046}
@keyframes change-spin{to{transform:rotate(360deg)}}
@media(prefers-reduced-motion:reduce){.change-status-icon.spinning{animation:none}}
@media(max-width:600px){.change-status{padding:12px}.change-status.compact{width:190px}}
</style>
