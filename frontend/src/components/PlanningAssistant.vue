<template>
  <AssistantDock v-model="open" :subtitle="statusLabel" :notification="statusLabel" :working="busy || (pending?.phase === 'running' && !error)" :activity-key="messages.length + ':' + busy + ':' + pending?.phase">
    <section class="helper-welcome"><small>YOUR DAY, YOUR WAY</small><h3>这一程，你说了算。</h3><p>哪里想换，为什么不满意，都可以告诉我。我们一起把这一天安排得更合心意。</p></section>
    <details v-if="requirementSummary" class="helper-tools"><summary>当前继续遵循的需求</summary><p>{{ requirementSummary }}</p><small>取消一次修改不会撤回这些需求；要改变时直接告诉我。</small></details>
    <PreferenceMemoryManager v-if="state" :session-id="state.session.session_id" :refresh-token="memoryRevision" />
    <MemoryFeedback v-if="state" :session-id="state.session.session_id" :target="feedbackTarget" @received="(id, text) => emit('feedback', id, text)" @dismiss="feedbackTarget = null" @memory-ready="memoryRevision++" />
    <div class="helper-messages" aria-live="polite">
      <article v-for="(message, index) in messages" :key="index" :class="message.role === 'user' ? 'from-user' : 'from-helper'">
        <small>{{ message.role === 'user' ? '你' : '小马' }}</small><p>{{ message.content }}</p>
      </article>
      <div v-if="(choices.length || clarification) && pending?.phase !== 'running'" class="helper-shortcuts">
        <button v-for="choice in choices" :key="choice" :disabled="busy" @click="answerChoice(choice)">{{ choice }}</button>
        <button v-if="clarification" :disabled="busy" @click="answerChoice('取消澄清')">取消这次补充</button>
      </div>
      <AssistantActivity v-if="busy" label="小马正在处理你的请求" />
    </div>
      <section v-if="pending" class="helper-change" aria-live="polite">
        <strong>{{ operationLabel(pending.change.operation) }}</strong>
        <p>{{ pending.change.feedback_text || '确认当前方案' }}</p>
        <p v-if="pending.change.target_item_id">目标：{{ targetName(pending.change.target_item_id) }}</p>
        <p v-for="(value, key) in pending.change.derived_constraints" :key="key">{{ constraintLabel(String(key)) }}：{{ value }}</p>
        <template v-if="pending.phase === 'pending_confirmation'">
          <p class="helper-hint">{{ pending.change.operation === 'replace_item' ? '保留其他活动，重新核对相邻交通和费用。' : '根据你的反馈生成可查看的修改预览。' }}</p>
          <button class="helper-primary" @click="start" :disabled="busy">确认修改意图</button>
        </template>
        <template v-if="pending.phase === 'running'">
          <AssistantActivity v-if="!error" :label="pending.stage || '正在准备修改…'" />
          <p v-else class="helper-warning">暂时无法更新进度，正在重新连接；后台是否完成还需确认。</p>
          <p class="helper-hint">原方案暂不改变。你可以收起助手，或停止本次修改。</p>
        </template>
        <template v-if="pending.phase === 'preview'">
          <p>预览已生成，当前方案尚未替换。</p>
          <p>新方案已在左侧主页面展示，可切换原方案比较地点、地图和时间轴。</p>
          <p v-if="pending.preview_plan?.budget">费用：¥{{ planTotal(state?.plan) }} → ¥{{ planTotal(pending.preview_plan) }}</p>
          <p v-for="warning in pending.warnings" :key="warning" class="helper-warning">{{ warning }}</p>
          <button class="helper-primary" @click="apply" :disabled="busy">{{ pending.change.operation === 'accept_plan' ? '确认这个方案' : '采纳修改' }}</button>
        </template>
        <form v-if="pending.phase === 'waiting_input'" @submit.prevent="supplyInput" class="route-input-form">
          <p>已保留这次修改，请补充下面的信息后继续。</p>
          <label v-for="need in pending.input_required" :key="need.field" class="helper-label">
            {{ need.message }}
            <template v-if="need.field.endsWith('_mode')">
              <select v-model="routeInput[need.field]" required><option value="">请选择</option><option value="walking">步行</option><option value="driving">驾车 / 打车</option></select>
            </template>
            <template v-else>
              <select v-model="routeInput[need.field + '_policy']" required><option value="">请选择</option><option value="address">补充地点</option><option value="omit">{{ need.field === 'departure' ? '从第一站开始，不计出发路程' : '到最后一站结束，不计返程' }}</option></select>
              <input v-if="routeInput[need.field + '_policy'] === 'address'" v-model="routeInput[need.field + '_address']" required minlength="2" maxlength="300" placeholder="填写具体地址或地点名称" />
            </template>
          </label>
          <button class="helper-primary" :disabled="busy">确认补充并继续本次修改</button>
        </form>
        <template v-if="pending.phase === 'failed'">
          <div class="helper-stopped" role="status">
            <strong>{{ timeConflict ? '需要一起调整时间安排' : pending.failure?.kind === 'decision' ? '需要和你确认下一步' : pending.failure?.kind === 'service' ? '服务暂未完成，请重试' : '本次修改暂未完成' }}</strong>
            <p>{{ timeConflict ? '在保留其他站点时间的条件下，已尝试的候选路程较长，留给这一站的时间不足系统要求的 30 分钟。并不代表这个地点一定不能去。' : pending.error }}</p>
            <p>本次处理已停止，原方案保持不变。请选择下一步：</p>
          </div>
          <button v-if="pending.failure?.retryable !== false" @click="start" :disabled="busy">从检查点重试</button>
          <div v-if="pending.failure?.choices?.length" class="helper-shortcuts">
            <button v-for="choice in pending.failure.choices" :key="choice" @click="prepareDecision(choice)" :disabled="busy">{{ choice }}</button>
          </div>
          <div class="helper-shortcuts">
            <button @click="prepareRecovery('adjust')" :disabled="busy">调整条件再试</button>
            <button @click="prepareRecovery('full_replan')" :disabled="busy">让整套行程一起调整</button>
          </div>
          <p class="helper-hint">选择讨论会将原要求与处理结果带入输入框，请确认后发送；整体调整也不会直接替换方案。</p>
          <details v-if="timeConflict"><summary>查看限制详情</summary><p>{{ pending.error }}</p></details>
        </template>
        <button class="helper-secondary" @click="cancel" :disabled="busy">{{ pending.phase === 'running' ? '停止本次修改' : pending.phase === 'failed' ? '暂不更换，保留原方案' : '取消这次修改' }}</button>
      </section>
      <p v-if="error" class="helper-error" role="alert">{{ error }} <button @click="restore">刷新会话</button></p>

    <template #footer>
      <details class="helper-tools">
        <summary>调整方案 / 选择站点 <span>{{ selectedItem ? targetName(selectedItem) : '整个方案' }}</span></summary>
      <template v-if="state?.plan">
        <label class="helper-label">本次想讨论哪一站
          <select v-model="selectedItem">
            <option value="">整个方案 / 暂不指定</option>
            <option v-for="item in activities" :key="item.item_id" :value="item.item_id">{{ item.venue_name || item.title }}</option>
          </select>
        </label>
        <div class="helper-shortcuts">
          <button @click="draft = '我想换一套方案，因为'" :disabled="busy || !!pending">换一套</button>
          <button @click="draft = '请把总预算调整为'" :disabled="busy || !!pending">调预算</button>
          <button @click="draft = '请把开始时间调整为'" :disabled="busy || !!pending">调时间</button>
          <button @click="toggleLock" :disabled="busy || !!pending || !selectedItem">{{ selectedLocked ? '解除锁定' : '保留这一站' }}</button>
        </div>
        <p v-if="lockedNames" class="helper-hint">已锁定：{{ lockedNames }}</p>
      </template>

      </details>
      <form @submit.prevent="send" class="helper-composer">
        <textarea v-model="draft" :disabled="busy" maxlength="4000" rows="2" placeholder="哪里不满意？和我说说理由…" aria-label="对规划助手说的话" />
        <button class="helper-primary" :disabled="busy || !draft.trim()" aria-label="发送给小马">↑</button>
      </form>
      <p class="helper-footer-note">提出建议 → 你确认 → 预览修改 → 你采纳</p>
    </template>
  </AssistantDock>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import AssistantDock from './AssistantDock.vue'
import AssistantActivity from './AssistantActivity.vue'
import MemoryFeedback from './MemoryFeedback.vue'
import PreferenceMemoryManager from './PreferenceMemoryManager.vue'
import { memoryRequestId } from '@/services/memoryWrites'
import type { FeedbackTarget } from '@/services/memoryWrites'
import { attachLegacyPlan, getPlanningState, chatWithPlanner, proposePlanningChange, startPlanningChange, getPlanningChange, applyPlanningChange, cancelPlanningChange, lockPlanningItems, supplyRouteInput } from '@/services/planningSession'
import type { PlanningChange, SessionState } from '@/services/planningSession'

const props = defineProps<{ plan: any; request: any }>()
const emit = defineEmits<{ (e: 'updated', plan: any, request: any): void; (e: 'busy', value: boolean): void; (e: 'preview', change: PlanningChange | null): void; (e: 'progress', value: { change: PlanningChange | null; reconnecting: boolean }): void; (e: 'feedback', itemId: string, text: string): void }>()
const open = ref(sessionStorage.getItem('planningAssistantOpen') === 'true')
const state = ref<SessionState | null>(null)
const messages = ref<Array<{ role: string; content: string }>>([])
const pending = ref<PlanningChange | null>(null)
const draft = ref('')
const choices = ref<string[]>([])
const clarification = ref<any>(null)
const requirementSummary = computed(() => Object.values(state.value?.session.confirmed_constraints?.requirements || {})
  .filter((v: any) => !v.withdrawn)
  .map((v: any) => [...v.values, ...(v.excluded || []).map((x: string) => '不要' + x)].join('、')).join('；'))
const routeInput = ref<Record<string, string>>({})
watch(() => [pending.value?.change.change_id, pending.value?.phase], () => {
  emit('preview', pending.value?.phase === 'preview' && pending.value.change.operation !== 'accept_plan' ? pending.value : null)
  routeInput.value = {}
})
const error = ref('')
// Share operation, target and actual phase with the result page, including restored changes.
watch([pending, error], () => {
  emit('progress', { change: pending.value, reconnecting: pending.value?.phase === 'running' && !!error.value })
}, { deep: true, immediate: true })
const busy = ref(false)
const selectedItem = ref('')
const feedbackTarget = ref<FeedbackTarget | null>(null)
const memoryRevision = ref(0)
const timeConflict = computed(() => pending.value?.failure?.code === 'candidate_travel_too_long' || /不足30分钟停留/.test(pending.value?.error || ''))
const statusLabel = computed(() => {
  if (busy.value) return '正在处理你的请求…'
  if (error.value && pending.value?.phase === 'running') return '进度连接暂时中断，正在重连'
  return ({ running: '正在为你寻找和核对新安排…', failed: '本次已停止，原方案已保留', waiting_input: '需要你补充信息后才能继续', preview: '修改预览已就绪，等你采纳', pending_confirmation: '修改意图已整理，等你确认' } as Record<string, string>)[pending.value?.phase || ''] || '方案已就绪，我们还可以一起打磨'
})
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let restoring: Promise<void> | null = null
const activities = computed(() => (state.value?.plan?.timeline || []).filter((i: any) => i.activity_type !== 'transport'))
const selectedLocked = computed(() => state.value?.session.locked_item_ids.includes(selectedItem.value))
const lockedNames = computed(() => activities.value.filter((i: any) => state.value?.session.locked_item_ids.includes(i.item_id)).map((i: any) => i.venue_name).join('、'))

function operationLabel(operation: string) {
  return ({ replace_item: '更换一站', full_replan: '重新安排整套方案', adjust_time: '调整时间', adjust_budget: '调整预算', accept_plan: '确认方案' } as Record<string, string>)[operation] || operation
}
function constraintLabel(key: string) {
  return ({ start_time: '开始时间', duration_hours: '时长（小时）', budget_limit: '总预算', city: '城市', district: '区域', date: '日期', group_size: '总人数', group_info: '同行信息', group_type: '同行类型' } as Record<string, string>)[key] || key
}
function planTotal(plan: any) { return plan?.budget?.total_estimated ?? plan?.budget?.total ?? 0 }
function targetName(id: string) { return activities.value.find((i: any) => i.item_id === id)?.venue_name || '所选站点' }
function sync(next: SessionState) {
  state.value = next
  pending.value = next.pending_change
  messages.value = next.session.recent_messages || []
  clarification.value = next.clarification || null
  choices.value = clarification.value?.choices || []
  if (next.plan) {
    const request = { ...next.session.original_request, ...next.session.confirmed_constraints, session_id: next.session.session_id }
    sessionStorage.setItem('planningSessionId', next.session.session_id)
    emit('updated', next.plan, request)
  }
  emit('busy', pending.value?.phase === 'running')
  schedulePoll()
}
async function restore() {
  if (restoring) return restoring
  restoring = (async () => {
    try {
      error.value = ''
      if (state.value) sync(await getPlanningState(state.value.session.session_id))
      else sync(await attachLegacyPlan(props.plan, props.request))
    } catch (e: any) { error.value = e.message }
  })()
  try { await restoring } finally { restoring = null }
}
function schedulePoll() {
  if (timer) clearTimeout(timer)
  if (disposed || pending.value?.phase !== 'running') return
  timer = setTimeout(async () => {
    if (!state.value || !pending.value) return
    try {
      const changeId = pending.value.change.change_id
      const updated = await getPlanningChange(state.value.session.session_id, changeId)
      if (disposed || pending.value?.change.change_id !== changeId) return
      pending.value = updated
      error.value = ''
      emit('busy', pending.value.phase === 'running')
      if (['applied', 'cancelled', 'rejected'].includes(pending.value.phase)) {
        sync(await getPlanningState(state.value.session.session_id))
      } else schedulePoll()
    } catch (e: any) { error.value = e.message; schedulePoll() }
  }, 1600)
}
async function answerChoice(choice: string) {
  draft.value = choice
  await send()
}
async function send() {
  if (!draft.value.trim() || busy.value) return
  await restoreIfNeeded()
  if (!state.value) return
  busy.value = true
  error.value = ''
  const text = draft.value.trim()
  draft.value = ''
  messages.value.push({ role: 'user', content: text })
  try {
    const result = await chatWithPlanner(state.value.session.session_id, text, selectedItem.value || undefined)
    messages.value.push({ role: 'assistant', content: result.reply })
    choices.value = result.choices || []
    clarification.value = result.clarification || null
    if (result.proposal?.change) pending.value = result.proposal
    if (result.effective_requirements) state.value.session.confirmed_constraints = { ...state.value.session.confirmed_constraints, requirements: result.effective_requirements }
  } catch (e: any) { error.value = e.message; draft.value = text }
  finally { busy.value = false }
}
async function restoreIfNeeded() { if (!state.value) await restore() }
async function propose(operation: string, targetItemId?: string, reason = '') {
  open.value = true
  await restoreIfNeeded()
  if (!state.value || busy.value) return
  selectedItem.value = targetItemId || ''
  if (operation === 'full_replan' && !reason) { draft.value = '我想重新规划，因为'; return }
  busy.value = true
  error.value = ''
  try {
    pending.value = await proposePlanningChange(state.value.session.session_id, { operation, target_item_id: targetItemId, feedback_text: reason, base_plan_version_id: state.value.plan.plan_version_id })
  } catch (e: any) { error.value = e.message }
  finally { busy.value = false }
}
async function start() {
  if (!state.value || !pending.value || busy.value) return
  busy.value = true; error.value = ''
  try {
    pending.value = await startPlanningChange(state.value.session.session_id, pending.value.change.change_id)
    emit('busy', pending.value.phase === 'running')
    schedulePoll()
  } catch (e: any) { error.value = e.message }
  finally { busy.value = false }
}
async function supplyInput() {
  if (!state.value || !pending.value || busy.value) return
  busy.value = true; error.value = ''
  try {
    const choices: Record<string, string> = {}
    for (const need of pending.value.input_required || []) {
      if (need.field.endsWith('_mode')) {
        if (routeInput.value[need.field]) choices[need.field] = routeInput.value[need.field]
      } else {
        const policy = routeInput.value[need.field + '_policy']
        if (policy) choices[need.field + '_policy'] = policy
        if (policy === 'address' && routeInput.value[need.field + '_address']?.trim()) choices[need.field + '_address'] = routeInput.value[need.field + '_address'].trim()
      }
    }
    pending.value = await supplyRouteInput(state.value.session.session_id, pending.value.change.change_id, choices)
    emit('busy', pending.value.phase === 'running')
    schedulePoll()
  } catch (e: any) { error.value = e.message }
  finally { busy.value = false }
}
async function apply() {
  if (!state.value || !pending.value || busy.value) return
  busy.value = true; error.value = ''
  try { const result = await applyPlanningChange(state.value.session.session_id, pending.value.change.change_id); sync(result.state) }
  catch (e: any) { error.value = e.message }
  finally { busy.value = false }
}
async function cancel() {
  if (!state.value || !pending.value || busy.value) return
  busy.value = true; error.value = ''
  try { sync(await cancelPlanningChange(state.value.session.session_id, pending.value.change.change_id)) }
  catch (e: any) { error.value = e.message }
  finally { busy.value = false; emit('busy', false) }
}
async function prepareDecision(choice: string) {
  if (!state.value || !pending.value || busy.value) return
  const previous = pending.value.change
  const reason = pending.value.error
  busy.value = true; error.value = ''
  try {
    sync(await cancelPlanningChange(state.value.session.session_id, previous.change_id))
    selectedItem.value = previous.target_item_id || ''
    draft.value = '关于' + targetName(previous.target_item_id || '') + '，原要求：' + previous.feedback_text +
      '。上次处理结果：' + reason + '。下一步：' + choice + '。请先讨论，不要擅自放宽条件。'
  } catch (e: any) { error.value = e.message }
  finally { busy.value = false; emit('busy', false) }
}
async function prepareRecovery(mode: 'adjust' | 'full_replan') {
  if (!state.value || pending.value?.phase !== 'failed' || busy.value) return
  const previous = pending.value.change
  const target = previous.target_item_id ? targetName(previous.target_item_id) : '当前方案'
  busy.value = true; error.value = ''
  try {
    sync(await cancelPlanningChange(state.value.session.session_id, previous.change_id))
    if (mode === 'full_replan') {
      pending.value = await proposePlanningChange(state.value.session.session_id, {
        operation: 'full_replan', base_plan_version_id: state.value!.plan.plan_version_id,
        feedback_text: '请保留当前有效需求，整体重新安排以解决这次修改受限的问题。目标：' + target + '；原修改理由：' + previous.feedback_text,
      })
    } else {
      selectedItem.value = previous.target_item_id || ''
      draft.value = '关于' + target + '，我仍希望：' + previous.feedback_text + '。我可以调整的条件是：'
    }
  } catch (e: any) { error.value = e.message }
  finally { busy.value = false; emit('busy', false) }
}
async function toggleLock() {
  if (!state.value || !selectedItem.value) return
  busy.value = true
  try {
    const old = state.value.session.locked_item_ids
    const ids = selectedLocked.value ? old.filter(id => id !== selectedItem.value) : [...old, selectedItem.value]
    sync(await lockPlanningItems(state.value.session.session_id, ids, state.value.plan.plan_version_id))
  } catch (e: any) { error.value = e.message }
  finally { busy.value = false }
}
// Existing explicit execution buttons count as acceptance, but never approve a pending change.
async function acceptCurrentPlan(): Promise<void> {
  await restoreIfNeeded()
  if (!state.value) throw new Error('会话尚未恢复，请稍后重试')
  if (state.value.session.status === 'confirmed' && !pending.value) return
  if (pending.value) { open.value = true; throw new Error('请先完成或取消助手中的待处理修改') }
  const current = await getPlanningState(state.value.session.session_id)
  if (current.plan?.plan_version_id !== state.value.plan.plan_version_id || current.pending_change) {
    sync(current)
    throw new Error('方案或修改状态已更新，请查看后重新确认')
  }
  const id = state.value.session.session_id
  const proposed = await proposePlanningChange(id, { operation: 'accept_plan', base_plan_version_id: state.value.plan.plan_version_id, feedback_text: '用户点击确认并执行方案' })
  pending.value = await startPlanningChange(id, proposed.change.change_id)
  while (pending.value.phase === 'running') {
    await new Promise(resolve => setTimeout(resolve, 300))
    pending.value = await getPlanningChange(id, proposed.change.change_id)
  }
  if (pending.value.phase !== 'preview') throw new Error(pending.value.error || '确认方案失败')
  sync((await applyPlanningChange(id, proposed.change.change_id)).state)
}
async function beginFeedback(item: any, attitude: 'like' | 'dislike' | 'comment') {
  open.value = true
  await restoreIfNeeded()
  if (!state.value) return
  feedbackTarget.value = { item_id: item.item_id, venue_name: item.venue_name, title: item.title,
    attitude, plan_version_id: state.value.plan.plan_version_id, nonce: memoryRequestId() }
}
function show() { open.value = true }
defineExpose({ propose, acceptCurrentPlan, apply, cancel, show, beginFeedback })
onMounted(restore)
onUnmounted(() => { disposed = true; if (timer) clearTimeout(timer) })
</script>

<style scoped>
.helper-stopped{background:#fff3df;border-left:3px solid #e3a14a;padding:12px;border-radius:8px;color:#795a34}.helper-stopped strong{font-size:14px}.helper-change details{font-size:11px;color:#947c5e;margin-top:10px}

.route-input-form input{box-sizing:border-box;width:100%;padding:10px;margin:7px 0;border:1px solid #e8dfd3;border-radius:9px}.helper-welcome{margin-bottom:26px}.helper-welcome>small{font-size:9px;letter-spacing:2px;color:#b19b7f}.helper-welcome h3{font-size:24px;font-weight:650;letter-spacing:-.7px;margin:9px 0 13px}.helper-welcome>p{font-size:13px;color:#8c8173;line-height:1.9}
.helper-messages article{margin:0 0 24px}.helper-messages small{font-size:10px;color:#a89a87}.helper-messages p{font-size:13px;line-height:1.95;white-space:pre-wrap;overflow-wrap:anywhere;margin-top:5px}.from-user{background:#f8f0e4;margin-left:30px;padding:10px 13px;border-radius:14px 14px 3px 14px}.from-helper{border-left:2px solid #ffc481;padding-left:12px}.helper-thinking{font-size:12px;color:#a38f74}
.helper-tools{margin-bottom:12px}.helper-tools summary{font-size:11px;color:#94836e;cursor:pointer}.helper-tools summary span{float:right;max-width:45%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#b57a39}.helper-label{display:block;font-size:11px;color:#887866;margin-top:12px}.helper-label select{display:block;width:100%;margin:6px 0 10px;border:1px solid #e8dfd3;border-radius:9px;padding:8px;background:#fff;font:inherit;color:#3a3732}.helper-shortcuts{display:flex;gap:5px;flex-wrap:wrap;margin:8px 0}.helper-hint{font-size:11px;color:#8e7f6d;line-height:1.8}
button{font:inherit;font-size:12px;cursor:pointer;border:1px solid #eddcc5;border-radius:10px;padding:8px 11px;background:#fff9ef;color:#9d6b36}button:disabled{opacity:.5;cursor:not-allowed}.helper-primary{background:#ff821e;color:#fff;border-color:#ff821e}.helper-secondary{margin-top:10px}.helper-composer{display:flex;gap:8px;align-items:flex-end;border:1px solid #e4d9c9;border-radius:16px;padding:11px;background:white}.helper-composer textarea{resize:none;width:100%;border:0;background:none;outline:none;font:inherit;font-size:13px;line-height:1.7;color:#34332f}.helper-composer button{border:0;width:31px;height:31px;border-radius:50%;font-size:20px;padding:0;flex-shrink:0}.helper-footer-note{font-size:10px;text-align:center;color:#a99a87;margin-top:9px}
.helper-change{margin-top:20px;border:1px solid #f0ddbf;background:#fffbf3;border-radius:15px;padding:15px}.helper-change>strong{font-size:14px}.helper-change p{font-size:12px;line-height:1.8;margin:9px 0;overflow-wrap:anywhere}.helper-diff{padding:0;list-style:none}.helper-diff li{background:white;border:1px solid #eee5d7;padding:10px;margin:8px 0;border-radius:9px}.helper-diff span,.helper-diff strong{display:block;font-size:11px;line-height:1.8}.diff-arrow{color:#e27727}.helper-warning{color:#9c630b;background:#fff4dc;padding:8px;font-size:12px}.helper-error{color:#b42318;font-size:12px;line-height:1.8;margin-top:12px}
</style>
