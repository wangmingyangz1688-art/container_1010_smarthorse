/** Memory interactions have their own 10s deadline; planning timeouts are unchanged. */
export interface PreferenceMemory {
  id: string; scope: 'scene' | 'user'; scenario: string; subject: string; description: string;
  condition: string; status: string; origin: string; conflicts_with: string[];
}
export interface FeedbackTarget { item_id: string; venue_name?: string; title?: string; attitude: 'like' | 'dislike' | 'comment'; plan_version_id: string; nonce: string }
const BASE = import.meta.env.VITE_API_BASE_URL || ''
// getRandomValues also works on the existing HTTP/LAN deployment.
export const memoryRequestId = () => {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16))
  return 'memory_' + Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
}
async function call(path: string, body?: unknown, timeout = 10000) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)
  try {
    const response = await fetch(`${BASE}/api/activity/sessions${path}`, {
      method: body === undefined ? 'GET' : 'POST', signal: controller.signal,
      headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body),
    })
    const result = await response.json()
    if (!response.ok || result.success === false) throw new Error(typeof result.detail === 'string' ? result.detail : '记忆操作暂未完成，请稍后重试')
    return result.data
  } catch (error: any) {
    if (error.name === 'AbortError') throw new Error('等待已超过 10 秒，尚未确认提交结果；可重试，不会重复记录。')
    throw error
  } finally { clearTimeout(timer) }
}
export const writeFeedback = (session: string, data: any) => call(`/${encodeURIComponent(session)}/memory-feedback`, data)
export const feedbackStatus = (session: string, event: string, timeout = 10000) => call(`/${encodeURIComponent(session)}/memory-feedback/${encodeURIComponent(event)}`, undefined, timeout)
export const listMemories = (session: string) => call(`/${encodeURIComponent(session)}/memories`)
export const decideMemory = (session: string, id: string, action: string, replace_ids: string[] = []) => call(`/${encodeURIComponent(session)}/memories/${encodeURIComponent(id)}/decision`, { action, replace_ids })
export function memoryScope(memory: PreferenceMemory) {
  const names: Record<string, string> = { family_kid: '亲子出游', family_elderly: '陪伴长辈', family_mixed: '全家出游', couple_date: '情侣约会', couple_birthday: '情侣纪念日', friend_party: '朋友聚会', friend_drink: '朋友小聚', friend_casual: '朋友休闲', solo_fun: '独处休闲', solo_healing: '独处散心', solo_work_leisure: '独处办公休闲', unknown: '场景未明确' }
  return memory.scope === 'user' ? '个人通用（仍以本次要求为准）' : names[memory.scenario] || memory.scenario
}
