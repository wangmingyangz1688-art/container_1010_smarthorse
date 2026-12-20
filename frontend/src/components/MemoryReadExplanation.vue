<template>
  <details v-if="visible" class="memory-read" aria-label="本次偏好使用说明">
    <summary>本次偏好参考 <span>{{ summary }}</span></summary>
    <p class="memory-read-note">历史偏好只作辅助，本次要求优先；读取到偏好不代表地点已满足它。</p>
    <p v-if="context.status === 'unavailable' || context.status === 'catalog_too_large'">本次未能完成偏好筛选，仍按你这次的要求规划，没有套用未筛选的历史记录。</p>
    <article v-for="item in context.selected || []" :key="`${item.memory_id}:${item.task_id}`">
      <strong>{{ item.description }}</strong>
      <p>用于：{{ item.task_label || '当前活动' }} · {{ usage(item.use) }}</p>
      <p v-if="item.condition">适用条件：{{ item.condition }}</p>
      <p class="memory-read-note">参考原因：{{ item.reason }}</p>
      <template v-if="outcome(item)">
        <p v-if="outcome(item).search_queries?.length">补充搜索方向：{{ outcome(item).search_queries.join('、') }}（保留基础搜索）</p>
        <p v-if="outcome(item).rank_changed">对可比较候选作了偏好排序；不代表最终仅因这条偏好选中。</p>
        <p :class="outcome(item).status === 'supported' ? 'evidence-supported' : 'memory-read-note'">{{ outcome(item).explanation }}</p>
        <p v-for="e in supportedEvidence(item)" :key="`${e.candidate_id}:${e.memory_id}`" class="memory-read-note">{{ e.candidate_name }}：{{ e.evidence.map((f: any) => `${f.field === 'type' ? '地点类别' : '地点名称'}「${f.value}」`).join('；') }}（地图供应商字段）</p>
      </template>
      <p v-else class="memory-read-note">已选作辅助参考，尚未记录对最终地点的影响。</p>
    </article>
    <details v-if="context.omitted?.length" class="memory-omitted">
      <summary>本次未采用的偏好（{{ context.omitted.length }}）</summary>
      <p v-for="(item, index) in context.omitted" :key="`${item.memory_id}:${index}`">{{ item.description }}：{{ item.explanation }}</p>
      <p class="memory-read-note">本次未采用不等于删除记忆。</p>
    </details>
  </details>
</template>

<script setup lang="ts">
import { computed } from 'vue'
const props = withDefaults(defineProps<{ context?: Record<string, any> }>(), { context: () => ({}) })
const visible = computed(() => props.context?.policy_version && (props.context.selected?.length || props.context.omitted?.length || ['unavailable', 'catalog_too_large'].includes(props.context.status)))
const summary = computed(() => props.context?.selected?.length ? `${props.context.selected.length} 项辅助参考 · 查看依据` : '本次未采用历史偏好')
const usage = (value: string) => ({ search: '补充检索与比较', rank: '候选比较', clarify: '对话建议，不自动执行' }[value] || '辅助参考')
const outcome = (item: any) => props.context?.outcomes?.find((o: any) => o.memory_id === item.memory_id && o.task_id === item.task_id)
const supportedEvidence = (item: any) => (outcome(item)?.selected_evidence || []).filter((e: any) => e.status === 'supported')
</script>

<style scoped>
.memory-read{margin:12px 0;padding:12px 16px;border:1px solid #e4e8ee;border-radius:14px;background:#fafbfc;color:#586477;font-size:13px;line-height:1.7}.memory-read summary{cursor:pointer;font-weight:600}.memory-read summary>span{font-size:11px;font-weight:400;color:#7d8796;margin-left:8px}.memory-read p{margin:6px 0;overflow-wrap:anywhere}.memory-read article{padding:10px 0;border-top:1px solid #e7ebf0}.memory-read-note{font-size:12px;color:#7d8796}.evidence-supported{color:#477657}.memory-omitted{margin-top:8px;font-size:12px}.memory-read summary:focus-visible{outline:2px solid #e5954b;outline-offset:3px}
</style>
