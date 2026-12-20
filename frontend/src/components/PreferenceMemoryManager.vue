<template>
  <section class="preference-manager" aria-label="偏好管理">
    <details :open="open" @toggle="toggle">
      <summary><span>偏好管理<small>查看、确认或停用长期偏好</small></span><span v-if="hasUpdates" class="preference-badge">有待查看</span></summary>
      <div class="preference-body">
        <p class="preference-note">这里管理长期偏好，不是提交本次反馈的入口。场景偏好分别保存，候选需确认后才生效。</p>
        <p v-if="loading" role="status">正在读取偏好…</p>
        <p v-if="error" role="alert" class="preference-error">{{ error }} <button type="button" @click="refresh">重新加载</button></p>
        <p v-if="loaded && !preferences.length" class="preference-note">暂时没有整理好的偏好，已提交的反馈仍会保留。</p>
        <article v-for="memory in preferences" :key="memory.id">
          <small>{{ memoryScope(memory) }} · {{ memory.subject }}</small>
          <p>{{ memory.description }}<span v-if="memory.condition">（仅限：{{ memory.condition }}）</span></p>
          <p v-if="memory.origin === 'cross_scene'" class="preference-note">多个场景出现相似偏好，是否作为个人默认偏好？不会替代各场景记录。</p>
          <template v-if="memory.status === 'candidate'">
            <p v-if="memory.conflicts_with.length" class="preference-error">与旧偏好存在冲突，请查看再决定：{{ conflictDescriptions(memory) }}</p>
            <button type="button" :disabled="saving || (memory.scope === 'scene' && memory.scenario === 'unknown')" @click="decide(memory, 'confirm')">{{ memory.conflicts_with.length ? '替代上述旧偏好并记住' : '可以记住这条偏好' }}</button>
            <button type="button" :disabled="saving" @click="decide(memory, 'reject')">暂不采纳</button>
          </template>
          <template v-else><span class="preference-active">已记住</span><button type="button" :disabled="saving" @click="decide(memory, 'delete')">停用这条记忆</button></template>
        </article>
        <p class="preference-note">停用后不再使用，原始反馈仍保留。</p>
      </div>
    </details>
  </section>
</template>

<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { listMemories, decideMemory, memoryScope } from '@/services/memoryWrites'
import type { PreferenceMemory } from '@/services/memoryWrites'
const props = withDefaults(defineProps<{ sessionId: string; refreshToken?: number }>(), { refreshToken: 0 })
const preferences = ref<PreferenceMemory[]>([])
const open = ref(false), hasUpdates = ref(false), loaded = ref(false), loading = ref(false), saving = ref(false), error = ref('')
let generation = 0, readNumber = 0
watch(() => props.sessionId, () => { generation++; readNumber++; preferences.value = []; loaded.value = false; loading.value = false; saving.value = false; error.value = ''; hasUpdates.value = false; open.value = false })
watch(() => props.refreshToken, () => { hasUpdates.value = true; if (open.value) void refresh() })
onUnmounted(() => { generation++; readNumber++ })
function toggle(event: Event) {
  open.value = (event.target as HTMLDetailsElement).open
  if (open.value) void refresh()
}
async function refresh() {
  const current = generation, request = ++readNumber
  loading.value = true; error.value = ''
  try {
    const result = await listMemories(props.sessionId)
    if (current !== generation || request !== readNumber) return
    preferences.value = result.preferences; loaded.value = true; hasUpdates.value = false
  } catch (e: any) { if (current === generation && request === readNumber) error.value = e.message }
  finally { if (current === generation && request === readNumber) loading.value = false }
}
function conflictDescriptions(memory: PreferenceMemory) { return memory.conflicts_with.map(id => preferences.value.find(p => p.id === id)?.description || '已有偏好').join('；') }
async function decide(memory: PreferenceMemory, action: string) {
  if (saving.value) return
  const current = generation
  saving.value = true; error.value = ''
  try {
    await decideMemory(props.sessionId, memory.id, action, action === 'confirm' ? memory.conflicts_with : [])
    if (current === generation) await refresh()
  } catch (e: any) { if (current === generation) error.value = e.message }
  finally { if (current === generation) saving.value = false }
}
</script>

<style scoped>
.preference-manager{border:1px solid #e5e9ee;border-radius:12px;margin:14px 0;background:#fff;color:#526071;font-size:12px;line-height:1.8}
summary{cursor:pointer;padding:12px 14px;list-style:none;display:flex;align-items:center;justify-content:space-between;gap:8px;font-weight:650}
summary::-webkit-details-marker{display:none}summary>span:first-child::before{content:'›';display:inline-block;margin-right:7px;color:#8793a2}details[open]>summary>span:first-child::before{transform:rotate(90deg)}summary small{display:block;font-size:10px;color:#95a0ac;font-weight:400;margin-left:12px}
.preference-body{padding:0 14px 12px}.preference-body p{margin:8px 0;overflow-wrap:anywhere}.preference-note{font-size:11px;color:#8b96a3}.preference-error{color:#b54708}.preference-active{color:#567454;margin-right:10px}.preference-badge{font-size:10px;color:#a86c31;background:#fff3df;border-radius:12px;padding:2px 8px;white-space:nowrap}
article{border-top:1px solid #edf0f3;margin-top:12px;padding-top:12px}article small{color:#8693a1}button{border:1px solid #e4d9ca;border-radius:10px;padding:6px 10px;font:inherit;background:#fffaf4;color:#94613d;cursor:pointer;margin:4px 5px 0 0}button:disabled{opacity:.5;cursor:not-allowed}button:focus-visible,summary:focus-visible{outline:2px solid #e5954b;outline-offset:3px}
</style>
