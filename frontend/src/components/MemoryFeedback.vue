<template>
  <section v-if="target && !dismissed" ref="panel" class="memory-feedback-chat" aria-label="地点反馈与偏好记忆">
    <template v-if="target && !dismissed">
      <header><strong>关于 {{ target.venue_name || target.title || '这一站' }}</strong><button type="button" @click="dismiss">{{ hasSavedReason ? '关闭' : '先跳过' }}</button></header>
      <p v-if="receipt" class="memory-receipt" :class="{ 'receipt-pending': !rootEvent }" role="status"><span aria-hidden="true">{{ rootEvent ? '✓' : '·' }}</span>{{ receipt }}</p>
      <div v-if="submitted" class="feedback-saved">
        <p>谢谢你的反馈，无需再次提交，也不会自动更换地点。</p>
        <button type="button" @click="submitted = false">继续补充</button>
      </div>
      <template v-else-if="rootEvent || target.attitude === 'comment'">
        <p>愿意的话，可以说说{{ target.attitude === 'dislike' ? '哪里不太合适' : '你在意的地方' }}；不回答也不影响继续规划。</p>
        <form @submit.prevent="submitReason">
          <textarea v-model="reason" :disabled="saving" maxlength="2000" :placeholder="target.attitude === 'dislike' ? '例如：距离有点远，或不是这次想去的地方。也可以跳过。' : '例如：环境安静，很适合这次聊天。也可以跳过。'" aria-label="可选的反馈原因" />
          <div class="memory-options"><button v-for="choice in reasonChoices" :key="choice" type="button" :disabled="saving" @click="reason = reason ? reason + '，' + choice : choice">{{ choice }}</button></div>
          <label><input v-model="once" type="checkbox" :disabled="saving" />仅针对这次，不提取长期偏好</label>
          <div class="feedback-submit-area">
            <p class="feedback-submit-hint">{{ reason.trim() ? '写好了就点下方提交；勾选“仅针对这次”也需要提交。' : '原因可以不写；如需补充，请输入文字或选择上方原因。' }}</p>
            <button class="feedback-submit-primary" type="submit" :disabled="saving || !reason.trim()">{{ saving ? '正在提交…' : '提交本次反馈' }}<span aria-hidden="true"> →</span></button>
            <small>只保存评价，不会自动更换地点。</small>
          </div>
        </form>
      </template>
      <button v-else-if="!saving" type="button" @click="begin">重试提交</button>
      <div v-if="hasSavedReason" class="feedback-memory-status" role="status" aria-label="偏好整理状态">
        <span class="memory-status-label">偏好整理</span>
        <p v-if="lastReuseOnce" class="memory-note">仅记录本次反馈，不提取长期偏好。</p>
        <p v-else-if="extracting" class="memory-note"><span class="memory-spinner" aria-hidden="true"></span>正在后台整理；你可以关闭卡片或继续规划，不用等待。</p>
        <p v-else class="memory-note">{{ extractionNote || '后台状态暂未确认；反馈已保存，可稍后在「偏好管理」查看，不用等待。' }}</p>
      </div>
    </template>
    <p v-if="error" role="alert" class="memory-error">{{ error }}</p>

  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { writeFeedback, feedbackStatus, memoryRequestId } from '@/services/memoryWrites'
import type { FeedbackTarget } from '@/services/memoryWrites'
const props = defineProps<{ sessionId: string; target: FeedbackTarget | null }>()
const emit = defineEmits<{ (e: 'received', itemId: string, text: string): void; (e: 'dismiss'): void; (e: 'memory-ready'): void }>()
const panel = ref<HTMLElement | null>(null)
const extractionNote = ref('')
const reason = ref(''), receipt = ref(''), error = ref(''), rootEvent = ref(''), lastEvent = ref('')
const submitted = ref(false), hasSavedReason = ref(false), lastReuseOnce = ref(false)
const saving = ref(false), extracting = ref(false), dismissed = ref(false), once = ref(false)
const reasonChoices = computed(() => props.target?.attitude === 'dislike' ? ['距离不合适', '预算不合适', '不是我想要的活动'] : ['位置合适', '环境喜欢', '价格合适'])
let replyRequest: { fingerprint: string; id: string } | null = null
let generation = 0, pollGeneration = 0, timer: ReturnType<typeof setTimeout> | undefined
function stopPoll() { pollGeneration++; if (timer) clearTimeout(timer); extracting.value = false }
watch(() => props.target?.nonce, () => { generation++; stopPoll(); saving.value = false; submitted.value = false; hasSavedReason.value = false; lastReuseOnce.value = false; receipt.value = ''; reason.value = ''; extractionNote.value = ''; once.value = false; rootEvent.value = ''; lastEvent.value = ''; dismissed.value = false; error.value = ''; replyRequest = null; if (props.target) { void begin(); void nextTick(() => panel.value?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })) } }, { immediate: true })
onUnmounted(() => { generation++; stopPoll() })
function dismiss() { generation++; stopPoll(); saving.value = false; dismissed.value = true; emit('dismiss') }
async function begin() {
  const target = props.target; if (!target) return
  if (target.attitude === 'comment') { receipt.value = ''; return }
  const current = generation; saving.value = true; error.value = ''; receipt.value = '正在记录你的选择…'
  try {
    const response = await writeFeedback(props.sessionId, { request_id: target.nonce, item_id: target.item_id, plan_version_id: target.plan_version_id, attitude: target.attitude })
    if (current !== generation) return
    rootEvent.value = lastEvent.value = response.event_id
    receipt.value = target.attitude === 'like' ? '已记录：喜欢这个推荐' : '已记录：不太合适'
    emit('received', target.item_id, receipt.value)
  } catch (e: any) { if (current === generation) { error.value = e.message; receipt.value = '尚未确认反馈是否保存，请重试。'; emit('received', target.item_id, '反馈尚未确认，可在助手中重试') } }
  finally { if (current === generation) saving.value = false }
}
async function submitReason() {
  if (saving.value || !reason.value.trim() || !props.target || (!rootEvent.value && props.target.attitude !== 'comment')) return
  const current = generation; const message = reason.value.trim(); const reuse = once.value ? 'once' : 'unspecified'
  const fingerprint = JSON.stringify([rootEvent.value || props.target.nonce, message, reuse])
  if (replyRequest?.fingerprint !== fingerprint) replyRequest = { fingerprint, id: memoryRequestId() }
  saving.value = true; error.value = ''
  try {
    const binding = rootEvent.value ? { parent_event_id: rootEvent.value } : { item_id: props.target!.item_id, plan_version_id: props.target!.plan_version_id, attitude: 'comment' }
    const response = await writeFeedback(props.sessionId, { request_id: replyRequest!.id, ...binding, message, reuse })
    if (current !== generation) return
    if (!rootEvent.value) rootEvent.value = response.event_id
    stopPoll()
    lastEvent.value = response.event_id; reason.value = ''; extractionNote.value = ''; replyRequest = null
    submitted.value = true; hasSavedReason.value = true; lastReuseOnce.value = reuse === 'once'
    receipt.value = '反馈已保存'
    emit('received', props.target!.item_id, '反馈及原因已收到')
    if (!lastReuseOnce.value) poll(response.event_id, current, Date.now() + 10000)
  } catch (e: any) { if (current === generation) error.value = e.message }
  finally { if (current === generation) saving.value = false }
}
function poll(event: string, current: number, deadline: number) {
  stopPoll(); extracting.value = true
  const pollToken = pollGeneration
  timer = setTimeout(async () => {
    if (current !== generation || pollToken !== pollGeneration) return
    try {
      const status = await feedbackStatus(props.sessionId, event, Math.max(1, deadline - Date.now()))
      if (current !== generation || pollToken !== pollGeneration) return
      if (status.job.status === 'done' || status.job.status === 'failed') {
        if (status.job.status === 'done') extractionNote.value = '本次整理已完成，可到「偏好管理」查看结果；整理完成不代表已新增长期偏好。'
        if (status.job.status === 'failed') extractionNote.value = '后台偏好整理暂未完成，反馈仍已保存；本次没有新增有效记忆。'
        stopPoll(); emit('memory-ready'); return
      }
    } catch { /* The receipt is already durable; never turn this into a submission failure. */ }
    if (current !== generation || pollToken !== pollGeneration) return
    if (Date.now() < deadline - 1000) poll(event, current, deadline)
    else stopPoll()
  }, 1000)
}
</script>

<style scoped>
.memory-feedback-chat{border:1px solid #f0ddbf;background:#fffbf3;border-radius:14px;padding:14px;margin:16px 0;font-size:12px;line-height:1.8;color:#66513a}.memory-feedback-chat header{display:flex;justify-content:space-between;align-items:start;gap:8px}.memory-feedback-chat p{margin:8px 0;overflow-wrap:anywhere}.memory-feedback-chat textarea{width:100%;min-height:72px;resize:vertical;border:1px solid #eadcc8;border-radius:10px;padding:10px;font:inherit;box-sizing:border-box}.memory-feedback-chat button{background:white;border:1px solid #eddcc5;border-radius:12px;padding:6px 10px;color:#995824;cursor:pointer;font:inherit;margin:4px 5px 4px 0}.memory-feedback-chat button:disabled{opacity:.5;cursor:not-allowed}.memory-feedback-chat label{display:block;margin:7px 0}.memory-note{color:#887864;font-size:11px}.memory-feedback-chat .memory-receipt{display:inline-flex;align-items:center;gap:6px;margin:12px 0 4px;padding:4px 9px;border-radius:7px;background:#f0f5ef;color:#597257;font-size:11px;line-height:1.7}.memory-feedback-chat .receipt-pending{background:#f5f3ef;color:#8b8072}.memory-active{color:#277654}.memory-error{color:#b54708}.memory-review summary{cursor:pointer}.memory-review article{border-top:1px solid #eddfca;margin-top:10px;padding-top:10px}.memory-review small{color:#927552}.memory-options{display:flex;flex-wrap:wrap}
.feedback-submit-area{margin-top:16px;padding-top:12px;border-top:1px solid #f1e5d4}.memory-feedback-chat .feedback-submit-hint{font-size:11px;color:#99866c;line-height:1.7;margin:0 0 8px}.memory-feedback-chat .feedback-submit-primary{width:100%;display:flex;justify-content:center;gap:8px;align-items:center;min-height:42px;margin:0;border:0;border-radius:11px;background:#ed842b;color:white;font-weight:650;box-shadow:0 3px 10px #e3872620}.memory-feedback-chat .feedback-submit-primary:disabled{background:#efdfcf;color:#9b8772;opacity:1;box-shadow:none}.feedback-submit-area>small{display:block;margin-top:7px;font-size:10px;color:#a09486;text-align:center}
.feedback-saved p{color:#7c806f}.feedback-memory-status{border-top:1px solid #eee3d4;margin-top:12px;padding-top:10px}.memory-status-label{font-size:10px;color:#a1937e}.memory-spinner{display:inline-block;width:10px;height:10px;border:2px solid #ecd9bf;border-top-color:#ce8c42;border-radius:50%;margin-right:6px;vertical-align:middle;animation:memory-spin 1s linear infinite}@keyframes memory-spin{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.memory-spinner{animation:none}}
</style>
