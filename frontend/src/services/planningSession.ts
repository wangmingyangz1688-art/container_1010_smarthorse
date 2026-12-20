import { memoryRequestId } from './memoryWrites'
/** Durable planning sessions and explicitly approved changes. */
const BASE_URL = import.meta.env.VITE_API_BASE_URL || ''

export interface PlanningChange {
  change: { change_id: string; operation: string; feedback_text: string; target_item_id?: string; status: string; derived_constraints: Record<string, unknown> }
  phase: string
  stage: string
  error: string
  preview_plan?: any
  diff: Array<{ item_id: string; before: any; after: any }>
  warnings: string[]
  input_required?: Array<{ field: string; message: string }>
  failure?: { code: string; retryable: boolean; kind?: string; choices?: string[]; diagnostics?: Record<string, unknown> }
}

export interface SessionState {
  session: { session_id: string; status: string; original_request: any; confirmed_constraints: any; locked_item_ids: string[]; recent_messages: Array<{ role: string; content: string }> }
  plan: any
  pending_change: PlanningChange | null
  clarification?: { question: string; choices: string[]; issues: Array<{ field: string; code: string }> } | null
}

export class PlanningSessionError extends Error {
  constructor(message: string, public code = '', public retryable = false, public errorId = '') {
    super(message)
    this.name = 'PlanningSessionError'
  }
}

async function call<T = any>(path: string, body?: unknown, method?: string): Promise<T> {
  const response = await fetch(`${BASE_URL}/api/activity/sessions${path}`, {
    method: method || (body === undefined ? 'GET' : 'POST'),
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const result = await response.json()
  if (!response.ok) {
    const detail = result.detail
    throw new PlanningSessionError(
      typeof detail === 'string' ? detail : detail?.message || result.message || '会话操作失败，请稍后重试',
      detail?.code || '', detail?.retryable === true, detail?.error_id || '',
    )
  }
  return result.data
}

export const createPlanningSession = (request: any) => call('', { user_id: request.user_id || 'demo_user', original_request: request })
export const getPlanningState = (id: string) => call<SessionState>(`/${encodeURIComponent(id)}/state`)
export const chatWithPlanner = (id: string, message: string, selected_item_id?: string, draft_request?: any) => call(`/${id}/assistant`, { message, selected_item_id, draft_request, request_id: memoryRequestId() })
export const clarifyPlanningSession = (id: string, constraints: any, feedback_text = '', draft_request?: any) => call(`/${id}/clarification`, { constraints, feedback_text, draft_request })
export const proposePlanningChange = (id: string, data: any) => call<PlanningChange>(`/${id}/proposals`, data)
export const startPlanningChange = (id: string, changeId: string) => call<PlanningChange>(`/${id}/changes/${changeId}/execute`, {})
export const getPlanningChange = (id: string, changeId: string) => call<PlanningChange>(`/${id}/changes/${changeId}`)
export const supplyRouteInput = (id: string, changeId: string, choices: Record<string, string>) => call<PlanningChange>(`/${id}/changes/${changeId}/route-input`, choices)
export const applyPlanningChange = (id: string, changeId: string) => call(`/${id}/changes/${changeId}/apply`, {})
export const cancelPlanningChange = (id: string, changeId: string) => call<SessionState>(`/${id}/changes/${changeId}/cancel`, {})
export const recordPlanningFeedback = (id: string, message: string, item_id?: string) => call(`/${id}/feedback`, { message, item_id })
export const lockPlanningItems = (id: string, item_ids: string[], base_plan_version_id: string) => call<SessionState>(`/${id}/locks`, { item_ids, base_plan_version_id })

export async function attachLegacyPlan(plan: any, request: any): Promise<SessionState> {
  if (plan.session_id) return getPlanningState(plan.session_id)
  const session = await createPlanningSession(request)
  await call(`/${session.session_id}/versions`, { plan, change_type: 'legacy_import' })
  return getPlanningState(session.session_id)
}
