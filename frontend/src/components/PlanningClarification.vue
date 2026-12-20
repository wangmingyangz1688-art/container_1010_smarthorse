<template>
  <AssistantDock v-model="open" :invited="invited" :working="busy || planning" :subtitle="planning ? '正在把你的想法安排成路线' : '先聊聊想法，也可以直接出发'" :notification="planning ? '正在为你规划…' : '出发前，有我陪你想一想'" :activity-key="messages.length + ':' + busy + ':' + planning">
    <section class="clarify-welcome">
      <span class="eyebrow">LET’S MAKE A DAY OF IT</span>
      <h3>{{ invited ? '出发前，我们碰一下想法？' : '你好呀，今天想怎么过？' }}</h3>
      <p>左边填写需求，右边和我聊。想少走一点、想给谁一个惊喜，都可以告诉我。</p>
    </section>
    <div class="clarify-chips">
      <button @click="question = '我希望少走一点路，节奏轻松一些'" :disabled="busy || planning">☁ 节奏轻松些</button>
      <button @click="question = '我们带着老人，有哪些需要注意？'" :disabled="busy || planning">♡ 照顾同行人</button>
      <button @click="question = '帮我看看当前需求还缺少什么信息'" :disabled="busy || planning">✦ 帮我补充想法</button>
    </div>
    <section class="request-summary" aria-label="当前需求摘要">
      <div class="summary-heading"><strong>这次出发 · 需求草稿</strong><span>确认后才规划</span></div>
      <p class="request-message">{{ request.message || '先在左边写下你的出行想法吧' }}</p>
      <div class="summary-tags">
        <span>⌖ {{ fields.city || '城市待定' }} {{ fields.district }}</span>
        <span>◷ {{ fields.start_time }} · {{ fields.duration_hours }} 小时</span>
        <span v-if="fields.date">{{ fields.date }}</span>
        <span>{{ displayedGroupSize ? displayedGroupSize + ' 人' : '人数未明确' }}{{ pendingGroupSize ? ' · 待采纳' : '' }}</span>
        <span>{{ budget !== '' ? '预算 ¥' + budget : '预算不限' }}</span>
      </div>
      <p v-if="Object.keys(groupInfo).length" class="group-summary">{{ groupInfoSummary }}</p>
      <details class="clarify-details">
        <summary>查看或微调需求</summary>
        <div class="clarify-fields">
          <label>城市<input v-model="fields.city" placeholder="城市" /></label>
          <label>区域<input v-model="fields.district" placeholder="不限区域" /></label>
          <label>日期<input v-model="fields.date" type="date" /></label>
          <label>人数<input v-model="groupSize" type="number" min="1" step="1" placeholder="待确认" aria-label="出行人数" /></label>
          <label>同行类型<select v-model="fields.group_type"><option value="">由需求识别</option><option value="family">家人同行</option><option value="friends">朋友 / 个人</option></select></label>
          <label>开始时间<input v-model="fields.start_time" type="time" /></label>
          <label>时长（小时）<input v-model.number="fields.duration_hours" type="number" min="1" max="12" /></label>
          <label>总预算<input v-model="budget" type="number" min="0" placeholder="不限" /></label>
        </div>
        <label class="clarify-note">补充偏好<textarea v-model="note" rows="2" maxlength="2000" placeholder="想特别照顾的事，可以记在这里" /></label>
      </details>
    </section>
    <div class="clarify-chat" aria-live="polite">
      <article v-for="(message, index) in messages" :key="index" :class="message.role">
        <small>{{ message.role === 'user' ? '你' : '小马' }}</small><p>{{ message.content }}</p>
      </article>
      <AssistantActivity v-if="busy" label="正在梳理你的想法，看看还需要补充什么" />
    </div>
    <p v-if="readiness?.can_plan" class="footer-hint" role="status">必要信息已经足够，可以现在规划；其余偏好也可以继续和小马聊。</p>
    <div class="clarify-chips" v-if="choices.length"><button v-for="choice in choices" :key="choice" :disabled="busy || planning" @click="answerChoice(choice)">{{ choice }}</button></div>
    <section v-if="suggestion" class="clarify-suggestion">
      <strong>我整理了这些补充信息</strong>
      <p>{{ describeConstraints(suggestion) }}</p>
      <button @click="useSuggestion" :disabled="busy || planning">采纳到需求草稿</button><button class="subtle" @click="suggestion = null">暂不采纳</button>
    </section>
    <section v-if="planning" class="planning-status" role="status">
      <strong>正在为你安排这一天</strong><p>{{ progress || '正在启动规划…' }}</p>
      <progress :value="percent" max="100" /><span>{{ percent }}%</span>
    </section>
    <template #footer>
      <p v-if="error" class="clarify-error" role="alert">{{ error }}</p>
      <button v-if="automaticFailed || modelUnavailable" class="clarify-retry" :disabled="busy || planning" @click="ask(true)">{{ modelUnavailable ? '配置修复后，重新检查' : '重新梳理需求' }}</button>
      <form @submit.prevent="ask()" class="clarify-question">
        <textarea v-model="question" :disabled="busy || planning" rows="2" maxlength="4000" aria-label="向助手提问" placeholder="把想法告诉我，不必一次想完整…" />
        <button :disabled="busy || planning || !question.trim()" aria-label="发送给小马">↑</button>
      </form>
      <button class="clarify-start" @click="confirm" :disabled="busy || planning || modelUnavailable">{{ modelUnavailable ? '模型鉴权待修复，暂不能规划' : planning ? '规划进行中…' : busy ? '正在处理…' : '这些信息够了，开始规划 →' }}</button>
      <p class="footer-hint">{{ suggestion ? '点击开始会采纳上面整理的需求；也可以继续聊' : '还想细化？继续和小马聊；也可以现在开始' }}</p>
    </template>
  </AssistantDock>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch, nextTick } from 'vue'
import AssistantDock from './AssistantDock.vue'
import AssistantActivity from './AssistantActivity.vue'
import { explicitGroupSize } from '@/utils/explicitGroupSize'
import { createPlanningSession, chatWithPlanner, clarifyPlanningSession } from '@/services/planningSession'
const props = withDefaults(defineProps<{ request: any; planning?: boolean; progress?: string; percent?: number }>(), { planning: false, progress: '', percent: 0 })
const emit = defineEmits<{ (e: 'confirm', request: any): void }>()
const open = ref(sessionStorage.getItem('planningAssistantOpen') === 'true')
const invited = ref(false)
const fields = reactive({ city: props.request.city || '', district: props.request.district || '', start_time: props.request.start_time || '14:00', duration_hours: props.request.duration_hours || 4, date: props.request.date || '', group_type: props.request.group_type || '' })
const budget = ref(props.request.budget_limit ?? '')
const groupSize = ref(props.request.group_size ?? explicitGroupSize(props.request.message || ''))
const groupInfo = ref<Record<string, any>>({ ...(props.request.group_info || {}) })
const labels: Record<string, string> = { city: '城市', district: '区域', date: '日期', start_time: '开始', duration_hours: '小时', budget_limit: '总预算', group_size: '人数', group_type: '同行类型', has_children: '带儿童', children_ages: '儿童年龄', has_elderly: '带老人', dietary_restrictions: '饮食限制', gender_split: '人员构成' }
function describeConstraints(data: Record<string, any>): string {
  return Object.entries(data).map(([key, value]) => {
    if (key === 'group_info') return describeConstraints(value || {})
    if (key === 'requirements') return Object.values(value || {}).map((v: any) => v.withdrawn ? '已撤回：' + (v.values || []).join('、') : [...(v.values || []), ...(v.excluded || []).map((x: string) => '不要' + x)].join('、')).filter(Boolean).join('；')
    const text = value === null ? '不限' : typeof value === 'boolean' ? (value ? '是' : '否') : Array.isArray(value) ? value.join('、') : ({ family: '家人同行', friends: '朋友 / 个人' } as Record<string, string>)[String(value)] || value
    return (labels[key] || key) + '：' + text
  }).filter(Boolean).join('；')
}
const groupInfoSummary = computed(() => describeConstraints(groupInfo.value))
const note = ref('')
const question = ref('')
const error = ref('')
const busy = ref(false)
const automaticFailed = ref(false)
const modelUnavailable = ref(false)
const reviewInstruction = '请检查当前需求，先提炼已明确的信息，不要重复询问。若有影响规划的缺项，请只问最重要的一项并提供选项；信息足够就告诉我可以开始。'
const sessionId = ref('')
const suggestion = ref<any>(null)
const displayedGroupSize = computed(() => suggestion.value?.group_size ?? groupSize.value)
const pendingGroupSize = computed(() => suggestion.value?.group_size !== undefined && suggestion.value.group_size !== Number(groupSize.value))
const choices = ref<string[]>([])
const readiness = ref<{ can_plan: boolean } | null>(null)
const requirements = ref<Record<string, any>>({ ...(props.request.requirements || {}) })
const messages = ref<Array<{ role: string; content: string }>>([])
const currentRequest = computed(() => {
  const data = { ...props.request, ...fields, requirements: requirements.value, budget_limit: budget.value === '' ? null : Number(budget.value), group_info: { ...groupInfo.value } }
  if (groupSize.value !== '') data.group_size = Number(groupSize.value)
  else delete data.group_size
  return data
})
// Manual fields win, but unrelated extracted requirements must survive edits.
watch(currentRequest, (next, previous) => {
  readiness.value = null
  if (!suggestion.value) return
  if (next.message !== previous.message) { suggestion.value = null; return }
  const remaining = { ...suggestion.value }
  for (const key of Object.keys(remaining)) {
    if (JSON.stringify(next[key]) !== JSON.stringify(previous[key])) delete remaining[key]
  }
  suggestion.value = Object.keys(remaining).length ? remaining : null
}, { deep: true, flush: 'sync' })
// Keep conversations while adopting edits made in the main form. Unchanged
// fields do not wipe out suggestions the user already accepted in the dock.
watch(() => props.request, (next, previous) => {
  for (const key of Object.keys(fields)) {
    if (next[key] !== previous?.[key]) (fields as any)[key] = next[key] ?? (key === 'duration_hours' ? 4 : key === 'start_time' ? '14:00' : '')
  }
  if (next.budget_limit !== previous?.budget_limit) budget.value = next.budget_limit ?? ''
  if (next.group_size !== previous?.group_size || next.message !== previous?.message) groupSize.value = next.group_size ?? explicitGroupSize(next.message || '')
  for (const key of new Set([...Object.keys(previous?.group_info || {}), ...Object.keys(next.group_info || {})])) {
    if (JSON.stringify(next.group_info?.[key]) !== JSON.stringify(previous?.group_info?.[key])) {
      if (next.group_info?.[key] === undefined) delete groupInfo.value[key]
      else groupInfo.value[key] = next.group_info[key]
    }
  }
}, { deep: true })
async function begin() {
  invited.value = false; open.value = true
  await nextTick(); invited.value = true
  if (!busy.value && !props.planning) {
    await ask(true)
  }
}
async function ensureSession() {
  if (!sessionId.value) sessionId.value = (await createPlanningSession(currentRequest.value)).session_id
  return sessionId.value
}
async function answerChoice(choice: string) {
  if (['直接开始规划', '现在开始规划', '现在就够了'].includes(choice)) { await confirm(); return }
  question.value = choice; await ask()
}
async function ask(automatic = false) {
  if ((!automatic && !question.value.trim()) || busy.value || props.planning) return
  busy.value = true; error.value = ''
  const text = automatic ? reviewInstruction : question.value.trim()
  if (!automatic) {
    messages.value.push({ role: 'user', content: text })
    question.value = ''
  }
  choices.value = []
  const snapshot = JSON.stringify(currentRequest.value)
  try {
    const id = await ensureSession()
    // Reviewable structured suggestions survive navigation-only chat turns.
    const draft = {
      ...currentRequest.value, ...(suggestion.value || {}),
      requirements: { ...requirements.value, ...(suggestion.value?.requirements || {}) },
      group_info: { ...groupInfo.value, ...(suggestion.value?.group_info || {}) },
    }
    const response = await chatWithPlanner(id, text, undefined, draft)
    automaticFailed.value = false; modelUnavailable.value = false
    messages.value.push({ role: 'assistant', content: response.reply })
    choices.value = response.choices || []
    readiness.value = response.readiness || null
    if (response.clarification) choices.value = [...choices.value.filter(c => c !== '取消澄清'), '取消澄清']
    const update = response.proposal?.clarification
    if (snapshot !== JSON.stringify(currentRequest.value)) suggestion.value = null
    else if (update) {
      suggestion.value = {
        ...(suggestion.value || {}), ...update,
        requirements: { ...(suggestion.value?.requirements || {}), ...(update.requirements || {}) },
        group_info: { ...(suggestion.value?.group_info || {}), ...(update.group_info || {}) },
      }
    }
    if (snapshot !== JSON.stringify(currentRequest.value)) messages.value.push({ role: 'assistant', content: '你刚更新了需求草稿，我保留了对话；请按最新需求再确认一下。' })
    // Conversation/option labels are not confirmed requirements. Only validated
    // structured suggestions and the user's explicit note enter confirmation.
  } catch (e: any) {
    error.value = e.message || '协商暂未完成，需求草稿已保留，请重试。'
    automaticFailed.value = automatic
    if (e.code === 'MODEL_AUTH_FAILED') modelUnavailable.value = true
    if (!automatic) question.value = text
  }
  finally { busy.value = false }
}
function useSuggestion() {
  const data = suggestion.value || {}
  for (const key of ['city', 'district', 'date', 'group_type', 'start_time', 'duration_hours'] as const) {
    if (data[key] !== undefined) (fields as any)[key] = data[key]
  }
  if (data.budget_limit !== undefined) budget.value = data.budget_limit ?? ''
  if (data.group_size !== undefined) groupSize.value = data.group_size
  if (data.group_info) groupInfo.value = { ...groupInfo.value, ...data.group_info }
  if (data.requirements) requirements.value = { ...requirements.value, ...data.requirements }
  suggestion.value = null
}
async function confirm() {
  if (busy.value || props.planning || modelUnavailable.value) return
  if (suggestion.value) useSuggestion()
  busy.value = true; error.value = ''
  try {
    if (!currentRequest.value.message?.trim() || !(fields.city.trim() || currentRequest.value.home_location)) throw new Error('先在左边写下出行想法，并填写城市或获取定位，再一起出发。')
    if (groupSize.value !== '' && (!Number.isInteger(Number(groupSize.value)) || Number(groupSize.value) < 1)) throw new Error('人数请填写大于零的整数')
    const constraints = { ...fields, requirements: requirements.value, budget_limit: budget.value === '' ? null : Number(budget.value),
      ...(groupSize.value !== '' ? { group_size: Number(groupSize.value) } : {}),
      ...(Object.keys(groupInfo.value).length ? { group_info: { ...groupInfo.value } } : {}),
    }
    const id = await ensureSession()
    const result = await clarifyPlanningSession(id, constraints, note.value, currentRequest.value)
    emit('confirm', { ...currentRequest.value, ...result.confirmed_constraints, session_id: id })
  } catch (e: any) { error.value = e.message }
  finally { busy.value = false }
}
defineExpose({ begin })
</script>

<style scoped>
.eyebrow{font-size:9px;letter-spacing:2px;color:#b19b7f}.clarify-welcome h3{font-size:23px;line-height:1.5;margin:8px 0 12px;letter-spacing:-.5px}.clarify-welcome p{font-size:13px;line-height:1.9;color:#8c8173}.clarify-chips{display:flex;flex-wrap:wrap;gap:7px;margin:20px 0 24px}button{cursor:pointer;font:inherit;border:1px solid #eadfce;background:#fff;color:#74624e;padding:8px 12px;border-radius:18px;font-size:12px}button:disabled{opacity:.5;cursor:not-allowed}.request-summary{border:1px solid #eee5d8;border-radius:16px;background:#fffcf6;padding:15px;margin-bottom:24px}.summary-heading{display:flex;justify-content:space-between;gap:8px;font-size:12px}.summary-heading span{color:#a28a6a;font-size:10px}.request-message{font-size:13px;line-height:1.8;margin:12px 0;white-space:pre-wrap;overflow-wrap:anywhere}.summary-tags{display:flex;flex-wrap:wrap;gap:6px}.summary-tags span{padding:5px 8px;background:#f6efdf;border-radius:6px;color:#88714f;font-size:11px}.group-summary{font-size:11px;color:#8b795f;line-height:1.8;margin-top:10px}.clarify-details{margin-top:14px}.clarify-details summary{font-size:11px;color:#b16c32;cursor:pointer}.clarify-fields{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px}label{font-size:11px;color:#81715e}input,select,textarea{box-sizing:border-box;width:100%;border:1px solid #e9e1d5;border-radius:9px;padding:9px;margin-top:5px;background:#fff;font:inherit;color:#34332f}.clarify-note{display:block;margin-top:12px}.clarify-chat article{margin:0 0 20px}.clarify-chat small{font-size:10px;color:#a89a87}.clarify-chat p{font-size:13px;line-height:1.95;white-space:pre-wrap;overflow-wrap:anywhere;margin-top:5px}.clarify-chat .user{margin-left:34px;padding:10px 13px;background:#f8f0e4;border-radius:14px 14px 3px 14px}.clarify-chat .assistant{padding-left:12px;border-left:2px solid #ffc481}.thinking{color:#a38f74;font-size:12px}.clarify-suggestion{padding:15px;background:#fff6e8;border:1px solid #f9dfb6;border-radius:13px;font-size:12px;margin:15px 0}.clarify-suggestion p{margin:8px 0 12px;line-height:1.8}.clarify-suggestion button{color:#a45a21}.subtle{border:0;background:none}.clarify-question{display:flex;align-items:flex-end;gap:8px;border:1px solid #e4d9c9;border-radius:16px;padding:10px;background:#fff}.clarify-question textarea{resize:none;border:0;padding:2px;margin:0;line-height:1.7;font-size:13px}.clarify-question button{border:0;background:#ff841f;color:#fff;width:31px;height:31px;border-radius:50%;font-size:20px;padding:0;flex-shrink:0}.clarify-start{margin-top:10px;width:100%;background:#ff821e;border:0;border-radius:11px;color:#fff;padding:12px;font-size:13px;font-weight:600}.footer-hint{font-size:10px;text-align:center;color:#a99a87;margin-top:8px}.clarify-error{color:#b42318;font-size:12px;line-height:1.6;margin-bottom:10px}.planning-status{padding:16px;background:#fff3df;border-radius:14px;font-size:12px}.planning-status p{margin:9px 0;line-height:1.8}.planning-status progress{width:82%;height:7px;accent-color:#ff841f}.planning-status span{margin-left:8px;font-size:11px}
</style>
